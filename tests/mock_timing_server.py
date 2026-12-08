"""Strict standard-library mock of the FPVOOE timing API v1.

The mock binds ``127.0.0.1:0`` through ``ThreadingHTTPServer`` so tests never
share a port.  It validates the ack and evidence bodies as strictly as the
public contract, keeps a per-idempotency-key replay registry, and records every
request for assertions and JSONL artefacts.  The bearer token is captured only
as a boolean presence marker; it is never stored in a request record.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, Final, List, Optional, Tuple
from urllib.parse import urlsplit

PROTOCOL_VERSION: Final = 1
NEXT_PATH: Final = "/api/timing/v1/assignments/next"
META_PATH: Final = "/api/timing/v1/meta"
MAX_LAP_TIME_MS: Final = 600_000
MAX_TOTAL_TIME_MS: Final = 1_799_970
MAX_SEATS: Final = 4
MIN_KEY_LENGTH: Final = 8
MAX_KEY_LENGTH: Final = 128

ACK_KEYS: Final = frozenset({"status", "reason", "externalHeatId", "seats"})
EVIDENCE_KEYS: Final = frozenset({
    "protocolVersion",
    "assignmentId",
    "lineupHash",
    "measuredAt",
    "unobservedSlots",
    "rows",
})
EVIDENCE_REQUIRED: Final = frozenset({"protocolVersion", "assignmentId", "lineupHash", "rows"})
ROW_KEYS: Final = frozenset({
    "slot",
    "pilotProfileId",
    "lapTimesMs",
    "totalTimeMs",
    "holeshotMs",
    "declaredPosition",
    "declaredStatus",
    "reason",
})
DECLARED_STATUSES: Final = frozenset({"finished", "dnf", "dns", "dsq"})
SELECTED_HEADERS: Final = ("content-type", "idempotency-key", "accept", "user-agent", "content-length")

_ACK_PATH = re.compile(r"^/api/timing/v1/assignments/(?P<assignment_id>[^/]+)/ack$")
_EVIDENCE_PATH = re.compile(r"^/api/timing/v1/assignments/(?P<assignment_id>[^/]+)/evidence$")
_RECEIPT_PATH = re.compile(r"^/api/timing/v1/assignments/(?P<assignment_id>[^/]+)$")
_HEX_64 = re.compile(r"[0-9a-fA-F]{64}")


class _MockHTTPServer(ThreadingHTTPServer):
    """Threaded server carrying its owning mock instance."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: Tuple[str, int], handler: type, mock: "MockTimingServer") -> None:
        super().__init__(address, handler)
        self.mock = mock


class _RequestHandler(BaseHTTPRequestHandler):
    """Translate one HTTP exchange into a call on the mock facade."""

    protocol_version = "HTTP/1.1"
    server_version = "MockTiming/1.0"

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def _dispatch(self, method: str) -> None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        body = self.rfile.read(length) if length > 0 else b""
        mock = getattr(self.server, "mock")
        try:
            status, payload = mock.handle(method, self.path, self.headers, body)
        except Exception:  # BROAD_EXCEPT_OK: a mock must answer, never drop the connection
            status, payload = 500, {"code": "MOCK_FAILURE", "status": 500}
        self._respond(status, payload)

    def _respond(self, status: int, payload: Optional[dict]) -> None:
        raw = (
            b""
            if payload is None
            else json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        )
        self.send_response(status)
        if status != 204:
            if payload is not None:
                self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        if raw:
            self.wfile.write(raw)

    def log_message(self, format: str, *args: object) -> None:
        """Silence the default stderr access log."""


