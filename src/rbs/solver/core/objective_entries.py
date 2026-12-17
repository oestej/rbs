"""Weekly clinic entry collection for the clinic objective.

Entries describe, per resident-week-half-day, which block placement would
supply clinic coverage. Later stages group, materialize, and weigh them.

Materializing them also bounds total and site-restricted capacity. Integer
flows between groups of interchangeable sessions and their allowed clinics
prove a legal seating exists before the allocation pass names each site.
"""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING, Any

from rbs.models.clinic import ClinicPolicy, clinic_slot_date
from rbs.models.enums import RotationKind
from rbs.models.rotation import Rotation
from rbs.solver.clinic_sites import clinic_directory_is_open, declared_clinic_sites
from rbs.solver.core.clinic_seating import SiteDemand, add_site_seating
from rbs.solver.core.context import ClinicDecision, PlanningContext, new_clinic_decision
from rbs.solver.core.objective_slots import _Conditional, _slot_literals
from rbs.solver.planning import covers, rotate_domain
from rbs.solver.reference import occurrence_can_cover_week

if TYPE_CHECKING:
    from rbs.solver.core.objective import _ClinicObjectiveState

def _ensure_overlay_decisions(
    context: PlanningContext,
    decisions: dict[str, ClinicDecision],
    policy: ClinicPolicy,
) -> None:
    for rotation in context.instance.rotations:
        if rotation.kind is RotationKind.CLINIC or rotation.clinic_hours_disabled:
            continue
        domain, half_days = _overlay_domain(rotation, policy)
        if not domain or half_days <= 0 or half_days >= len(domain):
            continue
        for occurrence in context.by_rotation.get(rotation.id, []):
            if occurrence.key not in decisions:
                decisions[occurrence.key] = new_clinic_decision(
                    context.model,
                    f"ovclinic:{occurrence.key}",
                    rotate_domain(domain, occurrence.key),
                    pick=half_days,
                )


def _clinic_occurrences(
    context: PlanningContext,
    decisions: dict[str, ClinicDecision],
) -> list:
    result = []
    for occurrence in context.occurrences:
        rotation = context.rotations[occurrence.rotation_id]
        resident = context.residents[occurrence.resident_id]
        resident_slots = bool(resident.clinic_half_days) and not rotation.away
        if rotation.clinic_hours_disabled and not resident_slots:
            continue
        if _occurrence_has_clinic(rotation, occurrence.key in decisions, resident_slots):
            result.append(occurrence)
    return result


def _occurrence_has_clinic(
    rotation: Rotation,
    has_decision: bool,
    has_resident_slots: bool,
) -> bool:
    return bool(
        has_resident_slots
        or has_decision
        or rotation.kind is RotationKind.CLINIC
        or (rotation.clinic is not None and rotation.clinic.half_days_per_week > 0)
    )


def _collect_week_entries(
    context: PlanningContext,
    occurrences: list,
    week: int,
    decisions: dict[str, ClinicDecision],
    clinic_kind,
    state: _ClinicObjectiveState,
    honored_locks: dict[tuple[str, int], list[tuple]] | None = None,
) -> list[tuple]:
    entries: list[tuple] = []
    for occurrence in occurrences:
        resident = context.residents[occurrence.resident_id]
        if week in resident.vacation_weeks:
            continue
        covering = _covering_literals(context, occurrence, week)
        if not covering:
            continue
        present = context.model.NewBoolVar(f"precept:{occurrence.key}:w{week}")
        context.model.Add(present == sum(covering))
        rotation = context.rotations[occurrence.rotation_id]
        entries.extend(
            _resident_clinic_entries(context, occurrence, rotation, week, present)
        )
        if rotation.clinic_hours_disabled:
            # No template entries exist below, so a honored lock is the only
            # possible source of clinic for this occurrence.
            _extend_honored_lock_entries(
                context, occurrence, rotation, week, present, entries, honored_locks,
                state,
            )
            continue
        if rotation.kind is RotationKind.CLINIC:
            state.clinic_kind_week[occurrence.pgy, week].append(present)
            _clinic_kind_occupancy(
                context,
                occurrence,
                week,
                present,
                decisions,
                clinic_kind,
                entries,
            )
            continue
        entries.extend(
            _rotation_clinic_entries(
                context,
                occurrence,
                rotation,
                week,
                present,
                decisions,
            )
        )
        _extend_honored_lock_entries(
            context, occurrence, rotation, week, present, entries, honored_locks,
            state,
        )
    return _deduplicate_entries(entries)


