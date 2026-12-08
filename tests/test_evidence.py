"""Tests for the pure evidence envelope."""

from __future__ import annotations

import json
import unittest

from fpvoo_timing.evidence import (
    EvidenceError,
    build_evidence_bytes,
    idempotency_key,
    parse_assignment,
)
from fpvoo_timing.observations import SlotObservation

ASSIGNMENT_ID = "11111111-1111-4111-8111-111111111111"
RUN_ID = "22222222-2222-4222-8222-222222222222"
PROVIDER_ID = "33333333-3333-4333-8333-333333333333"
RACE_ID = "44444444-4444-4444-8444-444444444444"
COMMUNITY_ID = "55555555-5555-4555-8555-555555555555"
HEAT_ID = "66666666-6666-4666-8666-666666666666"
LINEUP_HASH = "sha256:" + "a" * 64
MEASURED_AT = "2026-12-08T10:00:00+00:00"

TOP_LEVEL_KEYS = {"protocolVersion", "assignmentId", "lineupHash", "measuredAt", "rows"}
ROW_KEYS = {
    "slot",
    "lapTimesMs",
    "totalTimeMs",
    "holeshotMs",
    "declaredPosition",
    "declaredStatus",
}


def assignment_payload() -> dict:
    return {
        "protocolVersion": 1,
        "assignmentId": ASSIGNMENT_ID,
        "runId": RUN_ID,
        "providerId": PROVIDER_ID,
        "expiresAt": "2026-12-08T12:00:00+00:00",
        "race": {"raceId": RACE_ID, "communityId": COMMUNITY_ID, "name": "Wintercup"},
        "heat": {
            "heatId": HEAT_ID,
            "heatNumber": 7,
            "roundName": "Halbfinale",
            "bracketType": "winners",
            "format": {"lapsPerHeat": 3, "maxPilots": 4},
        },
        "lineupHash": LINEUP_HASH,
        "slots": [
            {"slot": 2, "pilotProfileId": "profile-c", "displayName": "Charlie"},
            {"slot": 0, "pilotProfileId": "profile-a", "displayName": "Alpha",
             "channel": 1, "band": "R", "frequencyMHz": 5658},
            {"slot": 1, "pilotProfileId": "profile-b", "displayName": "Bravo",
             "channel": 3, "band": "R", "frequencyMHz": 5732},
        ],
        "onDeck": None,
    }


def observation(slot: int, **values: object) -> SlotObservation:
    values.setdefault("pilot_profile_id", "profile-%s" % slot)
    return SlotObservation(slot=slot, **values)


class ParseAssignmentTests(unittest.TestCase):
    def test_parses_required_fields_and_sorts_slots(self) -> None:
        assignment = parse_assignment(assignment_payload())

        self.assertEqual(assignment.assignment_id, ASSIGNMENT_ID)
        self.assertEqual(assignment.heat.heat_number, 7)
        self.assertEqual(assignment.heat.laps_per_heat, 3)
        self.assertEqual(assignment.heat.max_pilots, 4)
        self.assertEqual([slot.slot for slot in assignment.slots], [0, 1, 2])
        self.assertEqual(assignment.slots[0].frequency_mhz, 5658)

    def test_rejects_missing_heat_format(self) -> None:
        payload = assignment_payload()
        del payload["heat"]["format"]

        with self.assertRaises(EvidenceError) as raised:
            parse_assignment(payload)

        self.assertEqual(raised.exception.code, "ASSIGNMENT_INVALID")

    def test_rejects_duplicate_slots(self) -> None:
        payload = assignment_payload()
        payload["slots"].append({"slot": 0, "pilotProfileId": "profile-z"})

        with self.assertRaises(EvidenceError) as raised:
            parse_assignment(payload)

        self.assertEqual(raised.exception.code, "ASSIGNMENT_INVALID")

    def test_rejects_unknown_protocol_version(self) -> None:
        payload = assignment_payload()
        payload["protocolVersion"] = 2

        with self.assertRaises(EvidenceError) as raised:
            parse_assignment(payload)

        self.assertEqual(raised.exception.code, "UNSUPPORTED_PROTOCOL_VERSION")


class EvidenceBodyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.assignment = parse_assignment(assignment_payload())

    def test_standard_start_with_holeshot_and_three_laps(self) -> None:
        rows = build_evidence_bytes(
            self.assignment,
            [observation(0, lap_times_ms=(200, 300, 400), total_time_ms=1000,
                         holeshot_ms=100, declared_position=1, declared_status="finished")],
            MEASURED_AT,
        )
        row = json.loads(rows)["rows"][0]

        self.assertEqual(row["holeshotMs"], 100)
        self.assertEqual(row["lapTimesMs"], [200, 300, 400])
        self.assertEqual(row["totalTimeMs"], 1000)
        self.assertEqual(row["declaredPosition"], 1)
        self.assertEqual(row["declaredStatus"], "finished")

    def test_first_lap_start_has_no_holeshot(self) -> None:
        rows = build_evidence_bytes(
            self.assignment,
            [observation(0, lap_times_ms=(100, 200, 300), total_time_ms=600,
                         declared_status="finished")],
            MEASURED_AT,
        )
        row = json.loads(rows)["rows"][0]

        self.assertNotIn("holeshotMs", row)
        self.assertEqual(row["lapTimesMs"], [100, 200, 300])
        self.assertEqual(row["totalTimeMs"], 600)

    def test_zero_pass_is_empty_lap_array(self) -> None:
        rows = build_evidence_bytes(self.assignment, [observation(0, lap_times_ms=())], MEASURED_AT)
        row = json.loads(rows)["rows"][0]

        self.assertEqual(row, {"slot": 0, "lapTimesMs": []})
        self.assertNotIn("totalTimeMs", row)
        self.assertNotIn("declaredStatus", row)

    def test_partial_laps_keep_times_without_finished_status(self) -> None:
        rows = build_evidence_bytes(
            self.assignment,
            [observation(1, lap_times_ms=(1500, 1600), total_time_ms=3100, declared_position=2)],
            MEASURED_AT,
        )
        row = json.loads(rows)["rows"][0]

        self.assertEqual(row["lapTimesMs"], [1500, 1600])
        self.assertEqual(row["totalTimeMs"], 3100)
        self.assertNotIn("declaredStatus", row)

    def test_invalid_row_omits_times_and_keeps_position(self) -> None:
        rows = build_evidence_bytes(
            self.assignment,
            [observation(2, declared_position=3)],
            MEASURED_AT,
        )
        row = json.loads(rows)["rows"][0]

        self.assertEqual(row, {"slot": 2, "declaredPosition": 3})

    def test_rows_are_emitted_in_slot_order(self) -> None:
        rows = build_evidence_bytes(
            self.assignment,
            [observation(2, lap_times_ms=()), observation(0, lap_times_ms=()),
             observation(1, lap_times_ms=())],
            MEASURED_AT,
        )

        self.assertEqual([row["slot"] for row in json.loads(rows)["rows"]], [0, 1, 2])

    def test_unobserved_slot_is_listed_and_has_no_row(self) -> None:
        rows = build_evidence_bytes(
            self.assignment,
            [observation(0, lap_times_ms=()), observation(1, lap_times_ms=()),
             observation(2, observed=False, declared_position=3)],
            MEASURED_AT,
        )
        payload = json.loads(rows)

        self.assertEqual(payload["unobservedSlots"], [2])
        self.assertEqual([row["slot"] for row in payload["rows"]], [0, 1])

    def test_all_unobserved_slots_produce_empty_rows(self) -> None:
        rows = build_evidence_bytes(
            self.assignment,
            [observation(slot, observed=False) for slot in range(3)],
            MEASURED_AT,
        )
        payload = json.loads(rows)

        self.assertEqual(payload["rows"], [])
        self.assertEqual(payload["unobservedSlots"], [0, 1, 2])

    def test_body_is_strict_with_no_null_or_unknown_fields(self) -> None:
        rows = build_evidence_bytes(
            self.assignment,
            [
                observation(0, lap_times_ms=(100,), total_time_ms=100, holeshot_ms=50,
                            declared_position=1, declared_status="finished"),
                observation(1, lap_times_ms=()),
            ],
            MEASURED_AT,
        )
        payload = json.loads(rows)

        self.assertEqual(set(payload), TOP_LEVEL_KEYS)
        for row in payload["rows"]:
            self.assertLessEqual(set(row), ROW_KEYS)
        _assert_no_none(self, payload)

    def test_byte_output_is_stable_and_canonical(self) -> None:
        observations = [observation(0, lap_times_ms=(100, 200, 300), total_time_ms=600,
                                    declared_status="finished")]
        first = build_evidence_bytes(self.assignment, observations, MEASURED_AT)
        second = build_evidence_bytes(self.assignment, observations, MEASURED_AT)
        payload = json.loads(first)

        self.assertEqual(first, second)
        self.assertEqual(
            first,
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
        )

    def test_empty_measured_at_is_rejected(self) -> None:
        with self.assertRaises(EvidenceError) as raised:
            build_evidence_bytes(self.assignment, [], "")

        self.assertEqual(raised.exception.code, "INVALID_MEASURED_AT")


class IdempotencyKeyTests(unittest.TestCase):
    def test_key_format_and_length(self) -> None:
        key = idempotency_key(ASSIGNMENT_ID, 42)

        self.assertEqual(key, "fpvoo-%s-42" % ASSIGNMENT_ID)
        self.assertGreaterEqual(len(key), 8)
        self.assertLessEqual(len(key), 128)
        self.assertTrue(all(0x20 <= ord(character) <= 0x7E for character in key))

    def test_empty_assignment_id_is_rejected(self) -> None:
        with self.assertRaises(EvidenceError) as raised:
            idempotency_key("", 1)

        self.assertEqual(raised.exception.code, "INVALID_ASSIGNMENT_ID")


def _assert_no_none(test: unittest.TestCase, value: object) -> None:
    if value is None:
        test.fail("evidence body contains null")
    if isinstance(value, dict):
        for child in value.values():
            _assert_no_none(test, child)
    elif isinstance(value, list):
        for child in value:
            _assert_no_none(test, child)


if __name__ == "__main__":
    unittest.main()
