"""REST API for the questions asked to a space's team (see `services.questions`): the actions
of the website's **Questions** tab, except "seen", which only clears one's own home page."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response, status
from pydantic import BaseModel, Field

from synaptane.services import Actor, questions

from .content import SPACE, _ws
from .routes import CurrentActor, DbSession, find_space

router = APIRouter(prefix="/api/v1")

PAGE = 50  # questions per request, at most
ITEM = SPACE + "/questions/{question_id}"


class QuestionOut(BaseModel):
    id: UUID
    question: str
    state: str = Field(
        description="open, answered (a page is linked), lost (that page was deleted: it waits "
        "for another one) or declined"
    )
    mine: bool = Field(description="Asked by the calling account")
    path: str | None = Field(description="Page linked as the answer (deleted, when lost)")
    reason: str | None = Field(description="Why it was declined")
    asked_at: str
    settled_at: str | None = Field(
        description="When it was answered or declined; null while it waits"
    )

    @classmethod
    def of(cls, entry: questions.Entry, actor: Actor) -> "QuestionOut":
        item = entry.item
        settled = None if entry.waiting else item.closed_at or item.answered_at
        return cls(
            id=item.id,
            question=item.question,
            state=entry.state,
            mine=item.asked_by == actor.user.id,
            path=item.path,
            reason=item.close_reason,
            asked_at=item.created_at.isoformat(),
            settled_at=settled.isoformat() if settled else None,
        )


class QuestionIn(BaseModel):
    question: str = Field(description="300 characters at most, visible to the whole space")


class AnswerIn(BaseModel):
    path: str = Field(description="Markdown page of the space that answers the question")
    replaces: str = Field(
        default="",
        description="To correct an answered question: the `path` it links to now. 409 if "
        "someone changed it since",
    )


class DeclineIn(BaseModel):
    reason: str = Field(description="Why no page will answer (5 to 300 characters)")


@router.get(SPACE + "/questions", tags=["content"])
def space_questions(
    org: str,
    space: str,
    request: Request,
    response: Response,
    session: DbSession,
    actor: CurrentActor,
    limit: Annotated[int, Query(ge=1, le=PAGE)] = PAGE,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> list[QuestionOut]:
    """Questions asked to the team (reader), those waiting for an answer first, paginated; the
    total is in `X-Total-Count`."""
    found = find_space(session, actor, org, space)
    entries = questions.listing(session, actor, _ws(request), found, offset)
    response.headers["X-Total-Count"] = str(questions.total(session, actor, found))
    return [QuestionOut.of(entry, actor) for entry in entries[:limit]]


@router.post(SPACE + "/questions", status_code=status.HTTP_201_CREATED, tags=["content"])
def ask_question(
    org: str,
    space: str,
    body: QuestionIn,
    request: Request,
    session: DbSession,
    actor: CurrentActor,
) -> QuestionOut:
    """Ask the team to document something (contributor). The same question, still open, is
    returned rather than asked twice. 10 per hour, and 10 open per space, at most."""
    found = find_space(session, actor, org, space)
    item = questions.ask(session, actor, found, body.question)
    [entry] = questions.listing(session, actor, _ws(request), found, item=item.id)
    return QuestionOut.of(entry, actor)


@router.post(ITEM + "/answer", tags=["content"])
def answer_question(
    org: str,
    space: str,
    question_id: UUID,
    body: AnswerIn,
    request: Request,
    session: DbSession,
    actor: CurrentActor,
) -> QuestionOut:
    """Link the page that answers (contributor), also for a declined question: its author is
    told."""
    found, ws = find_space(session, actor, org, space), _ws(request)
    questions.respond(session, actor, ws, found, question_id, body.path, replaces=body.replaces)
    [entry] = questions.listing(session, actor, ws, found, item=question_id)
    return QuestionOut.of(entry, actor)


@router.post(ITEM + "/decline", tags=["content"])
def decline_question(
    org: str,
    space: str,
    question_id: UUID,
    body: DeclineIn,
    request: Request,
    session: DbSession,
    actor: CurrentActor,
) -> QuestionOut:
    """Close a question that no page will answer (contributor). Everyone in the space can read
    the reason; 409 if the question is no longer waiting."""
    found, ws = find_space(session, actor, org, space), _ws(request)
    questions.decline(session, actor, ws, found, question_id, body.reason)
    [entry] = questions.listing(session, actor, ws, found, item=question_id)
    return QuestionOut.of(entry, actor)


@router.delete(ITEM, status_code=status.HTTP_204_NO_CONTENT, tags=["content"])
def withdraw_question(
    org: str, space: str, question_id: UUID, session: DbSession, actor: CurrentActor
) -> Response:
    """Remove a question and its text for good: one's own (contributor), or anyone's
    (administrator of the organization)."""
    found = find_space(session, actor, org, space)
    questions.withdraw(session, actor, found, question_id, web=False)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
