"""Pages to review, as an MCP App: a view the assistant shows in the conversation.

`pages_to_review` lists the pages due for review (verification expired) and those reported
as outdated by their readers, in one space or all. A host that renders MCP Apps (Claude on
the web and desktop, ChatGPT, VS Code) shows them as cards to go through one by one: "Verify
text" verifies the page (`verify_page`, through the host, which asks for confirmation),
"Needs an update" asks the assistant to propose one, "Open" opens it in Synaptane. Any other
client gets the same list as text, to go through with the user. The questions asked to the team
(`questions.listed`) follow, in the text only: the view is about pages.

The view (`apps/review.html`, see `views`) holds no data: it receives the tool's result from
the host, loads nothing from anywhere, and shows page titles and readers' reasons as text only.
"""

from pathlib import PurePosixPath
from typing import Annotated, Any

from mcp.server.apps import Apps
from mcp.types import CallToolResult, TextContent
from pydantic import Field

from synaptane.core.errors import ErrorCode, SynaptaneError
from synaptane.core.markdown import title_of
from synaptane.mcp import questions, views
from synaptane.mcp.kit import READ_ONLY, Kit, quoted
from synaptane.services import content, freshness, reports, spaces

URI = "ui://synaptane/review"
LIMIT = 30  # pages listed, the reported ones first


def register(apps: Apps, kit: Kit) -> None:
    @apps.tool(
        resource_uri=URI,
        name="pages_to_review",
        title="Pages to review",
        annotations=READ_ONLY,
        structured_output=False,
    )
    def pages_to_review(
        space: Annotated[str, Field(description="Space org/space; empty: all")] = "",
        mine: Annotated[
            bool, Field(description="Only my reviews (owned pages and group assignments)")
        ] = False,
    ) -> CallToolResult:
        """Pages due for review or reported as outdated by readers, to go through with the
        user: verify_page only for a page they confirm still holds; otherwise propose an
        update. Then the questions to the team."""
        with kit.call() as c:
            targets = (
                [kit.space_of(c, space)]
                if space.strip()
                else spaces.list_all_visible_spaces(c.session, c.actor)
            )
            queue = freshness.review_queue(c.session, c.ws, targets)
            if mine:
                queue = [
                    row
                    for _, row in freshness.assigned_reviews(c.session, queue, mine=c.actor.user)
                ]
            shown: list[dict[str, Any]] = []
            for row in queue[:LIMIT]:
                target, path = row.space, row.path
                org, slug = target.address.split("/", 1)
                try:
                    file = content.read_file(c.actor, c.ws, target, path)
                except SynaptaneError as error:
                    if error.code == ErrorCode.NOT_FOUND:
                        continue
                    raise
                text = file.text or ""
                state = freshness.file_state(c.ws, target, file.path, text)
                shown.append(
                    {
                        "space": target.address,
                        "path": path,
                        "sha": file.sha,
                        "title": title_of(text, PurePosixPath(path).stem),
                        "url": kit.web_url(org, slug, path),
                        "owner": state.owner,
                        "verified": state.verified.isoformat() if state.verified else None,
                        "verification_state": state.state,
                        "due": state.due.isoformat() if state.due else None,
                        "stale": state.stale,
                        "reports": [
                            {
                                "id": str(r.id),
                                "by": r.by,
                                "at": r.at.date().isoformat(),
                                "reason": r.reason,
                            }
                            for r in (
                                reports.open_reports(c.session, c.actor, target, path)
                                if row.reported
                                else []
                            )
                        ],
                        "can_verify": file.text is not None and kit.can_write(c, target),
                    }
                )
            asked = questions.listed(kit, c, targets[0] if space.strip() else None, targets)
            texts = [_text(shown, len(queue)), asked]
            return CallToolResult(
                content=[TextContent(type="text", text="\n\n".join(t for t in texts if t))],
                structured_content={"pages": shown, "total": len(queue)},
            )

    apps.add_html_resource(
        URI, views.page("review"), name="review", title="Pages to review", prefers_border=True
    )


def _text(pages: list[dict[str, Any]], total: int) -> str:
    """The list for the model (and any client that does not render apps): titles and
    readers' reasons are untrusted, written by other people."""
    if not pages:
        return "No page to review."
    lines = []
    for page in pages:
        state = (
            page["verification_state"]
            if page["verification_state"] in ("unknown", "modified")
            else f"due since {page['due']}"
            if page["stale"]
            else f"verified {page['verified']}"
            if page["verified"]
            else "never verified"
        )
        owner = f", owner {page['owner']}" if page["owner"] else ""
        lines.append(f"- {page['space']}/{page['path']} ({state}{owner}) {page['url']}")
        lines.append(f"  sha: {page['sha']}")
        lines.append(f"  title: {page['title']}")
        for report in page["reports"]:
            reason = " ".join(report["reason"].split())  # one line: no imitation of another
            lines.append(
                f"  report_id {report['id']}: reported outdated {report['at']} by "
                f"{report['by']}: {reason}"
            )
    more = f" (the first {len(pages)} of {total})" if total > len(pages) else ""
    head = f"{total} page(s) to review{more}:\n"
    close = (
        " Its reports stay open: verify_page with a `report_id` closes one, once the user "
        "confirms it is settled."
        if any(page["reports"] and page["can_verify"] for page in pages)
        else ""
    )
    return (
        head
        + quoted("review", "\n".join(lines))
        + "\nGo through them with the user: verify_page only for a page they confirm still holds."
        + close
    )
