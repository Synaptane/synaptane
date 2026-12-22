"""Questions to the team over REST: same rights, limits and audit log as on the website."""

from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from synaptane.core.access import SpaceRole
from synaptane.services import accounts, content, organizations, questions, spaces
from synaptane.services.workspace import Workspace
from synaptane.storage.db import Database
from synaptane.storage.models import AuditEvent, KnowledgeRequest
from tests.integration.conftest import actor_of, make_user, token_for
from tests.integration.wikidata import Wiki

API = "/api/v1/organizations/acme/spaces/infra/questions"
QUERY = "Who restores backups?"
PROXMOX = "serveurs/proxmox.md"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def limited(database: Database, *, inbox: bool) -> dict[str, str]:
    with database.session() as session:
        actor = actor_of(session, accounts.get_user(session, "alice"))
        value, _ = accounts.create_api_token(
            session, actor, "limited", read_only=not inbox, inbox_only=inbox
        )
    return bearer(value)


def refused(answer: Any, status: int, code: str) -> str:
    assert answer.status_code == status, answer.text
    body = answer.json()
    assert set(body) == {"error", "message"} and body["error"] == code
    return str(body["message"])


def test_a_question_from_its_request_to_its_removal(
    client: TestClient, db: Session, database: Database, ctx: Workspace, wiki: Wiki
) -> None:
    alice = bearer(token_for(database, "alice"))
    asked = client.post(API, json={"question": f"  {QUERY} "}, headers=alice)
    assert asked.status_code == 201, asked.text
    item = asked.json()
    assert (item["question"], item["state"], item["mine"]) == (QUERY, "open", True)
    assert item["path"] is None and item["reason"] is None and item["settled_at"] is None
    # Asked twice: the same question, not another one.
    assert client.post(API, json={"question": QUERY}, headers=alice).json()["id"] == item["id"]
    url = f"{API}/{item['id']}"

    declined = client.post(f"{url}/decline", json={"reason": "Stopped in 2024."}, headers=alice)
    assert declined.status_code == 200, declined.text
    assert (declined.json()["state"], declined.json()["reason"]) == ("declined", "Stopped in 2024.")
    message = refused(
        client.post(f"{url}/decline", json={"reason": "Once more."}, headers=alice),
        409,
        "conflict",
    )
    assert "no longer waiting" in message

    answered = client.post(f"{url}/answer", json={"path": "README.md"}, headers=alice).json()
    assert (answered["state"], answered["path"]) == ("answered", "README.md")
    assert answered["reason"] is None and answered["settled_at"]
    # A link is corrected by whoever saw it, never over someone else's correction.
    again = {"path": PROXMOX}
    refused(client.post(f"{url}/answer", json=again, headers=alice), 409, "conflict")
    again["replaces"] = "README.md"
    assert client.post(f"{url}/answer", json=again, headers=alice).json()["path"] == PROXMOX
    refused(client.post(f"{url}/answer", json=again | {"path": "README.md"}, headers=alice), 409,
            "conflict")  # fmt: skip

    content.delete_file(db, database, wiki.alice, ctx, wiki.infra, PROXMOX)
    db.commit()
    listed = client.get(API, headers=bearer(token_for(database, "bob")))
    [lost] = listed.json()
    assert (lost["state"], lost["path"], lost["mine"]) == ("lost", PROXMOX, False)
    assert lost["settled_at"] is None and listed.headers["X-Total-Count"] == "1"

    assert client.delete(url, headers=alice).status_code == 204
    assert client.get(API, headers=alice).json() == []
    refused(client.delete(url, headers=alice), 404, "not_found")
    logged = db.scalars(
        select(AuditEvent.action)
        .where(AuditEvent.action.startswith("question."))
        .order_by(AuditEvent.at)
    ).all()
    assert logged == [
        "question.asked",
        "question.declined",
        "question.answered",
        "question.answered",
        "question.withdrawn",
    ]


