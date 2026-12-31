"""A complete resident year carried through planning, editing, validation and storage."""

import json
from datetime import timedelta
from pathlib import Path

import pytest
from ortools.sat.python import cp_model

from rbs.catalog import sample_instance
from rbs.models.clinic_rules import clinic_slot_date
from rbs.models.enums import Session, Weekday
from rbs.models.instance import SchedulerInput, SolverProblem
from rbs.models.schedule import Assignment, Schedule, ScheduleMeta
from rbs.solver.core import get_engine
from rbs.solver.core.compile import compile_problem
from rbs.solver.readiness import check_solve_readiness
from rbs.solver.validation import validate_schedule
from rbs.solver.working_draft import working_draft_for_inputs
from rbs.store import Store
from rbs.ui.clinic.board import render_clinic_html
from rbs.ui.clinic.ops import remove_clinic
from rbs.ui.clinic.projection import occupancy
from rbs.ui.clinic.schedule_csv import build_clinic_schedule_csv
from rbs.ui.locks import (
    ScheduleBlock,
    exact_block_lock,
    lock_resident_schedule,
    lock_schedule_block,
    replace_manual_block,
    replace_schedule_block,
    schedule_blocks,
    set_lock_through_today,
    unlock_schedule_block,
)
from rbs.ui.residents.ops import (
    add_resident_clinic_slot,
    change_resident_clinic_slot_site,
    resident_clinic_available_site_ids,
    resident_clinic_slot,
)


def database(path: Path):
    db = Store(path)
    db.init()
    return db


@pytest.fixture
def raw():
    """One resident with six A blocks, six B blocks and one C block, all four weeks."""
    raw = sample_instance().model_dump(mode="json")
    raw.update(
        residents=[dict(id="r1", name="A", pgy=1)],
        academic_half_day_overrides=[],
        locks=[],
        manual_clinic_blocks=[],
        resident_rotation_overrides=[],
        resident_rotation_waivers=[],
        special_rotations=[],
        rotation_groups=[],
        electives=dict(rotation_options=[]),
        attendings=[],
        attending_schedules=[],
    )
    raw["rotations"] = [
        dict(
            id=r,
            code=r.upper(),
            name=r,
            pgy_rules=[dict(pgy=1, block_configs=[dict(duration_weeks=4)])],
        )
        for r in "abc"
    ]
    blocks = [
        dict(rotation_id=r, duration_weeks=4, count=n)
        for r, n in zip("abc", [6, 6, 1], strict=True)
    ]
    raw["requirements"] = [dict(pgy=1, blocks=blocks)]
    raw["solver"].update(time_limit_seconds=5, solve_attempts=1, num_workers=1)
    return raw


def candidate(instance, seq="ab" * 6 + "c"):
    return Schedule(
        meta=ScheduleMeta(
            academic_year=instance.academic_year,
            engine="cp_sat",
            status="feasible",
            solver_status="feasible",
        ),
        assignments=[
            Assignment(
                resident_id="r1",
                rotation_id=r,
                kind=instance.rotation(r).kind,
                start_week=w,
                end_week=w + 3,
                weeks=list(range(w, w + 4)),
                block_start_week=w,
                block_duration_weeks=4,
            )
            for r, w in zip(seq, range(1, 53, 4), strict=True)
        ],
    )


@pytest.mark.solve
@pytest.mark.parametrize("fixed_clinic", [False, True])
def test_explicit_clinic_minimum_applies_even_with_no_candidates(raw, fixed_clinic):
    if fixed_clinic:
        raw["rotations"][2]["kind"] = "clinic"
        raw["requirements"][0]["blocks"].pop()
        raw["manual_clinic_blocks"] = [
            dict(resident_id="r1", rotation_id="c", duration_weeks=4, start_week=1)
        ]
    raw["solver"]["min_clinic_blocks_per_week"] = 1
    instance = SchedulerInput.model_validate(raw)
    result = get_engine("cp_sat").solve(
        SolverProblem.from_instance(instance), options=instance.solver
    )
    assert result.meta.status == "infeasible"


def test_complete_coverage_cannot_hide_a_missing_required_rotation(raw, tmp_path):
    instance = SchedulerInput.model_validate(raw)
    assert not validate_schedule(instance, candidate(instance)).errors
    wrong = candidate(instance, "ab" * 6 + "a")
    assert validate_schedule(instance, wrong).errors, "Seven A and zero C passed validation"
    db = database(tmp_path / "desk.sqlite")
    ws = db.create("Year", instance, candidate(instance))
    with pytest.raises(ValueError, match="needs 1 4-week c"):
        db.save_schedule(
            ws.id,
            wrong,
            expected_workspace_revision=ws.workspace_revision,
            expected_instance_revision=ws.instance_revision,
        )
    assert db.get(ws.id).schedule == ws.schedule
    # Existing files retain the invalid schedule as a reference for repair.
    payload = json.loads(db.export_workspace_rbsc(ws.id))
    payload["workspaces"][0]["schedule"] = wrong.model_dump(mode="json")
    restored = db.import_workspace_rbsc(json.dumps(payload))[0]
    assert restored.schedule is None and restored.latest_schedule is not None


