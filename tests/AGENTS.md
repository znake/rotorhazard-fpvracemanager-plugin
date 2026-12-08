# tests — stdlib-only contract harness

Earned its file: distinct domain (score 4: 6 files, 109 top-level symbols, 100%
code) — half the repo's bytes are here, and the mock encodes a contract no
parent line can carry.

## OVERVIEW
62 `unittest` cases across four modules, graded against two in-repo doubles:
`FakeRH` (RotorHazard) and `MockTimingServer` (strict Timing API v1).

## WHERE TO LOOK
| Task | File |
|---|---|
| Wire envelope, key, sparse rows | `test_evidence.py` |
| Holeshot/FIRST_LAP, truncation, limits | `test_observations.py` |
| State round-trip, atomic write, corrupt input | `test_state.py` |
| Provision -> ack -> evidence, retry, token hygiene | `test_end_to_end.py` |
| Server contract, replay registry, failure injection | `mock_timing_server.py` |
| RHAPI subset (db/race/ui/config/events) | `fake_rh.py` |

## COMMANDS
```bash
python3 -m unittest discover -s tests -v          # all 62, from the repo root
python3 -m unittest discover -s tests -p 'test_state.py' -v
```

## CONVENTIONS
- Class per scenario (`RoundTripTests`, `HappyPathTests`); e2e methods are
  ordered `test_a_..` to `test_k_..` and each is self-contained.
- Builders live at module top (`mapping_record`, `pending_entry`, `mapping`,
  `four_pilot_laps`, `assignment_payload`), never inside tests.
- Assertions compare explicit key sets (`TOP_LEVEL_KEYS`, `ROW_KEYS`) rather
  than subsets; `test_evidence.py` has `_assert_no_none` for the no-null rule.
- e2e uses `tempfile.TemporaryDirectory` for state and logs, and five scenarios
  (`test_b`, `test_c`, `test_d`, `test_g`, `test_h`) also write `qa/<stamp>/` +
  `requests.jsonl` into the ignored `qa/` dir; artefacts are evidence, not input.
- `tests/` is not a package: `test_end_to_end.py` inserts `TESTS_DIR` into
  `sys.path` so `fake_rh` / `mock_timing_server` import as top-level modules.

## CONTRACT THE MOCK ENFORCES
- Ack body keys exactly `status|reason|externalHeatId|seats`; `provisioned`
  needs `externalHeatId` (1..120 chars) and ≤4 unique seats `{slot,externalSeatId}`.
- Evidence: rows plus `unobservedSlots` must cover every assignment slot exactly
  once; row keys are whitelisted; `lapTimesMs` ≤ `lapsPerHeat+1`, values 1..600000;
  `totalTimeMs`/`holeshotMs` ≤ 1_799_970; `declaredStatus` ∈ finished/dnf/dns/dsq.
- `reason` must be 1..200 chars, trimmed, no NUL, no `tmg_`, no 64-hex blob.
- Content-Type must be `application/json` (else 415); key must be 8..128 printable
  ASCII; same key + same bytes replays `202`, same key + other bytes is 409
  `IDEMPOTENCY_MISMATCH`; a second distinct upload for one assignment is 409
  `EVIDENCE_ALREADY_EXISTS`.
- `fail_next_ack(status, code)` / `fail_next_evidence(status, code)` arm exactly one
  failure on the next POST; the server binds `127.0.0.1:0`, never a fixed port.
- GET endpoints (`/next`, `/meta`, receipt) skip auth; only ack and evidence check
  the bearer token. The replay registry is global by key, not per assignment.

## FIDELITY GAP
`FakeRH` passes `assign_method="assign"` and `slot_alter` compares that string,
while production passes `ProgramMethod.ASSIGN` (enum 0). `RaceFormat.start_behavior`
defaults to the string `"normal"`, though `save_race` writes int `1/0` as RH does.
Changing the `Plugin` constructor signature means updating both doubles at once.

## ANTI-PATTERNS
- NEVER loosen a mock validator or fake to make a production bug pass; the mock
  is the spec. Fix the plugin.
- NEVER let `FakeRH` import RotorHazard or mirror unused API — it copies only
  what the plugin touches, and that must stay true.
- NEVER add a third-party test dependency or a fixed port.
- NEVER commit `qa/`, `HANDOFF-*.md`, `REVIEW-*.md`, `.omo/` (gitignored by design).
