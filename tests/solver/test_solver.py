from collections import defaultdict
from datetime import timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from rbs.catalog import sample_instance as unconfigured_sample_instance
from rbs.models.enums import WEEKDAYS_MF, RotationKind, Session, SolverStatus, Weekday
from rbs.models.instance import SchedulerInput
from rbs.models.resident import ResidentClinicHalfDay
from rbs.models.rotation import ClinicSlot
from rbs.solver.core import get_engine
from rbs.solver.core.compile import compile_problem
from rbs.solver.core.context import PlanningContext, new_clinic_decision
from rbs.solver.core.kinds import fmed as fmed_kind
from rbs.solver.core.objective import _preferred_slot_penalties
from rbs.solver.planning import Occurrence, expand_occurrences, legal_starts, rotate_domain
from rbs.ui.clinic.projection import (
    attending_load,
    clinic_headcount,
    is_academic,
    occupancy,
    occupant_site,
    weekly_attending_sessions,
)

ENGINE_DIR = Path(__file__).resolve().parents[2] / "src" / "rbs" / "solver" / "core"


def sample_instance() -> SchedulerInput:
    """Return the sample year with one explicitly configured test elective."""
    instance = unconfigured_sample_instance()
    raw = instance.model_dump(mode="json")
    source = next(
        rotation for rotation in raw["rotations"] if rotation["id"] == "elective"
    )
    configured = {
        **source,
        "id": "configured_test_elective",
        "code": "T-ELEC",
        "name": "Configured Test Elective",
    }
    raw["rotations"].append(configured)
    raw["electives"]["rotation_options"] = [
        {
            "rotation_id": configured["id"],
            "eligible_block_sizes": [2],
        }
    ]
    return SchedulerInput.model_validate(raw)


def _total_week_limit_instance(
    max_total_weeks: int | None,
    *,
    pgy_max_total_weeks: int | None = None,
) -> SchedulerInput:
    """Build a one-resident Elective-only year for focused CP-SAT limit tests."""
    raw = unconfigured_sample_instance().model_dump(mode="json")
    resident = raw["residents"][0]
    resident["vacation_weeks"] = []
    resident["days_off"] = []
    resident["clinic_half_days"] = []
    raw["residents"] = [resident]
    raw["academic_half_day_overrides"] = []
    raw["locks"] = []
    raw["manual_clinic_blocks"] = []
    raw["resident_rotation_overrides"] = []
    raw["special_rotations"] = []
    raw["rotation_groups"] = []

    source = next(
        rotation for rotation in raw["rotations"] if rotation["id"] == "elective"
    )
    source["clinic"] = None
    source["no_clinic_hours"] = True
    source["max_consecutive_weeks"] = 6
    source["pgy_rules"] = [
        rule for rule in source["pgy_rules"] if rule["pgy"] == 1
    ]
    limited = {
        **source,
        "id": "limited_elective",
        "code": "LIMIT",
        "name": "Limited Elective",
        "max_total_weeks": max_total_weeks,
        "pgy_rules": [
            {**rule, "max_total_weeks": pgy_max_total_weeks}
            for rule in source["pgy_rules"]
        ],
    }
    fallback = {
        **source,
        "id": "fallback_elective",
        "code": "FALLBK",
        "name": "Fallback Elective",
        "max_total_weeks": None,
    }
    clinic_fallback = {
        **source,
        "id": "clinic",
        "code": "CLINIC",
        "name": "Clinic",
        "kind": "clinic",
        "max_total_weeks": None,
    }
    raw["rotations"] = [source, limited, fallback, clinic_fallback]
    raw["requirements"] = [
        {
            "pgy": 1,
            "blocks": [
                {
                    "rotation_id": "elective",
                    "duration_weeks": 2,
                    "count": 26,
                }
            ],
        }
    ]
    raw["electives"]["rotation_options"] = [
        {"rotation_id": "limited_elective", "eligible_block_sizes": [2], "repeatable": True},
        {"rotation_id": "fallback_elective", "eligible_block_sizes": [2], "repeatable": True},
    ]
    raw["residents"][0]["elective_preferences"] = [
        *[
            {"rotation_id": "limited_elective", "duration_weeks": 2}
            for _ in range(26)
        ],
        *[
            {"rotation_id": "fallback_elective", "duration_weeks": 2}
            for _ in range(26)
        ],
    ]
    return SchedulerInput.model_validate(raw)


def _secondary_site_id(instance) -> str:
    return next(
        site_id
        for site_id in instance.clinic_policy.site_ids
        if site_id != instance.clinic_policy.primary_site_id
    )


@pytest.fixture(scope="module")
def draft() -> tuple:
    instance = sample_instance()
    solver = instance.solver.model_copy(update={"time_limit_seconds": 30, "random_seed": 1})
    instance = instance.model_copy(update={"solver": solver})
    schedule = get_engine("cp_sat").solve(instance, options=instance.solver)
    # CP-SAT is an anytime solver: a budget miss yields an empty schedule and
    # every property assertion below then fails for the same uninformative
    # reason. Fail once, here, with the cause named instead.
    if schedule.is_empty():
        pytest.fail(
            f"draft solve found no feasible schedule within "
            f"{solver.time_limit_seconds:g}s (solver_status="
            f"{schedule.meta.solver_status}); the budget is too tight to test against"
        )
    return instance, schedule


def test_rotate_domain_permutes_stably() -> None:
    domain = ["mon-am", "tue-am", "wed-am", "thu-am"]
    assert rotate_domain(domain, "alpha") == rotate_domain(domain, "alpha")
    rotated = rotate_domain(domain, "resident-001:elective:2:0")
    assert sorted(rotated) == sorted(domain)
    assert rotate_domain([], "x") == []


def test_model_build_error_is_preserved_instead_of_expanding_per_resident(
    monkeypatch,
) -> None:
    from rbs.solver.core import cp_sat
    from rbs.solver.core.context import ModelBuildError

    instance = sample_instance()
    options = instance.solver.model_copy(update={"solve_attempts": 1})

    def fail_compile(*_args, **_kwargs):
        raise ModelBuildError("Clinic · PGY1 has no compatible 2-week fallback")

    monkeypatch.setattr(cp_sat, "compile_problem", fail_compile)

    schedule = get_engine("cp_sat").solve(instance, options=options)

    assert schedule.meta.status is SolverStatus.INFEASIBLE
    assert [diagnostic.code for diagnostic in schedule.meta.diagnostics] == [
        "model_build_error"
    ]
    assert schedule.meta.diagnostics[0].message == (
        "Clinic · PGY1 has no compatible 2-week fallback"
    )
    assert not any(
        diagnostic.code == "resident_curriculum_coverage"
        for diagnostic in schedule.meta.diagnostics
    )


def test_four_week_boundary_spans_are_opt_in() -> None:
    instance = sample_instance()
    resident = instance.residents[0]
    occurrence = Occurrence(
        key="boundary-test",
        resident_id=resident.id,
        pgy=resident.pgy,
        rotation_id="clinic",
        duration_weeks=2,
        group_id="boundary-test",
    )
    rotation = instance.rotation("clinic")

    strict = legal_starts(
        occurrence,
        resident,
        rotation,
        instance.calendar,
        vacation_weeks=set(),
    )
    permissive = legal_starts(
        occurrence,
        resident,
        rotation,
        instance.calendar,
        vacation_weeks=set(),
        allow_blocks_to_span_four_week_boundaries=True,
    )

    assert instance.solver.allow_blocks_to_span_four_week_boundaries is False
    assert 3 in strict
    assert 4 not in strict
    assert 4 in permissive


@pytest.mark.solve
def test_infeasible_vacation_coverage_reports_actions() -> None:
    from rbs.models.special import SpecialRotation, SpecialRotationKind

    instance = _total_week_limit_instance(None)
    resident = instance.residents[0].model_copy(update={"vacation_weeks": [1]})
    conference_day = instance.calendar.first_week_start + timedelta(weeks=1)
    conference = SpecialRotation(
        id="special-diagnostic",
        name="Boundary Conference",
        kind=SpecialRotationKind.CONFERENCE,
        start_date=conference_day,
        end_date=conference_day,
        resident_ids=[resident.id],
    )
    instance = instance.revised(
        residents=[resident],
        special_rotations=[conference],
    )
    options = instance.solver.model_copy(
        update={"time_limit_seconds": 5, "solve_attempts": 1}
    )

    schedule = get_engine("cp_sat").solve(instance, options=options)

    assert schedule.meta.status is SolverStatus.INFEASIBLE
    assert len(schedule.meta.diagnostics) == 1
    diagnostic = schedule.meta.diagnostics[0]
    assert diagnostic.code == "resident_vacation_coverage"
    assert diagnostic.resident_ids == [resident.id]
    assert diagnostic.special_rotation_ids == [conference.id]
    assert diagnostic.weeks == [1, 2]
    assert resident.name in diagnostic.message
    assert resident.id not in diagnostic.message
    assert "vacation-like weeks 1–2" in diagnostic.message
    assert "Boundary Conference adds week 2" in diagnostic.message
    assert any("dates or assigned residents" in item for item in diagnostic.suggestions)


