---
owner: Hugo Bernard
verified: 2026-10-01
review_every: 1y
verified_sha256: 09768d48a9d46d25188a2280bcbd4a55c52f0b559c5f550ce203573aa796f268
---
# Backups

- **Virtual machines:** vzdump every night at 2 a.m., kept for 14 days.
- **PostgreSQL databases:** pg_dump every 6 hours, copied off-site to our backup provider.
- **File shares:** NAS snapshots every hour, kept for 7 days.
- **Restoring:** see the [restore procedure](../procedures/restore.md).

A restore drill takes place every quarter; the last one is logged in the
[restore procedure](../procedures/restore.md).
