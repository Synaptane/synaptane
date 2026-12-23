"""Meter indexing and questions without retaining their text or holding locks during HTTP."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from math import ceil
from uuid import UUID, uuid4

from sqlalchemy import Engine, Numeric, delete, func, select
from sqlalchemy.orm import Session

from synaptane.ai import embeddings, pricing
from synaptane.ai.base import AIError
from synaptane.ai.embeddings import EmbeddingConfig
from synaptane.services import audit, budget, jobs
from synaptane.services.workspace import Workspace
from synaptane.storage.models import (
    AuditEvent,
    EmbeddingReservation,
    OrgEmbeddingSettings,
    RoutineRun,
    Space,
    TidyRun,
)


class Paused(AIError):
    """No call to the provider. Keep lexical search and already indexed files."""


class Busy(Paused):
    """The call may fit once other reservations settle."""


class TooLarge(Paused):
    """The remaining amount may cover a smaller batch."""


class Changed(Paused):
    """The settings have changed since the work was queued."""


PRICE_NEEDED = "Set the price of this embedding model before using a budget."


def rate_of(provider: str, model: str, entered: Decimal | None) -> Decimal | None:
    """Price per million tokens: the one entered, else the public one, else unknown."""
    return entered if entered is not None else pricing.embedding_cost(provider, model, 1_000_000)


def unpriced(provider: str, model: str, entered: Decimal | None, has_key: bool) -> bool:
    """Probably billed (a key, and not Ollama), at an unknown price."""
    return has_key and provider != "ollama" and rate_of(provider, model, entered) is None


def totals(session: Session, org: UUID) -> dict[str, Decimal]:
    """Legacy embedding events are indexing. A shared query is counted once per org."""
    kind = func.coalesce(AuditEvent.details["kind"].astext, "index")
    return dict(
        session.execute(
            select(kind, func.sum(AuditEvent.details["cost"].astext.cast(Numeric)))
            .where(
                AuditEvent.org_id == org,
                AuditEvent.action == budget.EMBEDDING_COST,
                AuditEvent.at >= budget.month_start(),
            )
            .group_by(kind)
        ).all()
    )


def by_space(session: Session, org: UUID) -> list[tuple[str, dict[str, Decimal]]]:
    """Current spaces only. Provider tests and deleted spaces stay in the organization total."""
    start = budget.month_start()
    spaces = dict(
        session.execute(
            select(Space.id, Space.slug).where(Space.org_id == org).order_by(Space.slug)
        ).all()
    )
    amounts: dict[UUID, dict[str, Decimal]] = {key: {} for key in spaces}
    for model, label in ((TidyRun, "tidy"), (RoutineRun, "routine")):
        for key, cost in session.execute(
            select(model.space_id, func.sum(model.cost))
            .join(Space, Space.id == model.space_id)
            .where(Space.org_id == org, model.started_at >= start)
            .group_by(model.space_id)
        ):
            if key in amounts and cost:
                amounts[key][label] = cost
    kind = func.coalesce(AuditEvent.details["kind"].astext, "index")
    for space_id, category, paid in session.execute(
        select(AuditEvent.space_id, kind, func.sum(AuditEvent.details["cost"].astext.cast(Numeric)))
        .where(
            AuditEvent.org_id == org,
            AuditEvent.action == budget.EMBEDDING_COST,
            AuditEvent.at >= start,
        )
        .group_by(AuditEvent.space_id, kind)
    ):
        if space_id and space_id in amounts and paid:
            amounts[space_id][category] = paid
    return [(slug, amounts[key]) for key, slug in spaces.items() if amounts[key]]


def _reserve(
    engine: Engine, org: UUID, space_id: UUID | None, config: EmbeddingConfig, texts: list[str]
) -> tuple[UUID | None, Decimal | None]:
    with Session(engine) as session, session.begin():
        row = session.get(OrgEmbeddingSettings, org, with_for_update=True)
        if (
            not row
            or (row.provider, row.model, row.base_url)
            != (config.provider, config.model, config.base_url)
            or (
                space_id
                and not session.scalar(
                    select(Space.embeddings_enabled).where(
                        Space.org_id == org, Space.id == space_id
                    )
                )
            )
        ):
            raise Changed("Embedding settings changed. Retry the search.")
        rate = rate_of(row.provider, row.model, row.price_per_million)
        if rate is None:
            # The organization's budget alone does not stop a model without a price: as before
            # the limits, its calls are not counted, and its settings page says so. The limit
            # of semantic search itself cannot be kept blindly.
            if row.monthly_budget is not None and unpriced(
                row.provider, row.model, None, bool(config.api_key)
            ):
                raise Paused(PRICE_NEEDED)
            return None, None
        remaining = budget.remaining(session, org)
        if row.monthly_budget is not None:
            available = row.monthly_budget - sum(totals(session, org).values(), Decimal(0))
            remaining = available if remaining is None else min(remaining, available)
        if remaining is None:
            return None, rate
        # Reserve conservatively, including non-Latin text. Reconcile from actual usage.
        amount = rate * sum(len(t.encode()) + 1 for t in texts) / pricing.MILLION
        now = datetime.now(UTC)
        held = session.scalar(
            select(func.sum(EmbeddingReservation.amount)).where(
                EmbeddingReservation.org_id == org, EmbeddingReservation.expires_at > now
            )
        )
        if remaining <= 0:
            raise Paused("Insufficient monthly budget for semantic search.")
        if amount > remaining:
            raise TooLarge("Insufficient monthly budget for semantic search.")
        if amount + (held or 0) > remaining:
            raise Busy("Insufficient monthly budget for semantic search.")
        lifetime = timedelta(minutes=max(15, 3 * ceil(len(texts) / embeddings.BATCH)))
        key = uuid4()
        session.add(
            EmbeddingReservation(id=key, org_id=org, amount=amount, expires_at=now + lifetime)
        )
        return key, rate


def embed(
    engine: Engine,
    ws: Workspace,
    org: UUID,
    space_id: UUID | None,
    kind: str,
    config: EmbeddingConfig,
    texts: list[str],
) -> list[list[float]]:
    key, rate = _reserve(engine, org, space_id, config, texts)
    tally = embeddings.Tally()
    try:
        return embeddings.embed(config, texts, tally=tally)
    finally:
        if key or (tally.tokens and rate is not None):
            with Session(engine) as session, session.begin():
                # Consume the reservation and record even a partly billed batch atomically.
                session.get(OrgEmbeddingSettings, org, with_for_update=True)
                if key:
                    session.execute(
                        delete(EmbeddingReservation).where(EmbeddingReservation.id == key)
                    )
                if tally.tokens and rate is not None:
                    space = session.get(Space, space_id) if space_id else None
                    audit(
                        session,
                        None,
                        budget.EMBEDDING_COST,
                        space=space,
                        org_id=org,
                        model=config.model,
                        kind=kind,
                        tokens=tally.tokens,
                        estimated=tally.estimated,
                        cost=rate * tally.tokens / pricing.MILLION,
                    )
                    session.flush()
                    if space:
                        budget.check_alerts(session, ws.box, space, ws.public_url)


def resume(session: Session, org: UUID | None = None) -> None:
    """Worker at renewal, or immediately after an admin changes the global budget."""
    now = datetime.now(UTC)
    if org is None:
        session.execute(delete(EmbeddingReservation).where(EmbeddingReservation.expires_at <= now))
    for space in session.scalars(
        select(Space)
        .where(
            Space.embedding_retry_after.is_not(None),
            Space.org_id == org if org else Space.embedding_retry_after <= now,
        )
        .with_for_update(skip_locked=True)
    ):
        space.embedding_retry_after = None
        if space.embeddings_enabled:
            jobs.enqueue(session, "index", space.id)
