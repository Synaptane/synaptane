English | [Français](inbox-changes.fr.md)

# Following and editing an inbox note

Keep the note's original link or the identifier returned by `inbox_add`, for example
`inbox:acme/infra/2026-12-22T09-00-00Z-note-meeting-a137.md`. It opens the note and later
its filing receipt in the same space. Every request checks that you can still read that
space, including for your own notes.

## Following a filing

- **In the inbox**, the link opens the note, its attachments and any explanation from the
  agent for leaving it aside.
- **Once filed**, the link opens a receipt with the commit, pages and destination of each
  attachment. The identifier distinguishes notes with identical titles.
- **After a partial undo**, the receipt shows which pages have been restored. Once all
  destinations changed by the run have been restored, the note and its files return to the
  inbox. When undoing a file would remove it from the wiki, select all the pages listed in
  the message together to keep it accessible.
- **Older runs** did not log note identifiers. If several notes have the same title, check
  the original commit. To undo, select all their pages together or exclude them all.

Receipts rely on the space's Git history and tidy-up journal. Deleting a note by hand or
moving it to another space does not create a filing receipt.

### Attachments

Before closing a note the tidy-up checks that each file is in the wiki, including after
merging simultaneous edits. A missing attachment keeps the whole note in the inbox and the
reason names the missing file. The next run knows where the other files went, even if
someone completed or replaced them since. It also reuses identical copies already present
under a different name. To retry immediately, choose **Tidy up now**.

The agent may leave out a file without any information, such as a signature image, or one
whose content is already in the wiki. It must give a reason. The receipt and the run's log
name the file and the reason. Git history keeps it, and undoing the run brings it back with
the note.

## Editing together

If another person saved a change after you opened the editor, you see both the current note
and your draft. If you edited separate passages or fields, you may also see a **Proposed
merge**. For example, you changed the room while a colleague changed the time. Review the
result and choose **Save the merged note** to confirm. Synaptane checks the current version
again before saving.

If the edits overlap or your original version is no longer among the last 20 revisions of
the note, combine the changes in your draft before saving. If the note has been filed in the
meantime, review the receipt and optionally drop your draft as a follow-up. Creating that new
note requires an explicit submission.

### MCP and REST API

- With MCP, call `fetch(id)` and pass `metadata.base_sha` to `inbox_update` with the same
  `id`. After filing, `fetch(id)` returns a receipt with `status`, `run`, `commit`,
  `destinations`, `attachments` and, if any, `discarded` in `metadata`. After an undo, the
  note returns with status `returned`.
- With REST, `GET /api/v1/organizations/{org}/spaces/{space}/inbox/{name}` and pass
  the returned `base_sha` field in the body of a `PATCH` to the same address.
- On conflict (HTTP 409 for REST), read the note again, compare both changes and send
  the combined text with the new revision.
- Clients written for 1.18 keep working throughout 1.x. Without `base_sha`, the last edit
  wins, even over one the client has not read. The answer says so (`X-Deprecated` header
  in REST, `Warning:` line in MCP). Version 2.0 will require `base_sha`.
