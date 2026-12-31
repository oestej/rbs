# Changelog

## [Unreleased]

### Security

- NiceGUI 4.2 replaces the vulnerable `orjson` package in RBS Desktop and
  locked source installs. Existing documents need no conversion.

### Changed

- Resident details, time off, and clinic sessions have separate tabs. RBS
  prompts you to save unfinished edits before switching residents.
- Attending, rotation, and clinic editors hide irrelevant options.
- Exports, directory actions, and settings are easier to find across pages,
  including on narrow screens.
- Removing a special rotation now requires confirming dates and affected residents.
- You can lock placeholder electives manually or through today. Switching back
  to named electives keeps those dates locked.

### Fixed

- Solves enforce weekly Clinic minimums even when no block qualifies. Individual
  requirements can now fill a resident’s entire year.
- If the solver runs out of time assigning attendings, RBS keeps the prior
  schedule. Completed weeks remain usable if only refinement times out.
- **Data compatibility** — Older schedules with missing or extra curriculum
  blocks or misplaced fixed Clinic blocks open as out of date. File and solver
  formats are unchanged. Older builds may reject manual placeholder locks.
- Moving or unlocking a block preserves the resident’s other exact placements
  and grouping exemptions.
- Clinic calendars and exports leave new blocks blank until sessions are assigned
  and flag sessions at removed clinics. Clinic choices reflect each resident’s
  capacity points.
- **Desktop** — Save and Save As refuse to overwrite files if the new document
  would be too large to reopen.
- **Desktop** — Opening a document refreshes solve readiness. Changes in one
  window preserve unrelated preferences set in another.
- In the browser, **Save and close** clears the unsaved changes warning after
  a successful save or once you confirm the download.
- **Cloud** — Cleanup waits for pending edits and rechecks activity before
  deleting an idle workspace dataset.

## [0.2.1] - 2026-11-06

### Added

- `rbs ui` chooses an available local port and prints its address. An explicit
  `--port` still selects a fixed port.

- Choose eligible preceptors from either the attending or clinic editor. Existing
  workspaces keep all existing attending-managed clinics selected; new attendings and clinics start
  with no eligibility. Hand-entered and locked work can override eligibility.
  Capacity-managed clinics receive no precepting assignments; switching to
  capacity-managed clears eligibility and existing precepting work, including locks.
  New documents use schema 14 (schemas 9–13 migrate); older builds cannot read
  newly saved files. Solver protocol 9 requires matching solver binaries.

### Fixed

- Solves reserve time for relaxed clinic balance and attending completion, try
  alternative schedules when staffing cannot finish, and distinguish exhausted
  search time from conflicting rules. Diagnostic work and solver processes have
  bounded time allowances, and attending refinement no longer implies global
  optimality. Existing documents and solver protocol formats are unchanged.

- Clinic sessions restricted to selected sites use only those clinics' capacity.
  Required sessions no longer disappear when staffing is missing, and allocation
  can rearrange flexible sessions to avoid unnecessary overflow. Solve checks
  identify missing required sessions and unusable clinic choices. Older incomplete
  schedules still open as out of date, preserving their work for repair.

- Removing a clinic requires reassigning precepting work held in the saved
  schedule, including locked work and work hidden by vacation or schedule dates.
  The removal dialog identifies the affected attendings before any work is lost.

- Weekly attending totals no longer create unnecessary precepting assignments,
  including with Flexible Precepting set to 0–0. Unfilled totals are reported in
  Schedule checks and Solve details. Fixed precepting minimums and protected
  work still apply.

- Vacation and schedule-date changes preserve hand-entered and locked attending
  work across solves and saved files. Hidden work returns with its lock when the
  conflict is removed. Attending Schedule checks explain affected half-days, and
  Solve details keeps warnings and solver notes available after a solve.

- Saving an attending half-day without changes preserves the solved schedule
  and its metrics.
- Attending scheduling respects the configured worker limit and remaining solve time.
- Attending date and academic-week validation errors identify the attending by name.
- Managing attendings from the clinic editor protects unsaved changes and closes the
  editor before switching tabs.
- Saved documents open when locked attending work exceeds a clinic's Max attendings,
  and turning off through-today locking or unlocking that work keeps the solved schedule.
