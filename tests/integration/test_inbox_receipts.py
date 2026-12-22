"""Inbox invariants across retries, simultaneous edits, filing and reversal."""

import json
import re
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from synaptane.core.errors import SynaptaneError
from synaptane.services import accounts, ai_settings, deposits, spaces, tidy, tidy_undo
from synaptane.services.workspace import Workspace
from synaptane.storage.db import Database
from synaptane.storage.models import Space
from tests.htmlutil import parse
from tests.integration.conftest import actor_of, token_for
from tests.integration.test_mcp import Live, live, mcp_calls  # noqa: F401
from tests.integration.test_tidy import Scripted, configure_ai
from tests.integration.test_web import csrf, login
from tests.integration.wikidata import Wiki, native_pdf


def _drop(
    db: Session,
    database: Database,
    ctx: Workspace,
    wiki: Wiki,
    body: str,
    files: list[tuple[str, bytes]] | None = None,
) -> str:
    path = deposits.deposit(
        db,
        database,
        wiki.alice,
        ctx,
        wiki.infra,
        title="Réunion",
        body=body,
        source="email",
        attachments=files,
    )
    db.commit()
    return path.rsplit("/", 1)[-1]


def test_two_files_survive_partial_filing_and_retry(
    db: Session, database: Database, ctx: Workspace, wiki: Wiki
) -> None:
    configure_ai(db, ctx, wiki)
    a, b = native_pdf("Quote"), native_pdf("Appendix")
    name = _drop(db, database, ctx, wiki, "Devis", [("A.pdf", a), ("B.pdf", b)])
    repo = ctx.local_repository(wiki.infra)
    first = Scripted(
        [
            [
                ("read_inbox_item", {"item": name}),
                (
                    "file_attachment",
                    {"item": name, "attachment": "A.pdf", "path": "docs/quote.pdf"},
                ),
                ("mark_done", {"item": name, "summary": "done"}),
                ("finish", {"summary": "Everything filed"}),
            ]
        ]
    )
    one = tidy.run(database, ctx, wiki.infra.id, trigger="manual", factory=first.factory)
    assert one and one.items_done == 0 and one.items_left == 1
    assert "Everything filed" not in one.summary
    assert "B.pdf" in deposits.read_item(wiki.alice, ctx, wiki.infra, name).reason
    assert deposits.read_attachment(wiki.alice, ctx, wiki.infra, name, "B.pdf") == b
    second = Scripted(
        [
            [
                ("read_inbox_item", {"item": name}),
                ("file_attachment", {"item": name, "attachment": "A.pdf", "path": "other.pdf"}),
                (
                    "file_attachment",
                    {"item": name, "attachment": "B.pdf", "path": "docs/annex.pdf"},
                ),
                ("mark_done", {"item": name, "summary": "done"}),
            ]
        ]
    )
    two = tidy.run(database, ctx, wiki.infra.id, trigger="manual", factory=second.factory)
    assert two and two.items_done == 1
    assert "docs/quote.pdf" in second.results[1].content
    assert repo.blob("content/docs/quote.pdf") == a and repo.blob("content/docs/annex.pdf") == b
    assert repo.blob("content/other.pdf") is None
    receipt = tidy_undo.receipt(db, wiki.bob, ctx, wiki.infra, name, pending=False)
    assert receipt and receipt.note.attachments == {
        "A.pdf": "docs/quote.pdf",
        "B.pdf": "docs/annex.pdf",
    }
    # A Git rename from inbox to wiki must also restore its source on partial undo.
    done = tidy_undo.undo_pages(
        db, database, wiki.alice, ctx, wiki.infra, two.id, ["docs/annex.pdf"]
    )
    assert done.notes_back == ["Réunion"]
    assert deposits.read_attachment(wiki.alice, ctx, wiki.infra, name, "B.pdf") == b
    assert repo.blob("content/docs/quote.pdf") == a


@pytest.mark.parametrize("concurrent", [False, True])
def test_final_attachment_check_after_tool_calls_or_concurrent_commit(
    db: Session, database: Database, ctx: Workspace, wiki: Wiki, concurrent: bool
) -> None:
    configure_ai(db, ctx, wiki)
    name = _drop(db, database, ctx, wiki, "Devis", [("A.pdf", b"pdf\x00a")])
    repo = ctx.local_repository(wiki.infra)

    def someone_else(step: int) -> None:
        if concurrent and step == 1:
            repo.commit_changes({"content/a.pdf": b"pdf\x00other"}, ctx.committer, "Other file")

    actions: list[tuple[str, dict[str, Any]]] = [
        ("file_attachment", {"item": name, "attachment": "A.pdf", "path": "a.pdf"}),
        ("mark_done", {"item": name, "summary": "OK"}),
    ]
    if not concurrent:
        actions.append(("delete", {"path": "a.pdf"}))
    model = Scripted([[("read_inbox_item", {"item": name})], actions], on_step=someone_else)
    record = tidy.run(database, ctx, wiki.infra.id, trigger="manual", factory=model.factory)
    assert record and record.items_done == 0
    assert "A.pdf" in deposits.read_item(wiki.alice, ctx, wiki.infra, name).reason
    if concurrent:
        assert repo.blob("content/a.pdf") == b"pdf\x00other"


