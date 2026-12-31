"""Application shell: header/body mount, navigation, and tab rendering."""

from __future__ import annotations

import json
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import date
from functools import partial

from rbs.logging import (
    get_logger,
)
from rbs.models.color_scheme import (
    DEFAULT_INK_COLOR,
    ColorScheme,
    accessible_text_color,
    contrasting_text_color,
)
from rbs.models.enums import RotationKind
from rbs.models.instance import SchedulerInput
from rbs.models.schedule import Schedule
from rbs.models.workspace import Workspace, WorkspaceConflictError
from rbs.ui import page_shells
from rbs.ui.app_branding import (
    DANGER_COLOR,
    EMPTY_WORKSPACE_ARROW,
    FAVICON_URL,
    SUCCESS_COLOR,
    WARNING_COLOR,
)
from rbs.ui.app_documents import _document_io, _open_about_dialog, _save_button
from rbs.ui.app_solve import _solve
from rbs.ui.app_status import (
    _download_chip,
    _eviction_banner,
    _retention_banner,
    _solve_chip,
)
from rbs.ui.attendings.ops import attending_working_draft
from rbs.ui.attendings.tab import render_attendings_tab
from rbs.ui.block_schedule_pdf import (
    block_schedule_pdf_filename,
    build_block_schedule_pdf,
)
from rbs.ui.buttons import (
    ICON_BUTTON_PROPS,
    PRIMARY_BUTTON_PROPS,
    TERTIARY_BUTTON_PROPS,
    button_props,
    export_buttons,
)
from rbs.ui.clinic.board import render_clinic_html, render_clinic_legend_html
from rbs.ui.clinic.schedule_csv import build_clinic_schedule_csv, clinic_schedule_csv_filename
from rbs.ui.clinic.schedule_pdf import build_clinic_schedule_pdf, clinic_schedule_pdf_filename
from rbs.ui.clinic.tab import render_clinic_tab
from rbs.ui.clinic.view_toggle import ClinicViewToggle
from rbs.ui.deferred_sections import DeferredSections
from rbs.ui.edit_policy import instance_edit_impact
from rbs.ui.editor_guard import EditorGuard
from rbs.ui.grid import render_grid_html
from rbs.ui.pdf_export import present_pdf_export
from rbs.ui.residents.tab import render_residents_tab
from rbs.ui.rotations.editor import render_rotations_tab
from rbs.ui.session import TAB_NAMES, WorkspaceSession
from rbs.ui.settings.view import (
    _settings_tab,
)
from rbs.ui.solve_details import solve_details_button
from rbs.ui.workspaces.io import (
    _open_workspace_file,
    _rbsc_restore_upload,
)
from rbs.workspaces import InstanceEditImpact


@dataclass(frozen=True, slots=True)
class WorkspaceNavigation:
    tabs: object
    block_schedule: object
    clinic_schedule: object
    residents: object
    attendings: object
    rotations: object
    clinic: object
    settings: object


def _mount_shell(session: WorkspaceSession) -> None:
    from nicegui import ui

    session.header.clear()
    session.body.clear()
    session.panels.clear()
    session.navigation = None
    session.download_chip = None
    session.download_chip_tooltip = None
    session.solve_chip = None
    session.solve_chip_tooltip = None
    session.solve_details_button = None
    session.save_button = None
    session.save_as_item = None
    workspace = _workspace_for_render(session)
    product_name = "RBS Desktop" if _document_io(session) is not None else "RBS"
    _set_nicegui_theme(session, _chrome_color_scheme(session, workspace))
    with session.header:
        with ui.row().classes("rbs-header-primary w-full items-center no-wrap"):
            with (
                ui.button(on_click=lambda: _open_about_dialog(session.product))
                .props(
                    button_props(
                        TERTIARY_BUTTON_PROPS,
                        "color=white",
                        f"aria-label='About {product_name}'",
                    )
                )
                .classes("rbs-header-brand shrink-0")
            ):
                ui.image(FAVICON_URL).props("fit=contain").classes("rbs-header-mark")
                ui.label(product_name).classes("rbs-header-product-name rbs-type-brand")
            if workspace is None:
                _empty_header_actions(session)
            else:
                # File/workspace controls stay together at the far right of the
                # primary tier, away from schedule navigation and solve state.
                with ui.row().classes("rbs-workspace-controls items-center gap-1 no-wrap"):
                    _workspace_selector(session)
                    _save_button(
                        session,
                        workspace,
                        apply_theme=lambda scheme: _set_nicegui_theme(session, scheme),
                    )
        if workspace is not None:
            # Navigation, state, and Solve form the scheduling tier. The tabs
            # get all remaining width instead of competing with file controls.
            with ui.row().classes("rbs-header-secondary w-full items-center gap-3 no-wrap"):
                session.navigation = _workspace_navigation(session.on_tab_change)
                with ui.row().classes("rbs-header-actions items-center gap-2 shrink-0"):
                    _download_chip(session, workspace)
                    _solve_chip(session, workspace)
                    solve_details_button(session)
                    solve_button = (
                        ui.button(
                            "Solve",
                            icon="play_arrow",
                            on_click=lambda: _solve(session),
                        )
                        .props(
                            button_props(
                                PRIMARY_BUTTON_PROPS,
                                "color=white",
                                "text-color=dark",
                                "aria-label='Solve'",
                            )
                        )
                        .classes("rbs-solve-button whitespace-nowrap")
                    )
                    with solve_button:
                        ui.tooltip("Solve schedule")
                    if session.solving:
                        solve_button.props("disable")
    with session.body:
        _eviction_banner(session)
        _retention_banner(session)
        if workspace is None:
            _empty_workspace_page()
            return
        assert session.navigation is not None
        active = getattr(
            session.navigation,
            session.active_tab,
            session.navigation.block_schedule,
        )
        with ui.tab_panels(session.navigation.tabs, value=active, animated=False).classes(
            "w-full min-w-0 max-w-full"
        ):
            for name in TAB_NAMES:
                tab = getattr(session.navigation, name)
                with ui.tab_panel(tab).classes("p-0 min-w-0 max-w-full"):
                    session.panels[name] = ui.column().classes("w-full min-w-0")
        # Rendering every editor up front delays hydration and makes the visible
        # controls appear ready before their event connection is usable. Populate
        # only the selected panel now and render the others on first selection.
        session.mark_stale()
        session.refresh_visible()