def test_individual_requirements_can_fill_an_empty_shared_curriculum(raw):
    blocks = raw["requirements"][0]["blocks"]
    raw["requirements"][0]["blocks"] = []
    raw["resident_rotation_overrides"] = [
        dict(resident_id="r1", rotation_id=b["rotation_id"], duration_weeks=4)
        for b in blocks
        for _ in range(b["count"])
    ]
    instance = SchedulerInput.model_validate(raw)
    assert instance.resident_unallocated_weeks("r1") == 0
    assert check_solve_readiness(instance).ready
    compile_problem(SolverProblem.from_instance(instance), instance.solver, cp_model)


@pytest.mark.parametrize("action", ["unlock", "move"])
def test_disjoint_exact_lock_survives_block_edit(raw, action):
    raw["rotation_groups"] = [dict(pgy=1, rotation_ids=["a", "b"])]
    first = exact_block_lock("r1", "a", 1, 4, grouping_exempt=True)
    second = exact_block_lock("r1", "c", 5, 4)
    locked = SchedulerInput.model_validate(raw).revised(locks=[first, second])
    if action == "unlock":
        changed = unlock_schedule_block(locked, ScheduleBlock("r1", "c", 5, 4))
    else:
        changed = replace_manual_block(
            locked,
            resident_id="r1",
            rotation_id="c",
            start_week=9,
            duration_weeks=4,
            replace_weeks=[5, 6, 7, 8],
        )
    assert first in changed.locks


@pytest.mark.solve
@pytest.mark.parametrize("action", ["through_today", "lock_all"])
def test_placeholder_elective_does_not_break_locks(raw, action):
    raw["rotations"][2]["kind"] = "elective"
    raw["use_placeholder_electives"] = True
    instance = SchedulerInput.model_validate(raw)
    result = get_engine("cp_sat").solve(
        SolverProblem.from_instance(instance), options=instance.solver
    )
    assert result.meta.status in {"feasible", "optimal"}
    assert any(a.rotation_id == "placeholder-elective" for a in result.assignments)
    if action == "through_today":
        locked = set_lock_through_today(
            instance, result, instance.calendar.first_week_start + timedelta(weeks=51), enabled=True
        )
    else:
        locked = lock_resident_schedule(instance, result, "r1")
    pin = next(lock for lock in locked.locks if lock.rotation_id == "placeholder-elective")
    assert pin.exact_block and pin.elective
    assert validate_schedule(locked, result).valid
    compile_problem(SolverProblem.from_instance(locked), locked.solver, cp_model)


@pytest.mark.solve
def test_placeholder_pin_round_trips_and_preserves_elective_dates_when_disabled(raw, tmp_path):
    raw["rotations"][2]["kind"] = "elective"
    raw["rotations"].append(
        dict(raw["rotations"][2], id="d", name="Clinic", code="D", kind="clinic")
    )
    raw["use_placeholder_electives"] = True
    instance = SchedulerInput.model_validate(raw)
    engine = get_engine("cp_sat")
    result = engine.solve(SolverProblem.from_instance(instance), options=instance.solver)
    elective = next(block for block in schedule_blocks(result) if block.elective)
    locked = lock_schedule_block(instance, elective)
    db = database(tmp_path / "desk.sqlite")
    ws = db.create("Year", locked, result)
    restored = db.import_workspace_rbsc(db.export_workspace_rbsc(ws.id))[0]
    assert restored.schedule is not None and restored.instance.locks == locked.locks
    named = restored.instance.revised(use_placeholder_electives=False)
    updated = engine.solve(SolverProblem.from_instance(named), options=named.solver)
    assigned = next(a for a in updated.assignments if a.elective)
    assert assigned.rotation_id == "d" and assigned.locked_weeks == elective.weeks
    assert validate_schedule(named, updated).valid


@pytest.mark.parametrize("render", [render_clinic_html, build_clinic_schedule_csv])
def test_clinic_removed_after_a_schedule_still_renders(raw, tmp_path, render):
    instance = SchedulerInput.model_validate(raw)
    slot = dict(resident_id="r1", week=1, weekday=Weekday.TUESDAY, session=Session.MORNING)
    solved = add_resident_clinic_slot(instance, candidate(instance), site_id="maple", **slot)
    db = database(tmp_path / "desk.sqlite")
    ws = db.create("Review", instance, solved)
    revised = remove_clinic(instance, "maple", schedule=ws.latest_schedule)
    ws = db.save_instance(ws.id, revised, expected_workspace_revision=ws.workspace_revision)
    assert ws.solution_is_out_of_date and ws.latest_schedule
    assert "Clinic removed" in render(ws.instance, ws.latest_schedule)
    people = occupancy(ws.instance, ws.latest_schedule)[1, Weekday.TUESDAY, Session.MORNING]
    assert len(people) == 1 and people[0].site is None
    draft = working_draft_for_inputs(ws.instance, ws.latest_schedule)
    assert "Clinic unassigned" in render(ws.instance, draft)
    repaired = change_resident_clinic_slot_site(ws.instance, draft, site_id="cedar", **slot)
    assert resident_clinic_slot(ws.instance, repaired, **slot).site == "cedar"


