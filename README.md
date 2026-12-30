# RBS — Residency Block Scheduler

RBS builds the academic-year schedule for a medical residency program. You tell
it who your residents and attendings are, which rotations exist, and what the
rules are. RBS works out a complete 52-week block schedule and the matching
half-day clinic schedule, then checks its own answer before showing it to you.

You don't need to know anything about constraint programming to use it. RBS
speaks in residents, rotations, weeks, half-days, and training levels — and
when it can't solve, it tells you what to fix in those same terms.

> **Where you run it:** **RBS Desktop** for macOS (Apple Silicon) is the shipped
> app and the one most people should use. `rbs ui` is the same workspace in a
> local browser, mainly for development. A hosted multi-user version is in
> development and isn't live yet.

## Contents

- [What RBS does](#what-rbs-does)
- [Try it in two minutes](#try-it-in-two-minutes)
- [The three ways to run RBS](#the-three-ways-to-run-rbs)
- [Making your first schedule](#making-your-first-schedule)
- [A tour of the workspace](#a-tour-of-the-workspace)
- [Good to know before you start](#good-to-know-before-you-start)
- [Command-line reference](#command-line-reference)
- [Files RBS reads and writes](#files-rbs-reads-and-writes)
- [How solving works, in brief](#how-solving-works-in-brief)
- [For developers](#for-developers)

## What RBS does

Building a year by hand means juggling dozens of residents, required rotations,
elective choices, clinic sessions, vacations, and attending coverage — all at
once. RBS holds all of that in one place and searches for an arrangement that
satisfies the hard rules while respecting everyone's preferences as well as it
can.

```text
You provide                          RBS produces
───────────────────────────────      ───────────────────────────────
Residents + training levels     →    A 52-week block schedule
Rotations + curriculum rules    →    Half-day clinic assignments
Clinic policy + sites           →    Attending coverage, incl. precepting
Attendings + availability       →    Schedule checks that explain
Time away, events, locks             any remaining problems
```

In practice, you'll:

- Keep one **workspace** per program and academic year. It holds your people,
  your rules, and the current schedule.
- Edit everything in forms and calendars — no code, no spreadsheets to wire up.
- Press **Solve** and review the result. If you don't like a placement, move it
  or lock it and solve again. RBS keeps your last good schedule while it works,
  so a failed solve never wipes out useful work.
- Export the finished schedules for the people who need them.

Under the hood, RBS uses [OR-Tools CP-SAT](https://developers.google.com/optimization/cp/cp_solver)
to search for a valid schedule. You never have to see that machinery to get a
good result.

## Try it in two minutes

You'll need [uv](https://docs.astral.sh/uv/), which sets up the exact Python
environment this project was tested with (Python 3.11 or newer). Then:

```bash
uv sync --frozen --extra dev
source .venv/bin/activate

rbs validate data/sample_input.json          # check the example loads cleanly
rbs schedule data/sample_input.json -o schedule.json
rbs ui                                       # open the workspace in your browser
```

`rbs ui` picks a free local port, prints its address, and opens it for you.
From there you can open the bundled sample, try a solve, and poke around
before entering your own program.

> **Browser note:** the browser workspace needs a reasonably current browser
> (Chrome or Edge 121+, Safari 17.2+). RBS Desktop doesn't have this
> requirement — it brings its own window.

## The three ways to run RBS

All three share the same workspace and solver. They differ in how you open
files and where your work lives day to day.

| | RBS Desktop (`rbs-desktop`) | Browser workspace (`rbs ui`) | Hosted (`rbs-cloud`) |
| --- | --- | --- | --- |
| Status | **Shipped — use this one** | Local development workspace | In development, not live |
| Best for | Everyday program use | Developing and trying RBS | Future multi-user hosting |
| Your durable record | Your `.rbsc` file | Your `.rbsc` file (via download) | Per-user hosted datasets |
| How files open | Native Open / Save dialogs, one document per window | Upload and download in the browser | Upload and authenticated download |

**RBS Desktop** is a self-contained macOS app — no system Python needed. Build
it with `tools/build_desktop.sh`, which produces `dist/RBS Desktop.app`, and
wrap it for distribution with `tools/package_dmg.sh` to get a
drag-to-Applications disk image.

**`rbs ui`** runs locally for development. Add `--port N` to pin a port, or
`--no-browser` to open the printed address yourself. The `--desktop` and
`--cloud` flags only preview how those builds look — native file actions stay
inert in `--desktop` preview, and `--cloud` preview is still single-user with
no retention.

**Hosted RBS** isn't a live service yet. The plumbing lives in `rbs.cloud`:
several people share one deployment, each with private datasets, behind a
proxy that confirms who's signed in. RBS itself never handles passwords.

Desktop and browser builds can also back up and restore the whole local desk
at once (**Download whole database** / **Replace database**). Hosted builds
skip that, because opening a file already brings your work in.

## Making your first schedule

You can build your configuration a little at a time. RBS lets you work with an
incomplete setup and only asks for the missing pieces when you try to solve.

1. **Create or open a workspace.** Start fresh, open a `.rbsc` file, or open
   the sample to learn with. Sample data is disposable — use **Save As** when
   you're ready to keep it as your own document.
2. **Add your people.** Enter residents (with their training levels) and
   attendings. Training-level names and short codes are yours to configure, so
   use the labels your program already uses.
3. **Set up rotations and clinic.** Define your rotations, what each training
   level must complete, elective rules, and your clinic sites and policy.
4. **Add the real-world details.** Enter time away, special events, and any
   placements you've already promised. Lock placements you must protect.
5. **Solve.** If something essential is missing, RBS lists the specific
   problem and where to fix it instead of failing opaquely. Fix it and solve
   again.
6. **Review and refine.** Check the block and clinic schedules, read any
   warnings in **Schedule checks** and **Solve details**, and adjust by hand
   where needed. Your hand edits become constraints for the next solve, so
   solving again respects them.
7. **Save and share.** Save your `.rbsc` file, then export schedules for
   residents, attendings, and clinic sites.

> **How saving works:** ordinary edits are kept in the workspace right away.
> The app-level **Save** writes the workspace out to your `.rbsc` file. A few
> complex editors hold a draft until you press their own **Save** — RBS will
> ask before discarding a draft if you close the editor or switch away.

## A tour of the workspace

Everything for one program and year lives in a single workspace, organized
into tabs:

| Tab | What you do there |
| --- | --- |
| **Block Schedule** | View and hand-edit the 52-week rotation schedule |
| **Clinic Schedule** | View and hand-edit half-day clinic assignments |
| **Residents** | Resident details, time off, and clinic sessions |
| **Attendings** | Attending details, targets, preferences, vacation, and week-by-week schedules |
| **Rotations** | Rotations, curricula, elective rules, and rotation groups |
| **Clinic** | Clinic sites, staffing and capacity, and closure days |
| **Configuration** | Academic-year start date, training levels, automatic locking, and solver tuning |

A few ideas show up everywhere, so they're worth meeting up front:

**Hard rules vs. preferences.** Hard rules must hold — required rotations,
locks, time away. Preferences guide the solver when it has a choice —
elective preferences, preferred clinic placements. RBS keeps the two visibly
separate so you always know what's guaranteed and what's best-effort.

**Half-days.** Clinic and attending work are scheduled in half-days (morning
and afternoon). When RBS says "3 half-days per week," it means three
morning-or-afternoon slots that week. You'll click to edit and drag to move
half-days directly on the calendar grids.

**Locks.** Lock a block or half-day to say "this stays put." Locked placements
survive solves and saved files. You can also let RBS lock automatically
through today, so the past doesn't shift under you. Unlocking makes a
half-day editable again.

### Attendings, in plain terms

Each attending has a weekly half-day total and a week-by-week schedule for the
academic year, plus schedule dates and vacation ranges. Work falls into
categories — Inpatient Service, Attending Clinic, Precepting Clinic, Admin
Time, and Special/Other (which you schedule by hand and can describe in free
text).

- **Weekly category targets** set a minimum and maximum per category. Mark a
  range **Fixed** if it must hold, or **Flexible** if the solver may bend it
  to cover residents. No target means no constraint.
- A **preferred weekly schedule** records where someone would *like* their
  half-days to fall. It's a soft preference — it never creates work on its own.
- **Eligible clinics** control where an attending may precept. Edit them from
  the attending editor or a clinic's **Staffing & capacity** tab. An empty
  selection means "no clinics." Hand-entered or locked work may sit outside
  eligibility; Schedule checks will flag it rather than hide it.
- Adding an attending asks only for a name, schedule dates, weekly total, and
  eligible clinics. Everything else can wait until you need it.
- Vacation or schedule-date conflicts temporarily hide protected work instead
  of deleting it, and the lock state survives. You can override a single
  week's total (including raising a usual total of zero for one week) without
  touching the rest of the year.
- Your program's academic half-day is reserved as Admin Time for active
  attendings by default. Turn off **Reserve the academic half-day as Admin
  Time for attendings** if your program works differently.

When you solve, RBS schedules attendings too: it fills each attending's open
half-days from their weekly total, category ranges, and preferred schedule,
working around hand-entered work and Admin Time. It also makes sure every
attending-managed clinic has the precepting its residents need — and it
shares precepting fairly across weeks and the year, in proportion to how
much each attending works and what their precepting range allows.

### Clinic capacity, in plain terms

Each clinic gets its resident capacity in one of two ways:

- **Capacity-managed** — you set the capacity directly. These clinics receive
  no precepting assignments.
- **Attending-managed** — capacity comes from the attendings assigned to
  Precepting Clinic work there.

Switching a clinic to capacity-managed clears its eligibility selections and
precepting work, including locked placements, so do that switch deliberately.
Before removing a clinic, reassign or clear its precepting work and
preferences — RBS will name the affected attendings before anything is lost.
Sessions left pointing at a removed clinic show as **Clinic removed** so you
can reassign them to a staffed site.

Capacity respects training levels: a level can count for more than one
capacity point per resident when its sessions need more room. Dated closures
still cancel sessions, and if staffing is missing, a required session stays
visible as a solve problem instead of quietly disappearing.

### Reading the results

- **Schedule checks** explain problems in everyday language: unmet weekly
  totals, Fixed ranges that can't hold, shortfalls after vacation, and so on.
  They distinguish requirements from Flexible ranges and preferences, so you
  can tell what needs fixing from what's merely imperfect.
- **Solve details** keeps live warnings and the solver's saved notes
  available, even after you reopen the file.
- If an older saved schedule no longer matches your current rules — missing
  required sessions, wrong curriculum counts, a fixed Clinic block out of
  place — it opens as **out of date**. Nothing is deleted; the assignments
  stay available for repair.

## Good to know before you start

**Your `.rbsc` file is your record.** In RBS Desktop, one window owns one
document, with native Open, New, Close, Save, and Save As. If the app crashes,
unsaved work is recovered once from a private checkpoint and the checkpoint is
removed on a clean exit.

**Closing a workspace is different in the browser.** In `rbs ui`, closing a
workspace deletes the server's copy permanently. A workspace with no unsaved
changes closes right away; otherwise you'll get a confirmation dialog whose
button arms after a short countdown. Opening a file always *adds* it alongside
what's already open — it never replaces another workspace. If your browser
saves via download, make sure the download finished before you confirm a
close; cancelling leaves the workspace open with its warning intact.

**Edits and staleness.** Changing something that affects the schedule — a
requirement, a lock, time away — normally marks the solved schedule as stale,
because the old answer may no longer fit. Presentation-only changes (display
colors, solver tuning) preserve it. Direct edits on the Block or Clinic
Schedule create a clearly marked working draft for the current year, and the
edited placement becomes a hard input for the next solve.

**Desktop preferences stay with the app, not the file.** Display palette,
solver tuning, and automatic locking live in `settings.json` under
`~/Library/Application Support/RBS Desktop` and aren't written into `.rbsc`
files, so sharing a file doesn't share your preferences. Separate windows
merge preference changes instead of overwriting each other. Desktop enforces
a 32 MiB document limit both when opening and before replacing a file, so you
can't save something you couldn't reopen. Logs live in
`~/Library/Logs/RBS Desktop`, with **Help → Export Logs…** to bundle them as a
ZIP for support.

## Command-line reference

The GUI covers everyday work. The command line is handy for validation,
scripted solves, and development.

| Command | What it does |
| --- | --- |
| `rbs validate INPUT [--catalog PATH]` | Load an instance and check it |
| `rbs schedule INPUT -o OUT [--engine stub\|cp_sat]` | Solve and write schedule JSON |
| `rbs schema input\|case\|catalog\|output` | Print the JSON Schema for a format |
| `rbs dump-sample -o PATH` | Write the bundled example case |
| `rbs dump-catalog -o PATH` | Write the default rotation catalog |
| `rbs ui [--db PATH] [--port N] [--desktop\|--cloud]` | Start the local browser workspace |
| `rbs-desktop [WORKSPACE.rbsc]` | Start the native document application |
| `rbs-cloud [--host H] [--port P] [--sweep-only]` | Start the hosted build (in development) |
| `rbs-solver < REQUEST.json > RESPONSE.json` | Run the standalone JSON solver process |

A normal case file omits `rotations`, `requirements`, and `clinic_policy` —
the runner fills those in from `--catalog` or the bundled
[data/catalog.json](data/catalog.json). Set `RBS_SOLVER_COMMAND` to point RBS
at a different solver executable; the desktop bundle ships its own.

## Files RBS reads and writes

| File | What it is |
| --- | --- |
| `.rbsc` | Your portable workspace document — the durable record you save and share |
| `data/catalog.json` | The bundled default constraint catalog (rotations, curricula, clinic policy) |
| `data/sample_input.json` | The bundled example case for the CLI |
| `schedule.json` | CLI solver output: the schedule plus `meta` on validation, solver status, and attending counts |
| `settings.json` | Desktop app preferences (kept outside your `.rbsc` files on purpose) |
| SQLite database | A working cache for the open workspace — never your durable record |

**Compatibility.** Current builds write `.rbsc` schema v14 and catalog schema
v10, and speak solver protocol v9 (`rbs.solve`). The version constants in the
source are the source of truth if these ever drift. Older documents migrate
forward where noted below; older builds can't always read files saved by
newer ones, so share files with that in mind.

<details>
<summary>Migration details (for the curious)</summary>

- `.rbsc` v9–v13 migrate to v14. Versions 9 and 10 gain an empty attending
  directory, v11 moves attending work into week-by-week schedules, and v12
  drops a retired minimum-days setting. Migrated attendings start out eligible
  at all attending-managed clinics already in the workspace. Anything earlier
  is rejected with a clear message.
- New attendings and clinics start with no eligibility selected; only
  migrated workspaces get the "all clinics" starting point above.
- Catalogs at v8 and v9 migrate to v10 automatically. Clinic training-level
  rules use `capacity_per_resident` (a positive integer, default 1); staffing
  maxima count capacity points, while allocation percentages and minimum
  resident counts still count sessions and people. New documents and catalogs
  need a current build.
- A manual lock on a placeholder elective keeps its dates (saved under the
  placeholder rotation ID). Turning placeholders off still requires an
  elective on those dates, while previously named locks keep their original
  service. Older builds and solver binaries may reject a manual placeholder
  lock.

</details>

## How solving works, in brief

RBS turns your workspace into a self-contained problem — residents, rules,
clinic policy, locks, and the prior schedule as a starting hint — and hands it
to a separate solver process over a versioned JSON protocol. The solver
searches for a schedule that satisfies every hard rule, keeps compatible
prior assignments stable where it can, and then improves quality goals such
as clinic balance and fair precepting share. RBS validates the result against
the complete problem before it becomes your current schedule. If the result
doesn't validate, or the search runs out of time, your previous schedule
stays right where it was.

```text
UI / CLI / hosted adapters
        │  SolverProblem + SolverConfig (+ prior Schedule as a hint)
        ▼
public rbs.solver API ── versioned JSON process protocol
        │
        ▼
private rbs.solver.core (CP-SAT compilation and decoding)
        │  Schedule
        ▼
caller (which validates before accepting)
```

A timeout means "we ran out of time," not "your rules conflict." RBS says so
explicitly, and its diagnostics point at concrete fixes — a missing session, an
over-constrained week — rather than a bare "infeasible."

<details>
<summary>Solver details for the curious</summary>

- Attendings reach the main block search only as preceptor counts per
  attending-managed clinic half-day. Attendings who are interchangeable in a
  week share one availability class, so the model grows with how *differently*
  attendings are configured rather than with how many there are. After the
  search, a small model per academic week names who precepts and fills the
  rest of each attending's week (`rbs.solver.core.attending_envelope` and
  `attending_assignment`), then an annual refinement improves workload
  sharing without giving up higher-priority weekly goals.
- Weekly totals don't create precepting beyond resident demand. If other
  configured work can't fill a total, Schedule checks report the shortfall.
  Fixed precepting minimums, hand-entered work, and locks still apply even
  when residents don't need that coverage, and Flexible precepting ranges
  (including Flexible 0–0) can be exceeded to cover residents.
- Compilation, search, relaxed clinic-balance retries, attending completion,
  and infeasibility probes all share one solve deadline, with time reserved
  for retries. Portfolio candidates stay available until one completes
  attending assignment and passes final validation. If refinement runs out
  of time, completed baseline weeks are kept; if any week still lacks a
  baseline, the solve reports a timeout and keeps the previous schedule.
  Small-model costs and proven bounds are recorded separately, so a bounded
  improvement never masquerades as global optimality.
- Process clients add a 30-second watchdog beyond the configured solve time
  for startup, serialization, and shutdown. Callers may set an explicit
  transport timeout instead.

</details>

## For developers

RBS supports Python 3.11 and newer and uses the checked-in `uv.lock` so
everyone runs the same dependencies. Sync once, then use the `uv run` forms
below so you always pick up the locked environment:

```bash
uv sync --frozen --extra dev --extra desktop
uv lock --check
uv run --frozen --extra dev ruff check .
uv run --frozen --extra dev --extra desktop pytest -m "not solve"
```

Tests marked `solve` run a real CP-SAT search and judge what an anytime
solver returns inside a wall-clock budget, so they need a machine with CPU to
spare. Hosted CI deselects them; run the full suite locally when you touch
solver behavior:

```bash
uv run --frozen --extra dev --extra desktop pytest           # everything
uv run --frozen --extra dev --extra desktop pytest -m solve  # search tests only
```

For manual UI work, use a disposable database instead of the default desk:

```bash
uv run --frozen --extra dev rbs ui --db /tmp/rbs-agent.sqlite
uv run --frozen --extra dev rbs ui --desktop --db /tmp/rbs-agent-desktop.sqlite
uv run --frozen --extra dev rbs ui --cloud --db /tmp/rbs-agent-cloud.sqlite
```

The `--desktop` and `--cloud` flags preview chrome only — they don't exercise
native file APIs or real hosted identity and retention. Run the adapter tests
for those behaviors. Build the frozen desktop app with
`tools/build_desktop.sh` only when packaging or native integration calls for
it.

### Project map

| Path | What lives there |
| --- | --- |
| `src/rbs/models/` | Domain, document, and schedule contracts (start with `instance.py`) |
| `src/rbs/solver/` | Public solver contract, readiness checks, validation, and process client |
| `src/rbs/solver/core/` | Private CP-SAT compilation, objectives, solving, and decoding |
| `src/rbs/repository.py`, `src/rbs/workspaces.py` | Storage-neutral repository and command policy |
| `src/rbs/store*.py` | SQLite schema, migrations, and workspace/catalog persistence |
| `src/rbs/ui/` | Shared NiceGUI application (`*/ops.py` holds testable transformations) |
| `src/rbs/desktop/` | Native document lifecycle, recovery, settings, and diagnostics |
| `src/rbs/cloud/` | Proxy identity, per-user datasets, retention, and solve pool |
| `data/catalog.json` | Versioned default program catalog shipped with the app |
| `tests/` | Tests mirroring core, UI, solver, desktop, and cloud concerns |
| `tools/`, `packaging/` | Release, desktop bundle, signing, and disk-image tooling |

Workspaces flow through a small core with packaging adapters, and every
mutation carries the revision it read so a slow solve or second browser
session can't silently overwrite newer work:

```text
UI components → WorkspaceController → WorkspaceRepository
                                      ├─ SQLite Store (local/desktop)
                                      └─ per-user Stores (hosted)
```

The dependency rules that keep shared, desktop, and cloud code from leaking
into each other are enforced by `tests/test_packaging.py`. Start with
[AGENTS.md](AGENTS.md) for the full product and architecture boundaries
before making larger changes.

### Contributing habits

- Add one user-focused bullet under `Unreleased` in
  [CHANGELOG.md](CHANGELOG.md) for notable behavior changes. Describe the
  result, not the implementation. See [the release guide](docs/releases.md)
  for the full workflow — pushing a `vX.Y.Z` tag prepares that release's
  notes and publishes the macOS app.
- Application copy follows [the UI glossary](docs/ui-glossary.md) (terminology
  and capitalization) and [the visual system](docs/visual-system.md) (visual
  roles and their implementation sources).
- Don't commit local databases, solve output, rendered reports, or build
  artifacts.

## License

Copyright 2026 Jason Mitchell. Open Software License 3.0 — see
[LICENSE](LICENSE).
