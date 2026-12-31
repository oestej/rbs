"""Schedule validation: coverage, locks, vacations, and capacities."""

from __future__ import annotations

from collections import Counter, defaultdict

from rbs.models.elective import PLACEHOLDER_ELECTIVE_ID
from rbs.models.enums import RotationKind, SolverStatus
from rbs.models.instance import SolverProblem
from rbs.models.rotation import RotationBlockConfig
from rbs.models.schedule import Schedule
from rbs.solver.planning import effective_lock_rotation_id


def _successful_schedule(schedule: Schedule) -> bool:
    accepted = {SolverStatus.OPTIMAL, SolverStatus.FEASIBLE}
    return schedule.meta.solver_status in accepted or schedule.meta.status in accepted


def _validate_resident_coverage(
    instance: SolverProblem,
    schedule: Schedule,
    grid: dict[str, dict[str, str]],
    expected_weeks: set[int],
    successful: bool,
    errors: list[str],
    warnings: list[str],
) -> None:
    unassigned = set(schedule.unassigned)
    unknown = unassigned - set(instance.residents_by_id)
    if unknown:
        errors.append(f"unassigned contains unknown residents {sorted(unknown)}")
    for resident_id in instance.residents_by_id:
        assigned = {int(week) for week in grid.get(resident_id, {})}
        if successful and assigned != expected_weeks:
            missing = sorted(expected_weeks - assigned)
            errors.append(
                f"{resident_id} does not cover the academic year; missing weeks {missing[:8]}"
            )
        if resident_id in unassigned and assigned:
            errors.append(f"{resident_id} is both assigned and listed as unassigned")
        if resident_id not in unassigned and not assigned and not successful:
            warnings.append(f"{resident_id} has no assignments but is not listed as unassigned")


def _validate_curriculum(
    instance: SolverProblem, schedule: Schedule, errors: list[str],
) -> None:
    """Count complete source blocks, including blocks split into assignment rows."""
    blocks: Counter[tuple[str, str, bool, int, int]] = Counter()
    for item in schedule.assignments:
        start = item.block_start_week or item.start_week
        duration = item.block_duration_weeks or len(item.weeks)
        blocks[item.resident_id, item.rotation_id, item.elective, start, duration] += len(
            item.weeks
        )
    direct = defaultdict(Counter)
    electives = defaultdict(Counter)
    for (resident_id, rotation_id, elective, start, duration), weeks in blocks.items():
        # Assignment ranges are contained in the source block and cannot overlap.
        if weeks != duration:
            errors.append(f"{resident_id} {rotation_id} block at week {start} is incomplete")
        counts = electives if elective else direct
        counts[resident_id][rotation_id, duration] += 1

    for resident in instance.residents:
        required, slots, named = instance.effective_resident_block_inventory(
            resident.id, resident.pgy
        )
        actual = direct[resident.id]
        for key in sorted(required.keys() | actual.keys()):
            rotation, duration = key
            expected = required.get(key, 0)
            if actual[key] != expected:
                errors.append(
                    f"{resident.id} needs {expected} {duration}-week {rotation} blocks, "
                    f"got {actual[key]}"
                )
        # Reserve named overrides before matching remaining electives by duration.
        remaining = electives[resident.id]
        for (rotation, duration), count in named.items():
            target = PLACEHOLDER_ELECTIVE_ID if instance.use_placeholder_electives else rotation
            remaining[target, duration] -= count
            if remaining[target, duration] < 0:
                errors.append(f"{resident.id} is missing a {duration}-week {target} elective")
        available = Counter()
        for (rotation, duration), count in remaining.items():
            if instance.use_placeholder_electives and rotation != PLACEHOLDER_ELECTIVE_ID:
                errors.append(f"{resident.id} needs a placeholder elective instead of {rotation}")
            if count > 0:
                available[duration] += count
        for duration in sorted(slots.keys() | available.keys()):
            expected = slots.get(duration, 0)
            if available[duration] != expected:
                errors.append(
                    f"{resident.id} needs {expected} {duration}-week elective slots, "
                    f"got {available[duration]}"
                )
    for fixed in instance.manual_clinic_blocks:
        key = (fixed.resident_id, fixed.rotation_id, False, fixed.start_week, fixed.duration_weeks)
        if blocks[key] != fixed.duration_weeks:
            errors.append(
                f"{fixed.resident_id} needs a {fixed.duration_weeks}-week Clinic block "
                f"starting in week {fixed.start_week}"
            )


