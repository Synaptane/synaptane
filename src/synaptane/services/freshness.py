"""Verification and freshness of pages: who answers for them, when they were verified, when
to review them. Everything is in the page's YAML front matter, hence in Git (who verified and
when: the history tells):

    ---
    owner: ada            # username of an account, or free-form name
    verified: 2026-10-03  # date of the last verification
    verified_sha256: …    # fingerprint of the reviewed content, excluding these fields
    review_every: 6m      # 90d, 12w, 6m, 1y; missing: the space's interval; never: never
    reconfirmed: 2        # verified again twice with no change in between: interval × 4
    ---

Verification covers one version. A Markdown page can be verified, stale, modified since
verification, of unknown reference (legacy metadata), or never verified. A changed page
keeps its historical date but no longer receives the verification bonus.

A page that still holds needs less attention: each verification with no change since the
previous one doubles its interval (`reconfirmed`), up to two years. A change to the page, or
a new interval chosen by a person, starts again from its interval.

Lenient reading: a missing or malformed front matter or an unreadable value never raises; the
field concerned is simply ignored. Minimal writing: only the lines of the tracking fields change
(the block is created if it does not exist), the rest of the text is kept byte for byte.

A commit that only changes these fields is not a change for the tidy run to review
(`without_verification`, used by `services.changes`), and AI agents can neither erase nor
change them by rewriting a page (`keep_verification`).
"""

import calendar
import hashlib
import json
import logging
import re
import threading
from collections import OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from synaptane.core.access import Action, can
from synaptane.core.errors import SynaptaneError, conflict, invalid, not_found
from synaptane.git.repo import GitError, Repository
from synaptane.services import Actor, load_actor, reports
from synaptane.services.inbox import CONTENT_DIR
from synaptane.services.workspace import Workspace
from synaptane.storage.db import Database
from synaptane.storage.models import AuditEvent, GroupMember, GroupSpaceRole, OrgMember, Space, User

log = logging.getLogger("synaptane.freshness")

OWNER, VERIFIED, REVIEW, RECONFIRMED = "owner", "verified", "review_every", "reconfirmed"
DIGEST = "verified_sha256"
FIELDS = (OWNER, VERIFIED, REVIEW, RECONFIRMED, DIGEST)
HISTORY_LIMIT = 50
MAX_RECONFIRMED = 10
STRETCH_LIMIT_DAYS = 730  # a doubled interval stops at two years (a longer one stays as is)
VERIFIED_STATE, STALE_STATE, NEVER_STATE = "verified", "stale", "never"
NEVER = "never"  # explicit interval: never to review, even if the space has one
MARKDOWN = (".md", ".markdown")
PREFIX = CONTENT_DIR + "/"
MAX_PAGE = 2 * 1024 * 1024  # beyond that, a page is not read (as for rendering)
MAX_OWNER = 120
COMMIT_SUBJECT = "Page verified"  # start of the message of a verification commit
SETTINGS_SUBJECT = "Page tracking updated"  # owner or interval only
# Search ranking: a slight boost for verified, up-to-date pages, a slight penalty for pages
# to review. Multiplicative: relevance stays the first criterion.
SEARCH_BONUS = 1.10
SEARCH_MALUS = 0.93

_FRONT = re.compile(r"\A(﻿?)---[ \t]*(\r?\n)(.*?)^(?:---|\.\.\.)[ \t]*(?:\r?\n|\Z)", re.S | re.M)
_KEY = re.compile(r"^([A-Za-z_][\w-]*)[ \t]*:(?:[ \t]+|$)")
_SHA256 = re.compile(r"[a-f0-9]{64}")


# --- Review interval ------------------------------------------------------------------------


