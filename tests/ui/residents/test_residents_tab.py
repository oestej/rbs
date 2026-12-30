from datetime import date, timedelta

import pytest

from rbs.catalog import sample_instance
from rbs.models.resident import ElectivePreferenceRequest, Resident
from rbs.ui.residents.electives import (
    elective_preference_options,
    replace_elective_preferences,
)
from rbs.ui.residents.ops import (
    add_resident,
    add_resident_clinic_slot,
    change_resident_clinic_slot_site,
    day_off_date,
    day_off_is_selectable,
    move_resident_clinic_slot,
    next_resident_id,
    remove_resident_clinic_slot,
    replace_resident,
    resident_clinic_available_site_ids,
    resident_clinic_schedule_report_rows,
    resident_clinic_slot,
    resident_clinic_slot_locked,
    resident_clinic_target_conflicts,
    resident_clinic_week_override_delta,
    resident_schedule_report_rows,
    set_resident_clinic_slot_locked,
    vacation_monday,
    vacation_monday_is_selectable,
    vacation_month_dates,
    vacation_range_for_monday,
    vacation_week_for_monday,
)
from rbs.ui.residents.schedule import (
    _open_resident_block_dialog,
    _resident_exhausted_block_rotations,
    _resident_required_block_counts,
    _resident_schedule_workspace,
    _resident_scheduled_block_counts,
    _schedule_week_date_ranges,
)
from rbs.ui.residents.tab import NEW_RESIDENT_ID, _resident_view, render_residents_tab


def _open_schedule_section(before: set[int], name: str) -> None:
    """Open one schedule section the way clicking its tab does.

    The block and clinic reports are built when their tab is first shown, so a
    test that inspects either one has to open it first.
    """
    from nicegui import ui

    tabs = next(
        element
        for element_id, element in ui.context.client.elements.items()
        if element_id not in before and element.__class__.__name__ == "Tabs"
    )
    tabs.value = name


def _elements_orphaned_by(before: set[int]) -> list:
    """Live elements sitting under a deleted parent.

    Rendering into a container that a tab refresh already tore down leaves rows
    registered on the client forever: nothing owns them, so nothing deletes them.
    """
    from nicegui import ui

    orphans = []
    for element_id, element in ui.context.client.elements.items():
        if element_id in before or element.is_deleted:
            continue
        slot = element.parent_slot
        while slot is not None:
            if slot.parent.is_deleted:
                orphans.append(element)
                break
            slot = slot.parent.parent_slot
    return orphans


def test_schedule_sections_are_built_when_their_tab_is_opened() -> None:
    from nicegui import ui

    instance = sample_instance()
    before = set(ui.context.client.elements)

    _resident_schedule_workspace(
        instance,
        None,
        instance.residents[0],
        active_section="resident_elective_preference",
    )

    def labels() -> set:
        return {
            getattr(element, "_text", None)
            for element_id, element in ui.context.client.elements.items()
            if element_id not in before
        }

    # Every accepted edit rebuilds this card. Ranking Electives must not redraw
    # the two schedule reports, which are the expensive part of it.
    assert "Ranked requests" in labels()
    assert "No block schedule available" not in labels()
    assert "No clinic schedule available" not in labels()

    _open_schedule_section(before, "resident_block_schedule")
    assert "No block schedule available" in labels()
    assert "No clinic schedule available" not in labels()

    _open_schedule_section(before, "resident_clinic_schedule")
    assert "No clinic schedule available" in labels()


def test_ranking_electives_repeatedly_does_not_accumulate_orphaned_rows() -> None:
    from nicegui import ui

    from rbs.ui.residents.electives import (
        elective_preference_options,
        render_elective_preferences,
    )

    instance = sample_instance()
    resident_id = "resident-001"
    state = {
        "instance": instance.revised(
            residents=[
                item.model_copy(update={"elective_preferences": []})
                if item.id == resident_id
                else item
                for item in instance.residents
            ]
        )
    }
    before = set(ui.context.client.elements)
    panel = ui.column()

    def save(updated, _resident_id, _impact) -> None:
        # The session refreshes the visible tab after every accepted edit.
        state["instance"] = updated
        rebuild()

    def rebuild() -> None:
        panel.clear()
        with panel:
            current = state["instance"]
            render_elective_preferences(
                current,
                None,
                current.residents_by_id[resident_id],
                on_schedule_save=save,
                schedule_is_current=True,
            )

    rebuild()

    def choose(value: str) -> None:
        select = next(
            element
            for element_id, element in ui.context.client.elements.items()
            if element_id not in before
            and not element.is_deleted
            and element.__class__.__name__ == "Select"
        )
        select.value = value

    resident = state["instance"].residents_by_id[resident_id]
    options = list(elective_preference_options(state["instance"], resident))
    for value in options[:3]:
        choose(value)

    ranked = state["instance"].residents_by_id[resident_id].elective_preferences
    assert [item.rotation_id for item in ranked] == [
        value.rsplit("|", 1)[0] for value in options[:3]
    ]
    assert _elements_orphaned_by(before) == []


def test_elective_preferences_preserve_order_duplicates_and_prune_incompatible() -> None:
    instance = sample_instance()
    resident = instance.residents_by_id["resident-009"]
    preferences = [
        ElectivePreferenceRequest(rotation_id="fmed", duration_weeks=2),
        ElectivePreferenceRequest(rotation_id="night_float", duration_weeks=2),
        ElectivePreferenceRequest(rotation_id="fmed", duration_weeks=2),
    ]

    updated = replace_elective_preferences(instance, resident.id, preferences)

    assert updated.residents_by_id[resident.id].elective_preferences == preferences
    raw = updated.model_dump(mode="json")
    saved = next(item for item in raw["residents"] if item["id"] == resident.id)
    saved["elective_preferences"].extend(
        [
            {"rotation_id": "missing", "duration_weeks": 2},
            {"rotation_id": "night_float", "duration_weeks": 4},
        ]
    )
    normalized = type(instance).model_validate(raw)
    assert normalized.residents_by_id[resident.id].elective_preferences == preferences


def test_nonrepeatable_elective_prunes_duplicate_resident_requests() -> None:
    from rbs.ui.rotations.ops import set_elective_eligibility

    instance = set_elective_eligibility(
        sample_instance(),
        "fmed",
        eligible=True,
        eligible_pgys=[2],
        repeatable=False,
    )
    resident = instance.residents_by_id["resident-009"]
    request = ElectivePreferenceRequest(rotation_id="fmed", duration_weeks=2)

    updated = replace_elective_preferences(
        instance,
        resident.id,
        [request, request],
    )

    assert updated.residents_by_id[resident.id].elective_preferences == [request]


def test_elective_preference_options_pair_services_with_direct_inventory() -> None:
    instance = sample_instance()

    pgy1 = elective_preference_options(instance, instance.residents_by_id["resident-001"])
    pgy2 = elective_preference_options(instance, instance.residents_by_id["resident-009"])

    assert list(pgy1) == [
        "geriatrics|2",
        "night_float|2",
        "palliative_care|2",
    ]
    assert pgy1 == {
        "geriatrics|2": "GERI · Geriatrics · 2 weeks",
        "night_float|2": "NF · Night Float · 2 weeks",
        "palliative_care|2": "PALL · Palliative Care · 2 weeks",
    }
    assert list(pgy2) == [
        "fmed|2",
        "geriatrics|2",
        "night_float|2",
        "palliative_care|2",
    ]


def test_elective_preference_tab_renders_empty_fallback_state_and_stays_active() -> None:
    from nicegui import ui

    instance = sample_instance()
    resident = instance.residents[0].model_copy(update={"elective_preferences": []})
    before = set(ui.context.client.elements)

    _resident_schedule_workspace(
        instance,
        None,
        resident,
        on_schedule_save=lambda _instance, _resident_id, _preserve: None,
        active_section="resident_elective_preference",
    )

    created = [
        element
        for element_id, element in ui.context.client.elements.items()
        if element_id not in before
    ]
    labels = {getattr(element, "_text", None) for element in created}
    panels = next(element for element in created if element.__class__.__name__ == "TabPanels")
    buttons = {
        element._props.get("label") for element in created if element.__class__.__name__ == "Button"
    }

    assert panels._props["model-value"] == "resident_elective_preference"
    assert "Elective preferences" in labels
    assert "No services ranked" in labels
    assert (
        "All direct Elective blocks will use Clinic (Elective fallback) on the next solve."
        in labels
    )
    assert "Add request" not in buttons
    assert "Save preferences" not in buttons
    selects = [
        element for element in created if element.__class__.__name__ == "Select"
    ]
    assert [select._props.get("label") for select in selects] == [
        "Add a service and block length"
    ]


def test_elective_preference_changes_add_reorder_and_remove_autosave() -> None:
    from nicegui import ui

    from rbs.ui.residents.electives import render_elective_preferences

    instance = sample_instance()
    resident = instance.residents_by_id["resident-001"].model_copy(
        update={"elective_preferences": []}
    )
    saved: list[tuple] = []
    before = set(ui.context.client.elements)
    render_elective_preferences(
        instance,
        None,
        resident,
        on_schedule_save=lambda *args: saved.append(args),
        schedule_is_current=True,
    )

    def current_elements():
        return {
            element_id: element
            for element_id, element in ui.context.client.elements.items()
            if element_id not in before and not element._deleted
        }

    def find_select():
        return next(
            element
            for element in current_elements().values()
            if element.__class__.__name__ == "Select"
        )

    def saved_preferences(index: int):
        updated, resident_id, _preserve = saved[index]
        assert resident_id == resident.id
        return updated.residents_by_id[resident.id].elective_preferences

    def buttons_with_icon(icon: str):
        return [
            element
            for element in current_elements().values()
            if element.__class__.__name__ == "Button"
            and element._props.get("icon") == icon
        ]

    # Choosing a service adds it and saves without any button.
    find_select().set_value("geriatrics|2")
    assert len(saved) == 1
    assert [(item.rotation_id, item.duration_weeks) for item in saved_preferences(0)] == [
        ("geriatrics", 2)
    ]
    assert find_select().value is None
    find_select().set_value("night_float|2")
    assert len(saved) == 2
    assert [(item.rotation_id, item.duration_weeks) for item in saved_preferences(1)] == [
        ("geriatrics", 2),
        ("night_float", 2),
    ]

    # Reordering the stack saves as well.
    next(
        iter(buttons_with_icon("arrow_downward")[0]._event_listeners.values())
    ).handler(None)
    assert len(saved) == 3
    assert [(item.rotation_id, item.duration_weeks) for item in saved_preferences(2)] == [
        ("night_float", 2),
        ("geriatrics", 2),
    ]

    # Removing a request saves the remainder.
    next(
        iter(buttons_with_icon("delete_outline")[0]._event_listeners.values())
    ).handler(None)
    assert len(saved) == 4
    assert [(item.rotation_id, item.duration_weeks) for item in saved_preferences(3)] == [
        ("geriatrics", 2)
    ]


def test_elective_preference_tab_reports_solved_fallback_blocks() -> None:
    from nicegui import ui

    from rbs.models.enums import RotationKind, SolverEngineName, SolverStatus
    from rbs.models.schedule import Assignment, Schedule, ScheduleMeta

    instance = sample_instance()
    resident = instance.residents[0]
    schedule = Schedule(
        meta=ScheduleMeta(
            academic_year=instance.academic_year,
            engine=SolverEngineName.STUB,
            status=SolverStatus.FEASIBLE,
        ),
        assignments=[
            Assignment(
                resident_id=resident.id,
                rotation_id="clinic",
                kind=RotationKind.CLINIC,
                elective=True,
                elective_fallback=True,
                start_week=9,
                end_week=10,
                weeks=[9, 10],
                block_start_week=9,
                block_duration_weeks=2,
            )
        ],
    )
    before = set(ui.context.client.elements)

    _resident_schedule_workspace(instance, schedule, resident)

    labels = {
        getattr(element, "_text", None)
        for element_id, element in ui.context.client.elements.items()
        if element_id not in before
    }
    assert "1 Clinic (Elective fallback) block" in labels
    assert "Current schedule · weeks 9–10" in labels