- Blocks, clinic sessions, and attending work can be edited on an out-of-date schedule.
  Work that no longer fits stays hidden in the working draft and returns if the change
  is undone. A warning reports anything left out because its resident, rotation, block
  length, attending, or clinic was removed.
- Solves reserve preceptors for resident sessions locked at an attending-managed clinic.
- **Desktop**: Closing the window clears the recovery checkpoint and removes temporary
  session files reliably, so cleanly closed documents do not reopen as recovered drafts.
- Header Save, Save as…, Close, Workspace settings, and solve-status pills stay current
  after workspace edits without reloading the page.
- Clinic closure edits keep each clinic's own closure names on shared dates, removing an
  unused training level cleans up its elective eligibility, resident locks respect
  individual overrides and waivers, and clinic PDF calendars normalize dashes and middle
  dots cleanly.
- Placeholder-elective solves honor elective locks, waiving a full rotation group
  validates cleanly, unstaffed training levels no longer block solves on rotation
  minimums, and time-limited solves preserve time for post-search clinic staffing polish
  and stability-first optimization without saving timed-out runs as working drafts.

### Removed

- Attendings no longer require a minimum number of distinct Attending Clinic days
  per week. Weekly category ranges and preferred schedules still apply.

### Changed

- Precepting Clinic work is shared more evenly within weeks and across the year,
  accounting for attending availability and category ranges while preserving
  existing assignments and higher-priority preferences.
- **Data compatibility:** Existing documents and working copies discard the retired
  clinic-day minimum while preserving attending work and schedules. Newly saved
  `.rbsc` files use schema 13 (schemas 9–12 migrate); older builds cannot open them.
  Solver protocol 8 requires matching solver binaries.

## [0.2.0] - 2026-09-30

### Added

- **Attendings:** A new Attendings tab brings together schedules, weekly targets,
  preferences, and vacation. Edit and lock work directly in the full-year calendar.
- **Scheduling:** Solves now schedule attendings while preserving hand-entered
  and locked work. Clinics can base resident capacity on the attendings scheduled
  to precept.
- **Clinic schedule:** Switch between resident and attending calendars, with
  filters and CSV/PDF exports for each.
- **Scheduling:** Failed solves explain blocking conflicts and suggest next steps
  in the workspace and `rbs schedule`.

### Changed

- Faster clinic site assignment and switching between resident and attending calendars.
- **Data compatibility:** Older `.rbsc` files (schemas 9–11) and catalogs (schemas
  8–9) migrate automatically. Newly saved files use `.rbsc` schema 12 and catalog
  schema 10; older builds cannot open them. Solver protocol 7 requires matching
  solver binaries.

## [0.1.14] - 2026-09-29

### Changed

- Rotations and Configuration show the selected section first, then prepare
  unopened sections while you are idle without replacing open editors.
- **Scheduling:** Preparing a solve is faster and uses a smaller model when
  quality goals are disabled, leaving more of the solve budget for scheduling.
- Main pages open faster, and large block schedules resize more smoothly while
  keeping rotation names readable.

### Added

- **Clinic schedule:** Right-click a resident’s clinic block to open their clinic
  schedule at the selected week. Hovering still shows the details card.
- **Block schedule:** Right-click a block to jump to its resident’s schedule or
  rotation configuration.
- **Clinic schedule:** Hover over or keyboard-focus a resident’s name to see their
  rotation, clinic rules, availability restrictions, and manual override details.

## [0.1.13] - 2026-09-19

### Changed

- **Desktop:** Clinic staffing now uses capacity points. Set Capacity per attending
  in the Clinic editor and Capacity per resident for each training level in Clinic
  block rules (default 1). These points apply to clinic attendance on every rotation,
  including allocation, capacity checks, and attending totals.
- **Data compatibility:** Documents and catalogs now use schemas 10 and 9;
  preceding schemas migrate with capacity defaulting to 1. Older builds cannot
  read newly saved files. Solver protocol 6 requires matching solver binaries;
  schedule output and settings formats are unchanged.

## [0.1.12] - 2026-09-18

### Security

- **Desktop:** Imported names remain literal text in action buttons, spreadsheet
  exports protect against embedded formulas, and malformed local access tokens
  are rejected without causing request errors. Saved documents are unchanged.

