"""Tests for the durable mapping and pending-evidence state store."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fpvoo_timing.state import (
    MappingRecord,
    MappingSlot,
    PendingEntry,
    StateError,
    StateStore,
)

ASSIGNMENT_ID = "11111111-1111-4111-8111-111111111111"
OTHER_ASSIGNMENT_ID = "22222222-2222-4222-8222-222222222222"


def mapping_record(assignment_id: str = ASSIGNMENT_ID, heat_id: int = 5,
                   required_laps: int = 3) -> MappingRecord:
    return MappingRecord(
        assignment_id=assignment_id,
        run_id="33333333-3333-4333-8333-333333333333",
        lineup_hash="sha256:" + "a" * 64,
        heat_id=heat_id,
        heat_name="FPVOOE 1 33333333",
        slots=(
            MappingSlot(slot=0, pilot_profile_id="profile-a", rh_pilot_id=10, node_index=0),
            MappingSlot(slot=1, pilot_profile_id="profile-b", rh_pilot_id=11, node_index=1),
        ),
        required_laps=required_laps,
    )


def pending_entry(key: str = "fpvoo-%s-7" % ASSIGNMENT_ID,
                  body: bytes = b'{"protocolVersion":1}') -> PendingEntry:
    return PendingEntry(
        assignment_id=ASSIGNMENT_ID,
        path="/api/timing/v1/assignments/%s/evidence" % ASSIGNMENT_ID,
        idempotency_key=key,
        body=body,
        created_at="2026-12-08T10:00:00+00:00",
    )


class StateStoreTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._directory = tempfile.TemporaryDirectory()
        self.addCleanup(self._directory.cleanup)
        self.path = Path(self._directory.name) / "state.json"


class RoundTripTests(StateStoreTestCase):
    def test_mapping_and_pending_round_trip(self) -> None:
        store = StateStore(self.path)
        record = mapping_record(required_laps=4)
        entry = pending_entry()

        store.put_mapping(record)
        store.add_pending(entry)
        reloaded = StateStore(self.path)

        self.assertEqual(reloaded.get_mapping(ASSIGNMENT_ID), record)
        self.assertEqual(reloaded.pending_entries(), (entry,))

    def test_byte_stability_across_reload(self) -> None:
        body = '{"name":"Müller","rows":[]}'.encode("utf-8")
        store = StateStore(self.path)
        store.add_pending(pending_entry(body=body))

        reloaded = StateStore(self.path)

        self.assertEqual(reloaded.pending_entries()[0].body, body)

    def test_missing_file_starts_empty_and_save_creates_it(self) -> None:
        store = StateStore(self.path)

        self.assertEqual(store.pending_entries(), ())
        self.assertIsNone(store.get_mapping(ASSIGNMENT_ID))
        store.save()
        self.assertTrue(self.path.exists())

    def test_token_is_never_written(self) -> None:
        token = "tmg_" + "a" * 32
        store = StateStore(self.path)
        store.put_mapping(mapping_record())
        store.add_pending(pending_entry())

        self.assertNotIn(token, self.path.read_text(encoding="utf-8"))
        self.assertNotIn("tmg_", self.path.read_text(encoding="utf-8"))


class MappingTests(StateStoreTestCase):
    def test_mapping_for_heat_returns_most_recent_match(self) -> None:
        store = StateStore(self.path)
        first = mapping_record(heat_id=5)
        second = mapping_record(assignment_id=OTHER_ASSIGNMENT_ID, heat_id=5)

        store.put_mapping(first)
        store.put_mapping(second)

        self.assertEqual(store.mapping_for_heat(5), second)
        self.assertIsNone(store.mapping_for_heat(6))

    def test_mark_reported_is_idempotent(self) -> None:
        store = StateStore(self.path)
        store.put_mapping(mapping_record())

        self.assertTrue(store.mark_reported(ASSIGNMENT_ID, 7))
        self.assertFalse(store.mark_reported(ASSIGNMENT_ID, 7))
        self.assertEqual(
            StateStore(self.path).get_mapping(ASSIGNMENT_ID).reported_saved_race_ids, (7,)
        )

    def test_mark_reported_without_mapping_returns_false(self) -> None:
        store = StateStore(self.path)

        self.assertFalse(store.mark_reported(ASSIGNMENT_ID, 7))


class PendingTests(StateStoreTestCase):
    def test_confirm_and_drop_remove_entries(self) -> None:
        store = StateStore(self.path)
        first = pending_entry("fpvoo-%s-1" % ASSIGNMENT_ID)
        second = pending_entry("fpvoo-%s-2" % ASSIGNMENT_ID)
        store.add_pending(first)
        store.add_pending(second)

        self.assertTrue(store.confirm_pending(first.idempotency_key))
        self.assertTrue(store.drop_pending(second.idempotency_key))
        self.assertEqual(store.pending_entries(), ())
        self.assertFalse(store.confirm_pending(first.idempotency_key))

    def test_existing_key_keeps_the_first_body_bytes(self) -> None:
        store = StateStore(self.path)
        original = pending_entry(body=b'{"first":1}')
        replacement = pending_entry(body=b'{"second":2}')

        self.assertTrue(store.add_pending(original))
        self.assertFalse(store.add_pending(replacement))

        self.assertEqual(store.pending_entries()[0].body, b'{"first":1}')
        self.assertEqual(StateStore(self.path).pending_entries()[0].body, b'{"first":1}')

    def test_blocked_entry_is_hidden_and_round_trips(self) -> None:
        store = StateStore(self.path)
        entry = pending_entry()
        store.add_pending(entry)

        self.assertTrue(store.block_pending(entry.idempotency_key, "HTTP_400_VALIDATION_FAILED"))
        self.assertEqual(store.pending_entries(), ())
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(
            raw["pending"][entry.idempotency_key]["blockedReason"],
            "HTTP_400_VALIDATION_FAILED",
        )
        self.assertEqual(StateStore(self.path).pending_entries(), ())
        self.assertFalse(store.block_pending("fpvoo-missing", "HTTP_400"))


class AtomicWriteTests(StateStoreTestCase):
    def test_write_leaves_no_temporary_file(self) -> None:
        store = StateStore(self.path)
        store.put_mapping(mapping_record())

        self.assertEqual([entry.name for entry in self.path.parent.iterdir()], ["state.json"])

    def test_failed_replace_keeps_the_previous_file(self) -> None:
        store = StateStore(self.path)
        store.put_mapping(mapping_record())
        original = self.path.read_bytes()

        with mock.patch("fpvoo_timing.state.os.replace", side_effect=OSError("boom")):
            with self.assertRaises(StateError) as raised:
                store.put_mapping(mapping_record(assignment_id=OTHER_ASSIGNMENT_ID))

        self.assertEqual(raised.exception.code, "STATE_WRITE_FAILED")
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual([entry.name for entry in self.path.parent.iterdir()], ["state.json"])
        reloaded = StateStore(self.path)
        self.assertIsNotNone(reloaded.get_mapping(ASSIGNMENT_ID))
        self.assertIsNone(reloaded.get_mapping(OTHER_ASSIGNMENT_ID))


class CorruptStateTests(StateStoreTestCase):
    def test_invalid_json_raises_state_error(self) -> None:
        self.path.write_text("{", encoding="utf-8")

        with self.assertRaises(StateError) as raised:
            StateStore(self.path)

        self.assertEqual(raised.exception.code, "STATE_CORRUPT")

    def test_empty_file_raises_state_error(self) -> None:
        self.path.write_text("   ", encoding="utf-8")

        with self.assertRaises(StateError) as raised:
            StateStore(self.path)

        self.assertEqual(raised.exception.code, "STATE_CORRUPT")

    def test_unsupported_version_raises_state_error(self) -> None:
        self.path.write_text(json.dumps({"version": 2, "mappings": {}, "pending": {}}),
                             encoding="utf-8")

        with self.assertRaises(StateError) as raised:
            StateStore(self.path)

        self.assertEqual(raised.exception.code, "STATE_UNSUPPORTED")

    def test_corrupt_record_raises_state_error(self) -> None:
        self.path.write_text(json.dumps({
            "version": 1,
            "mappings": {ASSIGNMENT_ID: {"runId": "x"}},
            "pending": {},
        }), encoding="utf-8")

        with self.assertRaises(StateError) as raised:
            StateStore(self.path)

        self.assertEqual(raised.exception.code, "STATE_CORRUPT")


if __name__ == "__main__":
    unittest.main()
