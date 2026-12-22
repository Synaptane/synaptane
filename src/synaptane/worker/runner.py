"""`synaptane worker` process: runs the job queue and schedules the sync.

Six lanes, each with its share of the queue (LANES), so that no job waits behind another of
a different kind:
- fast (main thread, with maintenance): Git sync, resolution, subscription connection test,
  and any new kind of job;
- indexing: text extraction, OCR, embeddings;
- tidy-up: a pass with a subscription can last 45 minutes; it no longer delays the indexing
  of other spaces. Agent routines run there too (same cost, same slowness, and never at the
  same time as a tidy-up of the same space), and so does the night of a space (its routines
  and its tidy-up in order, `services.night`);
- webhooks: a slow or silent recipient no longer delays syncs (the night's Slack report goes
  there too);
- backup: the automatic backup of the night, whose off-site copy can last hours;
- email: the capture by email reads its mailbox every few minutes; a slow mail server no
  longer delays the other jobs.
Several workers can run: job claiming and the per-space lock prevent duplicates.
"""

import logging
import shutil
import signal
import tempfile
import threading
import time
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import FrameType
from uuid import UUID

from sqlalchemy import or_, select

from synaptane.ai import agents_client
from synaptane.config import Settings
from synaptane.core.errors import SynaptaneError
from synaptane.git.repo import GitError
from synaptane.mcp import oauth
from synaptane.services import (
    ai_settings,
    alerts,
    backup_schedule,
    changes,
    email_capture,
    freshness,
    git_expiry,
    git_sync,
    instance,
    jobs,
    night,
    routine_agent,
    routines,
    semantic,
    tidy,
    webhooks,
)
from synaptane.services.extraction import update_index
from synaptane.services.vocation import PENDING_SUFFIX
from synaptane.services.workspace import Workspace
from synaptane.storage.db import Database
from synaptane.storage.models import Job, Space

log = logging.getLogger("synaptane.worker")
INDEX = "index"


HEARTBEAT_FILE = Path(tempfile.gettempdir()) / "synaptane-worker.alive"
# The healthcheck file (`compose.yaml`: stale after 3 minutes) is only touched if every lane
# gave a sign of life less than ALIVE seconds ago, by looping over the queue or through the
# heartbeat of the job it runs (a first clone of more than 3 minutes no longer makes the
# worker "unhealthy"). A lane stuck outside a job does.
ALIVE = 150.0
TOUCH_EVERY = 30.0

# Dedicated lanes, each for one kind of job; all the others go through the fast lane.
LANES: dict[str, frozenset[str]] = {
    "index": frozenset({INDEX}),
    "tidy": frozenset({tidy.TIDY, routines.ROUTINE, night.NIGHT}),
    "webhook": frozenset({webhooks.WEBHOOK, night.SLACK}),
    "backup": frozenset({backup_schedule.BACKUP}),
    "email": frozenset({email_capture.EMAIL}),
}
DEDICATED: frozenset[str] = frozenset().union(*LANES.values())
# Wait for the dedicated lanes on shutdown, below Compose's `stop_grace_period` (60 s): beyond
# that, their jobs are returned to the queue and will resume on restart.
STOP_GRACE = 45.0