def _validate_locks(
    instance: SolverProblem,
    schedule: Schedule,
    successful: bool,
    errors: list[str],
) -> None:
    if not successful:
        return
    for lock in instance.locks:
        expected_rotation_id = effective_lock_rotation_id(instance, lock)
        if lock.exact_block:
            actual = schedule.assignment_for(lock.resident_id, lock.weeks[0])
            if (
                actual is None or not lock.matches_rotation(actual.rotation_id, actual.elective)
                or actual.weeks != lock.weeks
            ):
                actual_label = (
                    None
                    if actual is None
                    else f"{actual.rotation_id}{' (Elec)' if actual.elective else ''} "
                    f"weeks {actual.weeks[0]}-{actual.weeks[-1]}"
                )
                errors.append(
                    f"exact block lock mismatch: {lock.resident_id} weeks "
                    f"{lock.weeks[0]}-{lock.weeks[-1]} expected "
                    f"{expected_rotation_id}{' (Elec)' if lock.elective else ''}, "
                    f"got {actual_label}"
                )
            continue
        for week in lock.weeks:
            actual = schedule.assignment_for(lock.resident_id, week)
            if actual is not None and lock.matches_rotation(actual.rotation_id, actual.elective):
                continue
            actual_label = (
                None
                if actual is None
                else actual.rotation_id + (" (Elec)" if actual.elective else "")
            )
            errors.append(
                f"lock mismatch: {lock.resident_id} week {week} expected "
                f"{expected_rotation_id}{' (Elec)' if lock.elective else ''}, "
                f"got {actual_label}"
            )


def _week_rotation_index(
    instance: SolverProblem,
    grid: dict[str, dict[str, str]],
) -> dict[tuple[int, str], set[str]]:
    result: dict[tuple[int, str], set[str]] = defaultdict(set)
    for resident_id, weeks in grid.items():
        if resident_id not in instance.residents_by_id:
            continue
        for week_text, rotation_id in weeks.items():
            result[int(week_text), rotation_id].add(resident_id)
    return result


def _validate_block_vacation_limits(
    block_vacations: dict[tuple[str, str, int, int], set[int]],
    block_rules: dict[tuple[str, str, int, int], RotationBlockConfig],
    errors: list[str],
) -> None:
    for key, vacation_weeks in block_vacations.items():
        maximum = block_rules[key].vacation.max_weeks_per_block
        if maximum is None or len(vacation_weeks) <= maximum:
            continue
        resident_id, rotation_id, start_week, _duration = key
        errors.append(
            f"{resident_id} {rotation_id} block starting week {start_week}: "
            f"{len(vacation_weeks)} vacation weeks exceeds maximum {maximum}"
        )


def _validate_rotation_capacities(
    instance: SolverProblem,
    by_week_rotation: dict[tuple[int, str], set[str]],
    expected_weeks: set[int],
    successful: bool,
    errors: list[str],
) -> None:
    staffed = {resident.pgy for resident in instance.residents}
    for rotation in instance.rotations:
        staffed_rules = [rule for rule in rotation.pgy_rules if rule.pgy in staffed]
        option = instance.electives.option_for(rotation.id)
        blackout_weeks = (
            set(option.blackout_weeks)
            if option is not None and rotation.kind is RotationKind.ELECTIVE
            else set()
        )
        for week in expected_weeks:
            present = by_week_rotation.get((week, rotation.id), set())
            _validate_rotation_capacity(
                rotation,
                week,
                present,
                successful and week not in blackout_weeks,
                errors,
            )
            for rule in staffed_rules:
                pgy_count = sum(
                    instance.residents_by_id[resident_id].pgy == rule.pgy for resident_id in present
                )
                _validate_pgy_capacity(
                    instance,
                    rotation.id,
                    week,
                    rule,
                    pgy_count,
                    successful and week not in blackout_weeks,
                    errors,
                )


def _validate_rotation_capacity(
    rotation,
    week: int,
    present: set[str],
    successful: bool,
    errors: list[str],
) -> None:
    count = len(present)
    minimum = rotation.capacity.min_concurrent
    maximum = rotation.capacity.max_concurrent
    if successful and minimum is not None and count < minimum:
        errors.append(f"{rotation.id} week {week}: {count} below minimum {minimum}")
    if maximum is not None and count > maximum:
        errors.append(f"{rotation.id} week {week}: {count} exceeds maximum {maximum}")


def _validate_pgy_capacity(
    instance: SolverProblem,
    rotation_id: str,
    week: int,
    rule,
    count: int,
    successful: bool,
    errors: list[str],
) -> None:
    level_code = instance.training_level_label(rule.pgy, compact=True)
    if successful and rule.min_concurrent is not None and count < rule.min_concurrent:
        errors.append(
            f"{rotation_id} week {week}: {level_code} count {count} "
            f"is below minimum {rule.min_concurrent}"
        )
    if rule.max_concurrent is not None and count > rule.max_concurrent:
        errors.append(
            f"{rotation_id} week {week}: {level_code} count {count} "
            f"exceeds maximum {rule.max_concurrent}"
        )
