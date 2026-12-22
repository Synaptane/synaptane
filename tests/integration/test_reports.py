"""Pages reported as outdated by their readers: the report, its life (withdrawn, dismissed,
kept after a verification, following a move) and where it shows."""

import re
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from synaptane.core.access import SpaceRole
from synaptane.core.errors import SynaptaneError
from synaptane.services import accounts, content, freshness, organizations, reports, spaces
from synaptane.services import search as search_service
from synaptane.services.workspace import Workspace
from synaptane.storage.db import Database
from synaptane.storage.models import AuditEvent, Space
from tests.integration.conftest import actor_of, make_user, token_for
from tests.integration.teamdata import Team
from tests.integration.test_alert_mails import received, smtp  # noqa: F401
from tests.integration.test_groups import make_group
from tests.integration.test_invitations import Inbox
from tests.integration.test_mcp import Live, in_session, live, mcp_calls  # noqa: F401
from tests.integration.test_web import csrf, login
from tests.integration.wikidata import Wiki

PAGE = "serveurs/proxmox.md"
QUOTED = "«\u202fPlus à 2h.\u202f»"  # French quotes, narrow no-break spaces


def _open(db: Session, wiki: Wiki, path: str = PAGE) -> list[tuple[str, str]]:
    return [(r.by, r.reason) for r in reports.open_reports(db, wiki.bob, wiki.infra, path)]


def test_a_report_stays_open_until_explicitly_closed(
    db: Session, database: Database, ctx: Workspace, wiki: Wiki
) -> None:
    reports.report(db, wiki.bob, ctx, wiki.infra, PAGE, "La sauvegarde tourne à 3h.")
    reports.report(db, wiki.bob, ctx, wiki.infra, PAGE, "  Elle tourne à 4h.  ")  # updated
    reports.report(db, wiki.alice, ctx, wiki.infra, PAGE, "Le serveur a changé.")
    db.commit()
    assert _open(db, wiki) == [("Bob", "Elle tourne à 4h."), ("Alice", "Le serveur a changé.")]
    for path, reason, expected in (
        ("serveurs/notes.txt", "x", "Only Markdown pages"),
        (PAGE, "   ", "Say what is outdated"),
        (PAGE, "x" * 501, "Reason too long"),
        ("absent.md", "x", "Page not found"),
    ):
        with pytest.raises(SynaptaneError, match=expected):
            reports.report(db, wiki.bob, ctx, wiki.infra, path, reason)
    with pytest.raises(SynaptaneError):  # a space Bob cannot read
        reports.report(db, wiki.bob, ctx, wiki.other, "secret.md", "x")

    [hit] = search_service.search(db, wiki.bob, ctx, "nocturne")
    assert hit.reported == 2

    # A moved page keeps its reports.
    content.move_file(db, database, wiki.alice, ctx, wiki.infra, PAGE, "pve.md")
    db.commit()
    assert _open(db, wiki) == [] and len(_open(db, wiki, "pve.md")) == 2

    assert reports.resolve(db, wiki.bob, wiki.infra, "pve.md", reports.WITHDRAWN) == 1
    with pytest.raises(SynaptaneError, match="No open report"):
        reports.resolve(db, wiki.bob, wiki.infra, "pve.md", reports.WITHDRAWN)
    with pytest.raises(SynaptaneError) as reader:
        reports.resolve(db, wiki.bob, wiki.infra, "pve.md", reports.DISMISSED)
    assert reader.value.code == "forbidden"
    assert reports.resolve(db, wiki.alice, wiki.infra, "pve.md", reports.DISMISSED) == 1
    assert _open(db, wiki, "pve.md") == []

    # Verification and report resolution are independent.
    reports.report(db, wiki.bob, ctx, wiki.infra, "pve.md", "Toujours faux.")
    db.commit()
    sha = content.read_file(wiki.alice, ctx, wiki.infra, "pve.md").sha
    freshness.verify_page(db, database, wiki.alice, ctx, wiki.infra, "pve.md", base_sha=sha)
    db.commit()
    assert _open(db, wiki, "pve.md") == [("Bob", "Toujours faux.")]