def test_identical_titles_have_independent_receipts_and_undo(
    client: TestClient, db: Session, database: Database, ctx: Workspace, wiki: Wiki
) -> None:
    configure_ai(db, ctx, wiki)
    a, b = [_drop(db, database, ctx, wiki, word) for word in ("first", "second")]
    login(client, "alice")
    original = f"/o/acme/infra/inbox/{b}"
    token = csrf(client, original)
    version = deposits.read_item(wiki.alice, ctx, wiki.infra, b).base_sha
    model = Scripted(
        [
            [
                ("read_inbox_item", {"item": a}),
                ("read_inbox_item", {"item": b}),
                ("write_page", {"path": "a.md", "content": "# First\n"}),
                ("write_page", {"path": "b.md", "content": "# Second\n"}),
                ("mark_done", {"item": a, "summary": "A", "pages": ["a.md"]}),
                ("mark_done", {"item": b, "summary": "B", "pages": ["b.md"]}),
            ]
        ]
    )
    run = tidy.run(database, ctx, wiki.infra.id, trigger="manual", factory=model.factory)
    assert run and run.items_done == 2 and run.commit
    assert client.get(original).status_code == 200
    assert run.commit[:12] in client.get(original).text
    late = client.post(
        f"/o/acme/infra/-/inbox/{b}/edit",
        data={"base_sha": version, "csrf": token, "title": "Late", "body": "Retain me"},
    )
    assert late.status_code == 409 and "Retain me" in late.text and 'value="b.md"' in late.text
    assert not deposits.list_items(wiki.alice, ctx, wiki.infra)
    for name, path in [(a, "a.md"), (b, "b.md")]:
        result = tidy_undo.receipt(db, wiki.bob, ctx, wiki.infra, name, pending=False)
        assert result and result.note.pages == (path,)
    record = tidy_undo.find_run(db, wiki.infra, run.id)
    ops = record.operations
    record.operations = [
        {k: v for k, v in entry.items() if k not in ("note_id", "pages")} for entry in ops
    ]
    db.commit()
    with pytest.raises(SynaptaneError, match="Several older notes"):
        tidy_undo.undo_pages(db, database, wiki.alice, ctx, wiki.infra, run.id, ["b.md"])
    record.operations = ops
    db.commit()
    tidy_undo.undo_pages(db, database, wiki.alice, ctx, wiki.infra, run.id, ["b.md"])
    db.commit()
    assert [n.name for n in deposits.list_items(wiki.alice, ctx, wiki.infra)] == [b]
    assert "remise dans" in client.get(original).text
    spaces.remove_member(db, wiki.root, wiki.infra, wiki.alice.user)
    db.commit()
    denied = client.get(f"/o/acme/infra/inbox/{a}")
    assert denied.status_code in (403, 404) and run.commit[:12] not in denied.text


def test_conflicting_draft_survives_on_web_and_rest(
    client: TestClient, db: Session, database: Database, ctx: Workspace, wiki: Wiki
) -> None:
    name = _drop(db, database, ctx, wiki, "Début")
    login(client, "alice")
    path = f"/o/acme/infra/inbox/{name}"
    edit = f"/o/acme/infra/-/inbox/{name}/edit"
    token = csrf(client, path)
    match = re.search('name="base_sha" value="([^"]+)"', client.get(path + "?edit=1").text)
    assert match
    form = {"title": "Réunion", "csrf": token, "base_sha": match.group(1)}
    assert client.post(edit, data={**form, "body": "Matin 9 h"}).status_code == 200
    conflict = client.post(edit, data={**form, "body": "Salle 2"})
    assert (
        conflict.status_code == 409 and "Matin 9 h" in conflict.text and "Salle 2" in conflict.text
    )
    assert not parse(conflict.text).select("#merge-note")
    assert "Salle 2" not in deposits.read_item(wiki.alice, ctx, wiki.infra, name).body
    header = {"Authorization": f"Bearer {token_for(database, 'alice')}"}
    api = f"/api/v1/organizations/acme/spaces/infra/inbox/{name}"
    outdated = {"content": "Salle 2", "base_sha": match.group(1)}
    assert client.patch(api, headers=header, json=outdated).status_code == 409
    current = client.get(api, headers=header).json()["base_sha"]
    final = {"content": "Matin 9 h, salle 2", "base_sha": current}
    assert client.patch(api, headers=header, json=final).status_code == 200
    with pytest.raises(SynaptaneError, match="note has changed"):
        deposits.update_item(db, database, wiki.alice, ctx, wiki.infra, name, title="X", body="Y")


