"""Pages verified in the 1.18 format (a date, no digest): the text reviewed is found in the Git
history once, then kept across restarts, without ever answering differently."""

import json
import os
import random
import subprocess
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from synaptane.config import Settings
from synaptane.git.repo import Identity, Repository
from synaptane.services import freshness, git_sync, jobs
from synaptane.services.workspace import Workspace
from synaptane.storage.db import Database
from synaptane.worker.runner import INDEX, Worker
from tests.integration.gitutil import git
from tests.integration.test_freshness import PROXMOX, blob, write
from tests.integration.wikidata import Wiki

DATE = "2026-10-01"


def legacy(text: str, day: str = DATE) -> str:
    return f"---\nowner: alice\nverified: {day}\n---\n{text}"


def restart() -> None:
    freshness._MAPS.clear()
    freshness._METAS.clear()


def saved(ctx: Workspace, wiki: Wiki) -> Path:
    return ctx.extract_path(wiki.infra.id) / "review-references.json"


def seen(ctx: Workspace, wiki: Wiki) -> dict[str, str]:
    return {p: s.state for p, s in freshness.space_states(ctx, wiki.infra).items()}


@pytest.fixture
def walks(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every `git log`: no history can be read without one."""
    found: list[str] = []
    real = Repository._git

    def spy(self: Repository, *args: str, **options: object) -> object:
        if args[0] == "log":
            found.append(" ".join(args))
        return real(self, *args, **options)  # type: ignore[arg-type]

    monkeypatch.setattr(Repository, "_git", spy)
    return found


@pytest.fixture
def pages(db: Session, database: Database, ctx: Workspace, wiki: Wiki) -> Wiki:
    """One page whose verification shows in the history, one imported with its date."""
    write(db, database, ctx, wiki, PROXMOX, legacy(blob(ctx, wiki, PROXMOX)))
    write(db, database, ctx, wiki, "import.md", legacy("# Import\n"))
    restart()
    return wiki


BOTH = {PROXMOX: "verified", "import.md": "unknown"}


def test_a_restart_does_not_read_the_history_again(
    ctx: Workspace, pages: Wiki, walks: list[str]
) -> None:
    assert seen(ctx, pages) == BOTH and walks
    restart()
    walks.clear()
    assert seen(ctx, pages) == BOTH
    text = blob(ctx, pages, PROXMOX)
    assert freshness.file_state(ctx, pages.infra, PROXMOX, text).is_verified
    assert walks == []


def test_the_worker_computes_it_before_the_first_request(
    settings: Settings,
    db: Session,
    database: Database,
    ctx: Workspace,
    pages: Wiki,
    walks: list[str],
) -> None:
    worker = Worker(settings, database, ctx)

    def index() -> None:
        jobs.enqueue(db, INDEX, pages.infra.id)
        db.commit()
        while worker.run_once({INDEX}):
            pass
        restart()
        walks.clear()

    index()
    assert seen(ctx, pages) == BOTH
    assert walks == []
    # Computed in the worker by something that does not save (a routine): saved all the same.
    saved(ctx, pages).unlink()
    freshness.page_metas(ctx.local_repository(pages.infra))
    index()
    assert seen(ctx, pages) == BOTH
    assert walks == []
    # A later change of another page moves the file forward: nothing to compare either.
    write(db, database, ctx, pages, "autre.md", "# Autre\n")
    index()
    assert seen(ctx, pages) == BOTH
    assert walks == []
    # No page in the old format is left: no file either.
    for path in BOTH:
        write(db, database, ctx, pages, path, "# Réécrite\n")
    index()
    assert seen(ctx, pages) == {}
    assert not saved(ctx, pages).exists()


@pytest.mark.parametrize(
    "damage",
    [
        "",
        '{"version": 1, "comm',
        "[]",
        '{"version": 0, "commit": "HEAD", "pages": {"import.md": "x"}}',
        '{"version": 1, "commit": "--all", "pages": {}}',
        '{"version": 1, "commit": "HEAD", "pages": []}',
        '{"version": 1, "commit": "HEAD", "pages": {"import.md": 3, "serveurs/proxmox.md": "z"}}',
        None,
    ],
)
def test_a_damaged_file_is_computed_again(ctx: Workspace, pages: Wiki, damage: str | None) -> None:
    assert seen(ctx, pages) == BOTH
    file = saved(ctx, pages)
    right = json.loads(file.read_text())
    if damage is None:
        file.unlink()
    else:
        head = ctx.local_repository(pages.infra).head() or ""
        file.write_text(damage.replace("HEAD", head))
    restart()
    assert seen(ctx, pages) == BOTH
    assert json.loads(file.read_text()) == right
    assert [p.name for p in file.parent.glob(".review*")] == []


def test_a_file_that_cannot_be_written_is_not_an_error(
    ctx: Workspace, pages: Wiki, monkeypatch: pytest.MonkeyPatch
) -> None:
    from synaptane.services import extraction

    def full(path: Path, value: object) -> None:
        raise OSError("No space left on device")

    monkeypatch.setattr(extraction, "write_json", full)
    assert seen(ctx, pages) == BOTH
    assert not saved(ctx, pages).exists()


def test_only_the_changed_pages_are_read_again(
    db: Session, database: Database, ctx: Workspace, pages: Wiki, walks: list[str]
) -> None:
    assert seen(ctx, pages) == BOTH
    clone = ctx.clone_path(pages.infra.id)
    # A copy and a move are other pages: neither takes the reference saved for the first.
    text = blob(ctx, pages, PROXMOX)
    write(db, database, ctx, pages, "copie.md", text)
    git(clone, "mv", "content/import.md", "content/deplacee.md")
    git(clone, "commit", "-qm", "Déplacée")
    write(db, database, ctx, pages, PROXMOX, text.replace("2h", "18h"))
    restart()
    walks.clear()
    states = seen(ctx, pages)
    fresh = _from_scratch(ctx, pages)
    assert states == fresh and states[PROXMOX] == "modified"
    assert set(states) == {PROXMOX, "copie.md", "deplacee.md"}
    assert set(json.loads(saved(ctx, pages).read_text())["pages"]) == set(states)  # pruned
    # Another page changes: compared once with the saved commit, no page is walked again.
    write(db, database, ctx, pages, "autre.md", "# Autre\n")
    restart()
    walks.clear()
    assert seen(ctx, pages) == states
    assert len(walks) == 1 and ".." in walks[0]


def _from_scratch(ctx: Workspace, wiki: Wiki) -> dict[str, str]:
    file = saved(ctx, wiki)
    kept = file.read_text()
    file.unlink()
    restart()
    states = seen(ctx, wiki)
    file.write_text(kept)
    restart()
    return states


def test_a_rewritten_history_is_read_again(
    database: Database, ctx: Workspace, wiki: Wiki, walks: list[str]
) -> None:
    """Force push that squashes the verification with the creation: the evidence is gone."""
    text = wiki.remote.read(f"content/{PROXMOX}")
    assert text is not None
    wiki.remote.push({f"content/{PROXMOX}": legacy(text)})
    git_sync.run_sync(database, ctx, wiki.infra.id)
    assert seen(ctx, wiki) == {PROXMOX: "verified"}
    work = wiki.remote.work
    git(work, "checkout", "-q", "--orphan", "neuf")
    git(work, "commit", "-qm", "Historique réécrit")
    git(work, "push", "-q", "--force", "origin", "HEAD:main")
    git_sync.run_sync(database, ctx, wiki.infra.id)
    assert blob(ctx, wiki, PROXMOX) == legacy(text)  # same blob, same path
    assert seen(ctx, wiki) == {PROXMOX: "unknown"}
    restart()
    assert seen(ctx, wiki) == {PROXMOX: "unknown"}


@pytest.mark.parametrize("restarted", [False, True])
def test_a_branch_set_back_is_read_again(ctx: Workspace, pages: Wiki, restarted: bool) -> None:
    """The commits that proved a verification are dropped: same path, same text, and no commit
    left touches the page."""
    clone = ctx.clone_path(pages.infra.id)
    page = clone / "content" / "import.md"
    dated = page.read_text()
    for text in ("# Import\n", dated):  # the date removed, then put: now it shows
        page.write_text(text)
        git(clone, "commit", "-qam", "Date")
    assert seen(ctx, pages) == {**BOTH, "import.md": "verified"}
    git(clone, "reset", "-q", "--hard", "HEAD~2")
    git(clone, "commit", "-q", "--allow-empty", "-m", "Autre chose")
    if restarted:
        restart()
    assert page.read_text() == dated
    assert seen(ctx, pages) == BOTH


@pytest.mark.parametrize("restarted", [False, True])
def test_a_merge_settled_by_hand_is_read_again(
    ctx: Workspace, pages: Wiki, restarted: bool
) -> None:
    """It can change the date of a page, and no other commit says so."""
    clone = ctx.clone_path(pages.infra.id)
    assert seen(ctx, pages) == BOTH
    git(clone, "checkout", "-q", "-b", "cote")
    git(clone, "commit", "-q", "--allow-empty", "-m", "Ailleurs")
    git(clone, "checkout", "-q", "main")
    git(clone, "commit", "-q", "--allow-empty", "-m", "Ici")
    git(clone, "merge", "-q", "--no-commit", "cote")
    page = clone / "content" / PROXMOX
    page.write_text(page.read_text().replace(DATE, "2026-10-09"))
    git(clone, "commit", "-qam", "Fusion")
    if restarted:
        restart()
    assert seen(ctx, pages) == {PROXMOX: "unknown", "import.md": "unknown"}


def test_a_merge_that_keeps_our_text_is_read_again(ctx: Workspace, pages: Wiki) -> None:
    """Its other branch brings versions of the page, which Git walks too."""
    clone = ctx.clone_path(pages.infra.id)
    assert seen(ctx, pages) == BOTH
    git(clone, "checkout", "-q", "-b", "cote", "HEAD~2")
    (clone / "content" / PROXMOX).write_text("# Autre branche\n")
    git(clone, "commit", "-qam", "Côté")
    git(clone, "checkout", "-q", "main")
    git(clone, "merge", "-q", "-s", "ours", "-m", "Fusion", "cote")
    in_memory = seen(ctx, pages)
    restart()
    assert seen(ctx, pages) == in_memory == _from_scratch(ctx, pages)


def test_two_spaces_never_share_a_reference(
    ctx: Workspace, pages: Wiki, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same path, same blob, another history: unknown there, verified here."""
    clone = ctx.clone_path(pages.other.id)
    page = clone / "content" / PROXMOX
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(blob(ctx, pages, PROXMOX))
    git(clone, "add", "-A")
    git(clone, "commit", "-qm", "Import")
    for _ in range(2):
        assert seen(ctx, pages) == BOTH
        assert freshness.space_states(ctx, pages.other)[PROXMOX].state == "unknown"
        restart()


def test_an_answer_given_while_head_moves_is_not_kept(
    db: Session,
    database: Database,
    ctx: Workspace,
    wiki: Wiki,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The walk of a renamed page follows HEAD: a commit made meanwhile must not leave the
    page unknown until the next restart, nor in the file."""
    clone = ctx.clone_path(wiki.infra.id)
    git(clone, "mv", f"content/{PROXMOX}", "content/pve.md")
    page = clone / "content" / "pve.md"
    page.write_text(legacy(page.read_text()))
    git(clone, "commit", "-qam", "Déplacée et vérifiée")
    real = freshness.history_texts

    def during(repo: Repository, path: str):  # type: ignore[no-untyped-def]
        monkeypatch.setattr(freshness, "history_texts", real)
        git(clone, "commit", "-q", "--allow-empty", "-m", "Pendant ce temps")
        yield from real(repo, path)

    monkeypatch.setattr(freshness, "history_texts", during)
    assert seen(ctx, wiki) == {"pve.md": "unknown"}
    assert seen(ctx, wiki) == {"pve.md": "verified"}
    restart()
    assert seen(ctx, wiki) == {"pve.md": "verified"}


# --- One walk for all the pages ---------------------------------------------------------------


class History:
    """Random history of a few pages: verified, edited, moved, copied, deleted, recreated,
    unreadable, merged, with clocks that disagree."""

    def __init__(self, path: Path, seed: int) -> None:
        self.path = path
        self.random = random.Random(seed)
        self.content = path / "content"
        self.content.mkdir(parents=True)
        self.clock = 1_700_000_000
        self.commits = 0
        self.git("init", "-q", "-b", "main")
        self.names = [f"p{n}.md" for n in range(6)]
        for name in self.names[:4]:
            (self.content / name).write_text(f"# {name}\n\nTexte de {name}, assez long.\n" * 4)
        (self.content / "p4.md").write_text(legacy("# Importée au premier commit\n"))
        self.commit()

    def git(self, *args: str) -> None:
        self.clock += self.random.randint(-90, 200)
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.path),
            "GIT_CONFIG_NOSYSTEM": "1",
            **{f"GIT_{who}_NAME": "A" for who in ("AUTHOR", "COMMITTER")},
            **{f"GIT_{who}_EMAIL": "a@x" for who in ("AUTHOR", "COMMITTER")},
            **{f"GIT_{who}_DATE": f"{self.clock} +0000" for who in ("AUTHOR", "COMMITTER")},
        }
        subprocess.run(["git", *args], cwd=self.path, env=env, check=True, capture_output=True)

    def commit(self) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "x")
        self.commits += 1

    def step(self) -> None:
        there = sorted(p.name for p in self.content.iterdir())
        free = [n for n in self.names if n not in there]
        page = self.content / self.random.choice(there)
        text = page.read_bytes().decode("utf-8", "replace")
        action = self.random.choice(
            ["verify"] * 5
            + ["edit"] * 3
            + ["digest", "unverify", "move", "copy", "delete", "create", "binary", "merge"]
        )
        if action == "verify":
            day = f"2026-10-0{self.random.randint(1, 3)}"
            text = freshness.update_front_matter(text, {"verified": day})
        elif action == "unverify":
            text = freshness.without_verification(text)
        elif action == "digest":
            digest = self.random.choice([freshness.fingerprint(text), "abc", None])
            text = freshness.update_front_matter(text, {freshness.DIGEST: digest})
        elif action == "edit":
            text += f"Ligne {self.random.randint(0, 3)}.\n"
        elif action == "create" and free:
            page, text = self.content / free[0], legacy(f"# {free[0]}\n")
        elif action in ("move", "copy") and free:
            target = self.content / free[0]
            if self.random.random() < 0.5:
                text = freshness.update_front_matter(text, {"verified": DATE})
            if action == "move":
                page.unlink()
            page = target
        elif action == "delete" and len(there) > 2:
            page.unlink()
            self.commit()
            return
        elif action == "binary":
            page.write_bytes(legacy("# ").encode() + b"\xff\xfe\n")
            self.commit()
            return
        elif action == "merge" and self.commits > 2:
            self.git("checkout", "-q", "-B", "cote", "HEAD~1")
            for name in ("p0.md", "p1.md"):
                if (self.content / name).exists():
                    (self.content / name).write_text(legacy(f"# Côté {self.clock % 5}\n"))
            self.commit()
            self.git("checkout", "-q", "main")
            self.git("merge", "-q", "-s", "ours", "-m", "m", "cote")
            return
        page.write_text(text)
        self.commit()


@pytest.mark.parametrize("seed", range(int(os.environ.get("REFERENCE_SEEDS", "4"))))
def test_the_common_walk_answers_like_the_walk_of_each_page(
    tmp_path: Path, seed: int, walks: list[str]
) -> None:
    history = History(tmp_path / "depot", seed)
    repo = Repository(history.path, "", "main", Identity("S", "s@x"))
    compared = 0
    for _ in range(12):
        for _ in range(4):
            history.step()
        restart()
        head = repo.head()
        assert head is not None
        # No version saved, no commit known: the fields only.
        metas = {
            b.path.removeprefix("content/"): freshness.read_meta(
                (repo.blob(b.path) or b"").decode("utf-8", "replace")
            )
            for b in repo.files("content")
        }
        old = {p: m for p, m in metas.items() if m.legacy}
        walks.clear()
        together = freshness._recover_together(repo, head, old)
        assert len(walks) == 1
        for path, reference in together.items():
            assert reference == freshness._recover(repo, path, old[path]), (seed, path)
            compared += 1
    assert compared > 5


def test_many_pages_cost_a_few_processes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    history = History(tmp_path / "depot", 0)
    for n in range(130):
        (history.content / f"n{n}.md").write_text(f"# {n}\n")
    history.commit()
    for start in (0, 65):
        for n in range(start, start + 65):
            (history.content / f"n{n}.md").write_text(legacy(f"# {n}\n"))
        history.commit()
    repo = Repository(history.path, "", "main", Identity("S", "s@x"))
    calls: list[object] = []
    real = subprocess.run

    def counted(*args: object, **options: object) -> object:
        calls.append(args[0])
        return real(*args, **options)  # type: ignore[call-overload]

    monkeypatch.setattr(subprocess, "run", counted)
    states = freshness.states(repo, "", date(2026, 10, 2))
    assert sum(s.is_verified for s in states.values()) == 130
    assert states["p4.md"].state == "unknown"  # created by the first commit: nothing before
    assert len(calls) < 15
