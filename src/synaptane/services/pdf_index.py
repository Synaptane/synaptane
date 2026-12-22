"""Page coordinates for PDF text. The PDF stays in Git, all coordinates are rebuildable.

Unvisited pages are implicit, even a document advertising millions of pages only creates
records for the bounded batch actually visited. Offsets refer to the normalized UTF-8 text
as Python characters (as for MCP read), line numbers to ripgrep's one-based lines.
"""

import hashlib
from dataclasses import asdict, dataclass
from itertools import islice
from pathlib import Path

from synaptane.extract import MAX_PDF_PAGES, Result

MAX_SEARCH_BYTES = 10 * 1024 * 1024  # ripgrep --max-filesize, shared with services.search


def sidecar(cache: Path, path: str) -> Path:
    return cache / "pdf" / (hashlib.sha256(path.encode()).hexdigest() + ".json")


# `blank`: read, without any text (the back of a sheet, a separator): nothing is missing.
# `unreadable` (OCR failed or absent) and `deferred` (past the limits of a pass) are gaps.
ORIGINS = ("text", "ocr", "blank", "unreadable", "deferred")


@dataclass(frozen=True)
class Page:
    number: int
    origin: str
    start: int
    end: int
    line: int
    retries: int = 0


@dataclass(frozen=True)
class PdfIndex:
    sha: str
    digest: str
    total: int
    pages: tuple[Page, ...]
    size: int
    # Same text as before the pages were counted (1.18): what was derived from it still holds.
    unpaged: bool = False

    @classmethod
    def load(cls, data: object, sha: str | None = None) -> "PdfIndex | None":
        if not isinstance(data, dict) or (sha is not None and data.get("sha") != sha):
            return None
        try:
            pages = tuple(Page(**page) for page in data["pages"])
            total = int(data["total"])
            prev = 0
            for page in pages:
                if not (prev < page.number <= total and 0 <= page.start <= page.end):
                    return None
                if page.origin not in ORIGINS:
                    return None
                prev = page.number
            return cls(
                str(data["sha"]),
                str(data["digest"]),
                total,
                pages,
                int(data["size"]),
                data.get("unpaged") is True,
            )
        except (KeyError, TypeError, ValueError):
            return None

    def dump(self) -> dict[str, object]:
        return asdict(self)

    @property
    def read(self) -> int:
        return sum(p.end > p.start for p in self.pages)

    @property
    def blank(self) -> int:
        return sum(p.origin == "blank" for p in self.pages)

    @property
    def partial(self) -> bool:
        """Pages whose text is missing or unknown. Blank pages are not."""
        return self.read + self.blank < self.total

    @property
    def exceeds_limit(self) -> bool:
        return self.size > MAX_SEARCH_BYTES

    def coverage(self) -> dict[str, object]:
        """Compact gaps, including the tail not yet visited. Bound the size of MCP responses."""
        missing: list[str] = []
        first = 1
        for p in self.pages:
            if p.end > p.start or p.origin == "blank":
                if first < p.number:
                    missing.append(_interval(first, p.number - 1))
                first = p.number + 1
        if first <= self.total:
            missing.append(_interval(first, self.total))
        return {
            "read": self.read,
            "total": self.total,
            **({"word_search": False} if self.exceeds_limit else {}),
            "ocr": sum(p.origin == "ocr" for p in self.pages),
            "blank": self.blank,
            "unreadable": sum(p.origin == "unreadable" for p in self.pages),
            "missing": ", ".join(missing[:20] + (["…"] if len(missing) > 20 else [])),
        }

    def next_batch(self) -> tuple[int, ...]:
        """Try unvisited/deferred pages first. Rotate failures so they cannot starve others."""
        done = {p.number for p in self.pages if p.origin != "deferred"}
        remaining = (n for n in range(1, self.total + 1) if n not in done)
        batch = list(islice(remaining, MAX_PDF_PAGES))
        if not batch:
            failed = sorted((p.retries, p.number) for p in self.pages if p.origin == "unreadable")
            batch = [n for _, n in failed[:MAX_PDF_PAGES]]
        return tuple(batch)

    def at_line(self, line: int) -> Page | None:
        return next((p for p in reversed(self.pages) if p.line <= line and p.start < p.end), None)

    def page(self, number: int) -> Page | None:
        return next((p for p in self.pages if p.number == number), None)

    def matches(self, text: str) -> bool:
        return self.digest == hashlib.sha256(text.encode()).hexdigest()


def _interval(start: int, end: int) -> str:
    return str(start) if start == end else f"{start}–{end}"


def assemble(
    sha: str, result: Result, previous: PdfIndex | None = None, old: str = ""
) -> tuple[PdfIndex, str]:
    """Merge a batch in document order and recompute offsets, retaining previously read text."""
    parts: dict[int, tuple[str, str, int]] = {}
    if previous:
        if (
            previous.sha != sha
            or previous.total != result.total_pages
            or (previous.read and not previous.matches(old))
        ):
            raise ValueError("PDF or extracted text changed during indexing")
        parts = {p.number: (p.origin, old[p.start : p.end], p.retries) for p in previous.pages}
    text = result.text or ""
    offset = 0
    for number, origin, size in result.pdf_pages:
        attempts = parts[number][2] + 1 if number in parts else 0
        parts[number] = (origin, text[offset : offset + size], attempts)
        offset += size + 2
    pages = []
    offset, line = 0, 1
    chunks = []
    for number, (origin, part, retries) in sorted(parts.items()):
        pages.append(Page(number, origin, offset, offset + len(part), line, retries))
        chunks.append(part)
        offset += len(part) + 2
        line += part.count("\n") + 2
    combined = "\n\n".join(chunks)
    encoded = combined.encode()
    digest = hashlib.sha256(encoded).hexdigest()
    return PdfIndex(sha, digest, result.total_pages, tuple(pages), len(encoded)), combined