def test_resident_directory_owns_the_new_resident_action() -> None:
    from nicegui import ui

    instance = sample_instance()
    before = set(ui.context.client.elements)

    render_residents_tab(
        instance,
        selected_resident_id=None,
        on_select=lambda _resident_id: None,
        on_save=lambda _instance, _resident_id: None,
    )

    created = [
        element
        for element_id, element in ui.context.client.elements.items()
        if element_id not in before
    ]
    labels = {getattr(element, "_text", None) for element in created}
    directory_label = next(
        element for element in created if getattr(element, "_text", None) == "Resident directory"
    )
    new_resident = next(
        element
        for element in created
        if element.__class__.__name__ == "Button" and element._props.get("label") == "New resident"
    )
    master_split = next(
        element for element in created if "rbs-master-split" in getattr(element, "_classes", [])
    )
    person_items = [
        element
        for element in created
        if element.__class__.__name__ == "Item"
        and "rbs-person-directory-item" in getattr(element, "_classes", [])
    ]
    person_summaries = [
        element
        for element in created
        if "rbs-person-directory-summary" in getattr(element, "_classes", [])
    ]

    assert "Residents" in labels
    assert any("rbs-master-page" in getattr(element, "_classes", []) for element in created)
    assert "16 total" not in labels
    assert "Review individual schedules and manage resident information and time off." not in labels
    assert new_resident.parent_slot.parent is directory_label.parent_slot.parent
    assert "items-stretch" in master_split._classes
    assert "items-start" not in master_split._classes
    assert "rbs-master-no-selection" in master_split._classes
    assert len(person_items) == len(instance.residents)
    assert len(person_summaries) == len(instance.residents)


def test_new_resident_form_autofocuses_full_name_and_hides_time_off_and_clinic(
    monkeypatch,
) -> None:
    from nicegui import ui
    from nicegui.elements.input import Input

    focus_calls: list = []
    monkeypatch.setattr(
        Input,
        "run_method",
        lambda self, name, *args, **kwargs: focus_calls.append((self, name)),
    )

    instance = sample_instance()
    before = set(ui.context.client.elements)

    render_residents_tab(
        instance,
        selected_resident_id=NEW_RESIDENT_ID,
        on_select=lambda _resident_id: None,
        on_save=lambda _instance, _resident_id: None,
    )

    full_name = next(
        element
        for element_id, element in ui.context.client.elements.items()
        if element_id not in before
        and element.__class__.__name__ == "Input"
        and element._props.get("label") == "Full name"
    )
    labels = {
        getattr(element, "_text", None)
        for element_id, element in ui.context.client.elements.items()
        if element_id not in before
    }

    assert full_name._props.get("autofocus") is True
    assert (full_name, "focus") in focus_calls
    assert "Vacation and Other Days Off (single days)" not in labels
    assert "Vacation weeks" not in labels
    assert "Other days off" not in labels
    assert "Continuity clinic half-days" not in labels
    assert "No recurring resident half-days." not in labels


def test_edit_resident_form_does_not_request_focus(monkeypatch) -> None:
    from nicegui import ui
    from nicegui.elements.input import Input

    from rbs.ui.residents.tab import _resident_form

    focus_calls: list = []
    monkeypatch.setattr(
        Input,
        "run_method",
        lambda self, name, *args, **kwargs: focus_calls.append((self, name)),
    )

    before = set(ui.context.client.elements)
    _resident_form(
        sample_instance(),
        resident=sample_instance().residents[0],
        on_cancel=lambda: None,
        on_save=lambda _instance, _resident_id: None,
    )
    labels = {
        getattr(element, "_text", None)
        for element_id, element in ui.context.client.elements.items()
        if element_id not in before
    }

    assert focus_calls == []
    assert "Continuity clinic half-days" in labels


def _click_resident_control(element) -> None:
    from nicegui.events import ClickEventArguments

    listener = next(e for e in element._event_listeners.values() if e.type == "click")
    listener.handler(ClickEventArguments(sender=element, client=element.client))


def test_resident_form_tab_changes_alone_do_not_trigger_a_discard_prompt() -> None:
    from nicegui import ui

    from rbs.ui.residents.tab import _resident_form

    instance = sample_instance()
    closed = []
    with ui.column() as form:
        _resident_form(
            instance,
            resident=instance.residents[0],
            on_cancel=lambda: closed.append(True),
            on_save=lambda *_: pytest.fail("Closing an unchanged form should not save"),
        )
    tabs = next(e for e in form.descendants() if isinstance(e, ui.tabs))
    sections = [e for e in tabs.descendants() if isinstance(e, ui.tab)]
    assert [tab.label for tab in sections] == ["Details", "Time off", "Continuity clinic"]
    assert all(not tab.icon for tab in sections)
    for section in sections:
        tabs.value = section
    close = next(
        e for e in form.descendants() if e.props.get("aria-label") == "Cancel resident editing"
    )
    _click_resident_control(close)
    assert closed == [True]


def test_resident_directory_switch_guards_and_saves_one_draft_across_tabs() -> None:
    from nicegui import ui

    instance = sample_instance()
    resident, other = instance.residents[:2]
    saved, selected = [], []
    with ui.column() as page:
        panel = render_residents_tab(
            instance,
            selected_resident_id=resident.id,
            on_select=selected.append,
            on_save=lambda *args: saved.append(args),
        )

    def button(parent, label):
        return next(e for e in parent.descendants() if isinstance(e, ui.button) and e.text == label)

    _click_resident_control(button(panel, "Edit resident"))
    tabs = next(e for e in panel.descendants() if isinstance(e, ui.tabs))
    name = next(e for e in panel.descendants() if e.props.get("label") == "Full name")
    name.value = "Avery Tran"
    tabs.value = "time_off"
    vacation = next(e for e in panel.descendants() if "rbs-vacation-chip" in e.classes)
    vacation.value = False
    tabs.value = "continuity_clinic"
    _click_resident_control(button(panel, "Add half-day"))
    tabs.value = "details"
    assert name.value == "Avery Tran"

    next_resident = next(
        e for e in page.descendants()
        if isinstance(e, ui.item)
        and any(getattr(child, "text", None) == other.name for child in e.descendants())
    )
    before = set(ui.context.client.elements)
    _click_resident_control(next_resident)
    assert not selected and not saved
    dialog = next(
        e for key, e in ui.context.client.elements.items()
        if key not in before and isinstance(e, ui.dialog) and e.value
    )
    _click_resident_control(button(dialog, "Save changes"))
    assert selected == [other.id]
    [(updated, saved_id)] = saved
    assert saved_id == resident.id
    edited = updated.residents_by_id[saved_id]
    assert edited.name == "Avery Tran"
    assert edited.vacation_weeks == resident.vacation_weeks[1:]
    assert len(edited.clinic_half_days) == len(resident.clinic_half_days) + 1
    assert edited.elective_preferences == resident.elective_preferences


def test_saving_from_the_close_prompt_does_not_rebuild_a_replaced_panel() -> None:
    from nicegui import ui

    instance = sample_instance()
    with ui.column() as page:
        panel = render_residents_tab(
            instance,
            selected_resident_id=instance.residents[0].id,
            on_select=lambda _: pytest.fail("Saving already selects the resident"),
            on_save=lambda *_: page.clear(),
        )
    with panel:
        _click_resident_control(next(
            e for e in panel.descendants() if isinstance(e, ui.button) and e.text == "Edit resident"
        ))
        next(e for e in panel.descendants() if e.props.get("label") == "Full name").value = "Test"
        before = set(ui.context.client.elements)
        _click_resident_control(next(
            e for e in panel.descendants() if e.props.get("aria-label") == "Cancel resident editing"
        ))
    prompt = next(
        e for key, e in ui.context.client.elements.items()
        if key not in before and isinstance(e, ui.dialog) and e.value
    )
    with prompt:
        _click_resident_control(next(
            e for e in prompt.descendants() if isinstance(e, ui.button) and e.text == "Save changes"
        ))
    assert panel.is_deleted
    assert not list(panel.descendants())


def test_resident_form_save_sits_beside_close_without_cancel_button() -> None:
    from nicegui import ui

    from rbs.ui.residents.tab import _resident_form

    for resident in (sample_instance().residents[0], None):
        before = set(ui.context.client.elements)
        _resident_form(
            sample_instance(),
            resident=resident,
            on_cancel=lambda: None,
            on_save=lambda _instance, _resident_id: None,
        )
        created = {
            element_id: element
            for element_id, element in ui.context.client.elements.items()
            if element_id not in before
        }
        buttons = [
            element
            for element in created.values()
            if element.__class__.__name__ == "Button"
        ]
        labels = {element._props.get("label") for element in buttons}
        expected = "Add resident" if resident is None else "Save changes"
        assert expected in labels
        assert "Cancel" not in labels

        save_button = next(
            element for element in buttons if element._props.get("label") == expected
        )
        close_button = next(
            element
            for element in buttons
            if element._props.get("aria-label") == "Cancel resident editing"
        )
        assert save_button.parent_slot.parent is close_button.parent_slot.parent
        siblings = [
            element
            for element in created.values()
            if element.parent_slot.parent is save_button.parent_slot.parent
        ]
        assert siblings.index(close_button) == siblings.index(save_button) + 1


def test_selected_resident_uses_the_compact_detail_layout() -> None:
    from nicegui import ui

    instance = sample_instance()
    before = set(ui.context.client.elements)

    render_residents_tab(
        instance,
        selected_resident_id=instance.residents[0].id,
        on_select=lambda _resident_id: None,
        on_save=lambda _instance, _resident_id: None,
    )

    master_split = next(
        element
        for element_id, element in ui.context.client.elements.items()
        if element_id not in before and "rbs-master-split" in getattr(element, "_classes", [])
    )

    assert "rbs-master-has-selection" in master_split._classes


def test_resident_view_prioritizes_schedule_and_keeps_edit_secondary() -> None:
    from nicegui import ui

    instance = sample_instance()
    before = set(ui.context.client.elements)

    _resident_view(
        instance,
        None,
        instance.residents[0],
        on_edit=lambda: None,
        on_select=lambda _resident_id: None,
    )
    _open_schedule_section(before, "resident_clinic_schedule")

    created = [
        element
        for element_id, element in ui.context.client.elements.items()
        if element_id not in before
    ]
    buttons = {
        element._props.get("label"): element._props
        for element in created
        if element.__class__.__name__ == "Button"
    }
    labels = {getattr(element, "_text", None) for element in created}
    tab_labels = {
        element._props.get("label") for element in created if element.__class__.__name__ == "Tab"
    }
    large_avatars = [
        element
        for element in created
        if element.__class__.__name__ == "Avatar"
        and "rbs-resident-avatar-large" in element._classes
    ]
    schedule_tabs = next(element for element in created if element.__class__.__name__ == "Tabs")
    export_button = next(
        element for element in created if element._props.get("label") == "Export PDF"
    )
    back_button = next(
        element
        for element in created
        if element.__class__.__name__ == "Button" and element._props.get("icon") == "arrow_back"
    )
    assert "Schedule" not in buttons
    assert buttons["Edit resident"]["outline"]
    assert back_button._props["aria-label"] == "Back to resident directory"
    assert buttons["Export PDF"]["outline"]
    assert "Avery Chen's schedule" not in labels
    assert "PGY 1 · 4 vacation weeks · No individual days off" in labels
    assert "Resident details" not in labels
    assert "Vacation and Other Days Off (single days)" not in labels
    assert "No block schedule available" in labels
    assert "No clinic schedule available" in labels
    assert tab_labels == {
        "Block Schedule",
        "Clinic Schedule",
        "Elective preferences",
    }
    assert not large_avatars
    assert "inline-label" in schedule_tabs._props
    assert "rbs-resident-schedule-header" in schedule_tabs.parent_slot.parent._classes
    schedule_actions = export_button.parent_slot.parent
    assert "rbs-resident-schedule-actions" in schedule_actions._classes
    assert schedule_actions.parent_slot.parent is schedule_tabs.parent_slot.parent
    assert not any(element.__class__.__name__ == "Dialog" for element in created)
    assert "Close" not in buttons
    show_completed = [
        element
        for element in created
        if element.__class__.__name__ == "Checkbox"
        and getattr(element, "_text", None) == "Show completed"
    ]
    assert len(show_completed) == 2
    assert all(checkbox._props["model-value"] is False for checkbox in show_completed)