def _workspace_navigation(on_change=None) -> WorkspaceNavigation:
    from nicegui import ui

    with (
        ui.tabs(on_change=on_change)
        .props("dense no-caps align=left outside-arrows mobile-arrows")
        .classes("rbs-workspace-navigation min-w-0 flex-1") as tabs
    ):
        block_schedule = ui.tab("block_schedule", label="Block Schedule")
        clinic_schedule = ui.tab("clinic_schedule", label="Clinic Schedule")
        residents = ui.tab("residents", label="Residents")
        attendings = ui.tab("attendings", label="Attendings")
        rotations = ui.tab("rotations", label="Rotations")
        clinic = ui.tab("clinic", label="Clinic")
        settings = ui.tab("settings", label="Configuration")
    return WorkspaceNavigation(
        tabs=tabs,
        block_schedule=block_schedule,
        clinic_schedule=clinic_schedule,
        residents=residents,
        attendings=attendings,
        rotations=rotations,
        clinic=clinic,
        settings=settings,
    )


def _workspace_selector(session: WorkspaceSession) -> None:
    from nicegui import ui

    workspaces = session.store.list()
    options = {
        ws.id: ws.name if ws.academic_year in ws.name else f"{ws.name} ({ws.academic_year})"
        for ws in workspaces
    }
    ui.select(
        options,
        value=session.workspace_id,
        label="Workspace",
        on_change=lambda e: _switch(session, e.value),
    ).props("dense outlined options-dense").classes("rbs-workspace-selector min-w-0")


def _empty_header_actions(session: WorkspaceSession) -> None:
    from nicegui import ui

    from rbs.ui.workspaces.native_documents import (
        new_native_document,
        open_native_document,
    )

    async def handle_upload(event) -> None:
        # Opening merges; it never replaces. The desk may be empty now, but the
        # button should not mean something different depending on when it is used.
        await _open_workspace_file(session.store, session, session.rebuild, event)

    async def open_sample_data() -> None:
        if _document_io(session) is None:
            session.create_sample()
        else:
            await new_native_document(session, sample=True)

    with ui.row().classes(
        "rbs-workspace-controls rbs-empty-workspace-controls items-center no-wrap"
    ):
        documents = _document_io(session)
        with ui.row().classes("rbs-empty-workspace-primary-actions items-center no-wrap"):
            ui.button(
                "New",
                icon="add",
                on_click=(
                    session.create_blank
                    if documents is None
                    else lambda: new_native_document(session)
                ),
            ).props(button_props(TERTIARY_BUTTON_PROPS, "color=white"))
            if documents is None:
                _rbsc_restore_upload(handle_upload, label="Open", in_header=True)
            else:
                ui.button(
                    "Open",
                    icon="folder_open",
                    on_click=lambda: open_native_document(session),
                ).props(button_props(TERTIARY_BUTTON_PROPS, "color=white"))
        with (
            ui.button(icon="more_vert")
            .props(
                button_props(
                    ICON_BUTTON_PROPS,
                    "color=white",
                    "aria-label='More workspace actions'",
                )
            )
            .classes("rbs-empty-workspace-more")
        ):
            with ui.menu().classes("rbs-empty-workspace-menu"):
                ui.menu_item("Open Sample Data", on_click=open_sample_data)