def _extend_honored_lock_entries(
    context: PlanningContext,
    occurrence,
    rotation: Rotation,
    week: int,
    present,
    entries: list[tuple],
    honored_locks: dict[tuple[str, int], list[tuple]] | None,
    state: _ClinicObjectiveState,
) -> None:
    """Append one-off entries for honored locks and record them."""
    synthetic = _honored_lock_entries(
        context,
        occurrence,
        rotation,
        week,
        present,
        entries,
        honored_locks,
    )
    for _entry_occurrence, weekday, session, _literal, _pinned in synthetic:
        state.synthetic_reference_locks.add(
            (occurrence.resident_id, week, weekday, session)
        )
    entries.extend(synthetic)


def _honored_lock_entries(
    context: PlanningContext,
    occurrence,
    rotation: Rotation,
    week: int,
    present,
    entries: list[tuple],
    honored_locks: dict[tuple[str, int], list[tuple]] | None,
) -> list[tuple]:
    """Offer one-off sessions for reference locks outside the rotation template.

    The honored locks passed viability (no academic, time-off, special-event,
    or vacation barrier), so the template is the only thing standing between
    the locked session and a feasible solve. Each entry rides the occurrence's
    own placement literal, exactly like a configured fixed slot. The template's
    own entry wins when it already offers the half-day.
    """
    if not honored_locks:
        return []
    if rotation.away:
        return []
    half_days = honored_locks.get((occurrence.resident_id, week), ())
    if not half_days:
        return []
    if not occurrence_can_cover_week(
        occurrence,
        context.starts,
        context.instance.locks,
        occurrence.resident_id,
        week,
    ):
        return []
    offered = {
        (weekday, session)
        for entry_occurrence, weekday, session, _literal, _pinned in entries
        if entry_occurrence.key == occurrence.key
    }
    return [
        (occurrence, weekday, session, present, None)
        for weekday, session in half_days
        if (weekday, session) not in offered
    ]


def _covering_literals(context: PlanningContext, occurrence, week: int) -> list[Any]:
    return [
        context.placements[occurrence.key, start]
        for start in context.starts[occurrence.key]
        if covers(start, occurrence.duration_weeks, week)
    ]


def _resident_clinic_entries(
    context: PlanningContext,
    occurrence,
    rotation: Rotation,
    week: int,
    present,
) -> list[tuple]:
    if rotation.away:
        return []
    instance = context.instance
    policy = instance.clinic_policy
    resident = context.residents[occurrence.resident_id]
    entries = []
    for half_day in resident.clinic_half_days:
        if instance.is_academic_half_day(week, half_day.weekday, half_day.session):
            continue
        calendar_day = clinic_slot_date(
            instance.calendar.first_week_start,
            week,
            half_day.weekday,
        )
        allowed = policy.resolve_site_ids(half_day.sites) or list(policy.site_ids)
        open_sites = policy.open_site_ids(calendar_day, allowed)
        if open_sites:
            entries.append(
                (
                    occurrence,
                    half_day.weekday,
                    half_day.session,
                    present,
                    _pinned_site(policy, open_sites),
                )
            )
    return entries


def _rotation_clinic_entries(
    context: PlanningContext,
    occurrence,
    rotation: Rotation,
    week: int,
    present,
    decisions: dict[str, ClinicDecision],
) -> list[tuple]:
    if occurrence.key in decisions:
        return _decision_clinic_entries(
            context,
            occurrence,
            week,
            present,
            decisions[occurrence.key],
        )
    if rotation.clinic is None:
        return []
    return _fixed_clinic_entries(context, occurrence, week, present, rotation.clinic)


