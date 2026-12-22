"""PDFs read by 1.18 (a text, no page index) and PDFs with blank pages."""

from __future__ import annotations

import io
import json
import re
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from synaptane.extract import ExtractionFailed, Result, run_isolated
from synaptane.services import embedding_budget, extraction, search, semantic
from synaptane.services.pdf_index import sidecar
from synaptane.services.workspace import Workspace
from synaptane.storage.db import Database
from synaptane.storage.models import EmbeddingChunk, Space
from tests.integration.conftest import token_for
from tests.integration.test_extraction_bounds import manifest, put, run
from tests.integration.test_interface_languages import set_locale
from tests.integration.test_mcp import Live, live, mcp_calls  # noqa: F401 (fixture)
from tests.integration.test_scoped_search_pdf import commit
from tests.integration.test_semantic import ConceptEmbedder, enable, index
from tests.integration.test_web import login
from tests.integration.wikidata import Wiki, native_pdf
from tests.unit.test_extract import blank_pdf, fake_tesseract

FULL = "content/guide.pdf"
API = "/api/v1/organizations/acme/spaces/infra/files/guide.pdf"
SENTENCE = "Kubernetes runs the billing service."


def _with_blank_page(text: str) -> bytes:
    """A page of text and its empty back."""
    pdf = pdfium.PdfDocument.new()
    pdf.import_pages(pdfium.PdfDocument(native_pdf(text)))
    pdf.import_pages(pdfium.PdfDocument(blank_pdf(90)))
    out = io.BytesIO()
    pdf.save(out)
    pdf.close()
    return out.getvalue()


def _as_1_18(ctx: Workspace, wiki: Wiki) -> None:
    """The cache as 1.18 left it: the text and the manifest, no page index."""
    sidecar(ctx.extract_path(wiki.infra.id), FULL).unlink()


@pytest.fixture
def old(db: Session, database: Database, ctx: Workspace, wiki: Wiki) -> str:
    sha = put(db, database, ctx, wiki, "guide.pdf", native_pdf(SENTENCE))
    run(ctx, wiki)
    _as_1_18(ctx, wiki)
    return sha


def test_text_read_by_1_18_stays_available_until_its_pages_are_counted(
    client: TestClient, database: Database, ctx: Workspace, wiki: Wiki, old: str
) -> None:
    alice = {"Authorization": f"Bearer {token_for(database, 'alice')}"}
    before = client.get(API, headers=alice).json()
    assert SENTENCE in before["text"] and before["pdf_coverage"] is None
    login(client, "alice")
    html = client.get("/o/acme/infra/p/guide.pdf").text
    assert SENTENCE in html and "n’ont pas encore été comptées" in html

    assert run(ctx, wiki) == (1, 0) and run(ctx, wiki) == (0, 0)
    after = client.get(API, headers=alice).json()
    assert after["text"] == before["text"] and after["pdf_coverage"]["read"] == 1


def test_mcp_reads_a_pdf_whose_pages_are_not_counted(live: Live) -> None:  # noqa: F811
    assert live.ws
    with live.database.session() as session:
        space = session.scalar(select(Space).where(Space.slug == "infra"))
        assert space
        (live.ws.clone_path(space.id) / FULL).write_bytes(native_pdf(SENTENCE))
        commit(live.ws.clone_path(space.id))
        extraction.update_index(live.ws, space.id, live.ws.local_repository(space))
        cache = live.ws.extract_path(space.id)
        text = live.ws.extracted_text(space.id, FULL)
    assert text
    sidecar(cache, FULL).unlink()
    where: dict[str, object] = {"space": "acme/infra", "path": "guide.pdf"}
    read, page, fetched = mcp_calls(
        live,
        token_for(live.database, "alice"),
        ("read", where),
        ("read", {**where, "pdf_page": 1}),
        ("fetch", {"id": "acme/infra/guide.pdf"}),
    )
    assert not read[0] and "pdf_coverage: unknown" in read[1] and text.strip() in read[1]
    assert page[0] and "not counted yet" in page[1]
    document = json.loads(fetched[1])
    assert document["metadata"]["pdf_coverage"] == "unknown" and text.strip() in document["text"]