def _empty_workspace_page() -> None:
    from nicegui import ui

    with ui.column().classes("rbs-empty-workspace w-full"):
        _html(EMPTY_WORKSPACE_ARROW, classes="rbs-empty-workspace-arrow")
        ui.label("Create or import a workspace to get started").classes(
            "rbs-empty-workspace-copy rbs-type-page-title"
        )


def _render_tab(session: WorkspaceSession, name: str) -> None:
    workspace = _workspace_for_render(session)
    if workspace is None:
        return
    if name == "block_schedule":
        _render_block_schedule(session, workspace)
    elif name == "clinic_schedule":
        _render_clinic_schedule(session, workspace)
    elif name == "rotations":
        _render_rotations(session, workspace)
    elif name == "clinic":

        def persist_clinic(updated: SchedulerInput, _rotation_id: str | None = None) -> None:
            session.active_tab = "clinic"
            session.persist_instance(
                workspace,
                updated,
                impact=instance_edit_impact(workspace.instance, updated),
            )

        def persist_clinic_block_schedule(
            updated: SchedulerInput,
            draft_schedule: Schedule,
        ) -> None:
            session.active_tab = "clinic"
            session.persist_instance(
                workspace,
                updated,
                draft_schedule=draft_schedule,
            )

        def manage_attendings() -> None:
            session.attending_id = None
            session.active_tab = "attendings"
            session.mark_stale("attendings")
            if session.navigation is not None:
                session.navigation.tabs.value = session.navigation.attendings
            session.refresh_panel("attendings")

        render_clinic_tab(
            workspace.instance,
            on_save=persist_clinic,
            active_section=session.clinic_section,
            selected_rotation_id=session.rotation_id,
            on_section_change=lambda event: _remember_clinic_section(session, event.value),
            schedule=workspace.latest_schedule,
            on_block_schedule_save=persist_clinic_block_schedule,
            on_manage_attendings=manage_attendings,
        )
    elif name == "residents":
        _render_residents(session, workspace)
    elif name == "attendings":
        _render_attendings(session, workspace)
    elif name == "settings":

        def persist_settings(
            updated: SchedulerInput,
            *,
            impact: InstanceEditImpact = InstanceEditImpact.SOLVER_INPUT,
            draft_schedule: Schedule | None = None,
        ) -> None:
            session.persist_instance(
                workspace,
                updated,
                impact=impact,
                draft_schedule=draft_schedule,
            )

        _settings_tab(
            session.store,
            workspace,
            session,
            persist_settings,
            session.rebuild,
            active_section=session.settings_section,
            on_section_change=lambda event: _remember_settings_section(session, event.value),
            apply_theme=lambda scheme: _set_nicegui_theme(session, scheme),
            can_preload=lambda: (
                session.workspace_id == workspace.id and "settings" not in session.stale_panels
            ),
            is_active=lambda: session.active_tab == "settings",
        )


def _workspace_for_render(session: WorkspaceSession) -> Workspace | None:
    """Load render state and explicitly apply the idempotent lock policy."""
    workspace = session.workspace()
    if workspace is None:
        return None
    try:
        return session.refresh_automatic_locks(workspace)
    except WorkspaceConflictError:
        # A concurrent edit won the revision race. Rendering its current value
        # is safe; a later render or Solve can apply any still-needed derived
        # through-today locks against that new snapshot.
        return session.workspace()


def _render_block_schedule(session: WorkspaceSession, workspace: Workspace) -> None:
    from nicegui import ui

    instance = workspace.instance
    schedule = workspace.latest_schedule

    def export_to_pdf() -> None:
        try:
            content = build_block_schedule_pdf(instance, schedule)
            filename = block_schedule_pdf_filename(instance.academic_year)
            _open_exported_pdf(session, content, filename)
            get_logger("documents").info(
                "schedule.exported",
                source="block_pdf",
            )
        except Exception as exc:
            get_logger("documents").error(
                "schedule.export_failed",
                source="block_pdf",
                error_code=type(exc).__name__,
                exc_info=True,
            )
            ui.notify(f"Unable to export block schedule PDF: {exc}", type="negative")

    with page_shells.schedule_canvas(
        "Block schedule",
        subtitle="Review weekly block assignments across the academic year.",
    ) as header_actions:
        with header_actions:
            if instance.residents:
                block_past = ui.checkbox(
                    "Show past weeks",
                    value=bool(session.show_past_block_weeks),
                ).props("dense")
            export_buttons(on_pdf=export_to_pdf)

        if not instance.residents:
            def open_residents() -> None:
                if session.navigation is not None:
                    session.navigation.tabs.set_value(session.navigation.residents)

            with page_shells.empty_state(
                icon="group_add",
                title="No residents yet",
                description="Add residents and their training levels to start your block schedule.",
            ):
                ui.button(
                    "Go to residents",
                    icon="people",
                    on_click=open_residents,
                ).props(PRIMARY_BUTTON_PROPS).classes("mt-2")
            return

        grid = ui.column().classes("w-full min-w-0 gap-2")

        def render_grid() -> None:
            grid.clear()
            with grid:
                with ui.element("div").classes("w-full min-w-0") as board:
                    _html(
                        render_grid_html(
                            instance,
                            schedule,
                            resident_edit_url="/",
                            show_past_weeks=bool(session.show_past_block_weeks),
                        )
                    )
                _schedule_context_menu(board, session, instance)

        def toggle_block_past(event) -> None:
            session.show_past_block_weeks = bool(event.value)
            render_grid()

        block_past.on_value_change(toggle_block_past)
        render_grid()


