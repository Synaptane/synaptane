"""Recovery folder handled by hand: an unexpected entry costs neither the backup nor the
restore, and it is reported (docs/admin/backup.md, "Git versions set aside").

The PostgreSQL tools are simulated, so that these tests run everywhere; the round trip with
the real ones is in test_backup.py."""

import hashlib
import io
import logging
import os
import tarfile
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import IO, Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from synaptane import backup_cli
from synaptane.cli import main
from synaptane.config import Settings
from synaptane.core.errors import BackupError
from synaptane.core.security import SecretBox
from synaptane.services import backup, backup_schedule, instance, offsite
from synaptane.services.workspace import Workspace
from synaptane.storage.db import Database
from synaptane.storage.models import AuditEvent
from tests.integration.conftest import make_user
from tests.integration.test_backup import rewrite_archive
from tests.integration.test_backup_schedule import alerts_of, check_of
from tests.integration.test_offsite import write_config
from tests.integration.test_web import login

SPACE = "11111111-2222-3333-4444-555555555555"
GOOD = f"recuperation/{SPACE}/20261222T123000Z.bundle"
OTHER = f"recuperation/{SPACE}/20261223T123000Z-0a1b.bundle"
RENAMED = f"recuperation/{SPACE}/before the move.bundle"

not_root = pytest.mark.skipif(os.geteuid() == 0, reason="root reads everything")


@pytest.fixture(autouse=True)
def tools(monkeypatch: pytest.MonkeyPatch) -> list[Callable[[], None]]:
    """pg_dump, pg_restore and psql simulated. The functions of the list returned are called
    by the next pg_dump: what happens in the folder during a backup."""
    during: list[Callable[[], None]] = []

    def run(command: list[str], *_: object, **__: object) -> None:
        if command[0] == "pg_dump":
            while during:
                during.pop()()
        for argument in command:
            if argument.startswith("--file=") and command[0] != "psql":
                Path(argument.removeprefix("--file=")).write_bytes(b"dump")

    monkeypatch.setattr(backup, "_run", run)
    return during


def put(settings: Settings, name: str, data: bytes = b"bundle") -> Path:
    path = settings.data_dir / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def saved(settings: Settings, **options: Any) -> tuple[bytes, dict[str, bytes], list[str]]:
    """A backup that reads back: the archive, the bundles it holds, what was left out. The
    manifest always names exactly the bundles of the archive."""
    out = io.BytesIO()
    info = backup.backup(settings, out, **options)
    path = settings.data_dir / "archive-under-test.tar.gz"
    path.write_bytes(out.getvalue())
    manifest = backup.verify(settings, path)
    path.unlink()
    with tarfile.open(fileobj=io.BytesIO(out.getvalue())) as tar:
        assert {"manifest.json", "database.dump", "master.key"} <= set(tar.getnames())
        held = {
            member.name: stream.read()
            for member in tar
            if member.name.startswith("recuperation") and (stream := tar.extractfile(member))
        }
        assert all(member.isfile() for member in tar if member.name in held)
    assert manifest["recovery"] == {
        name: hashlib.sha256(data).hexdigest() for name, data in held.items()
    }
    return out.getvalue(), held, list(info.left_out)


# --- Making a backup --------------------------------------------------------------------------