def _decision_clinic_entries(
    context: PlanningContext,
    occurrence,
    week: int,
    present,
    decision: ClinicDecision,
) -> list[tuple]:
    entries = []
    for index, slot in enumerate(decision.domain):
        if slot.weekday is None or slot.session is None:
            continue
        if context.instance.is_academic_half_day(week, slot.weekday, slot.session):
            continue
        entries.append(
            (
                occurrence,
                slot.weekday,
                slot.session,
                _Conditional(
                    present,
                    decision.selected[index],
                    pick=decision.pick,
                    domain_size=len(decision.domain),
                    negated=False,
                ),
                _pinned_site(context.instance.clinic_policy, slot.sites),
            )
        )
    return entries


def _fixed_clinic_entries(
    context: PlanningContext,
    occurrence,
    week: int,
    present,
    rule,
) -> list[tuple]:
    entries = []
    for slot in rule.expanded_slots():
        if slot.weekday is None or slot.session is None:
            continue
        if context.instance.is_academic_half_day(week, slot.weekday, slot.session):
            continue
        entries.append(
            (
                occurrence,
                slot.weekday,
                slot.session,
                present,
                _pinned_site(context.instance.clinic_policy, slot.sites),
            )
        )
    return entries


def _deduplicate_entries(entries: list[tuple]) -> list[tuple]:
    unique: dict[tuple[str, object, object], tuple] = {}
    for entry in entries:
        occurrence, weekday, session, _literal, _pinned = entry
        unique.setdefault((occurrence.key, weekday, session), entry)
    return list(unique.values())


def _available_week_entries(
    context: PlanningContext,
    week: int,
    entries: list[tuple],
) -> tuple[dict, dict]:
    grouped: dict[tuple, list[tuple]] = defaultdict(list)
    surviving: dict[str, list[tuple]] = defaultdict(list)
    opening = {}
    for entry in entries:
        occurrence, weekday, session, literal, pinned = entry
        if context.resident_clinic_is_blocked(
            occurrence.resident_id,
            week,
            weekday,
            session,
        ):
            continue
        policy = context.instance.clinic_policy
        day = clinic_slot_date(context.instance.calendar.first_week_start, week, weekday)
        if (weekday, session) not in opening:
            opening[weekday, session] = clinic_directory_is_open(
                _capacity_view(context), day, session,
            )
        if not opening[weekday, session]:
            continue
        resident = context.residents[occurrence.resident_id]
        rotation = context.rotations[occurrence.rotation_id]
        allowed = policy.resolve_site_ids(
            declared_clinic_sites(resident, rotation, weekday, session)
        )
        allowed = allowed or list(policy.site_ids)
        open_sites = tuple(policy.open_site_ids(day, allowed))
        if not open_sites:
            continue  # A closure cancels a session; lack of staffing does not.
        domain = (open_sites[0] if len(open_sites) == 1
                  else None if set(open_sites) == set(policy.site_ids) else open_sites)
        grouped[occurrence.resident_id, weekday, session, domain].append(entry)
        surviving[occurrence.key].append((occurrence, literal))
    return grouped, surviving


