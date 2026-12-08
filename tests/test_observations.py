"""Tests for deriving slot observations from RotorHazard records."""

from __future__ import annotations

import logging
import unittest

from fpvoo_timing.observations import (
    ObservationError,
    RhLap,
    RhPilotRun,
    RhResultRow,
    is_first_lap_start,
    observations_from_race,
)
from fpvoo_timing.state import MappingSlot

LOGGER = logging.getLogger("tests.observations")


def mapping(slot: int, pilot_id: int = 100, node: int = None) -> MappingSlot:
    return MappingSlot(
        slot=slot,
        pilot_profile_id="profile-%s" % slot,
        rh_pilot_id=pilot_id,
        node_index=slot if node is None else node,
    )


def run(node: int, laps: list, pilot_id: int = 100) -> RhPilotRun:
    return RhPilotRun(run_id=1, node_index=node, pilot_id=pilot_id, laps=tuple(laps))


def lap(stamp: int, millis: int, deleted: bool = False) -> RhLap:
    return RhLap(lap_time_ms=millis, lap_time_stamp=stamp, deleted=deleted)


def result(position: object, pilot_id: int = 100, node: int = 0) -> RhResultRow:
    return RhResultRow(pilot_id=pilot_id, node=node, laps=3, total_time_raw=1000, position=position)


class StandardStartTests(unittest.TestCase):
    def test_sorts_by_stamp_and_derives_holeshot_laps_and_total(self) -> None:
        laps = [lap(1000, 100), lap(4000, 400), lap(2000, 200), lap(3000, 300)]

        observations = observations_from_race(
            [mapping(0)], [run(0, laps)], [result(1)], False, 3, LOGGER
        )

        observation = observations[0]
        self.assertEqual(observation.holeshot_ms, 100)
        self.assertEqual(observation.lap_times_ms, (200, 300, 400))
        self.assertEqual(observation.total_time_ms, 1000)
        self.assertEqual(observation.declared_position, 1)
        self.assertEqual(observation.declared_status, "finished")

    def test_partial_laps_do_not_declare_finished(self) -> None:
        laps = [lap(1000, 100), lap(2000, 200), lap(3000, 300)]

        observation = observations_from_race(
            [mapping(0)], [run(0, laps)], [result(2)], False, 3, LOGGER
        )[0]

        self.assertEqual(observation.lap_times_ms, (200, 300))
        self.assertEqual(observation.total_time_ms, 600)
        self.assertIsNone(observation.declared_status)

    def test_invalid_lap_omits_times_but_keeps_position(self) -> None:
        laps = [lap(1000, 100), lap(2000, 700000), lap(3000, 200)]

        observation = observations_from_race(
            [mapping(0)], [run(0, laps)], [result(2)], False, 3, LOGGER
        )[0]

        self.assertIsNone(observation.lap_times_ms)
        self.assertIsNone(observation.total_time_ms)
        self.assertIsNone(observation.holeshot_ms)
        self.assertEqual(observation.declared_position, 2)
        self.assertIsNone(observation.declared_status)

    def test_non_positive_lap_omits_times(self) -> None:
        laps = [lap(1000, 0), lap(2000, 200)]

        observation = observations_from_race(
            [mapping(0)], [run(0, laps)], [], False, 3, LOGGER
        )[0]

        self.assertIsNone(observation.lap_times_ms)
        self.assertIsNone(observation.total_time_ms)

    def test_more_than_required_plus_one_laps_are_truncated_with_warning(self) -> None:
        laps = [lap(index * 1000, index * 100) for index in range(1, 7)]

        with self.assertLogs(LOGGER, level="WARNING") as captured:
            observation = observations_from_race(
                [mapping(0)], [run(0, laps)], [], True, 3, LOGGER
            )[0]

        self.assertEqual(len(observation.lap_times_ms), 4)
        self.assertEqual(observation.total_time_ms, 1000)
        self.assertEqual(observation.declared_status, "finished")
        self.assertIn("produced 6 crossings", captured.output[0])

    def test_standard_start_keeps_holeshot_plus_four_laps(self) -> None:
        laps = [lap(index * 1000, index * 100) for index in range(1, 7)]

        with self.assertLogs(LOGGER, level="WARNING") as captured:
            observation = observations_from_race(
                [mapping(0)], [run(0, laps)], [], False, 3, LOGGER
            )[0]

        self.assertEqual(observation.holeshot_ms, 100)
        self.assertEqual(observation.lap_times_ms, (200, 300, 400, 500))
        self.assertEqual(observation.total_time_ms, 1500)
        self.assertEqual(observation.declared_status, "finished")
        self.assertIn("produced 6 crossings", captured.output[0])


