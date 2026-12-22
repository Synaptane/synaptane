"""Questions explicitly shared with one space. Never sent to the tidy-up agent.

A question waits until a contributor links a page or declines it with a reason. The link can
be corrected, and a question whose page was deleted waits again: whether the page exists is
read from Git, never stored. Its author, or an administrator of the organization, removes it."""

from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from sqlalchemy import ColumnElement, and_, func, or_, select, true
from sqlalchemy.orm import Session

from synaptane.core.access import Action, can, require
from synaptane.core.errors import SynaptaneError, conflict, forbidden, invalid, not_found, too_many
from synaptane.core.secret_scan import refuse_secrets, scan_text
from synaptane.git.repo import GitError
from synaptane.services import Actor, audit, content
from synaptane.services.inbox import CONTENT_DIR
from synaptane.services.workspace import Workspace
from synaptane.storage.models import AuditEvent, KnowledgeRequest, Space, utcnow

MAX_PER_HOUR = 10  # per account, all spaces: every contributor sees these on their home page
MAX_WAITING = 10  # per account and per space
HOME_WAITING, HOME_NEWS = 5, 10  # on the home page: open questions, answers to one's own
MIN_REASON, MAX_REASON = 5, 300

OPEN, LOST, ANSWERED, DECLINED = "open", "lost", "answered", "declined"
Lost = dict[UUID, set[str]]  # space → linked pages that no longer exist


@dataclass(frozen=True)
class Entry:
    """A question as shown. `lost`: its page was deleted, it waits for another one."""

    space: Space
    item: KnowledgeRequest
    state: str
    removable: bool  # by this person

    @property
    def waiting(self) -> bool:
        return self.state in (OPEN, LOST)


def _entry(actor: Actor, space: Space, item: KnowledgeRequest, lost: Lost) -> Entry:
    if item.closed_at:
        state = DECLINED
    elif not item.path:
        state = OPEN
    else:
        state = LOST if item.path in lost.get(space.id, ()) else ANSWERED
    return Entry(space, item, state, _removable(actor, space, item))


def _removable(actor: Actor, space: Space, item: KnowledgeRequest) -> bool:
    return item.asked_by == actor.user.id or can(
        actor.access, Action.MANAGE_ORG, org_id=space.org_id
    )


def _pages(ws: Workspace, space: Space) -> set[str] | None:
    """Files of the wiki, or None: space not synchronized yet, nothing can be told."""
    try:
        return {file.path for file in ws.local_repository(space).files(CONTENT_DIR)}
    except (GitError, SynaptaneError):
        return None


def _lost(session: Session, ws: Workspace, spaces: list[Space]) -> Lost:
    linked: Lost = {}
    q = KnowledgeRequest
    for space_id, path in session.execute(
        select(q.space_id, q.path)
        .where(q.space_id.in_([s.id for s in spaces]), q.path.is_not(None))
        .distinct()
    ):
        linked.setdefault(space_id, set()).add(str(path))
    lost: Lost = {}
    for space in spaces:
        if space.id in linked and (pages := _pages(ws, space)) is not None:
            lost[space.id] = {p for p in linked[space.id] if f"{CONTENT_DIR}/{p}" not in pages}
    return lost


def _waiting(lost: Lost) -> ColumnElement[bool]:
    q = KnowledgeRequest
    deleted = [and_(q.space_id == key, q.path.in_(paths)) for key, paths in lost.items() if paths]
    return and_(q.closed_at.is_(None), or_(q.path.is_(None), *deleted))


