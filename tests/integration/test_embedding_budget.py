"""Monthly spending, concurrent requests, and resuming a paused semantic index."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from decimal import Decimal
from threading import Event
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from synaptane.ai import embeddings
from synaptane.ai.base import AIError
from synaptane.core.errors import SynaptaneError
from synaptane.services import budget, embedding_budget, search, semantic
from synaptane.services.workspace import Workspace
from synaptane.storage.db import Database
from synaptane.storage.models import AuditEvent, EmbeddingReservation, OrgEmbeddingSettings, Space
from tests.integration.test_ai_costs import with_budget
from tests.integration.test_semantic import ConceptEmbedder, enable
from tests.integration.test_web import csrf, login
from tests.integration.wikidata import Wiki


def test_queries_are_metered_and_index_waits_for_renewal(
    db: Session,
    database: Database,
    ctx: Workspace,
    wiki: Wiki,
    monkeypatch: pytest.MonkeyPatch,
    client: TestClient,
) -> None:
    enable(db, ctx, wiki)
    with_budget(db, ctx, wiki, "0.01")
    space = wiki.infra
    config = semantic.config_for(db, ctx.box, space)
    assert config
    calls = ConceptEmbedder()

    def bill(
        cfg: embeddings.EmbeddingConfig, texts: list[str], tally: embeddings.Tally
    ) -> list[list[float]]:
        tally.tokens = 500000
        return calls(cfg, texts)

    monkeypatch.setattr(embeddings, "embed", bill)
    search.search(db, wiki.alice, ctx, "privaterequest")
    assert budget.spent(db, space.org_id) == Decimal("0.01")
    assert embedding_budget.totals(db, space.org_id) == {"query": Decimal("0.01")}
    event = db.scalars(select(AuditEvent).where(AuditEvent.action == budget.EMBEDDING_COST)).one()
    assert "privaterequest" not in str(event.details)
    incomplete: set[str] = set()
    assert search.search(db, wiki.alice, ctx, "Proxmox", incomplete=incomplete)
    assert "budget" in incomplete
    repo = ctx.local_repository(space)
    assert semantic.index_space(database, ctx, space.id, repo, config) == (0, 0)
    db.refresh(space)
    assert space.embedding_retry_after and len(calls.calls) == 1
    login(client, "alice")
    assert "sémantique en pause" in client.get("/search?q=Proxmox").text
    space.embedding_retry_after = datetime(2020, 1, 1, tzinfo=UTC)
    embedding_budget.resume(db)
    db.flush()
    assert db.scalar(select(Space.embedding_retry_after).where(Space.id == space.id)) is None
    with_budget(db, ctx, wiki, "10")
    assert semantic.index_space(database, ctx, space.id, repo, config)[0] > 0
    assert semantic.index_space(database, ctx, space.id, repo, config) == (0, 0)
    assert "index" in embedding_budget.totals(db, space.org_id)
    assert embedding_budget.by_space(db, space.org_id)[0][1]["query"] == Decimal(".01")
    client.cookies.clear()
    login(client, "root")
    assert "Dépenses du mois par espace" in client.get("/o/acme/-/embeddings").text


def test_in_flight_costs_are_reserved_then_released(
    db: Session,
    database: Database,
    ctx: Workspace,
    wiki: Wiki,
    monkeypatch: pytest.MonkeyPatch,
    client: TestClient,
) -> None:
    enable(db, ctx, wiki)
    login(client, "root")
    page = "/o/acme/-/embeddings"
    client.post(
        page,
        data={
            "provider": "openai",
            "monthly_budget": "0,01",
            "price_per_million": "1000",
            "csrf": csrf(client, page),
        },
    )
    org = wiki.infra.org_id
    row = db.get(OrgEmbeddingSettings, org)
    assert row and row.monthly_budget == Decimal(".01")
    config = semantic.config_for(db, ctx.box, wiki.infra)
    assert config
    entered, go = Event(), Event()

    def blocked(
        cfg: embeddings.EmbeddingConfig, texts: list[str], tally: embeddings.Tally
    ) -> list[list[float]]:
        entered.set()
        assert go.wait(10)
        raise AIError("Unavailable")

    monkeypatch.setattr(embeddings, "embed", blocked)

    def query() -> None:
        embedding_budget.embed(database.engine, ctx, org, None, "test", config, ["abcdefg"])

    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(query)
        try:
            assert entered.wait(10)
            with pytest.raises(embedding_budget.Busy):
                query()
        finally:
            go.set()
        with pytest.raises(AIError, match="Unavailable"):
            running.result()
    assert db.scalar(select(EmbeddingReservation)) is None
    assert budget.spent(db, org) == 0


def test_small_documents_fit_even_when_a_larger_one_needs_to_wait(
    db: Session, database: Database, ctx: Workspace, wiki: Wiki, monkeypatch: pytest.MonkeyPatch
) -> None:
    enable(db, ctx, wiki)
    space = wiki.infra
    row = db.get(OrgEmbeddingSettings, space.org_id)
    assert row
    row.monthly_budget, row.price_per_million = Decimal(".01"), Decimal(1000)
    db.commit()
    config = semantic.config_for(db, ctx.box, space)
    assert config
    calls = ConceptEmbedder()
    monkeypatch.setattr(embeddings, "embed", calls)
    monkeypatch.setattr(semantic, "_sources", lambda *_: {"a.md": "a", "b.md": "b"})
    monkeypatch.setattr(
        semantic,
        "_pieces",
        lambda *args: [semantic.Piece("", "x" * (15 if args[-1] == "a.md" else 1))],
    )
    repo = ctx.local_repository(space)
    assert semantic.index_space(database, ctx, space.id, repo, config) == (1, 0)
    assert calls.calls == [["\n\nx"]]
    db.refresh(space)
    assert space.embedding_retry_after
    row.monthly_budget = Decimal(1)
    db.commit()
    assert semantic.index_space(database, ctx, space.id, repo, config) == (1, 0)
    assert semantic.stats(db, space.id) == (2, 2)


def test_disabling_mid_call_does_not_restore_the_index(
    db: Session, database: Database, ctx: Workspace, wiki: Wiki, monkeypatch: pytest.MonkeyPatch
) -> None:
    enable(db, ctx, wiki)
    space = wiki.infra
    config = semantic.config_for(db, ctx.box, space)
    assert config

    def disable(
        cfg: embeddings.EmbeddingConfig, texts: list[str], tally: embeddings.Tally
    ) -> list[list[float]]:
        semantic.set_enabled(db, wiki.root, space, False)
        db.commit()
        return ConceptEmbedder()(cfg, texts)

    monkeypatch.setattr(embeddings, "embed", disable)
    assert semantic.index_space(database, ctx, space.id, ctx.local_repository(space), config) == (
        0,
        0,
    )
    assert semantic.stats(db, space.id) == (0, 0)


def _compatible(db: Session, ctx: Workspace, wiki: Wiki, **values: Any) -> None:
    """A paid compatible API whose price is not known."""
    semantic.configure(
        db,
        wiki.root,
        ctx.box,
        wiki.infra.organization,
        provider="openai_compatible",
        model="house-embeddings",
        base_url="https://embeddings.example.com/v1",
        **{"api_key": "sk-x", **values},
    )
    semantic.set_enabled(db, wiki.root, wiki.infra, True)
    db.commit()


def test_an_unknown_price_does_not_stop_search_under_the_organization_budget(
    db: Session,
    database: Database,
    ctx: Workspace,
    wiki: Wiki,
    monkeypatch: pytest.MonkeyPatch,
    client: TestClient,
) -> None:
    """The configuration of an organization that had a budget in 1.18: it keeps working, and
    its administrators read that these calls are not counted."""
    _compatible(db, ctx, wiki)
    with_budget(db, ctx, wiki, "50")
    config = semantic.config_for(db, ctx.box, wiki.infra)
    assert config
    calls = ConceptEmbedder()
    monkeypatch.setattr(embeddings, "embed", calls)
    repo = ctx.local_repository(wiki.infra)
    assert semantic.index_space(database, ctx, wiki.infra.id, repo, config)[0] > 0
    incomplete: set[str] = set()
    search.search(db, wiki.alice, ctx, "pods", incomplete=incomplete)
    assert "budget" not in incomplete and calls.calls[-1] and len(calls.calls) > 1
    assert budget.spent(db, wiki.infra.org_id) == 0
    login(client, "root")
    page = "/o/acme/-/embeddings"
    assert 'data-test="unpriced"' in client.get(page).text
    semantic.configure(
        db,
        wiki.root,
        ctx.box,
        wiki.infra.organization,
        provider="openai_compatible",
        model="house-embeddings",
        base_url="https://embeddings.example.com/v1",
        price_per_million=Decimal("0.1"),
        monthly_budget=Decimal(5),
    )
    db.commit()
    assert 'data-test="unpriced"' not in client.get(page).text


def test_a_semantic_limit_needs_a_price(
    db: Session, database: Database, ctx: Workspace, wiki: Wiki
) -> None:
    with pytest.raises(SynaptaneError, match="Set the price"):
        _compatible(db, ctx, wiki, monthly_budget=Decimal(5))
    db.rollback()
    _compatible(db, ctx, wiki, monthly_budget=Decimal(5), api_key="")  # local: nothing to pay
    _compatible(db, ctx, wiki)
    # A price lost after the limit was accepted (written straight in the database here).
    row = db.get(OrgEmbeddingSettings, wiki.infra.org_id)
    assert row
    row.monthly_budget = Decimal(5)
    db.commit()
    config = semantic.config_for(db, ctx.box, wiki.infra)
    assert config
    with pytest.raises(embedding_budget.Paused, match="Set the price"):
        embedding_budget.embed(database.engine, ctx, row.org_id, None, "test", config, ["x"])
