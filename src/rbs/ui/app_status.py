"""Header status chips, banners, and workspace-state summaries."""

from __future__ import annotations

from datetime import date

from rbs.models.enums import SolverStatus
from rbs.models.instance import SolverProblem
from rbs.models.workspace import DownloadState, Workspace
from rbs.solver.readiness import ReadinessResult, check_solve_readiness
from rbs.ui.app_documents import (
    _document_io,
    _notify_recovery_error,
    document_summary,
)
from rbs.ui.session import WorkspaceSession
from rbs.ui.solve_details import refresh_solve_details_button
from rbs.ui.workspaces import file_handle
from rbs.ui.workspaces.close import save_target_props
from rbs.ui.workspaces.status import (
    PILL_ALERT,
    PILL_MUTED,
    PILL_WARN,
    download_summary,
    pill_classes,
)


def solve_summary(
    workspace: Workspace,
    readiness: ReadinessResult | None = None,
) -> tuple[str, str] | None:
    """A compact read on whether the schedule reflects the current inputs.

    ``None`` where there is nothing worth saying - a solved, complete schedule
    needs no pill, and a header that is always full of badges stops being read.
    """
    readiness = readiness if readiness is not None else _workspace_readiness(workspace)
    if not readiness.ready:
        if readiness.issues and all(
            issue.code == "unallocated_weeks" for issue in readiness.issues
        ):
            return "Needs allocation", PILL_ALERT
        return "Cannot solve", PILL_ALERT
    if workspace.solution_is_out_of_date:
        return "Schedule out of date", PILL_WARN
    if workspace.schedule is None:
        return (
            ("Schedule out of date", PILL_WARN)
            if workspace.stale_schedule
            else (
                "Not solved",
                PILL_MUTED,
            )
        )
    if workspace.schedule.meta.status not in {
        SolverStatus.FEASIBLE,
        SolverStatus.OPTIMAL,
    }:
        return "Needs solve", PILL_WARN
    if _workspace_open_week_count(workspace):
        return "Needs solve", PILL_WARN
    return None


def _solve_chip(session: WorkspaceSession, workspace: Workspace) -> None:
    from nicegui import ui

    session.solve_chip = ui.badge(color=None)
    with session.solve_chip:
        session.solve_chip_tooltip = ui.tooltip("")
    _refresh_solve_chip(session, workspace)


def _download_chip(session: WorkspaceSession, workspace: Workspace) -> None:
    from nicegui import ui

    session.download_chip = ui.badge(color=None)
    with session.download_chip:
        session.download_chip_tooltip = ui.tooltip("")
    _refresh_download_chip(session, workspace)


def _refresh_solve_chip(
    session: WorkspaceSession, workspace: Workspace | None = None,
) -> None:
    workspace = workspace if workspace is not None else session.workspace()
    if workspace is None or session.solve_chip is None:
        return
    readiness = session_readiness(session, workspace)
    summary = solve_summary(workspace, readiness)
    tooltip_text = _workspace_status(workspace, readiness)
    if session.solve_chip_tooltip is not None:
        session.solve_chip_tooltip.set_text(tooltip_text)
    if summary is None:
        session.solve_chip.set_visibility(False)
        return
    label, tone = summary
    session.solve_chip.set_visibility(True)
    session.solve_chip.text = label
    session.solve_chip.classes(replace=f"{pill_classes(tone)} shrink-0")


def _refresh_save_controls(session: WorkspaceSession, workspace: Workspace) -> None:
    if session.save_button is not None:
        session.save_button.props(save_target_props(workspace, force_picker=False))
        if workspace.is_sample:
            session.save_button.props("disable")
        else:
            session.save_button.props(remove="disable")
    if session.save_as_item is not None:
        session.save_as_item.props(save_target_props(workspace, force_picker=True))


def _refresh_status_chips(session: WorkspaceSession) -> None:
    """Update the header pills in place, without remounting the page."""
    workspace = session.workspace()
    if workspace is None:
        return
    _refresh_download_chip(session, workspace)
    _refresh_save_controls(session, workspace)
    refresh_solve_details_button(session)
    _refresh_solve_chip(session, workspace)


def _refresh_download_chip(
    session: WorkspaceSession, workspace: Workspace | None = None,
) -> None:
    from nicegui import ui

    workspace = workspace if workspace is not None else session.workspace()
    if workspace is None or session.download_chip is None:
        return
    documents = _document_io(session)
    if workspace.is_sample:
        label, tone = "Sample Data", PILL_ALERT
        file_is_out_of_date = False
    elif documents is None:
        label, tone = download_summary(workspace)
        file_is_out_of_date = workspace.download_state is not DownloadState.CURRENT
    else:
        file_is_out_of_date = _document_dirty(documents, workspace)
        label, tone = document_summary(documents, dirty=file_is_out_of_date)
        _notify_recovery_error(session, documents)
    show_chip = (
        workspace.is_sample
        or documents is not None
        or workspace.download_state is not DownloadState.NEVER
    )
    session.download_chip.text = label
    session.download_chip.classes(
        replace=f"{pill_classes(tone)} shrink-0" + ("" if show_chip else " hidden")
    )
    session.download_chip.set_visibility(show_chip)
    if session.download_chip_tooltip is not None:
        path_text = (
            str(documents.path)
            if documents is not None and documents.path is not None
            else ""
        )
        session.download_chip_tooltip.set_text(path_text)
        session.download_chip_tooltip.set_visibility(bool(path_text))
    file_handle.set_unsaved(
        ui,
        _should_warn_before_leave(session, workspace, file_is_out_of_date),
    )


