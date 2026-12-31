"""Clinic editing keeps optional settings out of the way until needed."""

import pytest
from nicegui import ui

from rbs.catalog import sample_instance
from rbs.models.clinic import ClinicStaffingMode
from rbs.ui.clinic.ops import replace_clinic
from rbs.ui.clinic.tab import _clinic_capacity_grid, _open_clinic_editor_dialog


@pytest.fixture(autouse=True)
def editor_scope():
    with ui.column() as root:
        yield
    root.delete()


def _open_editor(instance, saved):
    before = set(ui.context.client.elements)
    _open_clinic_editor_dialog(
        instance,
        original_id="maple",
        selected_rotation_id=None,
        on_save=lambda updated, _: saved.append(updated),
    )
    return [
        element for key, element in ui.context.client.elements.items()
        if key not in before
    ]


def _click(button):
    next(e for e in button._event_listeners.values() if e.type == "click").handler(None)


def test_allocation_overrides_inherit_draft_values_and_reopen_when_configured():
    instance = sample_instance()
    resident = instance.residents[0]
    saved = []
    elements = _open_editor(instance, saved)
    levels, residents = [item for item in elements if isinstance(item, ui.expansion)]
    assert not levels.value and not residents.value
    controls = {item.props.get("label"): item for item in elements}
    levels.open()
    level_selector = controls["Training level"]
    level_selector.value = resident.pgy
    _click(controls["Add training-level override"])
    assert resident.pgy not in level_selector.options
    level_target = next(
        item for item in levels.descendants() if item.props.get("label") == "Target"
    )
    level_target.value = 35
    levels.close()
    residents.open()
    controls["Resident"].value = resident.id
    _click(controls["Add resident override"])
    assert resident.id not in controls["Resident"].options
    _click(controls["Save clinic"])

    policy = saved[0].clinic_policy
    assert policy.allocation("maple", pgy=resident.pgy).target_percent == 35
    assert policy.allocation("maple", resident_id=resident.id).target_percent == 35
    reopened = _open_editor(saved[0], saved)
    levels, residents = [item for item in reopened if isinstance(item, ui.expansion)]
    assert levels.value and residents.value
    remove = next(item for item in residents.descendants()
                  if item.props.get("icon") == "delete_outline")
    assert resident.name in remove.props["aria-label"]
    _click(remove)
    person = next(item for item in reopened if item.props.get("label") == "Resident")
    assert resident.id in person.options


def test_unstaffed_half_days_hide_fields_and_keep_values_if_reenabled():
    draft = {"half_days": [], "residents_per_attending": 4}
    with ui.column() as grid:
        _clinic_capacity_grid(draft)
    morning = next(item for item in grid.descendants() if isinstance(item, ui.checkbox))
    attendings = next(item for item in grid.descendants() if isinstance(item, ui.number))
    fields = attendings.parent_slot.parent
    assert not fields.visible
    morning.value = True
    assert fields.visible
    attendings.value = 3
    morning.value = False
    assert not fields.visible and draft["half_days"] == []
    morning.value = True
    assert fields.visible and draft["half_days"][0]["attendings"] == 3


def test_changing_an_attending_managed_site_warns_about_losing_locked_work():
    instance = sample_instance()
    clinic = instance.clinic_policy.site("maple").revised(
        staffing_mode=ClinicStaffingMode.ATTENDING_MANAGED,
    )
    elements = _open_editor(replace_clinic(instance, clinic.id, clinic), [])
    warning = next(
        item for item in elements
        if item.props.get("role") == "alert" and "locked work" in item.text
    )
    staffing = next(item for item in elements if item.props.get("label") == "Clinic staffing")
    assert not warning.visible
    staffing.value = ClinicStaffingMode.CAPACITY_MANAGED.value
    assert warning.visible and "locked work" in warning.text
    staffing.value = ClinicStaffingMode.ATTENDING_MANAGED.value
    assert not warning.visible