def test_a_failed_count_keeps_the_text_and_is_not_repeated(
    monkeypatch: pytest.MonkeyPatch, ctx: Workspace, wiki: Wiki, old: str
) -> None:
    calls: list[str] = []

    def failing(*args: object, **kwargs: object) -> object:
        calls.append("x")
        # Meanwhile the text is still served: the upgrade never hides it.
        assert extraction.pdf_text(ctx, wiki.infra.id, "guide.pdf", old)[0]
        raise ExtractionFailed("timeout")

    monkeypatch.setattr(extraction, "run_isolated", failing)
    assert run(ctx, wiki) == (1, 0) and run(ctx, wiki) == (0, 0) and len(calls) == 1
    text, index = extraction.pdf_text(ctx, wiki.infra.id, "guide.pdf", old)
    assert text and SENTENCE in text and index is None


def test_the_text_of_an_older_version_is_never_served(
    monkeypatch: pytest.MonkeyPatch,
    db: Session,
    database: Database,
    ctx: Workspace,
    wiki: Wiki,
    old: str,
) -> None:
    new = put(db, database, ctx, wiki, "guide.pdf", native_pdf("A whole new guide."))
    assert extraction.pdf_text(ctx, wiki.infra.id, "guide.pdf", new) == (None, None)

    def failing(*args: object, **kwargs: object) -> object:
        assert extraction.pdf_text(ctx, wiki.infra.id, "guide.pdf", new) == (None, None)
        raise ExtractionFailed("timeout")

    monkeypatch.setattr(extraction, "run_isolated", failing)
    run(ctx, wiki)
    assert ctx.extracted_text(wiki.infra.id, FULL) is None


# --- Blank pages ----------------------------------------------------------------------------


@pytest.mark.parametrize("ocr", [False, True])
def test_a_blank_page_is_not_a_gap(
    ocr: bool,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    client: TestClient,
    db: Session,
    database: Database,
    ctx: Workspace,
    wiki: Wiki,
) -> None:
    if ocr:
        fake_tesseract(tmp_path, monkeypatch, "")  # OCR reads the page and finds nothing
    else:
        reading = run_isolated

        def without_tesseract(*args: Any, **kwargs: Any) -> Result:
            with pytest.MonkeyPatch.context() as patch:
                patch.setenv("PATH", "")
                return reading(*args, **kwargs)

        monkeypatch.setattr(extraction, "run_isolated", without_tesseract)
    sha = put(db, database, ctx, wiki, "guide.pdf", _with_blank_page(SENTENCE))
    put(db, database, ctx, wiki, "vide.pdf", blank_pdf(90))
    run(ctx, wiki)
    entries = manifest(ctx, wiki)
    assert entries.get(FULL) == extraction.Entry(sha, extraction.OK)
    empty = entries.get("content/vide.pdf")
    assert empty and empty.status == extraction.EMPTY
    _, index = extraction.pdf_text(ctx, wiki.infra.id, "guide.pdf", sha)
    assert index and index.coverage() == {
        "read": 1,
        "total": 2,
        "ocr": 0,
        "blank": 1,
        "unreadable": 0,
        "missing": "",
    }
    incomplete: set[str] = set()
    search.search(db, wiki.alice, ctx, "Kubernetes", incomplete=incomplete, mode="text")
    assert incomplete == set()
    login(client, "alice")
    html = client.get("/o/acme/infra/p/guide.pdf").text
    assert "Pages vides\N{NO-BREAK SPACE}: 1" in html and "Reprendre l’extraction" not in html
    assert "Texte disponible pour 1 page sur 2 du PDF" in html


def test_the_coverage_of_a_one_page_scan_is_in_the_singular(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    client: TestClient,
    db: Session,
    database: Database,
    ctx: Workspace,
    wiki: Wiki,
) -> None:
    fake_tesseract(tmp_path, monkeypatch, f"print({SENTENCE!r})")
    put(db, database, ctx, wiki, "scan.pdf", blank_pdf(90))
    run(ctx, wiki)
    login(client, "alice")
    french = client.get("/o/acme/infra/p/scan.pdf").text
    assert "Texte disponible pour 1 page sur 1 du PDF<" in french
    assert "1 page lue par OCR" in french
    assert "Texte disponible pour 1 page sur 1 du PDF<" in client.get("/search?q=billing").text
    set_locale(db, "alice", "en")
    english = client.get("/o/acme/infra/p/scan.pdf").text
    assert "Text available for 1 of 1 PDF page<" in english
    assert re.search(r"OCR on 1 page\s", english)