@dataclass(frozen=True)
class Period:
    count: int
    unit: str  # d, w, m or y

    def __str__(self) -> str:
        return f"{self.count}{self.unit}"

    @property
    def days(self) -> float:
        return self.count * {"d": 1, "w": 7, "m": 365.25 / 12, "y": 365.25}[self.unit]

    def stretched(self, times: int) -> "Period":
        """The interval doubled `times` times, two years at most (unless it is longer)."""
        period = self
        for _ in range(times):
            doubled = Period(period.count * 2, period.unit)
            if doubled.days > STRETCH_LIMIT_DAYS + 1:
                limit = Period(2, "y")
                period = limit if limit.days > period.days else period
                break
            period = doubled
        if period.unit == "m" and period.count % 12 == 0:
            return Period(period.count // 12, "y")
        return period

    def after(self, start: date) -> date:
        if self.unit == "d":
            return start + timedelta(days=self.count)
        if self.unit == "w":
            return start + timedelta(weeks=self.count)
        months = self.count * (12 if self.unit == "y" else 1)
        year, month = divmod(start.month - 1 + months, 12)
        year += start.year
        day = min(start.day, calendar.monthrange(year, month + 1)[1])
        return date(year, month + 1, day)


_UNITS = {
    **dict.fromkeys(("d", "j", "day", "days", "jour", "jours"), "d"),
    **dict.fromkeys(("w", "s", "sem", "week", "weeks", "semaine", "semaines"), "w"),
    **dict.fromkeys(("m", "mo", "month", "months", "mois"), "m"),
    **dict.fromkeys(("y", "a", "an", "ans", "year", "years", "année", "années"), "y"),
}
_NEVER_WORDS = {"never", "jamais", "none", "non", "no", "false", "0"}
_PERIOD = re.compile(r"(\d{1,4})\s*([^\W\d_]*)")


def parse_period(value: object) -> Period | str | None:
    """`90d`, `12w`, `6m`, `1y` (and `90 jours`, `6 mois`, `1 an`…) → Period; `never`
    (or `jamais`, `0`) → NEVER; empty or unreadable → None (the space's interval)."""
    text = str(value or "").strip().strip("'\"").strip().lower()
    if not text:
        return None
    if text in _NEVER_WORDS:
        return NEVER
    match = _PERIOD.fullmatch(text)
    if match is None:
        return None
    count, unit = int(match[1]), _UNITS.get(match[2] or "d")
    if unit is None or count <= 0:
        return NEVER if count == 0 and unit else None
    limits = {"d": 3660, "w": 520, "m": 120, "y": 10}
    return Period(min(count, limits[unit]), unit)


def clean_period(value: str) -> str:
    """Interval as entered (form, REST, MCP) → stored form (`6m`, `never`, "").
    An unreadable value is refused rather than ignored."""
    if not value.strip():
        return ""
    parsed = parse_period(value)
    if parsed is None:
        raise invalid(
            "Invalid review period: {value}. Examples: 90d (days), 12w (weeks), 6m (months), "
            "1y (year), never.",
            value=value.strip()[:40],
        )
    return str(parsed)


# --- Reading the front matter ---------------------------------------------------------------


@dataclass(frozen=True)
class Meta:
    """Verification fields of a page, as written (raw values kept)."""

    owner: str = ""
    verified: date | None = None
    review_every: str = ""
    raw: dict[str, str] = field(default_factory=dict)  # field present → value as written
    reconfirmed: int = 0  # verifications in a row with no change: interval doubled each time

    # Kept in the per-blob cache, independently from the history of the particular path.
    current: str = ""
    reference: str = ""

    @property
    def empty(self) -> bool:
        return not self.raw

    @property
    def legacy(self) -> bool:
        """Verified in the 1.18 format: a date, and the text reviewed only in the history."""
        return self.verified is not None and DIGEST not in self.raw


def _value(raw: str) -> str:
    """Simple YAML value: quotes removed, trailing comment removed."""
    raw = raw.strip()
    if raw.startswith('"'):
        try:
            decoded, _ = json.JSONDecoder().raw_decode(raw)
            return str(decoded).strip()
        except ValueError:
            return raw.strip('"').strip()
    if raw.startswith("'"):
        match = re.match(r"'((?:[^']|'')*)'", raw)
        return (match[1] if match else raw.strip("'")).replace("''", "'").strip()
    return re.split(r"\s+#", raw, maxsplit=1)[0].strip()


def _date(text: str) -> date | None:
    try:
        return date.fromisoformat(text.strip()[:10])
    except ValueError:
        return None


def _block(text: str) -> re.Match[str] | None:
    return _FRONT.match(text) if text.startswith(("---", "﻿---")) else None


def _entries(body: str) -> list[tuple[str, int, int, str]]:
    """Top-level keys of the block: (key, first line, line after the value, raw value). A
    multi-line value (list, indented text) covers its lines."""
    lines = body.splitlines(keepends=True)
    found: list[tuple[str, int, int, str]] = []
    index = 0
    while index < len(lines):
        match = _KEY.match(lines[index])
        if match is None:
            index += 1
            continue
        end = index + 1
        while end < len(lines) and (
            lines[end][:1] in (" ", "\t") or (lines[end].startswith("-") and lines[end].strip())
        ):
            end += 1
        found.append((match[1], index, end, lines[index][match.end() :].rstrip("\r\n")))
        index = end
    return found


def read_meta(text: str) -> Meta:
    """Verification fields of a Markdown page (empty if nothing is readable)."""
    match = _block(text)
    if match is None:
        return Meta()
    raw: dict[str, str] = {}
    for key, start, end, value in _entries(match[3]):
        if key in FIELDS and key not in raw and end == start + 1:  # single-line value
            raw[key] = value.strip()
    if not raw:
        return Meta()
    owner = _value(raw.get(OWNER, ""))[:MAX_OWNER]
    verified = _date(_value(raw.get(VERIFIED, ""))) if VERIFIED in raw else None
    count = _value(raw.get(RECONFIRMED, ""))
    reconfirmed = min(int(count), MAX_RECONFIRMED) if re.fullmatch(r"[0-9]{1,6}", count) else 0
    current = ""
    if verified:
        plain = update_front_matter(text, dict.fromkeys(raw))
        current = _digest(plain)
    return Meta(
        owner,
        verified,
        _value(raw.get(REVIEW, "")),
        raw,
        reconfirmed,
        current,
        _value(raw.get(DIGEST, "")),
    )


# --- State -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Freshness:
    state: str  # verified, stale, modified, unknown or never
    owner: str = ""
    verified: date | None = None
    due: date | None = None  # date on which the page is due for review (None: never)
    period: str = ""  # effective interval (`6m`, `never`, ""), stretched if reconfirmed
    inherited: bool = False  # interval inherited from the space
    reconfirmed: int = 0  # times the interval was doubled (verified again, unchanged)

    overdue: bool = False  # a changed or unknown version can also be past its due date

    @property
    def needs_review(self) -> bool:
        return self.state in (STALE_STATE, "modified", "unknown")

    @property
    def is_verified(self) -> bool:
        return self.state == VERIFIED_STATE

    @property
    def stale(self) -> bool:
        return self.state == STALE_STATE or self.overdue

    def search_factor(self) -> float:
        if self.state == VERIFIED_STATE:
            return SEARCH_BONUS
        return SEARCH_MALUS if self.stale else 1.0

    def as_dict(self) -> dict[str, object]:
        """Fields of REST and MCP answers."""
        return {
            "state": self.state,
            "verified": self.is_verified,
            "stale": self.stale,
            "verified_at": self.verified.isoformat() if self.verified else None,
            "owner": self.owner or None,
            "review_due": self.due.isoformat() if self.due else None,
            "review_every": self.period or None,
            "reconfirmed": self.reconfirmed,
        }


NEVER_VERIFIED = Freshness(NEVER_STATE)


def state_of(meta: Meta, default: str, today: date) -> Freshness:
    """State of a page from its fields, the space's interval (`default`) and today's
    date."""
    own = parse_period(meta.review_every)
    inherited = own is None
    period = parse_period(default) if inherited else own
    stretch = meta.reconfirmed if isinstance(period, Period) and meta.verified else 0
    if meta.current != meta.reference:
        stretch = 0
    if isinstance(period, Period) and stretch:
        period = period.stretched(stretch)
    shown = str(period) if period is not None else ""
    if meta.verified is None:
        return Freshness(NEVER_STATE, meta.owner, None, None, shown, inherited)
    due = period.after(meta.verified) if isinstance(period, Period) else None
    overdue = due is not None and today >= due
    state = STALE_STATE if overdue else VERIFIED_STATE
    if not _SHA256.fullmatch(meta.reference):
        state = "unknown"
    elif meta.current != meta.reference:
        state = "modified"
    return Freshness(state, meta.owner, meta.verified, due, shown, inherited, stretch, overdue)


def of_text(text: str | None, default: str, today: date) -> Freshness:
    return state_of(read_meta(text or ""), default, today)


def today_for(space: Space, now: datetime | None = None) -> date:
    """Today's date in the space's time zone (that of the tidy run)."""
    moment = now or datetime.now(UTC)
    try:
        return moment.astimezone(ZoneInfo(space.tidy_timezone or "UTC")).date()
    except (ZoneInfoNotFoundError, ValueError):
        return moment.astimezone(UTC).date()


def is_page(path: str) -> bool:
    return path.lower().endswith(MARKDOWN)


# --- Minimal writing -------------------------------------------------------------------------

_PLAIN = re.compile(r"[^\W\d][\w .@+'’-]*", re.UNICODE)
_RESERVED = {"true", "false", "yes", "no", "on", "off", "null", "~", "y", "n"}


def scalar(value: str) -> str:
    """YAML value: as is if unambiguous, otherwise quoted."""
    if (
        _PLAIN.fullmatch(value)
        and value == value.strip()
        and value.lower() not in _RESERVED
        and " #" not in value
    ):
        return value
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}|\d+[a-z]", value):  # date, interval
        return value
    return json.dumps(value, ensure_ascii=False)


