"""Undoing a tidy run for some pages only (the whole run: `tidy.revert`).

Each chosen page goes back to its state before the run, in a single commit in the person's
name: a created page is removed, an edited or deleted one comes back as it was, a moved one
returns to its former path. A page changed since the run is refused: its history restores it
by hand, without losing the later change.

A note the run filed comes back to the inbox once every page it was integrated into is
undone: brought back sooner, the next run would write it again into the pages kept.
"""

from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC
from pathlib import PurePosixPath
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from synaptane.core.access import Action, require
from synaptane.core.errors import conflict, invalid, not_found
from synaptane.git.repo import Repository
from synaptane.services import Actor, audit, jobs, tidy_journal
from synaptane.services import checks as team_checks
from synaptane.services.content import writable
from synaptane.services.inbox import CONTENT_DIR, INBOX_DIR, attachments_dir, parse_front_matter
from synaptane.services.tidy_tools import Op
from synaptane.services.workspace import Workspace, author_identity, trailers
from synaptane.storage.db import Database
from synaptane.storage.models import Space, TidyRun

PREFIX = CONTENT_DIR + "/"
STATUS = {"A": "created", "M": "edited", "D": "deleted", "R": "moved"}


@dataclass(frozen=True)
class RunPage:
    """A page the run changed. `path`: where the run left it (the deleted page for a
    deletion), relative to content/; `old`: its former path, for a move."""

    path: str
    status: str  # created, edited, deleted, moved
    old: str
    state: str  # undoable; changed (since the run: refused); undone


@dataclass(frozen=True)
class Note:
    """A note the run filed: its title, its files in the inbox, the pages it went into."""

    title: str
    files: tuple[str, ...]
    pages: tuple[str, ...]
    attachments: dict[str, str] = field(default_factory=dict)
    ambiguous: bool = False
    discarded: dict[str, str] = field(default_factory=dict)  # attachment not filed → reason


@dataclass(frozen=True)
class Receipt:
    """A filing in the space of the original note. No text from deleted notes."""

    note: Note
    run: UUID
    commit: str
    status: str
    undone: tuple[str, ...]


@dataclass(frozen=True)
class Undone:
    commit: str | None
    pages: list[str]
    notes_back: list[str]  # titles of the notes back in the inbox
    notes_kept: list[tuple[str, tuple[str, ...]]]  # (title, pages still holding it)


def find_run(session: Session, space: Space, run_id: UUID) -> TidyRun:
    record = session.get(TidyRun, run_id)
    if record is None or record.space_id != space.id or not record.commit:
        raise not_found("Run not found.")
    return record


def _shas(repo: Repository, rev: str) -> dict[str, str]:
    """Digest of each file of content/ and of the inbox at `rev`, in one call each."""
    return {b.path: b.sha for prefix in (CONTENT_DIR, INBOX_DIR) for b in repo.files(prefix, rev)}


def moves(pages: list[RunPage]) -> dict[str, str]:
    """Paths of the repository an undo puts moved pages back to, and where they are now (what
    the team checks compare them with)."""
    return {PREFIX + p.old: PREFIX + p.path for p in pages if p.old}


def _pages(repo: Repository, commit: str) -> list[RunPage]:
    # Git sees a filed attachment as a rename from the inbox. Inside the wiki it is
    # a creation: the inbox files are restored separately, with their own note.
    parent = f"{commit}^"
    return page_states(repo, parent, commit, repo.changes_between(parent, commit, CONTENT_DIR))


def page_states(
    repo: Repository, start: str, end: str, changes: list[tuple[str, str, str]]
) -> list[RunPage]:
    """The pages among `changes` (made from `start` to `end`), each with whether it can still
    be put back as at `start`: unchanged since `end`, or already back."""
    before, after, now = _shas(repo, start), _shas(repo, end), _shas(repo, "HEAD")
    pages = []
    for status, path, old in changes:
        if not path.startswith(PREFIX):
            continue
        paths = (path, old) if old else (path,)
        if all(now.get(p) == before.get(p) for p in paths):
            state = "undone"
        elif all(now.get(p) == after.get(p) for p in paths):
            state = "undoable"
        else:
            state = "changed"
        pages.append(
            RunPage(
                path[len(PREFIX) :],
                STATUS.get(status, "edited"),
                old[len(PREFIX) :] if old else "",
                state,
            )
        )
    return sorted(pages, key=lambda p: p.path)


def run_pages(
    session: Session, actor: Actor, ws: Workspace, space: Space, run_id: UUID
) -> tuple[TidyRun, list[RunPage]]:
    """The run and the pages it changed, with what can still be undone."""
    require(actor.access, Action.READ_SPACE, org_id=space.org_id, space_id=space.id)
    record = find_run(session, space, run_id)
    return record, _pages(ws.local_repository(space), str(record.commit))


