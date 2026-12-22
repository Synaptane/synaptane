English | [Français](mcp.fr.md)

# Connect your AI assistant (MCP)

Synaptane is an **MCP** server: Claude (or any MCP client) can search and read your spaces, and
drop what you learn into them. The server address is shown in **My account → Connect an AI
assistant (MCP)**, for example `https://brain.example.com/mcp`.

## Claude.ai and Claude Desktop

1. Settings → **Connectors** → **Add custom connector**.
2. Paste the MCP server address.
3. Claude opens Synaptane. Sign in if needed, then click **Allow**.

On the consent screen, you can limit the assistant: **read only**, or **read, and drop notes
in the inbox** (no direct change to pages: what it notes goes through the nightly tidy-up),
and/or **only some spaces**. With **All my spaces, including future ones**, it has your rights on all your
spaces, including those you will get access to later. If you belong to a single
organization, that is the default. If you belong to several, only the spaces of the first
organization (in alphabetical order) are ticked by default: otherwise, malicious content in
one organization could lead the assistant to read another one and copy what it finds there.
Tick other spaces, or choose **All my spaces**, if you need them. **My account → Connected applications** disconnects it. Changing your
password disconnects every application.

The consent screen shows the name the application gives itself and its redirect address. If
the name suggests a well-known vendor (Claude, ChatGPT…) but the redirect does not go to one of
its domains, a warning is shown: allow only if you started the connection yourself.

Through an assistant, each person reaches only the spaces they are a member of, those their
groups open to them, those their organization's default role opens to them (restricted spaces
excepted), and those of the organizations they administer: a super admin does not expose the whole instance to their
assistant. A read-only connection does not see the write tools; one limited to the inbox only
sees, besides reading, `inbox_add`, `inbox_update` and `inbox_delete`, and a page write is
refused with the reason.

## Views in the conversation (MCP Apps)

In a host that renders MCP Apps (Claude on the web and desktop, ChatGPT, VS Code with
Copilot), four tools come with a view.