### Added

- **Rotations:** The Rotations screen now has an Export CSV button that
  downloads every rotation and its configured parameters as a single
  spreadsheet-friendly CSV file.
- **Configuration:** A new Use placeholder electives option, off by default,
  solves every elective slot as a generic gray Placeholder block with no
  clinic hours instead of matching elective preferences or backfilling with
  Clinic.

### Fixed

- **Desktop:** Editing solved schedules and checking save status do less repeated
  work. Clinic sections and edit menus load when opened, switching residents
  retains the directory search, and multi-attempt solves share model preparation
  to leave more of the time budget for finding a schedule. Saved file formats
  and scheduling priorities are unchanged.
- **Residents:** Ranking elective preferences is about an order of magnitude
  faster, and no longer slows down as the list grows. A resident's block and
  clinic schedule reports are now drawn when their tab is opened, and saving
  an edit redraws only the resident being edited instead of the whole tab —
  which also speeds up block, clinic, and lock edits, the more so the larger
  the program.
- **Scheduling:** Solve readiness now identifies when required rotation blocks
  need more resident-weeks than an overall or training-level maximum can hold,
  including resident-specific additions and waivers, instead of starting a
  solve that can only return infeasible.
- **Academic year:** Moving to a new academic year now clears resident rotation
  exceptions and overrides along with the block schedule and other
  year-specific entries.

## [0.1.11] - 2026-09-12

### Fixed

- **Schedules:** A locked clinic session from a previous draft is now kept as
  a one-off extra session when later edits leave it outside the rotation's
  clinic days, with a warning naming the session, instead of failing the
  solve as infeasible. A lock that genuinely cannot be kept — time off, the
  academic half-day, a vacation week, or an Away block — now explains exactly
  which rule blocks it instead of failing unexplained.
- **Editing:** Removing a manual lock is never refused because of unrelated
  workspace state. Loosening a lock always applies; other configuration the
  current rules reject is left for its own editor to repair.

## [0.1.10] - 2026-09-08

### Fixed

- **Academic year:** Moving a workspace to another academic year now asks for
  confirmation, carries reusable setup forward, and starts without schedules,
  time away, dated calendar entries, or manual placements from the prior year.
- **Clinic schedule:** CSV exports now use a native save dialog in RBS Desktop
  and write to the selected file.
- **Editing:** A form opened before another edit now reloads the current
  workspace instead of overwriting newer work.
- **Schedules:** Name, label, and color-only edits no longer mark the current
  schedule as out of date.
- **Rotations:** Standalone electives can now be changed between once per
  resident and repeatable when they are created or edited.

## [0.1.9] - 2026-09-08

### Fixed

- **Residents:** Manually adding a block of a rotation a resident takes more
  than once (such as FMED) stays available until every required block is on
  their schedule, instead of being blocked after the first one.

## [0.1.8] - 2026-09-08

### Changed

- **Block schedule:** The full academic-year schedule can now be exported as a
  landscape PDF, split between complete four-week blocks with resident and date
  headings repeated on every page.
- **Files:** Only the current file format opens. Older `.rbsc` files are
  rejected instead of being upgraded in place.
- **Clinic:** Scheduling a fixed Clinic block for a resident now places it
  on their block schedule immediately, with a solve still required
  afterwards. Removing the block clears that placement again.
- **Rotations:** The roomier shared elective properties editor separates
  general settings, training-level rules, and resident overrides into tabs.
  Training levels collapse for easier scanning, resident exceptions use the
  same focused dialogs and summary rows as other rule editors, and Save stays
  beside Close. Resident overrides can add an Elective Slot, funded by
  unallocated time or a direct elective block, or waive a direct elective
  block. The solver places Elective Slots like other elective blocks.
- **Scheduling:** A failed solve now names locked blocks that exceed a
  rotation's maximum or repeat a non-repeatable elective, instead of
  returning with no explanation.
- **Residents:** Identical duplicate locks are cleaned up automatically when
  a file opens, and saving the same block twice no longer creates another
  copy.
- **Clinic:** A closure day outside the academic year is rejected with an
  explanation instead of being saved.

## [0.1.7] - 2026-09-07

