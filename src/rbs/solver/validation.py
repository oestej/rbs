from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from rbs.models.instance import SolverProblem
from rbs.models.rotation import RotationBlockConfig
from rbs.models.schedule import Schedule
from rbs.solver.attending_availability import schedule_capacity_view
from rbs.solver.clinic_requirements import missing_required_clinic_sessions
from rbs.solver.validation_assignments import _validate_assignments
from rbs.solver.validation_attendings import _validate_attending_work
from rbs.solver.validation_coverage import (
    _successful_schedule,
    _validate_block_vacation_limits,
    _validate_curriculum,
    _validate_locks,
    _validate_resident_coverage,
    _validate_rotation_capacities,
    _week_rotation_index,
)
from rbs.solver.validation_electives import (
    _validate_anchored_rotation_groups,
    _validate_elective_policies,
    _validate_rotation_groups,
)
from rbs.solver.validation_inherited import InheritedWork
from rbs.solver.validation_placement import (
    _validate_clinics,
    _validate_consecutive,
    _validate_placement_rules,
    _validate_total_weeks,
)


@dataclass(frozen=True)
class ScheduleValidationResult:
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def valid(self) -> bool:
        return not self.errors


def validate_schedule(
    instance: SolverProblem,
    schedule: Schedule,
    *,
    precepting_maximums: bool = True,
    required_clinic_sessions: bool = True,
    required_blocks: bool = True,
) -> ScheduleValidationResult:
    """Validate a schedule through independent identity, block, and clinic rules.

    Capacity at an attending-managed clinic is whatever the schedule's own
    attending work staffs there, on top of hand-entered Precepting Clinic work.
    """
    instance = schedule_capacity_view(instance, schedule)
    errors: list[str] = []
    warnings: list[str] = []
    expected_weeks = set(range(1, instance.calendar.weeks + 1))
    grid = schedule.week_grid
    block_vacations: dict[tuple[str, str, int, int], set[int]] = defaultdict(set)
    block_rules: dict[tuple[str, str, int, int], RotationBlockConfig] = {}

    if schedule.meta.academic_year != instance.academic_year:
        errors.append(
            f"schedule academic year {schedule.meta.academic_year!r} does not match "
            f"instance {instance.academic_year!r}"
        )

    _validate_assignments(
        instance,
        schedule,
        expected_weeks,
        block_vacations,
        block_rules,
        errors,
    )
    _validate_elective_policies(instance, schedule, errors)
    successful = _successful_schedule(schedule)
    if successful and required_blocks:
        _validate_curriculum(instance, schedule, errors)
    if successful and required_clinic_sessions:
        errors.extend(missing_required_clinic_sessions(instance, schedule))
    _validate_resident_coverage(
        instance,
        schedule,
        grid,
        expected_weeks,
        successful,
        errors,
        warnings,
    )
    _validate_locks(instance, schedule, successful, errors)
    by_week_rotation = _week_rotation_index(instance, grid)
    _validate_block_vacation_limits(block_vacations, block_rules, errors)
    _validate_rotation_capacities(
        instance,
        by_week_rotation,
        expected_weeks,
        successful,
        errors,
    )
    _validate_placement_rules(
        instance,
        grid,
        instance.residents_by_id,
        errors,
        successful=successful,
    )
    _validate_rotation_groups(instance, schedule, successful, errors)
    _validate_anchored_rotation_groups(instance, schedule, successful, errors)
    _validate_consecutive(instance, grid, errors)
    _validate_total_weeks(instance, grid, errors)
    _validate_clinics(
        instance,
        schedule,
        errors,
        warnings,
        successful=successful,
    )
    _validate_attending_work(
        instance,
        schedule,
        errors,
        maximums=successful and precepting_maximums,
    )
    return ScheduleValidationResult(tuple(errors), tuple(warnings))


