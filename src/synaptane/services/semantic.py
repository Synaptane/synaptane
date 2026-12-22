"""Optional semantic search per space (see docs/concepts.md, "Search"): settings, chunking,
index, query.

Enabled by an organization admin for a space, with the organization's embedding provider.
Pages are split by section; each chunk is embedded with the page title and its headings. The
index (pgvector) is incremental (Git hash of each file) and can be rebuilt from Git.
"""

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from sqlalchemy import ARRAY, Text, any_, cast, delete, or_, select
from sqlalchemy.orm import Session

from synaptane.ai.base import AIError
from synaptane.ai.embeddings import (
    DEFAULT_EMBEDDING_MODELS,
    EMBEDDING_PROVIDERS,
    KEYLESS_EMBEDDINGS,
    Embedder,
    EmbeddingConfig,
    prefixes,
)
from synaptane.core.access import Action, require
from synaptane.core.errors import forbidden, invalid
from synaptane.core.markdown import title_of
from synaptane.core.security import SecretBox
from synaptane.git.repo import PathRefused, Repository, safe_path
from synaptane.services import Actor, audit, budget, embedding_budget, jobs
from synaptane.services.content import kind_of
from synaptane.services.extraction import pdf_index, read_json, write_json
from synaptane.services.inbox import CONTENT_DIR
from synaptane.services.secrets import (
    CUSTOM_URL_REFUSED,
    check_destination,
    get_org_secret,
    put_org_secret,
)
from synaptane.services.workspace import Workspace
from synaptane.storage.db import Database
from synaptane.storage.models import EmbeddingChunk, Organization, OrgEmbeddingSettings, Space

EMBEDDING_KEY = "embedding"
CHUNK_CHARS = 1500
MAX_CHARS_PER_FILE = 200_000
SEARCH_CHUNKS = 40
EMBED_BATCH = 128  # chunks per call to the provider (which itself splits by 64)
# Files read without yielding any chunk (binary, empty page), with the hash read: stored next
# to the extracted text, outside the database, so they are not read again at each indexing.
NO_PIECES = "embeddings-sans-morceau.json"
log = logging.getLogger("synaptane.semantic")


# --- Settings ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class EmbeddingView:
    provider: str
    model: str
    base_url: str
    has_key: bool
    meaning_min_similarity: float | None = None
    monthly_budget: Decimal | None = None
    price_per_million: Decimal | None = None
    unpriced: bool = False  # billed per use, at a price nobody entered: not counted


def view(session: Session, actor: Actor, box: SecretBox, org: Organization) -> EmbeddingView | None:
    require(actor.access, Action.MANAGE_ORG, org_id=org.id)
    row = session.get(OrgEmbeddingSettings, org.id)
    if row is None:
        return None
    has_key = bool(get_org_secret(session, box, org.id, EMBEDDING_KEY))
    return EmbeddingView(
        row.provider,
        row.model,
        row.base_url,
        has_key,
        row.meaning_min_similarity,
        row.monthly_budget,
        row.price_per_million,
        embedding_budget.unpriced(row.provider, row.model, row.price_per_million, has_key),
    )


FLOOR_REFUSED = "Enter a minimal similarity between 0 and 1 (e.g. 0.55), or leave it empty."


def parse_floor(text: str) -> float | None:
    """Similarity floor typed in a form: empty for none, a decimal comma accepted."""
    text = text.strip().replace(",", ".")
    if not text:
        return None
    try:
        floor = float(text)
    except ValueError:
        raise invalid(FLOOR_REFUSED) from None
    if not 0 < floor < 1:
        raise invalid(FLOOR_REFUSED)
    return floor


def meaning_floor(session: Session, org_id: UUID) -> float | None:
    """Similarity floor of an organization's semantic search, or None (default rule)."""
    row = session.get(OrgEmbeddingSettings, org_id)
    return row.meaning_min_similarity if row is not None else None


def model_of(provider: str, typed: str) -> str:
    """The model entered, or the provider's default one ("" if it has none)."""
    return typed.strip() or DEFAULT_EMBEDDING_MODELS.get(provider, "")


def billed_model(provider: str, model: str, base_url: str) -> str:
    """What a price belongs to, as one readable text. The address counts: two hosts rarely
    bill the same open model at the same price."""
    parts = (provider, model_of(provider, model), base_url.strip().rstrip("/"))
    return " · ".join(part for part in parts if part)


