"""Schedule validation: elective policies and rotation groups."""

from __future__ import annotations

from collections import defaultdict
from itertools import product

from rbs.models.enums import RotationKind
from rbs.models.instance import SolverProblem
from rbs.models.schedule import Schedule
from rbs.solver.validation_inherited import InheritedWork


def _validate_elective_policies(
    instance: SolverProblem,
    schedule: Schedule,
    errors: list[str],
    *,
    inherited: InheritedWork | None = None,
) -> None:
    """Validate per-level eligibility and per-resident repeat limits.

    A block in ``inherited`` is not held to them, but it still counts toward the
    repeat limit of a block an edit adds beside it.
    """
    counts: dict[tuple[str, str], int] = defaultdict(int)
    added: set[tuple[str, str]] = set()
    for assignment in schedule.assignments:
        if not assignment.elective or assignment.elective_fallback:
            continue
        resident = instance.residents_by_id.get(assignment.resident_id)
        option = instance.electives.option_for(assignment.rotation_id)
        if resident is None or option is None:
            continue
        counts[assignment.resident_id, assignment.rotation_id] += 1
        if inherited is not None and inherited.holds_block(assignment):
            continue
        added.add((assignment.resident_id, assignment.rotation_id))
        if not option.allows(resident.pgy, assignment.block_duration_weeks):
            errors.append(
                f"{assignment.resident_id} {assignment.rotation_id}: elective is not "
                f"available for {instance.training_level_label(resident.pgy, compact=True)} "
                f"in {assignment.block_duration_weeks}-week blocks"
            )
        blackout_overlap = sorted(set(assignment.weeks).intersection(option.blackout_weeks))
        if blackout_overlap:
            errors.append(
                f"{assignment.resident_id} {assignment.rotation_id}: elective block overlaps "
                f"blackout week(s) {blackout_overlap}"
            )

    for (resident_id, rotation_id), count in counts.items():
        option = instance.electives.option_for(rotation_id)
        if (resident_id, rotation_id) not in added:
            continue
        if option is not None and not option.repeatable and count > 1:
            errors.append(
                f"{resident_id} has {count} elective blocks on {rotation_id}, "
                "but that service may be taken only once as an elective"
            )


