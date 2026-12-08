"""In-memory stand-in for the RotorHazard RHAPI surface the bridge uses.

Only the objects, attributes, and methods the plugin actually touches are
mirrored.  Values are plain Python objects so tests can inspect them directly;
no RotorHazard module is imported.
"""

from __future__ import annotations

import itertools
import json
import threading
from dataclasses import dataclass
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

DEFAULT_NODE_COUNT = 8
DEFAULT_BAND = "R"
DEFAULT_FREQUENCIES = (5658, 5695, 5732, 5769, 5806, 5843, 5880, 5917)
DEFAULT_CHANNELS = (1, 2, 3, 4, 5, 6, 7, 8)


@dataclass
class Pilot:
    """One RotorHazard pilot row."""

    id: int
    name: str
    callsign: str


@dataclass
class RaceClass:
    """One RotorHazard raceclass row."""

    id: int
    name: str
    heat_advance_type: object = None


@dataclass
class Heat:
    """One RotorHazard heat (saved race container)."""

    id: int
    name: str
    class_id: int
    auto_frequency: bool = False


@dataclass
class HeatNode:
    """One seat of a heat; ``pilot_id`` is ``None`` while unassigned."""

    id: int
    heat_id: int
    node_index: int
    pilot_id: Optional[int] = None


@dataclass
class FrequencySet:
    """A RotorHazard frequency profile with its JSON payload string."""

    id: int
    frequencies: str


@dataclass
class Lap:
    """One saved lap crossing."""

    id: int
    pilotrun_id: int
    lap_time: int
    lap_time_stamp: int
    deleted: bool = False


@dataclass
class SavedPilotRace:
    """One pilot run inside a saved race; ``pilot_id`` may be ``None``."""

    id: int
    race_id: int
    node_index: int
    pilot_id: Optional[int]


@dataclass
class SavedRaceMeta:
    """The saved race header."""

    id: int
    heat_id: int
    format_id: int


@dataclass
class RaceFormat:
    """A race format; only ``start_behavior`` is read by the plugin."""

    id: int
    start_behavior: str = "normal"


class FakeConfig:
    """Section/name config store with the plugin's ``as_int`` read mode."""

    def __init__(self) -> None:
        self._values: Dict[str, Dict[str, object]] = {"FPVOOE": {}, "SECRETS": {}}

    def get(self, section: str, name: str, as_int: bool = False) -> object:
        value = self._values.get(section, {}).get(name, 0 if as_int else "")
        if as_int:
            try:
                return int(value)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                return 0
        return value

    def set(self, section: str, name: str, value: object) -> None:
        self._values.setdefault(section, {})[name] = value

    def section(self, section: str) -> Dict[str, object]:
        return dict(self._values.get(section, {}))


class FakeDB:
    """The ``rhapi.db`` subset used for provisioning and evidence collection."""

    def __init__(self, node_count: int = DEFAULT_NODE_COUNT) -> None:
        self.node_count = node_count
        self.pilots: List[Pilot] = []
        self.raceclasses: List[RaceClass] = []
        self.heats: List[Heat] = []
        self._slots: Dict[int, List[HeatNode]] = {}
        self._races: Dict[int, SavedRaceMeta] = {}
        self._runs: Dict[int, SavedPilotRace] = {}
        self._laps: Dict[int, List[Lap]] = {}
        self._formats: Dict[int, RaceFormat] = {}
        self._frequencysets: Dict[int, FrequencySet] = {}
        self._ids = itertools.count(1)
        self._lock = threading.RLock()

    def pilot_add(self, name: str, callsign: str) -> Pilot:
        with self._lock:
            pilot = Pilot(next(self._ids), name, callsign)
            self.pilots.append(pilot)
            return pilot

    def raceclass_add(self, name: str, heat_advance_type: object = None) -> RaceClass:
        with self._lock:
            raceclass = RaceClass(next(self._ids), name, heat_advance_type)
            self.raceclasses.append(raceclass)
            return raceclass

    def heat_add(
        self,
        name: str,
        raceclass: int,
        auto_frequency: bool = False,
        pilot_ids: Optional[Mapping[int, int]] = None,
    ) -> Heat:
        with self._lock:
            heat = Heat(next(self._ids), name, int(raceclass), auto_frequency)
            self.heats.append(heat)
            slots = []
            for node_index in range(self.node_count):
                pilot_id = pilot_ids.get(node_index) if pilot_ids else None
                slots.append(HeatNode(next(self._ids), heat.id, node_index, pilot_id))
            self._slots[heat.id] = slots
            return heat

    def slots_by_heat(self, heat_id: int) -> List[HeatNode]:
        return list(self._slots.get(int(heat_id), ()))

    def slot_alter(self, slot_id: int, method: object, pilot: Optional[int]) -> None:
        with self._lock:
            for slots in self._slots.values():
                for slot in slots:
                    if slot.id == int(slot_id):
                        if method == "assign":
                            slot.pilot_id = None if pilot is None else int(pilot)
                        elif method in ("clear", "none"):
                            slot.pilot_id = None
                        else:
                            raise ValueError("unsupported slot method %r" % (method,))
                        return
        raise LookupError("slot %s not found" % slot_id)

    def frequencyset_by_id(self, set_id: int) -> Optional[FrequencySet]:
        return self._frequencysets.get(int(set_id))

    def frequencyset_alter(self, set_id: int, frequencies: str) -> FrequencySet:
        with self._lock:
            entry = self._frequencysets.get(int(set_id))
            if entry is None:
                entry = FrequencySet(int(set_id), frequencies)
                self._frequencysets[entry.id] = entry
            else:
                entry.frequencies = frequencies
            return entry

    def race_by_id(self, race_id: int) -> Optional[SavedRaceMeta]:
        return self._races.get(int(race_id))

    def races_by_heat(self, heat_id: int) -> List[SavedRaceMeta]:
        return [race for race in self._races.values() if race.heat_id == int(heat_id)]

    def pilotruns_by_race(self, race_id: int) -> List[SavedPilotRace]:
        return [run for run in self._runs.values() if run.race_id == int(race_id)]

    def laps_by_pilotrun(self, run_id: int) -> List[Lap]:
        return list(self._laps.get(int(run_id), ()))

    def raceformat_by_id(self, format_id: int) -> Optional[RaceFormat]:
        return self._formats.get(int(format_id))

    def race_results(self, race_id: int) -> dict:
        with self._lock:
            race = self._races.get(int(race_id))
            if race is None:
                return {"by_race_time": [], "raceformat": None}
            rows = []
            for run in self.pilotruns_by_race(race.id):
                if run.pilot_id is None:
                    continue
                laps = [lap for lap in self._laps.get(run.id, ()) if not lap.deleted]
                rows.append({
                    "pilot_id": run.pilot_id,
                    "node": run.node_index,
                    "laps": len(laps),
                    "total_time_raw": sum(lap.lap_time for lap in laps),
                    "position": None,
                })
            ranked = sorted(rows, key=lambda row: (-row["laps"], row["total_time_raw"]))
            for position, row in enumerate(ranked, start=1):
                row["position"] = position
            return {"by_race_time": rows, "raceformat": self._formats.get(race.format_id)}

    def save_race(
        self,
        heat_id: int,
        laps_by_node: Mapping[int, Sequence[object]],
        format_id: int = 1,
        first_lap_start: bool = False,
    ) -> int:
        with self._lock:
            heat = next((item for item in self.heats if item.id == int(heat_id)), None)
            if heat is None:
                raise LookupError("heat %s not found" % heat_id)
            self._formats[int(format_id)] = RaceFormat(
                int(format_id), 1 if first_lap_start else 0
            )
            race = SavedRaceMeta(next(self._ids), int(heat_id), int(format_id))
            self._races[race.id] = race
            for slot in self._slots.get(int(heat_id), ()):
                run = SavedPilotRace(next(self._ids), race.id, slot.node_index, slot.pilot_id)
                self._runs[run.id] = run
                self._laps[run.id] = [
                    Lap(next(self._ids), run.id, lap_time, stamp, deleted)
                    for lap_time, stamp, deleted in _normalise_crossings(
                        laps_by_node.get(slot.node_index, ())
                    )
                ]
            return race.id