def configure(
    session: Session,
    actor: Actor,
    box: SecretBox,
    org: Organization,
    *,
    provider: str,
    model: str = "",
    base_url: str = "",
    api_key: str | None = None,
    meaning_min_similarity: float | None = None,
    monthly_budget: Decimal | None = None,
    price_per_million: Decimal | None = None,
) -> EmbeddingView:
    """`api_key=None` keeps the key; "" removes it. Changing the model rebuilds the index, and
    drops the similarity floor kept from the previous model (its scale was that model's); a
    new value given at the same time is kept. The price is taken as given: the web form asks
    for it again when the model changes (see `billed_model`)."""
    require(actor.access, Action.MANAGE_ORG, org_id=org.id)
    if provider not in EMBEDDING_PROVIDERS:
        raise invalid("Unknown embedding provider.")
    if meaning_min_similarity is not None and not 0 < meaning_min_similarity < 1:
        raise invalid(FLOOR_REFUSED)
    model = model_of(provider, model)
    if not model:
        raise invalid("Enter the embedding model.")
    base_url = base_url.strip().rstrip("/")
    if provider == "openai_compatible" and not base_url:
        raise invalid("Enter the OpenAI-compatible API address.")
    if base_url and not base_url.startswith(("https://", "http://")):
        raise invalid("Invalid API address.")
    row = session.get(OrgEmbeddingSettings, org.id)
    had_key = bool(get_org_secret(session, box, org.id, EMBEDDING_KEY))
    refused = check_destination(
        superadmin=actor.access.is_superadmin,
        old=(row.provider, row.base_url) if row else None,
        new=(provider, base_url),
        has_key=had_key,
        key_given=api_key is not None,  # new key, or key removed
    )
    if refused:
        raise forbidden(refused) if refused == CUSTOM_URL_REFUSED else invalid(refused)
    if row is None:
        row = OrgEmbeddingSettings(org_id=org.id, provider=provider, model=model)
        session.add(row)
    elif (row.provider, row.model) != (provider, model) and (
        meaning_min_similarity == row.meaning_min_similarity
    ):
        meaning_min_similarity = None
    for value, digits in ((monthly_budget, 2), (price_per_million, 6)):
        if value is not None and (
            not value.is_finite() or not 0 < value < 1_000_000 or round(value, digits) != value
        ):
            raise invalid(
                "Enter a positive budget with at most two decimals and a price with at most six."
            )
    has_key = had_key if api_key is None else bool(api_key.strip())
    if monthly_budget is not None and embedding_budget.unpriced(
        provider, model, price_per_million, has_key
    ):
        raise invalid(embedding_budget.PRICE_NEEDED)
    row.monthly_budget = monthly_budget
    row.price_per_million = price_per_million
    row.provider, row.model, row.base_url = provider, model, base_url
    row.meaning_min_similarity = meaning_min_similarity
    key_change = ""  # what changed, never the key itself
    if api_key is not None:
        put_org_secret(session, box, org.id, EMBEDDING_KEY, api_key.strip(), actor.user.id)
        key_change = "replaced" if api_key.strip() else "removed"
    audit(
        session,
        actor,
        "org.embeddings_configured",
        org_id=org.id,
        provider=provider,
        model=model,
        key=key_change,
        budget=monthly_budget,
        price_per_million=price_per_million,
    )
    for space in session.scalars(
        select(Space).where(Space.org_id == org.id, Space.embeddings_enabled.is_(True))
    ):
        jobs.enqueue(session, "index", space.id)
    session.flush()
    result = view(session, actor, box, org)
    assert result is not None
    return result


def org_config(session: Session, box: SecretBox, org_id: UUID) -> EmbeddingConfig | None:
    row = session.get(OrgEmbeddingSettings, org_id)
    if row is None:
        return None
    key = get_org_secret(session, box, org_id, EMBEDDING_KEY) or ""
    if not key and row.provider not in KEYLESS_EMBEDDINGS:
        return None
    return EmbeddingConfig(row.provider, row.model, key, row.base_url)


def config_for(session: Session, box: SecretBox, space: Space) -> EmbeddingConfig | None:
    """Effective configuration of a space, or None if semantic search is off there."""
    return org_config(session, box, space.org_id) if space.embeddings_enabled else None


def set_enabled(session: Session, actor: Actor, space: Space, enabled: bool) -> None:
    require(actor.access, Action.MANAGE_ORG, org_id=space.org_id)
    space.embeddings_enabled = enabled
    space.embedding_retry_after = None
    if enabled:
        jobs.enqueue(session, "index", space.id)
    else:
        session.execute(delete(EmbeddingChunk).where(EmbeddingChunk.space_id == space.id))
    audit(session, actor, "space.embeddings", space=space, enabled=enabled)