def _schedule_context_menu(
    board, session: WorkspaceSession, instance: SchedulerInput, *, clinic: bool = False,
) -> None:
    from nicegui import ui

    selection: dict[str, object] = {}

    def navigate(destination: str) -> None:
        current = session.workspace()
        if current is None:
            return
        resident_id = selection.get("resident_id")
        rotation_id = selection.get("rotation_id")
        week = selection.get("week")
        if resident_id not in current.instance.residents_by_id:
            return
        if destination == "residents":
            if not isinstance(week, int) or not 1 <= week <= current.instance.calendar.weeks:
                return
            session.resident_id = resident_id
            session.resident_focus_week = week
            session.resident_schedule_section = (
                "resident_clinic_schedule" if clinic else "resident_block_schedule"
            )
            session.resident_block_schedule_editing = False
            session.resident_schedule_editing = False
        else:
            if rotation_id not in current.instance.rotations_by_id:
                return
            session.rotation_id = rotation_id
            rotation = current.instance.rotation(rotation_id)
            if rotation.kind is RotationKind.CLINIC:
                destination = "clinic"
                session.clinic_section = "clinic_block_rules"
            else:
                session.rotation_section = {
                    RotationKind.FMED: "fmed_configuration",
                    RotationKind.ELECTIVE: "elective_configuration",
                }.get(rotation.kind, "standard_rotations")
        session.active_tab = destination
        session.refresh_panel(destination)
        if session.navigation is not None:
            session.navigation.tabs.set_value(getattr(session.navigation, destination))

    with board:
        with ui.context_menu() as menu:
            ui.menu_item(
                "Go to resident",
                on_click=lambda: navigate("residents"),
            )
            rotation_item = None
            if not clinic:
                rotation_item = ui.menu_item(
                    "Go to rotation", on_click=lambda: navigate("rotations"),
                )

    def select(event) -> None:
        selection.clear()
        args = event.args
        if not isinstance(args, dict):
            menu.close()
            return
        selection.update(args)
        if rotation_item is not None:
            rotation_item.set_visibility(args.get("rotation_id") in instance.rotations_by_id)

    board.on("contextmenu.capture", select, js_handler="""(event) => {
      const cell = event.target.closest('SELECTION_TARGET');
      if (!cell) { event.stopImmediatePropagation(); return; }
      emit({resident_id: cell.dataset.residentId, rotation_id: cell.dataset.rotationId,
            week: Number(cell.dataset.startWeek)});
    }""".replace(
        "SELECTION_TARGET", ".rbs-clinic-person" if clinic else "td[data-resident-id]",
    ))


