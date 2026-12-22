English | [Français](retrieval.fr.md)

# Narrow a search and check a PDF citation

## Search a folder or look for recent changes

To find the updated backup procedure in the `guide` folder, an assistant can call the
MCP `search` tool with these arguments.

```json
{"query":"backup","spaces":["acme/infra"],"path":"guide","since":"2026-10-01","limit":10}
```

The equivalent REST request is
`GET /api/v1/search?q=backup&spaces=acme/infra&path=guide&since=2026-10-01&limit=10`.

`path` names a file or folder relative to `content/`. `since` selects files changed since
the given date in Git history. Both filters apply within each readable space before the
word and meaning searches select their best candidates. Pending inbox notes are reported
separately across the selected spaces.

For MCP, use the returned `next_offset` as `offset` to continue. `total` appears at the end of
a complete list. REST has no `offset`: a list as long as `limit` may go on, ask for a larger
`limit` (100 at most).

When a matching page may be missing even from the next results, the response says why in
`incomplete` (MCP) or the `X-Search-Incomplete` header (REST). A mere next page is never
reported there. With `pdf` alone, `total` still counts every match found. Check the cause
before concluding that information is missing.

| Reason | What to do |
|---|---|
| `history` | History exceeds 2,000 commits in scope or a space awaits its first sync. Narrow the folder or retry after syncing. |
| `results` | Too many matches: paging does not reach them all. Refine the query, or narrow the folder or the date. A space gives its 60 best pages by words, and a search 100 results. |
| `semantic` | The provider of meaning search is unavailable, or other pages are as close in meaning as the five a space suggests at most. Try exact words with `mode=text`. |
| `budget` | Meaning search is paused. Word search still works. |
| `pdf` | At least one PDF in scope has pages whose text could not be read. Blank pages do not count. Check the viewer for coverage. |

## Open the cited page and resume extraction

The viewer shows how many pages yielded text, how many are blank and which ones remain. A
page is blank when OCR read it and found no text, or when it contains nothing at all: it is
not a gap. It is unreadable when OCR failed, or when it is an image and OCR is unavailable.
Coverage measures extraction and gives no guarantee about OCR accuracy. Page numbers start
at 1 in the physical order of the PDF.

Each pass handles up to 500 pages, including up to 100 OCR pages. When the viewer shows
500 of 501 pages, a contributor can choose **Resume PDF extraction** and refresh when
the worker finishes. The worker keeps previously extracted text and prioritizes pending
pages. Another pass can retry unreadable pages. PDFs over 64 MB remain findable
by name. To request the same targeted operation for one PDF on the command line, run

```sh
synaptane reindex --space acme/infra --resume-pdf "guide/manual.pdf"
```

A new version of the file starts a fresh extraction. Meaning search retains its limit of
200,000 characters per file.
Word search covers the extracted text up to 10 MiB per file. Beyond that size, only the file
name matches by word, the viewer shows a warning and `pdf_coverage` includes `word_search=false`.

REST and MCP results include `pdf_coverage` with `read`, `total`, `ocr`, `blank`,
`unreadable` and `missing` (the first 20 ranges of missing pages). The best excerpt supplies
`pdf_page`. Its URL opens the viewer at that page in browsers that support PDF page links.
Each excerpt identifies the source as `text` for the text layer or `ocr` for scans.
To read only page 501, use the MCP `read` tool with these arguments.

```json
{"space":"acme/infra","path":"guide/manual.pdf","pdf_page":501}
```

## PDFs indexed by version 1.18

After the upgrade, the worker counts the pages of each PDF at its next indexing. Until then,
the text already extracted stays readable and searchable. The viewer says that the pages are
not counted yet, REST returns `pdf_coverage: null` and MCP `"unknown"`. If the count fails,
the text is kept.

The vectors of these PDFs are kept as well, as long as the count finds the same text: nothing
is billed again. Their results by meaning do not cite a page. They will once the file changes,
or after `synaptane reindex --space acme/infra`, which sends the texts of the whole space to
the embedding provider again.