def test_block_schedule_edit_mode_contains_add_and_lock_tools() -> None:
    from nicegui import ui

    instance = sample_instance()
    before = set(ui.context.client.elements)
    _resident_view(
        instance,
        None,
        instance.residents[0],
        on_edit=lambda: None,
        on_select=lambda _resident_id: None,
        on_schedule_save=lambda _instance, _resident_id, _preserve: None,
        block_schedule_editing=True,
        on_block_schedule_editing_change=lambda _editing: None,
    )
    created = [
        element
        for element_id, element in ui.context.client.elements.items()
        if element_id not in before
    ]
    button_labels = {
        element._props.get("label") for element in created if element.__class__.__name__ == "Button"
    }
    tab_labels = {
        element._props.get("label") for element in created if element.__class__.__name__ == "Tab"
    }
    labels = {getattr(element, "_text", None) for element in created}
    schedule_panels = next(
        element for element in created if element.__class__.__name__ == "TabPanels"
    )

    assert tab_labels == {
        "Block Schedule",
        "Clinic Schedule",
        "Elective preferences",
    }
    assert "Manual Override Blocks" not in tab_labels
    assert schedule_panels._props["model-value"] == "resident_block_schedule"
    assert "Schedule tools" not in labels
    assert "Hardcode, edit, lock, or unlock this resident's blocks" not in labels
    assert not any(
        isinstance(label, str) and label.startswith("Hardcoded blocks are exact")
        for label in labels
    )
    assert {
        "Add block",
        "Return to view",
        "Lock all rotations",
        "Unlock all rotations",
        "Unlock",
    } <= button_labels
    assert "Hardcode block" not in button_labels
    assert "Delete" not in button_labels


def test_block_schedule_edit_mode_toggles_tools_inline() -> None:
    from nicegui import ui

    instance = sample_instance()
    editing_changes: list[bool] = []
    saves: list[tuple] = []
    before = set(ui.context.client.elements)
    _resident_schedule_workspace(
        instance,
        None,
        instance.residents[0],
        on_schedule_save=lambda *args: saves.append(args),
        on_block_schedule_editing_change=editing_changes.append,
    )

    def current_buttons():
        return [
            element
            for element_id, element in ui.context.client.elements.items()
            if element_id not in before
            and element.__class__.__name__ == "Button"
            and not element._deleted
        ]

    edit = next(
        element for element in current_buttons() if element._props.get("label") == "Edit schedule"
    )
    edit_actions = edit.parent_slot.parent
    show_completed = next(
        element
        for element_id, element in ui.context.client.elements.items()
        if element_id not in before
        and element.__class__.__name__ == "Checkbox"
        and getattr(element, "_text", None) == "Show completed"
        and element.parent_slot.parent is edit_actions
    )
    assert show_completed.id < edit.id

    next(iter(edit._event_listeners.values())).handler(None)

    assert editing_changes == [True]
    assert {"Return to view", "Add block"} <= {
        element._props.get("label") for element in current_buttons()
    }

    done = next(
        element for element in current_buttons() if element._props.get("label") == "Return to view"
    )
    next(iter(done._event_listeners.values())).handler(None)

    assert editing_changes == [True, False]
    assert "Add block" not in {element._props.get("label") for element in current_buttons()}
    # Returning to view is navigation only: it never saves by itself.
    assert saves == []


def test_block_schedule_edit_mode_interleaves_solved_and_pending_rows() -> None:
    from nicegui import ui

    from rbs.models.enums import RotationKind, SolverEngineName, SolverStatus
    from rbs.models.locks import LockedPlacement
    from rbs.models.schedule import Assignment, Schedule, ScheduleMeta

    instance = sample_instance()
    resident = instance.residents[8]
    instance = instance.model_copy(
        update={
            "locks": [
                LockedPlacement(
                    resident_id=resident.id,
                    rotation_id="clinic",
                    weeks=[3, 4],
                    exact_block=True,
                ),
                LockedPlacement(
                    resident_id=resident.id,
                    rotation_id="night_float",
                    weeks=[6],
                ),
            ]
        }
    )
    schedule = Schedule(
        meta=ScheduleMeta(
            academic_year=instance.academic_year,
            engine=SolverEngineName.STUB,
            status=SolverStatus.FEASIBLE,
        ),
        assignments=[
            Assignment(
                resident_id=resident.id,
                rotation_id="fmed",
                kind=RotationKind.FMED,
                start_week=1,
                end_week=2,
                weeks=[1, 2],
                block_start_week=1,
                block_duration_weeks=2,
            ),
            Assignment(
                resident_id=resident.id,
                rotation_id="clinic",
                kind=RotationKind.CLINIC,
                start_week=7,
                end_week=8,
                weeks=[7, 8],
                block_start_week=7,
                block_duration_weeks=2,
            ),
        ],
    )
    before = set(ui.context.client.elements)

    _resident_schedule_workspace(
        instance,
        schedule,
        resident,
        on_schedule_save=lambda _instance, _resident_id, _preserve: None,
        schedule_is_current=False,
        block_schedule_editing=True,
        on_block_schedule_editing_change=lambda _editing: None,
    )

    created = [
        element
        for element_id, element in ui.context.client.elements.items()
        if element_id not in before
    ]
    labels = {getattr(element, "_text", None) for element in created}
    rows = [
        element
        for element in created
        if "rbs-resident-block-management-row" in getattr(element, "_classes", [])
    ]

    def row_text(element) -> list[str]:
        text = [element._text] if getattr(element, "_text", None) else []
        return text + [
            value
            for slot in element.slots.values()
            for child in slot.children
            for value in row_text(child)
        ]

    assert "Working schedule" not in labels
    assert "Current schedule" not in labels
    assert "Pending blocks and manual pins" not in labels
    assert [row_text(row)[:2] for row in rows] == [
        ["Weeks 1–2 (Jun 29–Jul 12, 2026)", "FMED · Family Med Education Service"],
        ["Weeks 3–4 (Jul 13–26, 2026)", "CLINIC · Clinic"],
        ["Week 5 (Jul 27–Aug 2, 2026)", "Unscheduled"],
        ["Week 6 (Aug 3–9, 2026)", "NF · Night Float"],
        ["Weeks 7–8 (Aug 10–23, 2026)", "CLINIC · Clinic"],
        ["Weeks 9–52 (Aug 24, 2026–Jun 27, 2027)", "Unscheduled"],
    ]
    assert "Block · pending solve" in row_text(rows[1])
    assert "Manual week pin" in row_text(rows[3])


def test_pending_week_dates_preserve_noncontiguous_ranges() -> None:
    assert _schedule_week_date_ranges(sample_instance(), [1, 2, 4]) == (
        "Jun 29–Jul 12, 2026; Jul 20–26, 2026"
    )


def test_saving_a_manual_block_places_it_on_the_working_schedule() -> None:
    from nicegui import ui
    from nicegui.events import ClickEventArguments

    from rbs.models.enums import RotationKind, SolverEngineName, SolverStatus
    from rbs.models.schedule import Assignment, Schedule, ScheduleMeta
    from rbs.ui.locks import ScheduleBlock

    instance = sample_instance()
    resident = instance.residents[8]
    schedule = Schedule(
        meta=ScheduleMeta(
            academic_year=instance.academic_year,
            engine=SolverEngineName.STUB,
            status=SolverStatus.FEASIBLE,
        ),
        assignments=[
            Assignment(
                resident_id=resident.id,
                rotation_id="fmed",
                kind=RotationKind.FMED,
                start_week=7,
                end_week=10,
                weeks=[7, 8, 9, 10],
                block_start_week=7,
                block_duration_weeks=4,
            )
        ],
    )
    saved: list[tuple] = []
    legacy_saves: list[tuple] = []
    before = set(ui.context.client.elements)

    _open_resident_block_dialog(
        instance,
        schedule,
        resident,
        on_schedule_save=lambda *args: legacy_saves.append(args),
        on_block_schedule_save=lambda *args: saved.append(args),
        schedule_is_current=True,
        initial=ScheduleBlock(
            resident_id=resident.id,
            rotation_id="clinic",
            start_week=7,
            duration_weeks=2,
        ),
    )
    save = next(
        element
        for element_id, element in ui.context.client.elements.items()
        if element_id not in before
        and element.__class__.__name__ == "Button"
        and element._props.get("label") == "Save block"
    )
    listener = next(
        listener for listener in save._event_listeners.values() if listener.type == "click"
    )

    listener.handler(ClickEventArguments(sender=save, client=save.client))

    assert legacy_saves == []
    assert len(saved) == 1
    updated_instance, updated_schedule, resident_id = saved[0]
    assert resident_id == resident.id
    assert any(
        lock.exact_block and lock.rotation_id == "clinic" and lock.weeks == [7, 8]
        for lock in updated_instance.locks
    )
    placed = updated_schedule.assignment_for(resident.id, 7)
    assert placed is not None
    assert placed.rotation_id == "clinic"
    assert placed.clinic_slots == []
    assert updated_schedule.assignment_for(resident.id, 9) is None
    assert updated_schedule.is_working_draft
    assert updated_schedule.meta.status is SolverStatus.UNKNOWN

    before = set(ui.context.client.elements)
    _resident_schedule_workspace(
        updated_instance,
        updated_schedule,
        resident,
        on_schedule_save=lambda _instance, _resident_id, _preserve: None,
        today=date(2026, 8, 10),
        block_schedule_editing=False,
        on_block_schedule_editing_change=lambda _editing: None,
    )
    labels = {
        getattr(element, "_text", None)
        for element_id, element in ui.context.client.elements.items()
        if element_id not in before
    }
    assert "Block · pending solve" not in labels
    assert "Weeks 7–8" in labels
    assert "Clinic" in labels


def test_block_and_clinic_schedule_headers_share_control_layout() -> None:
    from nicegui import ui

    from rbs.ui.residents.schedule import (
        _resident_block_schedule_report,
        _resident_clinic_schedule_report,
    )

    instance = sample_instance()
    resident = instance.residents[0]
    before = set(ui.context.client.elements)
    _resident_block_schedule_report(
        instance,
        None,
        resident,
        show_completed=False,
        on_show_completed_change=lambda _event: None,
        editing=False,
        on_editing_change=lambda: None,
        on_schedule_save=lambda _instance, _resident_id, _preserve: None,
    )
    _resident_clinic_schedule_report(
        instance,
        {"value": None},
        resident,
        show_completed=False,
        on_show_completed_change=lambda _event: None,
        editing=False,
        on_editing_change=lambda: None,
        on_schedule_change=lambda _schedule, _resident_id, _refresh: None,
    )
    created = [
        element
        for element_id, element in ui.context.client.elements.items()
        if element_id not in before
    ]
    checkboxes = [
        element
        for element in created
        if element.__class__.__name__ == "Checkbox"
        and getattr(element, "_text", None) == "Show completed"
    ]
    assert len(checkboxes) == 2
    for checkbox in checkboxes:
        actions = checkbox.parent_slot.parent
        assert "ml-auto" in actions._classes
        edit = next(
            element
            for element in created
            if element.__class__.__name__ == "Button"
            and element._props.get("label") == "Edit schedule"
            and element.parent_slot.parent is actions
        )
        # Show completed comes first, then Edit schedule, in both reports.
        assert checkbox.id < edit.id


def test_block_dialog_rotation_select_clears_existing_text_for_typeahead() -> None:
    from nicegui import ui

    instance = sample_instance()
    resident = instance.residents[8]
    before = set(ui.context.client.elements)

    _open_resident_block_dialog(
        instance,
        None,
        resident,
        on_schedule_save=lambda *args: None,
        on_block_schedule_save=None,
        schedule_is_current=True,
    )
    rotation = next(
        element
        for element_id, element in ui.context.client.elements.items()
        if element_id not in before
        and element.__class__.__name__ == "Select"
        and element._props.get("label") == "Rotation"
    )
    # A real typeahead keeps filtering from a cleared box: the previous
    # selection must not linger as text that new keystrokes append to.
    assert rotation._props.get("use-input") is True
    assert rotation._props.get("hide-selected") is True
    assert rotation._props.get("fill-input") is True


def test_block_dialog_greys_out_mandatory_rotations_already_scheduled() -> None:
    from nicegui import ui

    from rbs.models.enums import RotationKind, SolverEngineName, SolverStatus
    from rbs.models.schedule import Assignment, Schedule, ScheduleMeta
    from rbs.ui.locks import ScheduleBlock

    instance = sample_instance()
    resident = instance.residents[8]
    schedule = Schedule(
        meta=ScheduleMeta(
            academic_year=instance.academic_year,
            engine=SolverEngineName.STUB,
            status=SolverStatus.FEASIBLE,
        ),
        assignments=[
            Assignment(
                resident_id=resident.id,
                rotation_id="derm",
                kind=RotationKind.STANDARD,
                start_week=1,
                end_week=4,
                weeks=[1, 2, 3, 4],
                block_start_week=1,
                block_duration_weeks=4,
            )
        ],
    )

    def open_rotation_select(**kwargs):
        before = set(ui.context.client.elements)
        _open_resident_block_dialog(
            instance,
            schedule,
            resident,
            on_schedule_save=lambda *args: None,
            on_block_schedule_save=None,
            schedule_is_current=True,
            **kwargs,
        )
        return next(
            element
            for element_id, element in ui.context.client.elements.items()
            if element_id not in before
            and element.__class__.__name__ == "Select"
            and element._props.get("label") == "Rotation"
        )

    rotation = open_rotation_select()
    options = {option["label"]: option for option in rotation._props["options"]}
    assert options["DERM · Derm · already scheduled"].get("disable") is True
    # Elective entries may repeat, so they always stay enabled.
    assert all(
        not option.get("disable") for label, option in options.items() if "(Elec" in label
    )

    # Editing the scheduled block itself keeps its own entry enabled.
    editing = open_rotation_select(
        initial=ScheduleBlock(
            resident_id=resident.id,
            rotation_id="derm",
            start_week=1,
            duration_weeks=4,
        ),
        replace_weeks=[1, 2, 3, 4],
    )
    assert editing.value == "derm"
    assert all(not option.get("disable") for option in editing._props["options"])


