# PROJECT KNOWLEDGE BASE

**Generated:** 2026-12-08
**Commit:** e6fc634
**Branch:** main

## OVERVIEW
RotorHazard plugin (`fpvoo_timing`, RHAPI >= 1.7) that pulls timing assignments from
the FPVOOE Race Manager Timing API v1 and posts evidence after `LAPS_SAVE`.
Python 3.9+, standard library only, no build step, no packaging, no CI.

## STRUCTURE
```
rotorhazard-fpvracemanager-plugin/
├── fpvoo_timing/    # the shipped plugin: 9 modules, copied as a folder
├── tests/           # 62 unittest cases + FakeRH + strict API mock
└── README.md        # German operator spec — authoritative behaviour, limits, error table
```

## WHERE TO LOOK
| Task | Location | Notes |
|---|---|---|
| Learn the contract | `README.md` | German; sections 6-11 are the spec |
| Wire shape / idempotency | `fpvoo_timing/evidence.py` | Pure, no I/O |
| Retry vs drop vs block | `fpvoo_timing/evidence_flow.py` | `_outcome()` is the table |
| RotorHazard writes | `fpvoo_timing/provisioner.py` | Only module mutating RH objects |
| Persistent field | `fpvoo_timing/state.py` | Codec both directions + `STATE_VERSION` |
| Server-side truth | `tests/mock_timing_server.py` | Strict validators; treat as spec |
| Test how-to | `tests/AGENTS.md` | Runner, doubles, pinned invariants |
| Plugin internals | `fpvoo_timing/AGENTS.md` | Module map, invariants, anti-patterns |

## CODE MAP
| Symbol | Type | Location | Refs | Role |
|---|---|---|---|---|
| `initialize` | fn | `fpvoo_timing/__init__.py:14` | 0 | RH entry: section, 4 options, 3 event hooks |
| `Plugin` | class | `fpvoo_timing/plugin.py:40` | 2 | Poll loop, assignment lifecycle, ack |
| `Provisioner` | class | `fpvoo_timing/provisioner.py:53` | 1 | Raceclass/heat/pilot/seat/frequency writes |
| `EvidenceService` | class | `fpvoo_timing/evidence_flow.py:31` | 1 | Outbox queue + delivery decisions |
| `StateStore` | class | `fpvoo_timing/state.py:70` | 5 | Sole owner of `fpvoo_timing_state.json` |
| `TimingClient` | class | `fpvoo_timing/transport.py:51` | 2 | Sole owner of HTTP (urllib, 5 s timeout) |
| `parse_assignment` | fn | `fpvoo_timing/evidence.py:74` | 4 | Validates the server assignment |
| `build_evidence_bytes` | fn | `fpvoo_timing/evidence.py:116` | 4 | Freezes the retry body |
| `observations_from_race` | fn | `fpvoo_timing/observations.py:89` | 3 | RH laps -> slot rows |
| `MockTimingServer` | class | `tests/mock_timing_server.py:117` | 0 | In-process API v1, `127.0.0.1:0` |

Refs is import fan-in (files importing the module), not call depth; nothing here
reaches 20, so changes ripple by module rather than by symbol.

## CONVENTIONS
- Package scope imports **stdlib only**; RotorHazard and `gevent` are imported
  lazily so tests run without a RotorHazard install. Never break this.
- One flat exception class per module, always `XError(code, message)`; branch on
  `.code`, log at the boundary, never raise through an event handler.
- README and commit subjects are **German**; identifiers, docstrings, log lines
  and UI option labels are **English**.
- Conventional Commits with German subject (`feat:`/`fix:`/`docs:`/`test:`),
  no scope, no issue refs.
- `# noqa: SIZE_OK` / `# noqa: BROAD_EXCEPT_OK` are hand-written intent markers
  with a reason after an em-dash; nothing enforces them, do not delete them.
- There is no linter, formatter, type checker, build or CI. Do not introduce one
  unless the user asks.

## ANTI-PATTERNS (THIS PROJECT)
- NEVER add a third-party dependency: the plugin ships as a folder copy into
  `<data>/plugins/fpvoo_timing/`.
- NEVER log, persist, or embed the bearer token; it lives in config section
  `SECRETS` and must stay out of state, logs and `repr`.
- NEVER rebuild or re-serialize an evidence body at send time, and never change
  its idempotency key or row order — retries must be byte-identical.
- NEVER emit `null` or `0` for an unmeasured value; omit the field.
- NEVER persist a mapping before the provisioning ack succeeded.
- NEVER commit `qa/`, `HANDOFF-*.md`, `REVIEW-*.md`, `.omo/` (all gitignored artefacts).
- NEVER translate the README: it is the operator-facing spec in German.

## COMMANDS
```bash
python3 -m unittest discover -s tests -v     # 62 tests, from the repo root
```
No install, lint, typecheck or build command exists.

## NOTES
- State file: `<data>/fpvoo_timing_state.json`, derived as three parents above
  `fpvoo_timing/__init__.py`; never inside the plugin folder. Delete it only
  together with the matching RotorHazard data, or old `heatId`s will 409/410.
- Provisioned names are identities: heat `FPVOOE <heatNumber> <runId[:8]>`,
  pilot callsign `FRM-<pilotProfileId[:8]>`, seat `externalSeatId = str(node)`.
- `mapping_for_heat` is last-write-wins over dict insertion order; reordering
  `_mappings` changes which assignment a saved race is attributed to.
- The frequency set is global to the instance: updating it affects every later
  heat that uses that set (accepted side effect, see README section 7).
- Evidence delivery is paced at one attempt per 7 s and honours `Retry-After`
  (seconds or HTTP-date); the poll loop is a gevent greenlet, so nothing on it
  may block longer than the 5 s HTTP timeout.
- Latent gap: `ObservationError` is not in `_LAPS_FAILURES`, so it would escape
  `on_laps_save`. Unreachable today because `state.py` validates `required_laps`.
- `initialize()` runs inside RotorHazard's loader: it must never raise and must
  not do heavy I/O; a bad state file disables the bridge with a log line instead.
  Only `finished` is ever sent as `declaredStatus`; `/meta` and the receipt
  endpoint are never called.
- Changing behaviour means changing three things together: code, `README.md`
  (German), and the mock validator in `tests/mock_timing_server.py`.