class Worker:
    def __init__(self, settings: Settings, database: Database, ctx: Workspace) -> None:
        self.settings = settings
        self.database = database
        self.ctx = ctx
        self.stopping = False
        # -inf, not 0: the monotonic clock starts near the machine's boot, so a worker started
        # less than an hour after it would otherwise skip its first hourly checks.
        self._last_maintenance = float("-inf")
        self._last_backlog_check = float("-inf")
        self._agents_due = float("-inf")  # next report of the agents container's state
        self._current: dict[str, tuple[UUID, int]] = {}  # lane → (current job, attempt)
        self._pulses: dict[str, float] = {}  # lane → last sign of life (monotonic clock)
        self._touched = 0.0
        self.handlers: dict[str, Callable[[Job], None]] = {
            git_sync.SYNC: self._sync,
            git_sync.RESOLVE: self._resolve,
            INDEX: self._index,
            tidy.TIDY: self._tidy,
            routines.ROUTINE: self._routine,
            night.NIGHT: self._night,
            webhooks.WEBHOOK: self._webhook,
            night.SLACK: self._night_slack,
            ai_settings.AI_TEST: self._ai_test,
            backup_schedule.BACKUP: self._backup,
            email_capture.EMAIL: self._email,
        }

    # --- Jobs ---------------------------------------------------------------------------------

    def _sync(self, job: Job) -> None:
        assert job.space_id is not None
        git_sync.run_sync(self.database, self.ctx, job.space_id)
        with self.database.session() as session:
            jobs.enqueue(session, INDEX, job.space_id)

    def _webhook(self, job: Job) -> None:
        webhooks.deliver(
            self.database,
            self.ctx.box,
            job.payload,
            allow_private=self.settings.allow_private_webhooks,
            public_url=self.settings.public_url,
        )

    def _ai_test(self, job: Job) -> None:
        """Connection test of a subscription, requested from the AI page: the CLI and its
        login only exist in the worker. Bounded (`SUBSCRIPTION_TEST_TIMEOUT`), it goes
        through the fast lane."""
        ai_settings.run_test(self.database, self.ctx.box, UUID(str(job.payload["org_id"])))

    def _backup(self, job: Job) -> None:
        """Automatic backup of the night, or "Back up now" from the health page."""
        backup_schedule.run(
            self.settings,
            self.database,
            self.ctx.box,
            trigger=str(job.payload.get("trigger", backup_schedule.SCHEDULE)),
            public_url=self.settings.public_url,
        )

    def _email(self, _job: Job) -> None:
        """Capture by email: reads the mailbox once (`email_capture.poll`)."""
        summary = email_capture.poll(
            self.database, self.ctx, allow_plain=self.settings.allow_insecure_imap
        )
        if summary.accepted or summary.refused:
            log.info(
                "Capture by email: %d accepted, %d refused, %d deferred.",
                summary.accepted,
                summary.refused,
                summary.deferred,
            )

    def _tidy(self, job: Job) -> None:
        """Inbox tidy-up by the AI agent (scheduled or requested)."""
        assert job.space_id is not None
        by = job.payload.get("by")
        tidy.run(
            self.database,
            self.ctx,
            job.space_id,
            trigger=str(job.payload.get("trigger", "manual")),
            requested_by=UUID(str(by)) if by else None,
            chain=int(str(job.payload.get("chain", 0))),
            public_url=self.settings.public_url,
        )

    def _routine(self, job: Job) -> None:
        """Agent routines requested in the space (scheduled or "Run now")."""
        assert job.space_id is not None
        routine_agent.run_pending(
            self.database, self.ctx, job.space_id, public_url=self.settings.public_url
        )

    def _night(self, job: Job) -> None:
        """The night of a space: routines before the tidy-up, the tidy-up, routines after it,
        then one report."""
        assert job.space_id is not None
        night.run(self.database, self.ctx, job.space_id, public_url=self.settings.public_url)

    def _night_slack(self, job: Job) -> None:
        """The night's report posted to the space's Slack webhook."""
        night.deliver_slack(
            self.database,
            self.ctx.box,
            job.payload,
            allow_private=self.settings.allow_private_webhooks,
        )

    def _index(self, job: Job) -> None:
        """Extracts the text of the space's new PDFs, Office documents and images."""
        assert job.space_id is not None
        with self.database.session() as session:
            space = session.get(Space, job.space_id)
            if space is None:
                return
            try:
                repo = self.ctx.local_repository(space)
            except SynaptaneError:
                return  # not synced yet: the sync will restart the indexing
        try:  # before the extraction, which can be long
            freshness.warm_references(self.ctx, job.space_id, repo)
        except Exception:  # noqa: BLE001 — computed ahead only: the indexing goes on without it
            log.warning("Reviewed versions of %s not computed", job.space_id, exc_info=True)
        extracted, removed = update_index(self.ctx, job.space_id, repo)
        if extracted or removed:
            log.info("Index %s: %d extracted, %d removed.", job.space_id, extracted, removed)
        with self.database.session() as session:
            space = session.get(Space, job.space_id)
            config = semantic.config_for(session, self.ctx.box, space) if space else None
        if config is not None:
            embedded, dropped = semantic.index_space(
                self.database, self.ctx, job.space_id, repo, config
            )
            if embedded or dropped:
                log.info(
                    "Embeddings %s: %d file(s) embedded, %d removed.",
                    job.space_id,
                    embedded,
                    dropped,
                )

    def _resolve(self, job: Job) -> None:
        assert job.space_id is not None
        choices = job.payload.get("choices", {})
        assert isinstance(choices, dict)
        by = job.payload.get("by")
        git_sync.run_resolution(
            self.database, self.ctx, job.space_id, choices, UUID(str(by)) if by else None
        )
        with self.database.session() as session:
            jobs.enqueue(session, INDEX, job.space_id)

    def pulse(self, lane: str) -> None:
        """Sign of life of the lane `lane`. Touches the healthcheck file (at most every
        TOUCH_EVERY seconds) if every lane gave one recently."""
        now = time.monotonic()
        self._pulses[lane] = now
        if now - self._touched < TOUCH_EVERY:
            return
        if all(now - seen < ALIVE for seen in list(self._pulses.values())):
            self._touched = now
            HEARTBEAT_FILE.touch()
            instance.mark(self.settings, instance.WORKER_ALIVE)  # seen from the web server

    @contextmanager
    def _heartbeat(self, job_id: UUID) -> Iterator[None]:
        """Renews the job lease while it runs, and gives a sign of life for the lane that
        runs it: a long job is not a stuck worker."""
        done = threading.Event()
        lane = threading.current_thread().name

        def beat() -> None:
            while not done.wait(jobs.HEARTBEAT.total_seconds()):
                self.pulse(lane)
                try:
                    with self.database.session() as session:
                        jobs.renew(session, job_id)
                except Exception as error:  # noqa: BLE001 — database unavailable: retry
                    log.warning("Lease of job %s not renewed: %s", job_id, error)

        thread = threading.Thread(target=beat, daemon=True, name="synaptane-heartbeat")
        thread.start()
        try:
            yield
        finally:
            done.set()
            thread.join(timeout=5)

    def run_once(self, kinds: Collection[str] | None = None, exclude: Collection[str] = ()) -> bool:
        """Runs at most one job (among `kinds`, outside `exclude`). True if a job was
        processed."""
        with self.database.session() as session:
            job = jobs.claim(session, kinds, exclude)
            if job is None:
                return False
            session.expunge(job)
        handler = self.handlers.get(job.kind)
        started = time.monotonic()
        thread = threading.current_thread().name
        self._current[thread] = (job.id, job.attempts)
        try:
            if handler is None:
                raise RuntimeError(f"unknown job kind: {job.kind}")
            with self._heartbeat(job.id):
                handler(job)
        except Exception as error:  # noqa: BLE001 — a job must never kill the worker
            transient = bool(getattr(error, "transient", False))
            log.warning("Job %s (%s) failed: %s", job.kind, job.space_id, error)
            with self.database.session() as session:
                jobs.fail(session, job.id, str(error), retry=transient, attempt=job.attempts)
        else:
            with self.database.session() as session:
                jobs.complete(session, job.id, attempt=job.attempts)
            log.info(
                "Job %s (%s) done in %.1f s",
                job.kind,
                job.space_id or "instance",
                time.monotonic() - started,
            )
        finally:
            self._current.pop(thread, None)
        return True

    # --- Scheduling and maintenance -----------------------------------------------------------

    def schedule_polls(self) -> None:
        """Fallback sync of the spaces not synced for `poll_minutes`."""
        due = datetime.now(UTC) - timedelta(minutes=self.settings.poll_minutes)
        with self.database.session() as session:
            space_ids = session.scalars(
                select(Space.id).where(
                    Space.repo_url.is_not(None),
                    Space.sync_status != "conflict",
                    or_(Space.synced_at.is_(None), Space.synced_at < due),
                )
            ).all()
            for space_id in space_ids:
                jobs.enqueue(session, git_sync.SYNC, space_id)

    def remove_orphan_clones(self) -> None:
        """Deletes the local clones of deleted spaces, and their pending texts (purpose
        chosen at creation, see `vocation.pending_file`) after one hour: a space just
        created may not be committed to the database yet."""
        if not self.ctx.repos_dir.is_dir():
            return
        with self.database.session() as session:
            known = {str(i) for i in session.scalars(select(Space.id))}
        for path in self.ctx.repos_dir.iterdir():
            name = path.name.removesuffix(PENDING_SUFFIX)
            try:
                UUID(name)
            except ValueError:
                continue
            if name in known:
                continue
            if path.name.endswith(PENDING_SUFFIX):
                if time.time() - path.stat().st_mtime > 3600:
                    path.unlink(missing_ok=True)
            else:
                shutil.rmtree(path, ignore_errors=True)

    def advance_idle_watermarks(self) -> None:
        """Without an active tidy-up (disabled, or organization without AI), nobody moves the
        change watermark: the history read again at each inbox computation would grow
        endlessly. It moves here as soon as nothing is pending: pages seen, Synaptane
        commits, whitespace-only or blank-line-only changes."""
        with self.database.session() as session:
            spaces = list(session.scalars(select(Space).where(Space.change_watermark.is_not(None))))
            for space in spaces:
                if tidy.active(session, self.ctx.box, space):
                    continue  # the tidy-up handles it at each pass
                try:
                    changes.compact(session, self.ctx, space)
                except (SynaptaneError, GitError) as error:
                    log.warning("Watermark of %s not moved: %s", space.id, error)

    def report_agents(self) -> None:
        """Records where the subscription CLIs run, and the state of the agents container,
        for the web container (doctor, health page), which does not reach it: every 10
        minutes, every minute while it is unreachable or still checking its CLIs."""
        now = time.monotonic()
        if now < self._agents_due:
            return
        state = agents_client.refresh(self.settings.data_dir)
        settled = not state.container or (state.reachable and not state.contract_pending)
        wait = agents_client.REFRESH if settled else agents_client.RETRY
        self._agents_due = now + wait.total_seconds()

    def maintenance(self) -> None:
        now = time.monotonic()
        if now - self._last_maintenance < 60:
            return
        self._last_maintenance = now
        self.pulse(threading.current_thread().name)
        try:
            self.report_agents()
        except Exception:  # noqa: BLE001 — a missed report must not stop the worker
            log.warning("State of the agents container not recorded", exc_info=True)
        from synaptane.services import embedding_budget

        with self.database.session() as session:
            embedding_budget.resume(session)
        self.schedule_polls()
        # One clock for both: otherwise the tidy-up's time could pass between the two calls,
        # and the plain schedule would take the tidy-up of a night not planned yet (out of
        # its order, or without its report).
        at = datetime.now(UTC)
        night.schedule(self.database, at)  # first: it takes the tidy-up of the nights it plans
        tidy.schedule(self.database, at)
        tidy.close_orphans(self.database)
        night.close_orphans(self.database)
        routines.schedule(self.database)
        routine_agent.close_orphans(self.database)
        backup_schedule.schedule(self.database, self.settings)
        backup_schedule.check_abandoned(self.database, self.ctx.box, self.settings.public_url)
        email_capture.schedule(self.database)  # every `interval` minutes, if configured
        alerts.check_abandoned_jobs(self.database, self.ctx)  # attempts exhausted: notify
        if now - self._last_backlog_check > 3600:  # once an hour
            self._last_backlog_check = now
            # Each check on its own: a lasting error in one does not skip the others.
            hourly: tuple[tuple[str, Callable[[], object]], ...] = (
                ("Change watermarks not moved", self.advance_idle_watermarks),
                # Inbox backlog.
                (
                    "Inbox backlog not checked",
                    lambda: alerts.check_backlogs(self.database, self.ctx),
                ),
                # Pages to review: one grouped email per week to their owner.
                (
                    "Verification reminders not sent",
                    lambda: freshness.send_reminders(self.database, self.ctx),
                ),
                # Git tokens: 30, 7 and 1 day before their expiry, then on the day.
                ("Git token expiry not checked", lambda: git_expiry.check(self.database, self.ctx)),
            )
            for failure, check in hourly:
                try:
                    check()
                except Exception:  # noqa: BLE001 — a missed check must not stop the worker
                    log.warning(failure, exc_info=True)
        self.remove_orphan_clones()
        with self.database.session() as session:
            jobs.prune(session)
            oauth.purge_unused_clients(session)

    def run(self) -> None:
        def stop(signum: int, _frame: FrameType | None) -> None:
            log.info("Stop requested (signal %s): finishing the current job.", signum)
            self.stopping = True

        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        log.info("Worker started.")
        if backup_schedule.time_invalid(self.settings):
            log.warning(
                'SYNAPTANE_BACKUP_TIME "%s" is not a time (HH:MM, or off): the automatic '
                "backup runs at 04:00.",
                self.settings.backup_time,
            )
        # One thread per dedicated lane; all the other jobs (and maintenance) in the main
        # thread: a new kind of job is fast by default.
        lanes = [
            threading.Thread(
                target=self._loop, kwargs={"kinds": kinds}, name=f"synaptane-{lane}", daemon=True
            )
            for lane, kinds in LANES.items()
        ]
        for thread in lanes:
            thread.start()
        self._loop(exclude=DEDICATED, maintenance=True)
        deadline = time.monotonic() + STOP_GRACE
        for thread in lanes:
            thread.join(timeout=max(deadline - time.monotonic(), 0))
        if any(thread.is_alive() for thread in lanes):
            self._release_current()
        log.info("Worker stopped.")

    def _release_current(self) -> None:
        """Returns the jobs still running to the queue (the process is about to stop)."""
        for job_id, attempt in list(self._current.values()):
            log.info("Job %s returned to the queue: resumes on restart.", job_id)
            with self.database.session() as session:
                jobs.release(session, job_id, attempt)

    def _loop(
        self,
        kinds: Collection[str] | None = None,
        exclude: Collection[str] = (),
        maintenance: bool = False,
    ) -> None:
        lane = threading.current_thread().name
        while not self.stopping:
            self.pulse(lane)
            try:
                if maintenance:
                    self.maintenance()
                busy = self.run_once(kinds, exclude)
            except Exception:  # noqa: BLE001 — database unavailable, bug: the worker goes on
                log.exception("Error in the worker loop; retrying in 10 s.")

                time.sleep(10)
                continue
            if not busy:
                time.sleep(1)