def test_block_dialog_greys_out_default_rotation_once_scheduled() -> None:
    from nicegui import ui
    from nicegui.events import ClickEventArguments

    instance = sample_instance()
    quinn = instance.residents_by_id["resident-005"]
    saved: list[tuple] = []
    legacy_saves: list[tuple] = []

    def open_add_dialog(current_instance, schedule):
        before = set(ui.context.client.elements)
        _open_resident_block_dialog(
            current_instance,
            schedule,
            quinn,
            on_schedule_save=lambda *args: legacy_saves.append(args),
            on_block_schedule_save=lambda *args: saved.append(args),
            schedule_is_current=True,
        )
        selects = {
            element._props.get("label"): element
            for element_id, element in ui.context.client.elements.items()
            if element_id not in before and element.__class__.__name__ == "Select"
        }
        save = next(
            element
            for element_id, element in ui.context.client.elements.items()
            if element_id not in before
            and element.__class__.__name__ == "Button"
            and element._props.get("label") == "Save block"
        )
        return selects, save

    # Behavioral Health sorts first, so a fresh dialog opens on it.
    selects, save = open_add_dialog(instance, None)
    assert selects["Rotation"].value == "behavioral_health"
    listener = next(
        listener for listener in save._event_listeners.values() if listener.type == "click"
    )
    listener.handler(ClickEventArguments(sender=save, client=save.client))

    # Adding the block takes the atomic schedule path: it is already on the
    # calendar with clinic left for Solve, rather than becoming a pending lock.
    assert legacy_saves == []
    assert len(saved) == 1
    scheduled, draft, resident_id = saved.pop()
    assert resident_id == quinn.id
    placed = draft.assignment_for(quinn.id, 1)
    assert placed is not None
    assert placed.rotation_id == "behavioral_health"
    assert placed.clinic_slots == []
    assert draft.is_working_draft

    # Scheduling it must grey it out afterwards instead of leaving the
    # default selection enabled.
    selects, _save = open_add_dialog(scheduled, draft)
    assert selects["Rotation"].value != "behavioral_health"
    options = {option["label"]: option for option in selects["Rotation"]._props["options"]}
    assert options["BH · Behavioral Health · already scheduled"].get("disable") is True


def test_block_dialog_treats_pending_blocks_as_scheduled() -> None:
    from nicegui import ui

    from rbs.ui.locks import replace_manual_block

    instance = sample_instance()
    resident = instance.residents[8]
    pending = replace_manual_block(
        instance,
        resident_id=resident.id,
        rotation_id="outpatient_gyn",
        start_week=11,
        duration_weeks=2,
    )
    before = set(ui.context.client.elements)
    _open_resident_block_dialog(
        pending,
        None,
        resident,
        on_schedule_save=lambda *args: None,
        on_block_schedule_save=None,
        schedule_is_current=False,
    )
    rotation = next(
        element
        for element_id, element in ui.context.client.elements.items()
        if element_id not in before
        and element.__class__.__name__ == "Select"
        and element._props.get("label") == "Rotation"
    )
    options = {option["label"]: option for option in rotation._props["options"]}
    assert options["GYN · Outpatient GYN · already scheduled"].get("disable") is True


def test_required_block_counts_follow_curriculum() -> None:
    instance = sample_instance()
    # PGY2 FMED requires two 4-week blocks plus one 2-week block.
    assert _resident_required_block_counts(
        instance, instance.residents_by_id["resident-009"]
    )["fmed"] == 3
    # PGY1 FMED requires two 4-week blocks.
    assert _resident_required_block_counts(
        instance, instance.residents_by_id["resident-001"]
    )["fmed"] == 2
    assert _resident_required_block_counts(
        instance, instance.residents_by_id["resident-009"]
    )["derm"] == 1


def test_scheduled_block_counts_deduplicate_schedule_and_locks() -> None:
    from rbs.models.enums import RotationKind, SolverEngineName, SolverStatus
    from rbs.models.schedule import Assignment, Schedule, ScheduleMeta
    from rbs.ui.locks import replace_manual_block

    instance = sample_instance()
    resident = instance.residents_by_id["resident-009"]
    pending = replace_manual_block(
        instance,
        resident_id=resident.id,
        rotation_id="fmed",
        start_week=1,
        duration_weeks=4,
    )
    assert _resident_scheduled_block_counts(pending, None, resident)["fmed"] == 1
    assert "fmed" not in _resident_exhausted_block_rotations(pending, None, resident)
    schedule = Schedule(
        meta=ScheduleMeta(
            academic_year=pending.academic_year,
            engine=SolverEngineName.STUB,
            status=SolverStatus.FEASIBLE,
        ),
        assignments=[
            Assignment(
                resident_id=resident.id,
                rotation_id="fmed",
                kind=RotationKind.FMED,
                start_week=1,
                end_week=4,
                weeks=[1, 2, 3, 4],
                block_start_week=1,
                block_duration_weeks=4,
            )
        ],
    )
    # A saved manual block lives in both the working schedule and the manual
    # locks; it must count once so the second of three FMED takes stays open.
    assert _resident_scheduled_block_counts(pending, schedule, resident)["fmed"] == 1
    assert "fmed" not in _resident_exhausted_block_rotations(pending, schedule, resident)


def test_block_dialog_allows_repeated_rotation_until_curriculum_filled() -> None:
    from nicegui import ui
    from nicegui.events import ClickEventArguments

    from rbs.models.enums import RotationKind, SolverEngineName, SolverStatus
    from rbs.models.schedule import Assignment, Schedule, ScheduleMeta

    instance = sample_instance()
    resident = instance.residents_by_id["resident-009"]

    def fmed_schedule(spans: list[tuple[int, int]]) -> Schedule:
        return Schedule(
            meta=ScheduleMeta(
                academic_year=instance.academic_year,
                engine=SolverEngineName.STUB,
                status=SolverStatus.FEASIBLE,
            ),
            assignments=[
                Assignment(
                    resident_id=resident.id,
                    rotation_id="fmed",
                    kind=RotationKind.FMED,
                    start_week=start,
                    end_week=end,
                    weeks=list(range(start, end + 1)),
                    block_start_week=start,
                    block_duration_weeks=end - start + 1,
                )
                for start, end in spans
            ],
        )

    def open_add_dialog(schedule):
        saved: list[tuple] = []
        legacy_saves: list[tuple] = []
        before = set(ui.context.client.elements)
        _open_resident_block_dialog(
            instance,
            schedule,
            resident,
            on_schedule_save=lambda *args: legacy_saves.append(args),
            on_block_schedule_save=lambda *args: saved.append(args),
            schedule_is_current=True,
        )
        selects = {
            element._props.get("label"): element
            for element_id, element in ui.context.client.elements.items()
            if element_id not in before and element.__class__.__name__ == "Select"
        }
        save = next(
            element
            for element_id, element in ui.context.client.elements.items()
            if element_id not in before
            and element.__class__.__name__ == "Button"
            and element._props.get("label") == "Save block"
        )
        return selects, save, saved, legacy_saves

    # Two of three required FMED blocks leave the rotation available.
    selects, _save, _saved, _legacy = open_add_dialog(fmed_schedule([(1, 4), (5, 8)]))
    options = {option["label"]: option for option in selects["Rotation"]._props["options"]}
    assert options["FMED · Family Med Education Service"].get("disable") is not True

    # All three required blocks grey the rotation out and reject a forced save.
    selects, save, saved, legacy_saves = open_add_dialog(
        fmed_schedule([(1, 4), (5, 8), (9, 10)])
    )
    options = {option["label"]: option for option in selects["Rotation"]._props["options"]}
    assert options["FMED · Family Med Education Service · already scheduled"].get(
        "disable"
    ) is True
    selects["Rotation"].value = "fmed"
    listener = next(
        listener for listener in save._event_listeners.values() if listener.type == "click"
    )
    listener.handler(ClickEventArguments(sender=save, client=save.client))
    assert saved == []
    assert legacy_saves == []


def test_block_dialog_disables_overlapping_weeks() -> None:
    from nicegui import ui
    from nicegui.events import ClickEventArguments

    from rbs.models.enums import RotationKind, SolverEngineName, SolverStatus
    from rbs.models.schedule import Assignment, Schedule, ScheduleMeta

    instance = sample_instance()
    resident = instance.residents[8]
    schedule = Schedule(
        meta=ScheduleMeta(
            academic_year=instance.academic_year,
            engine=SolverEngineName.STUB,
            status=SolverStatus.FEASIBLE,
        ),
        assignments=[
            Assignment(
                resident_id=resident.id,
                rotation_id="fmed",
                kind=RotationKind.FMED,
                start_week=7,
                end_week=10,
                weeks=[7, 8, 9, 10],
                block_start_week=7,
                block_duration_weeks=4,
            )
        ],
    )
    before = set(ui.context.client.elements)
    saved: list[tuple] = []
    legacy_saves: list[tuple] = []
    _open_resident_block_dialog(
        instance,
        schedule,
        resident,
        on_schedule_save=lambda *args: legacy_saves.append(args),
        on_block_schedule_save=lambda *args: saved.append(args),
        schedule_is_current=True,
    )
    selects = {
        element._props.get("label"): element
        for element_id, element in ui.context.client.elements.items()
        if element_id not in before and element.__class__.__name__ == "Select"
    }
    # Weeks 1-4 hold a manual pin and 7-10 hold the solved block.
    occupied = {1, 2, 3, 4, 7, 8, 9, 10}
    duration = int(selects["Block length"].value)
    weeks = selects["Weeks"]
    offered = list(weeks.options)
    assert offered
    entries = {entry["value"]: entry for entry in weeks._props["options"]}
    assert len(entries) == len(offered)
    for index, start in enumerate(offered):
        overlaps = bool(set(range(start, start + duration)) & occupied)
        assert bool(entries[index].get("disable")) is overlaps
        assert ("occupied" in entries[index]["label"]) is overlaps
    # The pre-selected week itself is free to pick.
    assert weeks.value is not None
    assert not entries[offered.index(weeks.value)].get("disable")

    # A stale or forced overlapping pick is rejected instead of saved.
    weeks.value = 7
    save = next(
        element
        for element_id, element in ui.context.client.elements.items()
        if element_id not in before
        and element.__class__.__name__ == "Button"
        and element._props.get("label") == "Save block"
    )
    listener = next(
        listener for listener in save._event_listeners.values() if listener.type == "click"
    )
    listener.handler(ClickEventArguments(sender=save, client=save.client))
    assert saved == []
    assert legacy_saves == []


def test_locked_hardcoded_block_must_be_unlocked_before_deletion() -> None:
    from nicegui import ui

    from rbs.models.enums import RotationKind, SolverEngineName, SolverStatus
    from rbs.models.schedule import Assignment, Schedule, ScheduleMeta
    from rbs.ui.locks import replace_manual_block

    instance = sample_instance()
    resident = instance.residents[8]
    instance = replace_manual_block(
        instance,
        resident_id=resident.id,
        rotation_id="fmed",
        start_week=1,
        duration_weeks=4,
    )
    schedule = Schedule(
        meta=ScheduleMeta(
            academic_year=instance.academic_year,
            engine=SolverEngineName.STUB,
            status=SolverStatus.FEASIBLE,
        ),
        assignments=[
            Assignment(
                resident_id=resident.id,
                rotation_id="fmed",
                kind=RotationKind.FMED,
                start_week=1,
                end_week=4,
                weeks=[1, 2, 3, 4],
                block_start_week=1,
                block_duration_weeks=4,
            )
        ],
    )
    before = set(ui.context.client.elements)
    _resident_view(
        instance,
        schedule,
        resident,
        on_edit=lambda: None,
        on_select=lambda _resident_id: None,
        on_schedule_save=lambda _instance, _resident_id, _preserve: None,
        block_schedule_editing=True,
        on_block_schedule_editing_change=lambda _editing: None,
    )
    created = [
        element
        for element_id, element in ui.context.client.elements.items()
        if element_id not in before
    ]
    button_labels = {
        element._props.get("label") for element in created if element.__class__.__name__ == "Button"
    }

    assert "Unlock" in button_labels
    assert "Delete" not in button_labels