def _render_clinic_schedule(session: WorkspaceSession, workspace: Workspace) -> None:
    from nicegui import ui

    instance = workspace.instance
    schedule = workspace.latest_schedule

    def selected_clinic_site() -> str | None:
        selected = str(session.clinic_site or "all")
        if selected == "all":
            return None
        if selected in instance.clinic_policy.site_ids:
            return selected
        session.clinic_site = "all"
        return None

    loader: DeferredSections | None = None
    board_filters: tuple[str | None, bool, date] | None = None
    legends = {
        view: render_clinic_legend_html(instance.clinic_policy, view=view)
        for view in ("residents", "attendings")
    }

    def render_board(*, browser_selected: bool = False) -> None:
        nonlocal loader, board_filters
        view = session.clinic_schedule_view
        filters = (selected_clinic_site(), bool(session.show_past_clinic_weeks), date.today())
        already_shown = (
            browser_selected and filters == board_filters
            and bool(view_panels[view].default_slot.children)
        )
        if filters != board_filters:
            if loader is not None:
                loader.delete()
            for panel in view_panels.values():
                panel.clear()
            site, show_past_weeks, today = filters

            def build_board(name: str) -> None:
                with ui.element("div").classes("w-full min-w-0") as board:
                    _html(render_clinic_html(
                        instance,
                        schedule,
                        show_past_weeks=show_past_weeks,
                        today=today,
                        site=site,
                        show_legend=False,
                        view=name,
                    ))
                if name == "residents":
                    _schedule_context_menu(board, session, instance, clinic=True)

            with clinic_schedule:
                loader = DeferredSections(
                    view_panels,
                    build_board,
                    can_preload=lambda: (
                        session.workspace_id == workspace.id
                        and "clinic_schedule" not in session.stale_panels
                    ),
                    is_active=lambda: session.active_tab == "clinic_schedule",
                )
            board_filters = filters
        assert loader is not None
        loader.load(view)
        with ExitStack() as updates:
            if already_shown:
                # Record browser state without sending an older selection back
                # over a newer click while callbacks are queued on the server.
                for panel in view_panels.values():
                    updates.enter_context(panel.classes.suspend_updates())
                    updates.enter_context(panel.props.suspend_updates())
                updates.enter_context(legend.props.suspend_updates())
            for name, panel in view_panels.items():
                panel.classes(
                    remove="is-inactive" if name == view else "",
                    add="is-inactive" if name != view else "",
                )
                panel.props(
                    remove="inert" if name == view else "", add="inert" if name != view else "",
                )
            legend.set_content(legends[view])

    def change_clinic_view(event) -> None:
        session.clinic_schedule_view = event.value
        render_board(browser_selected=clinic_view.browser_selection)

    def toggle_clinic_past(event) -> None:
        session.show_past_clinic_weeks = bool(event.value)
        render_board()

    def filter_clinic_site(event) -> None:
        session.clinic_site = str(event.value or "all")
        render_board()

    def export_options() -> tuple[str | None, bool]:
        site = selected_clinic_site()
        return site, bool(session.show_past_clinic_weeks)

    def report_export_failure(extension: str, exc: Exception) -> None:
        get_logger("documents").error(
            "schedule.export_failed",
            source=extension,
            error_code=type(exc).__name__,
            exc_info=True,
        )
        ui.notify(str(exc), type="negative")

    async def export_clinic_csv() -> None:
        try:
            site, show_past_weeks = export_options()
            content = build_clinic_schedule_csv(
                instance,
                schedule,
                show_past_weeks=show_past_weeks,
                site=site,
                view=session.clinic_schedule_view,
            )
            filename = clinic_schedule_csv_filename(
                instance.academic_year,
                site=site,
                view=session.clinic_schedule_view,
            )
            if not await _present_csv_export(session, content, filename):
                get_logger("documents").info(
                    "schedule.export_cancelled",
                    source="csv",
                )
                return
            get_logger("documents").info(
                "schedule.exported",
                source="csv",
            )
        except Exception as exc:
            report_export_failure("csv", exc)

    def export_clinic_pdf() -> None:
        try:
            site, show_past_weeks = export_options()
            content = build_clinic_schedule_pdf(
                instance,
                schedule,
                show_past_weeks=show_past_weeks,
                site=site,
                view=session.clinic_schedule_view,
            )
            filename = clinic_schedule_pdf_filename(
                instance.academic_year,
                site=site,
                view=session.clinic_schedule_view,
            )
            _open_exported_pdf(session, content, filename)
            get_logger("documents").info(
                "schedule.exported",
                source="pdf",
            )
        except Exception as exc:
            report_export_failure("pdf", exc)

    with page_shells.schedule_canvas(
        "Clinic schedule",
        subtitle="Review clinic staffing by week, site, and half-day.",
    ) as header_actions:
        with header_actions:
            clinic_past = ui.checkbox(
                "Show past weeks",
                value=bool(session.show_past_clinic_weeks),
            ).props("dense")
            export_buttons(on_csv=export_clinic_csv, on_pdf=export_clinic_pdf)
        with page_shells.toolbar(extra_classes="rbs-clinic-toolbar"):
            legend = _html(
                render_clinic_legend_html(instance.clinic_policy),
                classes="rbs-clinic-toolbar-key min-w-0",
            )
            with page_shells.toolbar_actions(extra_classes="rbs-clinic-toolbar-controls"):
                clinic_view = (
                    ClinicViewToggle(value=session.clinic_schedule_view)
                    .props("no-caps dense unelevated rounded aria-label='Clinic schedule view'")
                    .classes("rbs-clinic-view-toggle shrink-0")
                )
                clinic_site = (
                    ui.select(
                        {
                            "all": "All sites",
                            **{site.id: site.name for site in instance.clinic_policy.sites},
                        },
                        value=str(session.clinic_site or "all"),
                        label="Site",
                    )
                    .props("dense outlined options-dense")
                    .classes("w-40")
                )
                clinic_site.tooltip(
                    "In the attending view, shows Precepting Clinic work at the selected site"
                )

        clinic_schedule = ui.column().classes("rbs-clinic-views w-full min-w-0 gap-2")
        with clinic_schedule:
            view_panels = {
                name: ui.column().classes("rbs-clinic-view-panel w-full min-w-0 gap-0")
                for name in ("residents", "attendings")
            }
            for name, panel in view_panels.items():
                if name != session.clinic_schedule_view:
                    panel.classes("is-inactive").props("inert")
        clinic_view.attach_views(view_panels, legend, legends)
        clinic_past.on_value_change(toggle_clinic_past)
        clinic_view.on_value_change(change_clinic_view)
        clinic_site.on_value_change(filter_clinic_site)
        render_board()