def update_front_matter(text: str, values: dict[str, str | None]) -> str:
    """`text` with the fields `values` set (None: removed), lines written as is (already in
    YAML form). Only these lines change; the block is created at the top if it does not exist,
    and removed if it holds nothing more after a removal."""
    match = _block(text)
    if match is None:
        lines = [f"{key}: {value}" for key, value in values.items() if value is not None]
        if not lines:
            return text
        bom = "﻿" if text.startswith("﻿") else ""
        newline = "\r\n" if "\r\n" in text[:4000] else "\n"
        block = "---" + newline + newline.join(lines) + newline + "---" + newline
        return bom + block + text[len(bom) :]
    newline = match[2]
    body = match[3]
    lines = body.splitlines(keepends=True)
    entries = {key: (start, end) for key, start, end, _ in reversed(_entries(body))}
    replaced: dict[int, list[str]] = {}
    dropped: set[int] = set()
    added: list[str] = []
    removed = False
    for key, value in values.items():
        if key in entries:
            start, end = entries[key]
            original = lines[start]
            prefix = original[: _KEY.match(original).end()]  # type: ignore[union-attr]
            if not prefix.endswith((" ", "\t")):
                prefix += " "
            dropped.update(range(start + 1, end))
            if value is None:
                dropped.add(start)
                removed = True
            else:
                ending = newline if original.endswith(("\n", "\r")) else ""
                replaced[start] = [f"{prefix}{value}{ending}"]
        elif value is not None:
            added.append(f"{key}: {value}{newline}")
    out: list[str] = []
    for index, line in enumerate(lines):
        if index in replaced:
            out += replaced[index]
        elif index not in dropped:
            out.append(line)
    if out and not out[-1].endswith(("\n", "\r")):
        out[-1] += newline
    out += added
    new_body = "".join(out)
    start, end = match.span(3)
    if removed and not new_body.strip():
        return match[1] + text[match.end() :]
    return text[:start] + new_body + text[end:]


