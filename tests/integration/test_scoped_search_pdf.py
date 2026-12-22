"""Scoped search before ranking limits, and PDF page citations through the public interfaces."""

import io
import json
from pathlib import Path

import pypdfium2 as pdfium
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from synaptane import cli
from synaptane.config import Settings
from synaptane.core.errors import SynaptaneError
from synaptane.services import extraction, search
from synaptane.services.workspace import Workspace
from synaptane.storage.db import Database
from synaptane.storage.models import Space
from tests.integration import test_mcp
from tests.integration.conftest import token_for
from tests.integration.gitutil import git
from tests.integration.test_extraction_bounds import manifest, put, run
from tests.integration.test_mcp import Live, mcp_calls
from tests.integration.test_semantic import ConceptEmbedder, enable, index
from tests.integration.test_web import csrf, login
from tests.integration.wikidata import Wiki, native_pdf
from tests.unit.test_extract import blank_pdf, fake_tesseract

server = test_mcp.live


def commit(root: Path) -> None:
    git(root, "add", "content")
    git(root, "commit", "-qm", "Documents")


def test_mcp_filters_before_ranking(
    server: Live,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alice = token_for(server.database, "alice")
    space = db.scalar(select(Space))
    assert space is not None and server.ws
    root = server.ws.clone_path(space.id)
    archive, guide = root / "content/archives", root / "content/guide"
    archive.mkdir()
    guide.mkdir()
    (guide / "nas.md").write_text("# NAS\n\nLa sauvegarde se fait ici.\n")
    query: dict[str, object] = {"query": "sauvegarde", "mode": "text", "path": "guide/"}
    start = 0
    for end in (59, 60, 600):
        for i in range(start, end):
            (archive / f"sauvegarde-{i}.md").write_text("# Sauvegarde\n\nsauvegarde " * 5)
        commit(root)
        start = end
        [(error, answer)] = mcp_calls(server, alice, ("search", query))
        assert not error
        data = json.loads(answer)
        assert data["total"] == 1 and data["results"][0]["path"] == "guide/nas.md"
    (guide / "bis.md").write_text("# Sauvegarde\n\nLa sauvegarde se fait là.\n")
    commit(root)
    page = {**query, "limit": 1}
    calls = mcp_calls(
        server,
        alice,
        ("search", page),
        ("search", {**page, "offset": 1}),
        ("search", {**query, "path": "archives", "offset": 59}),
    )
    first, second, cut = (json.loads(answer) for _, answer in calls)
    assert first["next_offset"] == 1 and second["total"] == 2
    assert {data["results"][0]["path"] for data in (first, second)} == {
        "guide/nas.md",
        "guide/bis.md",
    }
    assert "results" in cut["incomplete"] and "total" not in cut
    monkeypatch.setattr(search, "HISTORY_LIMIT", 1)
    [(error, answer)] = mcp_calls(
        server, alice, ("search", {**query, "since": "2000-01-01", "path": ""})
    )
    data = json.loads(answer)
    assert not error and data["incomplete"] == ["history"] and "total" not in data
    assert [h["path"] for h in data["results"]] == ["guide/bis.md"]


def test_hybrid_scope_and_permissions(
    ctx: Workspace,
    db: Session,
    database: Database,
    wiki: Wiki,
) -> None:
    root = ctx.clone_path(wiki.infra.id)
    for folder in ("guide_%", "guidexx"):
        (root / "content" / folder).mkdir()
    for i in range(60):
        (root / "content/guidexx" / f"{i}.md").write_text("# Backup\n\nBackup backup")
    (root / "content/guide_%/nas.md").write_text("# NAS\n\nSauvegarde.")
    commit(root)
    enable(db, ctx, wiki)
    model = ConceptEmbedder()
    index(database, ctx, wiki, model)
    [hit] = search.search(
        db, wiki.alice, ctx, "backup", folder="guide_%", since="2000-01-01", embedder=model
    )
    assert hit.path == "guide_%/nas.md" and hit.match == "meaning"
    with pytest.raises(SynaptaneError, match="not found"):
        search.search(
            db,
            wiki.alice,
            ctx,
            "backup",
            folder="guide_%",
            addresses=["acme/autre"],
            since="2000-01-01",
            embedder=model,
        )


def long_pdf() -> bytes:
    pdf = pdfium.PdfDocument.new()
    pdf.import_pages(
        pdfium.PdfDocument(native_pdf("The first chapter of this book.")), pages=[0] * 500
    )
    pdf.import_pages(pdfium.PdfDocument(native_pdf("Terminus. Kubernetes is here.")))
    out = io.BytesIO()
    pdf.save(out)
    pdf.close()
    return out.getvalue()


def test_pdf_coverage_resume_and_citations(
    client: TestClient,
    wiki: Wiki,
    db: Session,
    database: Database,
    ctx: Workspace,
) -> None:
    sha = put(db, database, ctx, wiki, "book.pdf", long_pdf())
    assert run(ctx, wiki) == (1, 0)
    entry = manifest(ctx, wiki).get("content/book.pdf")
    assert entry and entry.status == extraction.PARTIAL
    enable(db, ctx, wiki)
    model = ConceptEmbedder()
    index(database, ctx, wiki, model)
    login(client, "alice")
    url = "/o/acme/infra/p/book.pdf"
    html = client.get(url).text
    assert "500 pages sur 501" in html and "Reprendre l’extraction du PDF" in html
    assert "incomplets" in client.get("/search?q=Terminus").text
    headers = {"Authorization": "Bearer " + token_for(database, "alice")}
    api = "/api/v1/search?q=Terminus&mode=text&path=book.pdf"
    empty = client.get(api, headers=headers)
    assert empty.json() == [] and empty.headers["X-Search-Incomplete"] == "pdf"
    response = client.post(
        "/o/acme/infra/-/pdf/resume",
        data={"csrf": csrf(client), "path": "book.pdf", "sha": sha},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert run(ctx, wiki) == (1, 0)
    assert run(ctx, wiki) == (0, 0)
    assert index(database, ctx, wiki, model) == (1, 0)
    [hit] = search.search(db, wiki.alice, ctx, "pods", folder="book.pdf", embedder=model)
    assert hit.match == "meaning" and hit.pdf_page == 501
    [result] = client.get(api, headers=headers).json()
    assert result["pdf_page"] == 501 and result["snippets"][0]["origin"] == "text"
    assert result["pdf_coverage"]["read"] == 501 and result["url"].endswith("?pdf_page=501")
    assert "book.pdf?pdf_page=501" in client.get("/search?q=Terminus").text
    html = client.get(url + "?pdf_page=501").text
    assert "book.pdf#page=501" in html and "Terminus" in html and "first chapter" not in html


def test_pdf_mcp_and_cli_resume(
    server: Live,
    db: Session,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alice = token_for(server.database, "alice")
    space = db.scalar(select(Space))
    assert space and server.ws
    ws = server.ws
    root = ws.clone_path(space.id)
    (root / "content/book.pdf").write_bytes(long_pdf())
    commit(root)
    repo = ws.local_repository(space)
    extraction.update_index(ws, space.id, repo)
    file: dict[str, object] = {"space": "acme/infra", "path": "book.pdf"}
    calls = mcp_calls(
        server,
        alice,
        ("read", file),
        ("brief", {"topic": "Terminus"}),
        ("search", {"query": "Terminus"}),
    )
    assert '"missing": "501"' in calls[0][1] and "incomplete" in calls[1][1]
    assert json.loads(calls[2][1])["incomplete"] == ["pdf"]
    monkeypatch.setattr(cli, "_settings", lambda args: settings)
    assert cli.main(["reindex", "--resume-pdf", "book.pdf"]) == 1
    assert cli.main(["reindex", "--space", "acme/infra", "--resume-pdf", "book.pdf"]) == 0
    extraction.update_index(ws, space.id, repo)
    calls = mcp_calls(
        server,
        alice,
        ("search", {"query": "Terminus"}),
        ("read", {**file, "pdf_page": 501}),
        ("fetch", {"id": "acme/infra/book.pdf"}),
        ("brief", {"topic": "Terminus"}),
    )
    assert not any(error for error, _ in calls)
    [hit] = json.loads(calls[0][1])["results"]
    assert hit["pdf_page"] == 501 and hit["url"].endswith("book.pdf?pdf_page=501")
    assert "Terminus" in calls[1][1] and "first chapter" not in calls[1][1]
    assert json.loads(calls[2][1])["metadata"]["pdf_coverage"]["read"] == 501
    assert "?pdf_page=501" in calls[3][1]


def test_retry_unreadable_scan_only(
    wiki: Wiki,
    db: Session,
    database: Database,
    ctx: Workspace,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    fake_tesseract(
        tmp_path,
        monkeypatch,
        "import sys\nif 'page-1.png' in sys.argv[1]: sys.exit(1)\nprint('First scan')\n",
    )
    sha = put(db, database, ctx, wiki, "scan.pdf", blank_pdf(90, 2))
    run(ctx, wiki)
    cache = ctx.extract_path(wiki.infra.id)
    data = extraction.pdf_index(cache, "content/scan.pdf", sha)
    assert data and data.coverage() == {
        "total": 2,
        "read": 1,
        "missing": "2",
        "ocr": 1,
        "blank": 0,
        "unreadable": 1,
    }
    fake_tesseract(tmp_path, monkeypatch, "print('Second scan')\n")
    extraction.request_pdf(cache, "content/scan.pdf", sha)
    run(ctx, wiki)
    assert ctx.extracted_text(wiki.infra.id, "content/scan.pdf") == "First scan\n\nSecond scan"
    [hit] = search.search(db, wiki.alice, ctx, "Second")
    assert hit.pdf_page == 2 and hit.snippets[0].origin == "ocr"


def test_large_extraction_warns_and_reader_cannot_retry(
    client: TestClient,
    wiki: Wiki,
    db: Session,
    database: Database,
    ctx: Workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from synaptane.services import pdf_index

    monkeypatch.setattr(pdf_index, "MAX_SEARCH_BYTES", 20)
    monkeypatch.setattr(search, "MAX_SEARCH_BYTES", 20)
    sha = put(db, database, ctx, wiki, "large.pdf", native_pdf("Unique word in a long document"))
    run(ctx, wiki)
    incomplete: set[str] = set()
    assert not search.search(
        db, wiki.alice, ctx, "Unique", folder="large.pdf", incomplete=incomplete
    )
    assert incomplete == {"pdf"}
    login(client, "bob")
    html = client.get("/o/acme/infra/p/large.pdf").text
    assert "10 Mio" in html and "Reprendre l’extraction du PDF" not in html
    response = client.post(
        "/o/acme/infra/-/pdf/resume",
        data={"csrf": csrf(client), "path": "large.pdf", "sha": sha},
        follow_redirects=False,
    )
    assert response.status_code == 403