def test_unexpected_entries_are_left_out_and_the_rest_is_saved(
    settings: Settings, database: Database, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "20261222T123000Z.bundle").write_bytes(b"SECRET")
    put(settings, GOOD, b"one")
    put(settings, OTHER, b"two")
    put(settings, RENAMED, b"three")
    folder = settings.data_dir / "recuperation"
    space = folder / SPACE
    put(settings, f"recuperation/{SPACE}/20261222T123000Z.bundle.old")
    put(settings, "recuperation/done/20261222T123000Z.bundle")  # sorted by hand in a folder
    put(settings, "recuperation/loose.bundle")
    (space / "20261224T123000Z.bundle").symlink_to(outside / "20261222T123000Z.bundle")
    (space / "20261225T123000Z.bundle").mkdir()
    os.mkfifo(space / "20261226T123000Z.bundle")  # must not block the backup either
    linked = "99999999-2222-3333-4444-555555555555"
    (folder / linked).symlink_to(outside, target_is_directory=True)
    (folder / "empty").mkdir()
    put(settings, f"recuperation/{SPACE}/20261227T123000Z.bundle.lock")  # being written by Git

    data, held, left_out = saved(settings)
    assert held == {GOOD: b"one", OTHER: b"two"}
    assert sorted(left_out) == sorted(
        [
            RENAMED,
            f"recuperation/{SPACE}/20261222T123000Z.bundle.old",
            f"recuperation/{SPACE}/20261224T123000Z.bundle",
            f"recuperation/{SPACE}/20261225T123000Z.bundle",
            f"recuperation/{SPACE}/20261226T123000Z.bundle",
            f"recuperation/{linked}",
            "recuperation/done/20261222T123000Z.bundle",
            "recuperation/loose.bundle",
        ]
    )
    assert b"SECRET" not in data


def test_a_linked_recovery_folder_is_left_out(
    settings: Settings, database: Database, tmp_path: Path
) -> None:
    (tmp_path / "elsewhere" / SPACE).mkdir(parents=True)
    (tmp_path / "elsewhere" / SPACE / "20261222T123000Z.bundle").write_bytes(b"SECRET")
    (settings.data_dir / "recuperation").symlink_to(tmp_path / "elsewhere")
    _, held, left_out = saved(settings)
    assert held == {} and left_out == ["recuperation"]


def test_nothing_is_reported_when_the_bundles_are_not_wanted(
    settings: Settings, database: Database
) -> None:
    put(settings, GOOD)
    put(settings, RENAMED)
    without = settings.model_copy(update={"backup_recovery": False})
    assert saved(without)[1:] == ({}, [])
    assert saved(settings, with_repos=False)[1:] == ({}, [])
    assert backup.left_out_next(without) == []
    assert backup.left_out_next(settings) == [RENAMED]


def test_a_bundle_moved_or_renamed_during_the_dump(
    settings: Settings, database: Database, tools: list[Callable[[], None]]
) -> None:
    """The dump can last an hour: the archive holds the folder as it is once it is over."""
    moved = put(settings, GOOD)
    renamed = put(settings, OTHER, b"two")

    def during() -> None:
        moved.unlink()
        renamed.rename(settings.data_dir / RENAMED)

    tools.append(during)
    _, held, left_out = saved(settings)
    assert held == {} and left_out == [RENAMED]


@pytest.mark.parametrize("what", ["gone", "folder swapped for a link", "read error"])
def test_a_bundle_lost_while_the_archive_is_written(
    settings: Settings,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    what: str,
) -> None:
    """Listed, then lost before it is read: left out and reported, never claimed."""
    put(settings, GOOD, b"one")
    lost = put(settings, OTHER, b"two")
    real = backup._open_bundle

    class Broken(io.BytesIO):
        def read(self, *_: object) -> bytes:
            raise OSError(5, "Input/output error")

    def opened(root: Path, name: str) -> IO[bytes]:
        if name == OTHER:
            if what == "gone":
                lost.unlink()
            elif what == "read error":
                return Broken()
            else:
                folder = lost.parent
                folder.rename(tmp_path / "elsewhere")
                folder.symlink_to(tmp_path / "elsewhere")
        return real(root, name)

    monkeypatch.setattr(backup, "_open_bundle", opened)
    _, held, left_out = saved(settings)
    assert held == {GOOD: b"one"} and left_out == [OTHER]


