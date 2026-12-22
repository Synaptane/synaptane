"""Backup and restore of an instance (docs/admin/backup.md).

A `.tar.gz` archive contains:
- `manifest.json`: format, version and commit of Synaptane, date, database revision, number of
  accounts, organizations and spaces (the restore drill compares them);
- `database.dump`: the database (`pg_dump --format=custom`);
- `master.key`: the master key, unless `--without-key`;
- `repos/`: the local copies of the repositories, unless `--without-repos`. The contents are
  also on the remote repositories; the local copies keep what has not been pushed yet.

- recovery bundles in recuperation/ with a SHA-256 inventory, unless excluded. That folder is
  sorted by hand: whatever else is in it is left out and reported, and never costs the backup.

Text extracted from PDFs and images is not backed up: it is rebuilt from Git. Neither are the
logins of subscription CLIs (Claude Code, Codex): they are redone.
"""

import fcntl
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import time
import zlib
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any

from sqlalchemy import func, select, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ProgrammingError

from synaptane import UNKNOWN_COMMIT, __version__, git_commit
from synaptane.config import Settings
from synaptane.core.errors import BackupError
from synaptane.core.security import SecretBox
from synaptane.git import repo
from synaptane.services import jobs
from synaptane.storage.db import APP_NAME, Database, known_revision, upgrade
from synaptane.storage.models import Organization, Space, User

FORMAT = 1
MANIFEST = "manifest.json"
LOCK = ".backup.lock"  # in the data folder, shared by the containers (app, worker)
DUMP = "database.dump"
KEY = "master.key"
REPOS = "repos"
RECOVERY = "recuperation"
_BUNDLE = re.compile(
    r"recuperation/[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}/[0-9]{8}T[0-9]{6}Z(?:-[0-9a-f]+)?\.bundle"
)


LEFT_OUT_SHOWN = 5  # names in a warning; the others are only counted


def _children(folder: Path) -> list[Path] | None:
    """Entries of a folder; None for a link, a file, or a folder that cannot be read."""
    try:
        return None if folder.is_symlink() else sorted(folder.iterdir())
    except OSError:
        return None


def _is_file(path: Path) -> bool:
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except OSError:
        return False


def _scan(root: Path) -> tuple[list[str], list[str]]:
    """Names of the recovery bundles, and of whatever else the folder holds (other name, link,
    folder, unreadable). Contents are not read, links are not followed."""
    top = root / RECOVERY
    if not os.path.lexists(top):
        return [], []
    spaces = _children(top)
    if spaces is None:
        return [], [RECOVERY]
    bundles: list[str] = []
    others: list[str] = []
    for space in spaces:
        files = _children(space)
        if files is None:
            others.append(space.relative_to(root).as_posix())
            continue
        for path in files:
            name = path.relative_to(root).as_posix()
            if name.endswith(".bundle.lock"):
                continue  # Git is writing a bundle: it gets its name once complete
            known = _BUNDLE.fullmatch(name) is not None and _is_file(path)
            (bundles if known else others).append(name)
    return bundles, others


def _open_bundle(root: Path, name: str) -> io.BufferedReader:
    """Opens a bundle one folder at a time, refusing links: a folder replaced by a link since
    it was listed must not lead out of the data folder. Raises OSError."""
    *folders, file = name.split("/")
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for folder in folders:
            inner = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = inner
        # O_NONBLOCK: opening a named pipe would wait for a writer.
        opened = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    finally:
        os.close(fd)
    if not stat.S_ISREG(os.fstat(opened).st_mode):
        os.close(opened)
        raise OSError(f"Not a regular file: {name}")
    return os.fdopen(opened, "rb")


class _Digested:
    """Stream whose digest is that of the bytes actually read."""

    def __init__(self, stream: IO[bytes]) -> None:
        self.stream, self.digest = stream, hashlib.sha256()

    def read(self, size: int = -1) -> bytes:
        chunk = self.stream.read(size)
        self.digest.update(chunk)
        return chunk