def without_verification(text: str) -> str:
    """Text without the verification fields (nor the block, if it held only them): two
    versions of a page that differ only by them give the same result."""
    meta = read_meta(text)
    if meta.empty:
        return text
    return update_front_matter(text, dict.fromkeys(meta.raw))


def _digest(plain: str) -> str:
    # Browsers and Git can normalize CRLF. Preserve indentation and other significant spaces.
    return hashlib.sha256(plain.replace("\r\n", "\n").encode()).hexdigest()


def fingerprint(text: str) -> str:
    return _digest(without_verification(text))


def same_but_verification(old: str, new: str) -> bool:
    """True if two versions differ only by the verification fields (and whitespace or blank
    lines, like `git diff -w --ignore-blank-lines`)."""

    def squeeze(text: str) -> str:
        return re.sub(r"\s+", "", without_verification(text))

    return squeeze(old) == squeeze(new)


def keep_verification(old: str | None, new: str) -> tuple[str, bool]:
    """Text written by an AI agent, whose verification fields are those of the previous
    version: put back if it erased them, restored if it changed them, removed if it added
    some. Only a human verifies a page ("Mark as verified", `verify_page`).
    Returns the text and True if a correction was needed."""
    before = read_meta(old or "")
    after = read_meta(new)
    if before.raw == after.raw:
        return new, False
    values: dict[str, str | None] = {}
    for key in [*before.raw, *(k for k in FIELDS if k not in before.raw)]:  # previous order
        if before.raw.get(key) != after.raw.get(key):
            values[key] = before.raw.get(key)
    return update_front_matter(new, values), True


# --- Index of a space (verified pages, owners) ----------------------------------------------

_LOCK = threading.Lock()
_METAS: OrderedDict[str, Meta] = OrderedDict()  # blob digest → fields
_METAS_MAX = 200_000
_MAPS: OrderedDict[tuple[str, str], dict[str, Meta]] = OrderedDict()  # (copy, commit)
_MAPS_MAX = 32


def page_metas(
    repo: Repository, head: str | None = None, *, saved: Path | None = None
) -> dict[str, Meta]:
    """Verification fields of the Markdown pages of content/ (paths relative to content/), at
    commit `head` (HEAD by default). Only the pages that have some are listed.

    Cached per commit, and each page per digest: a new commit only rereads the changed
    pages. `saved`: the space's `references_file`, which spares a new process the history of
    the pages verified in the old format."""
    commit = head or repo.head()
    return _metas_at(repo, commit, saved)[0] if commit else {}


def _metas_at(repo: Repository, commit: str, saved: Path | None) -> tuple[dict[str, Meta], bool]:
    """The fields at `commit`, and False if HEAD moved before they were all known: an answer
    to give, not to keep."""
    key = (str(repo.path), commit)
    with _LOCK:
        if (cached := _MAPS.get(key)) is not None:
            _MAPS.move_to_end(key)
            return cached, True
    blobs = [
        b
        for b in repo.files(CONTENT_DIR, commit)
        if b.path.startswith(PREFIX) and is_page(b.path) and b.size <= MAX_PAGE
    ]
    with _LOCK:
        missing = [b.sha for b in blobs if b.sha not in _METAS]
    read = repo.read_objects(missing) if missing else {}
    found: dict[str, Meta] = {}
    parsed = {sha: read_meta(data.decode("utf-8", "replace")) for sha, data in read.items()}
    with _LOCK:
        _METAS.update(parsed)
        for blob in blobs:
            meta = _METAS.get(blob.sha)
            if meta is not None:
                _METAS.move_to_end(blob.sha)
                if not meta.empty:
                    found[blob.path[len(PREFIX) :]] = meta
        while len(_METAS) > _METAS_MAX:
            _METAS.popitem(last=False)
    # Never run Git while the shared cache is locked, nor cache a path-dependent
    # historical reference against a blob shared across spaces.
    legacy = {path: meta for path, meta in found.items() if meta.legacy}
    if legacy:
        references, settled = _references(repo, commit, legacy, saved)
        for path, reference in references.items():
            found[path] = replace(legacy[path], reference=reference)
        if not settled:
            return found, False
    with _LOCK:
        _MAPS[key] = found
        while len(_MAPS) > _MAPS_MAX:
            _MAPS.popitem(last=False)
    return found, True


def states(
    repo: Repository, default: str, today: date, *, saved: Path | None = None
) -> dict[str, Freshness]:
    """State of each page that carries verification fields (the others: never
    verified). `saved`: see `page_metas`."""
    metas = page_metas(repo, saved=saved)
    return {path: state_of(meta, default, today) for path, meta in metas.items()}


def space_states(ws: Workspace, space: Space, today: date | None = None) -> dict[str, Freshness]:
    """Like `states`, for a space; empty if it is not synchronized yet. No permission check:
    only call it for a space already readable by the caller."""
    try:
        repo = ws.local_repository(space)
        return states(
            repo,
            space.review_every or "",
            today or today_for(space),
            saved=references_file(ws, space.id),
        )
    except SynaptaneError:
        return {}


