"""Ask for documentation, link a wiki answer, acknowledge the notification."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Form
from fastapi.responses import HTMLResponse, Response

from synaptane.core.errors import SynaptaneError, invalid
from synaptane.services import questions
from synaptane.web.pages import Csrf, WebPage, failure, find_space, redirect
from synaptane.web.render import url_path

router = APIRouter()


@router.get("/o/{org_slug}/{space_slug}/questions", response_class=HTMLResponse)
def board(
    page: WebPage, org_slug: str, space_slug: str, start: int = 0, item: UUID | None = None
) -> Response:
    actor = page.user_actor()
    space = find_space(page, actor, org_slug, space_slug)
    rows = questions.listing(page.db, actor, page.workspace, space, 0 if item else start, item)
    return page.render(
        "questions.html",
        space=space,
        org=space.organization,
        items=rows[:50],
        focus=item,
        coverage=questions.coverage(page.db, actor, page.workspace, space),
        earlier=len(rows) > 50,
        start=max(0, start),
        contribute=page.can_contribute(actor, space),
        url_path=url_path,
    )


@router.post("/questions")
def ask(
    page: WebPage, csrf: Csrf, destination: Annotated[str, Form()], question: Annotated[str, Form()]
) -> Response:
    actor = page.check_csrf(csrf)
    org, _, slug = destination.partition("/")
    space = find_space(page, actor, org, slug)
    url = f"/o/{space.address}/questions"
    try:
        questions.ask(page.db, actor, space, question, web=True)
    except SynaptaneError as error:
        return failure(url, page, error)
    return redirect(url, page, "Question shared. Answers will appear on your home page.")


@router.post("/o/{org_slug}/{space_slug}/questions/{item_id}")
def update(
    page: WebPage,
    csrf: Csrf,
    org_slug: str,
    space_slug: str,
    item_id: UUID,
    path: Annotated[str, Form()] = "",
    replaces: Annotated[str, Form()] = "",
    reason: Annotated[str, Form()] = "",
    action: Annotated[str, Form()] = "answer",
) -> Response:
    """`action`: answer (link a page, or correct the link), decline, withdraw or seen."""
    actor = page.check_csrf(csrf)
    space = find_space(page, actor, org_slug, space_slug)
    url = f"/o/{space.address}/questions"
    try:
        if action == "seen":
            questions.acknowledge(page.db, actor, space, item_id)
            return redirect("/", page)
        if action == "withdraw":
            questions.withdraw(page.db, actor, space, item_id)
            return redirect(url, page, "Question removed.")
        if action == "decline":
            questions.decline(page.db, actor, page.workspace, space, item_id, reason)
            done = "Question declined. Its author will read your reason."
        else:
            if not path.strip():
                raise invalid("Link a Markdown page in this space.")
            questions.respond(
                page.db, actor, page.workspace, space, item_id, path, replaces=replaces
            )
            done = "Answer linked to the question."
    except SynaptaneError as error:
        return failure(url, page, error)
    return redirect(f"{url}?item={item_id}#q-{item_id}", page, done)
