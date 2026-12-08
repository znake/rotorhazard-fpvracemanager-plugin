"""Pure helpers for the FPVOOE timing evidence envelope.

This module owns the wire shape only: parsing the server assignment, deriving
the idempotency key, and serialising sparse evidence rows.  It performs no I/O
and never touches RotorHazard or the timing token.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, Optional, Protocol, Sequence, Tuple

PROTOCOL_VERSION: Final = 1
MIN_IDEMPOTENCY_KEY_LENGTH: Final = 8
MAX_IDEMPOTENCY_KEY_LENGTH: Final = 128


class EvidenceError(Exception):
    """Raised when an assignment payload or evidence input is unusable."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class AssignmentSlot:
    """One lineup seat from a server assignment."""

    slot: int
    pilot_profile_id: str
    display_name: str
    channel: Optional[int] = None
    band: Optional[str] = None
    frequency_mhz: Optional[int] = None


@dataclass(frozen=True)
class AssignmentHeat:
    """Heat metadata that the bridge needs for provisioning and evidence."""

    heat_id: str
    heat_number: int
    bracket_type: str
    laps_per_heat: int
    max_pilots: int
    round_name: Optional[str] = None


@dataclass(frozen=True)
class Assignment:
    """A parsed FPVOOE timing assignment."""

    assignment_id: str
    run_id: str
    provider_id: str
    expires_at: str
    race_name: str
    heat: AssignmentHeat
    lineup_hash: str
    slots: Tuple[AssignmentSlot, ...]


class EvidenceHeader(Protocol):
    """Minimal header carried by both an assignment and a saved mapping."""

    assignment_id: str
    lineup_hash: str


def parse_assignment(payload: Mapping[str, Any]) -> Assignment:
    """Parse a timing assignment object into a frozen :class:`Assignment`."""
    if not isinstance(payload, Mapping):
        raise EvidenceError("ASSIGNMENT_NOT_OBJECT", "assignment payload must be an object")
    version = payload.get("protocolVersion")
    if version is not None:
        if not isinstance(version, int) or isinstance(version, bool) or version != PROTOCOL_VERSION:
            raise EvidenceError("UNSUPPORTED_PROTOCOL_VERSION", "assignment protocolVersion must be 1")
    assignment_id = _required_text(payload, "assignmentId")
    run_id = _required_text(payload, "runId")
    lineup_hash = _required_text(payload, "lineupHash")
    provider_id = _optional_text(payload, "providerId")
    expires_at = _optional_text(payload, "expiresAt")
    race = _child_mapping(payload, "race")
    heat_payload = _child_mapping(payload, "heat")
    fmt = _child_mapping(heat_payload, "format")
    laps_per_heat = _positive_int(fmt, "lapsPerHeat")
    max_pilots = _positive_int(fmt, "maxPilots")
    heat_number = _optional_int(heat_payload, "heatNumber")
    heat = AssignmentHeat(
        heat_id=_optional_text(heat_payload, "heatId"),
        heat_number=0 if heat_number is None else heat_number,
        bracket_type=_optional_text(heat_payload, "bracketType"),
        laps_per_heat=laps_per_heat,
        max_pilots=max_pilots,
        round_name=_optional_text_or_none(heat_payload, "roundName"),
    )
    slots = _parse_slots(payload.get("slots"))
    if not slots:
        raise EvidenceError("ASSIGNMENT_INVALID", "assignment has no lineup slots")
    return Assignment(
        assignment_id=assignment_id,
        run_id=run_id,
        provider_id=provider_id,
        expires_at=expires_at,
        race_name=_optional_text(race, "name"),
        heat=heat,
        lineup_hash=lineup_hash,
        slots=slots,
    )


