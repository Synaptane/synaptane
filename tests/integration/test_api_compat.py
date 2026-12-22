"""Clients written for 1.18: within 1.x, the REST API and the MCP tools only change in a
compatible way. They do not know `base_sha`; it becomes mandatory in 2.0."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from synaptane.services import deposits, freshness, reports
from synaptane.services.workspace import Workspace
from synaptane.storage.db import Database
from tests.integration.conftest import token_for
from tests.integration.test_freshness import blob
from tests.integration.test_mcp import Live, live, mcp_calls  # noqa: F401 (fixture)
from tests.integration.test_web import csrf, login
from tests.integration.wikidata import Wiki

PAGE = "serveurs/proxmox.md"
API = "/api/v1/organizations/acme/spaces/infra"


def _open(db: Session, wiki: Wiki) -> int:
    db.expire_all()
    return len(reports.open_reports(db, wiki.alice, wiki.infra, PAGE))


def test_rest_verification_without_a_sha_behaves_as_in_1_18(
    client: TestClient, db: Session, database: Database, ctx: Workspace, wiki: Wiki
) -> None:
    alice = {"Authorization": f"Bearer {token_for(database, 'alice')}"}
    reports.report(db, wiki.bob, ctx, wiki.infra, PAGE, "Horaire erroné.")
    db.commit()
    answer = client.post(f"{API}/verify/{PAGE}", json={}, headers=alice)
    assert answer.status_code == 200, answer.text
    assert answer.json()["freshness"]["verified"] and _open(db, wiki) == 0
    assert answer.headers["X-Deprecated"] == freshness.UNREAD
    # Verified again on the same day, without any report left: still accepted.
    assert client.post(f"{API}/verify/{PAGE}", json={}, headers=alice).json()["commit"] is None

    # A client that says what it read: nothing to announce, and the reports are its own call.
    reports.report(db, wiki.bob, ctx, wiki.infra, PAGE, "Numéro erroné.")
    db.commit()
    sha = client.get(f"{API}/files/{PAGE}", headers=alice).json()["sha"]
    current = client.post(f"{API}/verify/{PAGE}", json={"base_sha": sha}, headers=alice)
    assert current.status_code == 200 and "X-Deprecated" not in current.headers
    assert _open(db, wiki) == 1
    tracking = {"verify": False, "owner": "bob"}
    settings = client.post(f"{API}/verify/{PAGE}", json=tracking, headers=alice)
    assert settings.status_code == 200 and "X-Deprecated" not in settings.headers
    assert _open(db, wiki) == 1


def test_a_web_form_never_verifies_an_unknown_version(
    client: TestClient, ctx: Workspace, wiki: Wiki
) -> None:
    login(client, "alice")
    before = blob(ctx, wiki, PAGE)
    form = {"csrf": csrf(client, f"/o/acme/infra/p/{PAGE}"), "path": PAGE}
    client.post("/o/acme/infra/-/verify", data=form)  # a tab opened before the upgrade
    assert blob(ctx, wiki, PAGE) == before


def test_rest_corrects_a_note_twice_without_its_version(
    client: TestClient, db: Session, database: Database, ctx: Workspace, wiki: Wiki
) -> None:
    alice = {"Authorization": f"Bearer {token_for(database, 'alice')}"}
    created = client.post(f"{API}/inbox", json={"title": "Note", "content": "Un"}, headers=alice)
    assert created.status_code == 201, created.text
    [name] = [i.name for i in deposits.list_items(wiki.alice, ctx, wiki.infra)]
    for text in ("Deux", "Trois"):
        answer = client.patch(f"{API}/inbox/{name}", json={"content": text}, headers=alice)
        assert answer.status_code == 200, answer.text
        assert answer.json()["body"].strip() == text
        assert answer.headers["X-Deprecated"] == deposits.UNREAD
    known = {"content": "Quatre", "base_sha": answer.json()["base_sha"]}
    answer = client.patch(f"{API}/inbox/{name}", json=known, headers=alice)
    assert answer.status_code == 200 and "X-Deprecated" not in answer.headers
    assert client.patch(f"{API}/inbox/{name}", json=known, headers=alice).status_code == 409


def test_mcp_tools_accept_the_arguments_of_1_18(live: Live) -> None:  # noqa: F811
    alice = token_for(live.database, "alice")
    infra: dict[str, object] = {"space": "acme/infra"}
    verified, added = mcp_calls(
        live,
        alice,
        ("verify_page", {**infra, "path": "README.md"}),
        ("inbox_add", {**infra, "title": "Note", "content": "Un"}),
    )
    assert not verified[0] and verified[1].startswith("Page verified on ")
    assert "Warning: base_sha was omitted" in verified[1]
    note = added[1].split("(id: ")[1].split(")")[0]
    for text in ("Deux", "Trois"):
        [(error, answer)] = mcp_calls(live, alice, ("inbox_update", {"id": note, "content": text}))
        assert not error and "Warning: base_sha was omitted" in answer
    [(_, fetched)] = mcp_calls(live, alice, ("fetch", {"id": note}))
    assert "Trois" in fetched