def test_a_bundle_cut_short_halfway_fails_the_backup(
    settings: Settings, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its size is already in the archive: better no archive than one that claims it."""
    path = put(settings, GOOD, b"x" * 1000)

    class Cut(io.BufferedReader):
        def seek(self, *where: int) -> int:
            os.truncate(path, 10)
            return super().seek(*where)

    monkeypatch.setattr(backup, "_open_bundle", lambda *_: Cut(io.FileIO(path)))
    with pytest.raises(OSError, match="unexpected end of data"):
        backup.backup(settings, io.BytesIO())


@not_root
def test_an_unreadable_bundle_or_folder_is_left_out(settings: Settings, database: Database) -> None:
    put(settings, GOOD, b"one")
    put(settings, OTHER).chmod(0)
    closed = put(settings, "recuperation/99999999-2222-3333-4444-555555555555/x.bundle").parent
    closed.chmod(0)
    try:
        _, held, left_out = saved(settings)
        assert held == {GOOD: b"one"}
        assert sorted(left_out) == [OTHER, f"recuperation/{closed.name}"]
        assert sorted(backup.left_out_next(settings)) == sorted(left_out)
    finally:
        closed.chmod(0o700)


def test_a_hard_link_is_saved_as_a_file(settings: Settings, database: Database) -> None:
    """`cp -l`: tar would write the second one as a link, refused when read back."""
    put(settings, GOOD, b"one")
    os.link(settings.data_dir / GOOD, settings.data_dir / OTHER)
    _, held, left_out = saved(settings)
    assert held == {GOOD: b"one", OTHER: b"one"} and left_out == []


def test_the_warning_is_bounded_and_printable() -> None:
    names = [f"recuperation/x{n}.bundle" for n in range(12)]
    text = backup.left_out_warning(names)
    assert "recuperation/x4.bundle (+7)" in text and "x5.bundle" not in text
    assert "12 " in text and "name back" in text and "move it" in text
    odd = backup.left_out_names(["recuperation/a\n\x1b[31m\udcff.bundle", "r/" + "y" * 400])
    assert odd.isprintable() and len(odd) < 300
    odd.encode()  # a name that is not UTF-8 can be stored and shown


# --- Reported ---------------------------------------------------------------------------------


def test_the_command_reports_and_keeps_code_0(
    settings: Settings, database: Database, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Code 3 is a failed destination, and `deploy/host/backup.sh` throws away an archive that
    comes with any code but 0 and 3: a good archive keeps 0."""
    put(settings, GOOD)
    put(settings, RENAMED)
    folder = tmp_path / "backups"
    folder.mkdir()
    config = write_config(settings, tmp_path / "synaptane.toml", backup_dir=folder)
    assert main(["--config", str(config), "backup"]) == 0
    err = capsys.readouterr().err
    assert "Backup verified: " in err and f"Warning: 1 entry of {backup.RECOVERY}/" in err
    assert RENAMED in err and GOOD not in err and "move it" in err
    assert len(list(folder.glob("synaptane-*.tar.gz"))) == 1
    assert (settings.data_dir / backup_schedule.COMPLETE_DONE).exists()

    main(["--config", str(config), "backup", "check"])
    out = capsys.readouterr().out
    assert "[warning] Recovery folder — " in out and RENAMED in out
    (settings.data_dir / RENAMED).unlink()
    assert main(["--config", str(config), "backup"]) == 0
    assert "Warning" not in capsys.readouterr().err
    main(["--config", str(config), "backup", "check"])
    assert "Recovery folder" not in capsys.readouterr().out


def test_the_automatic_backup_succeeds_and_alerts(
    settings: Settings,
    database: Database,
    db: Session,
    ctx: Workspace,
    client: TestClient,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    make_user(db, "root", superadmin=True)
    db.commit()
    automatic = settings.model_copy(update={"backup_dir": tmp_path / "backups"})
    put(settings, GOOD)
    put(settings, RENAMED)
    with caplog.at_level(logging.INFO, "synaptane.backup"):
        result = backup_schedule.run(automatic, database, ctx.box)
    assert result.archive is not None and result.archive.is_file()
    assert result.left_out == [RENAMED]
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and RENAMED in warnings[0]
    assert "Backup verified: " in caplog.text
    (alert,) = alerts_of(database, "backup_incomplete")
    assert alert.details["error"] == RENAMED and alerts_of(database) == []
    assert (backup_schedule.last_status(automatic) or {})["outcome"] == "done"

    check = check_of(automatic, db, database, ctx)
    assert check.state == instance.WARN and check.run is not None
    assert check.run.params == {"files": RENAMED}
    login(client, "root")
    page = client.get("/admin/health").text
    assert "archive vérifiée, sans ces éléments du dossier recuperation" in page
    assert page.count(RENAMED) >= 2  # the last run, and the system alert

    # The host's cron job takes over: the worker's last run says nothing of today's backups.
    instance.mark(automatic, backup_schedule.HOST_DONE)
    assert check_of(automatic, db, database, ctx).state == instance.OK
    (settings.data_dir / backup_schedule.HOST_DONE).unlink()

    (settings.data_dir / RENAMED).rename(settings.data_dir / OTHER)  # name given back
    result = backup_schedule.run(automatic, database, ctx.box, trigger=backup_schedule.MANUAL)
    assert result.left_out == [] and len(alerts_of(database, "backup_incomplete")) == 1
    check = check_of(automatic, db, database, ctx)
    assert check.state == instance.OK and check.run == backup_schedule.OUTCOMES["done"]


def test_files_left_out_never_hide_a_failure(
    settings: Settings,
    database: Database,
    db: Session,
    ctx: Workspace,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each has its own alert: the same kind is not sent twice within 20 hours."""
    automatic = settings.model_copy(
        update={"backup_dir": tmp_path / "backups", "backup_remotes": ("nas:x",)}
    )
    monkeypatch.setattr(offsite, "require_ready", lambda _: None)
    monkeypatch.setattr(offsite, "copy", lambda *_: [offsite.Outcome("nas:x", "denied")])
    put(settings, RENAMED)
    backup_schedule.run(
        settings.model_copy(update={"backup_dir": tmp_path / "b"}), database, ctx.box
    )
    assert len(alerts_of(database, "backup_incomplete")) == 1 and alerts_of(database) == []
    backup_schedule.run(automatic, database, ctx.box, trigger=backup_schedule.MANUAL)
    (alert,) = alerts_of(database)
    assert alert.details["error"] == "Off-site copy: nas:x: denied"
    # Not again the next nights, but a reminder a week later.
    assert len(alerts_of(database, "backup_incomplete")) == 1
    db.execute(
        update(AuditEvent)
        .where(AuditEvent.action == "alert.backup_incomplete")
        .values(at=AuditEvent.at - timedelta(days=8))
    )
    db.commit()
    backup_schedule.run(automatic, database, ctx.box, trigger=backup_schedule.MANUAL)
    assert len(alerts_of(database, "backup_incomplete")) == 2
    assert (backup_schedule.last_status(automatic) or {})["outcome"] == "offsite"
    check = check_of(automatic, db, database, ctx)
    assert check.run is not None and check.run.params == {"files": RENAMED}
    assert "off-site copy failed" in check.run.template


def test_the_guided_setup_reports_too(
    settings: Settings,
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    put(settings, RENAMED)
    monkeypatch.setattr("builtins.input", lambda _: "y")
    backup_cli._setup_first_backup(settings.model_copy(update={"backup_dir": tmp_path / "backups"}))
    out = capsys.readouterr().out
    assert "[ok] Backup verified: " in out and "[warning] " in out and RENAMED in out


# --- Reading and restoring --------------------------------------------------------------------


def with_member(data: bytes, name: str, link: str = "") -> bytes:
    out = io.BytesIO(rewrite_archive(data, lambda _, raw: raw))
    result = io.BytesIO()
    with (
        tarfile.open(fileobj=out) as source,
        tarfile.open(fileobj=result, mode="w:gz") as target,
    ):
        for member in source.getmembers():
            target.addfile(member, source.extractfile(member))
        entry = tarfile.TarInfo(name)
        if link:
            entry.type, entry.linkname = tarfile.SYMTYPE, link
            target.addfile(entry)
        else:
            entry.size = 1
            target.addfile(entry, io.BytesIO(b"x"))
    return result.getvalue()


@pytest.mark.parametrize("name", [RENAMED, "recuperation/loose.bundle", OTHER])
def test_an_unexpected_entry_in_an_archive_is_still_refused(
    settings: Settings, database: Database, tmp_path: Path, name: str
) -> None:
    """A good name that the manifest does not list is refused too."""
    put(settings, GOOD)
    data = with_member(saved(settings)[0], name)
    path = tmp_path / "odd.tar.gz"
    path.write_bytes(data)
    expected = "recovery bundle" if name == OTHER else "Unexpected archive entry"
    with pytest.raises(BackupError, match=expected):
        backup.verify(settings, path)
    with pytest.raises(BackupError, match=expected):
        backup.restore(settings, io.BytesIO(data), force=True)
    path.write_bytes(with_member(saved(settings)[0], name, link="/etc/passwd"))
    with pytest.raises(BackupError, match="Unexpected archive entry"):
        backup.verify(settings, path)


@pytest.fixture
def target(new_database: Callable[[], str], tmp_path: Path) -> Settings:
    """A new server."""
    target = Settings(database_url=new_database(), data_dir=tmp_path / "new")
    target.data_dir.mkdir()
    target.key_file.write_bytes(SecretBox.generate_key())
    return target


def test_a_restore_keeps_what_the_folder_holds(
    settings: Settings, database: Database, target: Settings, tmp_path: Path
) -> None:
    put(settings, GOOD, b"one")
    put(settings, OTHER, b"two")
    data = saved(settings)[0]
    put(target, GOOD, b"one")  # already there, the same
    put(target, RENAMED, b"mine")
    put(target, "recuperation/loose.bundle", b"loose")
    outside = tmp_path / "outside"
    outside.mkdir()
    (target.data_dir / "recuperation" / "linked").symlink_to(outside)
    backup.restore(target, io.BytesIO(data))
    folder = target.data_dir / "recuperation"
    assert {p.relative_to(target.data_dir).as_posix() for p in folder.rglob("*.bundle")} == {
        GOOD,
        OTHER,
        RENAMED,
        "recuperation/loose.bundle",
    }
    assert (target.data_dir / RENAMED).read_bytes() == b"mine"
    assert (target.data_dir / OTHER).read_bytes() == b"two"
    assert (folder / "linked").is_symlink() and list(outside.iterdir()) == []


@pytest.mark.parametrize("what", ["content", "link", "folder", "linked space", "linked root"])
def test_a_restore_refuses_a_conflict_before_touching_anything(
    settings: Settings, database: Database, target: Settings, tmp_path: Path, what: str
) -> None:
    put(settings, GOOD, b"one")
    data = saved(settings)[0]
    key = target.key_file.read_bytes()
    place = target.data_dir / GOOD
    outside = tmp_path / "outside"
    outside.mkdir()
    if what == "content":
        put(target, GOOD, b"another branch")
    elif what == "link":
        place.parent.mkdir(parents=True)
        place.symlink_to(outside / "nothing")
    elif what == "folder":
        place.mkdir(parents=True)
    elif what == "linked space":
        place.parent.parent.mkdir()
        place.parent.symlink_to(outside)
    else:
        place.parent.parent.symlink_to(outside)
    with pytest.raises(BackupError, match="Conflicting local recovery bundle"):
        backup.restore(target, io.BytesIO(data))
    assert target.key_file.read_bytes() == key and list(outside.iterdir()) == []


def test_an_archive_without_bundles_ignores_the_folder(
    settings: Settings, database: Database, target: Settings, tmp_path: Path
) -> None:
    """Made by 1.18: its manifest does not speak of them."""
    import json

    def older(name: str, raw: bytes) -> bytes:
        if name != "manifest.json":
            return raw
        manifest = json.loads(raw)
        assert manifest.pop("recovery") == {}
        return json.dumps(manifest).encode()

    data = rewrite_archive(saved(settings)[0], older)
    put(target, RENAMED, b"mine")
    (target.data_dir / "recuperation" / "linked").symlink_to(tmp_path)
    assert backup.restore(target, io.BytesIO(data)).spaces == 0
    assert (target.data_dir / RENAMED).read_bytes() == b"mine"