def _validate_rotation_groups(
    instance: SolverProblem,
    schedule: Schedule,
    successful: bool,
    errors: list[str],
) -> None:
    """Confirm each required group instance is a gap-free sequence.

    Group members may appear in any order unless ordinary prerequisites constrain
    them. Resident-specific unmatched extras are excluded, while one explicit
    grouping-exempt exact lock releases one complete instance.
    """
    groups = [group for group in instance.rotation_groups if group.anchor_rotation_id is None]
    if not successful or not groups:
        return
    assignments_by_resident: dict[str, list] = defaultdict(list)
    for assignment in schedule.assignments:
        if not assignment.elective:
            assignments_by_resident[assignment.resident_id].append(assignment)

    for resident in instance.residents:
        curriculum = instance.curriculum_for(resident.pgy)
        resident_assignments = assignments_by_resident.get(resident.id, [])
        for group in (item for item in groups if item.pgy == resident.pgy):
            direct_count = sum(
                block.count
                for block in curriculum.blocks
                if block.rotation_id == group.rotation_ids[0]
            )
            linked_ids = {
                override.group_instance_id
                for override in instance.resident_rotation_overrides
                if override.resident_id == resident.id
                and override.rotation_id in group.rotation_ids
                and override.group_instance_id is not None
            }
            waived_counts = {
                rotation_id: sum(
                    1
                    for waiver in instance.resident_rotation_waivers
                    if waiver.resident_id == resident.id and waiver.rotation_id == rotation_id
                )
                for rotation_id in group.rotation_ids
            }
            waived_instances = (
                next(iter(waived_counts.values()))
                if len(set(waived_counts.values())) == 1
                else 0
            )
            required_clusters = direct_count + len(linked_ids)
            effective_required_clusters = max(0, direct_count - waived_instances) + len(linked_ids)
            by_rotation = {
                rotation_id: [
                    assignment
                    for assignment in resident_assignments
                    if assignment.rotation_id == rotation_id
                ]
                for rotation_id in group.rotation_ids
            }
            exempt_assignments = _grouping_exempt_assignments(
                instance,
                resident.id,
                by_rotation,
            )
            exemptions = len(exempt_assignments)
            if exemptions > effective_required_clusters:
                errors.append(
                    f"{resident.id} rotation group has {exemptions} grouping exemptions "
                    f"but only {effective_required_clusters} required instances"
                )
                continue

            unmatched = {
                rotation_id: sum(
                    1
                    for override in instance.resident_rotation_overrides
                    if override.resident_id == resident.id
                    and override.rotation_id == rotation_id
                    and override.group_instance_id is None
                )
                for rotation_id in group.rotation_ids
            }
            expected_counts = {
                rotation_id: required_clusters + unmatched[rotation_id] - waived_counts[rotation_id]
                for rotation_id in group.rotation_ids
            }
            actual_counts = {
                rotation_id: len(by_rotation[rotation_id]) for rotation_id in group.rotation_ids
            }
            if actual_counts != expected_counts:
                detail = ", ".join(
                    f"{rotation_id}={actual_counts[rotation_id]} "
                    f"(expected {expected_counts[rotation_id]})"
                    for rotation_id in group.rotation_ids
                )
                errors.append(f"{resident.id} rotation group occurrence mismatch: {detail}")
                continue

            candidates = _rotation_group_candidates(
                instance,
                resident.pgy,
                group.rotation_ids,
                by_rotation,
                exempt_assignments,
            )
            if not _can_select_disjoint_group_candidates(
                candidates,
                effective_required_clusters - exemptions,
            ):
                labels = " + ".join(group.rotation_ids)
                errors.append(
                    f"{resident.id} rotation group {labels} is not arranged as "
                    "the required contiguous instance(s)"
                )


def _validate_anchored_rotation_groups(
    instance: SolverProblem,
    schedule: Schedule,
    successful: bool,
    errors: list[str],
) -> None:
    """Confirm every directional anchor has distinct contiguous companions."""
    groups = [group for group in instance.rotation_groups if group.anchor_rotation_id]
    if not successful or not groups:
        return
    assignments_by_resident: dict[str, list] = defaultdict(list)
    for assignment in schedule.assignments:
        assignments_by_resident[assignment.resident_id].append(assignment)

    for resident in instance.residents:
        resident_assignments = assignments_by_resident.get(resident.id, [])
        requirements: list[list[frozenset[int]]] = []
        labels = []
        for group in (item for item in groups if item.pgy == resident.pgy):
            anchor_id = group.anchor_rotation_id
            if anchor_id is None:  # pragma: no cover - narrowed above
                continue
            for anchor in resident_assignments:
                if anchor.rotation_id != anchor_id or _assignment_is_grouping_exempt(
                    instance,
                    anchor,
                ):
                    continue
                candidates = _anchored_group_candidates(
                    instance,
                    resident.pgy,
                    group.rotation_ids,
                    anchor,
                    resident_assignments,
                )
                requirements.append(candidates)
                labels.append(" + ".join(group.rotation_ids))

        if not _can_reserve_anchored_group_companions(requirements):
            detail = ", ".join(dict.fromkeys(labels))
            errors.append(
                f"{resident.id} one-way rotation group {detail} is not arranged with "
                "distinct contiguous companion blocks"
            )


def _assignment_is_grouping_exempt(instance: SolverProblem, assignment) -> bool:
    return any(
        lock.resident_id == assignment.resident_id
        and lock.rotation_id == assignment.rotation_id
        and lock.elective == assignment.elective
        and lock.grouping_exempt
        and lock.exact_block
        and lock.weeks == assignment.weeks
        for lock in instance.locks
    )


