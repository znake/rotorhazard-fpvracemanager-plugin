"""Create RotorHazard heats, pilots, and frequencies for an assignment.

Every RotorHazard object is reached through the rhapi passed to the plugin;
this module only decides names, seat mapping, and the frequency-set update.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Final, Optional, Tuple

from .evidence import Assignment

RACECLASS_NAME: Final = "FPVOOE"
RACEBAND: Final = "R"
FREQUENCY_CHANNELS: Final = ((5658, 1), (5732, 3), (5843, 6), (5917, 8))
_DB_FAILURES: Final = (RuntimeError, ValueError, TypeError, LookupError, AttributeError, OSError)


class ProvisionError(Exception):
    """A provisioning step that cannot be completed safely."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ProvisionedSeat:
    """An assigned RotorHazard node and its created or reused pilot."""

    slot: int
    external_seat_id: str
    rh_pilot_id: int


@dataclass(frozen=True)
class ProvisionedHeat:
    """The RotorHazard heat and seats created or reused for an assignment."""

    heat_id: int
    seats: Tuple[ProvisionedSeat, ...]


def heat_name_for(assignment: Assignment) -> str:
    """Return the deterministic RotorHazard heat name for an assignment."""
    return "FPVOOE %s %s" % (assignment.heat.heat_number, assignment.run_id[:8])


