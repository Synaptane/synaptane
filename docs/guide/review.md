[Français](review.fr.md)

# Review a version and resolve reports

A backup procedure says “02:00”. You review it on Monday morning. A teammate corrects the
time to “14:00” later that day. Synaptane keeps the review date, shows **Modified since
verification**, removes the ranking bonus and offers **Changes since verification**.

## Review a page

1. Open the page and compare any changes. Read the entire page if the reference text is
   unavailable.
2. Correct any errors. Use **Close report** on each issue you have addressed. Choose
   **Dismiss all reports** only after checking every reason.
3. Choose **Mark as verified** in the ⋮ menu. If someone edited the file while you read it,
   the action stops and shows the differences. Read the current version before trying again.
   **Save** changes the owner or review interval without verifying the content.

Verification leaves open reports in place. Correcting a schedule need not close a separate
report about a phone number. **Health** displays the median hours from creation to
resolution across the space's closed reports. Withdrawn and open reports are excluded.

## Who receives reports

The home page and `pages_to_review(mine=true)` put reports first, even before the review
date. They also list overdue pages and those marked modified or unknown, like the **Health**
tab. A page never to review (`review_every: never`, its own or the space's) is listed only
while a report is open. The page itself still shows **Modified since verification**.

The weekly email lists only pages past their review date or with an open report. A page that
was only modified, for instance by a link the nightly filing added, never triggers an email.

When there is no active owner with read access to the space, the reports go to active members
of groups explicitly assigned contributor access. If none are available, organization
administrators cover those reports. Email respects preferences, lists each page once per
recipient and omits the reasons.

## REST and MCP client changes

- Pass the `sha` returned by `GET …/files/{path}` in `POST …/verify/{path}` with
  `{"base_sha":"<sha read>"}`. A changed file yields 409.
- MCP supplies the file `sha` in `read` and `pages_to_review`. After user confirmation,
  pass it as `base_sha` to `verify_page`. Reread the file after any conflict. Both tools also
  give the id of each open report: `verify_page` with this `report_id` (or `all`) closes it,
  once the user confirms, and does not verify the page.
- **Clients written for 1.18** keep working throughout 1.x. Without `base_sha`, Synaptane
  verifies the current version and closes the page's open reports, as before. The answer
  says so: `X-Deprecated` header in REST, `Warning:` line in MCP. Version 2.0 will require
  `base_sha`. Tracking-only updates such as `{"verify":false,"owner":"ada"}` never need it.
- REST `freshness.state` and MCP `verification_state` in `search` and `fetch` distinguish
  `verified`, `stale`, `never`, `modified` and `unknown`. Only `verified` earns the bonus.
  The separate `stale` flag remains true for overdue pages even if their text changed.
- `GET …/reports/{path}` lists each report's `id`. Contributors can use
  `DELETE …/reports/{path}?report_id=<id>` or `?all=true`. With no parameter, readers
  withdraw their own report.

## The reference in Git

Synaptane stores the SHA-256 digest of UTF-8 content with CRLF normalized to LF in
`verified_sha256`. It excludes the tracking fields `owner`, `verified`, `review_every`,
`reconfirmed` and `verified_sha256` and removes the header if empty. Indentation, title
and other metadata matter. Anyone with direct repository write access can edit these fields.

For a legacy date without a digest, Synaptane examines up to 50 Git changes for a date
transition with unchanged content. Missing evidence yields **Reviewed version unknown**
and no ranking bonus. This check is read-only, and its result is kept in the data folder
until the page or the history changes. The next verification records a digest.
Web comparisons also cover up to 50 changes and files up to 2 MiB.
