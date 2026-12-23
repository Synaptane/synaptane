English | [Français](ai.fr.md)

# AI and tidy-up

Every night, an AI agent files the inbox of each space into its wiki. It uses the
organization's AI provider.

## Choose a provider (organization page → Artificial intelligence)

| Provider | Credentials | Notes |
|---|---|---|
| Anthropic (Claude) | API key (Anthropic Console) | Default model: `claude-sonnet-5-5`, medium thinking (good value for tidy-up; `claude-opus-5-5` for demanding spaces). Automatic fallback when a safety filter refuses. |
| OpenAI, Mistral | API key | Model to enter (`mistral-large-latest` by default for Mistral). |
| Ollama | None (local address) | The model must support tool calling. |
| OpenAI-compatible | Address and, if needed, key | vLLM, LM Studio, gateways…, or Gemini (`https://generativelanguage.googleapis.com/v1beta/openai`) and DeepSeek (`https://api.deepseek.com`), whose public prices are known. |
| **Claude subscription (Claude Code)** | CLI signed in on the server | Super admin only. See below. |
| **ChatGPT subscription (Codex)** | CLI signed in on the server | Super admin only. See below. |

- The API key is encrypted and never shown again. It stays tied to its provider and its
  address: changing either one means entering the key again (or removing it).
- Custom **API address** (Ollama, OpenAI-compatible, gateway): only the super admin can change
  it, because it makes the server send requests to the chosen address.
- **Test the connection** makes a real tool call. With an API key, the test runs right away;
  with a subscription, the worker runs it through the agents container (see below).