def _render_rotations(session: WorkspaceSession, workspace: Workspace) -> None:
    def select_rotation(rotation_id: str | None) -> None:
        session.rotation_id = rotation_id
        session.active_tab = "rotations"
        session.refresh_panel("rotations")

    def persist_rotation(updated: SchedulerInput, rotation_id: str | None) -> None:
        session.rotation_id = rotation_id
        session.active_tab = "rotations"
        session.persist_instance(
            workspace,
            updated,
            impact=instance_edit_impact(workspace.instance, updated),
        )

    def persist_rotation_color(updated: SchedulerInput, rotation_id: str | None) -> None:
        session.rotation_id = rotation_id
        session.active_tab = "rotations"
        session.persist_instance(
            workspace,
            updated,
            impact=InstanceEditImpact.PRESENTATION,
        )

    async def export_rotations_csv(content: str, filename: str) -> None:
        from nicegui import ui

        try:
            if not await _present_csv_export(session, content, filename):
                get_logger("documents").info(
                    "schedule.export_cancelled",
                    source="rotations_csv",
                )
                return
            get_logger("documents").info(
                "schedule.exported",
                source="rotations_csv",
            )
        except Exception as exc:
            get_logger("documents").error(
                "schedule.export_failed",
                source="rotations_csv",
                error_code=type(exc).__name__,
                exc_info=True,
            )
            ui.notify(str(exc), type="negative")

    render_rotations_tab(
        workspace.instance,
        schedule=workspace.latest_schedule,
        selected_rotation_id=session.rotation_id,
        on_select=select_rotation,
        on_save=persist_rotation,
        on_color_save=persist_rotation_color,
        active_section=session.rotation_section,
        on_section_change=lambda event: _remember_rotation_section(session, event.value),
        resident_edit_url="/",
        on_export_csv=export_rotations_csv,
        can_preload=lambda: (
            session.workspace_id == workspace.id and "rotations" not in session.stale_panels
        ),
        is_active=lambda: session.active_tab == "rotations",
    )


def _open_exported_pdf(session: WorkspaceSession, content: bytes, filename: str) -> None:
    """Open a PDF export in the user's preferred viewer for this packaging."""
    documents = getattr(session.workspace_host, "document_io", None)
    present_pdf_export(
        content,
        filename,
        native=bool(getattr(documents, "opens_exports_natively", False)),
        owner=session.principal.subject if session.principal is not None else None,
    )


async def _present_csv_export(
    session: WorkspaceSession,
    content: str,
    filename: str,
) -> bool:
    """Download in browsers or save through a native desktop file picker."""
    from nicegui import ui

    documents = getattr(session.workspace_host, "document_io", None)
    if documents is None:
        ui.download.content(content, filename, "text/csv")
        return True

    destination = await documents.save_csv_export(content, filename)
    if destination is None:
        ui.notify("CSV export cancelled - nothing was written", type="info")
        return False
    ui.notify(f"CSV saved to {destination.name}", type="positive")
    return True


RESIDENT_DETAIL_REGION = "resident_detail"


def _refresh_resident_detail(session: WorkspaceSession, panel, guard: EditorGuard) -> None:
    """Redraw the open resident without rebuilding the directory beside them.

    Re-entering the tab renderer rebuilds the save callbacks against the current
    workspace, so the next edit still carries an up-to-date revision.
    """
    workspace = _workspace_for_render(session)
    if workspace is not None:
        _render_residents(session, workspace, detail_panel=panel, guard=guard)


