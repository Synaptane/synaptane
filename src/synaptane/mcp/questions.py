"""Questions to a space's team: asked and settled with `ask_team`, listed by
`pages_to_review`, along with what else waits for someone (see `review`). A listing stays out
of `ask_team`: hosts ask for confirmation before each call of a tool that writes, and readers
are not offered it."""

from collections.abc import Iterable
from typing import Annotated, Literal
from uuid import UUID

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from synaptane.core.errors import ErrorCode, SynaptaneError
from synaptane.mcp.kit import ADDS, Call, Kit, SpaceArg, quoted, relative
from synaptane.services import questions
from synaptane.storage.models import Space

LIMIT = 20  # questions listed for one space, those waiting first


def register(server: MCPServer, kit: Kit) -> None:
    @server.tool(title="Ask the team", annotations=ADDS, structured_output=False)
    def ask_team(
        space: SpaceArg,
        question: Annotated[
            str, Field(max_length=300, description="Question visible to the space")
        ] = "",
        action: Annotated[
            Literal["ask", "answer", "decline", "withdraw"],
            Field(description="Others settle question `id`"),
        ] = "ask",
        id: Annotated[str, Field(description="From pages_to_review")] = "",  # noqa: A002
        path: Annotated[str, Field(description="answer: page to link")] = "",
        replaces: Annotated[str, Field(description="answer: wrong page linked")] = "",
        reason: Annotated[str, Field(description="decline: why")] = "",
    ) -> str:
        """Ask for documentation, or settle a question, only on explicit request. Never post
        automatically."""
        with kit.call() as c:
            found = kit.space_of(c, space)
            url = f"{kit.space_url(found)}/questions"
            if action == "ask":
                item = questions.ask(c.session, c.actor, found, question).id
                return f"Asked (id: {item}). See {url}?item={item}#q-{item}"
            try:
                item = UUID(id.strip())
            except ValueError:
                raise ToolError("`id`: the id of a question, given by pages_to_review.") from None
            if action == "withdraw":
                questions.withdraw(c.session, c.actor, found, item, web=False)
                return "Question removed for good."
            if action == "decline":
                questions.decline(c.session, c.actor, c.ws, found, item, reason)
                done = "Declined: its author will read the reason."
            else:
                done = _answer(c, found, item, path, replaces)
            return f"{done} See {url}?item={item}#q-{item}"


def _answer(c: Call, space: Space, item: UUID, path: str, replaces: str) -> str:
    if not path.strip():
        raise ToolError("Link a Markdown page in this space: pass its `path`.")
    try:
        questions.respond(
            c.session, c.actor, c.ws, space, item, relative(path), replaces=relative(replaces)
        )
    except SynaptaneError as error:
        if error.code is not ErrorCode.CONFLICT:
            raise
        raise ToolError(
            f"{error.message} To correct its link, pass as `replaces` the page it links to now "
            "(pages_to_review gives it)."
        ) from None
    return "Answered: its author will be told."


def listed(kit: Kit, c: Call, space: Space | None, visible: list[Space]) -> str:
    """Questions as text, people's words fenced off as untrusted: in one space, those waiting
    then the latest settled; in all, as on the home page (news of one's own questions, then
    the latest ones a contributor can answer). Empty if there are none."""
    if space is not None:
        found = questions.listing(c.session, c.actor, c.ws, space)
        shown, more = found[:LIMIT], len(found) > LIMIT
    else:
        shown, more = questions.notifications(c.session, c.actor, c.ws, visible)
    if not shown:
        return ""
    text = "Questions to the team:\n" + quoted("questions", "\n".join(_lines(c, shown)))
    if more:
        where = f"{kit.space_url(space)}/questions" if space else "pass `space` to list them"
        text += f"\nThere are others: {where}."
    if any(kit.can_write(c, entry.space) for entry in shown):
        text += "\nSettle one with ask_team, only at the user's request."
    return text


def _lines(c: Call, entries: Iterable[questions.Entry]) -> Iterable[str]:
    for entry in entries:
        item = entry.item
        state = {
            questions.ANSWERED: f"answered by {item.path}",
            questions.LOST: f"open, {item.path} was deleted",
        }.get(entry.state, entry.state)
        mine = ", asked by the user" if item.asked_by == c.actor.user.id else ""
        day = item.created_at.date().isoformat()
        yield f"- {item.id} ({entry.space.address}, {day}, {state}{mine}): {item.question}"
        if entry.state == questions.DECLINED:
            yield f"  reason: {item.close_reason}"
