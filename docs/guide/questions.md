English | [Français](questions.fr.md)

# Ask the team for documentation

When a search returns no results, open **Ask the team**. First check any warnings about
incomplete PDFs or paused semantic search. Pick one space, rephrase your question in
300 characters or fewer and confirm. You can also use the space’s **Questions** tab.

Everyone who can read the space can read the question. Leave out confidential details.
Only explicit submission creates a request. Synaptane stores questions in the database
separately from inbox notes filed in Git.

Contributors see open requests on their home page. In **Questions**, link a Markdown
page from this space or create one and then link its path. A link appears on the
requester’s home page, where they can mark the answer as read. The tab counts requests
linked to pages still present in the local wiki revision.

- **Wrong page linked**: any contributor can choose **Correct the link**. The requester is
  told again.
- **Page deleted since**: the question is open again and waits for another page.
- **No page will answer it**: a contributor can choose **Decline this question** and give a
  reason. Everyone in the space can read it, and the requester sees it on their home page. A
  page can still be linked later.
- **Asked by mistake**: its author, or an administrator of the organization, can choose
  **Remove the question**. Its text and its link are deleted for good.

Each person can ask 10 questions per hour and have 10 open questions per space. The home page
shows the 5 latest open requests. The others are in the **Questions** tab of each space.

When someone else searches for “Who restores backups?” the linked page appears even
if its title is “On-call rota”. Matching ignores case and repeated spaces and respects
access, folder and date filters. Regular expressions skip this lookup.

## From an assistant

To publish from an assistant, ask it explicitly. The MCP tool `ask_team` requires
contributor rights and write access.

```json
{"space":"acme/infra","question":"Who restores backups?"}
```

`pages_to_review` lists the questions with their `id`, after the pages to review: for one
space, the 20 first, those waiting before the settled ones; for all spaces, the same as your
home page. Readers and read-only connections have it too. `ask_team` then settles one:

```json
{"space":"acme/infra","action":"answer","id":"<id>","path":"infra/on-call.md"}
{"space":"acme/infra","action":"decline","id":"<id>","reason":"Stopped in 2024."}
{"space":"acme/infra","action":"withdraw","id":"<id>"}
```

To correct a wrong link, add to `answer` the page linked now, as `replaces`: if someone else
corrected it in the meantime, their link is kept.

## From a script

The [REST API](../reference/api.md#questions-to-the-team) has the same actions, with the same
limits. Marking an answer as read stays on the website: it only clears your home page. As with
MCP, a reader asks and withdraws questions on the website only.