def test_reports_in_the_web(client: TestClient, wiki: Wiki) -> None:
    login(client, "bob")
    page = client.get(f"/o/acme/infra/p/{PAGE}").text
    assert 'data-test="report-page"' in page and 'data-test="page-reports"' not in page
    token = csrf(client, f"/o/acme/infra/p/{PAGE}")
    reported = client.post(
        "/o/acme/infra/-/report", data={"csrf": token, "path": PAGE, "reason": "Plus à 2h."}
    )
    assert "Page signalée comme obsolète" in reported.text
    assert QUOTED in reported.text and 'value="withdraw"' in reported.text
    assert 'data-test="dismiss-reports"' not in reported.text  # Bob is a reader
    health = client.get("/o/acme/infra/health").text
    assert "Signalée comme obsolète" in health and QUOTED in health
    assert "signalée obsolète" in client.get("/search", params={"q": "nocturne"}).text

    login(client, "alice")
    token = csrf(client, f"/o/acme/infra/p/{PAGE}")
    seen = client.get(f"/o/acme/infra/p/{PAGE}").text
    assert 'data-test="dismiss-reports"' in seen and 'value="withdraw"' not in seen
    dismissed = client.post(
        "/o/acme/infra/-/report/close", data={"csrf": token, "path": PAGE, "action": "dismiss"}
    )
    assert (
        "Signalement écarté" in dismissed.text and 'data-test="page-reports"' not in dismissed.text
    )


def test_reports_over_rest(client: TestClient, database: Database, wiki: Wiki) -> None:
    bob = {"Authorization": f"Bearer {token_for(database, 'bob')}"}
    alice = {"Authorization": f"Bearer {token_for(database, 'alice')}"}
    url = f"/api/v1/organizations/acme/spaces/infra/reports/{PAGE}"
    assert client.post(url, json={"reason": "Plus à 2h."}, headers=bob).status_code == 201
    [found] = client.get(url, headers=alice).json()
    assert (found["by"], found["reason"]) == ("Bob", "Plus à 2h.")
    hits = client.get("/api/v1/search", params={"q": "nocturne"}, headers=bob).json()
    assert hits[0]["reported_outdated"] == 1
    assert client.delete(url, params={"all": "true"}, headers=bob).status_code == 403
    assert client.delete(url, params={"all": "true"}, headers=alice).status_code == 204
    assert client.get(url, headers=bob).json() == []


def test_two_reports_before_due_date_are_addressed_independently(
    client: TestClient,
    db: Session,
    database: Database,
    ctx: Workspace,
    wiki: Wiki,
    smtp: Inbox,  # noqa: F811
) -> None:
    user = wiki.alice.user
    user.email, user.email_verified_at = "alice@example.com", datetime.now(UTC)
    sha = content.read_file(wiki.alice, ctx, wiki.infra, PAGE).sha
    freshness.verify_page(
        db, database, wiki.alice, ctx, wiki.infra, PAGE, base_sha=sha, review_every="1y"
    )
    first = reports.report(db, wiki.bob, ctx, wiki.infra, PAGE, "Horaire erroné.")
    second = reports.report(db, wiki.root, ctx, wiki.infra, PAGE, "Numéro d’astreinte incorrect.")
    first.created_at -= timedelta(hours=2)
    second.created_at -= timedelta(hours=4)
    db.commit()
    assert not freshness.space_states(ctx, wiki.infra)[PAGE].stale
    monday = datetime.now(UTC).replace(hour=10, minute=0)
    monday -= timedelta(days=monday.weekday())
    assert freshness.send_reminders(database, ctx, monday) == 1
    [message] = smtp.messages
    to, _, body = received(message)
    assert to == "alice@example.com" and "signalements × 2" in body
    login(client, "alice")
    assert "2 signalements ouverts" in client.get("/").text
    url = f"/o/acme/infra/p/{PAGE}"
    html = client.get(url).text
    assert html.count('data-test="close-report"') == 2
    response = client.post(
        "/o/acme/infra/-/report/close",
        data={
            "csrf": csrf(client, url),
            "path": PAGE,
            "action": "close",
            "report_id": str(first.id),
        },
    )
    assert (
        "Numéro d’astreinte incorrect." in response.text and "Horaire erroné." not in response.text
    )
    assert "1 signalement ouvert" in client.get("/").text
    api = "/api/v1/organizations/acme/spaces/infra/reports/"
    bob = {"Authorization": f"Bearer {token_for(database, 'bob')}"}
    alice = {"Authorization": f"Bearer {token_for(database, 'alice')}"}
    report_id = str(second.id)
    assert client.get(api + PAGE, headers=bob).json()[0]["id"] == report_id
    target = f"{api}{PAGE}?report_id={report_id}"
    assert client.delete(target, headers=bob).status_code == 403
    assert client.delete(f"{api}README.md?report_id={report_id}", headers=alice).status_code == 404
    assert client.delete(target, headers=alice).status_code == 204
    assert not client.get(api + PAGE, headers=bob).json()
    assert reports.median_hours(db, wiki.bob, wiki.infra) == 3.0
    assert "3.0 h" in client.get("/o/acme/infra/health").text