def test_who_may_do_what(
    client: TestClient, db: Session, database: Database, ctx: Workspace, wiki: Wiki
) -> None:
    globex = organizations.create_organization(db, wiki.root, slug="globex", name="Globex")
    lab = spaces.create_space(
        db, wiki.root, globex, slug="lab", name="Lab", repo_url=wiki.remote.url
    )
    spaces.set_member(db, wiki.root, lab, make_user(db, "gina"), SpaceRole.CONTRIBUTOR)
    own = questions.ask(db, wiki.bob, wiki.infra, "Asked by Bob", web=True)
    alices = questions.ask(db, wiki.alice, wiki.infra, "Asked by Alice")
    db.commit()
    bob, alice = bearer(token_for(database, "bob")), bearer(token_for(database, "alice"))
    gina = bearer(token_for(database, "gina"))
    read_only, inbox_only = limited(database, inbox=False), limited(database, inbox=True)

    def writes(item: KnowledgeRequest, headers: dict[str, str]) -> list[Any]:
        url = f"{API}/{item.id}"
        return [
            client.post(API, json={"question": QUERY}, headers=headers),
            client.post(f"{url}/answer", json={"path": "README.md"}, headers=headers),
            client.post(f"{url}/decline", json={"reason": "No longer used."}, headers=headers),
            client.delete(url, headers=headers),
        ]

    # A reader, and a token limited to reading or to the inbox, even on one's own question.
    for headers, item in ((bob, own), (read_only, alices), (inbox_only, alices)):
        assert len(client.get(API, headers=headers).json()) == 2
        for answer in writes(item, headers):
            refused(answer, 403, "forbidden")
    # Another organization: like a space that does not exist, in both directions.
    refused(client.get(API, headers=gina), 404, "not_found")
    for answer in writes(own, gina):
        refused(answer, 404, "not_found")
    elsewhere = f"/api/v1/organizations/globex/spaces/lab/questions/{own.id}"
    refused(client.delete(elsewhere, headers=gina), 404, "not_found")
    refused(
        client.post(f"{elsewhere}/decline", json={"reason": "Not ours."}, headers=gina),
        404,
        "not_found",
    )
    # A contributor settles any question, but removes only their own; an administrator, any.
    message = refused(client.delete(f"{API}/{own.id}", headers=alice), 403, "forbidden")
    assert "Only its author" in message
    assert client.delete(f"{API}/{alices.id}", headers=alice).status_code == 204
    root = bearer(token_for(database, "root"))
    assert client.delete(f"{API}/{own.id}", headers=root).status_code == 204
    assert client.get(API).status_code == 401
    db.expire_all()
    assert not db.scalar(select(KnowledgeRequest))


def test_refusals_and_limits(client: TestClient, database: Database, wiki: Wiki) -> None:
    alice = bearer(token_for(database, "alice"))
    refused(client.post(API, json={"question": " "}, headers=alice), 400, "invalid")
    refused(client.post(API, json={"question": "x" * 301}, headers=alice), 400, "invalid")
    secret = {"question": "Is AKIAIOSFODNN7EXAMPLE still used?"}
    refused(client.post(API, json=secret, headers=alice), 422, "secret_detected")
    assert client.post(API, json={}, headers=alice).status_code == 422
    first = client.post(API, json={"question": "Question 0"}, headers=alice).json()
    url = f"{API}/{first['id']}"
    refused(client.post(f"{url}/decline", json={"reason": "no"}, headers=alice), 400, "invalid")
    text = client.post(f"{url}/answer", json={"path": "serveurs/notes.txt"}, headers=alice)
    assert "Markdown" in refused(text, 400, "invalid")
    refused(client.post(f"{url}/answer", json={"path": "no.md"}, headers=alice), 404, "not_found")
    refused(client.delete(f"{API}/{uuid4()}", headers=alice), 404, "not_found")
    assert client.delete(f"{API}/nope", headers=alice).status_code == 422
    french = {**alice, "Accept-Language": "fr"}
    assert "question" in refused(client.delete(f"{API}/{uuid4()}", headers=french), 404,
                                 "not_found").lower()  # fmt: skip

    for n in range(1, questions.MAX_WAITING):
        assert client.post(API, json={"question": f"Question {n}"}, headers=alice).is_success
    message = refused(
        client.post(API, json={"question": "One more"}, headers=alice), 429, "too_many_requests"
    )
    assert "Withdraw one" in message
    assert client.delete(url, headers=alice).status_code == 204  # room again, not this hour
    message = refused(
        client.post(API, json={"question": "One more"}, headers=alice), 429, "too_many_requests"
    )
    assert "per hour" in message


def test_the_list_is_paginated(
    client: TestClient,
    db: Session,
    database: Database,
    ctx: Workspace,
    wiki: Wiki,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(questions, "MAX_WAITING", 100)
    monkeypatch.setattr(questions, "MAX_PER_HOUR", 100)
    for n in range(53):
        questions.ask(db, wiki.alice, wiki.infra, f"Question {n}")
    done = questions.ask(db, wiki.alice, wiki.infra, "Answered")
    questions.respond(db, wiki.alice, ctx, wiki.infra, done.id, "README.md")
    db.commit()
    bob = bearer(token_for(database, "bob"))
    first = client.get(API, headers=bob)
    assert len(first.json()) == 50 and first.headers["X-Total-Count"] == "54"
    rest = client.get(API, params={"offset": 50}, headers=bob).json()
    assert len(rest) == 4 and rest[-1]["state"] == "answered"  # the ones waiting come first
    assert len({q["id"] for q in first.json() + rest}) == 54
    assert len(client.get(API, params={"limit": 2}, headers=bob).json()) == 2
    assert client.get(API, params={"offset": -1}, headers=bob).status_code == 422