def ask(
    session: Session, actor: Actor, space: Space, text: str, *, web: bool = False
) -> KnowledgeRequest:
    # Readers can ask via the website, like page reports. A token must allow writes.
    require(
        actor.access,
        Action.READ_SPACE if web else Action.CONTRIBUTE_SPACE,
        org_id=space.org_id,
        space_id=space.id,
    )
    question = " ".join(text.split())
    if not question or len(question) > 300 or "\x00" in question:
        raise invalid("Enter a question of 1 to 300 characters.")
    refuse_secrets(scan_text(text))
    q = KnowledgeRequest
    mine = and_(
        q.space_id == space.id,
        q.asked_by == actor.user.id,
        q.path.is_(None),
        q.closed_at.is_(None),
    )
    if existing := session.scalar(select(q).where(mine, q.question == question)):
        return existing
    if (session.scalar(select(func.count()).select_from(q).where(mine)) or 0) >= MAX_WAITING:
        raise too_many(
            "You already have {limit} open questions in this space. Withdraw one or wait for "
            "an answer.",
            limit=MAX_WAITING,
        )
    recent = session.scalar(
        select(func.count())
        .select_from(AuditEvent)
        .where(
            AuditEvent.actor_id == actor.user.id,
            AuditEvent.action == "question.asked",
            AuditEvent.at >= utcnow() - timedelta(hours=1),
        )
    )
    if (recent or 0) >= MAX_PER_HOUR:
        raise too_many(
            "Too many questions: at most {limit} per hour. Try again later.", limit=MAX_PER_HOUR
        )
    item = KnowledgeRequest(space_id=space.id, asked_by=actor.user.id, question=question)
    session.add(item)
    session.flush()
    audit(session, actor, "question.asked", space=space, request_id=item.id)
    return item


def listing(
    session: Session,
    actor: Actor,
    ws: Workspace,
    space: Space,
    start: int = 0,
    item: UUID | None = None,
) -> list[Entry]:
    """Questions waiting first, then the latest answers (51 at most: one more than a page)."""
    require(actor.access, Action.READ_SPACE, org_id=space.org_id, space_id=space.id)
    lost = _lost(session, ws, [space])
    q = KnowledgeRequest
    rows = session.scalars(
        select(q)
        .where(q.space_id == space.id, q.id == item if item else true())
        .order_by(
            _waiting(lost).desc(),
            func.coalesce(q.closed_at, q.answered_at, q.created_at).desc(),
            q.id,
        )
        .offset(max(start, 0))
        .limit(51)
    )
    return [_entry(actor, space, row, lost) for row in rows]


def total(session: Session, actor: Actor, space: Space) -> int:
    """Number of questions `listing` goes through."""
    require(actor.access, Action.READ_SPACE, org_id=space.org_id, space_id=space.id)
    q = KnowledgeRequest
    counted = select(func.count()).select_from(q).where(q.space_id == space.id)
    return session.scalar(counted) or 0


def coverage(session: Session, actor: Actor, ws: Workspace, space: Space) -> tuple[int, int] | None:
    """Questions answered by a page that still exists, among those not declined."""
    require(actor.access, Action.READ_SPACE, org_id=space.org_id, space_id=space.id)
    q = KnowledgeRequest
    counts = session.execute(
        select(q.path, func.count())
        .where(q.space_id == space.id, q.closed_at.is_(None))
        .group_by(q.path)
    ).all()
    total = sum(n for _, n in counts)
    if not total:
        return None
    if all(path is None for path, _ in counts):
        return 0, total
    pages = _pages(ws, space)
    if pages is None:
        return None
    return sum(n for path, n in counts if path and f"{CONTENT_DIR}/{path}" in pages), total