def owned_by(owner: str, user_names: tuple[str, ...]) -> bool:
    """True if the written owner designates this account (username or email address,
    ignoring case and a leading "@")."""
    wanted = owner.strip().lstrip("@").casefold()
    return bool(wanted) and wanted in {n.strip().casefold() for n in user_names if n}


# --- Mark as verified ------------------------------------------------------------------------


# What a 1.x API client that omits `base_sha` is told. Reading first becomes mandatory in 2.0.
UNREAD = (
    "base_sha was omitted: the current version was verified without checking that it is the one "
    "reviewed, and its open reports were closed. Pass the sha read; 2.0 will require it."
)


@dataclass(frozen=True)
class Verification:
    commit: str | None  # None: nothing changed (already verified today, for example)
    freshness: Freshness
    path: str
    warning: str = ""


def history_texts(repo: Repository, path: str) -> Iterator[tuple[str, str]]:
    """Bounded history of this page only. Never dereference a client-provided object ID."""
    newer = None
    for commit in repo.history(PREFIX + path, limit=HISTORY_LIMIT):
        if not commit.paths[0].startswith(PREFIX):
            break
        # --follow can cross from a copy to its original. That original is a
        # different page if both names still exist at the newer commit.
        if (
            newer
            and newer.paths[0] != commit.paths[0]
            and repo.blob_entry(commit.paths[0], newer.sha)
        ):
            break
        newer = commit
        entry = repo.blob_entry(commit.paths[0], commit.sha)
        if not entry or entry[1] > MAX_PAGE:
            break
        data = repo.object_data(entry[0])
        if data is None:
            break
        try:
            yield entry[0], data.decode("utf-8")
        except UnicodeDecodeError:
            break


def _compare(meta: Meta, then: str, old: str) -> tuple[str, str | None]:
    """One version further back in the history of a page verified in the old format. `then`:
    digest of the oldest version seen so far with the same date. Returns the new `then`, and
    the reference once it is settled ("": unknown).

    A legacy reference is recovered only at a change of date with unchanged content.
    Creation/import with a date, truncated history and ambiguous changes stay unknown."""
    previous = read_meta(old)
    if previous.verified != meta.verified:
        return then, then if then and then == fingerprint(old) else ""
    if DIGEST in previous.raw:
        return then, previous.reference if _SHA256.fullmatch(previous.reference) else ""
    return previous.current, None


def _recover(repo: Repository, path: str, meta: Meta) -> str:
    """Reference of one page, from its history (HEAD), renames followed."""
    then = ""
    for _, old in history_texts(repo, path):
        then, reference = _compare(meta, then, old)
        if reference is not None:
            return reference
    return ""


def _recover_together(repo: Repository, commit: str, pages: dict[str, Meta]) -> dict[str, str]:
    """`_recover` for many pages in a few Git processes, whatever their number: one walk of
    the history up to `commit`, then a version of every page at a time.

    A page undecided at its creation is left out: it may go on under an older name, which only
    `git log --follow` tells."""
    walked = repo.file_versions([PREFIX + path for path in pages], commit, HISTORY_LIMIT)
    versions = {path: walked[PREFIX + path][0] for path in pages}
    created = {path for path in pages if walked[PREFIX + path][1]}
    sizes = repo.blob_sizes([blob for blobs in versions.values() for blob in blobs])
    readable = {blob for blob, size in sizes.items() if size <= MAX_PAGE}
    found: dict[str, str] = {}
    then = dict.fromkeys(pages, "")
    for step in range(HISTORY_LIMIT + 1):
        batch: dict[str, str] = {}
        for path, blobs in versions.items():
            if path in found or (step >= len(blobs) and path in created):
                continue
            if step < len(blobs) and blobs[step] in readable:
                batch[path] = blobs[step]
            else:
                found[path] = ""  # end of the history, deleted there, or too large
        if not batch:
            break
        read = repo.read_objects(list(batch.values()))
        for path, blob in batch.items():
            try:
                old = read[blob].decode("utf-8")
            except (KeyError, UnicodeDecodeError):
                found[path] = ""
                continue
            then[path], reference = _compare(pages[path], then[path], old)
            if reference is not None:
                found[path] = reference
    return found


# References recovered, per space: {"version", "commit", "pages": {path: digest or ""}}. They
# depend on the path and its history, so on a commit, never on the blob alone.
REFERENCES = "review-references.json"
REFERENCES_VERSION = 1  # to raise if `_compare` or `history_texts` answers differently


def references_file(ws: Workspace, space_id: UUID) -> Path:
    """Next to the extracted text: like it, rebuilt from Git and not backed up."""
    return ws.extract_path(space_id) / REFERENCES


def _load_references(file: Path | None) -> tuple[str, dict[str, str]]:
    """Commit and references saved; nothing if the file is missing, damaged or old."""
    from synaptane.services.extraction import read_json  # late import: it imports `content`

    raw = read_json(file) if file is not None else None
    if not isinstance(raw, dict) or raw.get("version") != REFERENCES_VERSION:
        return "", {}
    commit, pages = raw.get("commit"), raw.get("pages")
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40,64}", commit):
        return "", {}
    return commit, {
        path: reference
        for path, reference in (pages.items() if isinstance(pages, dict) else ())
        if isinstance(reference, str) and (not reference or _SHA256.fullmatch(reference))
    }