def stats(session: Session, space_id: UUID) -> tuple[int, int]:
    """(indexed files, chunks)."""
    rows = (
        session.execute(select(EmbeddingChunk.path).where(EmbeddingChunk.space_id == space_id))
        .scalars()
        .all()
    )
    return len(set(rows)), len(rows)


# --- Chunking ---------------------------------------------------------------------------------

_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")


@dataclass(frozen=True)
class Piece:
    heading: str  # "Title › Section › Subsection"
    text: str


def _pack(paragraphs: list[str]) -> list[str]:
    chunks, current = [], ""
    for paragraph in paragraphs:
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        while len(paragraph) > CHUNK_CHARS:  # very long paragraph: hard split
            if current:
                chunks.append(current)
                current = ""
            chunks.append(paragraph[:CHUNK_CHARS])
            paragraph = paragraph[CHUNK_CHARS:]
        if current and len(current) + len(paragraph) + 2 > CHUNK_CHARS:
            chunks.append(current)
            current = ""
        current = f"{current}\n\n{paragraph}" if current else paragraph
    if current:
        chunks.append(current)
    return chunks


def split_markdown(text: str, title: str) -> list[Piece]:
    """Chunks by section: each section keeps the trail of its headings."""
    sections: list[tuple[list[str], list[str]]] = [([], [])]
    trail: list[tuple[int, str]] = []
    fence = ""  # inside a code block: a "# comment" is not a heading
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith(("```", "~~~")):
            marker = stripped[:3]
            fence = "" if fence == marker else (fence or marker)
        match = None if fence else _HEADING.match(line)
        if match:
            level, name = len(match.group(1)), match.group(2).strip()
            trail = [(lvl, n) for lvl, n in trail if lvl < level] + [(level, name)]
            sections.append(([n for _, n in trail], []))
        else:
            sections[-1][1].append(line)
    pieces = []
    for path, lines in sections:
        names = [n for n in path if n != title]
        heading = " › ".join([title, *names]) if names else title
        for chunk in _pack("\n".join(lines).split("\n\n")):
            pieces.append(Piece(heading, chunk))
    return pieces


def split_plain(text: str, title: str) -> list[Piece]:
    return [Piece(title, chunk) for chunk in _pack(re.split(r"\n\s*\n", text))]


# --- Index ------------------------------------------------------------------------------------


def _document(version: str) -> str:
    """Git hash of an indexed version (see `_sources`)."""
    return version.partition(":")[0]


def _sources(ws: Workspace, space_id: UUID, repo: Repository) -> dict[str, str]:
    """Indexable files: path (relative to content/) → version, that is the Git hash. For a PDF,
    the digest of its text follows: resuming its extraction changes the text, not the file."""
    found = {}
    for blob in repo.files(CONTENT_DIR):
        relative = blob.path[len(CONTENT_DIR) + 1 :]
        try:
            safe_path(blob.path)
        except PathRefused:  # booby-trapped Git tree (`..`): skipped, not fatal
            log.warning("Embeddings: path refused in the repository, skipped: %r", blob.path)
            continue
        kind = kind_of(blob.path)
        if kind in ("pdf", "office", "image"):
            if not ws.extracted_file(space_id, blob.path).is_file():
                continue
        elif kind == "binary" and blob.size > 2_000_000:
            continue
        pdf = pdf_index(ws.extract_path(space_id), blob.path, blob.sha) if kind == "pdf" else None
        # A PDF whose text is still the one of 1.18 keeps its vectors: nothing to pay again.
        if pdf and not pdf.unpaged:
            found[relative] = f"{blob.sha[:40]}:{pdf.digest[:23]}"  # 64 characters
        else:
            found[relative] = blob.sha
    return found


def _pieces(ws: Workspace, space_id: UUID, repo: Repository, path: str) -> list[Piece]:
    full = f"{CONTENT_DIR}/{path}"
    kind = kind_of(full)
    if kind in ("pdf", "office", "image"):
        text = (ws.extracted_text(space_id, full) or "")[:MAX_CHARS_PER_FILE]
        name = path.rsplit("/", 1)[-1]
        if kind == "pdf" and (pdf := pdf_index(ws.extract_path(space_id), full)):
            return [
                piece
                for page in pdf.pages
                if page.start < len(text)
                for piece in split_plain(
                    text[page.start : page.end], f"{name} › page {page.number}"
                )
            ]
        return split_plain(text, name)
    data = repo.blob(full) or b""
    if b"\0" in data[:8192]:
        return []
    text = data.decode("utf-8", "replace")[:MAX_CHARS_PER_FILE]
    if kind == "markdown":
        return split_markdown(text, title_of(text, path.rsplit("/", 1)[-1]))
    return split_plain(text, path.rsplit("/", 1)[-1])