def _validate_working_draft_integrity(
    instance: SolverProblem,
    schedule: Schedule,
    *,
    prior: Schedule | None = None,
) -> ScheduleValidationResult:
    """Validate invariants a later solve cannot safely repair.

    Working drafts may be incomplete and may temporarily violate cohort-wide
    capacity, adjacency, and annual-total constraints. They still have to
    reference this problem's residents, rotations, clinic sites, calendar,
    and viable block definitions.

    ``prior`` is the schedule the draft was edited from. What it already held
    only has to reference this problem, because an input edit may have left it
    outside the current rules (see :mod:`rbs.solver.validation_inherited`).
    Anything else also has to fit them.
    """
    inherited = InheritedWork.of(prior) if prior is not None else None
    errors: list[str] = []
    warnings: list[str] = []
    expected_weeks = set(range(1, instance.calendar.weeks + 1))
    block_vacations: dict[tuple[str, str, int, int], set[int]] = defaultdict(set)
    block_rules: dict[tuple[str, str, int, int], RotationBlockConfig] = {}

    if schedule.meta.academic_year != instance.academic_year:
        errors.append(
            f"schedule academic year {schedule.meta.academic_year!r} does not match "
            f"instance {instance.academic_year!r}"
        )
    _validate_assignments(
        instance,
        schedule,
        expected_weeks,
        block_vacations,
        block_rules,
        errors,
        inherited=inherited,
    )
    _validate_block_vacation_limits(block_vacations, block_rules, errors)
    _validate_elective_policies(instance, schedule, errors, inherited=inherited)
    _validate_resident_coverage(
        instance,
        schedule,
        schedule.week_grid,
        expected_weeks,
        False,
        errors,
        warnings,
    )
    added = (
        schedule
        if inherited is None
        else schedule.model_copy(
            update={
                "assignments": [
                    assignment
                    for assignment in schedule.assignments
                    if not inherited.holds_block(assignment)
                ]
            }
        )
    )
    _validate_placement_rules(
        instance,
        added.week_grid,
        instance.residents_by_id,
        errors,
        successful=False,
    )
    _validate_attending_work(instance, schedule, errors, maximums=False, inherited=inherited)
    return ScheduleValidationResult(tuple(errors), tuple(warnings))


def validate_schedule_or_raise(
    instance: SolverProblem,
    schedule: Schedule,
    *,
    precepting_maximums: bool = True,
    required_clinic_sessions: bool = True,
    required_blocks: bool = True,
) -> None:
    result = validate_schedule(
        instance, schedule, precepting_maximums=precepting_maximums,
        required_clinic_sessions=required_clinic_sessions, required_blocks=required_blocks,
    )
    if result.errors:
        preview = "; ".join(result.errors[:5])
        raise ValueError(f"schedule does not match instance: {preview}")


def validate_persistable_schedule_or_raise(
    instance: SolverProblem,
    schedule: Schedule,
    *,
    prior: Schedule | None = None,
    precepting_maximums: bool = True,
    required_clinic_sessions: bool = True,
    required_blocks: bool = True,
) -> Schedule:
    """Return revalidated output, permitting an explicitly unsolved working draft.

    A manual block edit can temporarily exceed capacity, consecutive-week, or
    annual-total constraints until the next solve rearranges the cohort. The
    draft must remain structurally valid and refer only to data in the current
    academic-year problem. ``prior`` is the schedule a draft was edited from;
    pass the schedule itself when it has no such history to compare against,
    as when it comes from a saved document.
    """
    # ``model_copy(update=...)`` does not run Pydantic validators. A UI edit
    # may therefore hand persistence a Schedule object whose individual
    # fields look valid but whose assignments overlap or whose nested ranges
    # are contradictory. Reparse the wire shape before applying the more
    # permissive working-draft policy so malformed values can never reach a
    # transaction.
    schedule = Schedule.model_validate(schedule.model_dump(mode="json"))

    if schedule.is_working_draft:
        result = _validate_working_draft_integrity(instance, schedule, prior=prior)
        if result.errors:
            preview = "; ".join(result.errors[:5])
            raise ValueError(f"working draft does not match instance: {preview}")
        return schedule
    validate_schedule_or_raise(
        instance, schedule, precepting_maximums=precepting_maximums,
        required_clinic_sessions=required_clinic_sessions, required_blocks=required_blocks,
    )
    return schedule