def _cedar_managed_instance() -> SchedulerInput:
    from rbs.models.clinic_site import ClinicStaffingMode

    instance = unconfigured_sample_instance()
    sites = [
        site.model_copy(update={"staffing_mode": ClinicStaffingMode.ATTENDING_MANAGED})
        if site.id == "cedar"
        else site
        for site in instance.clinic_policy.sites
    ]
    # Without attendings nobody could be scheduled to precept at Cedar.
    return instance.revised(
        clinic_policy=instance.clinic_policy.model_copy(update={"sites": sites}),
        attendings=[],
        attending_schedules=[],
    )


def test_managed_clinic_without_coverage_fails_fast_with_its_reason() -> None:
    # The readiness gate inside compilation rejects the solve before any
    # search starts, so this needs no solve marker.
    instance = _cedar_managed_instance()
    options = instance.solver.model_copy(update={"solve_attempts": 1})

    schedule = get_engine("cp_sat").solve(instance, options=options)

    assert schedule.meta.status is SolverStatus.INFEASIBLE
    assert schedule.meta.diagnostics
    assert all(diagnostic.code == "uncoverable_clinic_session"
               for diagnostic in schedule.meta.diagnostics)
    diagnostic = next(item for item in schedule.meta.diagnostics
                      if "Inpatient Peds Metro" in item.message)
    assert "Inpatient Peds Metro" in diagnostic.message
    assert "no attending is available to precept at Cedar" in diagnostic.message
    assert any("can precept at Cedar" in item for item in diagnostic.suggestions)
    assert "CP-SAT returned" not in schedule.meta.notes


@pytest.mark.solve
def test_post_solve_probes_name_the_dead_managed_site() -> None:
    from rbs.models.instance import SolverProblem
    from rbs.solver.core.diagnostics import explain_infeasibility

    instance = _cedar_managed_instance()
    problem = SolverProblem.from_instance(instance)

    diagnostics = explain_infeasibility(problem, instance.solver, None)

    assert diagnostics
    assert all(diagnostic.code == "uncoverable_clinic_session" for diagnostic in diagnostics)
    assert any("Inpatient Peds Metro" in diagnostic.message for diagnostic in diagnostics)


@pytest.mark.solve
def test_preferred_clinic_slot_is_a_soft_objective_choice() -> None:
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    preferred = ClinicSlot(
        weekday=Weekday.TUESDAY,
        session=Session.MORNING,
        preferred=True,
    )
    fallback = ClinicSlot(
        weekday=Weekday.THURSDAY,
        session=Session.AFTERNOON,
    )
    decision = new_clinic_decision(
        model,
        "preferred-clinic-test",
        [fallback, preferred],
        pick=1,
    )
    penalties, upper_bound = _preferred_slot_penalties({"test": decision})
    model.Minimize(sum(penalties))

    solver = cp_model.CpSolver()
    result = solver.Solve(model)

    assert result == cp_model.OPTIMAL
    assert upper_bound == 1
    assert decision.selected_slots(solver) == [preferred]


def test_pgy1_icu_occurrences_cannot_cover_week_one() -> None:
    instance = sample_instance()
    residents = {resident.id: resident for resident in instance.residents}
    rotation = instance.rotation("icu")
    icu = [occ for occ in expand_occurrences(instance) if occ.rotation_id == "icu" and occ.pgy == 1]
    assert icu
    for occ in icu:
        assert occ.prerequisite_rotation_ids == ("fmed", "emergency_medicine")
        assert occ.earliest_start_week == 5
        legal = legal_starts(occ, residents[occ.resident_id], rotation, instance.calendar)
        assert 1 not in legal
        assert min(legal) >= 2


def test_pgy1_emergency_follows_fmed() -> None:
    instance = sample_instance()
    occs = [
        occ
        for occ in expand_occurrences(instance)
        if occ.rotation_id == "emergency_medicine" and occ.pgy == 1
    ]
    assert occs
    for occ in occs:
        assert occ.prerequisite_rotation_ids == ("fmed",)


def test_manual_clinic_block_replaces_elective_at_fixed_start() -> None:
    instance = sample_instance()
    raw = instance.model_dump(mode="json")
    raw["manual_clinic_blocks"] = [
        {
            "resident_id": "resident-001",
            "rotation_id": "clinic",
            "start_week": 1,
            "duration_weeks": 2,
            "replaces_rotation_id": "elective",
        }
    ]
    instance = type(instance).model_validate(raw)
    resident_occurrences = [
        occurrence
        for occurrence in expand_occurrences(instance)
        if occurrence.resident_id == "resident-001"
    ]
    manual = next(
        occurrence
        for occurrence in resident_occurrences
        if occurrence.fixed_start_week is not None
    )

    assert manual.rotation_id == "clinic"
    assert manual.duration_weeks == 2
    assert manual.fixed_start_week == 1
    assert not any(
        occurrence.rotation_id == "elective"
        and occurrence.group_id == occurrence.key
        for occurrence in resident_occurrences
    )
    resident = next(
        item for item in instance.residents if item.id == manual.resident_id
    )
    assert legal_starts(
        manual,
        resident,
        instance.rotation("clinic"),
        instance.calendar,
    ) == [1]


def test_manual_clinic_block_uses_unallocated_time_at_fixed_start() -> None:
    instance = sample_instance()
    raw = instance.model_dump(mode="json")
    pgy1 = next(curriculum for curriculum in raw["requirements"] if curriculum["pgy"] == 1)
    pgy1["blocks"] = [
        block
        for block in pgy1["blocks"]
        if not (
            block["rotation_id"] == "night_float"
            and block["duration_weeks"] == 2
        )
    ]
    raw["manual_clinic_blocks"] = [
        {
            "resident_id": "resident-001",
            "rotation_id": "clinic",
            "start_week": 1,
            "duration_weeks": 2,
            "replaces_rotation_id": None,
        }
    ]
    instance = type(instance).model_validate(raw)

    occurrences = [
        occurrence
        for occurrence in expand_occurrences(instance)
        if occurrence.resident_id == "resident-001"
    ]
    manual = next(occurrence for occurrence in occurrences if "manual-clinic" in occurrence.key)

    assert manual.fixed_start_week == 1
    assert sum(occurrence.duration_weeks for occurrence in occurrences) == 52
    assert any(occurrence.elective for occurrence in occurrences)


def _named_elective_shape(instance, pgy: int = 1) -> tuple[str, str, int, str]:
    """Return one (resident, service, duration) take the sample supports."""
    resident = next(item for item in instance.residents if item.pgy == pgy)
    inventory = instance.direct_elective_block_counts_for_pgy(pgy)
    for duration in sorted(inventory):
        options = instance.elective_options_for(pgy, duration)
        if not options:
            continue
        direct_id = next(
            block.rotation_id
            for block in instance.curriculum_for(pgy).blocks
            if block.duration_weeks == duration
            and instance.rotation(block.rotation_id).kind is RotationKind.ELECTIVE
        )
        return resident.id, options[0].id, duration, direct_id
    raise AssertionError("sample has no placeable elective inventory")


def test_named_elective_take_replaces_direct_elective_block() -> None:
    instance = sample_instance()
    resident_id, service_id, duration, direct_id = _named_elective_shape(instance)
    raw = instance.model_dump(mode="json")
    raw["resident_rotation_overrides"] = [
        {
            "resident_id": resident_id,
            "rotation_id": service_id,
            "duration_weeks": duration,
            "elective": True,
            "replaces_rotation_id": direct_id,
        }
    ]
    instance = type(instance).model_validate(raw)
    occurrences = [
        occurrence
        for occurrence in expand_occurrences(instance)
        if occurrence.resident_id == resident_id
    ]
    take = next(occurrence for occurrence in occurrences if "resident-override" in occurrence.key)

    assert take.rotation_id == service_id
    assert take.elective
    assert not take.preference_managed
    assert take.duration_weeks == duration
    assert not any(
        occurrence.rotation_id == direct_id
        and occurrence.group_id == occurrence.key
        for occurrence in occurrences
    )


def test_named_elective_take_backfills_a_waiver_hole() -> None:
    instance = sample_instance()
    resident_id, service_id, duration, direct_id = _named_elective_shape(instance)
    raw = instance.model_dump(mode="json")
    raw["resident_rotation_waivers"] = [
        {
            "resident_id": resident_id,
            "rotation_id": direct_id,
            "duration_weeks": duration,
        }
    ]
    raw["resident_rotation_overrides"] = [
        {
            "resident_id": resident_id,
            "rotation_id": service_id,
            "duration_weeks": duration,
            "elective": True,
            "replaces_rotation_id": None,
        }
    ]
    instance = type(instance).model_validate(raw)

    assert instance.resident_unallocated_weeks(resident_id) == 0
    occurrences = [
        occurrence
        for occurrence in expand_occurrences(instance)
        if occurrence.resident_id == resident_id
    ]
    assert sum(occurrence.duration_weeks for occurrence in occurrences) == 52


