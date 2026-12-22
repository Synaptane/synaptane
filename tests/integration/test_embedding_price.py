"""The price of an embedding model is never applied to another one without being confirmed.

The form is sent as a browser without JavaScript sends it: every field of the page received,
hidden ones included."""

from decimal import Decimal
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from synaptane.services import embedding_budget, semantic
from synaptane.services.workspace import Workspace
from synaptane.storage.db import Database
from synaptane.storage.models import OrgEmbeddingSettings
from tests.integration.conftest import token_for
from tests.integration.test_web import login
from tests.integration.wikidata import Wiki

PAGE = "/o/acme/-/embeddings"
ASKED = "même s’il est identique"
COMPATIBLE = {
    "provider": "openai_compatible",
    "model": "house-embeddings",
    "base_url": "https://one.example.com/v1",
}


class Form(HTMLParser):
    """Fields of the settings form, as displayed."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.fields: dict[str, str] = {}
        self.inside = False
        self.select = ""
        self.feed(html)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        if tag == "form":
            self.inside = values.get("action") == PAGE
        elif not self.inside:
            return
        elif tag == "select":
            self.select = values["name"]
        elif tag == "option" and (self.select not in self.fields or "selected" in values):
            self.fields[self.select] = values["value"]
        elif tag == "input" and (values.get("type") != "checkbox" or "checked" in values):
            self.fields[values["name"]] = values.get("value", "")

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self.inside = False


class Browser:
    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.text = client.get(PAGE).text

    @property
    def fields(self) -> dict[str, str]:
        return Form(self.text).fields

    def send(self, **typed: str) -> dict[str, str]:
        """Changes these fields, saves, and returns the fields of the page received."""
        self.text = self.client.post(PAGE, data={**self.fields, **typed}).text
        return self.fields


@pytest.fixture
def browser(client: TestClient, wiki: Wiki) -> Browser:
    login(client, "root")
    return Browser(client)


def saved(db: Session, wiki: Wiki) -> tuple[str, str, Decimal | None]:
    db.expire_all()
    row = db.get(OrgEmbeddingSettings, wiki.infra.org_id)
    assert row
    return row.provider, row.model, row.price_per_million


def test_the_same_price_is_confirmed_once_for_another_model(
    browser: Browser, db: Session, ctx: Workspace, wiki: Wiki
) -> None:
    browser.send(provider="openai", api_key="sk-old", price_per_million="0,02", monthly_budget="5")
    before = ("openai", "text-embedding-3-small", Decimal("0.02"))
    assert saved(db, wiki) == before
    assert browser.fields["price_per_million"] == "0,02"

    typed = {**COMPATIBLE, "meaning_min_similarity": "0,6", "monthly_budget": "7"}
    shown = browser.send(**typed, api_key="sk-new")
    assert ASKED in browser.text and "text-embedding-3-small" in browser.text
    assert shown["price_per_million"] == "" and shown.items() >= typed.items()
    assert saved(db, wiki) == before  # nothing saved, so nothing indexed at an unknown price
    assert "sk-new" not in browser.text

    # Left empty: the limit needs a price. Nothing typed is lost, and the form does not loop.
    shown = browser.send()
    assert "Indiquez le tarif" in browser.text and ASKED not in browser.text
    assert shown["price_per_million"] == "" and shown.items() >= typed.items()
    assert saved(db, wiki) == before

    browser.send(price_per_million="0,02")
    assert saved(db, wiki) == ("openai_compatible", "house-embeddings", Decimal("0.02"))
    config = semantic.org_config(db, ctx.box, wiki.infra.org_id)
    assert config and config.api_key == "sk-new"
    row = db.get(OrgEmbeddingSettings, wiki.infra.org_id)
    assert row and row.monthly_budget == 7 and row.meaning_min_similarity == 0.6

    browser.send(monthly_budget="8")  # same model: saved at once, price kept
    assert saved(db, wiki)[2] == Decimal("0.02") and ASKED not in browser.text


def test_an_emptied_price_falls_back_on_the_public_one(
    browser: Browser, db: Session, wiki: Wiki
) -> None:
    browser.send(provider="openai", api_key="sk-x", price_per_million="0,05", monthly_budget="5")
    browser.send(model="text-embedding-3-large")
    assert ASKED in browser.text and "0,13" in browser.text  # the public price, if left empty
    browser.send()
    assert saved(db, wiki) == ("openai", "text-embedding-3-large", None)
    rate = embedding_budget.rate_of("openai", "text-embedding-3-large", None)
    assert rate == Decimal("0.13")


def test_a_price_typed_with_the_new_model_is_saved_at_once(
    browser: Browser, db: Session, wiki: Wiki
) -> None:
    browser.send(provider="openai", api_key="sk-x", price_per_million="0,05")
    browser.send(model="text-embedding-3-large", price_per_million="0,1")
    assert saved(db, wiki) == ("openai", "text-embedding-3-large", Decimal("0.1"))


def test_the_price_is_asked_again_for_another_address(
    browser: Browser, db: Session, wiki: Wiki
) -> None:
    """Two hosts rarely bill the same open model at the same price."""
    browser.send(**COMPATIBLE, api_key="sk-x", price_per_million="0,05")
    browser.send(base_url=COMPATIBLE["base_url"] + "/")  # the same address
    assert ASKED not in browser.text
    browser.send(base_url="https://two.example.com/v1", api_key="sk-y")
    assert ASKED in browser.text and "https://one.example.com/v1" in browser.text
    browser.send(price_per_million="0,05")
    row = db.get(OrgEmbeddingSettings, wiki.infra.org_id)
    assert row and row.base_url == "https://two.example.com/v1"
    assert row.price_per_million == Decimal("0.05")


def test_a_price_kept_by_a_refused_form_still_belongs_to_its_model(
    browser: Browser, db: Session, wiki: Wiki
) -> None:
    browser.send(provider="openai", api_key="sk-x", price_per_million="0,05")
    shown = browser.send(
        model="text-embedding-3-large", price_per_million="0,1", meaning_min_similarity="2"
    )
    assert "Indiquez une similarité minimale" in browser.text
    assert shown["price_per_million"] == "0,1" and shown["model"] == "text-embedding-3-large"
    shown = browser.send(model="text-embedding-ada-002", meaning_min_similarity="")
    assert ASKED in browser.text and shown["price_per_million"] == ""
    assert saved(db, wiki)[1:] == ("text-embedding-3-small", Decimal("0.05"))
    shown = browser.send(price_per_million="abc")
    assert shown["price_per_million"] == "abc"
    browser.send(price_per_million="0,1")
    assert saved(db, wiki)[1:] == ("text-embedding-ada-002", Decimal("0.1"))


def test_a_key_typed_for_one_address_is_not_sent_to_another(
    browser: Browser, db: Session, ctx: Workspace, wiki: Wiki
) -> None:
    browser.send(provider="openai", api_key="sk-old", price_per_million="0,05")
    browser.send(**COMPATIBLE, api_key="sk-one")
    assert ASKED in browser.text
    browser.send(base_url="https://two.example.com/v1", price_per_million="0,05")
    assert "Ressaisissez la clé" in browser.text
    config = semantic.org_config(db, ctx.box, wiki.infra.org_id)
    assert config and (config.provider, config.api_key) == ("openai", "sk-old")


def test_a_price_sent_without_the_hidden_fields_is_checked_too(
    browser: Browser, db: Session, wiki: Wiki
) -> None:
    browser.send(provider="openai", api_key="sk-x", price_per_million="0,05")
    fields = {k: v for k, v in browser.fields.items() if k in ("csrf", "provider")}
    answer = browser.client.post(
        PAGE, data={**fields, "model": "text-embedding-3-large", "price_per_million": "0.050"}
    )
    assert ASKED in answer.text and saved(db, wiki)[1] == "text-embedding-3-small"


def test_rest_keeps_a_price_sent_explicitly(
    client: TestClient, db: Session, database: Database, wiki: Wiki
) -> None:
    headers = {"Authorization": f"Bearer {token_for(database, 'root')}"}

    def put(**body: object) -> str | None:
        answer = client.put(
            "/api/v1/organizations/acme/embeddings", json={**COMPATIBLE, **body}, headers=headers
        )
        assert answer.status_code == 200, answer.text
        price: str | None = answer.json()["price_per_million"]
        return price

    def same(price: str | None) -> bool:
        return price is not None and Decimal(price) == Decimal("0.05")

    assert same(put(api_key="sk-x", price_per_million="0.05"))
    assert same(put())  # omitted, same model: kept
    assert same(put(model="other", price_per_million="0.05"))  # stated by the client
    assert put(model="third") is None  # omitted, other model
    assert same(put(model="third", price_per_million="0.05"))
    assert put(model="third", price_per_million=None) is None
