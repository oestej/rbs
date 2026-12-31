"""Resident list and focused editor for the workspace UI."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from datetime import date
from functools import partial

from pydantic import ValidationError

from rbs.models.instance import SchedulerInput
from rbs.models.resident import Resident, resident_display_sort_key
from rbs.models.schedule import Schedule
from rbs.ui import master_detail, page_shells
from rbs.ui.buttons import SECONDARY_BUTTON_PROPS
from rbs.ui.editor_common import _validation_message
from rbs.ui.editor_guard import EditorGuard, confirm_guarded_navigation
from rbs.ui.residents.ops import (
    add_resident,
    day_off_date,
    next_resident_id,
    replace_resident,
    vacation_monday,
    vacation_week_for_monday,
)
from rbs.ui.residents.schedule import (
    OpenPdfExport,
    _resident_clinic_half_day_editor,
    _resident_schedule_workspace,
)
from rbs.ui.residents.time_away_calendar import time_away_calendar
from rbs.workspaces import InstanceEditImpact

SelectResident = Callable[[str | None], None]
SaveResident = Callable[[SchedulerInput, str], None]
SaveResidentSchedule = Callable[[SchedulerInput, str, InstanceEditImpact], None]
SaveResidentScheduleResult = Callable[[Schedule, str, bool], None]
SaveResidentBlockSchedule = Callable[[SchedulerInput, Schedule, str], None]
NEW_RESIDENT_ID = "__new_resident__"


def render_residents_tab(
    instance: SchedulerInput,
    schedule: Schedule | None = None,
    *,
    selected_resident_id: str | None,
    on_select: SelectResident,
    on_save: SaveResident,
    on_schedule_save: SaveResidentSchedule | None = None,
    on_block_schedule_save: SaveResidentBlockSchedule | None = None,
    on_schedule_change: SaveResidentScheduleResult | None = None,
    schedule_is_current: bool = True,
    block_schedule_editing: bool = False,
    on_block_schedule_editing_change: Callable[[bool], None] | None = None,
    schedule_editing: bool = False,
    on_schedule_editing_change: Callable[[bool], None] | None = None,
    active_schedule_section: str = "resident_block_schedule",
    focus_week: int | None = None,
    on_schedule_section_change=None,
    on_pdf_open: OpenPdfExport | None = None,
    detail_panel=None,
    guard: EditorGuard | None = None,
    on_directory_ready: Callable[[Callable[[str | None], bool]], None] | None = None,
):
    """Render the resident directory and the open resident beside it.

    Returns the detail container. Passing it back as ``detail_panel`` redraws
    that side alone: editing one resident's preferences, locks, or schedule
    cannot change the directory, which only lists names, training levels, and
    time-away counts.
    """
    if guard is None:
        guard = EditorGuard()

    def guarded_select(resident_id: str | None) -> None:
        confirm_guarded_navigation(guard, partial(on_select, resident_id))

    creating = selected_resident_id == NEW_RESIDENT_ID
    selected = next(
        (resident for resident in instance.residents if resident.id == selected_resident_id),
        None,
    )
    detail = {
        "guard": guard,
        "schedule": schedule,
        "resident": selected,
        "creating": creating,
        "missing_id": (
            selected_resident_id
            if selected_resident_id and not creating and selected is None
            else None
        ),
        "on_select": on_select,
        "on_save": on_save,
        "on_schedule_save": on_schedule_save,
        "on_block_schedule_save": on_block_schedule_save,
        "on_schedule_change": on_schedule_change,
        "schedule_is_current": schedule_is_current,
        "block_schedule_editing": block_schedule_editing,
        "on_block_schedule_editing_change": on_block_schedule_editing_change,
        "schedule_editing": schedule_editing,
        "on_schedule_editing_change": on_schedule_editing_change,
        "active_schedule_section": active_schedule_section,
        "focus_week": focus_week,
        "on_schedule_section_change": on_schedule_section_change,
        "on_pdf_open": on_pdf_open,
    }
    if detail_panel is not None:
        return _resident_detail_panel(instance, panel=detail_panel, **detail)

    with page_shells.master_detail(
        "Residents",
        subtitle="Manage resident details, time off, preferences, and schedules.",
    ):
        with master_detail.split(detail_selected=selected is not None or creating) as split:
            select_directory = _resident_directory(
                instance,
                selected_resident_id=selected_resident_id,
                on_select=guarded_select,
            )

            def update_selection(resident_id: str | None) -> bool:
                if split.is_deleted:
                    return False
                select_directory(resident_id)
                split.classes(
                    remove="rbs-master-has-selection rbs-master-no-selection",
                    add=(
                        "rbs-master-has-selection"
                        if resident_id is not None else "rbs-master-no-selection"
                    ),
                )
                return True

            if on_directory_ready is not None:
                on_directory_ready(update_selection)
            return _resident_detail_panel(instance, **detail)


def _resident_directory(
    instance: SchedulerInput,
    *,
    selected_resident_id: str | None,
    on_select: SelectResident,
) -> Callable[[str | None], None]:
    items = {}

    def select(resident_id: str | None) -> None:
        nonlocal selected_resident_id
        selected_resident_id = resident_id
        for item_id, item in items.items():
            master_detail.mark_selected(item, item_id == resident_id)

    def render_results(query: str) -> None:
        items.clear()
        filtered = [
            resident
            for resident in instance.residents
            if not query
            or query in resident.name.casefold()
            or query in instance.training_level_label(resident.pgy).casefold()
            or query
            in instance.training_level_label(
                resident.pgy,
                compact=True,
            ).casefold()
            or query in f"pgy {resident.pgy}"
            or query in f"year {resident.pgy}"
        ]
        if not filtered:
            master_detail.no_matches("residents", "Try a different name or training level.")
            return
        grouped: dict[int, list[Resident]] = {}
        for resident in filtered:
            grouped.setdefault(resident.pgy, []).append(resident)
        for pgy in sorted(grouped, key=instance.training_level_sort_key):
            with master_detail.directory_group(
                instance.training_level_label(pgy, compact=True),
                len(grouped[pgy]),
            ):
                for resident in sorted(grouped[pgy], key=resident_display_sort_key):
                    items[resident.id] = _resident_list_item(
                        resident,
                        selected_resident_id,
                        on_select,
                    )

    master_detail.directory(
        "Resident directory",
        search_label="Search residents",
        search_placeholder="Name or training level",
        action_label="New resident",
        action_icon="person_add",
        on_action=partial(on_select, NEW_RESIDENT_ID),
        render_results=render_results,
        empty_message=None if instance.residents else (
            "No residents yet",
            "Add a resident to set their training level and time off.",
        ),
    )
    return select


def _resident_list_item(
    resident: Resident,
    selected_resident_id: str | None,
    on_select: SelectResident,
):
    vacation_label = _vacation_week_count_label(len(resident.vacation_weeks))
    day_label = _individual_day_count_label(len(resident.days_off))
    return master_detail.person_directory_item(
        "resident",
        resident.name,
        f"{vacation_label} · {day_label}",
        selected=resident.id == selected_resident_id,
        on_click=partial(on_select, resident.id),
    )


def _resident_detail_panel(
    instance: SchedulerInput,
    *,
    schedule: Schedule | None,
    resident: Resident | None,
    creating: bool,
    missing_id: str | None,
    on_select: SelectResident,
    on_save: SaveResident,
    on_schedule_save: SaveResidentSchedule | None = None,
    on_block_schedule_save: SaveResidentBlockSchedule | None = None,
    on_schedule_change: SaveResidentScheduleResult | None = None,
    schedule_is_current: bool = True,
    block_schedule_editing: bool = False,
    on_block_schedule_editing_change: Callable[[bool], None] | None = None,
    schedule_editing: bool = False,
    on_schedule_editing_change: Callable[[bool], None] | None = None,
    active_schedule_section: str = "resident_block_schedule",
    focus_week: int | None = None,
    on_schedule_section_change=None,
    on_pdf_open: OpenPdfExport | None = None,
    panel=None,
    guard: EditorGuard | None = None,
):
    editing = creating
    if panel is None:
        panel = master_detail.detail_panel()

    def render_panel() -> None:
        nonlocal editing
        if guard is not None:
            guard.clear()
        panel.clear()
        with panel:
            if creating:
                _resident_form(
                    instance,
                    resident=None,
                    on_cancel=partial(on_select, None),
                    on_save=on_save,
                    guard=guard,
                )
            elif resident is not None and editing:

                def stop_editing() -> None:
                    nonlocal editing
                    editing = False
                    render_panel()

                _resident_form(
                    instance,
                    resident=resident,
                    on_cancel=stop_editing,
                    on_save=on_save,
                    guard=guard,
                )
            elif resident is not None:

                def start_editing() -> None:
                    nonlocal editing
                    editing = True
                    render_panel()

                _resident_view(
                    instance,
                    schedule,
                    resident,
                    start_editing,
                    on_select,
                    on_schedule_save=on_schedule_save,
                    on_block_schedule_save=on_block_schedule_save,
                    on_schedule_change=on_schedule_change,
                    schedule_is_current=schedule_is_current,
                    block_schedule_editing=block_schedule_editing,
                    on_block_schedule_editing_change=on_block_schedule_editing_change,
                    schedule_editing=schedule_editing,
                    on_schedule_editing_change=on_schedule_editing_change,
                    active_schedule_section=active_schedule_section,
                    focus_week=focus_week,
                    on_schedule_section_change=on_schedule_section_change,
                    on_pdf_open=on_pdf_open,
                )
            else:
                _empty_resident_detail(missing_id)

    render_panel()
    return panel


def _resident_view(
    instance: SchedulerInput,
    schedule: Schedule | None,
    resident: Resident,
    on_edit: Callable[[], None],
    on_select: SelectResident,
    *,
    on_schedule_save: SaveResidentSchedule | None = None,
    on_block_schedule_save: SaveResidentBlockSchedule | None = None,
    on_schedule_change: SaveResidentScheduleResult | None = None,
    schedule_is_current: bool = True,
    block_schedule_editing: bool = False,
    on_block_schedule_editing_change: Callable[[bool], None] | None = None,
    schedule_editing: bool = False,
    on_schedule_editing_change: Callable[[bool], None] | None = None,
    active_schedule_section: str = "resident_block_schedule",
    focus_week: int | None = None,
    on_schedule_section_change=None,
    on_pdf_open: OpenPdfExport | None = None,
) -> None:
    from nicegui import ui

    with ui.column().classes("w-full gap-4"):
        master_detail.person_summary(
            "resident",
            resident.name,
            f"{instance.training_level_label(resident.pgy)} · "
            f"{_vacation_week_count_label(len(resident.vacation_weeks))} · "
            f"{_individual_day_count_label(len(resident.days_off))}",
            on_edit=on_edit,
            on_back=partial(on_select, None),
        )
        _resident_schedule_workspace(
            instance,
            schedule,
            resident,
            on_schedule_save=on_schedule_save,
            on_block_schedule_save=on_block_schedule_save,
            on_schedule_change=on_schedule_change,
            schedule_is_current=schedule_is_current,
            block_schedule_editing=block_schedule_editing,
            on_block_schedule_editing_change=on_block_schedule_editing_change,
            schedule_editing=schedule_editing,
            on_schedule_editing_change=on_schedule_editing_change,
            active_section=active_schedule_section,
            focus_week=focus_week,
            on_section_change=on_schedule_section_change,
            on_pdf_open=on_pdf_open,
        )


def _resident_form(
    instance: SchedulerInput,
    *,
    resident: Resident | None,
    on_cancel: Callable[[], None],
    on_save: SaveResident,
    guard: EditorGuard | None = None,
) -> None:
    from nicegui import ui

    creating = resident is None
    if guard is None:
        guard = EditorGuard()
    initial_name = resident.name if resident is not None else ""
    pgy_options = instance.training_level_name_options
    default_pgy = resident.pgy if resident is not None else next(iter(pgy_options), 1)
    initial_vacations = resident.vacation_weeks if resident is not None else []
    initial_days_off = resident.days_off if resident is not None else []
    initial_clinic_half_days = resident.clinic_half_days if resident is not None else []
    save_label = "Add resident" if creating else "Save changes"
    save_icon = "person_add" if creating else "save"
    controls: dict = {}

    def save() -> bool:
        try:
            name = controls["name"]
            pgy = controls["pgy"]
            fallback_pgy = controls["default_pgy"]
            saved_resident = Resident(
                id=resident.id if resident is not None else next_resident_id(instance),
                name=name.value or "",
                pgy=int(pgy.value or fallback_pgy),
                vacation_weeks=controls.get("vacation_weeks", initial_vacations),
                days_off=controls.get("days_off", initial_days_off),
                clinic_half_days=controls.get("clinic_half_days", initial_clinic_half_days),
                elective_preferences=(
                    resident.elective_preferences if resident is not None else []
                ),
            )
            if resident is None:
                updated = add_resident(instance, saved_resident)
                message = f"Added {saved_resident.name}"
            else:
                updated = replace_resident(instance, resident.id, saved_resident)
                message = f"Saved {saved_resident.name}"
            # Persisting can replace the detail panel and its confirmation dialog.
            with ui.context.client:
                on_save(updated, saved_resident.id)
                guard.clear()
                ui.notify(message, type="positive")
            return True
        except (ValidationError, ValueError) as exc:
            ui.notify(_validation_message(exc), type="negative", multi_line=True)
            return False

    def details() -> None:
        with ui.row().classes("w-full items-start gap-4"):
            name = (
                ui.input("Full name", value=initial_name)
                .props("outlined autofocus" if creating else "outlined")
                .classes("w-full md:flex-1")
            )
            if creating:
                # Autofocus alone does not move focus after clicking New resident.
                name.run_method("focus")
            controls["name"] = name
            controls["pgy"] = (
                ui.select(pgy_options, value=default_pgy, label="Training level")
                .props("outlined options-dense")
                .classes("w-full md:w-56")
            )
            controls["default_pgy"] = default_pgy

    with master_detail.editor_card(
        "New resident" if resident is None else f"Edit resident · {resident.name}",
        save_label=save_label,
        save_icon=save_icon,
        on_save=save,
        close_label="Cancel resident editing",
        on_close=partial(confirm_guarded_navigation, guard, on_cancel, proceed_after_save=False),
    ):
        if creating:
            with ui.column().classes("w-full p-5"):
                details()
        else:
            with page_shells.section_tabs().classes("w-full") as tabs:
                general = ui.tab("details", label="Details")
                time_off = ui.tab("time_off", label="Time off")
                clinic = ui.tab("continuity_clinic", label="Continuity clinic")
            with ui.tab_panels(tabs, value=general, animated=False).classes("w-full"):
                with ui.tab_panel(general).classes("p-5"):
                    details()
                with ui.tab_panel(time_off).classes("gap-5 p-5"):
                    with page_shells.editor_section("Vacation weeks"):
                        controls["vacation_weeks"] = _vacation_week_editor(
                            instance, initial_vacations
                        )
                    ui.separator()
                    with page_shells.editor_section("Individual days off"):
                        controls["days_off"] = _days_off_editor(instance, initial_days_off)
                with ui.tab_panel(clinic).classes("p-5"):
                    with page_shells.editor_section(
                        "Continuity clinic half-days",
                        description="These sessions recur every eligible week except during "
                        "Away rotations.",
                    ):
                        controls["clinic_half_days"] = _resident_clinic_half_day_editor(
                            instance, initial_clinic_half_days
                        )

    def draft() -> tuple:
        return (
            controls["name"].value,
            controls["pgy"].value,
            controls.get("vacation_weeks"),
            controls.get("days_off"),
            controls.get("clinic_half_days"),
        )

    initial = deepcopy(draft())
    guard.is_dirty = lambda: draft() != initial
    guard.save = save
    guard.subject = "the new resident" if resident is None else resident.name
    guard.save_label = save_label
    guard.save_icon = save_icon


def _empty_resident_detail(missing_id: str | None) -> None:
    title = "Resident not found" if missing_id else "Select a resident"
    description = (
        "That resident is no longer in this workspace. Select another resident from the directory."
        if missing_id
        else "Choose someone from the directory to view their details, or add a new resident."
    )
    master_detail.empty_detail(
        icon="person_search",
        title=title,
        description=description,
    )


def _week_count_label(count: int) -> str:
    return f"{count} week" if count == 1 else f"{count} weeks"


def _vacation_week_count_label(count: int) -> str:
    if count == 0:
        return "No vacation weeks"
    return f"{count} vacation week" if count == 1 else f"{count} vacation weeks"


def _day_count_label(count: int) -> str:
    return f"{count} day" if count == 1 else f"{count} days"


def _individual_day_count_label(count: int) -> str:
    if count == 0:
        return "No individual days off"
    return f"{count} individual day off" if count == 1 else f"{count} individual days off"


def _vacation_week_editor(
    instance: SchedulerInput,
    initial_weeks: list[int],
) -> list[int]:
    from nicegui import ui

    weeks = sorted(initial_weeks)
    selected_container = ui.column().classes("w-full gap-2")

    def render_selected() -> None:
        selected_container.clear()
        with selected_container:
            if weeks:
                with ui.row().classes("w-full gap-2"):
                    for week in weeks:
                        monday = vacation_monday(instance, week)

                        def remove(event, selected_week: int = week) -> None:
                            if event.value:
                                return
                            weeks.remove(selected_week)
                            render_selected()

                        ui.chip(
                            f"{monday:%b} {monday.day}, {monday:%Y} · Week {week}",
                            icon="event",
                            color=None,
                            removable=True,
                            on_value_change=remove,
                        ).classes("rbs-vacation-chip")
            if len(weeks) > 4:
                with ui.row().classes("rbs-vacation-warning w-full items-center gap-2 rounded p-2"):
                    ui.icon("warning")
                    ui.label(
                        f"{len(weeks)} vacation weeks selected — this exceeds four weeks."
                    ).classes("rbs-font-semibold")
            else:
                ui.label(f"{len(weeks)} of 4 vacation weeks selected").classes(
                    "rbs-type-caption rbs-text-muted"
                )

    render_selected()

    with ui.row().classes("w-full items-center gap-2"):
        calendar = time_away_calendar(instance, vacation=True)
        selected_date = calendar.selected_date

        def add_week() -> None:
            try:
                week = vacation_week_for_monday(instance, selected_date.value or "")
                if week in weeks:
                    raise ValueError(f"week {week} is already selected")
                weeks.append(week)
                weeks.sort()
                calendar.reset()
                render_selected()
            except ValueError as exc:
                ui.notify(str(exc), type="negative")

        ui.button("Add week", icon="add", on_click=add_week).props(SECONDARY_BUTTON_PROPS)

    return weeks


def _days_off_editor(
    instance: SchedulerInput,
    initial_days: list[date],
) -> list[date]:
    from nicegui import ui

    days = sorted(initial_days)
    selected_container = ui.column().classes("w-full gap-2")

    def render_selected() -> None:
        selected_container.clear()
        with selected_container:
            if not days:
                ui.label("No individual days off selected.").classes("rbs-type-body rbs-text-muted")
                return
            with ui.row().classes("w-full gap-2"):
                for selected_day in days:

                    def remove(event, day_to_remove: date = selected_day) -> None:
                        if event.value:
                            return
                        days.remove(day_to_remove)
                        render_selected()

                    ui.chip(
                        f"{selected_day:%a, %b} {selected_day.day}, {selected_day:%Y}",
                        icon="event_busy",
                        color=None,
                        removable=True,
                        on_value_change=remove,
                    ).classes("rbs-day-off-chip")
            ui.label(_day_count_label(len(days)) + " off").classes(
                "rbs-type-caption rbs-text-muted"
            )

    render_selected()

    with ui.row().classes("w-full items-center gap-2"):
        calendar = time_away_calendar(instance, vacation=False)
        selected_date = calendar.selected_date

        def add_day() -> None:
            try:
                selected_day = day_off_date(instance, selected_date.value or "")
                if selected_day in days:
                    raise ValueError(f"{selected_day:%b %d, %Y} is already selected")
                days.append(selected_day)
                days.sort()
                calendar.reset()
                render_selected()
            except ValueError as exc:
                ui.notify(str(exc), type="negative")

        ui.button("Add day", icon="add", on_click=add_day).props(SECONDARY_BUTTON_PROPS)

    return days