def _materialize_week_entries(
    context: PlanningContext,
    week: int,
    grouped: dict,
    state: _ClinicObjectiveState,
) -> tuple[dict, dict, dict, dict, dict]:
    slots_by_resident: dict[str, list[Any]] = defaultdict(list)
    present_by_slot: dict[tuple, list[Any]] = defaultdict(list)
    primary_by_slot: dict[tuple, list[Any]] = defaultdict(list)
    present_by_pgy: dict[tuple, list[Any]] = defaultdict(list)
    occupied_by_slot: dict[tuple, list[Any]] = defaultdict(list)
    envelope = getattr(context, "attending_envelope", None)
    managed = envelope.managed if envelope is not None else {}
    state.pinned_to_managed = defaultdict(list)
    state.flexible_share = defaultdict(list)
    state.locked_to_managed = defaultdict(int)
    seen_locked_managed: set[tuple[str, object, object, str]] = set()
    state.site_demands = defaultdict(list)

    for (resident_id, weekday, session, domain), members in grouped.items():
        pinned = domain if isinstance(domain, str) else None
        pgy = members[0][0].pgy
        keys = tuple(dict.fromkeys(member[0].key for member in members))
        on_vacation = week in context.residents[resident_id].vacation_weeks
        literals = _slot_literals(
            context.model,
            f"clinic:{resident_id}:w{week}:{weekday}:{session}",
            members,
        )
        for literal in literals:
            state.in_clinic[resident_id, week].append((keys, weekday, session, literal))
            slots_by_resident[resident_id].append(literal)
            present_by_slot[weekday, session].append(literal)
            present_by_pgy[weekday, session, pgy].append(literal)
        points = context.instance.clinic_capacity_for_pgy(pgy)
        shares = _managed_shares(context, state, resident_id, pgy) if managed else {}
        # A template pin leaves a lock at any other clinic unusable, as allocation does.
        locked_site = getattr(state, "locked_sites", {}).get((resident_id, week, weekday, session))
        allowed = ((domain,) if isinstance(domain, str) else domain
                   or tuple(context.instance.clinic_policy.site_ids))
        if locked_site not in allowed:
            locked_site = None
        site = pinned if pinned is not None else locked_site
        if not on_vacation and pinned is None and locked_site in managed:
            locked_key = (resident_id, weekday, session, locked_site)
            if locked_key not in seen_locked_managed:
                seen_locked_managed.add(locked_key)
                state.locked_to_managed[weekday, session, locked_site] += points
        for literal in literals:
            if not on_vacation:
                state.site_demands[weekday, session].append(
                    SiteDemand((site,) if site is not None else allowed, points, (literal,))
                )
                occupied_by_slot[weekday, session].extend([literal] * points)
                if site in managed:
                    state.pinned_to_managed[weekday, session, site].extend(
                        [literal] * points
                    )
                elif site is None:
                    for clinic_id, percent in shares.items():
                        if clinic_id not in allowed:
                            continue
                        state.flexible_share[weekday, session, clinic_id].append(
                            (percent * points, literal)
                        )
            if (context.instance.clinic_policy.primary_site_id in allowed
                    and _counts_at_primary_site(
                        context, week, weekday, session, pinned, literal,
                    )):
                primary_by_slot[weekday, session].extend([literal] * points)
    return (
        slots_by_resident,
        present_by_slot,
        primary_by_slot,
        present_by_pgy,
        occupied_by_slot,
    )


def _capacity_view(context: PlanningContext):
    """Upper-bound capacity for entry filters; plain contexts use the instance."""
    view = getattr(context, "capacity_view", None)
    return view if view is not None else context.instance


def _managed_shares(
    context: PlanningContext,
    state: _ClinicObjectiveState,
    resident_id: str,
    pgy: int,
) -> dict[str, int]:
    """Whole-percent allocation targets for one resident at attending-managed clinics."""
    cached = state.resident_managed_shares.get(resident_id)
    if cached is not None:
        return cached
    envelope = context.attending_envelope
    rules = context.instance.clinic_policy.allocation_rules_for(
        pgy=pgy,
        resident_id=resident_id,
    )
    total = sum(rule.target_percent for rule in rules)
    shares = {
        rule.clinic_id: round(100 * rule.target_percent / total)
        for rule in rules
        if total > 0 and rule.clinic_id in envelope.managed and rule.target_percent > 0
    }
    state.resident_managed_shares[resident_id] = shares
    return shares


