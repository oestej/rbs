"""Workspace UI session: navigation state and tab-local refresh."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from rbs.catalog import current_blank_instance, current_sample_instance
from rbs.models.color_scheme import ColorScheme
from rbs.models.instance import SchedulerInput
from rbs.models.schedule import Schedule
from rbs.models.workspace import Workspace, WorkspaceConflictError
from rbs.product import ProductConfig
from rbs.repository import WorkspaceRepository
from rbs.solver.working_draft import left_out_of_draft
from rbs.ui.clinic.projection import ClinicScheduleView
from rbs.ui.host import LocalHost, Principal, WorkspaceHost
from rbs.ui.locks import refresh_locks_through_today
from rbs.workspaces import InstanceEditImpact, WorkspaceController

if TYPE_CHECKING:
    from rbs.solver.readiness import ReadinessResult

TAB_NAMES = (
    "block_schedule",
    "clinic_schedule",
    "residents",
    "attendings",
    "rotations",
    "clinic",
    "settings",
)


def _warn_about_work_left_out(
    before: Workspace,
    instance: SchedulerInput,
    saved: Workspace,
) -> None:
    """Say so when an edit turned an out-of-date schedule into a draft with less in it.

    The count comes from the schedule as it was, so it reports what the changed
    inputs took away rather than whatever the edit itself removed.
    """
    if (
        before.stale_schedule is None
        or saved.schedule is None
        or not saved.schedule.is_working_draft
    ):
        return
    message = left_out_of_draft(instance, before.stale_schedule).message
    if message is not None:
        from nicegui import ui

        ui.notify(message, type="warning", multi_line=True)


@runtime_checkable
class UiElement(Protocol):
    """The NiceGUI element surface a workspace session holds onto.

    Sessions only need ``clear``/``classes`` plus context-manager mounting;
    anything richer (``props``, ``client``, tab handles) lives behind the
    concrete element in the rendering modules, not the session state.
    """

    def clear(self) -> None: ...

    def classes(self, *args: object, **kwargs: object) -> UiElement: ...

    def __enter__(self) -> UiElement: ...

    def __exit__(self, *args: object) -> object: ...


@dataclass
class PanelRegion:
    """A sub-panel of a tab that a narrow edit can redraw on its own.

    ``render`` owns clearing and refilling ``panel``; the session only decides
    whether that is enough. Register a region only where the rest of its tab
    cannot be affected by the edits that target it.
    """

    tab: str
    panel: UiElement
    render: Callable[[], None]


RenderTab = Callable[["WorkspaceSession", str], None]
MountShell = Callable[["WorkspaceSession"], None]
RefreshStatus = Callable[["WorkspaceSession"], None]


@dataclass
class WorkspaceSession:
    """Mutable UI session for one browser page.

    Chrome (header tabs and tab panels) is mounted once per workspace identity.
    Saving an instance or finishing a solve refreshes the visible tab instead of
    tearing down the page.
    """

    store: WorkspaceRepository
    workspace_host: WorkspaceHost | None = field(default=None, repr=False)
    principal: Principal | None = field(default=None, repr=False)
    workspace_id: int | None = None
    resident_id: str | None = None
    attending_id: str | None = None
    attending_schedule_editing: bool = False
    rotation_id: str | None = None
    show_past_block_weeks: bool = False
    show_past_clinic_weeks: bool = False
    clinic_site: str = "all"
    clinic_schedule_view: ClinicScheduleView = "residents"
    clinic_section: str = "clinic_sites"
    rotation_section: str = "rotation_summary"
    settings_section: str = "settings_general"
    resident_block_schedule_editing: bool = False
    resident_schedule_editing: bool = False
    resident_schedule_section: str = "resident_block_schedule"
    resident_focus_week: int | None = None
    active_tab: str = "block_schedule"
    solving: bool = False
    theme: UiElement | None = field(default=None, repr=False)
    chrome_scheme: ColorScheme | None = field(default=None, repr=False)
    header: UiElement | None = field(default=None, repr=False)
    body: UiElement | None = field(default=None, repr=False)
    navigation: UiElement | None = field(default=None, repr=False)
    download_chip: UiElement | None = field(default=None, repr=False)
    download_chip_tooltip: UiElement | None = field(default=None, repr=False)
    workspace_dialog: UiElement | None = field(default=None, repr=False)
    solve_chip: UiElement | None = field(default=None, repr=False)
    solve_chip_tooltip: UiElement | None = field(default=None, repr=False)
    solve_details_button: UiElement | None = field(default=None, repr=False)
    save_button: UiElement | None = field(default=None, repr=False)
    save_as_item: UiElement | None = field(default=None, repr=False)
    panels: dict[str, UiElement] = field(default_factory=dict, repr=False)
    regions: dict[str, PanelRegion] = field(default_factory=dict, repr=False)
    stale_panels: set[str] = field(default_factory=set, repr=False)
    _render_tab: RenderTab | None = field(default=None, repr=False)
    _mount: MountShell | None = field(default=None, repr=False)
    _refresh_status: RefreshStatus | None = field(default=None, repr=False)
    _recovery_error: str | None = field(default=None, repr=False)
    _leave_guard_baseline: tuple[int, int] | None = field(default=None, repr=False)
    _readiness: tuple[tuple[int, int, date], ReadinessResult] | None = field(
        default=None, repr=False,
    )
    _render_workspace: Workspace | None = field(default=None, repr=False)
    _select_resident_in_directory: Callable[[str | None], bool] | None = field(
        default=None, repr=False,
    )

    def __post_init__(self) -> None:
        # A session built without a host is the desktop case: one database, one
        # assumed caller. Filling it in here keeps every call site downstream
        # able to treat both fields as present.
        if self.workspace_host is None:
            self.workspace_host = LocalHost(self.store)
        if self.principal is None:
            self.principal = self.workspace_host.principal(None)

    @property
    def product(self) -> ProductConfig:
        """Product decisions inherited from this session's packaging host."""
        assert self.workspace_host is not None
        return self.workspace_host.product

    def workspace(self) -> Workspace | None:
        """Return the current workspace without changing it."""
        if self.workspace_id is None:
            return None
        if self._render_workspace is not None and self._render_workspace.id == self.workspace_id:
            return self._render_workspace
        try:
            return self.store.get(self.workspace_id)
        except KeyError:
            return None

    @contextmanager
    def render_snapshot(self, workspace: Workspace) -> Iterator[None]:
        """Reuse one snapshot during a synchronous render, never across UI events."""
        previous = self._render_workspace
        self._render_workspace = workspace
        try:
            yield
        finally:
            self._render_workspace = previous

    def refresh_automatic_locks(
        self,
        workspace: Workspace,
        *,
        today: date | None = None,
    ) -> Workspace:
        """Apply the through-today policy as an explicit, revisioned command."""
        self._require_active_snapshot(workspace)
        if workspace.instance.lock_through_today and workspace.schedule is not None:
            refreshed = refresh_locks_through_today(
                workspace.instance,
                workspace.schedule,
                today or date.today(),
            )
            if refreshed != workspace.instance:
                workspace = WorkspaceController(self.store).save_instance(
                    workspace,
                    refreshed,
                    impact=InstanceEditImpact.CURRENT_SCHEDULE_CONSTRAINT,
                )
        return workspace

    def reset_navigation(self, workspace_id: int | None) -> None:
        self.workspace_id = workspace_id
        # Independent documents can reuse both the workspace ID and revision.
        self._readiness = None
        self._leave_guard_baseline = None
        self._select_resident_in_directory = None
        self.resident_id = None
        self.attending_id = None
        self.attending_schedule_editing = False
        self.rotation_id = None
        self.show_past_block_weeks = False
        self.show_past_clinic_weeks = False
        self.clinic_site = "all"
        self.clinic_schedule_view = "residents"
        self.clinic_section = "clinic_sites"
        self.rotation_section = "rotation_summary"
        self.settings_section = "settings_general"
        self.resident_block_schedule_editing = False
        self.resident_schedule_editing = False
        self.resident_schedule_section = "resident_block_schedule"
        self.resident_focus_week = None
        self.active_tab = "block_schedule"
        self.solving = False

    def persist_instance(
        self,
        workspace: Workspace,
        instance: SchedulerInput,
        *,
        impact: InstanceEditImpact = InstanceEditImpact.SOLVER_INPUT,
        draft_schedule: Schedule | None = None,
        region: str | None = None,
        refresh: bool = True,
    ) -> Workspace:
        """Save an instance edit and redraw what it can have changed.

        ``region`` names a registered sub-panel that already covers the edit, so
        the rest of its tab is left standing. Pass it only when nothing outside
        that region can render the fields being edited.

        With ``refresh=False``, the caller updates the affected UI itself after
        this returns. Other panels and status chrome still reflect the edit.
        """
        self._require_active_snapshot(workspace)
        try:
            saved = WorkspaceController(self.store).save_instance(
                workspace,
                instance,
                impact=impact,
                draft_schedule=draft_schedule,
            )
        except WorkspaceConflictError:
            self._refresh_after_conflict()
            raise
        _warn_about_work_left_out(workspace, instance, saved)
        if not impact.preserves_current_schedule:
            from rbs.attending_schedule import preserved_attending_work_issues

            before = set(preserved_attending_work_issues(
                workspace.instance, workspace.latest_schedule,
            ))
            added = [issue for issue in preserved_attending_work_issues(
                saved.instance, saved.latest_schedule,
            ) if issue not in before]
            if added:
                from nicegui import ui

                ui.notify("\n".join(issue.message for issue in added[:3]),
                          type="warning", multi_line=True)
        documents = getattr(self.workspace_host, "document_io", None)
        sync_settings = getattr(documents, "sync_application_settings", None)
        if sync_settings is not None:
            sync_settings(saved.instance)
        with self.render_snapshot(saved):
            self.touch()
            self.mark_stale()
            if refresh:
                if region is None or not self.refresh_region(region):
                    self.refresh_visible()
        return saved

    def persist_schedule(
        self,
        workspace: Workspace,
        schedule: Schedule,
        *,
        refresh: bool = True,
    ) -> Workspace:
        self._require_active_snapshot(workspace)
        try:
            saved = WorkspaceController(self.store).save_schedule_edit(workspace, schedule)
        except WorkspaceConflictError:
            self._refresh_after_conflict()
            raise
        _warn_about_work_left_out(workspace, workspace.instance, saved)
        with self.render_snapshot(saved):
            self.touch()
            self.mark_stale()
            if refresh:
                self.refresh_visible()
        return saved

    def _require_active_snapshot(self, workspace: Workspace) -> None:
        if self.workspace_id is None or workspace.id != self.workspace_id:
            raise WorkspaceConflictError(
                "the open workspace changed; reload it before saving"
            )

    def _refresh_after_conflict(self) -> None:
        """Replace a stale editor with current data before surfacing its conflict."""
        if self.workspace_dialog is not None:
            close = getattr(self.workspace_dialog, "close", None)
            if callable(close):
                close()
            self.workspace_dialog = None
        self.mark_stale()
        self.refresh_visible()

    def touch(self) -> None:
        """Record that this caller changed something.

        Mutation accounting happens at the repository commit boundary. This
        method only refreshes status chrome after the command completes.
        """
        if self._refresh_status is not None:
            self._refresh_status(self)

    def mark_stale(self, *tabs: str) -> None:
        self.stale_panels.update(tabs or TAB_NAMES)

    def register_region(
        self,
        name: str,
        tab: str,
        panel: UiElement,
        render: Callable[[], None],
    ) -> None:
        """Expose a sub-panel of ``tab`` that an edit can redraw by itself."""
        self.regions[name] = PanelRegion(tab=tab, panel=panel, render=render)

    def refresh_region(self, name: str) -> bool:
        """Redraw one region, or report that it is no longer mounted.

        A caller that gets ``False`` still owes its tab a full refresh: the
        region belongs to a torn-down render, or was never registered.
        """
        region = self.regions.get(name)
        if region is None:
            return False
        if getattr(region.panel, "is_deleted", False):
            del self.regions[name]
            return False
        region.render()
        self.stale_panels.discard(region.tab)
        return True

    def refresh_visible(self) -> None:
        self.refresh_panel(self.active_tab)

    def refresh_panel(self, name: str) -> None:
        panel = self.panels.get(name)
        if panel is None or self._render_tab is None:
            self.stale_panels.discard(name)
            return
        for region_name, region in list(self.regions.items()):
            if region.tab == name:
                del self.regions[region_name]
        panel.clear()
        with panel:
            self._render_tab(self, name)
        self.stale_panels.discard(name)

    def on_tab_change(self, value) -> None:
        value = getattr(value, "value", value)
        name = getattr(value, "name", value)
        if name not in TAB_NAMES:
            return
        self.active_tab = name
        if name in self.stale_panels:
            self.refresh_panel(name)

    def rebuild(self) -> None:
        """Remount chrome after a workspace identity change."""
        if self._mount is None:
            return
        self.panels.clear()
        self.regions.clear()
        self.navigation = None
        self.stale_panels.clear()
        self._mount(self)

    def create_sample(self) -> None:
        instance = current_sample_instance()
        workspace = self.store.create(
            f"Sample {instance.academic_year}",
            instance,
            is_sample=True,
        )
        self.reset_navigation(workspace.id)
        self.rebuild()

    def create_blank(self) -> None:
        instance = current_blank_instance()
        workspace = self.store.create("Untitled", instance)
        self.reset_navigation(workspace.id)
        self.rebuild()

    def switch_workspace(self, workspace_id: int) -> None:
        if workspace_id == self.workspace_id:
            return
        self.reset_navigation(workspace_id)
        self.store.set_current(workspace_id)
        self.rebuild()
