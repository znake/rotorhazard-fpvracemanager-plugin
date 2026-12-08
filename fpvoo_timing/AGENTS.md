# fpvoo_timing — RotorHazard plugin runtime

Earned its file: 9 modules, 83 top-level symbols, 100% code, package boundary
(`__init__.py`). This directory *is* the delivered plugin.

## OVERVIEW
Outbound-only bridge: poll `GET /api/timing/v1/assignments/next`, provision
Raceclass/Heat/seats, `POST .../ack`, and on `LAPS_SAVE` queue + deliver evidence.

## WHERE TO LOOK
| Task | File | Notes |
|---|---|---|
| Register options / events | `__init__.py` | Only file that imports RotorHazard; computes `state_path` |
| Poll loop, ack, mapping | `plugin.py` | `run_forever` never dies on a cycle error |
| Evidence outbox + status classes | `evidence_flow.py` | `_outcome` is the retry/drop/block table |
| Wire envelope, idempotency key | `evidence.py` | Pure, no I/O |
| RH laps -> slot rows | `observations.py` | Pure; holeshot, truncation, 600 s/1 799 970 ms limits |
| Heat/pilot/seat/frequency writes | `provisioner.py` | Only writer of RotorHazard objects |
| JSON state, atomic write | `state.py` | `mapping_for_heat` last-wins |
| HTTP | `transport.py` | urllib, `Retry-After` in both forms |

## CONVENTIONS (deviations from plain Python)
- Module scope imports **stdlib only**; RotorHazard (`Database`, `RHAPI`, `RHUI`,
  `eventmanager`) and `gevent` are imported inside `initialize()` / `start()`.
  Reason: tests import the package without RotorHazard installed.
- One `XError(Exception)` per module, always carrying `.code` and `.message`.
  Callers branch on `error.code`, never on `str(error)`.
- Records are frozen dataclasses; state/evidence code is pure and logger-free
  except `observations.py` (optional logger) and `evidence_flow.py`.
- Log lines are `"event key=value"` with `%s` placeholders, English.
- `# noqa: SIZE_OK` / `# noqa: BROAD_EXCEPT_OK` with an em-dash reason are
  deliberate; no linter enforces them, do not strip them.
- Target Python 3.9: `from __future__ import annotations`, `typing.Optional`,
  `Final`, no `match`, no `|` unions.

## INVARIANTS
- Assignment slot index == RotorHazard node index; `externalSeatId` is `str(node)`.
  That string form is conformant (1..120 chars) — do not "fix" it to an int.
- Heat name `FPVOOE <heatNumber> <runId[:8]>`; a heat holding saved races is
  never reused, collisions become `... #2`.
- Evidence bytes are built once and stored as UTF-8 text; retries resend the
  same bytes under the same key `fpvoo-<assignmentId>-<savedRaceId>`.
- Absent values are omitted from rows, never `null`/`0`.
- Provisioning failure is remembered only if the `failed` ack itself landed
  (`heatId: 0` + `failedReason`); otherwise the assignment is retried next poll.
- 409 `EVIDENCE_ALREADY_EXISTS` counts as delivered; all other 409s are dropped.

## RHAPI QUIRKS THAT SHAPED THIS CODE
- `RaceFormat.start_behavior` is an int: `0` HOLESHOT, `1` FIRST_LAP, `2` STAGGERED.
  String comparison exists only for fixtures; comparing `"first_lap"` in
  production silently reports lap 1 as a holeshot (a fixed bug).
- Saved races hold a pilot run for every seat, `pilot_id=None` included; those
  must be skipped or evidence generation dies on 8-node/short-lineup setups.
- `rhapi.race.frequencyset` is a Profiles object (`.id`, `.frequencies` JSON
  string), not an id; its `f`/`b`/`c` arrays may be shorter than the seat count.
- `slot_alter` rewrites `saved_pilot_race`/`saved_race_lap` rows of past races,
  which is why reuse of a heat with saved races is forbidden.
- `pilot_add`/`raceclass_add` do not broadcast; the three explicit broadcasts are
  required, not decorative. `Evt.SHUTDOWN` must keep `priority=99` (<100).
- `urlopen` raises `HTTPError` for every non-2xx, so status handling lives in
  `TransportError.status`; a `response.status` branch for 4xx is dead code.
- `gevent.monkey.patch_all()` runs before plugin import, so blocking I/O stalls
  the whole RotorHazard server, not just this greenlet.

## ANTI-PATTERNS
- NEVER import RotorHazard or `gevent` at module scope, or block the gevent loop
  with `time.sleep`/synchronous network calls outside the poll greenlet.
- NEVER log, persist, or embed the bearer token; `TimingClient.__repr__` must
  stay token-free.
- NEVER add a third-party dependency — the plugin ships as a folder copy.
- NEVER re-serialize a pending body, renumber slots, or re-sort rows.
- NEVER make `blocked_pending` entries retry automatically.
- NEVER set `b`/`c` for a node whose frequency is not raceband; leave other
  nodes and `f`-only assignments untouched.