def _add_half_day_capacity(
    context: PlanningContext,
    week: int,
    occupied_by_slot: dict[tuple, list[Any]],
    pinned_to_managed: dict[tuple, list[Any]] | None = None,
    state: _ClinicObjectiveState | None = None,
) -> None:
    """Bound total seats and prove sessions can fit their allowed clinics.

    Sessions sharing site choices and capacity weights are interchangeable,
    so integer counts can assign whole residents to clinics without adding a
    site choice per resident. Unrestricted unit-weight sessions need only the
    pooled bound; restricted groups also need the per-site seating constraints.
    Closure-canceled sessions have already been filtered before this step.

    At an attending-managed clinic the seats are the preceptors the solve
    schedules there times the clinic's capacity points per attending, so the
    bound links resident placement to the precepting envelope. Sessions
    pinned or locked to such a clinic are also bounded by its own seats, unless
    the locks alone exceed what it could ever seat: locks are never skipped, so
    final validation names that clinic and half-day rather than the search
    reporting an unexplained conflict.
    """
    instance = context.instance
    policy = instance.clinic_policy
    first_week_start = context.instance.calendar.first_week_start
    envelope = getattr(context, "attending_envelope", None)
    preceptors = (
        envelope.week_preceptors(week, set(occupied_by_slot))
        if envelope is not None and envelope.active
        else {}
    )
    for (weekday, session), literals in occupied_by_slot.items():
        calendar_day = clinic_slot_date(first_week_start, week, weekday)
        handles = preceptors.get((weekday, session))
        demands = getattr(state, "site_demands", {}).get((weekday, session), ())
        locked_overflow = ()
        if demands:
            capacities = {
                site_id: instance.clinic_max_capacity_on(site_id, calendar_day, session)
                for site_id in policy.site_ids
            }
            upper = dict(capacities)
            for handle in handles or ():
                capacities[handle.clinic_id] = handle.capacity_points()
                upper[handle.clinic_id] = handle.ratio * (
                    handle.fixed + handle.generated_upper_bound
                )
            locked_overflow = tuple(
                (site, points)
                for (day, half, site), points in getattr(state, "locked_to_managed", {}).items()
                if (day, half) == (weekday, session) and points > upper.get(site, 0)
            )
            # An impossible lock must still reach the existing clinic-specific
            # validation error. Ordinary sessions never get these extra seats.
            for site, points in locked_overflow:
                capacities[site] = upper[site] = points
            plans = _add_restricted_seating(
                context.model, demands, capacities, upper,
                prefix=f"seats:w{week}:{weekday.value}:{session.value}",
            )
            if plans:
                state.site_seating[week, weekday, session] = plans
        if handles:
            # Attending-managed seats depend on who the solve sends to
            # precept, so the bound is a constraint on both sides.
            managed_ids = {handle.clinic_id for handle in handles}
            fixed_capacity = sum(
                instance.clinic_max_capacity_on(site_id, calendar_day, session)
                for site_id in policy.site_ids
                if site_id not in managed_ids
            )
            most = fixed_capacity + sum(
                handle.ratio * (handle.fixed + handle.generated_upper_bound)
                for handle in handles
            )
            if most <= 0:
                # Nobody could ever seat these sessions: like a closure, it is
                # allocation's to drop them, not the search's to forbid them.
                continue
            context.model.Add(
                sum(literals)
                <= fixed_capacity + sum(handle.capacity_points() for handle in handles)
            )
            # The staffing polish after the search re-chooses these counts
            # for the placement the search settles on; see
            # AttendingEnvelope.staffed_counts.
            envelope.record_half_day(
                week,
                (weekday, session),
                occupied=literals,
                fixed_capacity=fixed_capacity,
                pinned={
                    handle.clinic_id: (pinned_to_managed or {}).get(
                        (weekday, session, handle.clinic_id), []
                    )
                    for handle in handles
                },
                share=(
                    {
                        handle.clinic_id: state.flexible_share.get(
                            (weekday, session, handle.clinic_id), []
                        )
                        for handle in handles
                    }
                    if state is not None
                    else {}
                ),
                site_demands=tuple(demands),
                locked_overflow=locked_overflow,
            )
            continue
        capacity = sum(
            instance.clinic_max_capacity_on(site_id, calendar_day, session)
            for site_id in policy.site_ids
        )
        # Below the seat count the bound is arithmetic, not a constraint.
        if 0 < capacity < len(literals):
            context.model.Add(sum(literals) <= capacity)
    # A session pinned or locked to one attending-managed clinic can only sit there.
    locked_points = state.locked_to_managed if state is not None else {}
    for (weekday, session, site_id), literals in (pinned_to_managed or {}).items():
        handle = next(
            (
                handle
                for handle in preceptors.get((weekday, session), ())
                if handle.clinic_id == site_id
            ),
            None,
        )
        if handle is None:
            continue
        most = handle.ratio * (handle.fixed + handle.generated_upper_bound)
        if locked_points.get((weekday, session, site_id), 0) <= most:
            context.model.Add(sum(literals) <= handle.capacity_points())


