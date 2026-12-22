"""A space's "Health" tab: broken links, orphan, empty, untitled, stale (verification overdue)
or old pages.

The computation is `services.health`'s, without AI; the page only displays it, with a link to
each page and, for contributors, to its editor."""

from fastapi import APIRouter
from fastapi.responses import HTMLResponse, Response

from synaptane.core.errors import ErrorCode, SynaptaneError
from synaptane.services import freshness, health, reports
from synaptane.web.pages import WebPage, find_space
from synaptane.web.wiki import owner_label

router = APIRouter()


@router.get("/o/{org_slug}/{space_slug}/health", response_class=HTMLResponse)
def space_health_page(
    page: WebPage, org_slug: str, space_slug: str, months: int = health.STALE_MONTHS
) -> Response:
    actor = page.user_actor()
    space = find_space(page, actor, org_slug, space_slug)
    try:
        report = health.space_health(actor, page.workspace, space, months)
    except SynaptaneError as error:
        if error.code is not ErrorCode.NOT_FOUND:
            raise
        report = None  # space not synced yet
    # Overdue pages are in the report, reported ones in their own list.
    changed = (
        [row for row in freshness.review_queue(page.db, page.workspace, [space]) if not row.urgent]
        if report
        else []
    )
    reported = reports.space_reports(page.db, actor, space)
    overdue = {item.path for item in report.due} if report else set()
    # Both lists show a page overdue and reported, but it is one thing to check.
    again = sum(1 for path, _ in reported if path in overdue)
    return page.render(
        "space-health.html",
        org=space.organization,
        space=space,
        report=report,
        changed=changed,
        median_hours=reports.median_hours(page.db, actor, space),
        reported=reported,
        to_check=report.problems + len(changed) + len(reported) - again if report else 0,
        contribute=page.can_contribute(actor, space),
        owner_label=lambda owner: owner_label(page, owner),
    )
