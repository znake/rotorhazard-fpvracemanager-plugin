# noqa: SIZE_OK — poll loop, assignment lifecycle and ack rules are one orchestration unit.
"""RotorHazard-independent bridge loop for FPVOOE timing assignments.

The plugin polls the public timing API and provisions RotorHazard heats; the
evidence outbox lives in :mod:`fpvoo_timing.evidence_flow`.
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Final, Optional

from .evidence import Assignment, EvidenceError, parse_assignment
from .evidence_flow import EvidenceService
from .provisioner import ProvisionError, ProvisionedHeat, Provisioner, heat_name_for
from .state import MappingRecord, MappingSlot, StateError, StateStore
from .transport import TimingClient, TransportError

CONFIG_SECTION: Final = "FPVOOE"
NEXT_ASSIGNMENT_PATH: Final = "/api/timing/v1/assignments/next"
DEFAULT_POLL_INTERVAL_S: Final = 3
MIN_POLL_INTERVAL_S: Final = 1
MAX_POLL_INTERVAL_S: Final = 60
MAX_REASON_LENGTH: Final = 200


@dataclass(frozen=True)
class _Settings:
    base_url: str
    token: str
    enabled: bool
    poll_interval_s: int


class Plugin:
    """The FPVOOE timing bridge; all RotorHazard access goes through ``rhapi``."""

    def __init__(
        self,
        rhapi: object,
        *,
        assign_method: object,
        heat_advance_none: object,
        state_path: Path,
        logger: Optional[logging.Logger] = None,
        clock: Optional[object] = None,
        monotonic: Optional[object] = None,
    ) -> None:
        self.rhapi = rhapi
        self.assign_method = assign_method
        self.heat_advance_none = heat_advance_none
        self.logger = logger or logging.getLogger("fpvoo_timing")
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.provisioner = Provisioner(rhapi, assign_method, heat_advance_none, self.logger)
        self.state = None
        self.evidence = None
        try:
            self.state = StateStore(Path(state_path))
        except StateError as error:
            self.logger.error("state file unusable code=%s; bridge disabled until fixed", error.code)
        if self.state is not None:
            self.evidence = EvidenceService(
                rhapi, self.state, self.logger, self.clock, self._delivery_client,
                monotonic=monotonic,
            )
        self._stop_event = threading.Event()
        self._greenlet = None
        self._missing_config_logged = False

    def run_forever(self) -> None:
        """Poll until :meth:`stop` is called, surviving any single cycle failure."""
        if self.evidence is None:
            self.logger.error("FPVOOE bridge not started: state file unusable")
            return
        self.logger.info("FPVOOE bridge started")
        while not self._stop_event.is_set():
            try:
                self.poll_once()
                self.deliver_pending()
                interval = self._settings().poll_interval_s
            except Exception:  # noqa: BROAD_EXCEPT_OK
                self.logger.exception("FPVOOE bridge cycle failed")
                interval = DEFAULT_POLL_INTERVAL_S
            self._stop_event.wait(interval)
        self.logger.info("FPVOOE bridge stopped")

    def stop(self) -> None:
        """Ask the poll loop to exit after its current cycle."""
        self._stop_event.set()
        self.logger.info("FPVOOE bridge stop requested")

    def start(self) -> object:
        """Spawn the poll loop once and return its greenlet."""
        if self._greenlet is not None:
            return self._greenlet
        if self.evidence is None:
            self.logger.error("FPVOOE bridge not started: state file unusable")
            return None
        import gevent

        self._greenlet = gevent.spawn(self.run_forever)
        return self._greenlet

    def poll_once(self) -> None:
        """Fetch the next assignment once and provision it when it is new."""
        if self.state is None:
            return
        settings = self._settings()
        if not settings.enabled:
            self.logger.debug("FPVOOE bridge is disabled")
            return
        client = self._client(settings)
        if client is None:
            return
        try:
            response = client.get(NEXT_ASSIGNMENT_PATH)
        except TransportError as error:
            self._log_transport("GET", NEXT_ASSIGNMENT_PATH, error)
            return
        if response.status == 204 or response.body is None:
            return
        if response.status != 200:
            self.logger.warning("poll returned unexpected status %s", response.status)
            return
        try:
            assignment = parse_assignment(response.body)
        except EvidenceError as error:
            self.logger.warning("assignment rejected code=%s message=%s", error.code, error.message)
            return
        try:
            self._handle_assignment(client, assignment)
        except StateError as error:
            self.logger.warning("state update failed assignment=%s code=%s",
                                assignment.assignment_id, error.code)

    def deliver_pending(self) -> None:
        """Resend every pending evidence body with its frozen idempotency key."""
        if self.evidence is None:
            return
        self.evidence.deliver_pending()

    def on_laps_save(self, args: object) -> None:
        """Turn one saved RotorHazard race into a pending evidence upload."""
        if self.evidence is None:
            return
        self.evidence.on_laps_save(args)

    def _settings(self) -> _Settings:
        config = self.rhapi.config
        base_url = str(config.get(CONFIG_SECTION, "fpvoo_base_url") or "").strip().rstrip("/")
        token = str(config.get("SECRETS", "fpvoo_token") or "").strip()
        enabled = _truthy(config.get(CONFIG_SECTION, "fpvoo_enabled", as_int=True))
        interval = _poll_interval(config.get(CONFIG_SECTION, "fpvoo_poll_interval_s", as_int=True))
        return _Settings(base_url, token, enabled, interval)

    def _client(self, settings: _Settings) -> Optional[TimingClient]:
        if not settings.base_url or not settings.token:
            if not self._missing_config_logged:
                self.logger.warning("FPVOOE bridge needs a base URL and timing token")
                self._missing_config_logged = True
            return None
        self._missing_config_logged = False
        try:
            return TimingClient(settings.base_url, settings.token)
        except TransportError as error:
            self.logger.warning("FPVOOE base URL rejected code=%s", error.code)
            return None

    def _delivery_client(self) -> Optional[TimingClient]:
        settings = self._settings()
        if not settings.enabled:
            return None
        return self._client(settings)

    def _handle_assignment(self, client: TimingClient, assignment: Assignment) -> None:
        if self.state.get_mapping(assignment.assignment_id) is not None:
            self.logger.debug("assignment %s already handled", assignment.assignment_id)
            return
        try:
            provisioned = self.provisioner.provision(assignment)
        except ProvisionError as error:
            self.logger.warning("provisioning failed assignment=%s code=%s message=%s",
                                assignment.assignment_id, error.code, error.message)
            if self._ack_failed(client, assignment.assignment_id, error):
                self._record_failure(assignment, error)
            return
        status = self._ack_provisioned(client, assignment.assignment_id, provisioned)
        if status is None:
            self.logger.warning("ack not delivered; assignment stays unbound")
            return
        if 200 <= status < 300:
            self._record_success(assignment, provisioned)
            return
        if status in (409, 410):
            self._record_failure(
                assignment,
                ProvisionError("ACK_REJECTED", "ack returned %s" % status),
            )
            return
        self.logger.warning("ack not delivered status=%s; retrying next poll", status)

    def _ack_provisioned(self, client: TimingClient, assignment_id: str,
                         provisioned: ProvisionedHeat) -> Optional[int]:
        body = {
            "status": "provisioned",
            "externalHeatId": str(provisioned.heat_id),
            "seats": [
                {"slot": seat.slot, "externalSeatId": seat.external_seat_id}
                for seat in provisioned.seats
            ],
        }
        path = _ack_path(assignment_id)
        try:
            response = client.post(path, body_bytes=_json_bytes(body))
        except TransportError as error:
            self._log_transport("POST", path, error)
            return error.status
        self.logger.info("ack assignment=%s heat=%s status=%s",
                         assignment_id, provisioned.heat_id, response.status)
        return response.status

    def _ack_failed(self, client: TimingClient, assignment_id: str, error: ProvisionError) -> bool:
        reason = ("%s: %s" % (error.code, error.message))[:MAX_REASON_LENGTH]
        body = {"status": "failed", "reason": reason}
        path = _ack_path(assignment_id)
        try:
            response = client.post(path, body_bytes=_json_bytes(body))
        except TransportError as transport_error:
            self._log_transport("POST", path, transport_error)
            return False
        self.logger.info("failed-ack assignment=%s status=%s", assignment_id, response.status)
        return 200 <= response.status < 300

    def _record_success(self, assignment: Assignment, provisioned: ProvisionedHeat) -> None:
        seats = {seat.slot: seat for seat in provisioned.seats}
        slots = tuple(
            MappingSlot(
                slot=slot.slot,
                pilot_profile_id=slot.pilot_profile_id,
                rh_pilot_id=seats[slot.slot].rh_pilot_id,
                node_index=slot.slot,
            )
            for slot in assignment.slots
        )
        record = MappingRecord(
            assignment_id=assignment.assignment_id,
            run_id=assignment.run_id,
            lineup_hash=assignment.lineup_hash,
            heat_id=provisioned.heat_id,
            heat_name=heat_name_for(assignment),
            slots=slots,
            required_laps=assignment.heat.laps_per_heat,
        )
        self.state.put_mapping(record)
        self.logger.info("mapped assignment=%s heat=%s slots=%s",
                         assignment.assignment_id, provisioned.heat_id, len(slots))

    def _record_failure(self, assignment: Assignment, error: ProvisionError) -> None:
        record = MappingRecord(
            assignment_id=assignment.assignment_id,
            run_id=assignment.run_id,
            lineup_hash=assignment.lineup_hash,
            heat_id=0,
            heat_name=heat_name_for(assignment),
            failed_reason=("%s: %s" % (error.code, error.message))[:MAX_REASON_LENGTH],
            required_laps=assignment.heat.laps_per_heat,
        )
        try:
            self.state.put_mapping(record)
        except StateError as state_error:
            self.logger.warning("failed assignment not recorded code=%s", state_error.code)

    def _log_transport(self, method: str, path: str, error: TransportError) -> None:
        self.logger.warning("%s %s failed status=%s code=%s",
                            method, path, error.status, error.code)


def _truthy(value: object) -> bool:
    if value is None:
        return True
    try:
        return bool(int(value))
    except (TypeError, ValueError):
        return bool(value)


def _poll_interval(value: object) -> int:
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        return DEFAULT_POLL_INTERVAL_S
    return max(MIN_POLL_INTERVAL_S, min(MAX_POLL_INTERVAL_S, seconds))


def _json_bytes(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _ack_path(assignment_id: str) -> str:
    return "/api/timing/v1/assignments/%s/ack" % assignment_id
