# noqa: SIZE_OK — atomic JSON store and its record codec are one persistence decision; splitting would leak the codec.
"""Durable mapping and outbox state for the FPVOOE bridge.

State is a single JSON file written atomically (temp file, flush, fsync,
``os.replace``).  The bearer token is never part of this model.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import threading
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final, Optional, Tuple

STATE_VERSION: Final = 1
DEFAULT_REQUIRED_LAPS: Final = 3


class StateError(Exception):
    """Raised when state cannot be read, validated, or written."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class MappingSlot:
    """One provisioned assignment slot bound to a RotorHazard seat."""

    slot: int
    pilot_profile_id: str
    rh_pilot_id: int
    node_index: int


@dataclass(frozen=True)
class MappingRecord:
    """A provisioned assignment and the races already reported for it."""

    assignment_id: str
    run_id: str
    lineup_hash: str
    heat_id: int
    heat_name: str
    slots: Tuple[MappingSlot, ...] = ()
    reported_saved_race_ids: Tuple[int, ...] = ()
    failed_reason: Optional[str] = None
    required_laps: int = DEFAULT_REQUIRED_LAPS


@dataclass(frozen=True)
class PendingEntry:
    """One evidence upload waiting for a retry, with its frozen body bytes."""

    assignment_id: str
    path: str
    idempotency_key: str
    body: bytes
    created_at: str
    blocked_reason: Optional[str] = None