def test_unlocked_populated_block_can_be_deleted_from_outdated_schedule() -> None:
    from nicegui import ui

    from rbs.models.enums import RotationKind, SolverEngineName, SolverStatus
    from rbs.models.schedule import Assignment, Schedule, ScheduleMeta

    instance = sample_instance()
    resident = instance.residents[2]
    schedule = Schedule(
        meta=ScheduleMeta(
            academic_year=instance.academic_year,
            engine=SolverEngineName.STUB,
            status=SolverStatus.FEASIBLE,
        ),
        assignments=[
            Assignment(
                resident_id=resident.id,
                rotation_id="fmed",
                kind=RotationKind.FMED,
                start_week=1,
                end_week=4,
                weeks=[1, 2, 3, 4],
                block_start_week=1,
                block_duration_weeks=4,
            )
        ],
    )
    before = set(ui.context.client.elements)
    _resident_view(
        instance,
        schedule,
        resident,
        on_edit=lambda: None,
        on_select=lambda _resident_id: None,
        on_schedule_save=lambda _instance, _resident_id, _preserve: None,
        on_schedule_change=lambda _schedule, _resident_id, _refresh: None,
        schedule_is_current=False,
        block_schedule_editing=True,
        on_block_schedule_editing_change=lambda _editing: None,
    )
    created = [
        element
        for element_id, element in ui.context.client.elements.items()
        if element_id not in before
    ]
    buttons = {
        element._props.get("label"): element
        for element in created
        if element.__class__.__name__ == "Button"
    }

    assert {"Lock", "Delete", "Edit", "Add block", "Return to view"} <= buttons.keys()
    assert not buttons["Delete"]._props.get("disable")
    assert "Unlock" not in buttons


def test_delete_all_unlocked_confirms_then_keeps_locked_blocks() -> None:
    from nicegui import ui

    from rbs.models.enums import RotationKind, SolverEngineName, SolverStatus
    from rbs.models.schedule import Assignment, Schedule, ScheduleMeta
    from rbs.ui.locks import replace_manual_block
    from rbs.ui.residents.schedule import _resident_block_schedule_manager

    instance = sample_instance()
    resident = instance.residents[0]
    locked = replace_manual_block(
        instance,
        resident_id=resident.id,
        rotation_id="icu",
        start_week=20,
        duration_weeks=4,
    )
    schedule = Schedule(
        meta=ScheduleMeta(
            academic_year=locked.academic_year,
            engine=SolverEngineName.STUB,
            status=SolverStatus.FEASIBLE,
        ),
        assignments=[
            Assignment(
                resident_id=resident.id,
                rotation_id="icu",
                kind=RotationKind.STANDARD,
                start_week=20,
                end_week=23,
                weeks=[20, 21, 22, 23],
                block_start_week=20,
                block_duration_weeks=4,
            ),
            Assignment(
                resident_id=resident.id,
                rotation_id="clinic",
                kind=RotationKind.CLINIC,
                start_week=24,
                end_week=27,
                weeks=[24, 25, 26, 27],
                block_start_week=24,
                block_duration_weeks=4,
            ),
        ],
    )
    before = set(ui.context.client.elements)
    saved: list[tuple] = []
    _resident_block_schedule_manager(
        locked,
        schedule,
        resident,
        on_schedule_save=lambda *args: None,
        on_block_schedule_save=None,
        on_schedule_change=lambda *args: saved.append(args),
        schedule_is_current=False,
    )

    def find_button(label: str):
        return next(
            element
            for element_id, element in ui.context.client.elements.items()
            if element_id not in before
            and element.__class__.__name__ == "Button"
            and element._props.get("label") == label
        )

    delete_all = find_button("Delete all unlocked")
    assert delete_all._props.get("disable") is not True
    # Opening the confirmation deletes nothing by itself.
    next(iter(delete_all._event_listeners.values())).handler(None)
    assert saved == []

    confirm = find_button("Delete all")
    next(iter(confirm._event_listeners.values())).handler(None)
    assert len(saved) == 1
    updated, resident_id, refresh = saved[0]
    assert resident_id == resident.id
    assert refresh is True
    assert [assignment.rotation_id for assignment in updated.assignments] == ["icu"]


def test_delete_all_unlocked_is_hidden_without_unlocked_blocks() -> None:
    from nicegui import ui

    from rbs.ui.residents.schedule import _resident_block_schedule_manager

    instance = sample_instance()
    resident = instance.residents[0]
    before = set(ui.context.client.elements)
    _resident_block_schedule_manager(
        instance,
        None,
        resident,
        on_schedule_save=lambda *args: None,
        on_block_schedule_save=None,
        on_schedule_change=lambda *args: None,
        schedule_is_current=False,
    )
    delete_all = [
        element
        for element_id, element in ui.context.client.elements.items()
        if element_id not in before
        and element.__class__.__name__ == "Button"
        and element._props.get("label") == "Delete all unlocked"
    ]
    assert delete_all == []


def test_inline_resident_schedule_is_a_chronological_report_for_one_resident() -> None:
    from nicegui import ui

    from rbs.models.enums import (
        RotationKind,
        Session,
        SolverEngineName,
        SolverStatus,
        Weekday,
    )
    from rbs.models.schedule import AssignedClinic, Assignment, Schedule, ScheduleMeta

    instance = sample_instance()
    avery, jordan = instance.residents[:2]
    tuesday_off = instance.calendar.first_week_start + timedelta(weeks=10, days=1)
    avery = avery.model_copy(update={"days_off": [tuesday_off]})
    residents = [avery if resident.id == avery.id else resident for resident in instance.residents]
    instance = instance.model_copy(update={"residents": residents})
    schedule = Schedule(
        meta=ScheduleMeta(
            academic_year=instance.academic_year,
            engine=SolverEngineName.STUB,
            status=SolverStatus.FEASIBLE,
        ),
        assignments=[
            Assignment(
                resident_id=avery.id,
                rotation_id="clinic",
                start_week=11,
                end_week=14,
                weeks=[11, 12, 13, 14],
                clinic_slots=[
                    AssignedClinic(
                        weekday=Weekday.WEDNESDAY,
                        session=Session.MORNING,
                        site=instance.clinic_policy.site_ids[0],
                        week=11,
                    )
                ],
            ),
            Assignment(
                resident_id=avery.id,
                rotation_id="fmed",
                kind=RotationKind.FMED,
                start_week=1,
                end_week=1,
                weeks=[1],
                clinic_slots=[
                    AssignedClinic(
                        weekday=Weekday.MONDAY,
                        session=Session.MORNING,
                        site=instance.clinic_policy.site_ids[0],
                        week=1,
                    ),
                    AssignedClinic(
                        weekday=Weekday.TUESDAY,
                        session=Session.AFTERNOON,
                        admin=True,
                        week=1,
                    ),
                ],
            ),
            Assignment(
                resident_id=jordan.id,
                rotation_id="clinic",
                start_week=1,
                end_week=1,
                weeks=[1],
                clinic_slots=[
                    AssignedClinic(
                        weekday=Weekday.FRIDAY,
                        session=Session.MORNING,
                        site=instance.clinic_policy.primary_site_id,
                        week=1,
                    )
                ],
            ),
        ],
    )
    rows = resident_schedule_report_rows(instance, schedule, avery.id)

    assert [row["weeks"] for row in rows] == ["1", "11", "12–13", "14"]
    assert rows[1]["period"] == "Week 11 (Sep 7–13, 2026)"
    assert rows[1]["rotation"].startswith("CLINIC · Clinic")
    assert "Day off: Sep 8, 2026" in rows[1]["rotation"]
    assert rows[2]["kind"] == "vacation"
    assert rows[2]["rotation"] == "Vacation"
    assert rows[2]["period"] == "Weeks 12–13 (Sep 14–27, 2026)"
    assert rows[3]["rotation"].startswith("CLINIC · Clinic (Cont.)")
    assert all("locked" not in row for row in rows)
    assert all(jordan.name not in str(row) for row in rows)
    visible_rows = resident_schedule_report_rows(
        instance,
        schedule,
        avery.id,
        show_completed=False,
        today=date(2026, 8, 23),
    )
    assert [row["weeks"] for row in visible_rows] == ["11", "12–13", "14"]
    clinic_rows = resident_clinic_schedule_report_rows(instance, schedule, avery.id)
    assert [row["week"] for row in clinic_rows] == [str(week) for week in range(1, 53)]
    clinic_by_week = {row["week"]: row for row in clinic_rows}
    assert clinic_by_week["1"]["dates"] == "Jun 29–Jul 5, 2026"
    assert clinic_by_week["1"]["rotation"] == "FMED · Family Med Education Service"
    assert clinic_by_week["1"]["monday_date"] == "Jun 29"
    assert clinic_by_week["1"]["monday_morning"] == "Maple"
    assert clinic_by_week["1"]["monday_morning_kind"] == "site"
    assert clinic_by_week["1"]["tuesday_afternoon"] == "Admin"
    assert clinic_by_week["1"]["tuesday_afternoon_kind"] == "admin"
    assert clinic_by_week["1"]["sessions"] == "Mon AM · Maple\nTue PM · Admin"
    assert clinic_by_week["2"]["sessions"] == ""
    assert clinic_by_week["2"]["rotation"] == "—"
    assert clinic_by_week["11"]["wednesday_morning"] == "Maple"
    visible_clinic_rows = resident_clinic_schedule_report_rows(
        instance,
        schedule,
        avery.id,
        show_completed=False,
        today=date(2026, 8, 23),
    )
    assert [row["week"] for row in visible_clinic_rows] == [str(week) for week in range(8, 53)]

    before = set(ui.context.client.elements)

    _resident_schedule_workspace(
        instance,
        schedule,
        avery,
        today=date(2026, 8, 23),
    )
    _open_schedule_section(before, "resident_clinic_schedule")

    created = [
        element
        for element_id, element in ui.context.client.elements.items()
        if element_id not in before
    ]
    labels = {getattr(element, "_text", None) for element in created}
    tab_labels = {
        element._props.get("label") for element in created if element.__class__.__name__ == "Tab"
    }
    block_timelines = [
        element
        for element in created
        if "rbs-resident-block-timeline" in getattr(element, "_classes", [])
    ]
    block_lanes = [
        element
        for element in created
        if "rbs-resident-block-lane" in getattr(element, "_classes", [])
    ]
    block_bands = [
        element
        for element in created
        if "rbs-resident-block-band" in getattr(element, "_classes", [])
    ]
    assert len(block_timelines) == 1
    assert block_timelines[0]._props["role"] == "list"
    assert len(block_lanes) == len(visible_rows)
    assert len(block_bands) == len(visible_rows)
    assert sum("is-vacation" in band._classes for band in block_bands) == 1
    assert "Week 11" in labels
    assert "Sep 7–13, 2026" in labels
    assert "Weeks 12–13" in labels
    assert "Sep 14–27, 2026" in labels
    assert "Vacation" in labels
    assert "Clinic (Cont.)" in labels
    assert not any(
        "rbs-resident-rotation-code" in getattr(element, "_classes", []) for element in created
    )
    clinic_weeks = [
        element
        for element in created
        if "rbs-resident-clinic-week" in getattr(element, "_classes", [])
    ]
    clinic_grids = [
        element
        for element in created
        if "rbs-resident-clinic-week-grid" in getattr(element, "_classes", [])
    ]
    assert len(clinic_weeks) == 45
    assert len(clinic_grids) == 45
    assert not any(
        element.__class__.__name__ == "Table"
        and "rbs-resident-block-report" in getattr(element, "_classes", [])
        for element in created
    )
    assert "Chronological block report" not in labels
    assert not any(
        isinstance(label, str) and label.endswith("schedule entries") for label in labels
    )
    assert not any(
        isinstance(label, str) and "alongside each assignment" in label for label in labels
    )
    assert "Weekly clinic report" not in labels
    assert not any(isinstance(label, str) and label.endswith("clinic weeks") for label in labels)
    assert "Week 8" in labels
    assert "Week 11" in labels
    assert "Maple" in labels
    assert (
        "Every week in the selected range is listed. Weeks without assigned clinic "
        "dates remain blank; vacation weeks and individual days off are also blank, "
        "and Special events replace clinic in their scheduled half-days." in labels
    )
    assert tab_labels == {
        "Block Schedule",
        "Clinic Schedule",
        "Elective preferences",
    }
    assert not any(element.__class__.__name__ == "Dialog" for element in created)
    buttons = {
        element._props.get("label") for element in created if element.__class__.__name__ == "Button"
    }
    assert "Close" not in buttons
    show_completed = [
        element
        for element in created
        if element.__class__.__name__ == "Checkbox"
        and getattr(element, "_text", None) == "Show completed"
    ]
    assert len(show_completed) == 2
    assert all(checkbox._props["model-value"] is False for checkbox in show_completed)