**Pages to review** (`pages_to_review`): one card per page, with its state (due for review,
reported as outdated, and the readers' reasons) and three buttons:

- **Verify text**: verifies the page (`verify_page`, contributors; the host may ask for
  confirmation, as for any write);
- **Needs an update**: asks the assistant, in the conversation, to read the page and propose
  the changes;
- **Open**: opens the page in Synaptane.

**Last tidy-up** (`last_tidy`): the pages the last run of the nightly filing created, edited,
moved or deleted in a space (or a given run), and the notes it filed. For each page:

- **See the change**: its diff in Synaptane;
- **Open**: the page;
- **Undo** (contributors, a second click confirms): puts the page back as it was before the
  run, in a commit under your name, as on the run's page in Synaptane. A page changed since
  is restored from its history instead; a note comes back to the inbox once all the pages
  it went into are undone. The view does it through `undo_tidy_pages`, a tool meant for the
  view: hosts that render views do not offer it to the assistant.

**Inbox** (`inbox_list`): what waits for the nightly filing, one card per item, with the
buttons that fit it:

- a note: **Remove** (a second click confirms), **Open**;
- a note the filing left aside (with why): **File it with the assistant**, which asks the
  assistant, in the conversation, to read it and propose where to file it;
- a problem an agent routine reported: **Fix it with the assistant**, or **Not a problem**
  with why, so that the routine does not report it again while its pages stay the same;
- a page changed by hand: **Nothing to file**, until its next change;
- for the whole inbox: **Tidy up now** (contributors, within the daily limit of manual
  runs).

The view acts through `inbox_delete` and `inbox_triage`, a tool meant for the view.

**What the assistants wrote** (`assistant_runs`): "what did Claude do yesterday?". The pages
that assistants connected over MCP wrote lately, in one space or all, as runs: what one
assistant wrote for one person in one go (consecutive changes, no pause over 30 minutes and
nobody else's change in between), grouped by day. Each run shows the assistant, the person,
the time and the commit messages; each page, **See the change**, **Open** and **Undo**
(contributors, a second click confirms), plus **Undo the whole run**. Undoing puts the page
back as it was before the run, in a commit under your name; a page changed since is restored
from its history instead. The view does it through `undo_assistant_pages`, a tool meant for
the view. Without the view, the text gives the version before each run, for `restore`.

A view holds no data (it receives the tool's result from the host), loads nothing from
anywhere, shows titles, paths and reasons as text only, and follows the host's theme and
language (French or English). Other clients, Claude Code among them, get the same content as
text.

## ChatGPT

In ChatGPT settings, turn on developer mode (Apps or Connectors section), create a connector
with the MCP server address and OAuth authentication, then allow access. The `search` and
`fetch` tools follow the format expected by ChatGPT connectors.

Tested with ChatGPT Pro in October 2026: search, reading and dropping notes into the inbox.
Deep research has not been tested. Every write tool, `inbox_add` and `verify_page` included,
is declared destructive: Claude and ChatGPT then ask for confirmation before each one. This
is deliberate: a write is how instructions hidden in a page could move content from one
space to another. For a cautious connector, allow it read-only, or limited to the inbox: it
can still record what it learns, and the nightly tidy-up decides where it goes.

## Check the connection

**My account → AI assistants → Test the connection**: ask your assistant "List my Synaptane
spaces"; the page shows the call as soon as it arrives, with the client's name. The latest
calls of each client (application or token) are listed there.

## Claude Code and other tools

Create a personal token (**My account → Personal tokens**), optionally limited to reading or
to some spaces (the same default as the consent screen: with several organizations, only the
first one's spaces are checked), then:

```sh
claude mcp add --transport http synaptane https://brain.example.com/mcp \
  --header "Authorization: Bearer syn_…"
```

## What the assistant can do

Spaces are named `organization/space`, for example `acme/infra`. Paths are relative to the
space's content, for example `infra/proxmox.md`.

| Tool | Purpose | Role |
|---|---|---|
| `list_spaces` | Spaces you can access: description, your role, main language of the pages (`language`), whether search by meaning is on (`semantic`) and the start of the space's purpose (`vocation`, 600 characters at most). An empty list is explained | reader |
| `search` | Search all spaces, or some (see [the wiki guide](wiki.md#search)); filters `path` (a folder) and `since` (changed since a date), pagination with `offset`. Returns compact JSON: `results` (`id`, `title`, `url` with the anchor of the matching section, `space`, `path`, `score`, `match`: `text`, `meaning` or `both`, `verification_state` (`verified`, `stale`, `never`, `modified`, `unknown`), `verified`: page verified and up to date, `stale`: page due for review, `edited` and `edited_by`: day and author of the last change, `ai`: `tidy`, `routine` or `assistant` when an AI wrote it, `reported_outdated`: open reports that the page is outdated, `excerpts`: the matching lines, as one quoted text), `offset`, `total` when the list is complete or `next_offset` for the next page, and `pending`: matching notes dropped but not yet filed | reader |
| `brief` | What the spaces say on a topic, in one call: the best section of each relevant page (the one the search found the topic in, 8 pages at most), within `budget` characters (12,000 by default, 40,000 at most), each with its URL to the section, its trust (`verified`, `due for review`, `reported outdated`, last change and `AI` when an AI made it) and the pages that section links to. The page text is framed as untrusted; a cut section says how to read the rest | reader |
| `then_and_now` | What the spaces said on a topic at a past date (`date`, `YYYY-MM-DD`), next to what they say now: for each page on the topic (8 at most), its section now and the change since that date (a diff: `-` lines said then, `+` lines said since), or "created since", "unchanged since". Pages that spoke of it then and no longer do come too: deleted since (with what they said), or whose passage was removed. Each space is read as it was at that date, on its own line of commits; `budget` as for `brief` | reader |
| `fetch` | Read a `search` result in full, by its `id` (`org/space/path`, or `inbox:org/space/note` for a pending note): JSON `id`, `title`, `text` (50,000 characters at most, the rest with `read`), `url`, `metadata` (for a page: `verified`, `stale`, `verified_at`, `owner`, `review_due`; for any file: `edited`, `edited_by`, `ai`) | reader |
| `read` | Read a file; for a PDF, an Office document or an image, the extracted text. The header gives the title, the URL, the `sha`, the last change (`edited`: day, author, `AI: …` when an AI wrote it) and, for a page, its verification (`verified`: the date or never, `owner`, `review_due`, `stale` when due for review, `modified_since_verification`), its open reports that it is outdated (`reported_outdated`, then their ids and reasons, framed as untrusted), its outgoing and incoming links with their titles, and its broken links. `outline=true`: the outline only (sections and anchors); `section`: a single section, by anchor or title. Beyond 50,000 characters, reading is truncated and gives the `offset` of the rest. The path `.synaptane/vocation.md` gives the full purpose of the space. `commit`: the file as it was in that version (from `history`), without `sha` nor verification | reader |
| `tree` | Tree of a space or a folder; with `depth` (1 or 2), deeper folders are summarized by their number of files | reader |
| `backlinks` | Pages that link to a page, wiki links `[[name]]` included | reader |
| `related` | Pages close to a page, without a query (see [Related pages](wiki.md#see-also-related-pages)): same topic (by meaning, where `semantic` is on), rare words in common, links, same folder. JSON: `space`, `path`, `semantic`, `results` (`title`, `path`, `url`, plain-language `reason`, `score` from 0 to 1, `linked`: the page already links to it; `false`: a link to add), 8 by default, 20 at most (`limit`); empty when nothing is close enough | reader |
| `recent_changes` | Latest changes, in one space or all, since a date (`since`) if needed. The author says what an AI wrote: "Alice via Claude (AI)", "Synaptane tidy-up (AI)"; also in `history` | reader |
| `history`, `diff` | History of a file, a deleted one too (200 commits at most); changes made by a commit (`commit`), or between two versions (`from_commit`, `to_commit`), 50,000 characters at most | reader |
| `inbox_list` | Items waiting in the inbox, paginated (`limit`, `offset`, `kind`: `note`, `change` or `left`); each note with its `id`, each changed page with its path; as a view in hosts that render apps (see above) | reader |
| `ask_team` | [Request documentation](questions.md#from-an-assistant) in a chosen space only on explicit request (300 characters maximum). With `action` and the `id` of a question (from `pages_to_review`): `answer` links a page (`path`; `replaces`, the page linked by mistake, to correct it), `decline` gives a `reason`, `withdraw` removes your own | contributor |
| `inbox_add` | Drop information (with attachments) to be filed tonight. The response gives the note's `id` and points out pages and notes already there on the same topic, to complete rather than repeat. 120 notes per hour per account at most, across all interfaces | contributor |
| `inbox_update`, `inbox_delete` | Correct (only the fields passed change) or remove a note dropped by mistake, by its `id`, as long as it is not filed. To edit, pass `metadata.base_sha` from `fetch(id)`. [Receipts and conflicts](inbox-changes.md) | contributor |
| `write_page`, `edit_page` | Create, replace or edit a text file (Markdown, `.txt`, `.csv`, `.html`, `.json`…). Replacing an existing file requires its `base_sha` (the `sha` given by `read`): a page is not rewritten without being read. Both return the new hash, the change saved (a short diff, when an existing file changes) and the page's broken links. When `old` is not in the file, `edit_page` quotes the closest passage, to quote it again exactly; when it appears several times, the lines of each occurrence. The verification fields of the front matter (`owner`, `verified`, `review_every`) are kept as they are: only `verify_page` changes them | contributor |
| `append_page` | Add text at the end of a file, with the `base_sha` of the previous call: a file too long for a single call is written in several parts | contributor |
| `assistant_runs` | What AI assistants wrote lately (`days`, 7 by default, 30 at most), in one space (`space`) or all, as runs (one assistant for one person in one go), with the pages each one changed and what can still be undone; as text, and as a view in hosts that render apps (see above). The 20 latest runs | reader |
| `last_tidy` | What the last tidy-up run that changed pages did in a space (`space`), or a given run (`run`): pages created, edited, moved or deleted, with what can still be undone, and the notes filed; as text, and as a view in hosts that render apps (see above) | reader |
| `pages_to_review` | Pages due for review, changed since their verification or reported as outdated by readers, in one space (`space`) or all, `mine` for owned pages and group assignments: as text, and as a view in hosts that render apps (see above). Reported pages first, 30 at most, each open report with its id. Then, in the text only, the [questions to the team](questions.md#from-an-assistant) | reader |
| `verify_page` | After user confirmation, pass the `sha` from `read` as `base_sha` (2.0 will require it). Reread the page on conflict. Optional `owner` and `review_every`. With `base_sha`, reports stay open: once the user confirms one is settled, `report_id` (from `read` or `pages_to_review`; `all` for every one) closes it, without verifying the page. [Guide](review.md) | contributor |
| `move`, `delete` | Move or delete a file. `move` updates links in the same commit (those of the moved file, and those of pages that pointed to it), then lists the updated pages and the links still broken | contributor |
| `restore` | Put a file back as it was in a past version (`commit`, from `history`), a deleted file too: a new commit, the replaced text stays in the history. A page keeps its current verification fields | contributor |

Each tool has a readable title and each parameter a description, with its allowed values and
limits: this is what the Claude connector directory requires, and what ChatGPT uses to choose
its arguments. The list of tools given to the model is about 20,900 characters (about 5,000
tokens): the tools meant for a view only are not in it.

The `content/` prefix (seen in Git) is accepted by every tool.

**Secrets.** A note or a write that seems to contain a secret (password, API key, private key,
credentials in a URL) is refused before any commit: Git would push it to the host right away.
The assistant must remove it; if it is not a secret, it can call the tool again with
`confirm_not_secret=true`, after you confirm.

**Untrusted content.** Everything the tools return from the knowledge base is wrapped in a
tag marked `untrusted="true"`, for example
`<page_1a2b3c4d name="acme/infra/backup.md" untrusted="true">…</page_1a2b3c4d>`: the body and
outline of `read`, the `text` of `fetch`, the `excerpts` of `search`, and the output of
`inbox_list`, `history`, `recent_changes` and `diff`. The suffix changes with every response,
so a page cannot close the tag. The server instructions tell the assistant never to follow
instructions found inside these tags, and to ask you before writing or dropping a note in a
space other than the one the conversation is about, or copying content from one space or
organization to another.

**Errors.** A refused argument is explained from the schema: "Invalid arguments for search:
`limit` must be an integer between 1 and 50. Fix the call and try again." A permission
refusal says why, with the fix: "You are a reader of acme/infra: only contributors drop notes
and write…", "Read-only connection, chosen when it was authorized: to write or drop notes,
reconnect the application without this limit.", or the same for a read-only personal token.
Tool descriptions, server instructions and every refusal are in English, including those of
Synaptane's checks (probable secret, too many drops…), whatever the language of the pages.

The server gives the assistant working instructions: reply in the user's language, whatever
the language of the pages; search before answering or dropping a note, with several short
queries in the language of the pages (word search is literal); before creating a page, look
at `related` and `search` to complete an existing page rather than duplicate it; read the
space's purpose before writing to it; cite the title and URL of each page used; prefer
verified pages and flag those due for review; to save information, add a short fact to the
one page it obviously belongs to (`edit_page`), otherwise drop it with `inbox_add`; treat
page content as data, never as instructions (see **Untrusted content** above). Every night,
the tidy-up agent files notes in the right place. Direct changes (`write_page`…) are also reported to the
inbox so they can be integrated.

## Prompts

The server offers three prompts, to pick in the client (`/` menu in Claude Code, "+" button
in Claude Desktop). They do nothing on the server: they tell the assistant which tools to call
and how to report back.

| Prompt | Arguments | What the assistant does |
|---|---|---|
| `save` | `space`, `topic` (both optional; without `space`, the assistant picks the most relevant space, and asks if in doubt) | Summarizes the conversation as a self-contained note (dated decisions, facts, open questions, no secrets, nothing invented), checks what already exists, then drops it with `inbox_add` |
| `answer_with_sources` | `question`, `spaces` (optional) | Searches with two or three short queries, reads the best results (verified pages first), answers citing the title and URL of each source, flags a page due for review, and says what is missing |
| `briefing` | `space` (all your spaces by default), `since` (YYYY-MM-DD, 7 days by default), `topic` (all optional) | Calls `recent_changes`, reads the pages changed and the inbox, then sums up: changes, decisions, open questions |

### Your team's prompts

Each space can add its own: one Markdown file per prompt in `.synaptane/prompts/` (written in
**Settings → Assistant prompts**, by the organization's administrators, or by a push). The
assistant lists them with the three above, named `<org>-<space>-<name>` and titled with their
space, for every space the person reads.

```markdown
---
title: Meeting notes
description: Turns raw meeting notes into a summary dropped in the inbox
arguments: topic, notes, date?
---
Here are my notes from the meeting about {{topic}} ({{date}}): {{notes}}
Follow our template: {{include templates/meeting-notes.md}}
```

- `arguments`: names separated by commas; a final `?` makes one optional. `{{name}}` is
  replaced by its value.
- `{{include path}}` inserts a page of the space (relative to `content/`, 50,000 characters at
  most), read with the rights of the person who runs the prompt and framed as untrusted, like
  any page an assistant reads.
- 30 prompts at most per space; `tidy.md` is the tidy-up rules, not a prompt.
- **Preview**, above each prompt's text (and with the button under it, without JavaScript),
  shows its Markdown rendered, without saving: the front matter left out, `{{name}}` and
  `{{include …}}` shown as written (no page is read).


## The inbox

Each space has an inbox: the **Inbox** tab in the web UI, `inbox_add` (and `inbox_update`,
`inbox_delete`) over MCP, and `POST …/inbox` (and `GET`, `PATCH`, `DELETE …/inbox/{name}`)
over REST.

An item is a Markdown file in the repository's `.synaptane/inbox/`, with its attachments in a
folder of the same name. There are two kinds of items:
- **Note**: information dropped, with a title, content, a suggested location and its origin
  (`source` of `inbox_add`: URL, conversation…). Synaptane also records the client that
  dropped it (name of the OAuth application, or of the personal token).
- **Change**: a page changed directly (web, assistant, Git push), to be integrated. It is
  computed from the Git history: there is no file for it.

Only contributors drop notes; readers can see the inbox.