class StateStore:
    """Load and atomically persist the bridge state file."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._mappings: dict = {}
        self._pending: dict = {}
        self.load()

    def load(self) -> None:
        """Read the state file; a missing file starts an empty state."""
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            self._mappings = {}
            self._pending = {}
            return
        except OSError as error:
            raise StateError("STATE_READ_FAILED", "state file cannot be read") from error
        if not text.strip():
            raise StateError("STATE_CORRUPT", "state file is empty")
        try:
            data = json.loads(text)
        except ValueError as error:
            raise StateError("STATE_CORRUPT", "state file is not valid JSON") from error
        if not isinstance(data, Mapping):
            raise StateError("STATE_CORRUPT", "state file must contain an object")
        version = data.get("version")
        if type(version) is not int or version != STATE_VERSION:
            raise StateError("STATE_UNSUPPORTED", "state version is unsupported")
        mappings = data.get("mappings", {})
        pending = data.get("pending", {})
        if not isinstance(mappings, Mapping) or not isinstance(pending, Mapping):
            raise StateError("STATE_CORRUPT", "state sections must be objects")
        self._mappings = {
            str(key): _mapping_from_dict(str(key), value) for key, value in mappings.items()
        }
        self._pending = {
            str(key): _pending_from_dict(str(key), value) for key, value in pending.items()
        }

    def save(self) -> None:
        """Write the whole state atomically so a crash never leaves a partial file."""
        with self._lock:
            self._write()

    def _write(self) -> None:
        payload = {
            "version": STATE_VERSION,
            "mappings": {key: _mapping_to_dict(value) for key, value in self._mappings.items()},
            "pending": {key: _pending_to_dict(value) for key, value in self._pending.items()},
        }
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temp_path = tempfile.mkstemp(
                prefix=self.path.name + ".", suffix=".tmp", dir=str(self.path.parent)
            )
        except OSError as error:
            raise StateError("STATE_WRITE_FAILED", "state file cannot be written") from error
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self.path)
        except OSError as error:
            raise StateError("STATE_WRITE_FAILED", "state file cannot be written") from error
        finally:
            with contextlib.suppress(OSError):
                os.unlink(temp_path)

    def get_mapping(self, assignment_id: str) -> Optional[MappingRecord]:
        """Return the mapping for an assignment, if one was provisioned."""
        with self._lock:
            return self._mappings.get(assignment_id)

    def put_mapping(self, record: MappingRecord) -> None:
        """Insert or replace one mapping and persist the state."""
        with self._lock:
            self._mappings[record.assignment_id] = record
            self.save()

    def mapping_for_heat(self, heat_id: int) -> Optional[MappingRecord]:
        """Return the most recently stored mapping for a RotorHazard heat."""
        if not isinstance(heat_id, int) or isinstance(heat_id, bool):
            return None
        with self._lock:
            for record in reversed(tuple(self._mappings.values())):
                if record.heat_id == heat_id:
                    return record
        return None

    def mark_reported(self, assignment_id: str, saved_race_id: int) -> bool:
        """Record a saved race as reported; return whether the record changed."""
        with self._lock:
            record = self._mappings.get(assignment_id)
            if record is None or saved_race_id in record.reported_saved_race_ids:
                return False
            updated = replace(
                record,
                reported_saved_race_ids=record.reported_saved_race_ids + (int(saved_race_id),),
            )
            self._mappings[assignment_id] = updated
            self.save()
            return True

    def add_pending(self, entry: PendingEntry) -> bool:
        """Queue one evidence entry; an existing key keeps its original bytes."""
        with self._lock:
            if entry.idempotency_key in self._pending:
                return False
            _pending_to_dict(entry)
            self._pending[entry.idempotency_key] = entry
            self.save()
            return True

    def pending_entries(self) -> Tuple[PendingEntry, ...]:
        """Return deliverable pending entries in insertion order."""
        with self._lock:
            return tuple(
                entry for entry in self._pending.values() if entry.blocked_reason is None
            )

    def block_pending(self, key: str, reason: str) -> bool:
        """Keep a rejected body for inspection and stop automatic retries."""
        with self._lock:
            entry = self._pending.get(key)
            if entry is None:
                return False
            self._pending[key] = replace(entry, blocked_reason=reason)
            self.save()
            return True

    def confirm_pending(self, key: str) -> bool:
        """Remove a delivered entry and persist the state."""
        return self._remove_pending(key)

    def drop_pending(self, key: str) -> bool:
        """Remove an entry the server will never accept and persist the state."""
        return self._remove_pending(key)

    def _remove_pending(self, key: str) -> bool:
        with self._lock:
            if key not in self._pending:
                return False
            del self._pending[key]
            self.save()
            return True


def _mapping_to_dict(record: MappingRecord) -> dict:
    payload = {
        "runId": record.run_id,
        "lineupHash": record.lineup_hash,
        "heatId": record.heat_id,
        "heatName": record.heat_name,
        "slots": [
            {
                "slot": slot.slot,
                "pilotProfileId": slot.pilot_profile_id,
                "rhPilotId": slot.rh_pilot_id,
                "nodeIndex": slot.node_index,
            }
            for slot in record.slots
        ],
        "reportedSavedRaceIds": list(record.reported_saved_race_ids),
        "requiredLaps": record.required_laps,
    }
    if record.failed_reason is not None:
        payload["failedReason"] = record.failed_reason
    return payload


def _mapping_from_dict(assignment_id: str, raw: object) -> MappingRecord:
    if not isinstance(raw, Mapping):
        raise StateError("STATE_CORRUPT", "mapping record must be an object")
    slots = raw.get("slots", [])
    reported = raw.get("reportedSavedRaceIds", [])
    if not isinstance(slots, list) or not isinstance(reported, list):
        raise StateError("STATE_CORRUPT", "mapping slots and reported ids must be lists")
    return MappingRecord(
        assignment_id=assignment_id,
        run_id=_text(raw, "runId"),
        lineup_hash=_text(raw, "lineupHash"),
        heat_id=_integer(raw, "heatId"),
        heat_name=_text(raw, "heatName"),
        slots=tuple(_mapping_slot(value) for value in slots),
        reported_saved_race_ids=tuple(_integer_value(value) for value in reported),
        failed_reason=_optional_text(raw, "failedReason"),
        required_laps=_optional_non_negative(raw, "requiredLaps", DEFAULT_REQUIRED_LAPS),
    )


def _mapping_slot(raw: object) -> MappingSlot:
    if not isinstance(raw, Mapping):
        raise StateError("STATE_CORRUPT", "mapping slot must be an object")
    return MappingSlot(
        slot=_integer(raw, "slot"),
        pilot_profile_id=_text(raw, "pilotProfileId"),
        rh_pilot_id=_integer(raw, "rhPilotId"),
        node_index=_integer(raw, "nodeIndex"),
    )


def _pending_to_dict(entry: PendingEntry) -> dict:
    try:
        body = entry.body.decode("utf-8")
    except UnicodeDecodeError as error:
        raise StateError("STATE_BODY_NOT_UTF8", "pending body must be UTF-8") from error
    return {
        "assignmentId": entry.assignment_id,
        "path": entry.path,
        "idempotencyKey": entry.idempotency_key,
        "body": body,
        "createdAt": entry.created_at,
        **({} if entry.blocked_reason is None else {"blockedReason": entry.blocked_reason}),
    }


def _pending_from_dict(key: str, raw: object) -> PendingEntry:
    if not isinstance(raw, Mapping):
        raise StateError("STATE_CORRUPT", "pending entry must be an object")
    body = raw.get("body")
    if not isinstance(body, str):
        raise StateError("STATE_CORRUPT", "pending body must be a string")
    return PendingEntry(
        assignment_id=_text(raw, "assignmentId"),
        path=_text(raw, "path"),
        idempotency_key=_text(raw, "idempotencyKey"),
        body=body.encode("utf-8"),
        created_at=_text(raw, "createdAt"),
        blocked_reason=_optional_text(raw, "blockedReason"),
    )


def _text(raw: Mapping, key: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value:
        raise StateError("STATE_CORRUPT", "state field %s must be text" % key)
    return value


def _optional_text(raw: Mapping, key: str) -> Optional[str]:
    value = raw.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise StateError("STATE_CORRUPT", "state field %s must be text" % key)
    return value


def _integer(raw: Mapping, key: str) -> int:
    value = raw.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise StateError("STATE_CORRUPT", "state field %s must be an integer" % key)
    return value


def _integer_value(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise StateError("STATE_CORRUPT", "reported race ids must be integers")
    return value


def _optional_non_negative(raw: Mapping, key: str, default: int) -> int:
    value = raw.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise StateError("STATE_CORRUPT", "state field %s must be non-negative" % key)
    return value