def _anchored_group_candidates(
    instance: SolverProblem,
    pgy: int,
    rotation_ids: list[str],
    anchor,
    resident_assignments: list,
) -> list[frozenset[int]]:
    companion_ids = [item for item in rotation_ids if item != anchor.rotation_id]
    domains = []
    for rotation_id in companion_ids:
        kind = instance.rotation(rotation_id).kind
        domains.append(
            [
                assignment
                for assignment in resident_assignments
                if assignment.rotation_id == rotation_id
                and (kind in {RotationKind.CLINIC, RotationKind.FMED} or not assignment.elective)
            ]
        )
    candidates: list[frozenset[int]] = []
    for companions in product(*domains):
        if len({id(item) for item in companions}) != len(companions):
            continue
        chronological = sorted([anchor, *companions], key=lambda item: item.start_week)
        if any(
            left.end_week + 1 != right.start_week
            for left, right in zip(chronological, chronological[1:], strict=False)
        ):
            continue
        chosen = {assignment.rotation_id: assignment for assignment in chronological}
        if any(
            predecessor_id in chosen
            and chosen[predecessor_id].end_week >= chosen[rotation_id].start_week
            for rotation_id in rotation_ids
            for predecessor_id in instance.rotation(rotation_id)
            .pgy_rule(pgy)
            .prerequisite_rotation_ids
        ):
            continue
        candidates.append(frozenset(id(item) for item in companions))
    return candidates


def _can_reserve_anchored_group_companions(
    requirements: list[list[frozenset[int]]],
) -> bool:
    if not requirements:
        return True
    ordered = sorted(requirements, key=len)

    def reserve(index: int, used: frozenset[int]) -> bool:
        if index == len(ordered):
            return True
        return any(
            not used.intersection(candidate)
            and reserve(index + 1, used | candidate)
            for candidate in ordered[index]
        )

    return reserve(0, frozenset())


def _grouping_exempt_assignments(
    instance: SolverProblem,
    resident_id: str,
    by_rotation: dict[str, list],
) -> set[int]:
    exempt: set[int] = set()
    for lock in instance.locks:
        if lock.resident_id != resident_id or not lock.grouping_exempt:
            continue
        for assignment in by_rotation.get(lock.rotation_id, []):
            if assignment.weeks == lock.weeks:
                exempt.add(id(assignment))
                break
    return exempt


def _rotation_group_candidates(
    instance: SolverProblem,
    pgy: int,
    rotation_ids: list[str],
    by_rotation: dict[str, list],
    exempt_assignments: set[int],
) -> list[frozenset[int]]:
    candidates: list[frozenset[int]] = []
    domains = [by_rotation[rotation_id] for rotation_id in rotation_ids]
    for selected in product(*domains):
        if any(id(assignment) in exempt_assignments for assignment in selected):
            continue
        chronological = sorted(selected, key=lambda assignment: assignment.start_week)
        if any(
            left.end_week + 1 != right.start_week
            for left, right in zip(chronological, chronological[1:], strict=False)
        ):
            continue
        chosen = {assignment.rotation_id: assignment for assignment in selected}
        if any(
            predecessor_id in chosen
            and chosen[predecessor_id].end_week >= chosen[rotation_id].start_week
            for rotation_id in rotation_ids
            for predecessor_id in instance.rotation(rotation_id)
            .pgy_rule(pgy)
            .prerequisite_rotation_ids
        ):
            continue
        candidates.append(frozenset(id(assignment) for assignment in selected))
    return candidates


def _can_select_disjoint_group_candidates(
    candidates: list[frozenset[int]],
    count: int,
) -> bool:
    if count == 0:
        return True

    def search(index: int, remaining: int, used: frozenset[int]) -> bool:
        if remaining == 0:
            return True
        if len(candidates) - index < remaining:
            return False
        for candidate_index in range(index, len(candidates)):
            candidate = candidates[candidate_index]
            if candidate.isdisjoint(used) and search(
                candidate_index + 1,
                remaining - 1,
                used | candidate,
            ):
                return True
        return False

    return search(0, count, frozenset())