def _locked(session: Session, space: Space, item_id: UUID) -> KnowledgeRequest:
    item = session.scalar(
        select(KnowledgeRequest)
        .where(KnowledgeRequest.id == item_id, KnowledgeRequest.space_id == space.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if item is None:
        raise not_found("Question not found.")
    return item


def respond(
    session: Session,
    actor: Actor,
    ws: Workspace,
    space: Space,
    item_id: UUID,
    path: str,
    *,
    replaces: str = "",
) -> KnowledgeRequest:
    """Links the page that answers (contributor). `replaces`: the link shown to the person who
    corrects it, so as not to undo someone else's correction."""
    require(actor.access, Action.CONTRIBUTE_SPACE, org_id=space.org_id, space_id=space.id)
    page = content.read_file(actor, ws, space, path.strip())
    if page.kind != "markdown":
        raise invalid("Link a Markdown page in this space.")
    item = _locked(session, space, item_id)
    state = _entry(actor, space, item, _lost(session, ws, [space])).state
    if state == ANSWERED and item.path != replaces:
        raise conflict("This question already has an answer.")
    if state == ANSWERED and item.path == page.path:
        return item
    item.path = page.path
    item.answered_by, item.answered_at = actor.user.id, utcnow()
    item.closed_at = item.closed_by = item.close_reason = None
    item.seen_at = None  # the author is told, also when the link is corrected
    audit(session, actor, "question.answered", space=space, request_id=item.id, path=item.path)
    return item


def decline(
    session: Session, actor: Actor, ws: Workspace, space: Space, item_id: UUID, reason: str
) -> KnowledgeRequest:
    """Closes a question that no page will answer (contributor). The author reads the reason."""
    require(actor.access, Action.CONTRIBUTE_SPACE, org_id=space.org_id, space_id=space.id)
    reason = " ".join(reason.split())
    if not MIN_REASON <= len(reason) <= MAX_REASON or "\x00" in reason:
        raise invalid(
            "Give a reason of {low} to {high} characters.", low=MIN_REASON, high=MAX_REASON
        )
    refuse_secrets(scan_text(reason))
    item = _locked(session, space, item_id)
    if not _entry(actor, space, item, _lost(session, ws, [space])).waiting:
        raise conflict("This question is no longer waiting. Reload the page.")
    item.path = item.answered_by = item.answered_at = item.seen_at = None
    item.closed_at, item.closed_by, item.close_reason = utcnow(), actor.user.id, reason
    audit(session, actor, "question.declined", space=space, request_id=item.id)
    return item


def withdraw(
    session: Session, actor: Actor, space: Space, item_id: UUID, *, web: bool = True
) -> None:
    """Removes a question and its text for good (its author, or an administrator of the
    organization)."""
    # As for `ask`: a reader does it via the website, a token must allow writes.
    require(
        actor.access,
        Action.READ_SPACE if web else Action.CONTRIBUTE_SPACE,
        org_id=space.org_id,
        space_id=space.id,
    )
    item = _locked(session, space, item_id)
    if not _removable(actor, space, item):
        raise forbidden("Only its author or an administrator can remove this question.")
    session.delete(item)
    audit(session, actor, "question.withdrawn", space=space, request_id=item_id)


def acknowledge(session: Session, actor: Actor, space: Space, item_id: UUID) -> None:
    """The author read the answer or the reason: it leaves their home page."""
    require(actor.access, Action.READ_SPACE, org_id=space.org_id, space_id=space.id)
    item = _locked(session, space, item_id)
    if item.asked_by == actor.user.id and (item.path or item.closed_at):
        item.seen_at = utcnow()


def notifications(
    session: Session, actor: Actor, ws: Workspace, visible: list[Space]
) -> tuple[list[Entry], bool]:
    """For the home page: what became of one's own questions, then the ones a contributor can
    answer. True: other questions are waiting."""
    allowed = {
        s.id: s
        for s in visible
        if can(actor.access, Action.READ_SPACE, org_id=s.org_id, space_id=s.id)
    }
    writers = [
        s.id
        for s in allowed.values()
        if can(actor.access, Action.CONTRIBUTE_SPACE, org_id=s.org_id, space_id=s.id)
    ]
    lost = _lost(session, ws, list(allowed.values()))
    waiting, q = _waiting(lost), KnowledgeRequest
    news = session.scalars(
        select(q)
        .where(
            q.space_id.in_(allowed),
            q.asked_by == actor.user.id,
            q.seen_at.is_(None),
            ~waiting,
        )
        .order_by(func.coalesce(q.closed_at, q.answered_at).desc())
        .limit(HOME_NEWS)
    ).all()
    asked = session.scalars(
        select(q)
        .where(q.space_id.in_(writers), waiting)
        .order_by(q.created_at.desc())
        .limit(HOME_WAITING + 1)
    ).all()
    rows = [*news, *asked[:HOME_WAITING]]
    return [_entry(actor, allowed[r.space_id], r, lost) for r in rows], len(asked) > HOME_WAITING


def destinations(session: Session, visible: list[Space], query: str) -> dict[UUID, set[str]]:
    """An answered question is an alternate lookup for its page, never an excerpt."""
    out: dict[UUID, set[str]] = {}
    q = KnowledgeRequest
    for space_id, path in session.execute(
        select(q.space_id, q.path).where(
            q.space_id.in_([s.id for s in visible]),
            q.path.is_not(None),
            func.lower(q.question) == func.lower(" ".join(query.split())),
        )
    ):
        if path:
            out.setdefault(space_id, set()).add(path)
    return out
