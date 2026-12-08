"""Pure conversion of plain RotorHazard records into slot observations.

The bridge reads RotorHazard database objects in the plugin layer and hands
this module immutable values, so every derivation rule is testable without
RotorHazard or network access.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Optional, Sequence, Tuple

if TYPE_CHECKING:
    import logging
    from .state import MappingSlot

MAX_LAP_TIME_MS: Final = 600_000
MAX_TOTAL_TIME_MS: Final = 1_799_970
MAX_DECLARED_POSITION: Final = 4
FINISHED_STATUS: Final = "finished"
FIRST_LAP_START_BEHAVIOR: Final = 1


def is_first_lap_start(behavior: object) -> bool:
    """Return whether a RaceFormat.start_behavior value means FIRST_LAP.

    RotorHazard stores the value as an integer (StartBehavior.FIRST_LAP = 1).
    The string form is accepted for hand-built inputs and older fixtures.
    """
    if isinstance(behavior, int) and not isinstance(behavior, bool):
        return behavior == FIRST_LAP_START_BEHAVIOR
    return str(behavior).strip().lower() == "first_lap"


class ObservationError(Exception):
    """Raised when the observation inputs cannot produce a schema-valid row."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class RhLap:
    """One RotorHazard lap crossing."""

    lap_time_ms: int
    lap_time_stamp: int
    deleted: bool = False


@dataclass(frozen=True)
class RhPilotRun:
    """One RotorHazard pilot run for a saved race."""

    run_id: int
    node_index: int
    pilot_id: int
    laps: Tuple[RhLap, ...] = ()


@dataclass(frozen=True)
class RhResultRow:
    """One row of the RotorHazard ``by_race_time`` result table."""

    pilot_id: int
    node: int
    laps: int
    total_time_raw: int
    position: Optional[int] = None


@dataclass(frozen=True)
class SlotObservation:
    """Evidence values for one lineup slot; ``None`` means "not measured"."""

    slot: int
    pilot_profile_id: str
    lap_times_ms: Optional[Tuple[int, ...]] = None
    total_time_ms: Optional[int] = None
    holeshot_ms: Optional[int] = None
    declared_position: Optional[int] = None
    declared_status: Optional[str] = None
    observed: bool = True
    reason: Optional[str] = None


def observations_from_race(
    mapping_slots: Sequence["MappingSlot"],
    pilot_runs: Sequence[RhPilotRun],
    result_rows: Sequence[RhResultRow],
    first_lap_start: bool,
    required_laps: int,
    logger: Optional["logging.Logger"] = None,
) -> Tuple[SlotObservation, ...]:
    """Derive one :class:`SlotObservation` per lineup slot, in slot order."""
    if not isinstance(required_laps, int) or isinstance(required_laps, bool) or required_laps < 0:
        raise ObservationError("INVALID_REQUIRED_LAPS", "required_laps must be a non-negative integer")
    runs_by_node = _runs_by_node(pilot_runs)
    results_by_pilot = {row.pilot_id: row for row in result_rows}
    results_by_node = {row.node: row for row in result_rows}
    observations = []
    for mapping in sorted(mapping_slots, key=lambda item: item.slot):
        result = results_by_pilot.get(mapping.rh_pilot_id) or results_by_node.get(mapping.node_index)
        position = _declared_position(result)
        run = runs_by_node.get(mapping.node_index)
        observations.append(
            _observation(mapping, run, position, first_lap_start, required_laps, logger)
        )
    return tuple(observations)


def _observation(
    mapping: "MappingSlot",
    run: Optional[RhPilotRun],
    position: Optional[int],
    first_lap_start: bool,
    required_laps: int,
    logger: Optional["logging.Logger"],
) -> SlotObservation:
    slot = mapping.slot
    if run is None:
        return SlotObservation(
            slot=slot,
            pilot_profile_id=mapping.pilot_profile_id,
            observed=False,
            declared_position=position,
        )
    if not run.laps:
        return SlotObservation(slot=slot, pilot_profile_id=mapping.pilot_profile_id,
                               lap_times_ms=(), declared_position=position)
    crossings = [lap for lap in run.laps if not lap.deleted]
    if not crossings:
        return SlotObservation(slot=slot, pilot_profile_id=mapping.pilot_profile_id,
                               lap_times_ms=(), declared_position=position)
    crossings.sort(key=lambda lap: lap.lap_time_stamp)
    limit = required_laps + 1 if first_lap_start else required_laps + 2
    if len(crossings) > limit:
        _log_truncated(logger, slot, len(crossings), limit)
        crossings = crossings[:limit]
    if any(lap.lap_time_ms <= 0 or lap.lap_time_ms > MAX_LAP_TIME_MS for lap in crossings):
        return SlotObservation(slot=slot, pilot_profile_id=mapping.pilot_profile_id,
                               declared_position=position)
    holeshot = None if first_lap_start else crossings[0].lap_time_ms
    lap_crossings = crossings if first_lap_start else crossings[1:]
    lap_times = tuple(lap.lap_time_ms for lap in lap_crossings)
    total = sum(lap_times) + (holeshot or 0)
    if total > MAX_TOTAL_TIME_MS:
        return SlotObservation(slot=slot, pilot_profile_id=mapping.pilot_profile_id,
                               declared_position=position)
    status = FINISHED_STATUS if len(lap_times) >= required_laps else None
    return SlotObservation(
        slot=slot,
        pilot_profile_id=mapping.pilot_profile_id,
        lap_times_ms=lap_times,
        total_time_ms=total,
        holeshot_ms=holeshot,
        declared_position=position,
        declared_status=status,
    )


def _runs_by_node(pilot_runs: Sequence[RhPilotRun]) -> dict:
    runs = {}
    for run in pilot_runs:
        runs.setdefault(run.node_index, run)
    return runs


def _declared_position(result: Optional[RhResultRow]) -> Optional[int]:
    if result is None:
        return None
    position = result.position
    if isinstance(position, int) and not isinstance(position, bool):
        if 1 <= position <= MAX_DECLARED_POSITION:
            return position
    return None


def _log_truncated(logger: Optional["logging.Logger"], slot: int, seen: int, kept: int) -> None:
    if logger is not None:
        logger.warning("slot %s produced %s crossings; keeping the first %s", slot, seen, kept)
