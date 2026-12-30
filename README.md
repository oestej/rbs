# RBS

Residency block scheduler. Residents, rotations, and rules go in; a validated
52-week block schedule comes out, placed by OR-Tools CP-SAT. It ships as the
**RBS Desktop** application for macOS on Apple Silicon; `rbs ui` is the local
browser workspace used for development. A hosted cloud version is in progress and not live yet.

## Quick start

Use [uv](https://docs.astral.sh/uv/) to sync the locked environment. If you
previously installed RBS with pip, syncing the project `.venv` also removes
the old `orjson` dependency. For the browser workspace, [NiceGUI 4](https://github.com/zauberzeug/nicegui/releases/tag/v4.0.0)
raises the minimum versions of Chrome and Edge to 121 and Safari to 17.2.

```bash
uv sync --frozen --extra dev
source .venv/bin/activate

rbs validate data/sample_input.json
rbs schedule data/sample_input.json -o schedule.json
rbs ui                      # opens a browser workspace on an available local port
```

## The workspace

Everything lives in workspaces: residents, attendings, rotations, clinic policy,
locks, and the solved schedule. Tabs cover **Block Schedule**, **Clinic
Schedule**, **Residents**, **Attendings**, **Rotations**, **Clinic**, and
**Configuration** (annual calendar start, automatic locking, training levels,
solver tuning). The Attendings tab records each attending's weekly half-day
total, optional Fixed or Flexible minimum/maximum ranges for each recurring work
category, an independent schedule for every academic week, schedule dates, and
day-level vacation ranges. A preferred weekly schedule records soft placement
preferences without creating work. Special/Other work is scheduled manually
and can carry a free-text description. Adding an attending starts with only
their name, schedule dates, weekly half-day total, and eligible clinics. Edit attending contains
Details, Targets, Preferences, and Vacation. Edit schedule works directly in the
full academic-year calendar, with changes saved immediately. Work half-days can
be locked individually or together to protect their placement during editing
and future solves. Vacation and schedule-date conflicts temporarily hide protected
work without deleting it; its lock state survives solves and saved files. Attending
Schedule checks identify affected dates. The Solve details button keeps live
warnings and saved solver notes available, including after reopening a file.
Hand-entered work is always kept by a solve, locked or not;
automatic locking through today also covers attending work, and explicit
unlocks allow those half-days to be edited. Weekly and preferred
half-days use the same click-to-edit and drag-to-move grid as resident clinic
schedules. A week's half-day total can be overridden with its
current assignment count, including for attendings whose usual total is zero.
The program's effective academic half-day is automatically reserved as Admin
Time for active attendings unless that option is disabled in Academic settings.
Schedule checks distinguish required weekly totals and Fixed ranges
from Flexible ranges and preferred placements, while accounting
for vacation and partial schedule-boundary weeks.
Clinics can use their own configured capacity or derive resident capacity from
attendings assigned to Precepting Clinic work. Solving schedules attendings as
well: each attending's open half-days are filled from their weekly total,
category ranges, and preferred weekly schedule,
around hand-entered work and the academic half-day's Admin Time, and every
attending-managed clinic gets the precepting its residents need.
Capacity checks respect each session's allowed clinics and its training level's
capacity weight. Missing staffing leaves a required session visible as a solve
problem; site allocation can rearrange flexible sessions to fit available seats.
Dated closures and half-days when no clinic operates still cancel clinic sessions.
Older saved schedules missing required sessions, with incorrect curriculum
counts, or with misplaced fixed Clinic blocks open as out of date. Their
assignments remain available for repair. After removing a clinic, check the
resident sessions marked **Clinic removed** and reassign them to a staffed site.
The weekly total does not add precepting beyond resident demand. If other
configured work cannot fill the total, Schedule checks report the shortfall.
Fixed precepting minimums, hand-entered work, and locks still apply even
when residents do not need that coverage. Flexible precepting ranges can be
exceeded to cover residents, including a Flexible 0–0 range.
Before removing a clinic, reassign or clear its precepting work and preferences,
including locked work and saved work hidden by vacation or schedule dates.
An automatic soft preference shares Precepting Clinic half-days within weeks
and across the academic year, in proportion to available work and configured
precepting ranges. Required coverage, existing assignments, category ranges,
and preferred weekly placements take priority. Locked and hand-entered work
count toward workload and stay in place. Balancing uses the remaining solve
time, so a short run can finish before annual sharing is fully improved.

Closing a workspace in the browser build deletes it permanently. Clean
workspaces close at once; unsaved changes get a confirmation dialog whose
destructive button arms after a short countdown. Opening a file always *adds*
it alongside what is already open — never a replace.
When a browser uses a download for Save, check that the file finished
downloading before confirming. Cancelling leaves the workspace open and
preserves the warning about unsaved changes.

## Commands

| Command | Purpose |
| --- | --- |
| `rbs validate INPUT` | Load and validate an instance |
| `rbs schedule INPUT -o OUT [--engine stub\|cp_sat]` | Ingest → solve → write schedule JSON |
| `rbs schema input\|case\|catalog\|output` | Print JSON Schema |
| `rbs dump-sample -o PATH` | Write the bundled example case |
| `rbs dump-catalog -o PATH` | Write the default rotation catalog |
| `rbs ui [--db PATH] [--port N] [--desktop\|--cloud]` | Local browser workspace + packaging previews; chooses an available port by default |
| `rbs-desktop [WORKSPACE.rbsc]` | Native document application |
| `rbs-cloud [--host H] [--port P] [--sweep-only]` | Hosted multi-user build (in development) |
| `rbs-solver < REQUEST.json > RESPONSE.json` | Standalone JSON solver process |

Eligible clinics control where each attending may be scheduled for Precepting Clinic
work at attending-managed clinics. Capacity-managed clinics use their configured
capacity and receive no precepting assignments. Switching to capacity-managed
clears eligibility and precepting work, including locked placements. Edit the selections from either the attending editor or a clinic's Staffing &
capacity tab. Empty selections allow no clinics. New attendings and clinics start
without eligibility; migrated workspaces select all existing attending-managed clinics. Hand-entered
and locked work may override eligibility and appears in Schedule checks.

The normal case JSON omits `rotations`, `requirements`, and `clinic_policy`;
the runner fills those from `--catalog` or the bundled `data/catalog.json`.

## Running it: Desktop first

| | `rbs-desktop` | `rbs ui` | `rbs-cloud` |
| --- | --- | --- | --- |
| Status | **The shipped application** | Local development workspace | In development — not live |
| Database | Ephemeral cache; the `.rbsc` file is the record | Local SQLite desk | Per-user datasets |
| File flow | Native Open/Save dialogs, one document per window | Upload / download | Upload / authenticated download |
| Whole-database replace | Yes | Yes | No — opening a file already covers migration |

Build the desktop artifact with `tools/build_desktop.sh` (`dist/RBS Desktop.app`,
self-contained, no system Python needed) and wrap it for distribution with
`tools/package_dmg.sh`, which produces a drag-to-Applications disk image.
`rbs ui` prints its selected address in the terminal and opens it in the browser.
Use `--port N` to request a specific port, or `--no-browser` to open the printed
address yourself.

`rbs ui --desktop` previews desktop chrome locally (native file actions stay
inert); `--cloud` previews hosted chrome while remaining single-user with no
retention.

Desktop keeps application preferences (palette, solver tuning, auto-locking) in
a validated `settings.json` under `~/Library/Application Support/RBS Desktop`.
Separate windows merge changes to individual preferences. Desktop checks the
32 MiB document limit before replacing a file as well as when opening it.
Unsaved work survives a crash via a private checkpoint that is recovered once
and removed on orderly exit. Diagnostics live in
`~/Library/Logs/RBS Desktop` with a **Help → Export Logs…** ZIP for support
requests.

## Cloud (in development — not live yet)

Multi-user hosting is in progress: one deployment serving several people, with
a durable control plane (users, dataset mapping, activity clocks) separate from
evicted per-user schedule data, behind a proxy that vouches for identity — RBS
itself never authenticates anyone. There is no live deployment yet; the seams
already exist in `rbs.cloud` and surface in the UI behind `rbs ui --cloud`.

## File formats

- `.rbsc` workspaces use schema v14; v9 through v13 documents migrate
  (versions 9 and 10 gain an empty attending directory, version 11 migrates
  attending work into week-specific schedules, and version 12 drops the retired
  minimum Attending Clinic days setting). Migrated attendings are eligible
  at all attending-managed clinics already in their workspace. Earlier versions are rejected.
  A manual lock on a placeholder elective saves its dates using the existing
  placeholder rotation ID. After turning placeholders off, those dates still
  require an elective. Previously named locks keep their original service.
  Older builds and solver binaries may reject a manual placeholder lock.
- Constraint catalogs (rotations, curricula, clinic policy) are schema v10
  (v8 and v9 migrate automatically); `data/catalog.json` is the bundled default.
- Clinic block training-level rules set `capacity_per_resident` (positive integer,
  default 1), applied whenever that training level attends clinic on any rotation.
  Staffing maxima count these points; allocation percentages and
  minimum resident requirements still count sessions and residents. The stored
  `residents_per_attending` field now represents capacity points per attending.
  New documents and catalogs require a current build.
- `schedule.json` carries the result plus `meta` describing validation status,
  raw solver status, and attending-count metrics.

## How it fits together

The UI never calls CP-SAT directly. It shells out to `rbs-solver` with one
JSON document on stdin and reads one back on stdout
(`protocol: "rbs.solve"`, version 9). Set `RBS_SOLVER_COMMAND` to swap the
executable; the desktop bundle ships its own so no system Python is needed.

Attendings reach the block search only as preceptor counts per
attending-managed clinic half-day. Attendings who are interchangeable in a week
share one availability class, so the model grows with how differently
attendings are configured rather than with how many there are. After the
search, a small model per academic week names who precepts and fills the rest
of each attending's week (`rbs.solver.core.attending_envelope` and
`attending_assignment`). An annual refinement then improves workload sharing
while preserving the weekly results' achieved higher-priority goals.

Compilation, search, relaxed clinic-balance retries, attending completion, and
infeasibility probes share one solve deadline. Retries receive reserved time;
a timeout is not proof that the program's rules conflict. Portfolio candidates
remain available until one has completed attending assignment and passed final
validation. Attending refinement retains completed baseline weeks when time
runs out. If any week still lacks a baseline, the solve reports a timeout and
the workspace keeps its previous schedule. Small-model optimization records
achieved costs and proven bounds
separately: bounded tier improvements do not imply global optimality.

Local and hosted process clients apply a watchdog of the configured solve time
plus 30 seconds for startup, serialization, and shutdown. Callers may supply
an explicit transport timeout. These changes do not alter document or solver
protocol formats.

```text
UI / CLI / hosted adapters
        │  SolverProblem + SolverConfig (+ prior Schedule)
        ▼
public rbs.solver API ── JSON process protocol
        │
        ▼
private rbs.solver.core (CP-SAT compilation and decoding)
        │  Schedule
        ▼
caller
```

Workspaces go through a small core with packaging adapters:

```text
UI components → WorkspaceController → WorkspaceRepository
                                      ├─ SQLite Store (local/desktop)
                                      └─ per-user Stores (hosted)
```

Every mutation carries the `workspace_revision` it read; the Store checks it in
the same transaction as the write, so concurrent edits, solves, and saves
cannot silently overwrite each other. `rbs.desktop` owns native APIs and
`rbs.cloud` owns identity, retention, and solve capacity — neither leaks into
shared code, and static packaging tests keep it that way.

## Development

```bash
python3 -m pytest tests/ -q -p no:cacheprovider
ruff check src/rbs/ tests/
tools/build_desktop.sh        # frozen desktop artifact per-OS (see below)
tools/package_dmg.sh          # drag-to-Applications disk image around the app
```

Tests marked `solve` run a real CP-SAT search and judge what an anytime solver
returns inside a wall-clock budget, so they need a machine with CPU to spare.
Hosted CI and the GitHub release job deselect them with `-m "not solve"` and
install the `desktop` extra so native-window tests have pywebview. Run the
full suite locally. `-m solve` runs only the search tests.

User-facing changes accumulate in [CHANGELOG.md](CHANGELOG.md) under
`Unreleased`; the release checklist lives in [docs/releases.md](docs/releases.md).
Pushing a `vX.Y.Z` tag prepares that release's changelog from `Unreleased` if
needed, then builds and publishes the macOS application.
Application copy follows [docs/ui-glossary.md](docs/ui-glossary.md) and the
visual roles in [docs/visual-system.md](docs/visual-system.md).

## License

Copyright 2026 Jason Mitchell. Open Software License 3.0 — see [LICENSE](LICENSE).