def test_resident_report_combines_adjacent_vacation_across_rotation_boundaries() -> None:
    from rbs.models.enums import RotationKind, SolverEngineName, SolverStatus
    from rbs.models.schedule import Assignment, Schedule, ScheduleMeta

    instance = sample_instance()
    resident = instance.residents[0].model_copy(update={"vacation_weeks": [2, 3]})
    instance = instance.model_copy(
        update={
            "residents": [
                resident if item.id == resident.id else item for item in instance.residents
            ]
        }
    )
    schedule = Schedule(
        meta=ScheduleMeta(
            academic_year=instance.academic_year,
            engine=SolverEngineName.STUB,
            status=SolverStatus.FEASIBLE,
        ),
        assignments=[
            Assignment(
                resident_id=resident.id,
                rotation_id="fmed",
                kind=RotationKind.FMED,
                start_week=1,
                end_week=2,
                weeks=[1, 2],
            ),
            Assignment(
                resident_id=resident.id,
                rotation_id="clinic",
                start_week=3,
                end_week=4,
                weeks=[3, 4],
            ),
        ],
    )

    rows = resident_schedule_report_rows(instance, schedule, resident.id)

    assert [(row["weeks"], row["kind"]) for row in rows] == [
        ("1", "rotation"),
        ("2–3", "vacation"),
        ("4", "rotation"),
    ]
    assert rows[1]["period"] == "Weeks 2–3 (Jul 6–19, 2026)"
    assert rows[2]["rotation"] == "CLINIC · Clinic"
    assert rows[2]["continuation"] == "false"


def test_resident_clinic_blocks_can_be_locked_and_moved_within_the_week() -> None:
    from rbs.models.enums import RotationKind, Session, SolverEngineName, SolverStatus, Weekday
    from rbs.models.schedule import AssignedClinic, Assignment, Schedule, ScheduleMeta

    instance = sample_instance()
    resident = instance.residents[0]
    schedule = Schedule(
        meta=ScheduleMeta(
            academic_year=instance.academic_year,
            engine=SolverEngineName.STUB,
            status=SolverStatus.UNKNOWN,
            solver_status=SolverStatus.UNKNOWN,
        ),
        assignments=[
            Assignment(
                resident_id=resident.id,
                rotation_id="fmed",
                kind=RotationKind.FMED,
                start_week=1,
                end_week=1,
                weeks=[1],
                clinic_slots=[
                    AssignedClinic(
                        weekday=Weekday.MONDAY,
                        session=Session.AFTERNOON,
                        site=instance.clinic_policy.primary_site_id,
                        week=1,
                    )
                ],
            )
        ],
    )

    locked = set_resident_clinic_slot_locked(
        instance,
        schedule,
        resident_id=resident.id,
        week=1,
        weekday=Weekday.MONDAY,
        session=Session.AFTERNOON,
        locked=True,
    )

    assert resident_clinic_slot_locked(
        locked,
        resident.id,
        1,
        Weekday.MONDAY,
        Session.AFTERNOON,
    )
    with pytest.raises(ValueError, match="locked"):
        move_resident_clinic_slot(
            instance,
            locked,
            resident_id=resident.id,
            source_week=1,
            source_weekday=Weekday.MONDAY,
            source_session=Session.AFTERNOON,
            target_week=1,
            target_weekday=Weekday.TUESDAY,
            target_session=Session.AFTERNOON,
        )

    moved = move_resident_clinic_slot(
        instance,
        schedule,
        resident_id=resident.id,
        source_week=1,
        source_weekday=Weekday.MONDAY,
        source_session=Session.AFTERNOON,
        target_week=1,
        target_weekday=Weekday.TUESDAY,
        target_session=Session.AFTERNOON,
    )

    assert [
        (slot.week, slot.weekday, slot.session, slot.site)
        for slot in moved.assignments[0].clinic_slots
    ] == [
        (
            1,
            Weekday.TUESDAY,
            Session.AFTERNOON,
            instance.clinic_policy.primary_site_id,
        )
    ]


def test_automatic_locking_covers_past_clinic_sessions_but_allows_manual_unlock() -> None:
    from rbs.clinic_locks import locked_clinic_states
    from rbs.models.enums import RotationKind, Session, SolverEngineName, SolverStatus, Weekday
    from rbs.models.schedule import AssignedClinic, Assignment, Schedule, ScheduleMeta

    instance = sample_instance().revised(lock_through_today=True)
    resident = instance.residents[0]
    today = instance.calendar.first_week_start
    schedule = Schedule(
        meta=ScheduleMeta(
            academic_year=instance.academic_year,
            engine=SolverEngineName.STUB,
            status=SolverStatus.UNKNOWN,
            solver_status=SolverStatus.UNKNOWN,
        ),
        assignments=[
            Assignment(
                resident_id=resident.id,
                rotation_id="fmed",
                kind=RotationKind.FMED,
                start_week=1,
                end_week=1,
                weeks=[1],
                clinic_slots=[
                    AssignedClinic(
                        weekday=Weekday.MONDAY,
                        session=Session.AFTERNOON,
                        site=instance.clinic_policy.primary_site_id,
                        week=1,
                    )
                ],
            )
        ],
    )

    assert resident_clinic_slot_locked(
        schedule,
        resident.id,
        1,
        Weekday.MONDAY,
        Session.AFTERNOON,
        instance=instance,
        today=today,
    )
    assert locked_clinic_states(instance, schedule, today=today) == {
        (resident.id, 1, Weekday.MONDAY, Session.AFTERNOON): True
    }
    with pytest.raises(ValueError, match="Unlock it before moving"):
        move_resident_clinic_slot(
            instance,
            schedule,
            resident_id=resident.id,
            source_week=1,
            source_weekday=Weekday.MONDAY,
            source_session=Session.AFTERNOON,
            target_week=1,
            target_weekday=Weekday.TUESDAY,
            target_session=Session.AFTERNOON,
            today=today,
        )

    unlocked = set_resident_clinic_slot_locked(
        instance,
        schedule,
        resident_id=resident.id,
        week=1,
        weekday=Weekday.MONDAY,
        session=Session.AFTERNOON,
        locked=False,
        today=today,
    )
    unlocked_slot = resident_clinic_slot(
        instance,
        unlocked,
        resident.id,
        1,
        Weekday.MONDAY,
        Session.AFTERNOON,
    )
    assert unlocked_slot.automatic_lock_exempt
    assert not resident_clinic_slot_locked(
        unlocked,
        resident.id,
        1,
        Weekday.MONDAY,
        Session.AFTERNOON,
        instance=instance,
        today=today,
    )
    assert locked_clinic_states(instance, unlocked, today=today) == {}

    moved = move_resident_clinic_slot(
        instance,
        unlocked,
        resident_id=resident.id,
        source_week=1,
        source_weekday=Weekday.MONDAY,
        source_session=Session.AFTERNOON,
        target_week=1,
        target_weekday=Weekday.TUESDAY,
        target_session=Session.AFTERNOON,
        today=today,
    )
    moved_slot = resident_clinic_slot(
        instance,
        moved,
        resident.id,
        1,
        Weekday.TUESDAY,
        Session.AFTERNOON,
    )
    assert moved_slot.automatic_lock_exempt


def test_resident_clinic_drop_swaps_occupied_blocks_and_identical_blocks_are_a_noop() -> None:
    from rbs.models.enums import RotationKind, Session, SolverEngineName, SolverStatus, Weekday
    from rbs.models.schedule import AssignedClinic, Assignment, Schedule, ScheduleMeta

    instance = sample_instance()
    resident = instance.residents[0]

    def schedule_with(second_site: str, *, second_locked: bool = False) -> Schedule:
        return Schedule(
            meta=ScheduleMeta(
                academic_year=instance.academic_year,
                engine=SolverEngineName.STUB,
                status=SolverStatus.UNKNOWN,
                solver_status=SolverStatus.UNKNOWN,
            ),
            assignments=[
                Assignment(
                    resident_id=resident.id,
                    rotation_id="fmed",
                    kind=RotationKind.FMED,
                    start_week=1,
                    end_week=1,
                    weeks=[1],
                    clinic_slots=[
                        AssignedClinic(
                            weekday=Weekday.TUESDAY,
                            session=Session.AFTERNOON,
                            site="cedar",
                            week=1,
                        ),
                        AssignedClinic(
                            weekday=Weekday.THURSDAY,
                            session=Session.AFTERNOON,
                            site=second_site,
                            locked=second_locked,
                            week=1,
                        ),
                    ],
                )
            ],
        )

    schedule = schedule_with("maple")
    swapped = move_resident_clinic_slot(
        instance,
        schedule,
        resident_id=resident.id,
        source_week=1,
        source_weekday=Weekday.TUESDAY,
        source_session=Session.AFTERNOON,
        target_week=1,
        target_weekday=Weekday.THURSDAY,
        target_session=Session.AFTERNOON,
    )
    sites_by_day = {slot.weekday: slot.site for slot in swapped.assignments[0].clinic_slots}
    assert sites_by_day == {
        Weekday.TUESDAY: "maple",
        Weekday.THURSDAY: "cedar",
    }

    identical = schedule_with("cedar")
    assert (
        move_resident_clinic_slot(
            instance,
            identical,
            resident_id=resident.id,
            source_week=1,
            source_weekday=Weekday.TUESDAY,
            source_session=Session.AFTERNOON,
            target_week=1,
            target_weekday=Weekday.THURSDAY,
            target_session=Session.AFTERNOON,
        )
        is identical
    )

    with pytest.raises(ValueError, match="destination block is locked"):
        move_resident_clinic_slot(
            instance,
            schedule_with("maple", second_locked=True),
            resident_id=resident.id,
            source_week=1,
            source_weekday=Weekday.TUESDAY,
            source_session=Session.AFTERNOON,
            target_week=1,
            target_weekday=Weekday.THURSDAY,
            target_session=Session.AFTERNOON,
        )


def test_resident_clinic_conflicts_explain_fixed_academic_and_rotation_rules() -> None:
    from rbs.models.enums import RotationKind, Session, SolverEngineName, SolverStatus, Weekday
    from rbs.models.schedule import AssignedClinic, Assignment, Schedule, ScheduleMeta

    instance = sample_instance()
    resident = instance.residents[0]
    source = AssignedClinic(
        weekday=Weekday.MONDAY,
        session=Session.AFTERNOON,
        site=instance.clinic_policy.primary_site_id,
        week=1,
    )
    schedule = Schedule(
        meta=ScheduleMeta(
            academic_year=instance.academic_year,
            engine=SolverEngineName.STUB,
            status=SolverStatus.UNKNOWN,
            solver_status=SolverStatus.UNKNOWN,
        ),
        assignments=[
            Assignment(
                resident_id=resident.id,
                rotation_id="fmed",
                kind=RotationKind.FMED,
                start_week=1,
                end_week=1,
                weeks=[1],
                clinic_slots=[source],
            )
        ],
    )

    academic = resident_clinic_target_conflicts(
        instance,
        schedule,
        resident_id=resident.id,
        week=1,
        weekday=Weekday.WEDNESDAY,
        session=Session.AFTERNOON,
        source_slot=source,
    )
    disallowed = resident_clinic_target_conflicts(
        instance,
        schedule,
        resident_id=resident.id,
        week=1,
        weekday=Weekday.MONDAY,
        session=Session.MORNING,
        source_slot=source,
    )

    assert any("Academic Half Day is fixed" in reason for reason in academic)
    assert any("clinic rules do not allow Monday AM" in reason for reason in disallowed)