def test_named_elective_take_rejects_ineligible_services() -> None:
    instance = sample_instance()
    resident_id, service_id, duration, _direct_id = _named_elective_shape(instance)
    raw = instance.model_dump(mode="json")
    raw["resident_rotation_overrides"] = [
        {
            "resident_id": resident_id,
            "rotation_id": "clinic",
            "duration_weeks": duration,
            "elective": True,
            "replaces_rotation_id": None,
        }
    ]
    with pytest.raises(ValidationError, match="can only take"):
        type(instance).model_validate(raw)

    raw["resident_rotation_overrides"] = [
        {
            "resident_id": resident_id,
            "rotation_id": service_id,
            "duration_weeks": duration,
            "elective": True,
            "group_instance_id": "grouped",
        }
    ]
    with pytest.raises(ValidationError, match="cannot group an elective take"):
        type(instance).model_validate(raw)


def test_clinic_exemption_can_fund_a_fixed_manual_block() -> None:
    from ortools.sat.python import cp_model

    instance = sample_instance()
    raw = instance.model_dump(mode="json")
    raw["resident_rotation_waivers"] = [
        {
            "resident_id": "resident-001",
            "rotation_id": "clinic",
            "duration_weeks": 2,
        }
    ]
    raw["manual_clinic_blocks"] = [
        {
            "resident_id": "resident-001",
            "rotation_id": "clinic",
            "start_week": 1,
            "duration_weeks": 2,
            "replaces_rotation_id": None,
        }
    ]
    instance = type(instance).model_validate(raw)

    problem = compile_problem(instance, instance.solver, cp_model)
    manual = next(
        occurrence
        for occurrence in problem.context.occurrences
        if occurrence.resident_id == "resident-001" and "manual-clinic" in occurrence.key
    )

    assert manual.fixed_start_week == 1
    assert problem.context.starts[manual.key] == (1,)


def test_resident_mandatory_override_adds_placeable_block_and_consumes_elective() -> None:
    instance = sample_instance()
    raw = instance.model_dump(mode="json")
    raw["resident_rotation_overrides"] = [
        {
            "resident_id": "resident-001",
            "rotation_id": "night_float",
            "duration_weeks": 2,
            "replaces_rotation_id": "elective",
        }
    ]
    instance = type(instance).model_validate(raw)

    occurrences = [
        occurrence
        for occurrence in expand_occurrences(instance)
        if occurrence.resident_id == "resident-001"
    ]

    assert sum(
        occurrence.rotation_id == "night_float" for occurrence in occurrences
    ) == 2
    assert not any(
        occurrence.rotation_id == "elective"
        and occurrence.group_id == occurrence.key
        for occurrence in occurrences
    )
def test_engine_does_not_hardcode_rotation_ids() -> None:
    banned = ("gyn_ob", "night_float", "icu", "emergency_medicine")
    for path in ENGINE_DIR.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for token in banned:
            assert f'"{token}"' not in text, f"{path.name} hardcodes {token!r}"
            assert f"'{token}'" not in text, f"{path.name} hardcodes {token!r}"


def test_individual_day_off_is_removed_from_clinic_model() -> None:
    from ortools.sat.python import cp_model

    instance = sample_instance()
    resident = instance.residents[0]
    tuesday_off = instance.calendar.first_week_start + timedelta(weeks=10, days=1)
    residents = [
        resident.model_copy(update={"days_off": [tuesday_off]}) if item.id == resident.id else item
        for item in instance.residents
    ]
    instance = instance.model_copy(update={"residents": residents})

    problem = compile_problem(instance, instance.solver, cp_model)
    entries = problem.clinic.in_clinic.get((resident.id, 11), [])

    assert entries
    assert not any(weekday is Weekday.TUESDAY for _keys, weekday, _session, _lit in entries)
    assert any(weekday is Weekday.MONDAY for _keys, weekday, _session, _lit in entries)


def test_academic_override_moves_clinic_model_exclusion_for_that_week() -> None:
    from ortools.sat.python import cp_model

    instance = sample_instance()
    raw = instance.model_dump(mode="json")
    raw["academic_half_day_overrides"] = [
        {
            "week": 11,
            "weekday": Weekday.TUESDAY.value,
            "session": Session.MORNING.value,
        }
    ]
    # Moving Academic frees Wednesday PM, but a clinic must operate then
    # before the model can use it as a resident clinic session.
    raw["clinic_policy"]["sites"][1]["half_days"].append(
        {"weekday": "wednesday", "session": "afternoon", "attendings": 4}
    )
    instance = type(instance).model_validate(raw)

    problem = compile_problem(instance, instance.solver, cp_model)
    week_entries = [
        entry
        for (_resident_id, week), entries in problem.clinic.in_clinic.items()
        if week == 11
        for entry in entries
    ]

    assert week_entries
    assert not any(
        weekday is Weekday.TUESDAY and session is Session.MORNING
        for _keys, weekday, session, _lit in week_entries
    )
    assert any(
        weekday is Weekday.WEDNESDAY and session is Session.AFTERNOON
        for _keys, weekday, session, _lit in week_entries
    )


