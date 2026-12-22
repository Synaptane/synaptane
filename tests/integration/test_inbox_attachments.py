"""Attachments of a note, from their filing to its closing: completed, moved or useless files."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from synaptane.services import content, deposits, tidy, tidy_undo
from synaptane.services.workspace import Workspace
from synaptane.storage.db import Database
from synaptane.storage.models import TidyRun
from tests.integration.test_inbox_receipts import _drop
from tests.integration.test_tidy import Scripted, configure_ai
from tests.integration.test_web import login
from tests.integration.wikidata import Wiki

Call = tuple[str, dict[str, Any]]
PLAN = b"# Plan\n\nServer room, rack 2.\n"
SIGNATURE = b"\x89PNG\r\n\x1a\nsignature"


@pytest.fixture(autouse=True)
def _ai(db: Session, ctx: Workspace, wiki: Wiki) -> None:
    configure_ai(db, ctx, wiki)


def _run(database: Database, ctx: Workspace, wiki: Wiki, *calls: Call) -> tuple[TidyRun, list[str]]:
    model = Scripted([list(calls)])
    record = tidy.run(database, ctx, wiki.infra.id, trigger="manual", factory=model.factory)
    assert record
    return record, [r.content for r in model.results]


def test_an_attachment_completed_and_moved_in_the_run_is_filed(
    db: Session, database: Database, ctx: Workspace, wiki: Wiki
) -> None:
    name = _drop(db, database, ctx, wiki, "Plan", [("plan.md", PLAN)])
    record, answers = _run(
        database,
        ctx,
        wiki,
        ("read_inbox_item", {"item": name}),
        ("file_attachment", {"item": name, "attachment": "plan.md", "path": "plan.md"}),
        ("append_page", {"path": "plan.md", "content": "See [the servers](README.md)."}),
        ("move", {"source": "plan.md", "target": "serveurs/plan.md"}),
        ("mark_done", {"item": name, "summary": "Filed", "pages": ["serveurs/plan.md"]}),
    )
    assert record.items_done == 1, answers
    receipt = tidy_undo.receipt(db, wiki.bob, ctx, wiki.infra, name, pending=False)
    assert receipt and receipt.note.attachments == {"plan.md": "serveurs/plan.md"}


def test_a_page_edited_between_two_runs_is_not_filed_twice(
    db: Session, database: Database, ctx: Workspace, wiki: Wiki
) -> None:
    files = [("plan.md", PLAN), ("photo.bin", b"\x00photo")]
    name = _drop(db, database, ctx, wiki, "Plan", files)
    first, _ = _run(
        database,
        ctx,
        wiki,
        ("read_inbox_item", {"item": name}),
        ("file_attachment", {"item": name, "attachment": "plan.md", "path": "plan.md"}),
        ("mark_done", {"item": name, "summary": "Filed"}),  # the photo is forgotten
    )
    assert first.items_left == 1
    left = deposits.read_item(wiki.alice, ctx, wiki.infra, name)
    assert "photo.bin" in left.reason and "plan.md" not in left.reason
    assert left.filed == {"plan.md": "plan.md"}

    sha = content.read_file(wiki.alice, ctx, wiki.infra, "plan.md").sha
    edited = PLAN + b"\nRack 3 since May.\n"
    content.write_file(db, database, wiki.alice, ctx, wiki.infra, "plan.md", edited, base_sha=sha)
    # Correcting the note keeps what is known of its files.
    deposits.update_item(
        db,
        database,
        wiki.alice,
        ctx,
        wiki.infra,
        name,
        title="Plan",
        body="Plan of the room",
        base_sha=left.base_sha,
    )
    db.commit()
    second, answers = _run(
        database,
        ctx,
        wiki,
        ("read_inbox_item", {"item": name}),
        ("file_attachment", {"item": name, "attachment": "plan.md", "path": "copy.md"}),
        ("file_attachment", {"item": name, "attachment": "photo.bin", "path": "photo.bin"}),
        ("mark_done", {"item": name, "summary": "Filed"}),
    )
    assert second.items_done == 1 and "Already filed in plan.md" in answers[1]
    repo = ctx.local_repository(wiki.infra)
    assert repo.blob("content/plan.md") == edited and repo.blob("content/copy.md") is None


def test_a_deleted_destination_is_missing_again(
    db: Session, database: Database, ctx: Workspace, wiki: Wiki
) -> None:
    name = _drop(db, database, ctx, wiki, "Plan", [("plan.md", PLAN)])
    record, answers = _run(
        database,
        ctx,
        wiki,
        ("read_inbox_item", {"item": name}),
        ("file_attachment", {"item": name, "attachment": "plan.md", "path": "plan.md"}),
        ("append_page", {"path": "plan.md", "content": "Rack 3."}),
        ("delete", {"path": "plan.md"}),
        ("mark_done", {"item": name, "summary": "Filed"}),
    )
    assert record.items_left == 1 and "plan.md" in answers[-1]
    assert deposits.read_item(wiki.alice, ctx, wiki.infra, name).filed == {}


def test_a_useless_attachment_is_discarded_with_its_reason(
    client: TestClient, db: Session, database: Database, ctx: Workspace, wiki: Wiki
) -> None:
    files = [("plan.md", PLAN), ("signature.png", SIGNATURE)]
    name = _drop(db, database, ctx, wiki, "Plan", files)
    why = "Logo of an email signature, no information."
    discard = {"item": name, "attachment": "signature.png"}
    record, answers = _run(
        database,
        ctx,
        wiki,
        ("discard_attachment", {**discard, "reason": why}),  # not read yet: refused
        ("read_inbox_item", {"item": name}),
        ("discard_attachment", {**discard, "reason": "no"}),  # no reason: refused
        ("discard_attachment", {**discard, "reason": why}),
        ("file_attachment", {"item": name, "attachment": "plan.md", "path": "plan.md"}),
        ("mark_done", {"item": name, "summary": "Filed", "pages": ["plan.md"]}),
    )
    assert "Read the item first" in answers[0] and "Say what this file is" in answers[2]
    assert record.items_done == 1, answers
    receipt = tidy_undo.receipt(db, wiki.bob, ctx, wiki.infra, name, pending=False)
    assert receipt and receipt.note.discarded == {"signature.png": why}
    assert receipt.note.attachments == {"plan.md": "plan.md"}
    login(client, "bob")
    page = client.get(f"/o/acme/infra/inbox/{name}").text
    assert "Pièces jointes non conservées" in page and why in page
    login(client, "alice")
    assert "Pièce jointe non conservée" in client.get("/o/acme/infra/tidy").text
    # Undoing the run brings back the note with all its files.
    tidy_undo.undo_pages(db, database, wiki.alice, ctx, wiki.infra, record.id, ["plan.md"])
    back = deposits.read_attachment(wiki.alice, ctx, wiki.infra, name, "signature.png")
    assert back == SIGNATURE