def filed_notes(repo: Repository, record: TidyRun) -> list[Note]:
    """Match by immutable inbox name. Old logs can only identify a title uniquely."""
    commit = str(record.commit)
    parent = f"{commit}^"
    by_id: dict[str, dict[str, object]] = {}
    legacy: dict[str, list[tidy_journal.Operation]] = {}
    for entry in record.operations or []:
        operation = tidy_journal.operation(entry)
        if operation.op != Op.FILED:
            continue
        if note_id := entry.get("note_id"):
            by_id[str(note_id)] = entry
        else:
            legacy.setdefault(operation.path, []).append(operation)
    removed = [p for s, p, _ in repo.changes_between(parent, commit, INBOX_DIR) if s == "D"]
    titles = {}
    for path in removed:
        if str(PurePosixPath(path).parent) == INBOX_DIR and path.endswith(".md"):
            fields, _ = parse_front_matter(
                (repo.blob(path, parent) or b"").decode("utf-8", "replace")
            )
            titles[path] = str(fields.get("title") or "")
    counts = Counter(titles.values())
    notes = []
    for path, title in titles.items():
        folder = attachments_dir(path) + "/"
        files = (path, *(p for p in removed if p.startswith(folder)))
        if matched := by_id.get(PurePosixPath(path).name):
            attachments, discarded = matched.get("attachments"), matched.get("discarded")
            notes.append(
                Note(
                    title,
                    files,
                    tidy_journal.operation(matched).pages,
                    dict(attachments) if isinstance(attachments, dict) else {},
                    discarded=dict(discarded) if isinstance(discarded, dict) else {},
                )
            )
        elif old := legacy.get(title):
            candidates = tuple(dict.fromkeys(p for op in old for p in op.pages))
            notes.append(
                Note(title, files, candidates, ambiguous=counts[title] > 1 or len(old) > 1)
            )
    return notes


def receipt(
    session: Session, actor: Actor, ws: Workspace, space: Space, name: str, *, pending: bool
) -> Receipt | None:
    """Resolve the original link after filing or undo. Restrict both Git and SQL to this space."""
    require(actor.access, Action.READ_SPACE, org_id=space.org_id, space_id=space.id)
    if "/" in name or not name.endswith(".md") or name.startswith("."):
        return None
    repo = ws.local_repository(space)
    path = f"{INBOX_DIR}/{name}"
    # A returned note's previous change was the filing. Do not follow a moved or
    # deleted note into another space, or reveal an older incarnation of this path.
    history = repo.history(path, limit=2 if pending else 1)
    if len(history) <= int(pending):
        return None
    commit = history[int(pending)].sha
    record = session.scalar(
        select(TidyRun).where(TidyRun.space_id == space.id, TidyRun.commit == commit)
    )
    if record is None:
        return None
    for note in filed_notes(repo, record):
        if note.files[0] != path:
            continue
        undone = tuple(
            p.path for p in _pages(repo, commit) if p.state == "undone" and p.path in note.pages
        )
        status = "returned" if pending else "partially_undone" if undone else "filed"
        return Receipt(note, record.id, commit, "ambiguous" if note.ambiguous else status, undone)
    return None


def undo_pages(
    session: Session,
    database: Database,
    actor: Actor,
    ws: Workspace,
    space: Space,
    run_id: UUID,
    paths: list[str],
    *,
    source: str = "web",
) -> Undone:
    """Puts the chosen pages (relative to content/) back as they were before the run
    (contributor: the same changes could be made by hand)."""
    require(actor.access, Action.CONTRIBUTE_SPACE, org_id=space.org_id, space_id=space.id)
    record = find_run(session, space, run_id)
    if record.reverted_at:
        raise invalid("This run has already been undone.")
    wanted = {p.strip().strip("/") for p in paths if p.strip()}
    if not wanted:
        raise invalid("Choose the pages to undo.")
    commit = str(record.commit)
    with writable(session, database, actor, ws, space) as repo:
        pages = _pages(repo, commit)
        known = {p.path for p in pages}
        if unknown := sorted(wanted - known):
            raise invalid("Not changed by this run: {paths}.", paths=", ".join(unknown))
        chosen = [p for p in pages if p.path in wanted]
        if changed := [p.path for p in chosen if p.state == "changed"]:
            raise conflict(
                "Changed since the run: {paths}. Restore them from their history instead.",
                paths=", ".join(changed),
            )
        todo = [p for p in chosen if p.state == "undoable"]
        if not todo:
            raise invalid("These pages are already undone.")
        parent = f"{commit}^"
        files: dict[str, bytes | None] = {}
        for page in todo:
            for path in filter(None, (page.path, page.old)):
                files[PREFIX + path] = repo.blob(PREFIX + path, parent)
        undone = {p.path for p in pages if p.state == "undone"} | {p.path for p in todo}
        back, kept = [], []
        for note in filed_notes(repo, record):
            affected = set(note.pages) & known
            if not affected & {p.path for p in todo}:
                continue  # not concerned by this undo
            if note.ambiguous and not affected <= undone:
                raise conflict(
                    "Several older notes are named “{title}”. Select all their pages together "
                    "or exclude them from this undo: {paths}.",
                    title=note.title,
                    paths=", ".join(sorted(affected)),
                )
            if affected <= undone and repo.blob_sha(note.files[0]) is None:
                files |= {path: repo.blob(path, parent) for path in note.files}
                back.append(note.title)
            else:
                if set(note.attachments.values()) & wanted and not affected <= undone:
                    raise conflict(
                        "To bring back attachments of “{title}”, also select: {paths}.",
                        title=note.title,
                        paths=", ".join(sorted(affected - undone)),
                    )
                kept.append((note.title, tuple(p for p in note.pages if p in affected - undone)))
        # As a restore: a team `block` check refuses what the undo would bring back.
        team_checks.guard(repo, files, moves(todo))
        started = record.started_at.astimezone(UTC)
        message = (
            f"Undo the tidy-up of {started:%Y-%m-%d %H:%M} for "
            + (todo[0].path if len(todo) == 1 else f"{len(todo)} pages")
            + trailers(source, actor.via)
        )
        sha = repo.commit_changes(files, author_identity(actor.user, ws.committer), message)
    jobs.enqueue(session, "sync", space.id)
    jobs.enqueue(session, "index", space.id)
    audit(session, actor, "tidy.pages_undone", space=space, run=str(run_id), count=len(todo))
    return Undone(sha, [p.path for p in todo], back, kept)