def _add_restricted_seating(model, demands, capacities, upper, *, prefix):
    """Keep the common unrestricted, unit-weight case as the pooled bound."""
    if sum(upper.values()) > 0 and all(
        demand.points == 1 and set(demand.sites) == set(capacities) for demand in demands
    ):
        return []
    grouped = defaultdict(list)
    for demand in demands:
        grouped[demand.sites, demand.points].extend(demand.literals)
    return add_site_seating(model, [SiteDemand(sites, points, tuple(literals))
                                   for (sites, points), literals in grouped.items()],
                            capacities, upper, prefix=prefix)


def _counts_at_primary_site(
    context: PlanningContext,
    week: int,
    weekday,
    session,
    pinned: str | None,
    literal,
) -> bool:
    policy = context.instance.clinic_policy
    if pinned is None:
        return True
    calendar_day = clinic_slot_date(
        context.instance.calendar.first_week_start,
        week,
        weekday,
    )
    if _capacity_view(context).clinic_max_capacity_on(pinned, calendar_day, session) <= 0:
        context.model.Add(literal == 0)
    return pinned == policy.primary_site_id


def _clinic_kind_occupancy(
    context,
    occurrence,
    week,
    present,
    decisions,
    clinic_kind,
    entries,
) -> None:
    """Dedicated Clinic block: enabled sessions except Academic and Admin."""
    rotation = context.rotations[occurrence.rotation_id]
    if occurrence.key in decisions:
        decision = decisions[occurrence.key]
        selected_by_slot = {
            (slot.weekday, slot.session): decision.selected[index]
            for index, slot in enumerate(decision.domain)
            if slot.weekday is not None and slot.session is not None
        }
        for slot in clinic_kind.cached_week_domain(context, week, rotation):
            if slot.weekday is None or slot.session is None:
                continue
            selected = selected_by_slot.get((slot.weekday, slot.session))
            pinned = _pinned_site(context.instance.clinic_policy, slot.sites)
            if selected is None:
                entries.append((occurrence, slot.weekday, slot.session, present, pinned))
                continue
            in_clinic = _Conditional(
                present,
                selected.Not(),
                pick=decision.pick,
                domain_size=len(decision.domain),
                negated=True,
            )
            entries.append((occurrence, slot.weekday, slot.session, in_clinic, pinned))
        return
    for slot in clinic_kind.cached_week_domain(context, week, rotation):
        entries.append(
            (
                occurrence,
                slot.weekday,
                slot.session,
                present,
                _pinned_site(context.instance.clinic_policy, slot.sites),
            )
        )


def _overlay_domain(rotation: Rotation, policy: ClinicPolicy) -> tuple[list, int]:
    if rotation.clinic_hours_disabled:
        return [], 0
    rule = rotation.clinic
    if rule is None:
        return [], 0
    domain = [slot for slot in rule.expanded_slots() if not policy.is_academic(slot)]
    return domain, rule.half_days_per_week


def _pinned_site(policy: ClinicPolicy, site_ids: list[str]) -> str | None:
    resolved = policy.resolve_site_ids(site_ids)
    return resolved[0] if len(resolved) == 1 else None