def _save_references(file: Path, commit: str, references: dict[str, str]) -> None:
    """Whole file at each change: the pages gone since are dropped. The last of two
    simultaneous writers wins, both are right for the commit they name."""
    from synaptane.services.extraction import write_json

    try:
        write_json(file, {"version": REFERENCES_VERSION, "commit": commit, "pages": references})
    except OSError as error:  # a cache: never a reason to fail
        log.warning("Reviewed versions not saved (%s)", error)


def warm_references(ws: Workspace, space_id: UUID, repo: Repository) -> None:
    """Worker side: recovers and saves the references of a space at its last commit, so that
    no request has to."""
    file = references_file(ws, space_id)
    commit = repo.head()
    if commit is None:
        return
    metas, settled = _metas_at(repo, commit, file)
    if not settled:
        return  # HEAD moved: the job of the new commit follows
    references = {path: meta.reference for path, meta in metas.items() if meta.legacy}
    if not references:
        file.unlink(missing_ok=True)
    elif _load_references(file)[0] != commit:
        _save_references(file, commit, references)


def _references(
    repo: Repository, commit: str, legacy: dict[str, Meta], saved: Path | None
) -> tuple[dict[str, str], bool]:
    """Reference of the pages `legacy` at `commit`: those known at an earlier commit (in
    memory, then in the file) if nothing touched the page since, the others from the history.
    False if HEAD moved during a walk that follows it: the pages concerned are left out."""
    found = _still_true(repo, commit, legacy, *_remembered(repo))
    if len(found) < len(legacy):
        found |= _still_true(repo, commit, legacy, *_load_references(saved))
    missing = {path: meta for path, meta in legacy.items() if path not in found}
    if not missing:
        return found, True
    found |= _recover_together(repo, commit, missing)
    renamed = {path: meta for path, meta in missing.items() if path not in found}
    if renamed:
        followed = {}
        if repo.head() == commit:
            followed = {path: _recover(repo, path, meta) for path, meta in renamed.items()}
        if repo.head() != commit:
            return found, False
        found |= followed
    if saved is not None:
        _save_references(saved, commit, found)
    return found, True


def _remembered(repo: Repository) -> tuple[str, dict[str, str]]:
    """The last commit of this repository known in memory, and its references."""
    with _LOCK:
        for (path, commit), metas in reversed(_MAPS.items()):
            if path == str(repo.path):
                return commit, {p: meta.reference for p, meta in metas.items() if meta.legacy}
    return "", {}


def _still_true(
    repo: Repository, commit: str, legacy: dict[str, Meta], since: str, references: dict[str, str]
) -> dict[str, str]:
    """Among the references known at commit `since`, those of the pages not touched later."""
    touched = _touched(repo, since, commit) if references else None
    if touched is None:
        return {}
    known = legacy.keys() & references.keys()
    return {path: references[path] for path in known if PREFIX + path not in touched}


def _touched(repo: Repository, since: str, commit: str) -> set[str] | None:
    """Files touched since an earlier commit, if the later ones were added on top of it one by
    one: the history of any other file is then exactly the same. None otherwise: history
    rewritten, or a merge, which brings older commits (and may change a file itself)."""
    if since == commit:
        return set()
    try:
        chain = repo.ancestry(since, commit)
        if not chain or chain[-1][1] != (since,) or any(len(up) != 1 for _, up in chain):
            return None
        return {path for c in repo.commits_between(since, commit) for path in c.paths}
    except GitError:  # a commit that is no longer in the repository
        return None


def file_state(ws: Workspace, space: Space, path: str, text: str) -> Freshness:
    """State of the exact text served, using the index only for legacy references."""
    meta = read_meta(text)
    if meta.legacy:
        metas = page_metas(ws.local_repository(space), saved=references_file(ws, space.id))
        known = metas.get(path)
        if known and known.raw == meta.raw and known.current == meta.current:
            meta = known
    return state_of(meta, space.review_every or "", today_for(space))


