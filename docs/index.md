English | [Français](index.fr.md)

# Synaptane documentation

Synaptane is a team second brain stored in Git: spaces of Markdown pages and files (PDF,
Office documents, images…) backed by Git repositories, used from your AI assistant over MCP,
and tidied every night by an AI agent. Start with [Concepts](concepts.md) for the vocabulary
and the big picture.

## Users

- [Connect your AI assistant (MCP)](guide/mcp.md): Claude, ChatGPT, Claude Code; the tools,
  prompts and the inbox.
- [Read, write and search the wiki](guide/wiki.md): reading, editing, verifying pages, wiki
  health, search.

- [Track and edit an inbox note and its attachments](guide/inbox-changes.md)
- [Verify a revision and resolve reports](guide/review.md)
- [Scope a search and cite PDF pages](guide/retrieval.md)
- [Ask the team for documentation](guide/questions.md)

## Administrators

- [Install and run Synaptane](admin/installation.md): Docker Compose or from source,
  upgrades, rollback.
- [Configuration](admin/configuration.md): options and variables, email and invitations,
  search index, alerts, monitoring, audit log, roles.
- [First steps](admin/first-steps.md): organizations, spaces and members, then the demo data
  to try Synaptane.
- [Git repositories](admin/git.md): link a space to its repository, sync, conflicts.
- [AI and tidy-up](admin/ai.md): providers and subscriptions, nightly tidy-up, purpose and
  rules, routines, cost and budget, search by meaning.
- [Single sign-on (SSO)](admin/sso.md): GitLab, GitHub, Google, OIDC.
- [Capture by email](admin/email-capture.md): a mailbox read by the worker, emails turned
  into inbox notes, sender authentication (DMARC, DKIM).
- [Webhooks](admin/webhooks.md): outgoing events, format, delivery.
- [Backup and restore](admin/backup.md): local backup, encrypted offsite copies, restore
  drills.
- [Server scripts](../deploy/host/README.md): upgrade, nightly backup and nginx scripts for a
  Compose host.

## Reference

- [Concepts](concepts.md): vision, vocabulary, roles, inbox, tidy-up, purpose, routines,
  design decisions.
- [Repository format](reference/repository-format.md): `content/`, `.synaptane/`, front
  matter, inbox notes.
- [REST API](reference/api.md): every endpoint of `/api/v1`.
- [Command line](reference/cli.md): the `synaptane` command.

## Development

- [Development guide](dev/development.md): set up, run the app locally, tests, code
  layout.
- [Evaluation bench](dev/eval.md): measure the tidy-up and search before changing a prompt,
  a model or the ranking.
- [Contributing](../CONTRIBUTING.md), [changelog](../CHANGELOG.md),
  [security policy](../SECURITY.md).