def _render_residents(
    session: WorkspaceSession,
    workspace: Workspace,
    *,
    detail_panel=None,
    guard: EditorGuard | None = None,
) -> None:
    # The directory outlives detail-only refreshes and must guard the current draft.
    if guard is None:
        guard = EditorGuard()

    def select_resident(resident_id: str | None) -> None:
        if resident_id != session.resident_id:
            session.resident_block_schedule_editing = False
            session.resident_schedule_editing = False
            session.resident_schedule_section = "resident_block_schedule"
        session.resident_id = resident_id
        session.active_tab = "residents"
        current = session.workspace()
        if current is None:
            session.refresh_panel("residents")
            return
        update_directory = session._select_resident_in_directory
        with session.render_snapshot(current):
            if (
                current.instance.residents == workspace.instance.residents
                and current.instance.requirements == workspace.instance.requirements
                and update_directory is not None
                and update_directory(resident_id)
                and session.refresh_region(RESIDENT_DETAIL_REGION)
            ):
                return
            # A different caller may have changed names, training levels, or time
            # away since this directory was drawn; refresh those rows as well.
            session.refresh_panel("residents")

    def persist_resident(updated: SchedulerInput, resident_id: str) -> None:
        session.resident_block_schedule_editing = False
        session.resident_schedule_editing = False
        session.resident_id = resident_id
        session.active_tab = "residents"
        session.persist_instance(
            workspace,
            updated,
            impact=instance_edit_impact(workspace.instance, updated),
        )

    def persist_resident_schedule(
        updated: SchedulerInput,
        resident_id: str,
        impact: InstanceEditImpact,
    ) -> None:
        session.resident_schedule_editing = False
        session.resident_id = resident_id
        session.active_tab = "residents"
        session.persist_instance(
            workspace,
            updated,
            impact=impact,
            region=RESIDENT_DETAIL_REGION,
        )

    def persist_resident_block_schedule(
        updated: SchedulerInput,
        draft_schedule: Schedule,
        resident_id: str,
    ) -> None:
        session.resident_schedule_editing = False
        session.resident_id = resident_id
        session.active_tab = "residents"
        session.persist_instance(
            workspace,
            updated,
            draft_schedule=draft_schedule,
        )

    def persist_resident_schedule_change(
        updated: Schedule,
        resident_id: str,
        refresh: bool,
    ) -> None:
        nonlocal workspace
        session.resident_id = resident_id
        session.active_tab = "residents"
        workspace = session.persist_schedule(workspace, updated, refresh=refresh)

    def set_block_schedule_editing(editing: bool) -> None:
        session.resident_block_schedule_editing = editing
        if editing:
            session.resident_schedule_editing = False

    def set_clinic_schedule_editing(editing: bool) -> None:
        session.resident_schedule_editing = editing
        if editing:
            session.resident_block_schedule_editing = False

    def remember_schedule_section(event) -> None:
        value = getattr(event, "value", event)
        name = getattr(value, "name", value)
        if name in {
            "resident_block_schedule",
            "resident_clinic_schedule",
            "resident_elective_preference",
        }:
            session.resident_schedule_section = name

    panel = render_residents_tab(
        workspace.instance,
        workspace.latest_schedule,
        detail_panel=detail_panel,
        guard=guard,
        on_directory_ready=lambda select: setattr(session, "_select_resident_in_directory", select),
        selected_resident_id=session.resident_id,
        on_select=select_resident,
        on_save=persist_resident,
        on_schedule_save=persist_resident_schedule,
        on_block_schedule_save=persist_resident_block_schedule,
        on_schedule_change=persist_resident_schedule_change,
        schedule_is_current=workspace.schedule is not None,
        block_schedule_editing=session.resident_block_schedule_editing,
        on_block_schedule_editing_change=set_block_schedule_editing,
        schedule_editing=session.resident_schedule_editing,
        on_schedule_editing_change=set_clinic_schedule_editing,
        active_schedule_section=session.resident_schedule_section,
        focus_week=getattr(session, "resident_focus_week", None),
        on_schedule_section_change=remember_schedule_section,
        on_pdf_open=lambda content, filename: _open_exported_pdf(
            session, content, filename
        ),
    )
    session.resident_focus_week = None
    if detail_panel is None:
        session.register_region(
            RESIDENT_DETAIL_REGION,
            "residents",
            panel,
            partial(_refresh_resident_detail, session, panel, guard),
        )


def _render_attendings(session: WorkspaceSession, workspace: Workspace) -> None:
    def select_attending(attending_id: str | None) -> None:
        if attending_id != session.attending_id:
            session.attending_schedule_editing = False
        session.attending_id = attending_id
        session.active_tab = "attendings"
        session.refresh_panel("attendings")

    def persist_attending(
        updated: SchedulerInput,
        attending_id: str | None,
    ) -> None:
        session.attending_schedule_editing = False
        session.attending_id = attending_id
        session.active_tab = "attendings"
        session.persist_instance(
            workspace,
            updated,
            impact=instance_edit_impact(workspace.instance, updated),
        )

    def persist_attending_schedule(updated: SchedulerInput, attending_id: str) -> None:
        nonlocal workspace
        if attending_id != session.attending_id or not session.attending_schedule_editing:
            raise WorkspaceConflictError("Reopen this attending's schedule before editing it.")
        workspace = session.persist_instance(
            workspace,
            updated,
            impact=instance_edit_impact(workspace.instance, updated),
            refresh=False,
        )
        session.stale_panels.discard("attendings")

    def persist_attending_work(
        updated: SchedulerInput,
        updated_schedule: Schedule | None,
        attending_id: str,
    ) -> tuple[SchedulerInput, Schedule | None]:
        nonlocal workspace
        if attending_id != session.attending_id or not session.attending_schedule_editing:
            raise WorkspaceConflictError("Reopen this attending's schedule before editing it.")
        if workspace.solution_is_out_of_date and updated_schedule is not None:
            updated_schedule = attending_working_draft(updated, updated_schedule)
        if updated != workspace.instance:
            workspace = session.persist_instance(
                workspace,
                updated,
                impact=InstanceEditImpact.SOLVER_INPUT,
                draft_schedule=updated_schedule,
                refresh=False,
            )
        elif updated_schedule is not None:
            workspace = session.persist_schedule(workspace, updated_schedule, refresh=False)
        session.stale_panels.discard("attendings")
        return workspace.instance, workspace.latest_schedule

    render_attendings_tab(
        workspace.instance,
        selected_attending_id=session.attending_id,
        on_select=select_attending,
        on_save=persist_attending,
        on_schedule_save=persist_attending_schedule,
        schedule=workspace.latest_schedule,
        on_work_save=persist_attending_work,
        schedule_editing=session.attending_schedule_editing,
        on_schedule_editing_change=lambda editing: setattr(
            session, "attending_schedule_editing", editing,
        ),
    )