class Provisioner:
    """Provision one FPVOOE assignment into the running RotorHazard instance."""

    def __init__(self, rhapi: object, assign_method: object, heat_advance_none: object,
                 logger: Optional[logging.Logger]) -> None:
        self.rhapi = rhapi
        self.assign_method = assign_method
        self.heat_advance_none = heat_advance_none
        self.logger = logger or logging.getLogger("fpvoo_timing")

    def provision(self, assignment: Assignment) -> ProvisionedHeat:
        """Create or reuse the heat, assign pilots, update frequencies, broadcast."""
        heat_name = heat_name_for(assignment)
        raceclass = self._ensure_raceclass()
        raceclass_id = _object_id(raceclass, "RACECLASS_CREATE_FAILED")
        heat = self._find_heat(heat_name, raceclass_id)
        if heat is None:
            heat = self._create_heat(heat_name, raceclass_id)
            self.logger.info("created heat %s in class %s", getattr(heat, "name", heat_name),
                             raceclass_id)
        heat_id = _object_id(heat, "HEAT_CREATE_FAILED")
        slots = self._seat_slots(heat_id)
        frequencies, frequency_set_id = self._read_frequency_set()
        seats = []
        frequency_changed = False
        for assignment_slot in sorted(assignment.slots, key=lambda item: item.slot):
            node = assignment_slot.slot
            seat = slots.get(node)
            if seat is None:
                raise ProvisionError("NODE_MISSING", "heat %s has no node %s" % (heat_id, node))
            pilot_id = self._ensure_pilot(assignment_slot.pilot_profile_id,
                                          assignment_slot.display_name)
            self._assign_seat(seat, pilot_id)
            seats.append(ProvisionedSeat(node, str(node), pilot_id))
            if assignment_slot.frequency_mhz is not None:
                frequency_changed = self._apply_frequency(
                    frequencies, node, assignment_slot.frequency_mhz,
                    assignment_slot.channel, assignment_slot.band
                ) or frequency_changed
        if frequency_changed:
            self._write_frequency_set(frequency_set_id, frequencies)
        self._broadcast("broadcast_pilots")
        self._broadcast("broadcast_raceclasses")
        self._broadcast("broadcast_heats")
        self.logger.info("provisioned heat %s with %s seats", heat_id, len(seats))
        return ProvisionedHeat(heat_id, tuple(seats))

    def _ensure_raceclass(self) -> object:
        for raceclass in self.rhapi.db.raceclasses or ():
            if getattr(raceclass, "name", None) == RACECLASS_NAME:
                return raceclass
        try:
            created = self.rhapi.db.raceclass_add(
                name=RACECLASS_NAME, heat_advance_type=self.heat_advance_none
            )
        except _DB_FAILURES as error:
            raise ProvisionError("RACECLASS_CREATE_FAILED", "cannot create the FPVOOE raceclass") from error
        if created is None:
            raise ProvisionError("RACECLASS_CREATE_FAILED", "cannot create the FPVOOE raceclass")
        self.logger.info("created raceclass %s", RACECLASS_NAME)
        return created

    def _find_heat(self, heat_name: str, raceclass_id: int) -> Optional[object]:
        for heat in self.rhapi.db.heats or ():
            if getattr(heat, "name", None) != heat_name:
                continue
            if _heat_raceclass_id(heat) == raceclass_id and not self._heat_has_saved_races(heat):
                return heat
        return None

    def _heat_has_saved_races(self, heat: object) -> bool:
        try:
            return bool(self.rhapi.db.races_by_heat(int(getattr(heat, "id"))))
        except _DB_FAILURES:
            return True

    def _unique_heat_name(self, base: str) -> str:
        names = {getattr(heat, "name", None) for heat in self.rhapi.db.heats or ()}
        if base not in names:
            return base
        index = 2
        while "%s #%s" % (base, index) in names:
            index += 1
        return "%s #%s" % (base, index)

    def _create_heat(self, heat_name: str, raceclass_id: int) -> object:
        try:
            created = self.rhapi.db.heat_add(
                name=self._unique_heat_name(heat_name), raceclass=raceclass_id,
                auto_frequency=False
            )
        except _DB_FAILURES as error:
            raise ProvisionError("HEAT_CREATE_FAILED", "cannot create the FPVOOE heat") from error
        if created is None:
            raise ProvisionError("HEAT_CREATE_FAILED", "cannot create the FPVOOE heat")
        return created

    def _seat_slots(self, heat_id: int) -> dict:
        slots = {}
        for slot in self.rhapi.db.slots_by_heat(heat_id) or ():
            slots[int(getattr(slot, "node_index", -1))] = slot
        return slots

    def _assign_seat(self, seat: object, pilot_id: int) -> None:
        try:
            self.rhapi.db.slot_alter(
                int(getattr(seat, "id")), method=self.assign_method, pilot=pilot_id
            )
        except _DB_FAILURES as error:
            raise ProvisionError("SEAT_ASSIGN_FAILED", "cannot assign a RotorHazard seat") from error

    def _ensure_pilot(self, pilot_profile_id: str, display_name: str) -> int:
        callsign = "FRM-" + pilot_profile_id[:8]
        for pilot in self.rhapi.db.pilots or ():
            if getattr(pilot, "callsign", None) == callsign:
                return int(getattr(pilot, "id"))
        try:
            created = self.rhapi.db.pilot_add(name=display_name or callsign, callsign=callsign)
        except _DB_FAILURES as error:
            raise ProvisionError("PILOT_CREATE_FAILED", "cannot create a RotorHazard pilot") from error
        if created is None:
            raise ProvisionError("PILOT_CREATE_FAILED", "cannot create a RotorHazard pilot")
        self.logger.info("created pilot with callsign %s", callsign)
        return int(getattr(created, "id"))

    def _read_frequency_set(self) -> Tuple[dict, int]:
        active = getattr(self.rhapi.race, "frequencyset", None)
        if active is None:
            raise ProvisionError("FREQUENCY_SET_UNREADABLE", "active frequency set is missing")
        try:
            set_id = int(getattr(active, "id"))
            raw = getattr(active, "frequencies")
            frequencies = json.loads(raw)
        except (AttributeError, TypeError, ValueError) as error:
            raise ProvisionError("FREQUENCY_SET_UNREADABLE", "active frequency set is unreadable") from error
        if not isinstance(frequencies, dict):
            raise ProvisionError("FREQUENCY_SET_UNREADABLE", "frequency set payload is invalid")
        for key in ("f", "b", "c"):
            if not isinstance(frequencies.get(key), list):
                raise ProvisionError("FREQUENCY_SET_UNREADABLE", "frequency set arrays are missing")
        return frequencies, set_id

    def _apply_frequency(self, frequencies: dict, node: int, frequency_mhz: int,
                         channel: Optional[int], band: Optional[str]) -> bool:
        for key in ("f", "b", "c"):
            values = frequencies[key]
            while len(values) <= node:
                values.append(0 if key == "f" else None)
        frequencies["f"][node] = int(frequency_mhz)
        raceband = _raceband_designation(band, frequency_mhz)
        if raceband is not None:
            frequencies["b"][node] = raceband
            mapped = _channel_for(frequency_mhz)
            if mapped is None and isinstance(channel, int) and not isinstance(channel, bool):
                mapped = channel if 1 <= channel <= 8 else None
            if mapped is not None:
                frequencies["c"][node] = mapped
        return True

    def _write_frequency_set(self, set_id: int, frequencies: dict) -> None:
        payload = json.dumps(frequencies, ensure_ascii=False, separators=(",", ":"))
        try:
            self.rhapi.db.frequencyset_alter(set_id, frequencies=payload)
        except _DB_FAILURES as error:
            raise ProvisionError("FREQUENCY_SET_WRITE_FAILED", "cannot update the frequency set") from error

    def _broadcast(self, name: str) -> None:
        function = getattr(self.rhapi.ui, name, None)
        if callable(function):
            function()


def _object_id(value: object, code: str) -> int:
    try:
        return int(getattr(value, "id"))
    except (AttributeError, TypeError, ValueError) as error:
        raise ProvisionError(code, "provisioned object has no usable id") from error


def _heat_raceclass_id(heat: object) -> Optional[int]:
    value = getattr(heat, "class_id", None)
    if value is None:
        value = getattr(heat, "raceclass_id", None)
    if value is None:
        value = getattr(heat, "raceclass", None)
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _channel_for(frequency_mhz: int) -> Optional[int]:
    for mhz, channel in FREQUENCY_CHANNELS:
        if mhz == frequency_mhz:
            return channel
    return None


def _raceband_designation(band: Optional[str], frequency_mhz: int) -> Optional[str]:
    if _channel_for(frequency_mhz) is not None:
        return RACEBAND
    if isinstance(band, str) and band.strip().lower() in ("r", "raceband"):
        return RACEBAND
    return None