### Changed

- **Rotations:** Mandatory and available Elective services can now be kept
  contiguous with Clinic, FMED/Inpatient, or both for each training level.
  This grouping is one-way: every configured service block receives its
  selected companion blocks, while additional Clinic and FMED blocks remain
  free to schedule elsewhere.
- **Rotations:** Dense configuration screens now start from compact summaries:
  elective availability opens one four-week block at a time, multi-level rule
  editors collapse when several levels are configured, and repeated detail
  metadata and completion badges have been simplified.
- **Rotations:** The FMED rule editor now uses a large, near-full-window dialog
  with horizontal tabs for general, training-level, clinic, and named-resident
  override settings. FMED elective takes are always available year-round rather
  than carrying separate blackout rules.
- **Rotations:** All named-resident rotation additions, including fixed Clinic
  blocks and Mandatory or FMED services, prefer that resident's unallocated
  time before replacing a same-length Elective block. The Clinic resident
  exceptions screen also supports exempting a named resident from a direct
  Clinic requirement.
- **Rotations:** The Mandatory and standalone Elective editors now keep
  Save in the header next to the close button instead of Cancel and Save
  actions at the bottom. Closing, or picking another rotation, with
  unsaved changes asks whether to keep editing, discard the changes, or
  save them. Each section tracks its own edits, so simultaneous edits in
  Mandatory and Electives are each confirmed, and switching sections
  leaves unsaved edits in place.
- **Residents:** The resident editor now keeps Save changes (or Add
  resident) in the header next to the close button instead of Save and
  Cancel actions at the bottom.

### Fixed

- **Residents:** Adding or changing a block now saves it as an immediate
  calendar assignment with clinic half-days left open, while marking the case
  as needing a solve. The editor no longer falls back to a pending-only lock
  when the working schedule cannot be saved with it.
- **Residents:** The rotation menu in the block editor now clears its existing
  text when typing ahead, so a new search starts from an empty box instead of
  appending to the current selection.
- **Residents:** The rotation menu in the block editor now greys out Mandatory
  rotations the resident already has on their schedule, so they cannot be added
  a second time. Blocks pending solve count as scheduled, while Elective
  options may repeat and stay enabled. A new block also opens on the first
  still-available rotation instead of a greyed-out default, and saving a
  greyed-out rotation is rejected.
- **Residents:** The block editor now disables weeks that overlap another
  block or manual pin on the resident's schedule instead of offering them,
  and saving an overlapping range is rejected instead of displacing the
  existing block.
- **Residents:** Manually locked schedule blocks now show a "Locked" status
  instead of "Manual".
- **Residents:** The clinic schedule header now uses the same Show completed
  / Edit schedule order as the block schedule, and both headers pin those
  controls to the right so they no longer jump left when the row wraps.
- **Residents:** The block and clinic schedule editors now say "Return to
  view" instead of "Done editing". Every change already saves the moment it
  is made, so returning to view is navigation only and never required to
  save.
- **Residents:** The block schedule editor has a "Delete all unlocked"
  button with a confirmation step that deletes unlocked blocks together
  while keeping locked blocks. A new Solve is required afterwards. The
  button is hidden when the resident has no unlocked blocks.
- **Residents:** Elective preferences no longer need Add or Save buttons.
  Choosing a service in the (now clearly marked) add menu appends it at
  once, and reordering or removing requests saves automatically.
- **Residents:** The New resident form no longer shows the continuity
  clinic half-days section; like vacation and days off, it is configured
  when editing the resident instead.
- **Residents and Clinic schedule:** PDF exports now open in a new browser
  window instead of downloading. In the desktop app they open in the
  user's preferred PDF viewer rather than inside the app window.
- **PDF exports:** Every page now shows the export date and time in the top
  right, with a readable month, AM/PM time, and local time zone.

## [0.1.6] - 2026-09-07

### Changed

- **Residents:** Block schedule editing now presents assignments, manual pins,
  and unscheduled gaps in one chronological view, with calendar dates alongside
  week numbers. Adding or editing an exact block places it on the working
  schedule immediately and pins it for the next solve instead of leaving it in
  a separate pending list.

### Fixed