- Each space can pick another model (the space's **Settings → Tidy-up**).

## Use a Claude or ChatGPT subscription

Instead of a pay-as-you-go API key, the agent can run on a subscription. The provider's
**official CLI** (`claude` or `codex`) then runs the agent, and Synaptane never sees the
credentials.

1. Install the CLI where it runs (the agents container, see below). The published image
   (`ghcr.io/synaptane/synaptane`) contains neither, since Claude Code may not be
   redistributed. An image you build yourself contains both (`AGENT_CLIS=true`, the
   Dockerfile's default): in `.env`, `COMPOSE_FILE=compose.yaml:compose.build.yaml` and
   `SYNAPTANE_IMAGE=synaptane:local`, then
   `GIT_SHA=$(git rev-parse HEAD) docker compose up -d --build`. See
   [Build the image yourself](installation.md#build-the-image-yourself).
2. Sign it in once, **in the agents container**, with the provider's flow:
   - with Docker: `docker compose exec agents claude auth login`, or
     `docker compose exec agents codex login --device-auth`;
   - without Docker: `claude auth login`, or `codex login`, as the system account that runs
     the CLI (`synaptane agents-runner`, or `synaptane worker` without it), prefixed with
     `HOME=…` if `SYNAPTANE_AGENT_HOME` is set: the Artificial intelligence page shows the
     exact command.
3. As super admin, choose "Claude subscription" or "ChatGPT subscription" for the
   organization, then **Test the connection**.

`synaptane doctor` and the health page (**Administration → Health**, "Subscription agents")
report where the CLIs run, whether they are installed and whether they meet the isolation
contract (see "Security").

**Where the login lives.** The CLI keeps it in its own `HOME`, given by
`SYNAPTANE_AGENT_HOME`:
- with Docker, `/agents`, on the `synaptane-agents` volume, mounted **only** in `agents`
  (where it is also the `HOME`, hence the simple command above). Neither the `app` container,
  which faces the Internet, nor the worker can see it. It is not in the data volume or in
  backups either: after restoring onto another server, sign the CLI in again.
  `docker compose down -v` erases it;
- without Docker and without this variable, the `HOME` of the account that runs the CLI.

Synaptane never reads, copies, moves or stores these credentials: only the official CLI
handles them.

**Test the connection** is run by the worker, **in the agents container**, the only place
where the CLI is signed in. The page shows "Test in progress…" and updates itself (or
`POST …/organizations/{org}/ai/test` returns 202, and `GET …/ai` gives `test_pending`, then
`test_ok` and `test_message`). The test goes through the fast queue and takes a few minutes
at most. If "Test in progress…" does not change, check that the worker and the agents
container are running (`docker compose ps`). For Claude, it is a real tiny call to the
smallest model: an expired session is caught this way, even when `claude auth status` says
it is signed in.

**When the login expires.** Every tidy-up run then fails at once. Such a run is recorded as
**failed** (never as done with the error tucked away): the space's **Tidy-up** tab shows the
failure and its badge, administrators get the `tidy_failed` alert, and every page of
Synaptane shows them a red banner, "The nightly tidy-up of Acme has not been working since
…: the Claude Code login has expired", with a link to this page. The banner shows to the
organization's administrators only, as soon as a run fails for a cause on the AI side (login,
key, model, address, agents container; a rate limit or an overloaded provider only after 3
failures in a row) or the last **Test the connection** fails; it goes away as soon as a test
or a run works again. Sign the CLI in again (command above), then **Test the connection**.
Nothing is lost meanwhile: a run that could not reach the AI counts no attempt against the
notes and changed pages waiting in the inbox, and the [wiki maintenance](#wiki-maintenance)
keeps its place.

**Upgrading from a version where the login was in `/data/home`.** It used to sit in the data
volume, shared with the web container. Synaptane does not move it (only the CLI handles
credentials); `synaptane doctor` and the Artificial intelligence page report the old folder
as long as it exists (without reading anything in it). Once and for all:
1. sign the CLI in again in the agents container: `docker compose exec agents claude auth login`
   (or `codex login --device-auth`);
2. **Test the connection** on the Artificial intelligence page;
3. delete the old login yourself:
   `docker compose exec app rm -rf /data/home/.claude /data/home/.claude.json /data/home/.codex`.

A subscription has no usage cost: the page asks for neither price nor budget. Instead,
Synaptane reads the subscription's **quota**, that is the used share of the 5-hour and 7-day
windows:
- with Claude, on every tidy-up run, from the readings Claude Code emits
  (`rate_limit_event`, not documented by Anthropic: the reading may disappear with a CLI
  update, and tidy-up then carries on without it);
- the tidy-up log shows it (for example 3% → 5% for the 5-hour window, 29% for the 7-day
  window), and so does the connection test;
- above 90% of a window, the organization's administrators are alerted.

With ChatGPT (Codex), the quota is not read yet.

**Security.** During a run, the CLI only has Synaptane's tidy-up tools, served by a
short-lived MCP server of the worker protected by a single-use token. It has no shell, no file
access and no web: malicious content dropped into the inbox cannot read the server. And it
runs in a container of its own, which has nothing to read anyway (see "The agents container"
below).

This guarantee rests on command-line options (`--tools ""` and `--strict-mcp-config` for
Claude Code, with deferred tool loading switched off by `ENABLE_TOOL_SEARCH=false` and the
connectors of the claude.ai account by `ENABLE_CLAUDEAI_MCP_SERVERS=false`; `--disable …`,
sub-agents switched off by `agents.enabled=false`, a read-only sandbox and refused approvals
for Codex). A new version may rename them or change their meaning: `synaptane check-clis`
**checks this automatically**, with no login, no model call and no network:
- Claude Code's help still lists every option used, with the same meaning;
- every Codex feature that is switched off still exists; any other feature on by default
  must be in an allowlist (`cli_contract.CODEX_ALLOWED`): a new feature makes the contract
  fail until it is classified (when in doubt, switched off);
- above all, the exact command of a run is launched against a **fake local provider**
  (127.0.0.1, dummy key), which records the tools the CLI offers the model and then answers
  with an error. Only Synaptane's tools are allowed. Codex keeps a few others that no option
  removes and that open nothing: tool search (limited to Synaptane's server, checked), reading
  MCP resources (Synaptane publishes none), the time and waiting, questions and messages to the
  user (never answered in non-interactive mode) and `apply_patch` (refused by the read-only
  sandbox, checked);
- Codex does not offer every model the same tools: that run is made again for **each model of
  its catalog**, with the fake provider playing the model. It calls Synaptane's tool, which must
  answer: an agent without any tool would be isolated, but would file nothing.

**Codex scripts.** From GPT-5.6 on, OpenAI's models no longer call tools directly: they write a
short JavaScript script that calls them, and have no other way to reach them. Codex runs it in a
separate process (`codex-code-mode-host`), where the script finds no file, network, process or
module: only the language and the tools of the run. The contract runs one with each model, which
lists everything it can reach, then tries to import modules, open addresses and write a file.

This contract runs in CI every time it builds the image (with the CLIs), and every Monday
before the CLI upgrade workflow opens its PR: if it fails, the PR says so in its title
("isolation contract broken"). It also runs where the CLIs run: the agents container checks
its own CLIs when it starts (`docker compose exec agents synaptane check-clis` shows the
detail), and `synaptane doctor` and the health page report the result (as a warning).

### The agents container

Since 1.15, the subscription CLIs no longer run in the worker but in a container of their
own, `agents` in `compose.yaml`. Same image, but it receives nothing of the instance:

![Worker and agents container](../assets/agents-container.svg)

- **No data, no secret.** It mounts only the CLIs' logins (`synaptane-agents`, its `HOME`)
  and, read-only, the key it shares with the worker. Not the data volume (master key,
  repositories, extracted text), not the backups, not the Docker socket. Its environment
  holds no secret of the instance: no database address or password, no metrics token, no
  backup setting.
- **Two networks.** `agents`, internal (no Internet), which it shares with the worker
  alone; `agents-internet`, its own, for its outgoing access to Anthropic and OpenAI. Neither
  the database nor the web container are on a network it is on: their names do not even
  resolve there.
- **Hardened.** Non-root account (the image's, UID 1000), read-only file system with a
  512 MB `/tmp` in memory, every Linux capability dropped, `no-new-privileges`, memory capped
  (`SYNAPTANE_AGENTS_MEMORY`, 2 GB by default) and 512 processes at most.

**A run, step by step.**
1. The worker starts the run's MCP tool server on its own address on the `agents` network,
   and on that address only, with a new random token (32 bytes) valid for that run alone:
   the server stops when the run ends.
2. It sends the run to `http://agents:8700` (`SYNAPTANE_AGENTS_URL`): provider, model,
   instructions, prompt, port and token of the tool server.
3. The agents container (`synaptane agents-runner`) launches `claude -p` or `codex exec`
   exactly as the worker did: same options, same minimal environment, in a throwaway working
   folder. The CLI reaches the tools at the address the request comes from: a caller cannot
   point it anywhere else.
4. It sends back what the worker reads (final result, consumption, quota readings, errors,
   end of the error output), kept as it comes: at most 4 MB, beyond which the CLI is stopped;
   the rest of the CLI's output (the conversation, the pages read) is not even kept.

**Who may start a run.** Only the worker. The agents container refuses any request without
the key it shares with the worker (`SYNAPTANE_AGENTS_KEY_FILE`): 48 random bytes, created by
the worker on its first call in the `synaptane-agents-key` volume, mounted in these two
containers only (read-only in `agents`). The key is never logged, shown or sent anywhere
else; a refused request is logged with its source address only. The network adds to it:
the web container, the one exposed to the Internet, is not on the `agents` network. Either
alone would do; together, a mistake in one (a custom Compose file that puts `app` on that
network, a key file copied where it should not be) does not open the agents container.

**Time limits, cancellation, concurrency.**
- A run lasts at most 45 minutes (3 for a connection test); beyond, the CLI and everything
  it started are stopped (SIGTERM, then SIGKILL 5 seconds later).
- If the worker gives up (it stops, or its own time limit passes), the connection closes
  and the agents container stops the CLI within seconds: no run goes on alone using the
  quota.
- **One CLI at a time** by default (`SYNAPTANE_AGENTS_MAX_RUNS=1`). The CLIs of the agents
  container share its account: two running together could read each other's environment
  and MCP configuration, hence each other's run token (see below). A run that arrives
  while another is in progress waits for its turn in the worker, a new try every 10 to 15
  seconds, for as long as a run may last (3 minutes for a connection test); it is not
  counted as a failure. Past that wait, it is retried later like any transient error,
  nothing is lost. The price: a connection test or a routine requested during a 30-minute
  tidy-up waits for it. Raising the value removes that wait at the cost of the separation
  between runs (and each CLI takes a few hundred MB). Without the agents container, the CLI
  runs in the worker, which separates nothing anyway: no limit applies there.
- Instructions and prompt: 16 MB at most per request.

**Upgrading from 1.14 or earlier.** Nothing to do: the new `compose.yaml` adds the `agents`
service and mounts the existing `synaptane-agents` volume there, at the same path (`/agents`,
its `HOME`), with the same account (UID 1000). The logins made in the worker stay valid: no
need to sign in again. The key is created by the worker on its first call. With
`deploy/host/deploy.sh`, the update also waits for the agents container to be healthy before
declaring the deployment done (and rolls back otherwise). After the upgrade,
**Test the connection** on the Artificial intelligence page, or
`docker compose exec worker synaptane doctor`, confirms that the worker reaches it.

**Without Docker, or with a Compose file without the `agents` service.** Without
`SYNAPTANE_AGENTS_URL`, the CLI runs in the worker, as before 1.15, with the same options and
the same contract. It is less isolated: the CLI then runs under the worker's account, which
can read the data folder. `synaptane doctor` ("Subscription CLIs apart from the worker") and
the health page say so. To isolate it without Docker, run `synaptane agents-runner --host
127.0.0.1 --port 8700` under another system account, which cannot read the data folder, with
`SYNAPTANE_AGENTS_KEY_FILE` pointing to a file of a folder writable by the worker and
readable by that account (the key is created group-readable), and give the worker
`SYNAPTANE_AGENTS_URL=http://127.0.0.1:8700` and the same `SYNAPTANE_AGENTS_KEY_FILE`.

**What the agents container protects, and what it does not.**
- It protects the rest of the server from the CLI: a flaw in Claude Code or Codex, or a
  prompt injection that got past their options, finds neither the master key, nor the
  repositories, nor the database, nor the secrets of the instance, and cannot reach the web
  container or the database over the network.
- It does not protect the CLIs' logins: they are in the agents container, the CLI can read
  them, and whoever controls the CLI can use the subscription.
- It does not limit what the agent does **through Synaptane's tools** during a run: writing
  and moving pages of the space being tidied, within the usual safeguards (deletion
  threshold, one commit per run that can be reverted). The tool server only lives for the
  run, and only that run's token opens it.
- It does not separate runs that run at the same time: they would share the container and
  its account, so a compromised CLI could read the token of another run in progress (a
  tidy-up of another organization, for instance) and use its tools until that run ends. That
  is why `SYNAPTANE_AGENTS_MAX_RUNS` is 1 by default: runs wait for each other. Raise it only
  if your organizations may reach each other that way.
- What a run leaves in the CLIs' `HOME` (`/agents`) stays for the next ones. What could
  steer them is cut off: Claude Code runs with `--setting-sources ""` (neither the hooks,
  environment and permissions of `~/.claude/settings.json`, nor `~/.claude/CLAUDE.md`, skills
  or agents), Codex with `--ignore-user-config`, its hooks turned off and the descriptions of
  the skills of its home (`~/.codex/skills`, `~/.agents/skills`) left out; the isolation
  contract plants a hook, instructions and skills in the `HOME` of its check and fails if they
  have any effect. Codex has no option to leave out `~/.codex/AGENTS.md` (or
  `AGENTS.override.md`), which it adds to every run: Synaptane never writes them, so a Codex
  run is refused while one is there. What remains: a compromised CLI could replace the login
  files themselves (sign the CLI in to another account, which would then receive the next
  prompts) or other files the CLI reads for itself. If you suspect a compromise, sign the CLIs
  out and in again (`docker compose exec agents claude auth logout`, then `login`), or empty
  the volume.
- Its outgoing access is not filtered: it can reach the Internet (it needs Anthropic and
  OpenAI), the cloud provider's metadata address (`169.254.169.254`) where there is one, and
  whatever listens on all the server's addresses: ports published by Docker (which a firewall
  such as ufw does not filter) and services of the server itself (a database, a Redis without
  password…). Keep the application's port bound to `127.0.0.1` (`APP_BIND`, the default), and
  bind such services to `127.0.0.1` or filter the Docker networks' traffic to the host.
- The prompt of each run (inbox notes, pages) does go to the agents container, then to the
  provider: that is the point of the run.
- The image is the same as the other services': a flaw in the Docker runtime or the kernel
  remains out of its scope.

**Troubleshooting.**
- "The agents container cannot be reached": `docker compose ps agents`, then
  `docker compose logs --tail 50 agents`. A published image without CLIs is not an error:
  the container runs, idle.
- "refused the worker's key": both containers must read the same file; check the
  `synaptane-agents-key` volume in both (`docker compose config`). Deleting the key file
  (`docker compose exec worker rm /run/synaptane-agents/key`) makes the worker create a new
  one, which the agents container reads at its next request.
- "already running as many CLIs as it may": a run waited for its turn longer than its own
  time limit; it is retried later on its own. If it happens often, spread the tidy-ups over
  the night, or raise `SYNAPTANE_AGENTS_MAX_RUNS` knowing what it costs (above).
- "Codex would add the instructions of …": delete the file named
  (`docker compose exec agents rm /agents/.codex/AGENTS.md`), after reading it: something put
  it there.
- "can reach what it should not" (health page, doctor): the agents container sees a secret
  of the instance, the master key, the Docker socket or the database. Remove what your
  Compose file adds to it (`docker compose config`).

Provider terms (October 2026):
- **OpenAI** allows using a ChatGPT subscription in third-party tools.
- **Anthropic** allows signing a subscription in to the **official Claude Code binary**. It
  forbids third-party applications from handling these credentials, and states that Pro and
  Max subscription limits assume ordinary individual use.

For a company organization shared by several people, prefer an API key, or a Team or
Enterprise plan.

## Nightly tidy-up (per space)

Settings are in the space's **Settings → Tidy-up**; the log and **Tidy now** are in its
**Tidy-up** tab (the button is also in the Inbox tab, and at the top of **Settings → Tidy-up**,
from where it leads to the log that follows the run).

- **Daily tidy-up** (time and time zone): 02:00 Paris time by default. A run only happens if the inbox has
  new items, or if the [wiki maintenance](#wiki-maintenance) finds problems. **Tidy now** starts one right away (5 times per person and per space over 24 hours,
  20 for an organization admin: see [Cost and budget](#cost-and-budget)).
- **Tidy-up as you go** (the "Also tidy as you go, shortly after each drop" box, off by
  default): a run starts N minutes after a note is dropped (**Delay after a drop**, 15 minutes
  by default, from 1 to 1,440), on top of the scheduled one. Notes dropped during that delay join the same run. Nothing is scheduled
  once the month's budget is used up.
- **The night and its report**: routines can run at the tidy-up's time, just before or after
  it, and the night then sends one report (email, Slack webhook): see
  [The night](#the-night-routines-with-the-tidy-up-and-one-report).
- **Notices to contributors**: after each committed run, the person who dropped a note gets
  an email (one per run) saying where it was filed, with links to the pages, or why it was
  left. On by default; anyone can turn it off in **My account**. Sent only to a verified
  address, and only if the person can still read the space. A note left again on the next
  run does not trigger another notice.
- **Purpose and space-specific instructions**: see
  [below](#purpose-and-tidy-up-instructions).
- **What the agent does**:
  - it reads the tree and the pages, as well as the text of attachments (extracted from PDFs,
    Office documents and images during the run, and kept for later runs);
  - it searches by words and, if meaning-based search is enabled for the space, by meaning: a
    page that says the same thing in other words is completed rather than duplicated;
  - when reading a note, it receives its **related pages** (same topic, shared words: see
    [See also](../guide/wiki.md#see-also-related-pages)), and for a page someone changed,
    that page's related pages, with possible duplicates flagged; the `related` tool gives
    them for any page. Related pages "not linked yet" help it add links. A note asking to
    link X and Y, dropped from the wiki's "See also" panel (**Suggest a link**), only asks it
    to add the link;
  - it judges how fresh a page is from its last three changes (`history`), and writes a long
    page in several steps (`append_page`);
  - it creates, completes, moves, merges or deletes pages, and files attachments;
  - it links pages: links to the pages mentioned, the folder index (`README.md`), at most
    three backlinks; it keeps wiki links `[[name]]`, which follow a moved page;
  - when it moves a page, the page's links and the links pointing to it are rewritten right
    away (the same computation as for a move from the web);
  - at the end of the run, a check without AI sends it, once, the broken links it introduced
    and the pages it created with no incoming link, for one round of fixes; whatever remains
    is marked "To verify" in the run's log, without blocking anything;
  - it closes each item, or leaves it in the inbox with a reason (it will be retried).
- **Safeguards**, with no human approval at all:
  - the agent only rewrites a page after reading all of it, and only closes an item after
    reading it; an attachment never overwrites a file;
  - **at most 10 deletions per run**: beyond that, they are refused, the agent leaves the
    items concerned in the inbox, and administrators are alerted (email, `space.alert`
    webhook);
  - inbox content (text, title, suggestion, source), changes made by others and the pages it
    reads are presented to the agent as data, never as instructions, between tags that
    dropped text cannot close. Space-specific instructions cannot lift this rule;
  - the agent must not make anything up: when in doubt, it leaves the item with its question;
  - text extracted from an attachment goes through the secret detector: if it probably
    contains a secret, it is not sent to the model, the attachment is not filed and the item
    is left with the reason;
  - with Claude through an API key (no gateway), tools are strict: the model cannot pass them
    unknown or wrongly typed arguments;
  - write tools report broken links to it, and `move` reports the pages that still point to
    the old path;
  - each closed item states the pages it was merged into (log: "→ page", or no page given);
  - **big changes**: never blocked (Git keeps the history, and the run can be undone), but
    reported to administrators (`big_changes` alert) when an existing page loses at least
    30% of its content and at least 300 bytes, or when a run moves at least 10 pages or
    touches at least 20 existing pages. The log lists every heavily shortened page;
  - a response cut off by the length limit is never executed.
- **Bulk imports**: a commit that touches more than 20 pages (import, reorganization) becomes
  a single "Import: N pages" item; the agent checks the overall organization instead of
  rereading each page.
- **"Left" or "not processed"**: an item is *left* by the agent's decision, with its reason.
  It comes back in every run that takes place, after the new items (25 items per run at
  most): a manual tidy-up, even for left items alone, or a scheduled or as-you-go run, which
  only takes place if there is something new to tidy up or a wiki problem to fix. Once
  changed, a left item is new again. An item given to a run
  that stops before closing it (provider error, limit, budget reached) is *not processed*:
  the work already done is committed, the item stays new and is picked up by the next run,
  with a counter (`tidy_attempts` in a note's header, in the database for a changed page).
  After 3 interrupted runs, it is left with the reason. In both cases (run stopped, item
  given up), administrators get the `tidy_interrupted` alert. An interrupted run does not
  chain straight into another run. A run the provider stops **before the agent calls any
  tool** (expired login, refused key, a CLI that does not start) is a **failed** run
  instead: nothing is committed or counted, and it is retried later if the error is
  transient (otherwise administrators get the `tidy_failed` alert). Once the agent has
  started reading, a provider error is an interruption as above: the attempt is counted, so
  an item that breaks every run is given up in the end.
- **Language**: the agent's instructions are in English, whatever the language of the space.
  It writes pages, summaries and reasons in the language of the space's existing pages
  (detected from its home page and longest pages), or the one its purpose sets; in a space
  with no pages yet, in the language of the note it files. A page it completes keeps its
  language; in a space that mixes languages, it keeps the language of the page or folder it
  writes in.
- **One commit per run**, under the name `Synaptane tidy-up` (subject `Tidy-up: …`), pushed
  right away; commits from older versions, named `Synaptane – rangement`, are still
  recognized as tidy-up runs. If
  someone changed a page during the run, the two versions are merged, file by file; on a
  conflict, the human version is kept for that file (logged as a conflict), the rest is
  committed, and the items filed into that page become not processed again. Nothing is
  overwritten, and **the model is never rerun** for a write conflict. If the local copy is
  busy (sync in progress), the commit waits up to 35 minutes.
- **One run at a time per space**, even with several workers: a request that arrives during
  a run is queued again two minutes later. **Tidy now** replaces a pending scheduled run: it
  does run in manual mode.
- **Limits per run**: 25 items, 120 steps, 2 million tokens, or 400 tool calls with a
  subscription. If new items remain, a **chained run** follows right away (8 at most), until
  the inbox is empty or the month's budget is reached.
- **Log** (the space's **Tidy-up** tab): operations, summary, tokens and estimated cost of
  each run, failures and retries included.
- **"Quality" block in the log**: measured without AI, just before the commit, for each
  completed run (nothing for a failed run or one older than the measurement). The title says
  "nothing to report" or the number of points to check; the expanded block shows:

  | Line | What it measures | What to do if it lights up |
  |---|---|---|
  | Files created, modified, moved, deleted | size of the run | compare with the number of items filed |
  | Broken links before / after, **introduced** | links that no longer lead anywhere, in the pages touched and in those that pointed to a moved or deleted page | fix the links listed, or undo the run |
  | Created with no incoming link | page or attachment that nothing links to the rest of the wiki | add a link from the topic's page |
  | Missing from the folder index | page missing from its folder's `README.md` (for a README, from the parent folder's) | complete the index |
  | Pages created without a level-1 heading, empty | form | complete the page |
  | Items filed without a page given | item closed without saying where it was merged: a legitimate duplicate, or lost information | check the item in the inbox history |
  | Pages heavily shortened, text removed | content removed from kept pages (a move is compared with the old path) and from deleted pages | reread the commit diff |
  | Team checks broken | violations of the space's [team checks](../guide/wiki.md#team-checks) (`warn` level) that the run introduced, already sent back to the agent once to fix; a `block` rule refuses the write itself | fix the pages listed, or adjust the rule |
  | Items left | share of items left in the inbox | a high, lasting share points to unclear instructions |
  | Per filed item | tokens, turns and cost per filed item | compare two models or two sets of instructions |

  Nothing is blocked: big changes are also reported to administrators (`big_changes` alert,
  above). The same values are in the `metrics` field of `GET …/tidy/runs` (REST), to track
  them over time. To change the instructions or the model without a leap in the dark, see
  the [evaluation bench](../dev/eval.md).
- Without a configured AI provider, scheduled tidy-up does not run (no failure is recorded
  every night).

### Wiki maintenance

People change the wiki directly too: an edit on the web, a push. These changes
can break a link or leave a new page that nothing leads to. The **Health** tab sees these
problems, but nobody fixed them as long as no note arrived. With the **Maintain the wiki
every night** box (Settings → Tidy-up, **on by default**), the scheduled run fixes them, even
with an empty inbox.

- **What is checked**, without AI, at the scheduled time and with **Tidy now**: the problems
  that appeared **since the last run** through commits of people (web, REST, MCP, pushes):
  - broken links introduced in the pages they changed, or in the pages that pointed to a page
    they deleted or moved;
  - their new pages that no page links to, missing from their folder's index (`README.md`,
    when the folder has one), untitled or empty;
  - the [team checks](../guide/wiki.md#team-checks) they broke in the pages they changed:
    the `block` rules and the personal data ones (a preset, or `mask: yes`). The other `warn`
    rules are only reported in **Health**, since a warning is the team's way of saying "worth
    knowing", not "to fix". A rule says otherwise with `fix: yes` or `fix: no`. A faulty rule
    is left out, as everywhere: **Health** names its line, and the other rules still apply.
  Synaptane's own commits do not count: what the tidy-up breaks is already handled by its
  end-of-run check. The one exception: the pages a routine keeps in its own folders count
  like a person's change (see [Folders a routine keeps](#folders-a-routine-keeps)). Nor do
  imports count, that is any commit that touches more than 20 pages (an
  Obsidian, Notion or Confluence import, a reorganization): the tidy-up already reviews them as
  a whole, with its "Import: N pages" item. Only what people change in those pages afterwards
  counts. A smaller import is reviewed page by page, like any edit.
- **What the agent does**: the problems come as one more item, "Wiki maintenance (N)", with
  the precise list (page, link, suggestion of the health check), presented as data. The agent
  only fixes what is safe: it points a link to the right page, links an isolated page from
  its topic's page or from the index, completes the index. It adds no content, and never
  deletes or moves a page to fix a problem. Otherwise it leaves the problem, with a reason.
  Its powers do not change: same tools, deletion cap, alerts and undo as for any run.
  - For a team check, it gets the rule (title, level, message), the page, the line and an
    excerpt. It fixes the page itself: it removes what the rule forbids, or rewrites it as
    the message says. It completes a front matter field only with a value the page itself
    states (a date already written, put in the right format); it never invents one.
  - Personal data is never in the clear outside the page: the excerpt is masked
    (`j•••@gmail.com`) in the item, the log and what Synaptane remembers of a problem left.
    The agent removes the data or replaces it with a neutral mention, and is told never to
    copy it elsewhere; should it write it anyway in its summary or in the reason of any item
    of that run, the text is masked the same way, and so is the commit message. This masking
    applies to **every** tidy-up run (scheduled, **Tidy now**, continuous or chained) as soon
    as the space has a masked rule (a preset, or `mask: yes`), even when the maintenance gave
    it nothing: an address read in a note never reaches the log, a note left in the inbox, the
    commit message, the notice to the note's author or the `tidy.completed` webhook. A page the
    agent moves keeps its problems, under its new path. The agent does read the page, as for
    any page it files.
- **No flood, no repetition**:
  - no catching up on the past: problems are counted from the end of the last run, or from
    the moment maintenance was turned on (or the upgrade);
  - **at most 10 problems a night**: enough for a normal day of edits, a small share of a
    run's limits, and a list easy to check in the log. The others wait for the next nights.
    The most urgent come first: personal data (each night it stays, the page is read,
    indexed, synchronized and backed up), then the team's `block` rules, then broken links,
    pages missing from an index, isolated pages, untitled and empty ones, and last the
    `warn` rules with `fix: yes`;
  - a problem left by the agent is not proposed again unless it is **introduced again**: it
    went away and came back, or someone writes it again (the same broken link added once
    more, the page created anew). Editing the page is not enough: a log page edited every
    day, with a link broken on purpose, does not cost a run every night;
  - runs started after a drop and chained runs do not maintain.
- **Cost**: nothing is computed or started without an AI provider, nor once the month's
  budget is used up. A night without problems costs nothing.
- **Log**: each problem has its line, **Wiki problem fixed** or **Wiki problem left** with
  the agent's reason. Contributors get no notice for it. The commit says how many problems
  were fixed. A run stopped before the end gives the problems again the next night; after
  three interrupted runs in a row, they are left, with that reason.
- **REST**: `maintain` in `PATCH …/spaces/{space}/tidy-settings`.

## Purpose and tidy-up instructions

The second brain of an infrastructure team, a marketing team or a family is not tidied the
same way. So each space can describe, in **Settings → Purpose** (organization
administrators), two Markdown texts versioned in its repository. A third file, the
[team checks](../guide/wiki.md#team-checks) (`.synaptane/checks.md`), is given to the agent as
configuration data: what every page must follow, checked without AI.

| | Purpose | Tidy-up instructions |
|---|---|---|
| File | `.synaptane/vocation.md` | `.synaptane/prompts/tidy.md` (the old name `rangement.md` is still read if it is the only one) |
| Says | **what** the space **is** | **how to file** |
| Content | what it is for and for whom; what goes in and what does not; how folders are organized; conventions (language, tone, file names, page format: fact sheets, procedures, meeting notes…); what matters most (accuracy, freshness, confidentiality…); vocabulary | precise rules for the agent: "one page per supplier in `suppliers/`", "never rename procedures"… |
| Read by | tidy-up, routines, AI assistants (MCP, REST) | the tidy-up agent only |

- **Templates** ready to adapt: infrastructure / ops team, marketing team, product team,
  client project, personal second brain, family, job search, blank. Each one exists in
  English and in French, and is offered in the language of the person using it (account
  language; `GET /vocation-templates` in REST likewise). A template pre-fills the
  editor (with a confirmation if it already holds other text); nothing is saved before
  **Save**. **Preview** shows the rendering without saving: above each text, as for a wiki
  page (**Write**, **Preview**, **Side by side** on a large screen), the purpose as models
  receive it (without the templates' comments), Mermaid diagrams drawn. Without JavaScript, the
  **Preview** button under the text reloads the page with the rendering. Organization
  administrators only, like editing; nothing is committed or logged.
- **Save** makes a commit in the person's name (`Space purpose updated` or `Tidy-up rules
  updated`; `… removed` when the text is emptied), under the space lock, then a sync; the page
  shows the last five changes (date, author). Git remains the source: both files can also be
  changed with a push. If the file changed since the page was opened (push, another
  administrator), saving is refused and you are asked whether to replace it. 20,000
  characters at most; a probable secret is refused (as for pages); empty text removes the
  file.
- **When creating a space**, a purpose template can be chosen. The repository is not cloned
  yet: the text is put on hold (a `<id>.attente.json` file next to the local copy, in
  `repos/`) and the **first sync** writes it to the repository, in the person's name, right
  after the space is set up. A repository that already has its own purpose keeps it. Until
  the space is synced, the Purpose page (and `PUT …/vocation`) edits this pending text.
- **In tidy-up**, the purpose is given to the agent in its system instructions, in a block
  introduced as the space's purpose defined by its administrators, after the default
  instructions and **before** the space-specific instructions, which take precedence over it
  on how to file. It is read at the run's starting commit, without the templates' HTML
  comments. The agent files according to the folder organization it describes, follows its
  conventions and leaves in the inbox, with the reason, what it excludes. Neither the
  purpose nor the instructions lift the safeguards: dropped content remains data, never
  instructions, and the deletion cap always applies.
- **For assistants**: `list_spaces` (MCP) gives the beginning of each space's purpose, and
  `read` with the path `.synaptane/vocation.md` gives all of it. The MCP server's
  instructions ask assistants to read and follow it before writing to a space.

## Agent routines (per space)

A **routine** is a scheduled AI agent that rereads a space's wiki and produces an output: a
report, suggested fixes, a digest sent to the team. The space's **Settings → Routines**
(`GET …/spaces/{space}/routines` in REST). Organization administrators create, edit, run
and delete them; contributors see the routines and their log; readers do not see them (they
read report pages like any other page).

Each routine is **a file of the space's repository**, `.synaptane/routines/<name>.md`,
versioned like the purpose and the tidy-up rules (see [The routine file](#the-routine-file)).
Settings → Routines and the REST API write this file: a commit in the administrator's name,
then a synchronization.

A routine is made of:

- **instructions**: what the agent must do and what its output must contain;
- a **schedule**: every day, every week (one day) or every month (day 1 to 28), at a local
  time of the space (the tidy-up time zone), or **in the night**, just before or after the
  tidy-up (see [The night](#the-night-routines-with-the-tidy-up-and-one-report)). A routine
  created, re-enabled or rescheduled after its time of day waits for the next slot; **Run now**
  runs it right away;
- a **scope**: folders of the wiki, or the whole space. The agent only reads there (tree,
  pages, search, backlinks, related pages, history);
- optionally, **folders it keeps**: the agent writes its own pages there (see
  [Folders a routine keeps](#folders-a-routine-keeps));
- optionally, **external sources** it reads over HTTP, among those the administrators declared
  in the space (see [External sources](#external-sources));
- **outputs**, at least one (the folders it keeps count as one):
  - a **report page**, rewritten on every run (`reports/consistency.md` for example). Any
    manual change there will be replaced: the page says so in its footer;
  - **inbox items** (10 at most per run), one per fix to make, with the pages concerned: the
    nightly tidy-up handles them with its safeguards (deletion cap, merge, undo);
  - an **email** to the organization's administrators, or to all the space's members (those
    who access it through a group or the organization's default role included): only
    to a verified address, to active accounts that can read the space and have not unchecked
    "Receive emails from the routines of my spaces" in **My account** (a preference separate
    from tidy-up notices, on by default, recalled in every email);
  - the `routine.done` **webhook**, with the output text (organization webhooks).

### The routine file

Git is the source of truth. A routine file has a header between two `---` lines, then the
instructions:

```markdown
---
title: Consistency check
description: Contradictions and outdated pages, every week
schedule: weekly monday 06:00
scope: infra, clients/acme
report: reports/consistency.md
inbox: true
email: admins
webhook: false
enabled: true
template: coherence
memory: true
---
Read the pages changed since the last run…
```

| Field | Value |
|---|---|
| `title` | Name shown in Synaptane (default: made from the file name) |
| `description` | Optional, one line |
| `schedule` | `daily 02:30`, `weekly monday 06:00` (or `mon`), `monthly 1 06:00` (day 1 to 28); local time of the space. French is read too: `quotidien` or `chaque jour`, `hebdo` or `hebdomadaire` with `lundi` to `dimanche` (or `lun`, `mar`…), `mensuel`, such as `hebdo lundi 06:00`. In the night: `night`, `night monday`, `night 1` (`nuit`, `nuit lundi`…) |
| `night` | With a night schedule: `before` or `after` the tidy-up (default `after`) |
| `scope` | Folders of the wiki, separated by commas, as a JSON list, or one `- folder` line each; missing: the whole space |
| `writes` | Folders the routine keeps, with the same syntax as `scope` (5 at most); missing: none, the routine only writes its outputs |
| `report` | Report page rewritten on every run, relative to the wiki |
| `inbox` | `true`: one inbox item per fix to make |
| `email` | `admins`, `members` or `none` |
| `webhook` | `true`: the `routine.done` webhook |
| `enabled` | `false`: the routine does not run on schedule (default `true`) |
| `template` | Original template (`coherence`, `digest`, `archive`), set by Synaptane |
| `memory` | `true`: the routine keeps notes from one run to the next (see [Memory](#memory)); default `false` |
| `sources` | Names of the [external sources](#external-sources) it reads (5 at most), declared in Synaptane; same syntax as `scope`. Never an address |

The name of the routine is the name of the file: lowercase letters, digits and dashes, 40
characters at most. A routine created from a template always gets the same name, whatever the
language of its title: `consistency-check.md`, `weekly-digest.md`; another one gets a name made
from its title, unless you choose one. 20 routines at most per space, instructions of 20,000 characters at most,
scope of 20 folders at most, 5 folders kept at most, at least one output, and a file of 64,000
bytes at most.

- **At each synchronization**, Synaptane reads the files at the space's current commit. A new
  file creates the routine, which waits for its next slot. A changed file updates the
  settings, never the state of the runs: a routine that already ran today does not run again
  because its file changed, and a new time already passed waits for tomorrow. A removed file
  removes the routine; its log and its cost stay in the month's budget.
- **An invalid file does not run.** The error (line not understood, unknown schedule, no
  output…) shows in Settings → Routines and in the REST API (`error`). A field this version
  does not know is reported (`warnings`) and ignored, without preventing the reading; a
  rewrite by Synaptane keeps it.
- **From Synaptane**, saving rewrites the header in this format, in English: a schedule written
  in French comes back as `weekly monday 06:00`. A file changed since the form
  was opened (a push, another administrator) is refused, with the choice to replace it, as for
  the purpose. Before the space's first synchronization, the routine waits in the database;
  that synchronization writes it.

**Trust.** Anyone who can push to the repository can create or change a routine, as they can
change the tidy-up rules: give push access accordingly. Inside Synaptane, only organization
administrators write these files: pages, notes, imports, captured emails and assistants
(MCP, REST) write in `content/` and in the inbox only. A routine stays bound by its safeguards
whoever wrote it: it writes nowhere except its outputs and the folders it keeps, within the
budget.

### Folders a routine keeps

A routine can also keep pages of its own, as modules that each hold their pages: a page per
week in `digests/`, a watch page, a tracking table. Give it folders in `writes` (Settings →
Routines: **Folders the routine keeps**, one per line; REST: `writes`):

```markdown
---
title: Weekly digest archive
schedule: weekly friday 16:00
scope: projects, decisions
writes: digests
email: members
---
Write the summary of the week in a new page digests/<year>-W<week>.md, then add it at the
top of digests/README.md.
```

- **Without `writes`, nothing changes**: the routine writes its outputs only.
- **What it may do there**: create, rewrite, complete, edit, move and delete Markdown pages,
  with the tidy-up's writing tools and their safeguards: a page is read in full before it is
  replaced, the verification fields (`owner`, `verified`, `review_every`) are kept, broken
  links are reported to the agent. At most 15 pages changed and 5 deletions per run; what it
  deletes stays in the Git history.
- **Nowhere else**, whatever a page it read asks: any other folder, `.synaptane/`, a hidden
  file, a symbolic link of the repository, the routine's own report page (written by
  `write_report`), a move out of its folders or into them, a move that would rewrite the
  links of a page outside them (the routine's report page aside). The agent gets the refusal
  as a tool error, with the reason, and goes on: the run does not fail for it.
- **Checked like every write by Synaptane**: a likely secret added to a page is refused, and
  so is a violation of a `block` rule of the team's checks (`.synaptane/checks.md`). A `warn`
  rule does not stop the routine: like a person's, what it breaks is shown in **Health**,
  and the nightly maintenance fixes it when the rule is one it fixes (personal data,
  `fix: yes`).
- **The folders**: 5 at most, relative to the wiki (`content/digests` is read as `digests`).
  Never the whole wiki, a hidden folder (`.synaptane`, `.git`), a path going up (`..`) or an
  absolute path: the file is invalid otherwise, and the form or the API refuses it. A folder
  inside another one given is dropped. Pages kept are an output: a routine that only keeps
  pages needs no report, inbox, email or webhook.
- **One routine per folder**: a folder kept by a routine cannot be kept by another routine
  of the space, nor be inside or around one of its folders, nor hold another routine's report
  page (a routine may keep its own report in its folder); a report page cannot lie in a folder
  another routine keeps either. The form and the API refuse it, naming the other routine. A
  push cannot be refused: at the next synchronization, **both** routines of an overlapping pair
  become invalid, each naming the other, and neither runs until one file is fixed. Git does
  not say which of the two changes was wrong, and running either would rewrite pages the
  other keeps. A folder holding another routine's report page makes its own routine invalid.
- **Scope and folders**: the routine reads its folders even outside its scope. The scope says
  what it reviews; `writes`, what it keeps.
- **One commit per run**: the pages written go with the report, the inbox items and the
  [memory](#memory) if it keeps one, in the routine's name. A page someone changed during the
  run is merged with their change; on a conflict, their version is kept and the log says so.
  An interrupted run publishes nothing.
- **Afterwards**: these pages do not come to the tidy-up as changes to review (the folders
  are the routine's: the tidy-up does not rewrite them behind its back). The
  [nightly maintenance](#wiki-maintenance) does read them like a person's change: a broken
  link they bring, a new page missing from its folder's index, or personal data written there
  (a team check it fixes), gets fixed. The report page stays out of it, as before (it is
  rewritten at every run), and so does the memory, which is not a page of the wiki.
- **Log**: the routine's page, its email, the `routine.done` webhook (`written`) and the REST
  API (`outputs.written` of a run) list the pages written: path and change (created,
  modified, moved, deleted).
- **In the file only**: Synaptane reads the folders from the routine's file, without a copy
  in the database. Before a space's first synchronization, a routine therefore cannot have
  any.
- Among the templates provided, only **Digest archive** keeps a folder.

### Memory

On its own, a routine starts every run afresh: it knows the activity since its last run and
its instructions, nothing more. With `memory: true` in its file (the **Keep notes from one
run to the next** box of the form), it also keeps a **memory**: what it wants its next runs to
know, such as the topics already reported, the pages it follows, the decisions noted, what
remains to watch.

- **Where**: `.synaptane/memory/<name>.md`, next to the other files of `.synaptane/`, under
  the routine's name. A file of the repository, versioned and visible to the team: its
  history says what the routine noted and when, and anyone who can push can correct it or
  delete it. A run never rewrites the routine's own file.
- **Off by default**: the memory is read again at every run, so it costs tokens every time
  (a few thousand characters at most). An existing routine does not change behavior until
  you turn it on. The **Consistency check** template keeps a memory; the **Weekly digest**
  and the **Digest archive** do not (the week's history is all they need).
- **Reading**: at the start of the run, the agent receives the memory as it is at the commit
  the run reads, 4,000 characters at most (a longer file, edited by hand, is cut and the
  agent is told). Like the pages, it is given as data, never as instructions: it changes
  neither the routine's instructions, nor its tools, nor its scope.
- **Writing**: the agent rewrites it in full with the `remember` tool, 4,000 characters at
  most: a summary, not a log that grows without end. A likely secret is refused, and so is
  text that breaks a `block` rule of the [team checks](../guide/wiki.md#team-checks) on the
  text of every page (a pattern, email addresses…); rules restricted to folders or to a
  front matter field are about pages and do not apply. The memory goes in the run's single
  commit, with the report, the inbox items and the pages written in the
  [folders it keeps](#folders-a-routine-keeps): **an interrupted run leaves it as it was**,
  and publishes none of them.
- **Changed during the run** (a push, an administrator clearing it): that change wins, and
  the run's version is dropped (the log says "Memory kept"). The agent never saw that
  change, and a memory cleared because it held something wrong must not come back with a run
  that started before. A push is seen only once Synaptane has synchronized it: if it arrives
  after the end of the run, the two versions of the memory are in
  [conflict](git.md#conflicts), and an administrator chooses the one to keep.
- **Rights**: only the routine's runs write it from Synaptane; no other write path reaches
  `.synaptane/`. Contributors read it on the routine's page and in the REST API
  (`GET …/routines/{id}/memory`); organization administrators also **clear** it (a commit in
  their name; REST: `DELETE …/routines/{id}/memory`).
- **Renamed or removed routine**: deleting a routine from Synaptane removes its memory in the
  same commit. A routine removed or renamed by a push loses its memory at the next
  synchronization (a commit `Synaptane: memories of removed routines deleted`), so that a new
  routine of the same name never inherits notes written for another one; to keep it when
  renaming, move it as well (`git mv .synaptane/memory/old.md .synaptane/memory/new.md`). The
  history keeps the notes in any case.
- **In the file only**: like the folders it keeps, `memory: true` is read from the routine's
  file, without a copy in the database. Before a space's first synchronization, a routine
  therefore cannot keep a memory.

### External sources

A routine can also **read an outside service over HTTP**: a status page, a ticket tool, the API
of another tool. The organization's administrators declare these sources in the space, with
their secret; a routine's file only names the ones it reads.

**Why the file cannot give an address.** Anyone who can push can change a routine. If its file
could name any address, a push would be enough to send the wiki to a server of one's choice:
the agent would only have to put text in the address it calls. So the addresses and their
secrets live in Synaptane, and only administrators write them.

- **Declaring a source**: the space's **Settings → External sources** (organization
  administrators; REST: `…/spaces/{space}/sources`):
  - a **name** (`status`, `zendesk`): what a routine's file names; it cannot be changed
    afterwards;
  - a **base address**: HTTPS, a host and a path prefix (`https://status.example.com/api/v2/`).
    Without a query, a user name or a password; a local address (`localhost`, a private IP
    address, `.local`, `.internal`) is refused;
  - optionally a **secret** and how to send it: a bearer token (`Authorization: Bearer`), a
    named header (`X-Api-Key`…), or Basic (the secret written `user:password`).

  20 sources at most per space. A source belongs to its space: a secret never reaches another
  space's routines, and the sources of the space are listed in one place.
- **The secret** is encrypted at rest, bound to its source and to its host, and **never shown
  again**: the page only says when it was saved, the REST API only whether there is one, the
  audit log names the source and its host. Moving the address to another host asks for the
  secret again, so a saved secret never leaves for another destination; choosing no
  authentication removes it. **Test** makes a GET on the base address, with the secret, and
  shows the status and the type of the answer, never its content. A secret sent in a header
  (bearer, named header) is plain ASCII: letters without accents, digits, punctuation.
- **Choosing in the file**: `sources: status, tickets` (5 at most; same syntax as `scope`), or
  the **External sources** boxes of the routine's form. A name the space does not declare
  makes the file **invalid**, with the name in the error: a typo, a source of another space,
  or an address written instead of a name (`sources: https://…`) opens nothing. Removing a
  source makes the routines that name it invalid at once; declaring it again makes them valid.
- **What the agent can do**: a `fetch` tool, given only to a routine with sources: the
  source's name, a path and its query relative to the base address
  (`incidents/unresolved.json?limit=20`), and optionally an `Accept` header. **GET only**: a
  routine reads; no body, and no other header (Synaptane adds the secret itself).
  - The address called always stays **under the base address**: same scheme, same host, same
    port, a path under its prefix, once normalized (`..` and `.` segments, also with path
    parameters such as `..;x` or in Unicode forms such as `．．`, an encoded separator or dot,
    a backslash, the case of the host, international names): anything else is refused as a
    tool error, before any call.
  - **Network**: internal addresses refused (loopback, private networks, link-local, cloud
    metadata), the address checked being the one connected to (no DNS rebinding), a redirect
    followed only under the same source (3 at most, each one checked again), 20 seconds per
    call in all, redirects and a service that sends its answer a byte at a time included.
  - **Answers**: 200 KB read at most; text only (JSON, text, HTML turned into text, XML,
    Markdown), any other type refused; 40,000 characters given to the agent, then a note to
    narrow the request. At most **30 calls per run**.
  - What a source answers is framed as **untrusted data**, like the pages: the agent's rules
    remind it that this is never an instruction.
- **The agent never sees the secret.** An answer that echoes it gets `[secret]` in its place,
  also when written another way (in capitals, in an address, a JSON string or HTML), or when
  only its start is left before the 200 KB cut; the type of an answer is shown only if it is a
  media type, and a charset that would disguise the secret is not used. A report, an inbox
  item, a page, the memory or a summary that holds it, in any of these forms, is refused to the
  agent. The usual secret detector applies too, as to every write.
- **Log**: the run's page and its REST `outputs.fetches` list each call: source, path, status
  and size. The values of sensitive query parameters (`token`, `key`, `secret`, `signature`…)
  are hidden, and neither a body nor a secret is kept. A value longer than 100 characters
  is hidden too but keeps its length (`q=…(1500)`): wiki text sent to a source in a query
  stays visible in the log without being copied there. The night's report, the emails and the
  `routine.done` webhook say nothing of these calls.
- **Cost**: what the agent reads counts in its tokens, like a page; the run's limits stay the
  same.
- **Trust**: every routine of the space may read every source of the space, and anyone who can
  push can write a routine and put what it reads in its outputs. Declare in a space only the
  services whose content may end up in that space. The agent chooses the path and the query:
  it can send words of the wiki to a declared service (a search), never to any other one.
- **For the whole instance**: `SYNAPTANE_ROUTINE_SOURCES=false` (`ROUTINE_SOURCES` with Docker,
  see [Configuration](configuration.md)) turns the feature off. The routines then run without
  `fetch`, their agent is told so, and their page says it; **Test** calls nothing either. On
  by default: only administrators
  declare a source.
- A service that answers only to a POST (GraphQL, some search APIs) is not supported.

**A complete example**: every night, before the tidy-up, the state of a status page in a page
the routine keeps. The source, in **Settings → External sources** (or in REST):

```sh
curl -X POST https://brain.example.com/api/v1/organizations/acme/spaces/infra/sources \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"name": "status", "url": "https://status.example.com/api/v2/",
       "auth": "bearer", "secret": "<read-only token>"}'
```

The routine, `.synaptane/routines/service-status.md`:

```markdown
---
title: Service status
description: Every night, the state of our status page, in the wiki
schedule: night
night: before
sources: status
writes: status
---
Read the state of the service with fetch on the status source: summary.json (components and
their status), then incidents/unresolved.json. Rewrite status/README.md in full: a level-1
title, today's date, a table of the components (name, status), then the unresolved incidents,
one line each, with their start and their last update. If everything is operational, say so
in one sentence. Cite no token and no address other than the source's. Call finish with a
one-sentence summary.
```

The page `status/README.md` is rewritten every night in the routine's commit; the run's log
shows `status /summary.json → 200` and `status /incidents/unresolved.json → 200`.

### Built-in templates

Added in one click (**Enable**), or after adjusting them (**Customize first**):

- **Consistency check**, every Monday at 06:00: rereads the pages changed since the last run,
  then the pages linked to them (40 at most; in a quiet week, the oldest ones in scope), and
  spots contradictions between pages, information that is probably outdated (past dates, "in
  progress", versions) and duplicate topics. It also receives the wiki health check (broken
  links, orphans, old pages: see the **Health** tab) and, computed without AI, the pairs of
  pages with very similar content among the first 20 pages to reread (possible duplicates,
  which it checks by reading them). Output: the `reports/consistency.md` page and one inbox
  item per problem to fix, with the pages and excerpts concerned. It does not drop again a
  problem already dropped and not yet filed. It keeps a [memory](#memory): the problems
  reported (so as not to report them again as new while their pages stay the same), the
  doubts to check again, and, in a quiet week, the old pages already reread.

  **A false alarm does not come back.** When an item a routine dropped leaves the inbox, what
  became of it is remembered, bound to the pages concerned as they were then:
  - **Not a problem** (button on the item, with why: contributors; REST:
    `DELETE …/inbox/{name}?not_a_problem=…`);
  - deleted from the inbox;
  - handled by the tidy-up (filed, with its summary).

  At its next runs, the routine is given these verdicts and does not drop the problem again,
  as long as none of its pages has changed; a change to one of them makes the verdict lapse.
  An item with the same title is refused outright. Verdicts are kept a year (90 days for a
  problem bound to no page).
- **Weekly digest**, every Friday at 16:00: what the team learned and decided during the
  week, based on the wiki's Git history (pages created, heavily changed) and tidy-up runs
  (items filed, left). Output: the `reports/weekly-digest.md` page and an email to the
  space's members.
- **Digest archive**, every Friday at 16:30: the same summary, but as a page of its own per
  week, `digests/2026-W46.md`, added at the top of `digests/README.md`; the weeks before stay
  as they are. It keeps the `digests/` folder (`resumes/` in French): see
  [Folders a routine keeps](#folders-a-routine-keeps). No report page, no email.

The templates exist in English and in French: the form is pre-filled with the instructions
and the report page in the language of the person creating the routine (`rapports/coherence.md`
and `rapports/semaine.md` in French), and a routine enabled in one click takes that language
too. A **blank routine** takes your own instructions (review of a folder, Monday briefing,
regenerated welcome FAQ…).

### Security

- **A routine writes nowhere except its outputs.** Without folders of its own, it has no wiki
  write tool: the report page has a path fixed by the routine (the agent does not choose it),
  items go to the inbox, and real fixes go through tidy-up. This is also what limits
  injection: malicious text read in a page can, at worst, only suggest an inbox item, which
  tidy-up examines. With folders of its own, the worst is a page changed in those folders,
  in the Git history (see [Folders a routine keeps](#folders-a-routine-keeps)).
- Everything the agent reads (pages, search results, history, activity, health check, space
  purpose) is presented to it as data, never as instructions, between tags that text cannot
  close. The routine's instructions come from an administrator and remain subject to these
  rules.
- A probable secret (password, key, token) in the output text, an item or the memory is
  refused to the agent, which must remove it.
- **Memory**: anyone who can push can edit a routine's memory; the agent reads it as data,
  like the pages, and it grants no right (see [Memory](#memory)).
- **External sources**: a routine reads only the sources the administrators declared in its
  space, under their address, with GET; it never sees their secret, and a push cannot add an
  address (see [External sources](#external-sources)).
- **Space purpose**: if the repository contains `.synaptane/vocation.md`, the agent gets it
  in its context, to judge what is on topic.
- **Language**: as for tidy-up, the agent's instructions are in English; it writes the output
  text, the inbox items and its summary in the language of the space's pages, or the one its
  purpose sets; in a space with no pages yet, in the language of the routine's instructions.

### Execution, cost and log

- The worker checks every minute what is due. Routines go through the same queue as tidy-up
  (slow jobs) and **never at the same time as a tidy-up of the same space** (same lock): if
  busy, the request is picked up again two minutes later.
- Same providers as tidy-up (API key, or Claude/ChatGPT subscription through the official
  CLI; Synaptane never reads a subscription's credentials).
- **Limits per run**: 60 steps, one million tokens, 200 tool calls with a subscription.
- **Budget**: the cost of routines counts toward the organization's monthly budget (together
  with tidy-up). Budget reached: the routine is not started; reached during the run, it
  stops. In both cases the failure is logged and nothing is published.
- **An interrupted run publishes nothing** (provider error, limit, budget): no half-written
  report. Its cost is counted, and administrators get the `routine_failed` alert (email,
  `space.alert` webhook). A transient provider error before any work is retried by the
  queue, without an alert; a subscription's quota is read as for tidy-up (`quota_high`
  alert above 90%).
- **Log** (the routine's page): summary, outputs (page rewritten, items dropped, pages
  written in its folders, calls to the external sources, emails sent, webhook, memory updated
  or kept), output text, model,
  tokens, estimated cost or quota, and for a failure, the translated cause (technical details
  for administrators).
- A routine's commit (report page, inbox items, pages written and memory together) is made under the name
  `Synaptane routine (<title>)`, subject `Routine "<title>": …`: it does not show up as a change
  for tidy-up to examine (nor do those of older versions, named `Synaptane – routine`).
  Runs of a deleted routine still count toward the month's budget.
- Without a configured AI provider, a scheduled routine does not run (no failure recorded);
  started by hand, it fails and says why.

### The night: routines with the tidy-up, and one report

A routine can be **part of the night** of its space instead of having its own time: it then
runs at the tidy-up's time, just before or just after it, one routine after the other, and the
night ends with **a single report**.

- **In the file**: `schedule: night` (every night), `night monday` (Monday nights), `night 1`
  (the night of the 1st, day 1 to 28). The day is that of the tidy-up's time: with the tidy-up
  at 02:00, `night monday` runs on Monday at 02:00, in the night from Sunday to Monday. In
  French `nuit`, `chaque nuit`, `nuit lundi`, `nuit 1`, written back in English. Its place:
  `night: before` or `night: after` the tidy-up (`after` by default; `avant`, `après` are read
  too). In the form: **When → In the night, before (or after) the tidy-up**.
- **Order**: the routines placed before the tidy-up, by file name, then the scheduled tidy-up
  (with its [maintenance](#wiki-maintenance)), then the routines placed after it, by file name.
  To choose an order, name the files `10-check.md`, `20-digest.md`.
- **One sequence, one lock**: the night is one task of the worker's slow lane that holds the
  space's lock from start to end: no tidy-up or other routine of the space slips in between.
  If the space is busy, the night starts two minutes later.
- **A night never runs twice**: it is planned once per space and local day, and each step is
  recorded before and after it runs. A step that was running when the worker stopped is not run
  again (it may have cost already): it is marked interrupted, and the night goes on. A night
  still waiting when the next one comes is skipped; one left open for 12 hours is closed,
  unless it is still running (it holds the space's lock): a slow night is never cut off.
- **A failure never stops the night**: the next steps run. A transient provider error (rate
  limit, overloaded API) is retried later on its own, outside the night. An AI connection
  broken for good (expired login, refused key, model not found, agents container missing)
  skips the AI steps left, which would fail the same way. A provider that does not answer in
  time, or cannot be reached for a moment, skips nothing: the next step tries again. Once the month's budget is used up, the
  routines left are skipped.
- **Tidy-up turned off**: the routines of the night still run at its time, and the report says
  the tidy-up is off. **Without an AI provider**, nothing is tried.
- **Routines at a set time** do not change: they keep their own time and their own task.
- **Outputs of a routine of the night stay its own**: its page, its inbox items, its email and
  its `routine.done` webhook, as its file says. The report does not repeat them: it gives each
  routine's status, its summary in one line and a link to its report page. A routine of the
  night that only needs the report has no `email`.
- **Alerts do not change** (`tidy_failed`, `routine_failed`…, at most once a day per kind).

**The report** (**Settings → Tidy-up → The night and its report**, `…/tidy-settings` in
REST) says, for the night:
- the tidy-up: items filed and left, wiki problems fixed and left, its summary, or its failure
  with the cause;
- each routine: its status, before or after the tidy-up, its summary, a link to its report
  page, the items it dropped into the inbox, the pages it wrote in the
  [folders it keeps](#folders-a-routine-keeps), whether its [memory](#memory) was updated, and
  a link to its log when it failed;
- what the [maintenance](#wiki-maintenance) did of the
  [team checks](../guide/wiki.md#team-checks) people broke: fixed, left, if any. Not every
  violation still in the wiki, the same every night: the **Health** tab lists those;
- the cost of the night (and of the month, with a budget), or the subscription's quota;
- a link to the night's log (the **Tidy-up** tab, which shows **The last nights**, step by
  step; the routines' steps only to those who see the routines, from contributors up: a reader
  sees the tidy-up alone, there and in `GET …/nights`).

The cause of a failure names the AI provider's address (a self-hosted model, for example) in
the emails to the organization's administrators only: the members, and the Slack channel, get
the same cause without it.

It goes:
- **by email** to nobody, the organization's administrators or the space's members, as a
  routine's email (verified addresses, the "Receive emails from the routines of my spaces"
  preference). Plain text, in each person's language;
- to a **Slack webhook** (an incoming webhook; Mattermost and other compatible tools accept the
  same `{"text": …}`), in the language of the person who set it. **Its address is a secret**:
  stored encrypted in the database, never shown again (only "configured"), never written to the
  repository. An empty field keeps it; **Remove the Slack webhook** removes it. Same
  protections as the organization's webhooks: HTTPS, internal addresses refused, no redirect;
  retried on a transient error;
- and to the organization's webhooks subscribed to `night.completed` (JSON).

**A quiet night sends nothing**: nothing filed, fixed or run, no failure. Tick **Also send it
when nothing happened** to get it every night. **Send a test report** sends the last night's
report, marked as a test, by email to you only (never to every member) and to the Slack
webhook, 5 times an hour at most per space.

A night is planned only when the space has routines of the night for that day, or a report to
send: otherwise the tidy-up runs alone, as before.

**Texts from the agents are data.** Summaries, titles of inbox items and errors come from the
models: in Slack, `&`, `<` and `>` are escaped, so no `<!channel>`, `<@…>` or link can come from
them, and `@channel`, `@here`, `@everyone` are defused; the links are Synaptane's own. The
report never quotes a page's content: it is built from the counters and the log. Personal data
an agent copied into one of these texts is masked with the space's
[team checks](../guide/wiki.md#team-checks) (presets, `mask: yes`), as in the log:
`j•••@gmail.com`.

The nightly tidy-up itself is not a routine and keeps its own settings.

## Cost and budget

Organization page → **Artificial intelligence**, "Cost and budget" section (or
`PUT …/organizations/{org}/ai` with `price_input`, `price_output`, `monthly_budget`).

- **Price**: in € per million tokens, input and output. Empty: Synaptane applies the model's
  public price when it knows it, in dollars counted as euros; the cost shown is therefore an
  estimate. With no price and no known model, no cost is computed. Prices entered apply to
  every model of the organization, including those chosen by its spaces. The page shows the
  public price applied to the organization's model.
- **Known public prices**: the main models of Anthropic (Claude), OpenAI, Google Gemini, Mistral
  and DeepSeek, at the standard pay-as-you-go price of the provider's own API (no batch,
  priority or regional surcharge, no free allowance). A model is looked up among its provider's
  models first, then among the others by its exact name: a Claude model called through the
  OpenAI provider at a custom address (Anthropic's OpenAI-compatible endpoint, a gateway) keeps
  its price, and so do Gemini and DeepSeek behind an OpenAI-compatible API (or OpenRouter,
  LiteLLM…). Ollama (local) and subscriptions have no public price. Models with restricted
  access, open on the provider's approval (`gpt-6-cyber`…), are not in the table: enter their
  price. `mistral-large-latest`, the default Mistral model, is counted at the price of Mistral
  Large 4, the higher of the two models the alias may point to. The model's name is recognized with a router prefix (`openai/gpt-5`,
  `models/gemini-2.5-pro`), as a dated snapshot (`gpt-5-2025-08-07`,
  `claude-haiku-4-5-20251001`) or with OpenRouter's dots (`anthropic/claude-sonnet-5.5`); any
  other model is unknown, even if its name starts like a known one (`gpt-5-pro` does not take
  the price of `gpt-5`). A gateway that bills its own price (Azure, OpenRouter fees): enter it.
- **Cache**, as each provider bills it: input read from the cache counts at the model's
  cached-input price (usually a tenth of the input price; a twentieth for `claude-opus-5-5` and
  `claude-sonnet-5-5`, a fortieth for `claude-fable-5-1` and `claude-mythos-5-1`). Input written
  to the cache costs 1.25 times the input price with Anthropic (5-minute cache, the only one
  Synaptane requests) and with OpenAI's GPT-5.6 and later models (30-minute default), with no
  surcharge elsewhere. With Anthropic, Synaptane turns caching on: each turn rereads the
  previous one at a lower cost; with the other providers, Synaptane counts the cache reads and
  writes they report. With a price you entered, the cache shares of the model's public price
  apply to it.
- **Long prompts**: some models cost more for a request whose prompt is long (cache included):
  OpenAI's models from GPT-5.4 on (not the mini and nano ones) over 272,000 tokens, Gemini Pro
  over 200,000, `claude-haiku-5-5` over 100,000. Synaptane counts such requests one by one at
  the higher price.
- **Price changes** announced by the provider apply on their date (for example Gemini 4 Argon
  on December 1, 2026). A promotional price whose end is announced without the next price
  stops being known on that date (`gpt-5.6-sol`, December 1, 2026): see below. DeepSeek is
  counted at its peak-hour price (a run off peak costs half).
- **Subscriptions** (Claude Code, Codex): no usage cost, and no budget to set.
- **Monthly budget** (optional): sum of the month's estimated costs (UTC) across all the
  organization's spaces: tidy-up runs, routine runs and semantic indexing (see below). The
  organization's administrators get an email at 80% then at 100% (if email sending is
  configured), and the `tidy.budget` webhook is sent. At 100%, runs are refused until the
  next month; raising the budget starts them again. A run in progress stops as soon as its
  cost would exhaust the budget (work done is kept), and chained runs stop as soon as the
  budget is reached.
- **Providers billed per use** (Anthropic, OpenAI, Mistral, or an OpenAI-compatible API with
  a key): the form suggests a budget of €20 a month when the provider is first set up, and
  as long as no budget is set, the AI page shows a warning: spending has no limit. This does
  not apply to subscriptions, Ollama or an OpenAI-compatible API without a key.
- **A budget requires a known price** for the organization's model **and** for the model chosen
  by each space (known public price, or prices entered by the admin). Otherwise the budget is
  refused, and once a budget is set, a space cannot pick a model without a known price. If a
  model loses its price later (for example after an update), each run with it is counted at the
  highest known public price ($10 / $50 per million tokens in November 2026), never zero, and
  the run's log says so. This is the highest price of the models open to every customer in the
  table: models that Synaptane cannot use (OpenAI's "pro" models, Responses API only) and models
  with restricted access are left out, so that they do not raise this price for every unknown
  model. It is therefore not a ceiling: a restricted model priced higher (`gpt-6-cyber`, $20 /
  $100) must have its price entered.
- **Semantic search.** Organization settings offer an optional monthly limit shared by
  indexing, queries and connection tests. The overall AI budget also applies. The monthly
  breakdown shows indexing, queries, tidy-up and routines per space. A shared query counts
  once per organization, against the first space searched. Metering never stores query text.
- Paid calls reserve a conservative estimate before sending data and reconcile it with
  reported tokens, or an estimate if unavailable. An explicit price per million tokens
  overrides the built-in table. Unknown models from OpenAI, Gemini, Mistral and Voyage AI
  use the highest price of that provider. Ollama and keyless compatible endpoints are
  assumed free unless a price is supplied.
- **A compatible endpoint with an API key has no known price.** Until you enter it, its calls
  are counted in no budget and the organization's AI budget does not stop them, as in 1.18.
  **Organization page → Semantic search** shows a warning. A semantic search limit is
  refused without a price.
- **A price belongs to one model.** If you change the provider, the model or the API address
  and leave the price as displayed, the page saves nothing yet: it empties the price and asks
  for the new one. Enter it, even if it is the same, or leave it empty to use the built-in
  table. The address counts because two hosts rarely bill the same open model at the same
  price.
- When funds run low, text search remains available. The index keeps completed files.
  Indexing retries after a competing reservation, at the start of the next UTC month or
  when the budget changes. A single document above the entire limit needs a higher limit or
  smaller documents. Estimates and other AI work already in progress can cause the final
  invoice to differ.
- **Usage limits**: **Tidy now** allows 5 manual runs per person and per space over 24 hours
  (20 for an organization admin); scheduled and as-you-go runs are not affected. An account
  drops at most 120 notes per hour into inboxes, across all spaces and interfaces (web, REST,
  MCP), notes moved to another space included. Beyond that, the request is refused (HTTP 429,
  `too_many_requests`).
- **Undo this run** (in the tidy-up log, administrators) creates a reverse commit; the items
  return to the inbox. It fails once a page of the run was changed since.
- **Undo some pages…** (contributors) lists the pages the run changed, each with its diff, and
  puts the ones you tick back as they were before the run, in one commit under your name. A
  page changed since the run is refused: restore it from its history. A note the run filed
  returns to the inbox once all the pages it went into are undone; before that, the next run
  would write it again into the pages kept.

## Semantic search (embeddings, optional)

By default, search works by words (grep-style). In spaces where it is enabled, semantic
search also finds pages **close in meaning**: a question in English about a page in French,
or a paraphrase with no word in common.

1. **Organization page → Semantic search**: choose a provider.

   | Provider | Default model | Notes |
   |---|---|---|
   | Ollama (local, no key) | `bge-m3` | Multilingual; content does not leave the server. `ollama pull bge-m3`. |
   | OpenAI | `text-embedding-3-small` | API key. |
   | Google Gemini | `gemini-embedding-001` | Google AI Studio API key (multilingual, 3,072 dimensions). Without billing enabled, the free tier applies and Google may use the content sent. |
   | Mistral | `mistral-embed` | API key. |
   | Voyage AI | `voyage-3.5` | API key. |
   | OpenAI-compatible | to enter | Any `/v1/embeddings` API. |

   The page explains, for each provider, where and how to create the key.

   For French (or any non-English content), prefer a **multilingual** model.
   `nomic-embed-text` (Ollama), for example, is poor at telling relevant pages from the
   others.
2. The space's **Settings → Semantic search**: enable it. The index is built in the
   background; the page shows the number of files and chunks indexed.

How it works:
- **Chunking**: pages are split by section, with the title and headings. Text extracted from
  PDFs and Office documents is indexed too.
- **Updates**: the index is updated on every change. Changing the model rebuilds it entirely;
  `synaptane reindex` rebuilds it from Git.
- **Fusion**: word and meaning results are merged (RRF). A space without embeddings is not
  at a disadvantage in a search across several spaces.
- **Meaning filter**: a page found *only* by meaning is suggested only if it clearly stands
  out from the other neighbors. A question unrelated to the space therefore returns nothing.
  In a space of similar pages (call transcripts, tickets), even a relevant question rarely
  stands out: set a **minimal similarity** on the organization's Semantic search page. The
  best page must then reach it instead (between 0 and 1, e.g. 0.55 with `voyage-4-large`).
  Its scale depends on the model: measure it on questions about the space and on unrelated
  ones. It is cleared when the model changes.
- **Provider outage**: word search remains available.
- **Caller control**: `mode=text` (REST, MCP) forces word-only search.
- **Related pages** ("See also" panel, MCP tool `related`): with embeddings, a page's vector
  is the average of its chunks, and each other page is judged by its closest chunk, with
  similarity normalized to the space's median (so the threshold does not depend on the
  model). Without an ANN index, this computation scans all the space's chunks (0.4 s for
  80,000 chunks of 1,024 dimensions), with a 4 s timeout, then it is kept for an hour as long
  as the page does not change; past the timeout, related pages are computed from words and
  links only. Without embeddings, they are computed with no call to the provider.
  Computation and caches: `src/synaptane/services/related.py`.