def test_missing_owner_routes_only_to_authorized_relays(
    db: Session, ctx: Workspace, team: Team
) -> None:
    wiki = team.wiki
    reports.report(db, wiki.bob, ctx, wiki.infra, PAGE, "Nouvel horaire")
    db.commit()

    def recipients() -> set[str]:
        queue = freshness.review_queue(db, ctx, [wiki.infra])
        return {u.username for u, row in freshness.assigned_reviews(db, queue) if row.path == PAGE}

    assert recipients() == {"carol"}  # explicit organization admin
    make_group(db, team, members=("dora",), roles={"infra": "reader"})
    assert recipients() == {"carol"}
    make_group(db, team, "Relais", members=("dora",), roles={"infra": "contributor"})
    assert recipients() == {"dora"}


def test_an_assistant_closes_one_report_and_leaves_the_others(live: Live) -> None:  # noqa: F811
    """A page fixed and verified with its `base_sha` keeps its reports: the assistant closes
    the one the user says is settled, by the id it read, without verifying the page."""
    assert live.ws is not None
    with live.database.session() as db:
        infra = db.scalars(select(Space).where(Space.slug == "infra")).one()
        bob = actor_of(db, accounts.get_user(db, "bob"))
        root = actor_of(db, accounts.get_user(db, "root"))
        mine = actor_of(db, accounts.get_user(db, "alice"))
        reports.report(db, bob, live.ws, infra, "README.md", "It runs at 3.\nNot at 2.")
        reports.report(db, root, live.ws, infra, "README.md", "Wrong phone number.")
        reports.report(db, mine, live.ws, infra, "README.md", "Dead link.")
        ids = {r.by: str(r.id) for r in reports.open_reports(db, mine, infra, "README.md")}
        globex = organizations.create_organization(db, root, slug="globex", name="Globex")
        lab = spaces.create_space(
            db, root, globex, slug="lab", name="Lab", repo_url="https://example.com/lab.git"
        )
        spaces.set_member(db, root, lab, make_user(db, "gina"), SpaceRole.CONTRIBUTOR)
        read_only, _ = accounts.create_api_token(db, mine, "reading", read_only=True)
    alice = token_for(live.database, "alice")
    page: dict[str, object] = {"space": "acme/infra", "path": "README.md"}

    def close(report_id: str, **other: object) -> tuple[str, dict[str, object]]:
        return ("verify_page", {**page, "report_id": report_id, **other})

    read, listed = mcp_calls(live, alice, ("read", page), ("pages_to_review", {}))
    for _, text in (read, listed):
        # One line per report: a reason cannot pass for another report.
        assert all(re.search(rf"{i}.*{by}: ", text) for by, i in ids.items()), text
        assert "It runs at 3. Not at 2." in text and "report_id" in text

    [(_, reader)] = mcp_calls(live, token_for(live.database, "bob"), ("read", page), writer=False)
    assert ids["Bob"] in reader and "verify_page" not in reader  # not offered to a reader

    # A reader, a read-only token and another organization close nothing.
    async def attempt(session: Any) -> tuple[bool, str]:
        done = await session.call_tool(*close(ids["Bob"]))
        return bool(done.is_error), done.content[0].text

    for token, why in (
        (token_for(live.database, "bob"), "You are a reader of acme/infra"),
        (read_only, "Read-only personal token"),
        (token_for(live.database, "gina"), 'Space "acme/infra" not found'),
    ):
        error, text = in_session(live, token, attempt)
        assert error and text.startswith(why), text

    sha = re.search(r"^sha: (\w+)", read[1], re.MULTILINE)
    assert sha
    results = mcp_calls(
        live,
        alice,
        close("nope"),
        close("00000000-0000-0000-0000-000000000000"),
        close(ids["Bob"], path="other.md"),
        close(ids["Bob"], owner="ada"),  # one thing at a time: nothing is closed
        close(ids["Bob"], base_sha=sha[1]),
        close(ids["Bob"]),
        ("read", page),
    )
    assert [error for error, _ in results] == [True] * 4 + [False, True, False], results
    assert "read" in results[0][1] and "No open report" in results[1][1]
    assert "2 still open" in results[4][1] and "not verified" in results[4][1]
    assert "No open report" in results[5][1]
    after = results[6][1]
    assert "verified: never" in after and "reported_outdated: 2" in after
    assert ids["Bob"] not in after and ids["Alice"] in after
    [(error, _), (_, cleared)] = mcp_calls(live, alice, close("all"), ("read", page))
    assert not error and "reported_outdated" not in cleared
    with live.database.session() as db:
        logged = db.scalars(
            select(AuditEvent)
            .where(AuditEvent.action == "page.report_dismissed")
            .order_by(AuditEvent.at)
        ).all()
        assert [e.details["report_id"] for e in logged] == [ids["Bob"], "all"]