def test_a_missing_page_keeps_the_total_and_the_advice(
    live: Live,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A real gap in one PDF is told, without hiding what the search does know."""
    assert live.ws
    with live.database.session() as session:
        space = session.scalar(select(Space).where(Space.slug == "infra"))
        assert space
        cache = live.ws.extract_path(space.id)
        cache.mkdir(parents=True, exist_ok=True)
        extraction.write_json(cache / extraction.INCOMPLETE_PDFS, ["scan.pdf"])
    found, brief = mcp_calls(
        live,
        token_for(live.database, "alice"),
        ("search", {"query": "sauvegarde", "mode": "text"}),
        ("brief", {"topic": "zygomorphe"}),
    )
    payload = json.loads(found[1])
    assert payload["incomplete"] == ["pdf"] and payload["total"] == len(payload["results"])
    assert "try other words" in brief[1] and "do not infer absence" in brief[1]


# --- Vectors --------------------------------------------------------------------------------


def _vectors(db: Session, wiki: Wiki, path: str = "guide.pdf") -> list[tuple[str, str]]:
    db.expire_all()
    return [
        (version, heading)
        for version, heading in db.execute(
            select(EmbeddingChunk.blob_sha, EmbeddingChunk.heading)
            .where(EmbeddingChunk.space_id == wiki.infra.id, EmbeddingChunk.path == path)
            .order_by(EmbeddingChunk.chunk)
        )
    ]


def test_vectors_of_1_18_are_kept_and_nothing_is_billed_again(
    db: Session, database: Database, ctx: Workspace, wiki: Wiki, old: str
) -> None:
    enable(db, ctx, wiki)
    model = ConceptEmbedder()
    index(database, ctx, wiki, model)  # no page index: the vectors of 1.18
    assert _vectors(db, wiki) == [(old, "guide.pdf")]
    calls = len(model.calls)
    assert run(ctx, wiki) == (1, 0)  # the worker counts the pages after the upgrade
    assert index(database, ctx, wiki, model) == (0, 0) and len(model.calls) == calls
    [hit] = search.search(db, wiki.alice, ctx, "pods", folder="guide.pdf", embedder=model)
    assert hit.match == "meaning" and hit.pdf_page is None

    # A new version of the document is indexed page by page.
    put(db, database, ctx, wiki, "guide.pdf", native_pdf(SENTENCE + " Pods restart alone."))
    run(ctx, wiki)
    assert index(database, ctx, wiki, model) == (1, 0)
    [(version, heading)] = _vectors(db, wiki)
    assert heading == "guide.pdf › page 1" and len(version) <= 64


def test_a_text_completed_by_the_upgrade_is_indexed_again(
    db: Session, database: Database, ctx: Workspace, wiki: Wiki, old: str
) -> None:
    (ctx.extract_path(wiki.infra.id) / f"{FULL}.txt").write_text("Kubernetes", encoding="utf-8")
    enable(db, ctx, wiki)
    model = ConceptEmbedder()
    index(database, ctx, wiki, model)
    run(ctx, wiki)
    assert index(database, ctx, wiki, model) == (1, 0)
    assert [heading for _, heading in _vectors(db, wiki)] == ["guide.pdf › page 1"]


def test_resumed_pdf_keeps_its_vectors_while_the_budget_is_spent(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    db: Session,
    database: Database,
    ctx: Workspace,
    wiki: Wiki,
) -> None:
    fake_tesseract(
        tmp_path,
        monkeypatch,
        "import sys\nif 'page-1.png' in sys.argv[1]: sys.exit(1)\nprint('Kubernetes first')\n",
    )
    sha = put(db, database, ctx, wiki, "guide.pdf", blank_pdf(90, 2))
    run(ctx, wiki)
    enable(db, ctx, wiki)
    index(database, ctx, wiki, ConceptEmbedder())
    before = _vectors(db, wiki)
    assert len(before) == 1

    fake_tesseract(tmp_path, monkeypatch, "print('Kubernetes second')\n")
    extraction.request_pdf(ctx.extract_path(wiki.infra.id), FULL, sha)
    run(ctx, wiki)

    def spent(*args: object) -> list[list[float]]:
        raise embedding_budget.Paused("Insufficient monthly budget for semantic search.")

    repo = ctx.local_repository(wiki.infra)
    config = semantic.config_for(db, ctx.box, wiki.infra)
    assert config
    assert semantic.index_space(database, ctx, wiki.infra.id, repo, config, spent) == (0, 0)
    assert _vectors(db, wiki) == before  # still found by meaning until the budget is renewed
    assert index(database, ctx, wiki, ConceptEmbedder()) == (1, 0)
    after = _vectors(db, wiki)
    assert [heading for _, heading in after] == ["guide.pdf › page 1", "guide.pdf › page 2"]
    assert not set(after) & set(before)
