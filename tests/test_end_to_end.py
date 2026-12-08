"""End-to-end scenarios for the FPVOOE bridge against the strict mock server."""

from __future__ import annotations

import json
import logging
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
import uuid
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from fake_rh import FakeRH  # noqa: E402
from mock_timing_server import MockTimingServer  # noqa: E402

from fpvoo_timing.plugin import Plugin  # noqa: E402

REPO_ROOT = TESTS_DIR.parent
LINEUP_HASH = "sha256:" + "a" * 64
PROVIDER_ID = "9f9f9f9f-9999-4999-8999-999999999999"
RACE_ID = "8e8e8e8e-8888-4888-8888-888888888888"
COMMUNITY_ID = "7d7d7d7d-7777-4777-8777-777777777777"

AID_B = "0b000000-0000-4000-8000-00000000000b"
RID_B = "b1b1b1b1-2222-4222-8222-bbbbbbbbbbbb"
AID_C = "0c000000-0000-4000-8000-00000000000c"
RID_C = "c1c1c1c1-3333-4333-8333-cccccccccccc"
AID_D = "0d000000-0000-4000-8000-00000000000d"
RID_D = "d1d1d1d1-4444-4444-8444-dddddddddddd"
AID_E = "0e000000-0000-4000-8000-00000000000e"
RID_E = "e1e1e1e1-5555-4555-8555-eeeeeeeeeeee"
AID_F = "0f000000-0000-4000-8000-00000000000f"
RID_F = "f1f1f1f1-6666-4666-8666-ffffffffffff"
AID_H = "1a000000-0000-4000-8000-00000000000a"
RID_H = "a1a1a1a1-7777-4777-8777-aaaaaaaaaaaa"
AID_G = "07000000-0000-4000-8000-000000000007"
RID_G = "71717171-8888-4888-8888-777777777777"
AID_I = "09000000-0000-4000-8000-000000000009"
RID_I = "91919191-9999-4999-8999-999999999999"
AID_J = "0c000000-0000-4000-8000-00000000000a"
RID_J = "c2c2c2c2-aaaa-4aaa-8aaa-cccccccccccc"
AID_K = "0d000000-0000-4000-8000-00000000000a"
RID_K = "d2d2d2d2-bbbb-4bbb-8bbb-dddddddddddd"

SLOT_PROFILES = (
    ("aa000001-0000-4000-8000-000000000001", "Alpha", 1, 5658),
    ("bb000002-0000-4000-8000-000000000002", "Bravo", 3, 5732),
    ("cc000003-0000-4000-8000-000000000003", "Charlie", 6, 5843),
    ("dd000004-0000-4000-8000-000000000004", "Delta", 8, 5917),
)
TOP_LEVEL_KEYS = {"protocolVersion", "assignmentId", "lineupHash", "measuredAt", "rows"}
ROW_KEYS = {
    "slot",
    "pilotProfileId",
    "lapTimesMs",
    "totalTimeMs",
    "holeshotMs",
    "declaredPosition",
    "declaredStatus",
    "reason",
}


def four_pilot_laps() -> dict:
    return {
        0: [(100, 1000), (200, 2000), (300, 3000), (400, 4000)],
        1: [(300, 1000), (400, 2000), (500, 3000), (600, 4000)],
        2: [(500, 1000), (600, 2000), (700, 3000), (800, 4000)],
        3: [(700, 1000), (800, 2000), (900, 3000), (1000, 4000)],
    }


class EndToEndTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path = Path(self._tmp.name)
        self.state_path = self.tmp_path / "state.json"
        self.server = MockTimingServer()
        self.server.start()
        self.rh = FakeRH(node_count=8)
        self.rh.config.set("FPVOOE", "fpvoo_base_url", self.server.base_url)
        self.rh.config.set("SECRETS", "fpvoo_token", self.server.token)
        self.rh.config.set("FPVOOE", "fpvoo_poll_interval_s", 1)
        self.rh.config.set("FPVOOE", "fpvoo_enabled", 1)
        self.plugin: Optional[Plugin] = None
        self.logger: Optional[logging.Logger] = None
        self.monotonic_value = 0.0

    def tearDown(self) -> None:
        if self.plugin is not None:
            self.plugin.stop()
        self.server.stop()

    def _monotonic(self) -> float:
        return self.monotonic_value

    def _start_plugin(self, qa_dir: Optional[Path] = None) -> Plugin:
        log_path = qa_dir / "plugin.log" if qa_dir is not None else self.tmp_path / "plugin.log"
        logger = logging.getLogger("fpvoo_timing.e2e.%s" % uuid.uuid4().hex[:10])
        logger.setLevel(logging.DEBUG)
        logger.propagate = False
        handler = logging.FileHandler(log_path, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
        self.addCleanup(handler.close)
        self.addCleanup(logger.removeHandler, handler)
        self.logger = logger
        self.plugin = Plugin(
            self.rh,
            assign_method="assign",
            heat_advance_none="none",
            state_path=self.state_path,
            logger=logger,
            monotonic=self._monotonic,
        )
        return self.plugin

    def _assignment(
        self, assignment_id: str, run_id: str, heat_number: int = 7, laps_per_heat: int = 3
    ) -> dict:
        return {
            "protocolVersion": 1,
            "assignmentId": assignment_id,
            "runId": run_id,
            "providerId": PROVIDER_ID,
            "expiresAt": "2026-12-08T12:00:00+00:00",
            "race": {"raceId": RACE_ID, "communityId": COMMUNITY_ID, "name": "Harness Cup"},
            "heat": {
                "heatId": "6f6f6f6f-6666-4666-8666-666666666666",
                "heatNumber": heat_number,
                "roundName": "Round 1",
                "bracketType": "winners",
                "format": {"lapsPerHeat": laps_per_heat, "maxPilots": 4},
            },
            "lineupHash": LINEUP_HASH,
            "slots": [
                {
                    "slot": index,
                    "pilotProfileId": profile,
                    "displayName": name,
                    "channel": channel,
                    "band": "R",
                    "frequencyMHz": frequency,
                }
                for index, (profile, name, channel, frequency) in enumerate(SLOT_PROFILES)
            ],
            "onDeck": None,
        }

    def _raceclass(self, name: str):
        matches = [item for item in self.rh.db.raceclasses if item.name == name]
        self.assertEqual(len(matches), 1, "raceclass %s" % name)
        return matches[0]

    def _only_heat(self, name: str):
        matches = [heat for heat in self.rh.db.heats if heat.name == name]
        self.assertEqual(len(matches), 1, "heat %s" % name)
        return matches[0]

    def _evidence_requests(self, assignment_id: str) -> list:
        path = "/api/timing/v1/assignments/%s/evidence" % assignment_id
        return [request for request in self.server.requests if request["path"] == path]

    def _get_json(self, path: str) -> dict:
        with urllib.request.urlopen(self.server.base_url + path, timeout=5) as response:
            self.assertEqual(response.status, 200)
            return json.loads(response.read().decode("utf-8"))

    def _post_evidence(self, assignment_id: str, payload: object, key: str):
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        request = urllib.request.Request(
            self.server.base_url + "/api/timing/v1/assignments/%s/evidence" % assignment_id,
            data=data,
            method="POST",
            headers={
                "Authorization": "Bearer " + self.server.token,
                "Content-Type": "application/json",
                "Idempotency-Key": key,
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read().decode("utf-8"))

    def _assert_no_null(self, value: object) -> None:
        if value is None:
            self.fail("payload contains null")
        if isinstance(value, dict):
            for child in value.values():
                self._assert_no_null(child)
        elif isinstance(value, list):
            for child in value:
                self._assert_no_null(child)

    def test_a_no_assignment_returns_204(self) -> None:
        self._start_plugin()

        self.plugin.poll_once()

        self.assertEqual(len(self.server.requests), 1)
        request = self.server.requests[0]
        self.assertEqual(request["method"], "GET")
        self.assertEqual(request["path"], "/api/timing/v1/assignments/next")
        self.assertEqual(request["response_status"], 204)
        self.assertEqual(self.rh.db.heats, [])
        self.assertEqual(self.rh.db.raceclasses, [])

    def test_b_happy_path_provision_ack_and_evidence(self) -> None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        qa_dir = REPO_ROOT / "qa" / stamp
        qa_dir.mkdir(parents=True, exist_ok=True)
        self.server.push_assignment(self._assignment(AID_B, RID_B))
        self._start_plugin(qa_dir=qa_dir)

        self.plugin.poll_once()

        heat_name = "FPVOOE 7 %s" % RID_B[:8]
        raceclass = self._raceclass("FPVOOE")
        heat = self._only_heat(heat_name)
        self.assertEqual(heat.class_id, raceclass.id)
        self.assertEqual(len(self.rh.db.heats), 1)

        callsigns = {pilot.callsign for pilot in self.rh.db.pilots}
        self.assertEqual(len(self.rh.db.pilots), 4)
        self.assertEqual(callsigns, {"FRM-" + profile[:8] for profile, _, _, _ in SLOT_PROFILES})
        slots = {slot.node_index: slot for slot in self.rh.heat_slots(heat.id)}
        self.assertEqual(len(slots), 8)
        for index, (profile, _, _, _) in enumerate(SLOT_PROFILES):
            pilot = next(p for p in self.rh.db.pilots if p.callsign == "FRM-" + profile[:8])
            self.assertEqual(slots[index].pilot_id, pilot.id)
        for index in range(4, 8):
            self.assertIsNone(slots[index].pilot_id)

        frequencies = self.rh.active_frequencies()
        self.assertEqual(frequencies["f"][:4], [5658, 5732, 5843, 5917])
        self.assertEqual(frequencies["b"][:4], ["R", "R", "R", "R"])
        self.assertEqual(frequencies["c"][:4], [1, 3, 6, 8])
        self.assertEqual(self.rh.ui.broadcast_count, 1)
        self.assertEqual(self.rh.ui.pilot_broadcast_count, 1)
        self.assertEqual(self.rh.ui.raceclass_broadcast_count, 1)

        acks = [request for request in self.server.requests if request["path"].endswith("/ack")]
        self.assertEqual(len(acks), 1)
        self.assertEqual(acks[0]["response_status"], 200)
        self.assertEqual(acks[0]["body_json"]["status"], "provisioned")
        self.assertEqual(len(acks[0]["body_json"]["seats"]), 4)
        self.assertEqual(
            [seat["slot"] for seat in acks[0]["body_json"]["seats"]], [0, 1, 2, 3]
        )
        self.assertEqual(acks[0]["body_json"]["externalHeatId"], str(heat.id))

        race_id = self.rh.save_race(heat.id, four_pilot_laps())
        self.plugin.on_laps_save({"race_id": race_id})

        evidence = self._evidence_requests(AID_B)
        self.assertEqual(len(evidence), 1)
        request = evidence[0]
        self.assertEqual(request["response_status"], 202)
        self.assertEqual(request["method"], "POST")
        self.assertEqual(request["headers"]["idempotency-key"], "fpvoo-%s-%s" % (AID_B, race_id))
        payload = request["body_json"]
        self.assertLessEqual(set(payload), TOP_LEVEL_KEYS)
        self.assertEqual(payload["protocolVersion"], 1)
        self.assertEqual(payload["assignmentId"], AID_B)
        self.assertEqual(payload["lineupHash"], LINEUP_HASH)
        self.assertIn("measuredAt", payload)
        self.assertEqual([row["slot"] for row in payload["rows"]], [0, 1, 2, 3])
        self.assertEqual(len(payload["rows"]), 4)
        for row in payload["rows"]:
            self.assertLessEqual(set(row), ROW_KEYS)
        self._assert_no_null(payload)
        self.assertEqual(payload["rows"], [
            {"slot": 0, "lapTimesMs": [200, 300, 400], "totalTimeMs": 1000,
             "holeshotMs": 100, "declaredPosition": 1, "declaredStatus": "finished"},
            {"slot": 1, "lapTimesMs": [400, 500, 600], "totalTimeMs": 1800,
             "holeshotMs": 300, "declaredPosition": 2, "declaredStatus": "finished"},
            {"slot": 2, "lapTimesMs": [600, 700, 800], "totalTimeMs": 2600,
             "holeshotMs": 500, "declaredPosition": 3, "declaredStatus": "finished"},
            {"slot": 3, "lapTimesMs": [800, 900, 1000], "totalTimeMs": 3400,
             "holeshotMs": 700, "declaredPosition": 4, "declaredStatus": "finished"},
        ])

        receipt = self._get_json("/api/timing/v1/assignments/" + AID_B)
        self.assertEqual(receipt["state"], "open")
        self.assertEqual(receipt["review"]["state"], "candidate")
        self.assertFalse(receipt["review"]["needsDecision"])
        self.assertEqual(
            receipt["review"]["evidenceId"], request["response_json"]["evidenceId"]
        )
        meta = self._get_json("/api/timing/v1/meta")
        self.assertEqual(meta["protocolVersion"], 1)
        self.assertIn("features", meta)
        self.assertIn("limits", meta)
        self.assertIn("provider", meta)
        self.assertIn("serverTime", meta)

        requests_path = self.server.write_requests_jsonl(qa_dir / "requests.jsonl")
        log_path = qa_dir / "plugin.log"
        self.assertTrue(log_path.exists())
        print("happy path requests.jsonl: %s" % requests_path.resolve())
        print("happy path plugin.log: %s" % log_path.resolve())

    def test_c_retry_keeps_body_and_key_then_delivers(self) -> None:
        self.server.push_assignment(self._assignment(AID_C, RID_C, heat_number=5))
        qa_dir = REPO_ROOT / "qa" / ("retry-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
        qa_dir.mkdir(parents=True, exist_ok=True)
        self._start_plugin(qa_dir=qa_dir)
        self.plugin.poll_once()
        heat = self._only_heat("FPVOOE 5 %s" % RID_C[:8])

        race_id = self.rh.save_race(heat.id, four_pilot_laps())
        expected_key = "fpvoo-%s-%s" % (AID_C, race_id)
        self.server.fail_next_evidence(503, "UNAVAILABLE")

        self.plugin.on_laps_save({"race_id": race_id})

        evidence = self._evidence_requests(AID_C)
        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0]["response_status"], 503)
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(list(state["pending"]), [expected_key])
        self.assertEqual(state["pending"][expected_key]["idempotencyKey"], expected_key)
        (qa_dir / "state-after-503.json").write_text(
            self.state_path.read_text(encoding="utf-8"), encoding="utf-8"
        )

        self.plugin.deliver_pending()
        self.assertEqual(len(self._evidence_requests(AID_C)), 1)
        self.monotonic_value += 7.0
        self.plugin.deliver_pending()

        evidence = self._evidence_requests(AID_C)
        self.assertEqual(len(evidence), 2)
        self.assertEqual(evidence[0]["response_status"], 503)
        self.assertEqual(evidence[1]["response_status"], 202)
        self.assertEqual(evidence[0]["body_bytes"], evidence[1]["body_bytes"])
        self.assertEqual(evidence[0]["headers"]["idempotency-key"], expected_key)
        self.assertEqual(evidence[1]["headers"]["idempotency-key"], expected_key)
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["pending"], {})
        requests_path = self.server.write_requests_jsonl(qa_dir / "requests.jsonl")
        (qa_dir / "state.json").write_text(
            self.state_path.read_text(encoding="utf-8"), encoding="utf-8"
        )
        print("retry requests.jsonl: %s" % requests_path.resolve())
        print("retry state.json: %s" % (qa_dir / "state.json").resolve())

    def test_d_zero_pass_and_partial_rows(self) -> None:
        self.server.push_assignment(self._assignment(AID_D, RID_D, heat_number=3))
        qa_dir = REPO_ROOT / "qa" / ("edge-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
        qa_dir.mkdir(parents=True, exist_ok=True)
        self._start_plugin(qa_dir=qa_dir)
        self.plugin.poll_once()
        heat = self._only_heat("FPVOOE 3 %s" % RID_D[:8])

        race_id = self.rh.save_race(heat.id, {
            0: [(100, 1000), (200, 2000), (300, 3000), (400, 4000)],
            1: [(300, 1000), (400, 2000), (500, 3000), (600, 4000)],
            2: [],
            3: [(250, 1000), (350, 2000)],
        })
        self.plugin.on_laps_save({"race_id": race_id})

        evidence = self._evidence_requests(AID_D)
        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0]["response_status"], 202)
        rows = {row["slot"]: row for row in evidence[0]["body_json"]["rows"]}
        self.assertEqual(sorted(rows), [0, 1, 2, 3])

        zero_pass = rows[2]
        self.assertEqual(zero_pass["slot"], 2)
        self.assertEqual(zero_pass["lapTimesMs"], [])
        self.assertNotIn("totalTimeMs", zero_pass)
        self.assertNotIn("declaredStatus", zero_pass)
        self.assertNotIn("holeshotMs", zero_pass)
        self.assertLessEqual(set(zero_pass), {"slot", "lapTimesMs", "declaredPosition"})
        self.assertFalse({"totalTimeMs", "declaredStatus"} & set(zero_pass))
        if "declaredPosition" in zero_pass:
            self.assertEqual(zero_pass["declaredPosition"], 4)

        partial = rows[3]
        self.assertEqual(partial["lapTimesMs"], [350])
        self.assertEqual(partial["totalTimeMs"], 600)
        self.assertEqual(partial["holeshotMs"], 250)
        self.assertEqual(partial["declaredPosition"], 3)
        self.assertNotIn("declaredStatus", partial)
        self.assertNotEqual(partial.get("declaredStatus"), "finished")
        requests_path = self.server.write_requests_jsonl(qa_dir / "requests.jsonl")
        print("edge requests.jsonl: %s" % requests_path.resolve())

    def test_e_token_never_reaches_logs_state_or_requests(self) -> None:
        self.assertNotEqual(self.server.token, "")
        self.assertTrue(self.server.token.startswith("tmg_"))
        self.server.push_assignment(self._assignment(AID_E, RID_E, heat_number=2))
        self._start_plugin()

        with self.assertLogs(self.logger, level="DEBUG") as captured:
            self.plugin.poll_once()
            heat = self._only_heat("FPVOOE 2 %s" % RID_E[:8])
            race_id = self.rh.save_race(heat.id, four_pilot_laps())
            self.plugin.on_laps_save({"race_id": race_id})

        logged = "\n".join(captured.output)
        self.assertNotIn(self.server.token, logged)
        self.assertNotIn("tmg_", logged)
        state_text = self.state_path.read_text(encoding="utf-8")
        self.assertNotIn(self.server.token, state_text)
        self.assertNotIn("tmg_", state_text)
        recorded = json.dumps(self.server.requests, default=str)
        self.assertNotIn(self.server.token, recorded)
        self.assertNotIn("tmg_", recorded)
        for request in self.server.requests:
            self.assertIsInstance(request["headers"]["authorization"], bool)

    def test_f_mock_validator_rejects_malformed_evidence(self) -> None:
        self.server.push_assignment(self._assignment(AID_F, RID_F))
        valid = {
            "protocolVersion": 1,
            "assignmentId": AID_F,
            "lineupHash": LINEUP_HASH,
            "rows": [{"slot": index, "lapTimesMs": []} for index in range(4)],
        }
        unknown_field = deepcopy(valid)
        unknown_field["unexpected"] = True
        null_value = deepcopy(valid)
        null_value["rows"][0] = {"slot": 0, "totalTimeMs": None}
        missing_identifier = deepcopy(valid)
        missing_identifier["rows"][0] = {"lapTimesMs": []}
        dsq_without_reason = deepcopy(valid)
        dsq_without_reason["rows"][0] = {"slot": 0, "lapTimesMs": [], "declaredStatus": "dsq"}
        duplicate_slot = deepcopy(valid)
        duplicate_slot["rows"][1] = {"slot": 0, "lapTimesMs": []}
        token_in_reason = deepcopy(valid)
        token_in_reason["rows"][0] = {
            "slot": 0,
            "lapTimesMs": [],
            "declaredStatus": "dsq",
            "reason": "timing token tmg_" + "a" * 40,
        }
        malformed = (
            ("unknown", unknown_field, "fpvoo-%s-bad-unknown" % AID_F),
            ("null", null_value, "fpvoo-%s-bad-null" % AID_F),
            ("missing-slot", missing_identifier, "fpvoo-%s-bad-missing" % AID_F),
            ("dsq-without-reason", dsq_without_reason, "fpvoo-%s-bad-dsq" % AID_F),
            ("duplicate-slot", duplicate_slot, "fpvoo-%s-bad-duplicate" % AID_F),
            ("token-in-reason", token_in_reason, "fpvoo-%s-bad-secret" % AID_F),
        )

        for label, payload, key in malformed:
            with self.subTest(case=label):
                status, body = self._post_evidence(AID_F, payload, key)
                self.assertEqual(status, 400, label)
                self.assertEqual(body["code"], "VALIDATION_FAILED")

        self.server.push_assignment(self._assignment(AID_K, RID_K))
        all_unobserved = {
            "protocolVersion": 1,
            "assignmentId": AID_K,
            "lineupHash": LINEUP_HASH,
            "rows": [],
            "unobservedSlots": [0, 1, 2, 3],
        }
        status, body = self._post_evidence(
            AID_K, all_unobserved, "fpvoo-%s-all-unobserved" % AID_K
        )
        self.assertEqual(status, 202)
        self.assertEqual(body["state"], "candidate")

        key = "fpvoo-%s-valid-key" % AID_F
        status, body = self._post_evidence(AID_F, valid, key)
        self.assertEqual(status, 202)
        self.assertEqual(body["state"], "candidate")
        evidence_id = body["evidenceId"]

        status, body = self._post_evidence(AID_F, valid, key)
        self.assertEqual(status, 202)
        self.assertEqual(body["evidenceId"], evidence_id)

        changed = deepcopy(valid)
        changed["rows"][0] = {"slot": 0, "lapTimesMs": [100]}
        status, body = self._post_evidence(AID_F, changed, key)
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "IDEMPOTENCY_MISMATCH")

        status, body = self._post_evidence(AID_F, valid, "fpvoo-%s-other-key" % AID_F)
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "EVIDENCE_ALREADY_EXISTS")

    def test_h_first_lap_format_keeps_all_crossings_as_laps(self) -> None:
        self.server.push_assignment(self._assignment(AID_H, RID_H, heat_number=9))
        qa_dir = REPO_ROOT / "qa" / (
            "first-lap-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        )
        qa_dir.mkdir(parents=True, exist_ok=True)
        self._start_plugin(qa_dir=qa_dir)
        self.plugin.poll_once()
        heat = self._only_heat("FPVOOE 9 %s" % RID_H[:8])

        race_id = self.rh.save_race(heat.id, four_pilot_laps(), first_lap_start=True)
        self.plugin.on_laps_save({"race_id": race_id})

        evidence = self._evidence_requests(AID_H)
        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0]["response_status"], 202)
        row = evidence[0]["body_json"]["rows"][0]
        self.assertEqual(row["lapTimesMs"], [100, 200, 300, 400])
        self.assertNotIn("holeshotMs", row)
        self.assertEqual(row["totalTimeMs"], 1000)
        self.assertEqual(row["declaredPosition"], 1)
        self.assertEqual(row["declaredStatus"], "finished")
        requests_path = self.server.write_requests_jsonl(qa_dir / "requests.jsonl")
        print("first-lap requests.jsonl: %s" % requests_path.resolve())

    def test_g_rejected_body_is_blocked_not_dropped(self) -> None:
        self.server.push_assignment(self._assignment(AID_G, RID_G, heat_number=4))
        qa_dir = REPO_ROOT / "qa" / (
            "blocked-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        )
        qa_dir.mkdir(parents=True, exist_ok=True)
        self._start_plugin(qa_dir=qa_dir)
        self.plugin.poll_once()
        heat = self._only_heat("FPVOOE 4 %s" % RID_G[:8])
        race_id = self.rh.save_race(heat.id, four_pilot_laps())
        self.server.fail_next_evidence(400, "VALIDATION_FAILED")

        self.plugin.on_laps_save({"race_id": race_id})

        evidence = self._evidence_requests(AID_G)
        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0]["response_status"], 400)
        key = "fpvoo-%s-%s" % (AID_G, race_id)
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertIn(key, state["pending"])
        self.assertEqual(state["pending"][key]["blockedReason"], "HTTP_400_VALIDATION_FAILED")

        self.monotonic_value += 60.0
        self.plugin.deliver_pending()
        self.assertEqual(len(self._evidence_requests(AID_G)), 1)
        self.server.write_requests_jsonl(qa_dir / "requests.jsonl")
        (qa_dir / "state.json").write_text(
            self.state_path.read_text(encoding="utf-8"), encoding="utf-8"
        )
        print("blocked state.json: %s" % (qa_dir / "state.json").resolve())

    def test_i_saved_heat_is_not_reused_after_state_loss(self) -> None:
        self.server.push_assignment(self._assignment(AID_I, RID_I, heat_number=11))
        self._start_plugin()
        self.plugin.poll_once()
        base_name = "FPVOOE 11 %s" % RID_I[:8]
        heat = self._only_heat(base_name)
        old_slots = {slot.node_index: slot.pilot_id for slot in self.rh.heat_slots(heat.id)}
        self.rh.save_race(heat.id, four_pilot_laps())

        second = Plugin(
            self.rh,
            assign_method="assign",
            heat_advance_none="none",
            state_path=self.tmp_path / "state-second.json",
            logger=self.logger,
            monotonic=self._monotonic,
        )
        second.poll_once()

        self.assertEqual(
            sorted(item.name for item in self.rh.db.heats), [base_name, base_name + " #2"]
        )
        self.assertEqual(
            {slot.node_index: slot.pilot_id for slot in self.rh.heat_slots(heat.id)},
            old_slots,
        )
        second.stop()

    def test_j_rejected_ack_is_terminal(self) -> None:
        self.server.push_assignment(self._assignment(AID_J, RID_J, heat_number=12))
        self._start_plugin()
        self.server.fail_next_ack(409, "ASSIGNMENT_SUPERSEDED")
        self.plugin.poll_once()

        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertIn(AID_J, state["mappings"])
        self.assertIn("ACK_REJECTED", state["mappings"][AID_J]["failedReason"])
        heats = len(self.rh.db.heats)
        acks = len([r for r in self.server.requests if r["path"].endswith("/ack")])

        self.plugin.poll_once()

        self.assertEqual(len(self.rh.db.heats), heats)
        self.assertEqual(len([r for r in self.server.requests if r["path"].endswith("/ack")]), acks)

    def test_k_corrupt_state_disables_bridge_without_crashing(self) -> None:
        self.state_path.write_text("{", encoding="utf-8")
        logger = logging.getLogger("fpvoo_timing.e2e.corrupt.%s" % uuid.uuid4().hex[:8])
        logger.setLevel(logging.DEBUG)
        logger.propagate = False

        with self.assertLogs(logger, level="ERROR") as captured:
            plugin = Plugin(
                self.rh,
                assign_method="assign",
                heat_advance_none="none",
                state_path=self.state_path,
                logger=logger,
                monotonic=self._monotonic,
            )
            plugin.poll_once()

        self.assertEqual(self.server.requests, [])
        self.assertIn("state file unusable", "\n".join(captured.output))


if __name__ == "__main__":
    unittest.main()