def _remember_active_tab(state, value) -> None:
    name = getattr(value, "name", value)
    if name in TAB_NAMES:
        state.active_tab = name


def _remember_settings_section(state, value) -> None:
    name = getattr(value, "name", value)
    if name in {
        "settings_general",
        "settings_training_levels",
        "settings_advanced",
    }:
        state.settings_section = name


def _remember_clinic_section(state, value) -> None:
    name = getattr(value, "name", value)
    if name in {"clinic_sites", "clinic_block_rules", "clinic_manual_blocks"}:
        state.clinic_section = name


def _remember_rotation_section(state, value) -> None:
    name = getattr(value, "name", value)
    if name in {
        "rotation_summary",
        "standard_rotations",
        "fmed_configuration",
        "elective_configuration",
        "special_configuration",
        "academic_configuration",
    }:
        state.rotation_section = name


def _switch(session: WorkspaceSession, workspace_id) -> None:
    if workspace_id is None:
        return
    workspace_id = int(workspace_id)
    if workspace_id == session.workspace_id:
        return
    session.switch_workspace(workspace_id)


def _application_color_scheme(session: WorkspaceSession) -> ColorScheme | None:
    """Return the packaging's saved chrome colors, when it owns any."""
    documents = _document_io(session)
    settings_file = getattr(documents, "application_settings", None)
    settings = getattr(settings_file, "settings", None)
    colors = getattr(settings, "colors", None)
    scheme = getattr(colors, "scheme", None)
    return scheme if isinstance(scheme, ColorScheme) else None


def _chrome_color_scheme(session: WorkspaceSession, workspace: Workspace | None) -> ColorScheme:
    """Colors for application chrome, whether or not a workspace is open."""
    if workspace is not None:
        return workspace.instance.color_scheme
    return (
        _application_color_scheme(session)
        or getattr(session, "chrome_scheme", None)
        or ColorScheme()
    )


def _nicegui_theme_colors(scheme: ColorScheme) -> dict[str, str]:
    """Translate the saved application roles into NiceGUI/Quasar colors."""
    return {
        "primary": scheme.primary.color,
        "secondary": scheme.secondary.color,
        "accent": scheme.neutral.color,
        "dark": DEFAULT_INK_COLOR,
        "positive": SUCCESS_COLOR,
        "negative": DANGER_COLOR,
        "warning": WARNING_COLOR,
    }


def _set_nicegui_theme(session: WorkspaceSession, scheme: ColorScheme) -> None:
    """Create or update the page-level theme without remounting the UI shell."""
    from nicegui import ui

    colors = _nicegui_theme_colors(scheme)
    contrast_colors = {
        "rbs_on_primary": contrasting_text_color(scheme.primary.color),
        "rbs_on_secondary": contrasting_text_color(scheme.secondary.color),
        "rbs_primary_text": accessible_text_color(scheme.primary.color),
        "rbs_secondary_text": accessible_text_color(scheme.secondary.color),
    }
    session.chrome_scheme = scheme
    if session.theme is None:
        session.theme = ui.colors(**colors, **contrast_colors)
        return
    for name, value in colors.items():
        session.theme.props[name.replace("_", "-")] = value
    session.theme.props["custom-colors"] = contrast_colors
    css_variables = {f"--q-{name.replace('_', '-')}": value for name, value in colors.items()}
    css_variables.update(
        {
            "--q-rbs-on-primary": contrast_colors["rbs_on_primary"],
            "--q-rbs-on-secondary": contrast_colors["rbs_on_secondary"],
            "--q-rbs-primary-text": contrast_colors["rbs_primary_text"],
            "--q-rbs-secondary-text": contrast_colors["rbs_secondary_text"],
            "--rbs-on-primary": contrast_colors["rbs_on_primary"],
            "--rbs-on-secondary": contrast_colors["rbs_on_secondary"],
            "--rbs-primary-text": contrast_colors["rbs_primary_text"],
            "--rbs-secondary-text": contrast_colors["rbs_secondary_text"],
        }
    )
    session.theme.client.run_javascript(
        "for (const [name, value] of Object.entries("
        f"{json.dumps(css_variables)}"
        ")) document.body.style.setProperty(name, value);"
    )


def _html(content: str, *, classes: str = "w-full min-w-0 max-w-full") -> object:
    from nicegui import ui

    try:
        element = ui.html(content, sanitize=False)
    except TypeError:
        element = ui.html(content)
    element.classes(classes)
    return element
