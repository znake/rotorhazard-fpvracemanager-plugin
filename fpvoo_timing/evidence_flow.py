"""Evidence collection from saved races and outbox delivery decisions."""

from __future__ import annotations

import logging
import time
from datetime import timezone
from typing import Callable, Final, Optional

from .evidence import EvidenceError, build_evidence_bytes, idempotency_key
from .observations import (
    RhLap,
    RhPilotRun,
    RhResultRow,
    is_first_lap_start,
    observations_from_race,
)
from .state import PendingEntry, StateError, StateStore
from .transport import TimingClient, TransportError

RETRY: Final = "retry"
DELIVER: Final = "deliver"
DROP: Final = "drop"
EVIDENCE_MIN_INTERVAL_S: Final = 7.0
BLOCKING_STATUSES: Final = (400, 413, 415, 422)
_LAPS_FAILURES: Final = (
    EvidenceError, StateError, RuntimeError, ValueError, TypeError, LookupError, AttributeError, OSError,
)


class EvidenceService:
    """Queue evidence for saved races and retry the durable outbox."""

    def __init__(
        self,
        rhapi: object,
        state: StateStore,
        logger: logging.Logger,
        clock: Callable[[], object],
        client_provider: Callable[[], Optional[TimingClient]],
        monotonic: Optional[Callable[[], float]] = None,
    ) -> None:
        self.rhapi = rhapi
        self.state = state
        self.logger = logger
        self.clock = clock
        self.client_provider = client_provider
        self.monotonic = monotonic or time.monotonic
        self._next_delivery_at = 0.0

    def on_laps_save(self, args: object) -> None:
        """Turn one saved RotorHazard race into a pending evidence upload."""
        try:
            self._queue_saved_race(args)
        except _LAPS_FAILURES as error:
            self.logger.warning("laps-save evidence skipped: %s", error)

    def deliver_pending(self) -> None:
        """Resend pending evidence bodies, at most one attempt per interval."""
        client = self.client_provider()
        if client is None:
            return
        for entry in self.state.pending_entries():
            now = self.monotonic()
            if now < self._next_delivery_at:
                return
            self._next_delivery_at = now + EVIDENCE_MIN_INTERVAL_S
            try:
                response = client.post(
                    entry.path, body_bytes=entry.body, idempotency_key=entry.idempotency_key
                )
            except TransportError as error:
                status = -1 if error.status is None else error.status
                if status == 429 and error.retry_after is not None:
                    self._next_delivery_at = now + max(error.retry_after, EVIDENCE_MIN_INTERVAL_S)
                if self._settle(entry, status, error.code):
                    continue
                return
            if response.status == 429 and response.retry_after is not None:
                self._next_delivery_at = now + max(response.retry_after, EVIDENCE_MIN_INTERVAL_S)
            code = _body_code(response.body)
            if 200 <= response.status < 300:
                self._confirm(entry, "delivered")
                continue
            if self._settle(entry, response.status, code):
                continue
            if response.status in (401, 403, 429) or response.status >= 500:
                return

    def _queue_saved_race(self, args: object) -> None:
        if not isinstance(args, dict):
            raise ValueError("laps-save payload must be a dict")
        race_id = args.get("race_id")
        if race_id is None:
            self.logger.warning("laps-save event without race_id; ignoring")
            return
        saved_race_id = int(race_id)
        race = self.rhapi.db.race_by_id(saved_race_id)
        if race is None:
            return
        mapping = self.state.mapping_for_heat(int(getattr(race, "heat_id")))
        if mapping is None or mapping.failed_reason is not None:
            return
        if saved_race_id in mapping.reported_saved_race_ids:
            return
        key = idempotency_key(mapping.assignment_id, saved_race_id)
        if any(entry.idempotency_key == key for entry in self.state.pending_entries()):
            return
        observations = observations_from_race(
            mapping.slots,
            self._pilot_runs(saved_race_id),
            self._result_rows(saved_race_id),
            self._first_lap_start(race),
            mapping.required_laps,
            self.logger,
        )
        measured_at = self._iso_now()
        body = build_evidence_bytes(mapping, observations, measured_at)
        entry = PendingEntry(
            assignment_id=mapping.assignment_id,
            path="/api/timing/v1/assignments/%s/evidence" % mapping.assignment_id,
            idempotency_key=key,
            body=body,
            created_at=measured_at,
        )
        self.state.add_pending(entry)
        self.logger.info("queued evidence assignment=%s heat=%s race=%s rows=%s",
                         mapping.assignment_id, mapping.heat_id, saved_race_id, len(observations))
        self.deliver_pending()

    def _settle(self, entry: PendingEntry, status: int, code: str) -> bool:
        if status in BLOCKING_STATUSES:
            reason = "HTTP_%s_%s" % (status, code) if code else "HTTP_%s" % status
            self.state.block_pending(entry.idempotency_key, reason)
            self.logger.error("evidence blocked assignment=%s status=%s code=%s",
                              entry.assignment_id, status, code)
            return True
        outcome = _outcome(status, code)
        if outcome == DELIVER:
            self._confirm(entry, "delivered")
            return True
        if outcome == DROP:
            self.logger.warning("POST %s dropped assignment=%s status=%s code=%s",
                                entry.path, entry.assignment_id, status, code)
            self.state.drop_pending(entry.idempotency_key)
            return True
        self.logger.warning("POST %s retry assignment=%s status=%s code=%s",
                            entry.path, entry.assignment_id, status, code)
        return False

    def _confirm(self, entry: PendingEntry, reason: str) -> None:
        saved_race_id = _saved_race_id(entry)
        if saved_race_id is not None:
            self.state.mark_reported(entry.assignment_id, saved_race_id)
        self.state.confirm_pending(entry.idempotency_key)
        self.logger.info("evidence %s assignment=%s race=%s path=%s",
                         reason, entry.assignment_id, saved_race_id, entry.path)

    def _pilot_runs(self, saved_race_id: int) -> list:
        runs = []
        for run in self.rhapi.db.pilotruns_by_race(saved_race_id) or ():
            pilot_id = getattr(run, "pilot_id", None)
            if pilot_id is None:
                continue
            run_id = int(getattr(run, "id"))
            laps = tuple(
                RhLap(int(round(float(getattr(lap, "lap_time")))),
                      int(round(float(getattr(lap, "lap_time_stamp")))),
                      bool(getattr(lap, "deleted", False)))
                for lap in self.rhapi.db.laps_by_pilotrun(run_id) or ()
            )
            runs.append(RhPilotRun(run_id, int(getattr(run, "node_index")),
                                   int(pilot_id), laps))
        return runs

    def _result_rows(self, saved_race_id: int) -> list:
        results = self.rhapi.db.race_results(saved_race_id) or {}
        rows = []
        for raw in results.get("by_race_time", []) or []:
            pilot_id = raw.get("pilot_id")
            if pilot_id is None:
                continue
            rows.append(RhResultRow(
                pilot_id=int(pilot_id),
                node=int(raw.get("node", 0) or 0),
                laps=int(raw.get("laps", 0) or 0),
                total_time_raw=int(raw.get("total_time_raw", 0) or 0),
                position=raw.get("position"),
            ))
        return rows

    def _first_lap_start(self, race: object) -> bool:
        format_id = getattr(race, "format_id", None)
        if format_id is None:
            return False
        try:
            race_format = self.rhapi.db.raceformat_by_id(int(format_id))
        except (TypeError, ValueError, LookupError):
            return False
        behavior = getattr(race_format, "start_behavior", None)
        return is_first_lap_start(behavior)

    def _iso_now(self) -> str:
        moment = self.clock()
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc).isoformat()


def _body_code(body: Optional[dict]) -> str:
    if body is None:
        return ""
    code = body.get("code")
    return code if isinstance(code, str) else ""


def _outcome(status: int, code: str) -> str:
    if 200 <= status < 300:
        return DELIVER
    if status < 0:
        return RETRY
    if status in (401, 403, 429) or status >= 500:
        return RETRY
    if status in (404, 410):
        return DROP
    if status == 409:
        return DELIVER if code == "EVIDENCE_ALREADY_EXISTS" else DROP
    if status in (408, 425):
        return RETRY
    if 400 <= status < 500:
        return DROP
    return RETRY


def _saved_race_id(entry: PendingEntry) -> Optional[int]:
    prefix = "fpvoo-%s-" % entry.assignment_id
    if not entry.idempotency_key.startswith(prefix):
        return None
    try:
        return int(entry.idempotency_key[len(prefix):])
    except ValueError:
        return None