- **Residents:** Resident lists and selection menus now sort alphabetically by
  last name, using the first name for residents with a single-name record.
- **Rotations:** Mandatory and Elective selection menus, including eligible
  rotation choices, now sort alphabetically by code, with the rotation name used
  when a code is unavailable.
- **Scheduling:** Clinic half-day capacity is now a rule the solver plans around instead
  of a check applied to the finished schedule. A half-day can no longer be given more
  residents than every open clinic can seat between them, which is what produced
  schedules that were generated and then rejected.
- **Scheduling:** A solve no longer reports a clinic placement failure when one of its
  concurrent attempts produced a usable schedule. Attempts were compared on objective
  alone, so a rejected result could displace a valid one from the same solve.

## [0.1.5] - 2026-09-06

### Added

- **Clinic:** Closure days can now be copied from one clinic to another without
  replacing destination-only dates.

### Changed

- **Rotations and Clinic:** Minimum concurrent staffing fields and guidance now
  make clear that a configured minimum applies in every academic week, including
  weeks when no block would otherwise be placed.

### Fixed

- **Scheduling:** Solve now stops before search for provable configuration conflicts,
  marks the workspace as `Cannot solve`, and links each issue to its editor. Checks
  identify missing Clinic fallbacks for Elective block shapes, impossible weekly
  staffing minimums, and required blocks longer than their consecutive-week limit.
- **Scheduling:** Solve results now distinguish block infeasibility, search timeouts,
  model-build failures, and a feasible block schedule whose clinic placement failed;
  diagnostic actions can open the relevant Clinic, resident, rotation, or Special
  event configuration.
- **Scheduling:** Invalid post-solve clinic placements are no longer saved. Existing
  drafts are retained, and the result explicitly says when a generated schedule was
  rejected.
- **Clinic:** Capacity validation now reports each affected half-day once using its
  final headcount, then groups failures by clinic with the peak overflow and suggested
  resolutions instead of repeating an error as every resident is assigned.
- **Scheduling:** Exact compile-time configuration errors remain consolidated instead
  of expanding into a misleading error for every resident, while genuine resident
  vacation-coverage failures retain their focused explanation.
- **Scheduling:** Solver diagnostics that are taller than the screen now scroll
  inside their dialog so every conflict and suggested resolution remains reachable.
- **Rotations:** Changing a mandatory block configuration's length now persists
  when the rotation is saved instead of silently reverting to its previous length.

## [0.1.4] - 2026-09-06

### Added

- **Rotations:** Each block shape in a mandatory rotation's training-level
  rules now has its own Mandatory / Elective / Both switch, so one service
  can be required in some shapes and offered as an elective in others. New
  shapes start as Mandatory.
- **Rotations:** Resident exceptions can now waive a resident out of a
  mandatory block, freeing those weeks as unscheduled time, and an extra
  mandatory placement can be funded from a training level's unallocated
  weeks instead of replacing an elective block.
- **Rotations:** Adding a mandatory or standalone elective rotation now uses
  the same full-screen editor as editing, with every option available up
  front.

### Changed

- **Rotations:** Elective availability for a mandatory service is derived
  from its per-shape switches and the Elective curriculum when saving,
  replacing the separate "available as elective" checkboxes and block-size
  picker. Repeatable-as-elective is still configurable per service.
- **Rotations:** Growing a mandatory requirement spends a training level's
  unscheduled weeks first and Elective time second, and saving is rejected
  when the requirement would exceed that level's maximum total weeks.
- **Clinic:** Updating clinic block rules now reports how many locked
  placements were released.
- **Data compatibility:** Existing workspaces open unchanged with no
  migration. Workspaces that use waivers or unallocated-funded overrides
  cannot be opened by older builds.

### Fixed

- **Rotations:** Adding a training year to a standalone elective after it
  was created now extends that elective's eligible years instead of leaving
  it on the previous set.

## [0.1.3] - 2026-09-06

### Added

- **Rotations:** Elective time is authored directly from Shared elective
  properties: each training level's Elective block lengths and block counts are
  set against that level's unscheduled-week budget, which an over-allocation
  blocks until it is corrected. Elective blocks previously appeared only as a
  side effect of adding a Mandatory requirement or enabling an elective option.

### Changed