def test_resident_clinic_conflicts_apply_overall_and_pgy_inpatient_limits() -> None:
    from rbs.models.enums import RotationKind, Session, SolverEngineName, SolverStatus, Weekday
    from rbs.models.instance import SchedulerInput
    from rbs.models.schedule import AssignedClinic, Assignment, Schedule, ScheduleMeta
    from rbs.solver.validation import validate_schedule

    raw = sample_instance().model_dump(mode="json")
    fmed = next(rotation for rotation in raw["rotations"] if rotation["id"] == "fmed")
    fmed["clinic"]["max_concurrent"] = 2
    fmed["clinic"]["max_concurrent_by_pgy"] = {"1": 1}
    instance = SchedulerInput.model_validate(raw)
    pgy1_a, pgy1_b = instance.residents[:2]
    pgy2 = next(resident for resident in instance.residents if resident.pgy == 2)
    target = (Weekday.TUESDAY, Session.AFTERNOON)

    def slot(weekday, session):
        return AssignedClinic(
            weekday=weekday,
            session=session,
            site=instance.clinic_policy.primary_site_id,
            week=1,
        )

    assignments = [
        Assignment(
            resident_id=resident.id,
            rotation_id="fmed",
            kind=RotationKind.FMED,
            start_week=1,
            end_week=1,
            weeks=[1],
            clinic_slots=[
                slot(
                    target[0] if resident.pgy == 1 else Weekday.MONDAY,
                    target[1],
                )
            ],
        )
        for resident in (pgy1_a, pgy1_b, pgy2)
    ]
    schedule = Schedule(
        meta=ScheduleMeta(
            academic_year=instance.academic_year,
            engine=SolverEngineName.STUB,
            status=SolverStatus.UNKNOWN,
            solver_status=SolverStatus.UNKNOWN,
        ),
        assignments=assignments,
    )

    pgy_reasons = resident_clinic_target_conflicts(
        instance,
        schedule,
        resident_id=pgy1_b.id,
        week=1,
        weekday=target[0],
        session=target[1],
        source_slot=assignments[1].clinic_slots[0],
    )
    overall_reasons = resident_clinic_target_conflicts(
        instance,
        schedule,
        resident_id=pgy2.id,
        week=1,
        weekday=target[0],
        session=target[1],
        source_slot=assignments[2].clinic_slots[0],
    )

    assert any("at most 1 PGY1 resident" in reason for reason in pgy_reasons)
    assert not any("at most 2 residents" in reason for reason in pgy_reasons)
    assert any("at most 2 residents" in reason for reason in overall_reasons)
    assert any(
        "FMED PGY1 clinic concurrency exceeded" in error
        for error in validate_schedule(instance, schedule).errors
    )

    assignments[2] = assignments[2].model_copy(
        update={
            "clinic_slots": [slot(target[0], target[1])],
        }
    )
    overfull = schedule.model_copy(update={"assignments": assignments})
    assert any(
        "FMED clinic concurrency exceeded" in error
        for error in validate_schedule(instance, overfull).errors
    )


def test_prohibited_clinic_drop_is_persisted_as_a_manual_override() -> None:
    from rbs.models.enums import RotationKind, Session, SolverEngineName, SolverStatus, Weekday
    from rbs.models.schedule import AssignedClinic, Assignment, Schedule, ScheduleMeta
    from rbs.solver.validation import validate_schedule

    instance = sample_instance()
    resident = instance.residents[0]
    schedule = Schedule(
        meta=ScheduleMeta(
            academic_year=instance.academic_year,
            engine=SolverEngineName.STUB,
            status=SolverStatus.UNKNOWN,
            solver_status=SolverStatus.UNKNOWN,
        ),
        assignments=[
            Assignment(
                resident_id=resident.id,
                rotation_id="fmed",
                kind=RotationKind.FMED,
                start_week=1,
                end_week=1,
                weeks=[1],
                clinic_slots=[
                    AssignedClinic(
                        weekday=Weekday.MONDAY,
                        session=Session.AFTERNOON,
                        site=instance.clinic_policy.primary_site_id,
                        week=1,
                    )
                ],
            )
        ],
    )

    moved = move_resident_clinic_slot(
        instance,
        schedule,
        resident_id=resident.id,
        source_week=1,
        source_weekday=Weekday.MONDAY,
        source_session=Session.AFTERNOON,
        target_week=1,
        target_weekday=Weekday.MONDAY,
        target_session=Session.MORNING,
    )
    override = resident_clinic_slot(
        instance,
        moved,
        resident.id,
        1,
        Weekday.MONDAY,
        Session.MORNING,
    )

    assert override.manual_override is True
    assert any(
        "clinic rules do not allow Monday AM" in reason
        for reason in resident_clinic_target_conflicts(
            instance,
            moved,
            resident_id=resident.id,
            week=1,
            weekday=Weekday.MONDAY,
            session=Session.MORNING,
            source_slot=override,
        )
    )
    locked = set_resident_clinic_slot_locked(
        instance,
        moved,
        resident_id=resident.id,
        week=1,
        weekday=Weekday.MONDAY,
        session=Session.MORNING,
        locked=True,
    )
    assert validate_schedule(instance, locked).valid

    with pytest.raises(ValueError, match="Academic Half Day is fixed"):
        move_resident_clinic_slot(
            instance,
            moved,
            resident_id=resident.id,
            source_week=1,
            source_weekday=Weekday.MONDAY,
            source_session=Session.MORNING,
            target_week=1,
            target_weekday=Weekday.WEDNESDAY,
            target_session=Session.AFTERNOON,
        )


def test_manual_clinic_add_remove_and_site_change_track_the_weekly_delta() -> None:
    from rbs.models.enums import RotationKind, Session, SolverEngineName, SolverStatus, Weekday
    from rbs.models.schedule import AssignedClinic, Assignment, Schedule, ScheduleMeta
    from rbs.solver.validation import validate_schedule

    instance = sample_instance()
    resident = instance.residents[0]
    schedule = Schedule(
        meta=ScheduleMeta(
            academic_year=instance.academic_year,
            engine=SolverEngineName.STUB,
            status=SolverStatus.UNKNOWN,
            solver_status=SolverStatus.UNKNOWN,
        ),
        assignments=[
            Assignment(
                resident_id=resident.id,
                rotation_id="fmed",
                kind=RotationKind.FMED,
                start_week=1,
                end_week=1,
                weeks=[1],
                clinic_slots=[
                    AssignedClinic(
                        weekday=Weekday.TUESDAY,
                        session=Session.AFTERNOON,
                        site="cedar",
                        allowed_sites=["cedar"],
                        week=1,
                    )
                ],
            )
        ],
    )

    available = resident_clinic_available_site_ids(
        instance,
        schedule,
        resident_id=resident.id,
        week=1,
        weekday=Weekday.THURSDAY,
        session=Session.MORNING,
    )
    assert {"maple", "cedar"} <= set(available)

    added = add_resident_clinic_slot(
        instance,
        schedule,
        resident_id=resident.id,
        week=1,
        weekday=Weekday.THURSDAY,
        session=Session.MORNING,
        site_id="maple",
    )
    extra = resident_clinic_slot(
        instance,
        added,
        resident.id,
        1,
        Weekday.THURSDAY,
        Session.MORNING,
    )
    assert extra.manual_override is True
    assert extra.manual_override_added is True
    assert resident_clinic_week_override_delta(instance, added, resident.id, 1) == 1
    assert validate_schedule(instance, added).valid
    reloaded = Schedule.model_validate_json(added.model_dump_json())
    assert reloaded.assignments[0].manual_clinic_baselines == {1: 1}
    assert any(
        slot.manual_override and slot.manual_override_added
        for slot in reloaded.assignments[0].clinic_slots
    )

    changed = change_resident_clinic_slot_site(
        instance,
        schedule,
        resident_id=resident.id,
        week=1,
        weekday=Weekday.TUESDAY,
        session=Session.AFTERNOON,
        site_id="maple",
    )
    changed_slot = resident_clinic_slot(
        instance,
        changed,
        resident.id,
        1,
        Weekday.TUESDAY,
        Session.AFTERNOON,
    )
    assert changed_slot.site == "maple"
    assert changed_slot.manual_override is True
    assert changed_slot.manual_override_original_site == "cedar"
    assert validate_schedule(instance, changed).valid

    reset = change_resident_clinic_slot_site(
        instance,
        changed,
        resident_id=resident.id,
        week=1,
        weekday=Weekday.TUESDAY,
        session=Session.AFTERNOON,
        site_id="cedar",
    )
    reset_slot = resident_clinic_slot(
        instance,
        reset,
        resident.id,
        1,
        Weekday.TUESDAY,
        Session.AFTERNOON,
    )
    assert reset_slot.site == "cedar"
    assert reset_slot.manual_override_original_site is None
    assert reset_slot.manual_override is False
    assert validate_schedule(instance, reset).valid

    locked = set_resident_clinic_slot_locked(
        instance,
        schedule,
        resident_id=resident.id,
        week=1,
        weekday=Weekday.TUESDAY,
        session=Session.AFTERNOON,
        locked=True,
    )
    with pytest.raises(ValueError, match="Unlock it before deleting"):
        remove_resident_clinic_slot(
            instance,
            locked,
            resident_id=resident.id,
            week=1,
            weekday=Weekday.TUESDAY,
            session=Session.AFTERNOON,
        )
    with pytest.raises(ValueError, match="Unlock it before changing its site"):
        change_resident_clinic_slot_site(
            instance,
            locked,
            resident_id=resident.id,
            week=1,
            weekday=Weekday.TUESDAY,
            session=Session.AFTERNOON,
            site_id="maple",
        )

    removed = remove_resident_clinic_slot(
        instance,
        schedule,
        resident_id=resident.id,
        week=1,
        weekday=Weekday.TUESDAY,
        session=Session.AFTERNOON,
    )
    assert resident_clinic_week_override_delta(instance, removed, resident.id, 1) == -1
    removed_rows = resident_clinic_schedule_report_rows(
        instance,
        removed,
        resident.id,
    )
    assert [row["week"] for row in removed_rows] == [str(week) for week in range(1, 53)]
    assert removed_rows[0]["sessions"] == ""
    assert validate_schedule(instance, removed).valid


def test_manual_clinic_edits_still_require_preceptor_availability() -> None:
    from rbs.models.enums import RotationKind, Session, SolverEngineName, SolverStatus, Weekday
    from rbs.models.schedule import AssignedClinic, Assignment, Schedule, ScheduleMeta

    instance = sample_instance()
    resident = instance.residents[0]
    schedule = Schedule(
        meta=ScheduleMeta(
            academic_year=instance.academic_year,
            engine=SolverEngineName.STUB,
            status=SolverStatus.UNKNOWN,
            solver_status=SolverStatus.UNKNOWN,
        ),
        assignments=[
            Assignment(
                resident_id=resident.id,
                rotation_id="fmed",
                kind=RotationKind.FMED,
                start_week=1,
                end_week=1,
                weeks=[1],
                clinic_slots=[
                    AssignedClinic(
                        weekday=Weekday.TUESDAY,
                        session=Session.AFTERNOON,
                        site="maple",
                        week=1,
                    )
                ],
            )
        ],
    )

    assert "maple" not in resident_clinic_available_site_ids(
        instance,
        schedule,
        resident_id=resident.id,
        week=1,
        weekday=Weekday.MONDAY,
        session=Session.MORNING,
    )
    with pytest.raises(ValueError, match="no attending coverage"):
        move_resident_clinic_slot(
            instance,
            schedule,
            resident_id=resident.id,
            source_week=1,
            source_weekday=Weekday.TUESDAY,
            source_session=Session.AFTERNOON,
            target_week=1,
            target_weekday=Weekday.MONDAY,
            target_session=Session.MORNING,
        )
    with pytest.raises(ValueError, match="Academic Half Day is fixed"):
        add_resident_clinic_slot(
            instance,
            schedule,
            resident_id=resident.id,
            week=1,
            weekday=Weekday.WEDNESDAY,
            session=Session.AFTERNOON,
            site_id="cedar",
        )