class MockTimingServer:
    """In-process FPVOOE timing API v1 server for end-to-end tests."""

    def __init__(self, token: Optional[str] = None) -> None:
        self.token = token or "tmg_" + secrets.token_hex(20)
        self.assignments: Dict[str, dict] = {}
        self.requests: List[dict] = []
        self._current_assignment_id: Optional[str] = None
        self._idempotent: Dict[str, dict] = {}
        self._candidates: Dict[str, dict] = {}
        self._fail_next_evidence: Optional[Tuple[int, str]] = None
        self._fail_next_ack: Optional[Tuple[int, str]] = None
        self._lock = threading.Lock()
        self._httpd = _MockHTTPServer(("127.0.0.1", 0), _RequestHandler, self)
        host, port = self._httpd.server_address[:2]
        self.base_url = "http://%s:%s" % (host, port)
        self._thread: Optional[threading.Thread] = None

    def __enter__(self) -> "MockTimingServer":
        return self.start()

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.stop()

    def start(self) -> "MockTimingServer":
        """Start serving in a daemon thread; the socket is already bound."""
        if self._thread is not None:
            return self
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, name="mock-timing-server", daemon=True
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        """Stop the server and join its thread; safe to call twice."""
        thread = self._thread
        if thread is None:
            return
        self._httpd.shutdown()
        self._httpd.server_close()
        thread.join(timeout=5)
        self._thread = None

    def push_assignment(self, assignment: dict) -> dict:
        """Make one assignment the current ``/next`` response."""
        assignment_id = assignment["assignmentId"]
        with self._lock:
            self.assignments[assignment_id] = assignment
            self._current_assignment_id = assignment_id
        return assignment

    def clear_assignment(self) -> None:
        """Answer ``/next`` with 204 until the next assignment is pushed."""
        with self._lock:
            self._current_assignment_id = None

    def fail_next_evidence(self, status: int, code: str) -> None:
        """Make exactly the next evidence POST answer ``status``/``code``."""
        with self._lock:
            self._fail_next_evidence = (int(status), str(code))

    def fail_next_ack(self, status: int, code: str) -> None:
        """Make exactly the next ack POST answer ``status``/``code``."""
        with self._lock:
            self._fail_next_ack = (int(status), str(code))

    def write_requests_jsonl(self, path: Path) -> Path:
        """Write one JSON object per request without duplicating raw bytes."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as handle:
            for request in list(self.requests):
                record = {
                    "method": request["method"],
                    "path": request["path"],
                    "headers": request["headers"],
                    "timestamp": request["timestamp"],
                    "body_json": request["body_json"],
                    "body_sha256": hashlib.sha256(request["body_bytes"]).hexdigest(),
                    "response_status": request["response_status"],
                    "response_json": request["response_json"],
                }
                handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
        return path

    def handle(self, method: str, raw_path: str, headers: object, body: bytes) -> Tuple[int, Optional[dict]]:
        """Route one request, record it, and return ``(status, payload)``."""
        path = urlsplit(raw_path).path
        status, payload = self._route(method, path, headers, body)
        record = self._record(method, path, headers, body, status, payload)
        with self._lock:
            self.requests.append(record)
        return status, payload

    def _route(self, method: str, path: str, headers: object, body: bytes) -> Tuple[int, Optional[dict]]:
        if method == "GET" and path == NEXT_PATH:
            with self._lock:
                assignment_id = self._current_assignment_id
                assignment = self.assignments.get(assignment_id) if assignment_id else None
            if assignment is None:
                return 204, None
            return 200, assignment
        if method == "GET" and path == META_PATH:
            return 200, self._meta()
        match = _EVIDENCE_PATH.match(path)
        if match is not None and method == "POST":
            return self._handle_evidence(match.group("assignment_id"), headers, body)
        match = _ACK_PATH.match(path)
        if match is not None and method == "POST":
            return self._handle_ack(match.group("assignment_id"), headers, body)
        match = _RECEIPT_PATH.match(path)
        if match is not None and method == "GET":
            return self._handle_receipt(match.group("assignment_id"))
        return 404, {"code": "NOT_FOUND", "status": 404, "message": "unknown endpoint"}

    def _meta(self) -> dict:
        return {
            "protocolVersion": PROTOCOL_VERSION,
            "features": ["assignments", "acknowledgements", "evidence", "receipts"],
            "limits": {
                "maxSeats": MAX_SEATS,
                "maxLapTimeMs": MAX_LAP_TIME_MS,
                "maxTotalTimeMs": MAX_TOTAL_TIME_MS,
                "idempotencyKeyLength": {"min": MIN_KEY_LENGTH, "max": MAX_KEY_LENGTH},
                "assignmentTtlSeconds": 120,
            },
            "provider": {"providerId": "mock-provider", "name": "FPVOOE mock timing provider"},
            "serverTime": _now_iso(),
        }

    def _authorized(self, headers: object) -> bool:
        value = headers.get("Authorization")
        return isinstance(value, str) and value.strip() == "Bearer " + self.token

    def _handle_ack(self, assignment_id: str, headers: object, body: bytes) -> Tuple[int, Optional[dict]]:
        with self._lock:
            failure = self._fail_next_ack
            self._fail_next_ack = None
        if failure is not None:
            status, code = failure
            return status, {"code": code, "status": status}
        if not self._authorized(headers):
            return 401, {"code": "UNAUTHENTICATED", "status": 401}
        with self._lock:
            assignment = self.assignments.get(assignment_id)
        if assignment is None:
            return 404, {"code": "NOT_FOUND", "status": 404}
        payload = _parse_json_object(body)
        if payload is None:
            return 400, {"code": "INVALID_JSON", "status": 400}
        error = _validate_ack(payload)
        if error is not None:
            return 400, {"code": "VALIDATION_FAILED", "status": 400, "message": error}
        return 200, {
            "protocolVersion": PROTOCOL_VERSION,
            "assignmentId": assignment_id,
            "status": payload["status"],
            "acknowledgedAt": _now_iso(),
        }

    def _handle_evidence(
        self, assignment_id: str, headers: object, body: bytes
    ) -> Tuple[int, Optional[dict]]:
        with self._lock:
            failure = self._fail_next_evidence
            self._fail_next_evidence = None
        if failure is not None:
            status, code = failure
            return status, {"code": code, "status": status}
        if not self._authorized(headers):
            return 401, {"code": "UNAUTHENTICATED", "status": 401}
        media_type = str(headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if media_type != "application/json":
            return 415, {"code": "UNSUPPORTED_MEDIA_TYPE", "status": 415}
        key = headers.get("Idempotency-Key")
        if not _valid_idempotency_key(key):
            return 400, {"code": "INVALID_IDEMPOTENCY_KEY", "status": 400}
        payload = _parse_json_object(body)
        if payload is None:
            return 400, {"code": "INVALID_JSON", "status": 400}
        with self._lock:
            stored = self._idempotent.get(str(key))
            if stored is not None:
                if stored["body"] == body:
                    return 202, stored["response"]
                return 409, {"code": "IDEMPOTENCY_MISMATCH", "status": 409}
            assignment = self.assignments.get(assignment_id)
            if assignment is None:
                return 404, {"code": "NOT_FOUND", "status": 404}
            if assignment_id in self._candidates:
                return 409, {"code": "EVIDENCE_ALREADY_EXISTS", "status": 409}
            error = _validate_evidence(payload, assignment_id, assignment)
            if error is not None:
                return 400, {"code": "VALIDATION_FAILED", "status": 400, "message": error}
            evidence_id = "ev-" + uuid.uuid4().hex
            response = {
                "protocolVersion": PROTOCOL_VERSION,
                "assignmentId": assignment_id,
                "evidenceId": evidence_id,
                "state": "candidate",
                "runId": assignment.get("runId"),
                "candidate": {
                    "entries": [],
                    "unmatchedRows": [],
                    "unresolved": [],
                    "reasons": [],
                    "needsDecision": False,
                },
            }
            self._idempotent[str(key)] = {"body": body, "response": response}
            self._candidates[assignment_id] = {"evidenceId": evidence_id, "response": response}
        return 202, response

    def _handle_receipt(self, assignment_id: str) -> Tuple[int, Optional[dict]]:
        with self._lock:
            assignment = self.assignments.get(assignment_id)
            candidate = self._candidates.get(assignment_id)
        if assignment is None:
            return 404, {"code": "NOT_FOUND", "status": 404}
        receipt = dict(assignment)
        receipt["state"] = "open"
        if candidate is None:
            receipt["review"] = None
        else:
            receipt["review"] = {
                "evidenceId": candidate["evidenceId"],
                "state": "candidate",
                "needsDecision": False,
                "reasons": [],
                "acceptedAt": None,
                "rejectionReason": None,
            }
        return 200, receipt

    def _record(
        self,
        method: str,
        path: str,
        headers: object,
        body: bytes,
        status: int,
        payload: Optional[dict],
    ) -> dict:
        selected: Dict[str, object] = {}
        for name in SELECTED_HEADERS:
            value = headers.get(name)
            if value is not None:
                selected[name] = value
        selected["authorization"] = headers.get("Authorization") is not None
        return {
            "method": method,
            "path": path,
            "headers": selected,
            "body_bytes": body,
            "body_json": _parse_json_value(body),
            "timestamp": _now_iso(),
            "response_status": status,
            "response_json": payload,
        }


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_json_object(body: bytes) -> Optional[dict]:
    value = _parse_json_value(body)
    return value if isinstance(value, dict) else None


def _parse_json_value(body: bytes) -> object:
    if not body:
        return None
    try:
        return json.loads(body.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError):
        return None


def _reject_constant(value: str) -> None:
    raise ValueError("non-finite number %r" % value)


def _valid_idempotency_key(key: object) -> bool:
    return (
        isinstance(key, str)
        and MIN_KEY_LENGTH <= len(key) <= MAX_KEY_LENGTH
        and all(0x20 <= ord(character) <= 0x7E for character in key)
    )


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_ack(payload: dict) -> Optional[str]:
    unknown = set(payload) - ACK_KEYS
    if unknown:
        return "unknown fields: %s" % sorted(unknown)
    status = payload.get("status")
    if status not in ("provisioned", "failed"):
        return "status must be provisioned or failed"
    if status == "failed":
        reason = payload.get("reason")
        if not isinstance(reason, str):
            return "failed ack requires a reason"
        if not 1 <= len(reason) <= 200:
            return "reason must be 1..200 characters"
        if not reason.strip():
            return "reason must not be blank"
        return None
    external = payload.get("externalHeatId")
    if not isinstance(external, str) or not 1 <= len(external) <= 120:
        return "externalHeatId must be 1..120 characters"
    seats = payload.get("seats")
    if not isinstance(seats, list):
        return "seats must be a list"
    if len(seats) > MAX_SEATS:
        return "seats must contain at most %s entries" % MAX_SEATS
    seen = set()
    for seat in seats:
        if not isinstance(seat, dict):
            return "seat must be an object"
        if set(seat) != {"slot", "externalSeatId"}:
            return "seat fields must be exactly slot and externalSeatId"
        slot = seat["slot"]
        if not _is_int(slot) or not 0 <= slot <= 3:
            return "seat slot must be an integer 0..3"
        if slot in seen:
            return "seat slots must be unique"
        seen.add(slot)
        external_seat = seat["externalSeatId"]
        if not isinstance(external_seat, str) or not 1 <= len(external_seat) <= 120:
            return "externalSeatId must be 1..120 characters"
    return None


def _validate_evidence(payload: dict, path_assignment_id: str, assignment: dict) -> Optional[str]:
    unknown = set(payload) - EVIDENCE_KEYS
    if unknown:
        return "unknown top-level fields: %s" % sorted(unknown)
    missing = EVIDENCE_REQUIRED - set(payload)
    if missing:
        return "missing top-level fields: %s" % sorted(missing)
    version = payload["protocolVersion"]
    if not _is_int(version) or version != PROTOCOL_VERSION:
        return "protocolVersion must be 1"
    if payload["assignmentId"] != path_assignment_id:
        return "assignmentId must equal the path assignment id"
    lineup_hash = payload["lineupHash"]
    if not isinstance(lineup_hash, str) or not lineup_hash:
        return "lineupHash must be non-empty text"
    if lineup_hash != assignment.get("lineupHash"):
        return "lineupHash must equal the current assignment lineupHash"
    if "measuredAt" in payload:
        measured_at = payload["measuredAt"]
        if (
            not isinstance(measured_at, str)
            or not measured_at.strip()
            or "\x00" in measured_at
            or len(measured_at) > 100
        ):
            return "measuredAt must be a non-empty timestamp"
    assignment_slots = _assignment_slots(assignment)
    if assignment_slots is None:
        return "assignment slots are malformed"
    slot_by_profile = _slot_by_profile(assignment)
    if slot_by_profile is None:
        return "assignment pilot profiles are malformed"
    laps_per_heat = _laps_per_heat(assignment)
    if laps_per_heat is None:
        return "assignment heat format is malformed"
    rows = payload["rows"]
    if not isinstance(rows, list) or not 0 <= len(rows) <= MAX_SEATS:
        return "rows must be a list of 0..%s objects" % MAX_SEATS
    covered: List[int] = []
    for index, row in enumerate(rows):
        error = _validate_row(row, assignment_slots, slot_by_profile, laps_per_heat)
        if error is not None:
            return "row %s: %s" % (index, error)
        slot = _row_slot(row, slot_by_profile)
        if slot in covered:
            return "row %s duplicates slot %s" % (index, slot)
        covered.append(slot)
    unobserved = payload.get("unobservedSlots", [])
    if unobserved is None or not isinstance(unobserved, list):
        return "unobservedSlots must be a list when present"
    for slot in unobserved:
        if not _is_int(slot) or slot not in assignment_slots:
            return "unobservedSlots entries must be assignment slot indices"
        if slot in covered:
            return "unobserved slot %s is already covered" % slot
        covered.append(slot)
    if sorted(covered) != sorted(assignment_slots):
        return "rows plus unobservedSlots must cover every assignment slot exactly once"
    return None


def _validate_row(
    row: object, assignment_slots: List[int], slot_by_profile: Dict[str, int], laps_per_heat: int
) -> Optional[str]:
    if not isinstance(row, dict):
        return "must be an object"
    unknown = set(row) - ROW_KEYS
    if unknown:
        return "unknown fields: %s" % sorted(unknown)
    has_slot = "slot" in row
    has_profile = "pilotProfileId" in row
    if has_slot == has_profile:
        return "exactly one of slot and pilotProfileId is required"
    if has_slot:
        slot = row["slot"]
        if not _is_int(slot) or not 0 <= slot <= 3:
            return "slot must be an integer 0..3"
        if slot not in assignment_slots:
            return "slot is not part of the assignment"
    else:
        profile = row["pilotProfileId"]
        if not isinstance(profile, str) or not profile.strip():
            return "pilotProfileId must be non-empty text"
        if profile not in slot_by_profile:
            return "pilotProfileId is not part of the assignment"
    if "lapTimesMs" in row:
        lap_times = row["lapTimesMs"]
        if not isinstance(lap_times, list):
            return "lapTimesMs must be a list"
        if len(lap_times) > laps_per_heat + 1:
            return "lapTimesMs has more than lapsPerHeat+1 entries"
        for value in lap_times:
            if not _is_int(value) or not 1 <= value <= MAX_LAP_TIME_MS:
                return "lapTimesMs entries must be integers 1..%s" % MAX_LAP_TIME_MS
    for name in ("totalTimeMs", "holeshotMs"):
        if name in row:
            value = row[name]
            if not _is_int(value) or not 1 <= value <= MAX_TOTAL_TIME_MS:
                return "%s must be an integer 1..%s" % (name, MAX_TOTAL_TIME_MS)
    if "declaredPosition" in row:
        position = row["declaredPosition"]
        if not _is_int(position) or not 1 <= position <= 60:
            return "declaredPosition must be an integer 1..60"
    declared_status = None
    if "declaredStatus" in row:
        declared_status = row["declaredStatus"]
        if declared_status not in DECLARED_STATUSES:
            return "declaredStatus must be finished, dnf, dns, or dsq"
    if "reason" in row:
        error = _validate_reason(row["reason"])
        if error is not None:
            return error
    if declared_status == "dsq" and "reason" not in row:
        return "dsq requires a reason"
    return None


def _validate_reason(value: object) -> Optional[str]:
    if not isinstance(value, str):
        return "reason must be text"
    if not 1 <= len(value) <= 200:
        return "reason must be 1..200 characters"
    if value != value.strip():
        return "reason must not have leading or trailing whitespace"
    if "\x00" in value:
        return "reason must not contain NUL"
    if "tmg_" in value:
        return "reason must not contain a timing token"
    if _HEX_64.search(value):
        return "reason must not contain a 64-hex value"
    return None


def _row_slot(row: dict, slot_by_profile: Dict[str, int]) -> int:
    if "slot" in row:
        return int(row["slot"])
    return slot_by_profile[row["pilotProfileId"]]


def _assignment_slots(assignment: dict) -> Optional[List[int]]:
    raw_slots = assignment.get("slots")
    if not isinstance(raw_slots, list) or not raw_slots:
        return None
    slots: List[int] = []
    for raw in raw_slots:
        if not isinstance(raw, dict):
            return None
        slot = raw.get("slot")
        if not _is_int(slot) or not 0 <= slot <= 3:
            return None
        slots.append(slot)
    if len(set(slots)) != len(slots):
        return None
    return slots


def _slot_by_profile(assignment: dict) -> Optional[Dict[str, int]]:
    mapping: Dict[str, int] = {}
    for raw in assignment.get("slots") or ():
        if not isinstance(raw, dict):
            return None
        profile = raw.get("pilotProfileId")
        slot = raw.get("slot")
        if not isinstance(profile, str) or not profile or not _is_int(slot):
            return None
        mapping[profile] = slot
    return mapping


def _laps_per_heat(assignment: dict) -> Optional[int]:
    try:
        value = assignment["heat"]["format"]["lapsPerHeat"]
    except (KeyError, TypeError):
        return None
    if not _is_int(value) or value <= 0:
        return None
    return value