def test_reference_schedule_adds_stability_to_the_objective() -> None:
    from ortools.sat.python import cp_model

    from rbs.models.enums import SolverEngineName
    from rbs.models.schedule import AssignedClinic, Assignment, Schedule, ScheduleMeta

    instance = sample_instance().revised(lock_through_today=True)
    resident = instance.residents[0]
    reference = Schedule(
        meta=ScheduleMeta(
            academic_year=instance.academic_year,
            engine=SolverEngineName.CP_SAT,
            status=SolverStatus.FEASIBLE,
        ),
        assignments=[
            Assignment(
                resident_id=resident.id,
                rotation_id="fmed",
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

    problem = compile_problem(
        instance,
        instance.solver,
        cp_model,
        reference_schedule=reference,
    )

    assert problem.reference_schedule is reference
    assert problem.clinic.has_objective
    assert problem.clinic.stability_comparisons > 1


def test_cp_sat_draft_covers_the_year(draft) -> None:
    instance, schedule = draft
    assert schedule.meta.status in {SolverStatus.OPTIMAL, SolverStatus.FEASIBLE}
    assert schedule.unassigned == []
    assert not schedule.is_empty()

    weeks = {str(week) for week in range(1, 53)}
    for resident in instance.residents:
        grid = schedule.week_grid[resident.id]
        assert set(grid) == weeks


def test_cp_sat_resolve_preserves_the_existing_draft(draft) -> None:
    from rbs.solver.reference import (
        changed_resident_weeks,
        reference_clinic_half_days,
        reference_clinic_sites,
    )

    instance, reference = draft
    tuned = instance.revised(
        solver=instance.solver.model_copy(
            update={
                "time_limit_seconds": 10,
                "solve_attempts": 1,
                "random_seed": 1,
            }
        )
    )

    schedule = get_engine("cp_sat").solve(
        tuned,
        options=tuned.solver,
        reference_schedule=reference,
    )

    # Stability is a soft objective under a wall-clock budget, not a hard
    # constraint. CP-SAT is an anytime solver: it stops when the clock runs out,
    # never proving optimality, so an equally good solution that nudges a few
    # placements is a legitimate answer - and the less CPU the machine can spare,
    # the less the search converges. Demanding *exact* preservation made this
    # test fail about half the time, on both this branch and main, for a single
    # moved half-day out of ~1700. What is worth asserting is that re-solving
    # does not scramble the draft.
    assert not schedule.is_empty()
    changed_weeks, compared_weeks = changed_resident_weeks(tuned, reference, schedule)
    assert compared_weeks == 1248
    _assert_preserved("resident-week placements", changed_weeks, compared_weeks, BLOCK_STABILITY)
    assert any("1248 existing resident-week placements" in note for note in schedule.meta.notes)

    _assert_set_preserved(
        "half-days",
        reference_clinic_half_days(tuned, reference),
        reference_clinic_half_days(tuned, schedule),
    )
    _assert_set_preserved(
        "sites",
        reference_clinic_sites(tuned, reference),
        reference_clinic_sites(tuned, schedule),
    )


#: Below these the re-solve has scrambled the draft rather than nudged it.
#:
#: These are deliberately loose. The draft this is measured against is itself a
#: fresh anytime solve, so it is sometimes a mediocre schedule - and re-solving
#: then legitimately finds a better one and moves a good deal. That is the
#: solver working, not a stability regression, so the bound has to sit below it.
#: What these still catch is the failure that matters: a stability objective
#: that has stopped working at all, which moves most placements rather than a
#: few percent of them.
BLOCK_STABILITY = 0.90
CLINIC_STABILITY = 0.90


def _assert_preserved(what: str, moved: int, total: int, floor: float) -> None:
    """Fail with the size of the drift, not an unreadable diff."""
    preserved = 1 - moved / max(total, 1)
    assert preserved >= floor, (
        f"re-solving moved {moved} of {total} {what} "
        f"({preserved:.1%} preserved, expected at least {floor:.0%}). "
        "Drift this large usually means the solver had too little CPU to "
        "converge rather than a stability regression."
    )


def _assert_set_preserved(what: str, before, after) -> None:
    if isinstance(before, dict):
        keys = set(before) | set(after)
        moved = sum(1 for key in keys if before.get(key) != after.get(key))
        total = len(keys)
    else:
        moved = len(set(before) ^ set(after))
        total = max(len(set(before)), 1)
    _assert_preserved(f"clinic {what}", moved, total, CLINIC_STABILITY)


def test_cp_sat_honors_locks(draft) -> None:
    instance, schedule = draft
    assert schedule.meta.status in {SolverStatus.OPTIMAL, SolverStatus.FEASIBLE}
    for lock in instance.locks:
        for week in lock.weeks:
            assert schedule.week_grid[lock.resident_id][str(week)] == lock.rotation_id


def test_cp_sat_omits_clinic_for_no_clinic_rotations(draft) -> None:
    instance, schedule = draft
    rotations = {rotation.id: rotation for rotation in instance.rotations}

    for assignment in schedule.assignments:
        if rotations[assignment.rotation_id].clinic_hours_disabled:
            assert assignment.clinic_slots == []


def test_cp_sat_pins_inpatient_peds_metro_clinic_time_and_site(draft) -> None:
    instance, schedule = draft
    metro_assignments = [
        assignment
        for assignment in schedule.assignments
        if assignment.rotation_id == "inpatient_peds_metro"
    ]

    assert metro_assignments
    residents = instance.residents_by_id
    for assignment in metro_assignments:
        vacation = set(residents[assignment.resident_id].vacation_weeks)
        for week in assignment.weeks:
            slots = {
                (slot.weekday, slot.session, slot.site)
                for slot in assignment.clinic_slots
                if slot.week == week
            }
            if week in vacation:
                assert slots == set()
                continue
            expected = {
                (Weekday.FRIDAY, Session.MORNING, "maple"),
                (Weekday.FRIDAY, Session.AFTERNOON, "cedar"),
            }
            day = instance.calendar.first_week_start + timedelta(weeks=week - 1, days=4)
            assert slots == {
                (weekday, session, site) for weekday, session, site in expected
                if not instance.clinic_policy.is_site_closed(site, day)
                and not instance.is_academic_half_day(week, weekday, session)
            }


def test_resident_half_day_is_modeled_on_non_away_rotations_only() -> None:
    from ortools.sat.python import cp_model

    instance = sample_instance()
    resident = instance.residents[0].model_copy(
        update={
            "clinic_half_days": [
                ResidentClinicHalfDay(
                    weekday=Weekday.TUESDAY,
                    session=Session.MORNING,
                    sites=[instance.clinic_policy.primary_site_id],
                )
            ]
        }
    )
    residents = [
        resident if item.id == resident.id else item
        for item in instance.residents
    ]
    instance = SchedulerInput.model_validate(
        instance.model_copy(update={"residents": residents}).model_dump(mode="json")
    )
    problem = compile_problem(instance, instance.solver, cp_model)
    icu_keys = {
        occurrence.key
        for occurrence in problem.context.occurrences
        if occurrence.resident_id == resident.id and occurrence.rotation_id == "icu"
    }
    assert icu_keys
    assert any(
        not icu_keys.isdisjoint(keys)
        and weekday is Weekday.TUESDAY
        and session is Session.MORNING
        for entries in problem.clinic.in_clinic.values()
        for keys, weekday, session, _lit in entries
    )

    away_icu = instance.rotation("icu").model_copy(update={"away": True})
    rotations = [
        away_icu if rotation.id == away_icu.id else rotation
        for rotation in instance.rotations
    ]
    away_instance = instance.revised(rotations=rotations)
    away_problem = compile_problem(away_instance, away_instance.solver, cp_model)
    away_icu_keys = {
        occurrence.key
        for occurrence in away_problem.context.occurrences
        if occurrence.resident_id == resident.id and occurrence.rotation_id == "icu"
    }
    assert not any(
        not away_icu_keys.isdisjoint(keys)
        for entries in away_problem.clinic.in_clinic.values()
        for keys, _weekday, _session, _lit in entries
    )


def test_cp_sat_vacation_only_on_vacationable(draft) -> None:
    instance, schedule = draft
    assert schedule.meta.status in {SolverStatus.OPTIMAL, SolverStatus.FEASIBLE}
    for resident in instance.residents:
        for week in resident.vacation_weeks:
            assignment = next(
                item
                for item in schedule.assignments
                if item.resident_id == resident.id and week in item.weeks
            )
            assert assignment.block_duration_weeks is not None
            block = instance.rotation(assignment.rotation_id).block_config(
                resident.pgy,
                assignment.block_duration_weeks,
            )
            assert block.vacation.allowed, (resident.id, week, assignment.rotation_id)


def test_cp_sat_respects_catalog_capacity_and_rotation_grouping(draft) -> None:
    instance, schedule = draft
    assert schedule.meta.status in {SolverStatus.OPTIMAL, SolverStatus.FEASIBLE}
    pgy_of = {resident.id: resident.pgy for resident in instance.residents}
    by_week_rotation: dict[tuple[int, str], set[str]] = defaultdict(set)
    for assignment in schedule.assignments:
        for week in assignment.weeks:
            by_week_rotation[week, assignment.rotation_id].add(assignment.resident_id)

    for rotation in instance.rotations:
        for week in range(1, instance.calendar.weeks + 1):
            present = by_week_rotation.get((week, rotation.id), set())
            if rotation.capacity.min_concurrent is not None:
                assert len(present) >= rotation.capacity.min_concurrent, (rotation.id, week)
            if rotation.capacity.max_concurrent is not None:
                assert len(present) <= rotation.capacity.max_concurrent, (rotation.id, week)
            by_pgy: dict[int, int] = defaultdict(int)
            for resident_id in present:
                by_pgy[pgy_of[resident_id]] += 1
            for rule in rotation.pgy_rules:
                if rule.min_concurrent is not None:
                    assert by_pgy[rule.pgy] >= rule.min_concurrent, (
                        rotation.id,
                        week,
                        rule.pgy,
                    )
                if rule.max_concurrent is not None:
                    assert by_pgy[rule.pgy] <= rule.max_concurrent, (
                        rotation.id,
                        week,
                        rule.pgy,
                    )

    for resident in instance.residents:
        if resident.pgy not in {1, 2}:
            continue
        gyn = next(
            item
            for item in schedule.assignments
            if item.resident_id == resident.id and item.rotation_id == "outpatient_gyn"
        )
        labor_and_delivery = next(
            item
            for item in schedule.assignments
            if item.resident_id == resident.id and item.rotation_id == "inpatient_ld"
        )
        if resident.pgy == 1:
            assert gyn.end_week + 1 == labor_and_delivery.start_week
        else:
            assert labor_and_delivery.end_week + 1 == gyn.start_week


def test_cp_sat_unique_clinic_slots(draft) -> None:
    instance, schedule = draft
    assert schedule.meta.status in {SolverStatus.OPTIMAL, SolverStatus.FEASIBLE}
    unique_ids = {
        rotation.id for rotation in instance.rotations if rotation.kind is RotationKind.FMED
    }
    by_week: dict[tuple[str, int], list] = defaultdict(list)
    for assignment in schedule.assignments:
        if assignment.rotation_id not in unique_ids:
            continue
        assert assignment.kind is RotationKind.FMED
        assert assignment.clinic_slots
        key = (assignment.clinic_slots[0].weekday, assignment.clinic_slots[0].session)
        for week in assignment.weeks:
            by_week[assignment.rotation_id, week].append(key)
    for (rotation_id, week), slots in by_week.items():
        assert len(slots) == len(set(slots)), (rotation_id, week)


def _fmed_clinic_concurrency_status(
    *,
    maximum: int | None,
    maximum_by_pgy: dict[int, int],
    pgys: list[int],
    selected_slot_indexes: list[int],
):
    from ortools.sat.python import cp_model

    raw = unconfigured_sample_instance().model_dump(mode="json")
    fmed = next(rotation for rotation in raw["rotations"] if rotation["id"] == "fmed")
    fmed["clinic"]["max_concurrent"] = maximum
    fmed["clinic"]["max_concurrent_by_pgy"] = maximum_by_pgy
    instance = SchedulerInput.model_validate(raw)
    model = cp_model.CpModel()
    occurrences = []
    starts = {}
    placements = {}
    by_resident = defaultdict(list)
    residents = {}
    used_resident_ids: set[str] = set()

    for index, pgy in enumerate(pgys):
        resident = next(
            resident
            for resident in instance.residents
            if resident.pgy == pgy and resident.id not in used_resident_ids
        )
        used_resident_ids.add(resident.id)
        occurrence = Occurrence(
            key=f"fmed-concurrency-{index}",
            resident_id=resident.id,
            pgy=pgy,
            rotation_id="fmed",
            duration_weeks=1,
            group_id=f"fmed-concurrency-{index}",
        )
        present = model.NewBoolVar(f"present-{index}")
        model.Add(present == 1)
        occurrences.append(occurrence)
        starts[occurrence.key] = (1,)
        placements[occurrence.key, 1] = present
        by_resident[resident.id].append(occurrence)
        residents[resident.id] = resident

    context = PlanningContext(
        model=model,
        instance=instance,
        options=instance.solver,
        residents=residents,
        rotations=instance.rotations_by_id,
        occurrences=occurrences,
        weeks=(1,),
        starts=starts,
        placements=placements,
        by_resident=dict(by_resident),
        by_rotation={"fmed": occurrences},
    )
    decisions = fmed_kind.unique_clinic(context)
    for occurrence, selected_index in zip(
        occurrences,
        selected_slot_indexes,
        strict=True,
    ):
        model.Add(decisions[occurrence.key].selected[selected_index] == 1)

    return cp_model.CpSolver().Solve(model)


@pytest.mark.solve
def test_cp_sat_fmed_clinic_concurrency_is_configurable_by_total_and_pgy() -> None:
    from ortools.sat.python import cp_model

    assert _fmed_clinic_concurrency_status(
        maximum=2,
        maximum_by_pgy={},
        pgys=[1, 2],
        selected_slot_indexes=[0, 0],
    ) in {cp_model.FEASIBLE, cp_model.OPTIMAL}
    assert (
        _fmed_clinic_concurrency_status(
            maximum=2,
            maximum_by_pgy={},
            pgys=[1, 1, 2],
            selected_slot_indexes=[0, 0, 0],
        )
        == cp_model.INFEASIBLE
    )
    assert (
        _fmed_clinic_concurrency_status(
            maximum=3,
            maximum_by_pgy={1: 1},
            pgys=[1, 1, 2],
            selected_slot_indexes=[0, 0, 1],
        )
        == cp_model.INFEASIBLE
    )
    assert _fmed_clinic_concurrency_status(
        maximum=3,
        maximum_by_pgy={1: 2},
        pgys=[1, 1, 2],
        selected_slot_indexes=[0, 0, 1],
    ) in {cp_model.FEASIBLE, cp_model.OPTIMAL}


def test_cp_sat_honors_block_sequencing(draft) -> None:
    instance, schedule = draft
    assert schedule.meta.status in {SolverStatus.OPTIMAL, SolverStatus.FEASIBLE}
    for resident in instance.residents:
        grid = schedule.week_grid[resident.id]
        weeks_by_rotation: dict[str, list[int]] = defaultdict(list)
        for week in range(1, instance.calendar.weeks + 1):
            weeks_by_rotation[grid[str(week)]].append(week)
        for rotation in instance.rotations:
            try:
                rule = rotation.pgy_rule(resident.pgy)
            except KeyError:
                continue
            this_weeks = weeks_by_rotation.get(rotation.id, [])
            if not this_weeks:
                continue
            if rule.earliest_start_week:
                assert min(this_weeks) >= rule.earliest_start_week, resident.id
            for pred in rule.prerequisite_rotation_ids:
                pred_weeks = weeks_by_rotation.get(pred, [])
                assert pred_weeks, (resident.id, rotation.id, pred)
                runs = _contiguous_runs(pred_weeks)
                assert any(max(run) < min(this_weeks) for run in runs), (
                    resident.id,
                    pred,
                    rotation.id,
                )


def test_cp_sat_consecutive_rotation_caps(draft) -> None:
    instance, schedule = draft
    assert schedule.meta.status in {SolverStatus.OPTIMAL, SolverStatus.FEASIBLE}
    for resident in instance.residents:
        grid = schedule.week_grid[resident.id]
        by_rotation: dict[str, list[int]] = defaultdict(list)
        for week in range(1, instance.calendar.weeks + 1):
            by_rotation[grid[str(week)]].append(week)
        for rotation in instance.rotations:
            if rotation.max_consecutive_weeks is None:
                continue
            weeks = by_rotation.get(rotation.id, [])
            if not weeks:
                continue
            longest = max(len(run) for run in _contiguous_runs(weeks))
            assert longest <= rotation.max_consecutive_weeks, (resident.id, rotation.id, longest)


@pytest.mark.solve
def test_cp_sat_enforces_rotation_and_pgy_maximum_total_weeks() -> None:
    from ortools.sat.python import cp_model

    def solve_with_seven_limited_blocks(
        maximum: int | None,
        *,
        pgy_maximum: int | None = None,
    ) -> int:
        instance = _total_week_limit_instance(
            maximum,
            pgy_max_total_weeks=pgy_maximum,
        )
        problem = compile_problem(instance, instance.solver, cp_model)
        limited = [
            occurrence
            for occurrence in problem.context.occurrences
            if occurrence.rotation_id == "limited_elective"
        ]
        for occurrence in limited[:7]:
            problem.context.model.Add(
                sum(
                    problem.context.placements[occurrence.key, start]
                    for start in problem.context.starts[occurrence.key]
                )
                == 1
            )
        solver = cp_model.CpSolver()
        return solver.Solve(problem.context.model)

    assert solve_with_seven_limited_blocks(None) == cp_model.OPTIMAL
    assert solve_with_seven_limited_blocks(12) == cp_model.INFEASIBLE
    assert (
        solve_with_seven_limited_blocks(None, pgy_maximum=12)
        == cp_model.INFEASIBLE
    )


def _contiguous_runs(weeks: list[int]) -> list[list[int]]:
    ordered = sorted(weeks)
    runs: list[list[int]] = []
    run: list[int] = []
    for week in ordered:
        if run and week != run[-1] + 1:
            runs.append(run)
            run = []
        run.append(week)
    if run:
        runs.append(run)
    return runs


def test_clinic_kind_has_one_admin_half_day(draft) -> None:
    instance, schedule = draft
    policy = instance.clinic_policy
    clinic_ids = {
        rotation.id for rotation in instance.rotations if rotation.kind is RotationKind.CLINIC
    }
    clinic_rows = [row for row in schedule.assignments if row.rotation_id in clinic_ids]
    assert clinic_rows
    for row in clinic_rows:
        assert row.kind is RotationKind.CLINIC
        admins = [slot for slot in row.clinic_slots if slot.admin]
        assert admins, row.resident_id
        admin_days = {(slot.weekday, slot.session) for slot in admins}
        assert len(admin_days) == 1, row.resident_id
        admin = admins[0]
        assert not policy.is_academic(ClinicSlot(weekday=admin.weekday, session=admin.session))


def test_overlay_clinic_is_not_academic(draft) -> None:
    instance, schedule = draft
    policy = instance.clinic_policy
    seen = 0
    for row in schedule.assignments:
        if row.kind is RotationKind.CLINIC:
            continue
        for slot in row.clinic_slots:
            seen += 1
            assert not slot.admin
            assert not policy.is_academic(ClinicSlot(weekday=slot.weekday, session=slot.session))
            assert (slot.weekday, slot.session) != (Weekday.WEDNESDAY, Session.AFTERNOON)
    assert seen > 0


def test_solver_objective_and_final_metrics_are_separate(draft) -> None:
    instance, schedule = draft
    assert schedule.meta.status in {SolverStatus.OPTIMAL, SolverStatus.FEASIBLE}
    assert schedule.meta.solver_objective is not None
    peak, total = attending_load(
        instance,
        schedule,
        site=instance.clinic_policy.primary_site_id,
    )
    assert schedule.meta.metrics.primary_site_attending_sessions == total
    assert peak >= 1
    assert total >= peak
    assert any("attending-sessions" in note for note in schedule.meta.notes)
    if schedule.meta.solver_status is SolverStatus.OPTIMAL and schedule.meta.postprocessed:
        assert schedule.meta.status is SolverStatus.FEASIBLE


def test_site_capacity_and_windows(draft) -> None:
    instance, schedule = draft
    policy = instance.clinic_policy
    board = occupancy(instance, schedule)
    secondary_id = _secondary_site_id(instance)
    for week in range(1, instance.calendar.weeks + 1):
        for weekday in Weekday:
            for session in Session:
                people = board.get((week, weekday, session), [])
                assigned = [
                    person
                    for person in people
                    if occupant_site(person) == secondary_id
                ]
                assert len(assigned) <= policy.max_capacity(
                    secondary_id,
                    weekday,
                    session,
                ), (week, weekday, session)


def test_residents_follow_configured_secondary_clinic_target(draft) -> None:
    instance, schedule = draft
    policy = instance.clinic_policy
    secondary_id = _secondary_site_id(instance)
    board = occupancy(instance, schedule)

    def flex(person, week: int) -> bool:
        rotation_id = schedule.week_grid[person.resident_id][str(week)]
        rule = instance.rotation(rotation_id).clinic
        if rule is None or not rule.slots:
            return True
        return any(
            secondary_id in policy.resolve_site_ids(slot.sites)
            and policy.primary_site_id in policy.resolve_site_ids(slot.sites)
            for slot in rule.slots
        )

    by_resident: dict[str, list] = defaultdict(list)
    for (week, _weekday, _session), people in board.items():
        for person in people:
            if person.admin or not flex(person, week):
                continue
            by_resident[person.resident_id].append(occupant_site(person))
    all_sites = [site for sites in by_resident.values() for site in sites]
    assert all_sites
    target = policy.allocation(secondary_id).target_fraction
    overall = sum(1 for site in all_sites if site == secondary_id) / len(all_sites)
    assert target - 0.10 <= overall <= target + 0.10, overall
    for resident in instance.residents:
        sites = by_resident.get(resident.id, [])
        if len(sites) < 16:
            continue
        share = sum(1 for site in sites if site == secondary_id) / len(sites)
        assert target - 0.13 <= share <= target + 0.13, (
            resident.id,
            share,
            len(sites),
        )


def test_secondary_clinic_is_spread_across_weeks(draft) -> None:
    instance, schedule = draft
    secondary_id = _secondary_site_id(instance)
    by_week: dict[int, int] = defaultdict(int)
    for row in schedule.assignments:
        for slot in row.clinic_slots:
            if slot.admin or slot.site != secondary_id:
                continue
            if slot.week is None:
                continue
            by_week[slot.week] += 1
    first = sum(by_week[week] for week in range(1, 27))
    second = sum(by_week[week] for week in range(27, 53))
    total = first + second
    assert total > 0
    if total >= 40:
        assert first <= total * 0.65, (first, second, total)
        assert second <= total * 0.65, (first, second, total)


def test_primary_weekly_attending_metrics_match_final_schedule(draft) -> None:
    instance, schedule = draft
    weekly = weekly_attending_sessions(
        instance,
        schedule,
        site=instance.clinic_policy.primary_site_id,
    )
    loaded = [weekly[week] for week in range(1, instance.calendar.weeks + 1) if weekly[week] > 0]
    assert loaded
    metrics = schedule.meta.metrics
    assert metrics.primary_site_weekly_min == min(loaded)
    assert metrics.primary_site_weekly_max == max(loaded)
    assert metrics.primary_site_weekly_spread == max(loaded) - min(loaded)
    assert any("attending-sessions per week" in note for note in schedule.meta.notes)


def test_secondary_clinic_windows_are_evenly_loaded(draft) -> None:
    instance, schedule = draft
    board = occupancy(instance, schedule)
    secondary_id = _secondary_site_id(instance)
    totals = []
    for slot in instance.clinic_policy.site(secondary_id).half_days:
        count = 0
        for week in range(1, instance.calendar.weeks + 1):
            people = board[(week, slot.weekday, slot.session)]
            count += sum(
                1
                for person in people
                if occupant_site(person) == secondary_id
            )
        totals.append(count)
    total = sum(totals)
    assert total > 0
    if total >= 40:
        for count in totals:
            assert count <= total * 0.55, totals


def test_dedicated_clinic_blocks_are_spread_by_pgy(draft) -> None:
    instance, schedule = draft
    assert schedule.meta.status in {SolverStatus.OPTIMAL, SolverStatus.FEASIBLE}
    pgy_of = {resident.id: resident.pgy for resident in instance.residents}
    vacation = {resident.id: set(resident.vacation_weeks) for resident in instance.residents}
    by_week: dict[int, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    for row in schedule.assignments:
        if row.kind is not RotationKind.CLINIC:
            continue
        for week in row.weeks:
            if week in vacation[row.resident_id]:
                continue
            by_week[pgy_of[row.resident_id]][week] += 1
    for pgy, cohort in instance.cohort_counts().items():
        if cohort == 0:
            continue
        peak = max(by_week[pgy].values()) if by_week[pgy] else 0
        assert peak < cohort, (pgy, peak, cohort)


def test_weekly_clinic_headcount_is_even_across_the_year(draft) -> None:
    instance, schedule = draft
    board = occupancy(instance, schedule)
    by_week: dict[int, set[str]] = defaultdict(set)
    for (week, _weekday, _session), people in board.items():
        for person in people:
            if person.admin:
                continue
            by_week[week].add(person.resident_id)
    counts = [len(by_week[week]) for week in range(1, instance.calendar.weeks + 1)]
    assert max(counts) >= 1
    assert max(counts) - min(counts) <= 8, (min(counts), max(counts), counts[:12])


def test_clinic_load_spreads_across_weekdays(draft) -> None:
    instance, schedule = draft
    board = occupancy(instance, schedule)
    policy = instance.clinic_policy
    by_day = {day: 0 for day in WEEKDAYS_MF}
    for week in range(1, instance.calendar.weeks + 1):
        for weekday in WEEKDAYS_MF:
            for session in Session:
                if is_academic(policy, weekday, session):
                    continue
                by_day[weekday] += clinic_headcount(board[(week, weekday, session)])
    monday = by_day[Weekday.MONDAY]
    later = by_day[Weekday.THURSDAY] + by_day[Weekday.FRIDAY]
    assert later >= monday * 0.4, by_day


def test_busy_clinic_sessions_mix_pgy_years(draft) -> None:
    instance, schedule = draft
    board = occupancy(instance, schedule)
    mixed = 0
    single = 0
    for people in board.values():
        clinic = [person for person in people if not person.admin]
        if len(clinic) < 4:
            continue
        years = {person.pgy for person in clinic}
        if len(years) >= 2:
            mixed += 1
        else:
            single += 1
    assert mixed + single > 0
    assert mixed >= single


@pytest.mark.solve
def test_clinic_block_bounds_hold_every_week() -> None:
    from collections import Counter

    instance = sample_instance()
    solver = instance.solver.model_copy(
        update={
            "time_limit_seconds": 30,
            "random_seed": 1,
            "min_clinic_blocks_per_week": 6,
            "max_clinic_blocks_per_week": 8,
        }
    )
    schedule = get_engine("cp_sat").solve(
        instance.revised(solver=solver),
        options=solver,
    )

    assert not schedule.is_empty()
    on_clinic: Counter = Counter()
    for assignment in schedule.assignments:
        if assignment.kind is RotationKind.CLINIC:
            for week in assignment.weeks:
                on_clinic[week] += 1
    per_week = [on_clinic.get(week, 0) for week in range(1, instance.calendar.weeks + 1)]

    assert min(per_week) >= 6
    assert max(per_week) <= 8
    assert schedule.meta.metrics.clinic_block_weekly_spread <= 2
    assert schedule.meta.metrics.elective_fallback_blocks > 0


def test_clinic_balance_is_automatic_by_default() -> None:
    from rbs.solver.planning import clinic_block_week_band, resolve_clinic_block_band

    instance = sample_instance()

    assert instance.solver.auto_balance_clinic_blocks is True
    assert instance.solver.min_clinic_blocks_per_week is None
    assert instance.solver.max_clinic_blocks_per_week is None

    low, high, automatic = resolve_clinic_block_band(instance, instance.solver)
    assert (low, high) == clinic_block_week_band(instance)
    assert automatic is True


def test_explicit_clinic_bounds_override_the_automatic_band() -> None:
    from rbs.solver.planning import resolve_clinic_block_band

    instance = sample_instance()
    tuned = instance.revised(
        solver=instance.solver.model_copy(update={"max_clinic_blocks_per_week": 9})
    )

    assert resolve_clinic_block_band(tuned, tuned.solver) == (None, 9, False)


def test_disabling_automatic_balance_removes_the_band() -> None:
    from rbs.solver.planning import resolve_clinic_block_band

    instance = sample_instance()
    tuned = instance.revised(
        solver=instance.solver.model_copy(update={"auto_balance_clinic_blocks": False})
    )

    assert resolve_clinic_block_band(tuned, tuned.solver) == (None, None, False)


@pytest.mark.solve
def test_unsatisfiable_automatic_band_is_dropped_rather_than_failing(monkeypatch) -> None:
    import rbs.solver.planning as planning

    instance = sample_instance()
    solver = instance.solver.model_copy(
        update={"time_limit_seconds": 30, "random_seed": 1}
    )
    instance = instance.revised(solver=solver)

    # a floor no curriculum could meet: every resident on Clinic every week
    monkeypatch.setattr(
        planning,
        "clinic_block_week_band",
        lambda _instance: (len(instance.residents), len(instance.residents)),
    )

    schedule = get_engine("cp_sat").solve(instance, options=instance.solver)

    assert not schedule.is_empty()
    assert any("automatic clinic balance" in note.lower() for note in schedule.meta.notes)


def test_objective_weights_survive_a_case_round_trip() -> None:
    instance = sample_instance()
    tuned = instance.revised(
        solver=instance.solver.model_copy(
            update={
                "weights": instance.solver.weights.model_copy(
                    update={"attending_sessions": 17}
                )
            }
        )
    )

    restored = SchedulerInput.model_validate(tuned.model_dump(mode="json"))

    assert restored.solver.weights.attending_sessions == 17
    assert restored.solver.weights.preferred_clinic_slots == (
        instance.solver.weights.preferred_clinic_slots
    )
    assert restored.solver.weights.clinic_block_week_evenness == (
        instance.solver.weights.clinic_block_week_evenness
    )


def test_clinic_block_week_band_matches_the_curriculum() -> None:
    from rbs.solver.planning import clinic_block_week_band

    instance = sample_instance()
    total = sum(
        occurrence.duration_weeks
        for occurrence in expand_occurrences(instance)
        if instance.rotation(occurrence.rotation_id).kind is RotationKind.CLINIC
        and not occurrence.elective_fallback
    )
    low, high = clinic_block_week_band(instance)
    weeks = instance.calendar.weeks

    # the band brackets the average, and the ceiling can always absorb the total
    assert low * weeks <= total <= high * weeks
    assert high - low <= 1


@pytest.mark.solve
def test_suggested_band_keeps_every_week_staffed() -> None:
    from collections import Counter

    from rbs.solver.planning import clinic_block_week_band

    instance = sample_instance()
    low, high = clinic_block_week_band(instance)
    solver = instance.solver.model_copy(
        update={
            "time_limit_seconds": 30,
            "random_seed": 1,
        }
    )
    schedule = get_engine("cp_sat").solve(
        instance.revised(solver=solver),
        options=solver,
    )

    assert not schedule.is_empty()
    on_clinic: Counter = Counter()
    for assignment in schedule.assignments:
        if assignment.kind is RotationKind.CLINIC and not assignment.elective_fallback:
            for week in assignment.weeks:
                on_clinic[week] += 1

    # the final weeks are the ones an attending-minimising objective empties first
    for week in range(1, instance.calendar.weeks + 1):
        assert on_clinic.get(week, 0) >= low, f"week {week} has no Clinic block"


def test_portfolio_plan_splits_the_worker_budget() -> None:
    from rbs.models.instance import SolverConfig
    from rbs.solver.tuning import MIN_WORKERS_PER_ATTEMPT, portfolio_plan

    def plan(workers, attempts):
        return portfolio_plan(SolverConfig(num_workers=workers, solve_attempts=attempts))

    assert plan(12, 3) == (3, 4)
    assert plan(9, 3) == (3, 3)
    assert plan(24, 3) == (3, 8)
    # one attempt keeps the whole budget
    assert plan(12, 1) == (1, 12)
    # never split so thin that an attempt cannot search: 2 workers collapsed
    # 5 of 6 measured runs, so a small budget stays a single solve
    assert plan(8, 3) == (2, 4)
    assert plan(4, 3) == (1, 4)
    assert plan(2, 3) == (1, 2)
    assert plan(1, 3) == (1, 1)
    for workers in range(1, 33):
        attempts, each = plan(workers, 4)
        assert attempts == 1 or each >= MIN_WORKERS_PER_ATTEMPT


@pytest.mark.solve
def test_attempt_rank_prefers_usable_then_lower_objective() -> None:
    from rbs.models.enums import SolverEngineName
    from rbs.solver.core.base import empty_schedule
    from rbs.solver.core.cp_sat import _attempt_rank

    instance = sample_instance()
    blank = empty_schedule(
        instance,
        engine=SolverEngineName.CP_SAT,
        status=SolverStatus.UNKNOWN,
        notes=[],
        wall_time_seconds=1.0,
    )
    options = instance.solver.model_copy(
        update={"time_limit_seconds": 20, "solve_attempts": 1, "random_seed": 1}
    )
    schedule = get_engine("cp_sat").solve(
        instance.revised(solver=options),
        options=options,
    )

    assert _attempt_rank(schedule) < _attempt_rank(blank)


def test_attempt_rank_refuses_an_invalid_attempt_holding_a_better_objective() -> None:
    """Clinic allocation runs per attempt, so one seed can overflow capacity.

    Its objective is still comparable and can be the better one, but the caller
    cannot use a schedule that failed validation: it is reported as ``unknown``
    and refused downstream.
    """
    from rbs.models.enums import SolverEngineName
    from rbs.models.schedule import Assignment, Schedule, ScheduleMeta
    from rbs.solver.core.cp_sat import _attempt_rank

    def attempt(objective: float, errors: list[str]) -> Schedule:
        return Schedule(
            meta=ScheduleMeta(
                academic_year="2026-2027",
                engine=SolverEngineName.CP_SAT,
                status=SolverStatus.UNKNOWN if errors else SolverStatus.FEASIBLE,
                solver_status=SolverStatus.FEASIBLE,
                solver_objective=objective,
                validation_errors=errors,
            ),
            assignments=[
                Assignment(
                    resident_id="resident-001",
                    rotation_id="clinic",
                    start_week=1,
                    end_week=1,
                    weeks=[1],
                )
            ],
        )

    valid = attempt(1_233_681_318.0, [])
    invalid = attempt(
        996_481_423.0,
        ["Hacienda Clinic capacity exceeded: week 22 monday morning (5 capacity points; max 4)"],
    )

    assert _attempt_rank(valid) < _attempt_rank(invalid)
    assert min([invalid, valid], key=_attempt_rank) is valid


def test_portfolio_compiles_once_and_isolates_search_models(monkeypatch) -> None:
    import threading

    from rbs.solver.core import cp_sat
    from rbs.solver.core.base import empty_schedule

    instance = sample_instance()
    options = instance.solver.revised(num_workers=12, solve_attempts=3, random_seed=7)
    compiled = []
    original_protos = []
    attempts = []
    barrier = threading.Barrier(3, timeout=10)

    def compile_once(*args, **kwargs):
        problem = compile_problem(*args, **kwargs)
        compiled.append(problem)
        original_protos.append(str(problem.context.model.Proto()))
        return problem

    def search(self, problem, *, started, workers, seed, deadline):
        assert deadline == 123.0
        model = problem.context.model
        assert str(model.Proto()) == original_protos[0]
        literal = next(iter(problem.context.placements.values()))
        model.Add(literal == seed % 2)
        model.Minimize(problem.clinic.quality_cost)
        assert model.Validate() == ""
        barrier.wait()
        assert len(model.Proto().constraints) == (
            len(compiled[0].context.model.Proto().constraints) + 1
        )
        attempts.append((model, started, workers, seed))
        result = empty_schedule(
            instance, engine=self.name, status=SolverStatus.UNKNOWN, notes=[],
        )
        result.meta.solver_objective = float(seed)
        return result

    monkeypatch.setattr(cp_sat.time, "perf_counter", lambda: 100.0)
    monkeypatch.setattr(cp_sat, "compile_problem", compile_once)
    monkeypatch.setattr(cp_sat.CpSatEngine, "_solve_once", search)
    result = cp_sat.CpSatEngine()._solve_portfolio(
        instance, options=options, reference_schedule=None, deadline=123.0,
    )

    assert len(compiled) == 1
    assert str(compiled[0].context.model.Proto()) == original_protos[0]
    assert len({id(model) for model, *_ in attempts}) == 3
    assert len({started for _, started, _, _ in attempts}) == 1
    assert {workers for _, _, workers, _ in attempts} == {4}
    assert sorted(seed for _, _, _, seed in attempts) == [7, 8, 9]
    assert result.meta.solver_objective == 7


@pytest.mark.solve
def test_portfolio_records_how_the_budget_was_spent() -> None:
    instance = sample_instance()
    tuned = instance.revised(
        solver=instance.solver.model_copy(
            update={
                "time_limit_seconds": 20,
                "num_workers": 12,
                "solve_attempts": 3,
                "random_seed": 1,
            }
        )
    )

    schedule = get_engine("cp_sat").solve(tuned, options=tuned.solver)

    assert not schedule.is_empty()
    assert any("3 concurrent solves" in note for note in schedule.meta.notes)


def test_symmetry_does_not_chain_mandatory_and_elective_fallback_clinic() -> None:
    from ortools.sat.python import cp_model

    from rbs.catalog import blank_instance
    from rbs.models.locks import LockedPlacement
    from rbs.models.resident import Resident
    from rbs.solver.core.compile import compile_problem

    raw = blank_instance().model_dump(mode="json")
    raw["solver"]["auto_balance_clinic_blocks"] = False
    raw["clinic_policy"]["sites"][0]["half_days"] = [
        {"weekday": day, "session": sess, "attendings": 1}
        for day in ("monday", "tuesday", "wednesday", "thursday", "friday")
        for sess in ("morning", "afternoon")
    ]
    raw["residents"] = [
        Resident(id="resident-001", name="Ada Lovelace", pgy=1).model_dump(mode="json")
    ]
    raw["rotations"].extend(
        [
            {
                "id": "elective",
                "code": "ELEC",
                "name": "Elective",
                "kind": "elective",
                "pgy_rules": [{"pgy": 1, "block_configs": [{"duration_weeks": 2}]}],
            },
            {
                "id": "filler_a",
                "code": "FA",
                "name": "Filler A",
                "kind": "standard",
                "pgy_rules": [{"pgy": 1, "block_configs": [{"duration_weeks": 4}]}],
            },
            {
                "id": "filler_b",
                "code": "FB",
                "name": "Filler B",
                "kind": "standard",
                "pgy_rules": [{"pgy": 1, "block_configs": [{"duration_weeks": 4}]}],
            },
        ]
    )
    raw["requirements"] = [
        {
            "pgy": 1,
            "blocks": [
                {"rotation_id": "clinic", "duration_weeks": 2, "count": 1},
                {"rotation_id": "elective", "duration_weeks": 2, "count": 1},
                {"rotation_id": "filler_a", "duration_weeks": 4, "count": 6},
                {"rotation_id": "filler_b", "duration_weeks": 4, "count": 6},
            ],
        }
    ]
    # Lock the elective fallback Clinic earlier (weeks 1-2) than the mandatory Clinic (weeks 3-4).
    raw["locks"] = [
        LockedPlacement(
            resident_id="resident-001",
            rotation_id="clinic",
            elective=True,
            weeks=[1, 2],
            exact_block=True,
        ).model_dump(mode="json"),
        LockedPlacement(
            resident_id="resident-001",
            rotation_id="clinic",
            elective=False,
            weeks=[3, 4],
            exact_block=True,
        ).model_dump(mode="json"),
    ]
    instance = SchedulerInput.model_validate(raw)
    compiled = compile_problem(instance, instance.solver, cp_model)
    solver = cp_model.CpSolver()
    status = solver.Solve(compiled.context.model)
    assert status in {cp_model.OPTIMAL, cp_model.FEASIBLE}


def test_unstaffed_pgy_min_concurrent_does_not_block_and_zero_occurrence_min_fails_fast() -> None:
    from ortools.sat.python import cp_model

    from rbs.catalog import blank_instance
    from rbs.models.enums import RotationKind, SolverEngineName, SolverStatus
    from rbs.models.resident import Resident
    from rbs.models.schedule import Assignment, Schedule, ScheduleMeta
    from rbs.solver.core.compile import ModelBuildError, compile_problem
    from rbs.solver.validation import validate_schedule
    from rbs.training_levels import add_training_level

    base = add_training_level(blank_instance(), code="PGY2", label="PGY 2")
    raw = base.model_dump(mode="json")
    raw["residents"] = [
        Resident(id="resident-001", name="Ada Lovelace", pgy=1).model_dump(mode="json")
    ]
    raw["rotations"].append(
        {
            "id": "filler",
            "code": "FILL",
            "name": "Filler",
            "kind": "standard",
            "pgy_rules": [{"pgy": 1, "block_configs": [{"duration_weeks": 2}]}],
        }
    )
    clinic = next(rot for rot in raw["rotations"] if rot["id"] == "clinic")
    clinic["pgy_rules"].append(
        {"pgy": 2, "min_concurrent": 1, "block_configs": [{"duration_weeks": 2}]}
    )
    raw["requirements"][0]["blocks"] = [
        {"rotation_id": "clinic", "duration_weeks": 2, "count": 13},
        {"rotation_id": "filler", "duration_weeks": 2, "count": 13},
    ]
    instance = SchedulerInput.model_validate(raw)

    # Unstaffed PGY2 min_concurrent=1 must neither fail compile nor fail validation.
    compiled = compile_problem(instance, instance.solver, cp_model)
    assert compiled.context.occurrences
    schedule = Schedule(
        meta=ScheduleMeta(
            academic_year=instance.academic_year,
            engine=SolverEngineName.CP_SAT,
            status=SolverStatus.OPTIMAL,
            solver_status=SolverStatus.OPTIMAL,
        ),
        assignments=[
            Assignment(
                resident_id="resident-001",
                rotation_id="clinic" if idx % 2 == 0 else "filler",
                kind=RotationKind.CLINIC if idx % 2 == 0 else RotationKind.STANDARD,
                start_week=start,
                end_week=start + 1,
                weeks=[start, start + 1],
                block_start_week=start,
                block_duration_weeks=2,
            )
            for idx, start in enumerate(range(1, 53, 2))
        ],
    )
    validation = validate_schedule(instance, schedule, required_clinic_sessions=False)
    assert validation.errors == ()

    # A rotation with zero occurrences and overall min_concurrent=1 must fail fast at readiness
    # and in constraints._capacity even when readiness is bypassed.
    from rbs.solver.readiness import ReadinessResult

    fmed = next(rot for rot in raw["rotations"] if rot["id"] == "fmed")
    fmed["capacity"] = {"min_concurrent": 1}
    impossible = SchedulerInput.model_validate(raw)
    with pytest.raises(ModelBuildError, match="overall minimum of 1"):
        compile_problem(impossible, impossible.solver, cp_model)
    with pytest.raises(ModelBuildError, match="fmed total week 1 has no candidates"):
        compile_problem(impossible, impossible.solver, cp_model, readiness=ReadinessResult())


def test_clinic_min_residents_shortfall_is_warning_and_manual_override_is_scoped() -> None:
    from rbs.catalog import blank_instance
    from rbs.models.enums import RotationKind, Session, SolverEngineName, SolverStatus, Weekday
    from rbs.models.resident import Resident
    from rbs.models.schedule import AssignedClinic, Assignment, Schedule, ScheduleMeta
    from rbs.solver.validation import validate_schedule

    raw = blank_instance().model_dump(mode="json")
    raw["residents"] = [
        Resident(id="resident-001", name="Ada Lovelace", pgy=1).model_dump(mode="json"),
        Resident(id="resident-002", name="Grace Hopper", pgy=1).model_dump(mode="json"),
    ]
    site = raw["clinic_policy"]["sites"][0]
    site["half_days"] = [
        {"weekday": "monday", "session": "morning", "attendings": 1, "min_residents": 1}
    ]
    raw["clinic_policy"]["sites"].append(
        {
            "id": "second",
            "name": "Second Clinic",
            "color": "#28735C",
            "residents_per_attending": 4,
            "half_days": [
                {"weekday": "monday", "session": "morning", "attendings": 1, "min_residents": 0}
            ],
        }
    )
    raw["clinic_policy"]["allocation_rules"] = [
        {"clinic_id": site["id"], "min_percent": 100, "target_percent": 100, "max_percent": 100},
        {"clinic_id": "second", "min_percent": 0, "target_percent": 0, "max_percent": 100},
    ]
    raw["rotations"].append(
        {
            "id": "filler",
            "code": "FILL",
            "name": "Filler",
            "kind": "standard",
            "pgy_rules": [{"pgy": 1, "block_configs": [{"duration_weeks": 2}]}],
        }
    )
    raw["requirements"][0]["blocks"] = [
        {"rotation_id": "clinic", "duration_weeks": 2, "count": 13},
        {"rotation_id": "filler", "duration_weeks": 2, "count": 13},
    ]
    instance = SchedulerInput.model_validate(raw)

    # resident-001 has a manual_override slot at second clinic; resident-002 does not.
    def _assignments(resident_id: str, first_block_slots: list[AssignedClinic]) -> list[Assignment]:
        return [
            Assignment(
                resident_id=resident_id,
                rotation_id="clinic" if idx % 2 == 0 else "filler",
                kind=RotationKind.CLINIC if idx % 2 == 0 else RotationKind.STANDARD,
                start_week=start,
                end_week=start + 1,
                weeks=[start, start + 1],
                block_start_week=start,
                block_duration_weeks=2,
                clinic_slots=first_block_slots if start == 1 else [],
            )
            for idx, start in enumerate(range(1, 53, 2))
        ]

    schedule = Schedule(
        meta=ScheduleMeta(
            academic_year=instance.academic_year,
            engine=SolverEngineName.CP_SAT,
            status=SolverStatus.OPTIMAL,
            solver_status=SolverStatus.OPTIMAL,
        ),
        assignments=[
            *_assignments(
                "resident-001",
                [
                    AssignedClinic(
                        week=1,
                        weekday=Weekday.MONDAY,
                        session=Session.MORNING,
                        site="second",
                        manual_override=True,
                    )
                ],
            ),
            *_assignments(
                "resident-002",
                [
                    AssignedClinic(
                        week=2,
                        weekday=Weekday.MONDAY,
                        session=Session.MORNING,
                        site="second",
                        manual_override=False,
                    )
                ],
            ),
        ],
    )

    result = validate_schedule(instance, schedule, required_clinic_sessions=False)
    assert result.errors == ()
    # Week 2 Mon AM (no manual override) warns about min_residents; week 1 Mon AM is exempted.
    assert any("below minimum capacity: week 2 monday morning" in w for w in result.warnings)
    assert not any("below minimum capacity: week 1 monday morning" in w for w in result.warnings)
    # resident-002 (no manual override) warns about min_percent; resident-001 is exempted.
    assert any(w.startswith("resident-002 has 0/1 clinic sessions") for w in result.warnings)
    assert not any(w.startswith("resident-001 has") for w in result.warnings)


def test_objective_weights_enforce_upper_bound() -> None:
    from pydantic import ValidationError

    from rbs.models.solver_options import ObjectiveWeights

    with pytest.raises(ValidationError):
        ObjectiveWeights(clinic_block_week_evenness=10_000_000)