def _add_bundles(archive: tarfile.TarFile, root: Path) -> tuple[dict[str, str], list[str]]:
    """Adds the recovery bundles. Returns the digests of what was written, for the manifest,
    and the names left out: unexpected, or lost or unreadable when their turn came."""
    names, left_out = _scan(root)
    written: dict[str, str] = {}
    for name in names:
        try:
            stream = _open_bundle(root, name)
        except OSError:
            left_out.append(name)
            continue
        with stream:
            # Not `archive.add`: it would write a hard link (`cp -l`) as a link, refused by
            # `_check_member`.
            entry = tarfile.TarInfo(name)
            entry.mode = 0o600
            # Read once in full before: nothing can be taken back from the archive once the
            # header is written. After that, only a file cut short meanwhile fails the backup.
            try:
                while chunk := stream.read(1 << 20):
                    entry.size += len(chunk)
                entry.mtime = int(os.fstat(stream.fileno()).st_mtime)
                stream.seek(0)
            except OSError:
                left_out.append(name)
                continue
            content = _Digested(stream)
            archive.addfile(entry, content)
            written[name] = content.digest.hexdigest()
    return written, left_out


def left_out_next(settings: Settings) -> list[str]:
    """What the next backup would leave out of the recovery folder (contents not read)."""
    if not settings.backup_recovery:
        return []
    names, left_out = _scan(settings.data_dir)
    for name in names:
        try:
            _open_bundle(settings.data_dir, name).close()
        except OSError:
            left_out.append(name)
    return left_out


def left_out_names(names: Sequence[str]) -> str:
    """Names for a log, an email or a page: the first ones, then how many more. They were typed
    by hand: control characters and bytes that are not UTF-8 are replaced, long ones are cut."""
    shown = []
    for name in names[:LEFT_OUT_SHOWN]:
        text = "".join(c if c.isprintable() else "?" for c in name)
        shown.append(text if len(text) <= 160 else text[:159] + "…")
    more = len(names) - len(shown)
    return ", ".join(shown) + (f" (+{more})" if more else "")


LEFT_OUT_ADVICE = (
    f"Only readable files named by Synaptane ({RECOVERY}/<space id>/<date>T<time>Z.bundle) are "
    "backed up, and links are never followed: give each one its name back, or move it out of "
    f"{RECOVERY}/."
)


def left_out_warning(names: Sequence[str]) -> str:
    entries = "1 entry" if len(names) == 1 else f"{len(names)} entries"
    are = "is" if len(names) == 1 else "are"
    return (
        f"{entries} of {RECOVERY}/ (data folder) {are} not backed up: "
        f"{left_out_names(names)}. {LEFT_OUT_ADVICE}"
    )