def _normalise_crossings(crossings: Sequence[object]) -> List[Tuple[int, int, bool]]:
    normalised = []
    for crossing in crossings:
        if isinstance(crossing, Mapping):
            normalised.append((
                int(crossing["lap_time"]),
                int(crossing["lap_time_stamp"]),
                bool(crossing.get("deleted", False)),
            ))
        elif isinstance(crossing, (tuple, list)):
            if len(crossing) == 2:
                lap_time, stamp = crossing
                deleted = False
            elif len(crossing) == 3:
                lap_time, stamp, deleted = crossing
                deleted = bool(deleted)
            else:
                raise ValueError("crossing must be a 2- or 3-tuple")
            normalised.append((int(lap_time), int(stamp), deleted))
        else:
            raise TypeError("crossing must be a mapping or a sequence")
    return normalised


class FakeRace:
    """The ``rhapi.race`` subset: the active frequency profile."""

    def __init__(self, frequencyset: FrequencySet) -> None:
        self.frequencyset = frequencyset


class FakeUI:
    """The ``rhapi.ui`` subset; counts heat, pilot, and class broadcasts."""

    def __init__(self) -> None:
        self.broadcast_count = 0
        self.pilot_broadcast_count = 0
        self.raceclass_broadcast_count = 0

    def broadcast_heats(self) -> None:
        self.broadcast_count += 1

    def broadcast_pilots(self) -> None:
        self.pilot_broadcast_count += 1

    def broadcast_raceclasses(self) -> None:
        self.raceclass_broadcast_count += 1


class FakeEvents:
    """The ``rhapi.events`` subset; stores registered handlers."""

    def __init__(self) -> None:
        self.handlers: Dict[object, List[object]] = {}

    def on(self, event: object, handler: object, unique: bool = False, name: str = None) -> object:
        self.handlers.setdefault(event, []).append(handler)
        return handler


class FakeRH:
    """A complete in-memory ``rhapi`` for the FPVOOE bridge."""

    def __init__(self, node_count: int = DEFAULT_NODE_COUNT) -> None:
        self.db = FakeDB(node_count)
        frequencies = {
            "f": [DEFAULT_FREQUENCIES[index % len(DEFAULT_FREQUENCIES)] for index in range(node_count)],
            "b": [DEFAULT_BAND for _ in range(node_count)],
            "c": [DEFAULT_CHANNELS[index % len(DEFAULT_CHANNELS)] for index in range(node_count)],
        }
        self.db.frequencyset_alter(
            1, frequencies=json.dumps(frequencies, ensure_ascii=False, separators=(",", ":"))
        )
        self.race = FakeRace(self.db.frequencyset_by_id(1))
        self.config = FakeConfig()
        self.ui = FakeUI()
        self.events = FakeEvents()

    def heat_slots(self, heat_id: int) -> List[HeatNode]:
        return self.db.slots_by_heat(heat_id)

    def active_frequencies(self) -> dict:
        return json.loads(self.race.frequencyset.frequencies)

    def save_race(
        self,
        heat_id: int,
        laps_by_node: Mapping[int, Sequence[object]],
        format_id: int = 1,
        first_lap_start: bool = False,
    ) -> int:
        return self.db.save_race(heat_id, laps_by_node, format_id, first_lap_start)