class FirstLapStartTests(unittest.TestCase):
    def test_all_crossings_are_laps_without_holeshot(self) -> None:
        laps = [lap(3000, 300), lap(1000, 100), lap(2000, 200)]

        observation = observations_from_race(
            [mapping(0)], [run(0, laps)], [result(1)], True, 3, LOGGER
        )[0]

        self.assertIsNone(observation.holeshot_ms)
        self.assertEqual(observation.lap_times_ms, (100, 200, 300))
        self.assertEqual(observation.total_time_ms, 600)
        self.assertEqual(observation.declared_status, "finished")


class EmptyAndMissingTests(unittest.TestCase):
    def test_pilot_without_run_is_unobserved_with_position(self) -> None:
        observations = observations_from_race(
            [mapping(1, pilot_id=101, node=1)], [],
            [result(3, pilot_id=101, node=1)], False, 3, LOGGER,
        )

        self.assertFalse(observations[0].observed)
        self.assertIsNone(observations[0].lap_times_ms)
        self.assertIsNone(observations[0].total_time_ms)
        self.assertEqual(observations[0].declared_position, 3)

    def test_run_without_laps_is_a_zero_pass(self) -> None:
        observation = observations_from_race(
            [mapping(0)], [run(0, [])], [], False, 3, LOGGER
        )[0]

        self.assertTrue(observation.observed)
        self.assertEqual(observation.lap_times_ms, ())
        self.assertIsNone(observation.total_time_ms)

    def test_pilot_with_only_deleted_laps_is_a_zero_pass(self) -> None:
        laps = [lap(1000, 100, deleted=True), lap(2000, 200, deleted=True)]

        observation = observations_from_race(
            [mapping(0)], [run(0, laps)], [], False, 3, LOGGER
        )[0]

        self.assertEqual(observation.lap_times_ms, ())
        self.assertIsNone(observation.total_time_ms)

    def test_every_mapping_slot_is_present_in_slot_order(self) -> None:
        observations = observations_from_race(
            [mapping(1, pilot_id=101, node=1), mapping(0)], [], [], False, 3, LOGGER
        )

        self.assertEqual([observation.slot for observation in observations], [0, 1])
        self.assertFalse(observations[0].observed)
        self.assertIsNone(observations[0].lap_times_ms)

    def test_result_row_falls_back_to_node_match(self) -> None:
        observation = observations_from_race(
            [mapping(0, pilot_id=100, node=0)], [],
            [result(2, pilot_id=999, node=0)], False, 3, LOGGER,
        )[0]

        self.assertEqual(observation.declared_position, 2)


class DeclaredPositionTests(unittest.TestCase):
    def test_positions_outside_one_to_four_are_omitted(self) -> None:
        for position in (0, 5, -1, None, "2", True):
            with self.subTest(position=position):
                observation = observations_from_race(
                    [mapping(0)], [], [result(position)], False, 3, LOGGER
                )[0]
                self.assertIsNone(observation.declared_position)

    def test_position_four_is_kept(self) -> None:
        observation = observations_from_race(
            [mapping(0)], [], [result(4)], False, 3, LOGGER
        )[0]

        self.assertEqual(observation.declared_position, 4)


class FirstLapBehaviorTests(unittest.TestCase):
    def test_integer_one_is_first_lap(self) -> None:
        self.assertTrue(is_first_lap_start(1))

    def test_other_integer_values_are_not_first_lap(self) -> None:
        for behavior in (0, 2, -1, None, "normal", True, False):
            with self.subTest(behavior=behavior):
                self.assertFalse(is_first_lap_start(behavior))

    def test_legacy_string_is_accepted(self) -> None:
        self.assertTrue(is_first_lap_start(" first_lap "))


class InputValidationTests(unittest.TestCase):
    def test_negative_required_laps_is_rejected(self) -> None:
        with self.assertRaises(ObservationError) as raised:
            observations_from_race([], [], [], False, -1, LOGGER)

        self.assertEqual(raised.exception.code, "INVALID_REQUIRED_LAPS")


if __name__ == "__main__":
    unittest.main()