def verify_page(
    session: Session,
    database: Database,
    actor: Actor,
    ws: Workspace,
    space: Space,
    path: str,
    *,
    owner: str | None = None,
    review_every: str | None = None,
    verify: bool = True,
    source: str = "web",
    base_sha: str | None = None,
    allow_unread: bool = False,
) -> Verification:
    """Marks a page as verified today (contributor): a commit that only changes its front
    matter (`verified`, and `owner` if it is empty: the person).

    `owner`, `review_every`: None, unchanged; "" removes them (no owner; the space's
    interval). `verify=False`: only the owner and the interval. This commit is not a change
    for the tidy run to review.

    `base_sha`: the version reviewed. Reports then stay open, each to be closed on its own.
    `allow_unread`: the clients of the 1.x API may omit it; they keep the 1.18 behavior (the
    current version is verified and its reports are closed) and get a warning."""
    from synaptane.services import content  # late import: content imports a lot

    full = content.content_path(path)
    if full == CONTENT_DIR or not is_page(full):
        raise invalid("Only Markdown pages can be verified.")
    period = clean_period(review_every) if review_every is not None else None
    who = None if owner is None else " ".join(owner.split())[:MAX_OWNER]
    today = today_for(space)
    with content.writable(session, database, actor, ws, space) as repo:
        entry = repo.blob_entry(full)
        if not entry:
            raise not_found("Page not found.")
        unread = verify and not base_sha
        if unread and not allow_unread:
            raise invalid("Read the page first and pass its sha as base_sha to verify it.")
        if not unread and base_sha is not None and entry[0] != base_sha:
            raise conflict("The page changed. Review the differences and verify the new version.")
        if entry[1] > MAX_PAGE:
            raise invalid("Page too large to be verified here (2 MB at most).")
        data = repo.object_data(entry[0])
        if data is None:
            raise not_found("Page not found.")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise invalid("Unreadable page (encoding other than UTF-8).") from None
        current = read_meta(text)
        if current.legacy:
            metas = page_metas(repo, saved=references_file(ws, space.id))
            current = metas.get(content.relative_path(full), current)
        values: dict[str, str | None] = {}
        own = parse_period(current.review_every)
        new_interval = period is not None and period != (str(own) if own is not None else "")
        if verify:
            values[VERIFIED] = today.isoformat()
            if who is None and not current.owner:
                who = actor.user.username
            elif who == "":
                who = current.owner or actor.user.username
            unchanged = bool(current.reference and current.reference == current.current)
            if current.verified != today or not unchanged or new_interval:
                again = current.verified is not None and not new_interval and unchanged
                count = min(current.reconfirmed + 1, MAX_RECONFIRMED) if again else 0
                values[RECONFIRMED] = str(count) if count else None
        elif new_interval:
            values[RECONFIRMED] = None  # a person's choice: the interval starts again from it
        if who is not None and (who != current.owner or OWNER not in current.raw):
            values[OWNER] = scalar(who) if who else None  # unchanged: the line stays as is
        if period is not None:
            values[REVIEW] = period or None
        if verify:
            # Normalize an existing empty YAML block the way it will be removed on read.
            values[DIGEST] = fingerprint(update_front_matter(text, values))
        elif current.reference and DIGEST not in current.raw:
            values[DIGEST] = current.reference
        values = {k: v for k, v in values.items() if v != current.raw.get(k)}
        values = {k: v for k, v in values.items() if v is not None or k in current.raw}
        relative = content.relative_path(full)
        sha = None
        if values:
            updated = update_front_matter(text, values)
            checked = read_meta(updated)
            if verify and (not checked.reference or checked.current != checked.reference):
                raise invalid("Cannot verify this page. Check its YAML front matter.")
            if len(updated.encode()) > MAX_PAGE:
                raise invalid("Page too large to be verified here (2 MB at most).")
            subject = f"{COMMIT_SUBJECT if verify else SETTINGS_SUBJECT}: {relative}"
            sha = content.commit_files(repo, ws, actor, source, {full: updated.encode()}, subject)
            text = updated
    if sha:
        content.after_write(session, actor, space, "content.verified", full, source)
    if unread:
        reports.resolve(session, actor, space, relative, reports.VERIFIED)
    state = of_text(text, space.review_every or "", today)
    return Verification(sha, state, relative, UNREAD if unread else "")


# --- Reminder to owners ----------------------------------------------------------------------

REMINDER = "freshness.reminder"  # audit log action, one per email sent
REMINDER_QUIET = timedelta(days=6, hours=20)  # once a week at most
REMINDER_HOURS = range(8, 18)  # working days, from 8 am to 6 pm (the space's time zone)
REMINDER_PAGES = 50  # pages listed in an email


@dataclass(frozen=True)
class Review:
    space: Space
    path: str
    state: Freshness
    reported: int

    @property
    def urgent(self) -> bool:
        """Worth an email: overdue, or reported by a reader. A page only modified, or whose
        reviewed text is unknown, waits where people look for work."""
        return self.state.stale or self.reported > 0

    @property
    def order(self) -> tuple[int, date, str, str]:
        due = self.state.due if self.state.stale else None
        return (-self.reported, due or date.max, self.space.name, self.path)


def _relays(session: Session, space: Space) -> list[User]:
    """Authorized contributor groups, falling back to explicit organization admins."""
    members = (
        select(GroupMember.user_id)
        .join(GroupSpaceRole, GroupSpaceRole.group_id == GroupMember.group_id)
        .where(GroupSpaceRole.space_id == space.id, GroupSpaceRole.role == "contributor")
    )
    admins = select(OrgMember.user_id).where(
        OrgMember.org_id == space.org_id, OrgMember.role == "admin"
    )
    for ids in (members, admins):
        users = list(session.scalars(select(User).where(User.is_active, User.id.in_(ids))))
        if users:
            return users
    return []


def review_queue(
    session: Session,
    ws: Workspace,
    spaces: list[Space],
    now: datetime | None = None,
) -> list[Review]:
    """Shared selection for the home page, the Health tab, MCP and, for its `urgent` rows,
    the reminders. Spaces must be visible.

    A page never to review (`review_every: never`, its own or the space's) is only listed
    with an open report: a changed text calls nobody."""
    counts = reports.open_counts(session, (space.id for space in spaces))
    found = []
    for space in spaces:
        states_by_path = space_states(ws, space, today_for(space, now))
        paths = {
            path
            for path, state in states_by_path.items()
            if state.needs_review and state.period != NEVER
        }
        paths.update(path for sid, path in counts if sid == space.id)
        for path in paths:
            found.append(
                Review(
                    space,
                    path,
                    states_by_path.get(path, NEVER_VERIFIED),
                    counts.get((space.id, path), 0),
                )
            )
    return sorted(found, key=lambda row: row.order)