def _document_dirty(documents, workspace: Workspace) -> bool:
    # Packaging adapters may support checking the snapshot already on screen.
    check = getattr(documents, "is_dirty", None)
    return check(workspace) if check is not None else documents.dirty


def _should_warn_before_leave(
    session: WorkspaceSession,
    workspace: Workspace,
    file_is_out_of_date: bool,
) -> bool:
    """Warn only for changes made after this page opened.

    Download state describes the user's file, not whether this browser page has
    changed anything. Treating a never-downloaded or previously stale workspace
    as a page edit caused a warning on every reload. The first rendered revision
    is the quiet baseline; a later revision can arm the guard until the file is
    current again.
    """
    current = (workspace.id, workspace.workspace_revision)
    baseline = session._leave_guard_baseline
    if baseline is None or baseline[0] != workspace.id:
        session._leave_guard_baseline = current
        return False
    return file_is_out_of_date and current[1] != baseline[1]


def _workspace_status(
    workspace: Workspace,
    readiness: ReadinessResult | None = None,
) -> str:
    readiness = readiness if readiness is not None else _workspace_readiness(workspace)
    if not readiness.ready:
        return "Cannot solve · " + "; ".join(readiness.errors)
    if workspace.solution_is_out_of_date:
        return "Solution out of date"
    schedule = workspace.schedule
    if schedule is None:
        return "No schedule"
    open_weeks = _workspace_open_week_count(workspace)
    if open_weeks:
        noun = "week" if open_weeks == 1 else "weeks"
        return f"Needs solve · {open_weeks} schedule {noun} open"
    if schedule.meta.status not in {SolverStatus.FEASIBLE, SolverStatus.OPTIMAL}:
        return "Needs solve · manual schedule changes require reconciliation"
    status = f"{schedule.meta.status.value} · {schedule.meta.engine}"
    if (
        schedule.meta.solver_status is not None
        and schedule.meta.solver_status is not schedule.meta.status
    ):
        status += f" · solver {schedule.meta.solver_status.value}"
    if schedule.meta.wall_time_seconds is not None:
        status += f" · {schedule.meta.wall_time_seconds:.2f}s"
    return status


def _workspace_unallocated_weeks(workspace: Workspace) -> tuple[str, ...]:
    """Training levels still holding unscheduled weeks, in the program's words."""
    return tuple(
        issue.message
        for issue in _workspace_readiness(workspace).issues
        if issue.code == "unallocated_weeks"
    )


def _workspace_readiness(workspace: Workspace) -> ReadinessResult:
    return check_solve_readiness(
        SolverProblem.from_instance(workspace.instance),
        reference_schedule=workspace.latest_schedule,
    )


def session_readiness(session: WorkspaceSession, workspace: Workspace) -> ReadinessResult:
    """Readiness for one workspace snapshot, checked once per revision.

    Status chrome refreshes after every accepted edit and asks more than once
    per refresh, so the result is kept on this page's session. Every change
    to the instance or schedule advances the workspace revision, and the date
    is part of the key because automatic locking depends on it.
    """
    key = (workspace.id, workspace.workspace_revision, date.today())
    cached = getattr(session, "_readiness", None)
    if cached is not None and cached[0] == key:
        return cached[1]
    readiness = _workspace_readiness(workspace)
    session._readiness = (key, readiness)
    return readiness


def _workspace_open_week_count(workspace: Workspace) -> int:
    schedule = workspace.schedule
    if schedule is None:
        return 0
    expected = set(range(1, workspace.instance.calendar.weeks + 1))
    grid = schedule.week_grid
    return sum(
        len(expected - {int(week) for week in grid.get(resident.id, {})})
        for resident in workspace.instance.residents
    )


def _retention_banner(session: WorkspaceSession) -> None:
    """Warn about a desk that is approaching its retention window.

    Rendered only where a host actually expires things, so the desktop build
    shows no retention chrome at all rather than a disabled version of it.
    """
    from datetime import UTC, datetime

    from nicegui import ui

    status = session.workspace_host.session_status(session.principal)
    now = datetime.now(UTC)
    if status is None or not status.should_warn(now):
        return
    days = max(0, status.remaining(now).days)
    with ui.row().classes("rbs-retention-banner w-full items-center gap-2 rounded p-3"):
        ui.icon("schedule").classes("rbs-text-warning")
        ui.label(
            f"This desk is closed automatically in {days} day{'s' if days != 1 else ''} "
            "if nothing changes. Save anything you want to keep."
        ).classes("rbs-type-body")


def _eviction_banner(session: WorkspaceSession) -> None:
    """Tell a returning user what happened, instead of showing an empty desk."""
    from nicegui import ui

    notice = session.workspace_host.eviction_notice(session.principal)
    if notice is None:
        return
    count = notice.workspace_count
    noun = "workspace" if count == 1 else "workspaces"
    with ui.row().classes("rbs-eviction-banner w-full items-start gap-3 rounded p-3"):
        ui.icon("info").classes("rbs-text-warning")
        ui.label(
            f"Your {count} {noun} {'was' if count == 1 else 'were'} closed on "
            f"{notice.evicted_at:%d %B %Y} after going unused. Open a saved file "
            "to pick up where you left off."
        ).classes("rbs-type-body")
        acknowledge = getattr(session.workspace_host, "acknowledge_eviction", None)
        if acknowledge is not None:
            ui.button(
                "Dismiss",
                on_click=lambda: (acknowledge(session.principal), session.rebuild()),
            ).props("flat dense no-caps")