def build_evidence_bytes(
    assignment: EvidenceHeader,
    observations: Sequence[Any],
    measured_at: str,
) -> bytes:
    """Serialise sparse evidence rows exactly once into canonical UTF-8 JSON.

    Every row is addressed by slot, absent values are omitted (never ``null``),
    and rows are emitted in ascending slot order.  Callers must persist and
    resend the returned bytes unchanged so retries stay idempotent.
    """
    if not isinstance(measured_at, str) or not measured_at.strip():
        raise EvidenceError("INVALID_MEASURED_AT", "measuredAt must be a non-empty ISO timestamp")
    if not getattr(assignment, "assignment_id", ""):
        raise EvidenceError("INVALID_ASSIGNMENT_ID", "assignmentId is required")
    if not getattr(assignment, "lineup_hash", ""):
        raise EvidenceError("INVALID_LINEUP_HASH", "lineupHash is required")
    rows = [_row_dict(observation) for observation in sorted(observations, key=lambda item: item.slot)
            if observation.observed]
    unobserved = [int(observation.slot) for observation in sorted(observations, key=lambda item: item.slot)
                  if not observation.observed]
    body = {
        "protocolVersion": PROTOCOL_VERSION,
        "assignmentId": assignment.assignment_id,
        "lineupHash": assignment.lineup_hash,
        "measuredAt": measured_at,
    }
    if unobserved:
        body["unobservedSlots"] = unobserved
    body["rows"] = rows
    return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def idempotency_key(assignment_id: str, saved_race_id: object) -> str:
    """Return the fixed idempotency key for one assignment and saved race."""
    if not isinstance(assignment_id, str) or not assignment_id.strip():
        raise EvidenceError("INVALID_ASSIGNMENT_ID", "assignmentId is required")
    key = "fpvoo-%s-%s" % (assignment_id, saved_race_id)
    if not MIN_IDEMPOTENCY_KEY_LENGTH <= len(key) <= MAX_IDEMPOTENCY_KEY_LENGTH:
        raise EvidenceError("INVALID_IDEMPOTENCY_KEY", "idempotency key length is out of range")
    if not all(0x20 <= ord(character) <= 0x7E for character in key):
        raise EvidenceError("INVALID_IDEMPOTENCY_KEY", "idempotency key must be printable ASCII")
    return key


def _row_dict(observation: Any) -> dict:
    row = {"slot": int(observation.slot)}
    lap_times = observation.lap_times_ms
    if lap_times is not None:
        row["lapTimesMs"] = [int(value) for value in lap_times]
    if observation.total_time_ms is not None:
        row["totalTimeMs"] = int(observation.total_time_ms)
    if observation.holeshot_ms is not None:
        row["holeshotMs"] = int(observation.holeshot_ms)
    if observation.declared_position is not None:
        row["declaredPosition"] = int(observation.declared_position)
    if observation.declared_status is not None:
        row["declaredStatus"] = str(observation.declared_status)
    if observation.reason is not None:
        row["reason"] = str(observation.reason)
    return row


def _parse_slots(raw_slots: Any) -> Tuple[AssignmentSlot, ...]:
    if not isinstance(raw_slots, list):
        raise EvidenceError("ASSIGNMENT_INVALID", "assignment slots must be a list")
    parsed = []
    seen = set()
    for raw in raw_slots:
        if not isinstance(raw, Mapping):
            raise EvidenceError("ASSIGNMENT_INVALID", "assignment slot must be an object")
        slot = raw.get("slot")
        if not isinstance(slot, int) or isinstance(slot, bool) or slot < 0:
            raise EvidenceError("ASSIGNMENT_INVALID", "assignment slot index is invalid")
        if slot in seen:
            raise EvidenceError("ASSIGNMENT_INVALID", "assignment slot index is duplicated")
        seen.add(slot)
        parsed.append(
            AssignmentSlot(
                slot=slot,
                pilot_profile_id=_required_text(raw, "pilotProfileId"),
                display_name=_optional_text(raw, "displayName"),
                channel=_optional_int(raw, "channel"),
                band=_optional_text_or_none(raw, "band"),
                frequency_mhz=_optional_positive_int(raw, "frequencyMHz"),
            )
        )
    parsed.sort(key=lambda item: item.slot)
    return tuple(parsed)


def _child_mapping(node: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = node.get(key)
    if not isinstance(value, Mapping):
        raise EvidenceError("ASSIGNMENT_INVALID", "assignment field %s must be an object" % key)
    return value


def _required_text(node: Mapping[str, Any], key: str) -> str:
    value = node.get(key)
    if not isinstance(value, str) or not value.strip():
        raise EvidenceError("ASSIGNMENT_INVALID", "assignment field %s is required" % key)
    return value


def _optional_text(node: Mapping[str, Any], key: str) -> str:
    value = node.get(key)
    return value if isinstance(value, str) else ""


def _optional_text_or_none(node: Mapping[str, Any], key: str) -> Optional[str]:
    value = node.get(key)
    return value if isinstance(value, str) and value.strip() else None


def _positive_int(node: Mapping[str, Any], key: str) -> int:
    value = node.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise EvidenceError("ASSIGNMENT_INVALID", "assignment field %s must be positive" % key)
    return value


def _optional_int(node: Mapping[str, Any], key: str) -> Optional[int]:
    value = node.get(key)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _optional_positive_int(node: Mapping[str, Any], key: str) -> Optional[int]:
    value = _optional_int(node, key)
    return value if value is not None and value > 0 else None