def index_space(
    database: Database,
    ws: Workspace,
    space_id: UUID,
    repo: Repository,
    config: EmbeddingConfig,
    embedder: Embedder | None = None,
) -> tuple[int, int]:
    """Updates the index. Returns (files embedded, files removed).

    The tokens billed by the provider (default embedder) count towards the organization's AI
    budget for the month, even if indexing stops midway."""
    with database.session() as session:
        found = session.get(Space, space_id)
        if found is None:
            return 0, 0
        org_id = found.org_id

    def vectors_for(texts: list[str]) -> list[list[float]]:
        if embedder is not None:
            return embedder(config, texts)
        return embedding_budget.embed(database.engine, ws, org_id, space_id, "index", config, texts)

    sources = _sources(ws, space_id, repo)
    with database.session() as session:
        indexed = {
            path: (sha, model)
            for path, sha, model in session.execute(
                select(EmbeddingChunk.path, EmbeddingChunk.blob_sha, EmbeddingChunk.model)
                .where(EmbeddingChunk.space_id == space_id)
                .distinct()
            )
        }
        stale = [
            p
            for p, (sha, model) in indexed.items()
            if p not in sources or sha != sources[p] or model != config.model
        ]
        # Same document, text completed since: its vectors serve until the new ones are there
        # (a spent budget can postpone them until next month).
        completed = {
            p
            for p in stale
            if p in sources
            and indexed[p][1] == config.model
            and _document(indexed[p][0]) == _document(sources[p])
        }
        if gone := [p for p in stale if p not in completed]:
            _forget(session, space_id, gone)
    fresh = {p: (sha, config.model) for p, (sha, _) in indexed.items() if p not in stale}
    memo = ws.extract_path(space_id) / NO_PIECES
    known = _no_pieces(memo)
    empty = {p: sha for p, sha in known.items() if sources.get(p) == sha}
    todo = [
        p for p, sha in sources.items() if fresh.get(p, ("", ""))[0] != sha and empty.get(p) != sha
    ]
    prefix = prefixes(config.model)[1]

    vectorised = 0

    def empty_now(path: str) -> None:
        empty[path] = sources[path]
        if path in completed:
            with database.session() as session:
                _forget(session, space_id, [path])

    def store(files: list[tuple[str, list[Piece]]], vectors: list[list[float]]) -> None:
        nonlocal vectorised
        rows, position = [], 0
        for path, pieces in files:
            for n, piece in enumerate(pieces):
                rows.append(
                    EmbeddingChunk(
                        space_id=space_id,
                        path=path,
                        blob_sha=sources[path],
                        chunk=n,
                        heading=piece.heading,
                        text=piece.text,
                        model=config.model,
                        embedding=vectors[position],
                    )
                )
                position += 1
        with database.session() as session:
            if embedder is None:
                current = session.get(Space, space_id, with_for_update=True)
                if not current or config_for(session, ws.box, current) != config:
                    raise embedding_budget.Changed("Embedding settings changed. Retry the search.")
            if replaced := [path for path, _ in files if path in completed]:
                _forget(session, space_id, replaced)
            session.add_all(rows)
        vectorised += len(files)

    def texts(files: list[tuple[str, list[Piece]]]) -> list[str]:
        return [f"{prefix}{p.heading}\n\n{p.text}" for _, pieces in files for p in pieces]

    postponed: embedding_budget.Paused | None = None

    def flush(files: list[tuple[str, list[Piece]]]) -> None:
        """One call to the provider for several files, and a single transaction."""
        nonlocal postponed
        try:
            store(files, vectors_for(texts(files)))
            return
        except embedding_budget.TooLarge as error:
            # One large document must not prevent smaller documents from being indexed.
            if len(files) == 1:
                postponed = error
            else:
                mid = len(files) // 2
                flush(files[:mid])
                flush(files[mid:])
            return
        except AIError as error:
            if isinstance(error, embedding_budget.Paused) or error.transient or len(files) == 1:
                raise
        for single in files:  # batch refused: file by file, without blocking the others
            try:
                store([single], vectors_for(texts([single])))
            except AIError as error:
                if isinstance(error, embedding_budget.Paused) or error.transient:
                    raise
                log.warning("Embeddings: %s skipped (%s)", single[0], error)

    batch: list[tuple[str, list[Piece]]] = []
    try:
        for path in todo:
            pieces = _pieces(ws, space_id, repo, path)
            if pieces:
                batch.append((path, pieces))
            else:
                empty_now(path)
            if sum(len(p) for _, p in batch) >= EMBED_BATCH:
                flush(batch)
                batch = []
        if batch:
            flush(batch)
    except embedding_budget.Changed:
        return vectorised, len([p for p in stale if p not in sources])
    except embedding_budget.Paused as error:
        postponed = error
    finally:  # even after a provider outage: these reads are done for good
        if empty != known:
            write_json(memo, empty)
    retry = None
    if postponed:
        log.info("Embedding index paused for %s: %s", space_id, postponed)
        retry = (
            datetime.now(UTC) + timedelta(minutes=1)
            if isinstance(postponed, embedding_budget.Busy)
            else budget.month_start(budget.month_start() + timedelta(days=32))
        )
    with database.session() as session:
        current = session.get(Space, space_id, with_for_update=True)
        if current and current.embeddings_enabled:
            current.embedding_retry_after = retry
    return vectorised, len([p for p in stale if p not in sources])