- **Rotations:** Shared elective properties and the FMED/Inpatient card report
  their block schedule color instead of offering a palette inline; the color is
  chosen in the same pop-out editor as the rest of those rules. Changing only a
  color still leaves a solved schedule in place.

## [0.1.2] - 2026-09-05

### Added

- **Scheduling:** Programs with no protected teaching time can turn the recurring
  academic half-day off entirely, and individual weeks can cancel theirs to
  record conference or holiday weeks that displace teaching.
- **Scheduling:** Training levels show how many of their weeks are allocated and
  how many are still unscheduled, and solving stays blocked with a per-level
  message until every enrolled level's weeks are allocated.

### Changed

- **Clinic:** Allocation targets are stored as whole-number percents (0–100);
  fractions of a percent are rejected and existing files convert automatically.
- **Rotations:** New requirements spend each training level's unscheduled weeks
  first, drawing on Elective time only for the remainder, with live budget
  feedback in the editor.
- **Clinic:** Every Clinic Block week grid now starts on Monday, matching the
  capacity grid and schedule views.
- **Scheduling:** Curricula may be partially built while editing; only
  over-allocating past the calendar length is rejected.

### Fixed

- **Workspaces:** Renaming no longer fails with a revision conflict after
  another save lands first, and repeat submits are harmless no-ops.
- **Residents:** The New resident form focuses the Full name field on open.
- **Clinic:** "Add closure day" opens the clinic editor on the Exceptions tab.

## [0.1.1] - 2026-09-05

### Changed

- **Desktop:** Opening the macOS disk image now shows a drag-to-Applications installer window, with the application on the left and Applications on the right.
- **Rotations:** New workspaces now include default FMED/Inpatient and Clinic block rotations, which cannot be added from the Mandatory editor.
- **Application:** Added a variety of early usability enhancements.

## [0.1.0] - 2026-09-03

### Added

- **Scheduling:** Build full-year residency block schedules with configurable
  rotations, curricula, clinic rules, electives, vacations, locks, and academic
  events.
- **Solver:** Run CP-SAT solves through a versioned standalone process boundary,
  retain stable assignments where possible, and report actionable diagnostics
  when a schedule is infeasible.
- **Desktop:** Edit durable `.rbsc` workspace documents with save-state tracking,
  crash recovery, application settings, and clinic or resident report exports.
- **Cloud:** Run the shared workspace UI for multiple proxy-authenticated users
  with per-user data isolation, retention controls, and bounded solve capacity.
- **Release notes:** Read the product changelog from the About dialog in local,
  desktop, and hosted interfaces.
- **Releases:** Download a macOS disk image built from the tagged commit, with
  that release's changelog section as its published description.

[Unreleased]: https://github.com/oestej/rbs/compare/v0.2.1...HEAD
[0.2.1]: https://github.com/oestej/rbs/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/oestej/rbs/compare/v0.1.14...v0.2.0
[0.1.14]: https://github.com/oestej/rbs/compare/v0.1.13...v0.1.14
[0.1.13]: https://github.com/oestej/rbs/compare/v0.1.12...v0.1.13
[0.1.12]: https://github.com/oestej/rbs/compare/v0.1.11...v0.1.12
[0.1.11]: https://github.com/oestej/rbs/compare/v0.1.10...v0.1.11
[0.1.10]: https://github.com/oestej/rbs/compare/v0.1.9...v0.1.10
[0.1.9]: https://github.com/oestej/rbs/compare/v0.1.8...v0.1.9
[0.1.8]: https://github.com/oestej/rbs/compare/v0.1.7...v0.1.8
[0.1.7]: https://github.com/oestej/rbs/compare/v0.1.6...v0.1.7
[0.1.6]: https://github.com/oestej/rbs/compare/v0.1.5...v0.1.6
[0.1.5]: https://github.com/oestej/rbs/compare/v0.1.4...v0.1.5
[0.1.4]: https://github.com/oestej/rbs/compare/v0.1.3...v0.1.4
[0.1.3]: https://github.com/oestej/rbs/compare/v0.1.2...v0.1.3
[0.1.2]: https://github.com/oestej/rbs/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/oestej/rbs/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/oestej/rbs/releases/tag/v0.1.0