def test_outdated_resident_clinic_edit_mode_renders_all_edit_controls(
    monkeypatch,
) -> None:
    from nicegui import ui

    from rbs.models.enums import RotationKind, Session, SolverEngineName, SolverStatus, Weekday
    from rbs.models.schedule import AssignedClinic, Assignment, Schedule, ScheduleMeta
    from rbs.ui.residents import ops as resident_ops
    from rbs.ui.residents import schedule as resident_schedule

    instance = sample_instance()
    resident = instance.residents[0]
    schedule = Schedule(
        meta=ScheduleMeta(
            academic_year=instance.academic_year,
            engine=SolverEngineName.STUB,
            status=SolverStatus.UNKNOWN,
            solver_status=SolverStatus.UNKNOWN,
        ),
        assignments=[
            Assignment(
                resident_id=resident.id,
                rotation_id="fmed",
                kind=RotationKind.FMED,
                start_week=1,
                end_week=1,
                weeks=[1],
                clinic_slots=[
                    AssignedClinic(
                        weekday=Weekday.MONDAY,
                        session=Session.AFTERNOON,
                        site=instance.clinic_policy.primary_site_id,
                        week=1,
                    ),
                    AssignedClinic(
                        weekday=Weekday.TUESDAY,
                        session=Session.AFTERNOON,
                        site="maple",
                        locked=True,
                        week=1,
                    ),
                ],
            )
        ],
    )
    before = set(ui.context.client.elements)
    occupancy_calls = {"report": 0, "fallback": 0}
    real_occupancy = resident_schedule.occupancy

    def report_occupancy(*args, **kwargs):
        occupancy_calls["report"] += 1
        return real_occupancy(*args, **kwargs)

    def fallback_occupancy(*args, **kwargs):
        occupancy_calls["fallback"] += 1
        return real_occupancy(*args, **kwargs)

    monkeypatch.setattr(resident_schedule, "occupancy", report_occupancy)
    monkeypatch.setattr(resident_ops, "occupancy", fallback_occupancy)

    _resident_schedule_workspace(
        instance,
        schedule,
        resident,
        today=instance.calendar.first_week_start,
        on_schedule_change=lambda _schedule, _resident_id, _refresh: None,
        schedule_is_current=False,
        schedule_editing=True,
        on_schedule_editing_change=lambda _editing: None,
    )

    created = [
        element
        for element_id, element in ui.context.client.elements.items()
        if element_id not in before
    ]
    events = [
        element
        for element in created
        if "rbs-resident-clinic-event" in getattr(element, "_classes", [])
        and "academic" not in getattr(element, "_classes", [])
    ]
    events_by_day = {element._props.get("data-weekday"): element for element in events}
    buttons = {
        element._props.get("aria-label"): element
        for element in created
        if element.__class__.__name__ == "Button"
    }
    labels = {getattr(element, "_text", None) for element in created}
    schedule_panels = next(
        element for element in created if element.__class__.__name__ == "TabPanels"
    )
    academic_event = next(
        element
        for element in created
        if "rbs-resident-clinic-event" in getattr(element, "_classes", [])
        and "academic" in getattr(element, "_classes", [])
    )
    academic_cell = academic_event.parent_slot.parent

    assert events_by_day["monday"]._props["draggable"] == "true"
    assert events_by_day["tuesday"]._props["draggable"] == "false"
    assert "Lock clinic block" in buttons
    assert "Unlock clinic block" in buttons
    assert "Return to view" in {
        element._props.get("label") for element in created if element.__class__.__name__ == "Button"
    }
    assert "Academic Half Day" in labels
    assert schedule_panels._props["model-value"] == "resident_clinic_schedule"
    assert any(
        "rbs-resident-clinic-conflict-icon" in getattr(element, "_classes", [])
        for element in created
    )
    assert any(
        "academic" in getattr(element, "_classes", [])
        and "is-locked" in getattr(element, "_classes", [])
        for element in created
    )
    assert not any(
        "rbs-resident-clinic-conflict-icon" in getattr(element, "_classes", [])
        and element.parent_slot.parent is academic_cell
        for element in created
    )
    assert occupancy_calls == {"report": 1, "fallback": 0}


def test_resident_clinic_manual_override_renders_context_actions_and_week_callout() -> None:
    from nicegui import ui

    from rbs.models.enums import RotationKind, Session, SolverEngineName, SolverStatus, Weekday
    from rbs.models.schedule import AssignedClinic, Assignment, Schedule, ScheduleMeta

    instance = sample_instance()
    resident = instance.residents[0]
    schedule = Schedule(
        meta=ScheduleMeta(
            academic_year=instance.academic_year,
            engine=SolverEngineName.STUB,
            status=SolverStatus.UNKNOWN,
            solver_status=SolverStatus.UNKNOWN,
        ),
        assignments=[
            Assignment(
                resident_id=resident.id,
                rotation_id="fmed",
                kind=RotationKind.FMED,
                start_week=1,
                end_week=1,
                weeks=[1],
                clinic_slots=[
                    AssignedClinic(
                        weekday=Weekday.TUESDAY,
                        session=Session.AFTERNOON,
                        site="maple",
                        allowed_sites=["cedar"],
                        manual_override=True,
                        manual_override_original_site="cedar",
                        week=1,
                    )
                ],
                manual_clinic_baselines={1: 0},
            )
        ],
    )
    before = set(ui.context.client.elements)

    _resident_schedule_workspace(
        instance,
        schedule,
        resident,
        today=instance.calendar.first_week_start,
        on_schedule_change=lambda _schedule, _resident_id, _refresh: None,
        schedule_editing=True,
        on_schedule_editing_change=lambda _editing: None,
    )

    created = [
        element
        for element_id, element in ui.context.client.elements.items()
        if element_id not in before
    ]
    manual_event = next(
        element for element in created if "manual-override" in getattr(element, "_classes", [])
    )
    manual_cell = manual_event.parent_slot.parent
    academic_event = next(
        element for element in created if "academic" in getattr(element, "_classes", [])
    )
    academic_cell = academic_event.parent_slot.parent
    labels = {getattr(element, "_text", None) for element in created}
    context_menus = [element for element in created if element.__class__.__name__ == "ContextMenu"]

    assert "Manual override" in labels
    assert "1 extra clinic half-day than usual this week · manual override" in labels
    assert "Add extra block" not in labels
    assert "Delete clinic block" not in labels
    for menu in context_menus:
        for listener in menu._event_listeners.values():
            if listener.type == "beforeShow":
                listener.handler()
    labels = {
        getattr(element, "_text", None)
        for element_id, element in ui.context.client.elements.items()
        if element_id not in before
    }
    assert "Add extra block" in labels
    assert "Change clinic site" in labels
    assert "Delete clinic block" in labels
    assert "Reset to Cedar" in labels
    assert "has-manual-override" in manual_cell._classes
    assert not any(
        "rbs-resident-clinic-conflict-icon" in getattr(element, "_classes", [])
        and element.parent_slot.parent is manual_cell
        for element in created
    )
    assert context_menus
    assert not any(menu.parent_slot.parent is academic_cell for menu in context_menus)


def test_replace_resident_updates_information() -> None:
    instance = sample_instance()
    original = instance.residents[0]
    replacement = Resident(
        id=original.id,
        name="Dr. Avery Chen",
        pgy=original.pgy,
        vacation_weeks=[1, 14, 27, 40],
        days_off=[date(2026, 8, 18), date(2027, 2, 5)],
    )

    updated = replace_resident(instance, original.id, replacement)

    assert updated.residents[0] == replacement
    assert instance.residents[0] == original


def test_replace_resident_id_updates_referencing_locks() -> None:
    instance = sample_instance()
    original = instance.residents[0]
    replacement = original.model_copy(update={"id": "new-resident-id"})

    updated = replace_resident(instance, original.id, replacement)

    assert updated.residents[0].id == "new-resident-id"
    assert all(lock.resident_id != original.id for lock in updated.locks)
    assert any(lock.resident_id == "new-resident-id" for lock in updated.locks)


def test_add_resident_validates_the_complete_instance() -> None:
    instance = sample_instance()
    resident = Resident(
        id="resident-025",
        name="Robin Shah",
        pgy=1,
        vacation_weeks=[6, 18, 30, 42],
    )

    updated = add_resident(instance, resident)

    assert updated.residents[-1] == resident


def test_next_resident_id_is_neutral_and_does_not_encode_pgy() -> None:
    instance = sample_instance()

    assert next_resident_id(instance) == "resident-025"
    assert all("pgy" not in resident.id.lower() for resident in instance.residents)


def test_vacation_monday_round_trips_to_week_number() -> None:
    instance = sample_instance()

    assert vacation_monday(instance, 1).isoformat() == "2026-06-29"
    assert vacation_monday(instance, 52).isoformat() == "2027-06-21"
    assert vacation_week_for_monday(instance, "2026-09-14") == 12


def test_vacation_calendar_rejects_dates_that_are_not_mondays() -> None:
    with pytest.raises(ValueError, match="must be Mondays"):
        vacation_week_for_monday(sample_instance(), "2026-09-15")


def test_vacation_calendar_highlights_the_full_monday_through_sunday_week() -> None:
    assert vacation_range_for_monday("2026-09-14") == {
        "from": "2026-09-14",
        "to": "2026-09-20",
    }
    september = vacation_month_dates(2026, 9)
    assert september[0].isoformat() == "2026-08-30"
    assert september[-1].isoformat() == "2026-10-03"
    assert len(september) % 7 == 0
    assert all(day.weekday() == 6 for day in september[::7])

    with pytest.raises(ValueError, match="must be Mondays"):
        vacation_range_for_monday("2026-09-13")


def test_vacation_calendar_enables_only_academic_year_mondays() -> None:
    instance = sample_instance()

    assert vacation_monday_is_selectable(instance, vacation_monday(instance, 1))
    assert vacation_monday_is_selectable(instance, vacation_monday(instance, 52))
    assert not vacation_monday_is_selectable(
        instance, vacation_monday(instance, 1) - timedelta(days=1)
    )
    assert not vacation_monday_is_selectable(
        instance, vacation_monday(instance, 1) + timedelta(days=1)
    )
    assert not vacation_monday_is_selectable(
        instance, vacation_monday(instance, 52) + timedelta(days=7)
    )


def test_individual_day_off_calendar_accepts_any_date_in_academic_year() -> None:
    instance = sample_instance()
    first_day = instance.calendar.first_week_start
    last_day = first_day + timedelta(days=instance.calendar.weeks * 7 - 1)

    assert day_off_date(instance, "2026-09-15") == date(2026, 9, 15)
    assert day_off_is_selectable(instance, first_day)
    assert day_off_is_selectable(instance, last_day)
    assert not day_off_is_selectable(instance, first_day - timedelta(days=1))
    assert not day_off_is_selectable(instance, last_day + timedelta(days=1))


def test_individual_days_off_are_sorted_and_unique() -> None:
    resident = Resident(
        id="resident-017",
        name="Robin Shah",
        pgy=1,
        days_off=[date(2027, 1, 4), date(2026, 9, 15)],
    )

    assert resident.days_off == [date(2026, 9, 15), date(2027, 1, 4)]
    with pytest.raises(ValueError, match="days_off must be unique"):
        Resident(
            id="resident-018",
            name="Lee Chen",
            pgy=1,
            days_off=[date(2026, 9, 15), date(2026, 9, 15)],
        )


def test_clinic_editors_reuse_one_capacity_view_instead_of_rebuilding_it(monkeypatch) -> None:
    from rbs.models.enums import RotationKind, Session, SolverEngineName, SolverStatus, Weekday
    from rbs.models.schedule import AssignedClinic, Assignment, Schedule, ScheduleMeta
    from rbs.solver import attending_availability
    from rbs.ui.residents import ops

    assert not hasattr(attending_availability, "_VIEW_CACHE")
    instance = sample_instance()
    resident = instance.residents[0]
    schedule = Schedule(
        meta=ScheduleMeta(
            academic_year=instance.academic_year,
            engine=SolverEngineName.STUB,
            status=SolverStatus.UNKNOWN,
            solver_status=SolverStatus.UNKNOWN,
        ),
        assignments=[
            Assignment(
                resident_id=resident.id,
                rotation_id="fmed",
                kind=RotationKind.FMED,
                start_week=1,
                end_week=1,
                weeks=[1],
                clinic_slots=[
                    AssignedClinic(
                        weekday=Weekday.TUESDAY,
                        session=Session.AFTERNOON,
                        site="cedar",
                        week=1,
                    )
                ],
            )
        ],
    )
    views: list[object] = []
    build = ops.schedule_capacity_view
    monkeypatch.setattr(
        ops,
        "schedule_capacity_view",
        lambda *args: views.append(args) or build(*args),
    )
    target = dict(
        resident_id=resident.id, week=1, weekday=Weekday.THURSDAY, session=Session.MORNING,
    )

    available = ops.resident_clinic_available_site_ids(instance, schedule, **target)
    assert {"maple", "cedar"} <= set(available)
    assert len(views) == 1  # once for every site, not once per site

    view = build(instance, schedule)
    assert ops.resident_clinic_available_site_ids(
        instance, schedule, capacity_view=view, **target,
    ) == available
    ops.resident_clinic_target_conflicts(
        instance, schedule, source_slot=schedule.assignments[0].clinic_slots[0],
        capacity_view=view, **target,
    )
    assert len(views) == 1