def test_empty_manual_block_does_not_invent_attendance():
    instance = sample_instance()
    draft = replace_schedule_block(
        instance, None, ScheduleBlock(instance.residents[0].id, "clinic", 1, 2)
    )
    assert draft.meta.status == "unknown" and not draft.assignments[0].clinic_slots
    assert sum(map(len, occupancy(instance, draft).values())) == 0
    assert instance.residents[0].name not in build_clinic_schedule_csv(instance, draft)
    slot = dict(
        resident_id=instance.residents[0].id,
        week=1,
        weekday=Weekday.TUESDAY,
        session=Session.MORNING,
    )
    with pytest.raises(ValueError, match="no longer exists"):
        resident_clinic_slot(instance, draft, **slot)


def test_clinic_choices_account_for_capacity_points(raw):
    raw["rotations"][2].update(kind="clinic")
    raw["rotations"][2]["pgy_rules"][0]["capacity_per_resident"] = 5
    instance = SchedulerInput.model_validate(raw)
    day = Weekday.TUESDAY
    session = Session.MORNING
    when = clinic_slot_date(instance.calendar.first_week_start, 1, day)
    assert instance.clinic_max_capacity_on("maple", when, session) == 4
    choices = resident_clinic_available_site_ids(
        instance, candidate(instance), resident_id="r1", week=1, weekday=day, session=session
    )
    assert "maple" not in choices


@pytest.mark.solve
def test_current_schedule_must_match_fixed_clinic_start(raw):
    raw["rotations"][2]["kind"] = "clinic"
    raw["requirements"][0]["blocks"].pop()
    raw["manual_clinic_blocks"] = [
        dict(resident_id="r1", rotation_id="c", duration_weeks=4, start_week=1)
    ]
    instance = SchedulerInput.model_validate(raw)
    result = get_engine("cp_sat").solve(
        SolverProblem.from_instance(instance), options=instance.solver
    )
    assert result.meta.status in {"feasible", "optimal"}
    assert any(a.rotation_id == "c" and a.start_week == 1 for a in result.assignments)
    assert not validate_schedule(instance, result).errors
    changed = instance.revised(
        manual_clinic_blocks=[instance.manual_clinic_blocks[0].revised(start_week=5)]
    )
    assert validate_schedule(changed, result).errors, (
        "Clinic still starts week 1, now required week 5"
    )


def test_named_override_is_reserved_before_matching_any_elective(raw):
    raw["rotations"][2]["kind"] = "elective"
    for service in ("d", "e"):
        raw["rotations"].append(
            dict(
                raw["rotations"][2], id=service, name=service, code=service.upper(), kind="standard"
            )
        )
        raw["electives"]["rotation_options"].append(
            dict(rotation_id=service, eligible_block_sizes=[4])
        )
    raw["resident_rotation_overrides"] = [
        dict(
            resident_id="r1",
            rotation_id="d",
            duration_weeks=4,
            elective=True,
            replaces_rotation_id="c",
        )
    ]
    instance = SchedulerInput.model_validate(raw)
    schedule = candidate(instance, "ab" * 6 + "d")
    fixed = schedule.assignments[-1].revised(elective=True)
    correct = schedule.revised(assignments=[*schedule.assignments[:-1], fixed])
    assert validate_schedule(instance, correct).valid
    changed = correct.revised(
        assignments=[*correct.assignments[:-1], fixed.revised(rotation_id="e")]
    )
    assert any("missing" in error for error in validate_schedule(instance, changed).errors)

    pin = exact_block_lock("r1", "d", 49, 4, elective=True, source="through_today")
    placeholder = instance.revised(use_placeholder_electives=True, locks=[pin])
    generic = correct.revised(
        assignments=[*correct.assignments[:-1], fixed.revised(rotation_id="placeholder-elective")]
    )
    assert validate_schedule(placeholder, generic).valid
    refreshed = set_lock_through_today(
        placeholder, generic, instance.calendar.first_week_start + timedelta(weeks=50), enabled=True
    )
    assert pin in refreshed.locks
    assert validate_schedule(refreshed.revised(use_placeholder_electives=False), correct).valid


def test_split_rows_count_as_one_complete_source_block(raw):
    instance = SchedulerInput.model_validate(raw)
    year = candidate(instance)
    first = year.assignments[0]
    first_half = first.revised(weeks=[1, 2], end_week=2)
    second_half = first.revised(weeks=[3, 4], start_week=3)
    split = year.revised(assignments=[first_half, second_half, *year.assignments[1:]])
    assert validate_schedule(instance, split).valid
    fragment = split.revised(
        assignments=[first_half, second_half.revised(block_start_week=3), *year.assignments[1:]]
    )
    assert any("incomplete" in error for error in validate_schedule(instance, fragment).errors)