def _bundles(root: Path) -> dict[str, str]:
    """Digests of the bundles of an unpacked archive. Strict: it holds nothing else."""
    names, others = _scan(root)
    if others:
        raise BackupError(f"Unexpected recovery bundle: {left_out_names(others)}")
    found = {}
    for name in names:
        with _open_bundle(root, name) as stream:
            found[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    return found


def _missing_bundles(root: Path, recovery: dict[str, str]) -> list[str]:
    """Bundles of an archive to put in the data folder: those it does not have yet. Whatever
    else the folder holds stays as it is. A different file under the same name (or a link, even
    of a folder) is refused: a local branch is never replaced in silence."""
    missing = []
    for name, digest in recovery.items():
        try:
            with _open_bundle(root, name) as stream:
                same = hashlib.file_digest(stream, "sha256").hexdigest() == digest
        except FileNotFoundError:
            missing.append(name)
            continue
        except OSError:
            same = False
        if not same:
            raise BackupError(
                f"Conflicting local recovery bundle: {name}. Move it out of {RECOVERY}/ (data "
                "folder), then run again."
            )
    return missing


def _check_bundles(manifest: dict[str, Any], found: dict[str, str]) -> None:
    if manifest.get("recovery", {}) != found:
        raise BackupError("Missing or damaged recovery bundle.")


def _check_member(member: tarfile.TarInfo) -> None:
    if member.issym() or member.islnk():
        raise BackupError(f"Unexpected archive entry: {member.name}")
    if member.name.split("/", 1)[0] in (MANIFEST, DUMP, KEY, REPOS):
        return
    if not member.isfile() or not _BUNDLE.fullmatch(member.name):
        raise BackupError(f"Unexpected archive entry: {member.name}")


@contextmanager
def exclusive(
    settings: Settings, wait: float = 0, on_wait: Callable[[], None] | None = None
) -> Iterator[bool]:
    """One backup (or restore) at a time, whoever starts it: the worker's automatic backup,
    the host's cron job (`docker compose exec app synaptane backup`), a deployment. Yields
    False if another one still holds the lock after `wait` seconds (`on_wait` is called once,
    when waiting starts). An exclusive lock on a file of the data folder: released by the
    system if the process dies."""
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(settings.data_dir / LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        deadline = time.monotonic() + wait
        waited = False
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                left = deadline - time.monotonic()
                if left <= 0:
                    yield False
                    return
                if not waited and on_wait is not None:
                    on_wait()
                waited = True
                time.sleep(min(5.0, left))
                continue
            yield True
            return
    finally:
        os.close(fd)  # releases the lock


def _libpq(database_url: str) -> tuple[str, dict[str, str]]:
    """libpq address without password, and environment with PGPASSWORD (out of `ps`)."""
    url = make_url(database_url)
    env = dict(os.environ)
    if url.password:
        env["PGPASSWORD"] = str(url.password)
    bare = URL.create(  # URL.set(password=None) would keep the password
        "postgresql",
        username=url.username,
        host=url.host,
        port=url.port,
        database=url.database,
        query=url.query,
    )
    dsn = bare.render_as_string(hide_password=False)
    return dsn, env


def _run(command: list[str], env: dict[str, str], timeout: int | None = None) -> None:
    """`timeout` in minutes: a stuck dump must not hold the backup lock forever."""
    if shutil.which(command[0]) is None:
        raise BackupError(
            f'"{command[0]}" not found: install the PostgreSQL client '
            "(same major version as the server, or newer)."
        )
    try:
        result = subprocess.run(
            command,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout * 60 if timeout else None,
        )
    except subprocess.TimeoutExpired:
        raise BackupError(
            f"{command[0]} took more than {timeout} minutes: abandoned "
            "(SYNAPTANE_BACKUP_TIMEOUT_MINUTES)."
        ) from None
    if result.returncode != 0:
        raise BackupError(f"{command[0]} failed: {result.stderr.strip()[-800:]}")


def _revision(database: Database) -> str:
    with database.engine.connect() as connection:
        return str(connection.execute(text("SELECT version_num FROM alembic_version")).scalar())


@contextmanager
def _alone(settings: Settings) -> Iterator[None]:
    with exclusive(settings) as acquired:
        if not acquired:
            raise BackupError("A backup is running: wait for it to finish, then run again.")
        yield


# --- Backup -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class BackupInfo:
    spaces: int
    repos: bool
    key: bool
    users: int = 0
    left_out: tuple[str, ...] = ()  # entries of the recovery folder not in the archive


def backup(
    settings: Settings, output: IO[bytes], *, with_repos: bool = True, with_key: bool = True
) -> BackupInfo:
    """Writes the archive to `output` (file or standard output)."""
    dsn, env = _libpq(settings.database_url)
    database = Database(settings.database_url)
    try:
        revision = _revision(database)
        with database.session() as session:
            counts = {
                name: session.scalar(select(func.count()).select_from(model)) or 0
                for name, model in (
                    ("users", User),
                    ("organizations", Organization),
                    ("spaces", Space),
                )
            }
    finally:
        database.dispose()
    if with_key and not settings.key_file.is_file():
        raise BackupError(f"Master key not found: {settings.key_file}")
    manifest: dict[str, object] = {
        "format": FORMAT,
        "version": __version__,
        "commit": git_commit(),  # missing from older archives: read with .get()
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "revision": revision,
        "repos": with_repos,
        "key": with_key,
        "counts": counts,
        # Fingerprint of the key that encrypts this database's secrets: an archive without a
        # key only restores with the same key (otherwise every secret would be unreadable).
        "key_fingerprint": key_fingerprint(settings.key_file.read_bytes())
        if settings.key_file.is_file()
        else None,
    }
    # In the data directory, not in /tmp: in a container, /tmp is in memory.
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="backup-", dir=settings.data_dir) as scratch:
        dump = Path(scratch) / DUMP
        _run(
            [
                "pg_dump",
                "--format=custom",
                "--no-owner",
                "--no-privileges",
                f"--file={dump}",
                dsn,
            ],
            env,
            settings.backup_timeout_minutes,
        )
        recovery: dict[str, str] = {}
        left_out: list[str] = []
        with tarfile.open(fileobj=output, mode="w|gz") as archive:
            # Before the manifest, which names exactly the bundles written.
            if with_repos and settings.backup_recovery:
                recovery, left_out = _add_bundles(archive, settings.data_dir)
            manifest["recovery"] = recovery
            data = json.dumps(manifest, indent=2).encode()
            entry = tarfile.TarInfo(MANIFEST)
            entry.size, entry.mtime, entry.mode = len(data), int(datetime.now().timestamp()), 0o600
            archive.addfile(entry, io.BytesIO(data))
            archive.add(dump, DUMP)
            if with_key:
                archive.add(settings.key_file, KEY)
            if with_repos and settings.repos_dir.is_dir():
                # Without symbolic links: refused on restore, and useless (Git has them).
                archive.add(
                    settings.repos_dir,
                    REPOS,
                    filter=lambda entry: None if entry.issym() or entry.islnk() else entry,
                )
    return BackupInfo(
        spaces=counts["spaces"],
        repos=with_repos,
        key=with_key,
        users=counts["users"],
        left_out=tuple(left_out),
    )


def default_name() -> str:
    """`synaptane-YYYY-MM-DD-HHMMSS.tar.gz`: alphabetical order is chronological order."""
    return f"synaptane-{datetime.now().strftime('%Y-%m-%d-%H%M%S')}.tar.gz"


def verify(settings: Settings, archive: Path) -> dict[str, Any]:
    """Reads back a written archive: sound compression, complete tar, manifest, key, and dump
    readable by `pg_restore --list`. A truncated archive (full disk, interrupted copy) fails
    here, on the day of the backup, not on the day it would have to be restored."""
    try:
        with gzip.open(archive, "rb") as stream:  # CRC and length at the end of gzip (gzip -t)
            while stream.read(1 << 20):
                pass
    except (OSError, EOFError, zlib.error) as error:
        raise BackupError(f"Damaged archive ({archive.name}): {error}") from None
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="verify-", dir=settings.data_dir) as scratch:
        dump = Path(scratch) / DUMP
        found: dict[str, str] = {}
        manifest: dict[str, Any] | None = None
        try:
            with tarfile.open(archive, mode="r|gz") as tar:
                for member in tar:
                    _check_member(member)
                    payload = tar.extractfile(member) if member.isfile() else None
                    if payload is None:
                        continue
                    if member.name.startswith(RECOVERY + "/"):
                        digest = hashlib.sha256()
                        while chunk := payload.read(1 << 20):
                            digest.update(chunk)
                        found[member.name] = digest.hexdigest()
                    elif member.name == MANIFEST:
                        manifest = json.loads(payload.read())
                    elif member.name == DUMP:
                        with dump.open("wb") as out:
                            shutil.copyfileobj(payload, out)
                    elif member.name == KEY and len(payload.read()) != SecretBox.KEY_BYTES:
                        raise BackupError("Invalid master key in the archive.")
        except (tarfile.TarError, OSError, EOFError, zlib.error, ValueError) as error:
            raise BackupError(f"Unreadable archive ({archive.name}): {error}") from None
        if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
            raise BackupError("Incomplete archive: manifest missing or unknown format.")
        _check_bundles(manifest, found)
        if not dump.is_file():
            raise BackupError("Incomplete archive: database dump missing.")
        # Without a database connection. Stronger than `pg_restore --list`, which only reads the
        # table of contents: the whole dump is converted to SQL (discarded), as a restore starts.
        _run(
            ["pg_restore", f"--file={os.devnull}", str(dump)],
            dict(os.environ),
            settings.backup_timeout_minutes,
        )
    return manifest