def assigned_reviews(
    session: Session, reviews: list[Review], *, mine: User | None = None
) -> Iterator[tuple[User, Review]]:
    """One recipient per review and person. Only a report can trigger group routing.
    Email preferences affect delivery, never assignment or visibility."""
    if mine is not None:
        # The caller already checked visibility. Ordinary due pages only require matching
        # this user. Report routing also checks the active owner and relay memberships.
        reviews = [
            row
            for row in reviews
            if row.reported or owned_by(row.state.owner, (mine.username, mine.email or ""))
        ]
    names = {r.state.owner.strip().lstrip("@").lower() for r in reviews if r.state.owner}
    owners: dict[str, User] = {}
    if names:
        for user in session.scalars(
            select(User).where(
                User.is_active,
                or_(func.lower(User.username).in_(names), func.lower(User.email).in_(names)),
            )
        ):
            owners[user.username.casefold()] = user
            if user.email:
                owners[user.email.casefold()] = user
    readers: dict[UUID, Actor] = {}
    relays: dict[UUID, list[User]] = {}
    for review in reviews:
        space = review.space
        owner = owners.get(review.state.owner.strip().lstrip("@").casefold())
        if owner:
            if owner.id not in readers:
                readers[owner.id] = load_actor(session, owner)
            if can(
                readers[owner.id].access, Action.READ_SPACE, org_id=space.org_id, space_id=space.id
            ):
                if mine is None or mine.id == owner.id:
                    yield owner, review
                continue
        if review.reported:
            if space.id not in relays:
                relays[space.id] = _relays(session, space)
            for user in relays[space.id]:
                if mine is None or mine.id == user.id:
                    yield user, review


@dataclass
class _Reminder:
    user: User
    pages: list[Review] = field(default_factory=list)


def send_reminders(database: Database, ws: Workspace, now: datetime | None = None) -> int:
    """Weekly email per eligible owner or relay, on overdue or reported pages only. Respect
    local working hours and opt-outs."""
    from synaptane.services import mail

    moment = now or datetime.now(UTC)
    with database.session() as session:
        if not mail.configured(session):
            return 0
        spaces = []
        for space in session.scalars(select(Space).where(Space.repo_url.is_not(None))):
            local = moment.astimezone(_zone(space))
            if local.weekday() < 5 and local.hour in REMINDER_HOURS:
                spaces.append(space)
        reminders: dict[UUID, _Reminder] = {}
        urgent = [row for row in review_queue(session, ws, spaces, moment) if row.urgent]
        for user, row in assigned_reviews(session, urgent):
            if user.email and user.email_verified_at and user.notify_routines:
                reminders.setdefault(user.id, _Reminder(user)).pages.append(row)
        sent = 0
        for reminder in reminders.values():
            if not _reminded(session, reminder.user, moment) and _send_reminder(
                session, ws, reminder, moment
            ):
                sent += 1
        return sent


def _zone(space: Space) -> ZoneInfo:
    try:
        return ZoneInfo(space.tidy_timezone or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def _reminded(session: Session, user: User, moment: datetime) -> bool:
    found = session.scalar(
        select(AuditEvent.id).where(
            AuditEvent.action == REMINDER,
            AuditEvent.details["user"].astext == str(user.id),
            AuditEvent.at > moment - REMINDER_QUIET,
        )
    )
    return found is not None


def _send_reminder(session: Session, ws: Workspace, reminder: _Reminder, moment: datetime) -> bool:
    from synaptane.services import mail

    user, pages = reminder.user, reminder.pages
    label = "due since" if user.locale == "en" else "à revoir depuis le"
    lines = []
    for row in pages[:REMINDER_PAGES]:
        space, path, state = row.space, row.path, row.state
        if row.reported:
            reason = ("reports" if user.locale == "en" else "signalements") + f" × {row.reported}"
        else:
            assert state.due is not None  # `urgent` and not reported: overdue
            reason = f"{label} {state.due.isoformat()}"
        url = f"{ws.public_url}/o/{space.address}/p/{quote(path, safe='/')}"
        lines.append(f"- {space.name} · {path} ({reason})\n  {url}")
    if len(pages) > REMINDER_PAGES:
        lines.append(f"- … (+{len(pages) - REMINDER_PAGES})")
    subject, body = mail.compose(
        "review_reminder",
        user.locale,
        count=len(pages),
        pages="\n".join(lines),
        account=f"{ws.public_url}/account",
    )
    try:
        mail.send(session, ws.box, user.email or "", subject, body)
    except mail.MailError as error:
        log.warning("Review reminder not sent to %s: %s", user.email, error)
        return False
    # Dated at `moment`, which `_reminded` compares with (not the clock: `now` may be given).
    session.add(
        AuditEvent(
            action=REMINDER,
            at=moment.astimezone(UTC),
            details={"user": str(user.id), "pages": str(len(pages))},
        )
    )
    session.flush()
    return True