@pytest.mark.parametrize("another_edit", [False, True])
def test_merge_proposal_requires_confirmation_against_the_current_revision(
    client: TestClient,
    db: Session,
    database: Database,
    ctx: Workspace,
    wiki: Wiki,
    another_edit: bool,
) -> None:
    name = _drop(db, database, ctx, wiki, "10 h\n\nOrdre du jour\n\nSalle 1")
    login(client, "alice")
    note = f"/o/acme/infra/inbox/{name}"
    edit = f"/o/acme/infra/-/inbox/{name}/edit"
    original = deposits.read_item(wiki.alice, ctx, wiki.infra, name)
    common = {"csrf": csrf(client, note), "base_sha": original.base_sha}
    first = {"title": "Équipe", "body": "9 h\n\nOrdre du jour\n\nSalle 1"}
    assert client.post(edit, data={**common, **first}).status_code == 200
    latest = deposits.read_item(wiki.alice, ctx, wiki.infra, name)
    other = {"title": "Réunion", "body": "10 h\n\nOrdre du jour\n\nSalle 2", "hint": "réunions/"}
    response = client.post(edit, data={**common, **other})
    assert response.status_code == 409
    proposal = parse(response.text).select_one("#merge-note")
    confirm = {field.attrs["name"]: field.attrs["value"] for field in proposal.select("input")}
    confirm["body"] = "".join(str(c) for c in proposal.select_one("textarea").children)
    assert confirm["base_sha"] == latest.base_sha
    assert confirm["title"] == "Équipe" and confirm["hint"] == "réunions/"
    assert confirm["body"] == "9 h\n\nOrdre du jour\n\nSalle 2"
    assert deposits.read_item(wiki.alice, ctx, wiki.infra, name) == latest
    if another_edit:
        third = {**confirm, "body": confirm["body"].replace("Salle 2", "Salle 3")}
        assert client.post(edit, data=third).status_code == 200
        retry = client.post(edit, data=confirm)
        assert retry.status_code == 409 and "Salle 2" in retry.text and "Salle 3" in retry.text
        assert not parse(retry.text).select("#merge-note")
        assert "Salle 3" in deposits.read_item(wiki.alice, ctx, wiki.infra, name).body
    else:
        assert client.post(edit, data=confirm).status_code == 200
        saved = deposits.read_item(wiki.alice, ctx, wiki.infra, name)
        assert saved.body.strip() == confirm["body"]
        assert saved.hint == confirm["hint"] and saved.title == confirm["title"]


def test_mcp_keeps_the_same_id_across_edits_filing_and_undo(live: Live) -> None:  # noqa: F811
    token = token_for(live.database, "alice")
    [(error, raw)] = mcp_calls(
        live, token, ("inbox_add", {"space": "acme/infra", "title": "Draft", "content": "Today"})
    )
    match = re.search(r"id: (inbox:\S+)\)", raw)
    assert not error and match
    identifier = match.group(1)
    name = identifier.rsplit("/", 1)[1]
    [(error, raw)] = mcp_calls(live, token, ("fetch", {"id": identifier}))
    assert not error
    version = json.loads(raw)["metadata"]["base_sha"]
    args = {"id": identifier, "base_sha": version}
    first, second = mcp_calls(
        live,
        token,
        ("inbox_update", {**args, "content": "One"}),
        ("inbox_update", {**args, "content": "Two"}),
    )
    assert not first[0] and second[0] and "changed" in second[1]
    assert live.ws
    with live.database.session() as session:
        space = session.scalar(select(Space).where(Space.slug == "infra"))
        assert space
        root = actor_of(session, accounts.get_user(session, "root"))
        ai_settings.configure(
            session,
            root,
            live.ws.box,
            space.organization,
            provider="anthropic",
            model="claude-opus-5-5",
            api_key="fake",
        )
    model = Scripted(
        [
            [
                ("read_inbox_item", {"item": name}),
                ("write_page", {"path": "one.md", "content": "# One\n"}),
                ("mark_done", {"item": name, "pages": ["one.md"], "summary": "ok"}),
            ]
        ]
    )
    record = tidy.run(live.database, live.ws, space.id, trigger="manual", factory=model.factory)
    assert record and record.commit
    [(error, raw)] = mcp_calls(live, token, ("fetch", {"id": identifier}))
    assert not error, raw
    metadata = json.loads(raw)["metadata"]
    assert metadata["pages"] == ["one.md"] and metadata["commit"] == record.commit
    with live.database.session() as session:
        alice = actor_of(session, accounts.get_user(session, "alice"))
        tidy_undo.undo_pages(session, live.database, alice, live.ws, space, record.id, ["one.md"])
    [(error, raw)] = mcp_calls(live, token, ("fetch", {"id": identifier}))
    assert not error and json.loads(raw)["metadata"]["status"] == "returned"