def key_fingerprint(key: bytes) -> str:
    return hashlib.sha256(key).hexdigest()[:16]


# --- Restore ----------------------------------------------------------------------------------


@contextmanager
def _unpacked(source: IO[bytes], into: Path) -> Iterator[dict[str, Any]]:
    """Unpacks the archive (streamed read: works from standard input)."""
    with tarfile.open(fileobj=source, mode="r|gz") as archive:
        for member in archive:
            _check_member(member)
            # "data" filter: no absolute path, no escape from the directory, no special file.
            archive.extract(member, into, filter="data")
    try:
        manifest: dict[str, Any] = json.loads((into / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise BackupError("This file is not a Synaptane backup.") from None
    if manifest.get("format") != FORMAT or not (into / DUMP).is_file():
        raise BackupError("Unknown backup format or incomplete archive.")
    _check_bundles(manifest, _bundles(into))
    yield manifest


@dataclass(frozen=True)
class RestoreInfo:
    created_at: str
    version: str
    spaces: int
    repos: bool
    commit: str = UNKNOWN_COMMIT


def restore(settings: Settings, source: IO[bytes], *, force: bool = False) -> RestoreInfo:
    """Restores database, key and repositories. The application and the worker must be stopped.

    Without `force`, refuses to overwrite an instance that already has accounts. A new instance
    (no account) takes the archive's master key instead of the one generated at startup.
    """
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    with (
        _alone(settings),
        tempfile.TemporaryDirectory(prefix="restore-", dir=settings.data_dir) as scratch,
        _unpacked(source, Path(scratch)) as manifest,
    ):
        unpacked = Path(scratch)
        missing = _missing_bundles(settings.data_dir, manifest.get("recovery", {}))
        key = unpacked / KEY
        if key.is_file():
            if len(key.read_bytes()) != SecretBox.KEY_BYTES:
                raise BackupError("Invalid master key in the archive.")
        else:
            expected = manifest.get("key_fingerprint")
            present = (
                key_fingerprint(settings.key_file.read_bytes())
                if settings.key_file.is_file()
                else None
            )
            if present is None or (expected and present != expected):
                raise BackupError(
                    "The archive does not hold the master key, and the key in place is not the "
                    "backup's: put the saved key in "
                    f"{settings.key_file} (with Docker: docker compose cp master.key "
                    "app:/data/master.key), then run again."
                )
        revision = str(manifest.get("revision", ""))
        if not known_revision(settings.database_url, revision):
            raise BackupError(
                f"Backup made by a newer version of Synaptane ({revision}): "
                "install at least that version before restoring it."
            )
        database = Database(settings.database_url, f"{APP_NAME}-restore")
        try:
            with database.session() as session:
                others = session.scalar(
                    text(
                        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
                        " AND pid <> pg_backend_pid() AND application_name LIKE :app"
                    ),
                    {"app": f"{APP_NAME}%"},
                )
                try:
                    users = session.scalar(select(func.count()).select_from(User)) or 0
                except ProgrammingError:  # empty database, no tables
                    session.rollback()
                    users = 0
            if others:
                raise BackupError(
                    "The application or the worker is connected to the database: stop them "
                    "before restoring (docker compose stop app worker)."
                )
            if users and not force:
                raise BackupError(
                    "This instance already has accounts: run again with --force to replace "
                    "them with the backup."
                )
        finally:
            database.dispose()
        dsn, env = _libpq(settings.database_url)
        # 1. The whole dump is first converted to SQL: a damaged or too recent dump fails here,
        #    before the database is touched.
        script = unpacked / "restore.sql"
        _run(
            [
                "pg_restore",
                "--no-owner",
                "--no-privileges",
                f"--file={script}",
                str(unpacked / DUMP),
            ],
            env,
        )
        # 2. Reset and restore in a single transaction: on error, the database stays as it was.
        #    (The backup may come from an earlier version, whose schema differs from the one
        #    `migrate` has just created.)
        reset = unpacked / "reset.sql"
        reset.write_text("DROP SCHEMA public CASCADE;\nCREATE SCHEMA public;\n", encoding="utf-8")
        _run(
            [
                "psql",
                "--no-psqlrc",
                "--quiet",
                "--single-transaction",
                "--set=ON_ERROR_STOP=1",
                f"--dbname={dsn}",
                f"--file={reset}",
                f"--file={script}",
            ],
            env,
        )
        if key.is_file():
            fd = os.open(f"{settings.key_file}.new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as out:
                out.write(key.read_bytes())
            os.replace(f"{settings.key_file}.new", settings.key_file)
        for name in missing:
            dest = settings.data_dir / name
            dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            (unpacked / name).chmod(0o600)
            (unpacked / name).rename(dest)
        repos = unpacked / REPOS
        had_repos = repos.is_dir()
        shutil.rmtree(settings.repos_dir, ignore_errors=True)
        if had_repos:
            repos.rename(settings.repos_dir)
            for copy in settings.repos_dir.iterdir():  # an archive may come from elsewhere
                if copy.is_dir() and not copy.is_symlink():
                    repo.sanitize(copy)
        else:
            settings.repos_dir.mkdir()  # the worker will clone again from the remote repositories
        shutil.rmtree(settings.data_dir / "extract", ignore_errors=True)
    upgrade(settings.database_url)  # backup from an earlier version
    database = Database(settings.database_url)
    try:
        with database.session() as session:
            spaces = list(session.scalars(select(Space.id)))
            for space_id in spaces:
                jobs.enqueue(session, "sync", space_id)
                jobs.enqueue(session, "index", space_id)
    finally:
        database.dispose()
    return RestoreInfo(
        created_at=str(manifest.get("created_at", "?")),
        version=str(manifest.get("version", "?")),
        commit=str(manifest.get("commit") or UNKNOWN_COMMIT),
        spaces=len(spaces),
        repos=had_repos,
    )
