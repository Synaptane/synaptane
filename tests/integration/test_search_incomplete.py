"""`incomplete` announces what paging cannot reach, never a mere next page."""

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from synaptane.services import search, semantic
from synaptane.services.workspace import Workspace
from synaptane.storage.db import Database
from synaptane.storage.models import Space
from tests.integration import test_mcp
from tests.integration.conftest import token_for
from tests.integration.test_mcp import Live, mcp_calls
from tests.integration.test_scoped_search_pdf import commit
from tests.integration.test_semantic import ConceptEmbedder, enable, index
from tests.integration.wikidata import Wiki

server = test_mcp.live


def write(root: Path, folder: str, pages: dict[str, str]) -> None:
    (root / "content" / folder).mkdir(exist_ok=True)
    for name, text in pages.items():
        (root / "content" / folder / name).write_text(text)
    commit(root)


def paged(server: Live, token: str, **query: Any) -> list[dict[str, Any]]:
    """Every page of an MCP search, following `next_offset`."""
    answers: list[dict[str, Any]] = []
    offset: int | None = 0
    while offset is not None:
        [(error, answer)] = mcp_calls(server, token, ("search", {**query, "offset": offset}))
        assert not error
        answers.append(json.loads(answer))
        offset = answers[-1].get("next_offset")
    return answers


def found(answers: list[dict[str, Any]]) -> list[str]:
    return [hit["id"] for answer in answers for hit in answer["results"]]


def test_a_next_page_is_not_a_cut(server: Live, db: Session) -> None:
    """The last files of the first ranking gain a lot from their title: the pages must still
    follow each other, without a hit lost or repeated."""
    alice = token_for(server.database, "alice")
    space = db.scalar(select(Space).where(Space.slug == "infra"))
    assert space is not None and server.ws
    pages = {f"p{i:02}.md": f"# Page {i}\n\nzephyr zephyr\n" for i in range(30)}
    pages |= {f"q{i:02}.md": "# Zephyr\n\nzephyr mot mot mot mot\n" for i in range(10)}
    write(server.ws.clone_path(space.id), "vents", pages)
    whole = {f"acme/infra/vents/{name}" for name in pages}

    answers = paged(server, alice, query="zephyr", limit=7)
    assert len(answers) == 6 and not any("incomplete" in a for a in answers)
    assert len(found(answers)) == 40 and set(found(answers)) == whole
    assert [a.get("total") for a in answers] == [None] * 5 + [40]
    exact = paged(server, alice, query="zephyr", limit=20)  # the last page is full
    assert found(exact) == found(answers) and exact[-1]["total"] == 40

    # A brief reads the best pages only, and says nothing of a cut.
    [(_, brief), (_, nothing)] = mcp_calls(
        server, alice, ("brief", {"topic": "zephyr"}), ("brief", {"topic": "introuvable"})
    )
    assert brief.startswith("8 page(s)") and "ncomplete" not in brief
    assert "say that the spaces do not cover it" in nothing


def test_rest_reports_only_what_a_larger_limit_cannot_reach(
    client: TestClient, db: Session, database: Database, ctx: Workspace, wiki: Wiki
) -> None:
    root = {"Authorization": f"Bearer {token_for(database, 'root')}"}

    def ask(limit: int) -> tuple[int, str | None]:
        answer = client.get("/api/v1/search", params={"q": "zephyr", "limit": limit}, headers=root)
        return len(answer.json()), answer.headers.get("X-Search-Incomplete")

    def add(space: Space, start: int, end: int) -> None:
        pages = {f"{i}.md": "# Vent\n\nzephyr\n" for i in range(start, end)}
        write(ctx.clone_path(space.id), "vents", pages)

    add(wiki.infra, 0, 60)
    add(wiki.other, 0, 40)
    for limit in (5, 20, 100):  # 100 results, all within reach
        assert ask(limit) == (limit, None)
    add(wiki.other, 40, 41)
    for limit in (5, 20, 100):  # the 101st is not, whatever the limit
        assert ask(limit) == (limit, "results")


def test_a_space_with_more_candidates_than_ranked_is_cut(
    db: Session, ctx: Workspace, wiki: Wiki
) -> None:
    def ask(count: int) -> set[str]:
        pages = {f"{i}.md": "# Vent\n\nzephyr\n" for i in range(count)}
        write(ctx.clone_path(wiki.infra.id), "vents", pages)
        incomplete: set[str] = set()
        search.search(db, wiki.alice, ctx, "zephyr", limit=5, incomplete=incomplete)
        return incomplete

    assert ask(search.MAX_HITS_PER_SPACE) == set()
    assert ask(search.MAX_HITS_PER_SPACE + 1) == {"results"}


@pytest.mark.parametrize(
    ("pages", "cut"),
    [
        # An ordinary space: far more passages than read, one page on the topic.
        ({"nas.md": 1}, False),
        # Five pages are suggested by meaning at most: a sixth one, as close, is left out.
        ({f"{i}.md": 1 for i in range(5)}, False),
        ({f"{i}.md": 1 for i in range(6)}, True),
        # A long document fills the passages read, alone on the topic, or hiding another page.
        ({"long.md": 50}, False),
        ({"long.md": 50, "nas.md": 1}, True),
    ],
)
def test_meaning_is_cut_only_when_a_close_page_is_left_out(
    db: Session,
    database: Database,
    ctx: Workspace,
    wiki: Wiki,
    pages: dict[str, int],
    cut: bool,
) -> None:
    root = ctx.clone_path(wiki.infra.id)
    (root / "content/serveurs/proxmox.md").write_text("# Accueil\n\nBonjour.\n")
    write(root, "divers", {f"{i}.md": f"# Note {i}\n\nRien.\n" for i in range(60)})
    section = "## Partie\n\nvzdump\n\n"
    write(root, "guide", {n: "# Guide\n\n" + section * count for n, count in pages.items()})
    enable(db, ctx, wiki)
    model = ConceptEmbedder()
    index(database, ctx, wiki, model)
    assert semantic.stats(db, wiki.infra.id)[1] > semantic.SEARCH_CHUNKS

    def ask(text: str) -> tuple[list[str], set[str]]:
        incomplete: set[str] = set()
        hits = search.search(db, wiki.alice, ctx, text, embedder=model, incomplete=incomplete)
        return [h.match for h in hits], incomplete

    matches, incomplete = ask("backup")  # no word in common with these pages
    assert set(matches) == {"meaning"} and incomplete == ({"semantic"} if cut else set())
    # Found by words as well, no page is left out.
    matches, incomplete = ask("vzdump")
    assert len(matches) == len(pages) and incomplete == set()
    # Nothing resembles this question: meaning adds nothing, so it hides nothing either.
    assert ask("introuvable") == ([], set())