def _forget(session: Session, space_id: UUID, paths: list[str]) -> None:
    session.execute(
        delete(EmbeddingChunk).where(
            EmbeddingChunk.space_id == space_id, EmbeddingChunk.path.in_(paths)
        )
    )


def _no_pieces(memo: Path) -> dict[str, str]:
    """Path → hash of the files read without any chunk. Damaged file: everything is read
    again."""
    raw = read_json(memo)
    if not isinstance(raw, dict):
        return {}
    return {p: sha for p, sha in raw.items() if isinstance(p, str) and isinstance(sha, str)}


def clear(session: Session, space_id: UUID) -> None:
    session.execute(delete(EmbeddingChunk).where(EmbeddingChunk.space_id == space_id))


# --- Query ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class SemanticHit:
    path: str
    heading: str
    text: str
    similarity: float


@dataclass(frozen=True)
class Scope:
    """Same path/date predicate in ripgrep and pgvector, before either ranking cutoff."""

    folder: str = ""
    changed: frozenset[str] | None = None

    def includes(self, path: str) -> bool:
        return (not self.folder or path == self.folder or path.startswith(self.folder + "/")) and (
            self.changed is None or path in self.changed
        )


def nearest(
    session: Session,
    space_id: UUID,
    model: str,
    vector: list[float],
    limit: int = 20,
    *,
    scope: Scope = Scope(),
    gap: float = 0.0,
) -> tuple[list[SemanticHit], SemanticHit | None]:
    """Closest pages (best chunk of each page), from closest to least close, then the closest
    page left out when it is within `gap` of the first one."""
    distance = EmbeddingChunk.embedding.cosine_distance(vector)
    path = EmbeddingChunk.path
    query = select(path, EmbeddingChunk.heading, EmbeddingChunk.text, distance).where(
        EmbeddingChunk.space_id == space_id, EmbeddingChunk.model == model
    )
    if scope.folder:
        query = query.where(
            or_(path == scope.folder, path.startswith(scope.folder + "/", autoescape=True))
        )
    if scope.changed is not None:
        # Even a single import can touch more files than PostgreSQL permits bind variables.
        query = query.where(path == any_(cast(list(scope.changed), ARRAY(Text))))
    rows = session.execute(
        query.order_by(distance, path, EmbeddingChunk.chunk).limit(SEARCH_CHUNKS)
    ).all()
    best: dict[str, SemanticHit] = {}
    for name, heading, text, value in rows:
        if name not in best:
            best[name] = SemanticHit(name, heading, text, 1.0 - float(value))
    pages = list(best.values())
    if len(pages) > limit:
        return pages[:limit], pages[limit]
    if len(rows) < SEARCH_CHUNKS or 1.0 - float(rows[-1][3]) < pages[0].similarity - gap:
        return pages, None
    # Long documents can fill the chunks read: is another page as close?
    row = session.execute(query.where(path.not_in(best)).order_by(distance).limit(1)).first()
    return pages, SemanticHit(row[0], row[1], row[2], 1.0 - float(row[3])) if row else None
