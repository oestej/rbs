"""The weekly attending pass: name the attendings a solved schedule needs.

After the block solve, every resident clinic session has a site, so each
attending-managed clinic half-day needs a known number of preceptors. The
envelope in :mod:`rbs.solver.core.attending_envelope` already proved that
many could be supplied under every attending's rules. This pass decides who,
and fills the rest of each attending's week, one small model per academic
week. A subsequent annual balancing sweep shares indivisible half-days across
weeks without building one large model or worsening higher-priority goals.

Precepting coverage is a hard requirement. The attending rules use the same
builder as the envelope, in relaxed form: a Fixed minimum or an exact weekly
total that cannot be met (for example because hand-entered work already
contradicts it) becomes a counted violation instead of an empty schedule.
Goals follow this priority order. Bounded searches preserve achieved costs
without claiming proof of lexicographic optimality:

1. violations of Fixed ranges;
2. precepting beyond what residents need, so a Flexible range, a preference,
   the weekly total, or the previous schedule never books a preceptor with
   no one to precept unless a Fixed minimum requires it;
3. shortfalls in weekly totals;
4. changes to the previous schedule's attending work;
5. distance outside Flexible ranges;
6. preferred weekly schedule half-days not matched;
7. precepting workload relative to available work and configured category ranges;
8. half-days left unfilled in vacation and boundary weeks.
"""

from __future__ import annotations

import os
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from math import ceil
from typing import Any

from rbs.models.attending import AttendingWorkType
from rbs.models.clinic import clinic_slot_date
from rbs.models.enums import Session, Weekday
from rbs.models.instance import SolverProblem
from rbs.models.schedule import AssignedAttendingWork, Schedule
from rbs.solver.attending_availability import AttendingWeekFacts, precepting_allowed
from rbs.solver.budget import BudgetExpired
from rbs.solver.core.attending_balance import (
    PreceptingBalance,
    add_workload_terms,
    could_improve,
    precepting_counts,
    precepting_opportunities,
    workload_coefficients,
    workload_cost,
)
from rbs.solver.core.attending_rules import AttendingWeekModel, add_attending_week
from rbs.solver.core.lexicographic import solve_in_tiers

PreceptingKey = tuple[str, int, Weekday, Session]
_WEEK_THREADS = max(1, min(8, os.cpu_count() or 1))


@dataclass(frozen=True)
class AttendingPassResult:
    """Attending work for one schedule, plus what could not be honored."""

    work: tuple[AssignedAttendingWork, ...] = ()
    relaxed_weeks: tuple[int, ...] = ()
    unfinished_weeks: tuple[int, ...] = ()
    uncovered: tuple[tuple[PreceptingKey, int], ...] = ()
    released_locks: tuple[AssignedAttendingWork, ...] = ()
    suppressed_work: tuple[AssignedAttendingWork, ...] = ()
    scheduled_half_days: int = 0
    precepting_half_days: int = 0


@dataclass
class _WeekTerms:
    tiers: list[list[tuple[Any, int]]] = field(default_factory=lambda: [[] for _ in range(8)])

    def add(self, tier: int, expression, upper_bound: int) -> None:
        if upper_bound > 0:
            self.tiers[tier].append((expression, upper_bound))


_FIXED, _IDLE, _TOTAL, _STABILITY, _FLEXIBLE, _PREFERRED, _BALANCE, _FILL = range(8)


def precepting_demand(problem: SolverProblem, schedule: Schedule) -> Counter[PreceptingKey]:
    """Preceptors each attending-managed clinic half-day needs for its residents."""
    managed = problem.attending_managed_clinic_ids
    if not managed:
        return Counter()
    residents = problem.residents_by_id
    points: Counter[PreceptingKey] = Counter()
    for assignment in schedule.assignments:
        resident = residents.get(assignment.resident_id)
        weight = problem.clinic_capacity_for_pgy(resident.pgy if resident is not None else None)
        for slot in assignment.clinic_slots:
            if slot.admin or slot.site not in managed:
                continue
            weeks = [slot.week] if slot.week is not None else assignment.weeks
            for week in weeks:
                points[slot.site, week, slot.weekday, slot.session] += weight
    policy = problem.clinic_policy
    return Counter(
        {
            key: ceil(total / policy.site(key[0]).residents_per_attending)
            for key, total in points.items()
            if total > 0
        }
    )


def schedule_attending_work(
    problem: SolverProblem,
    schedule: Schedule,
    facts_by_week: dict[int, list[AttendingWeekFacts]],
    cp_model,
    *,
    num_workers: int = 1,
    deadline: float | None = None,
) -> AttendingPassResult:
    """Place every attending's work around the solved resident schedule."""
    demand = precepting_demand(problem, schedule)
    managed = problem.attending_managed_clinic_ids
    fixed: Counter[PreceptingKey] = Counter()
    for week, weekly in facts_by_week.items():
        for facts in weekly:
            for item in facts.fixed:
                if (
                    item.work_type is AttendingWorkType.PRECEPTING_CLINIC
                    and item.clinic_id in managed
                ):
                    fixed[item.clinic_id, week, item.weekday, item.session] += 1
    work: list[AssignedAttendingWork] = []
    placed = 0
    relaxed_weeks: list[int] = []
    uncovered: list[tuple[PreceptingKey, int]] = []
    released: list[AssignedAttendingWork] = []
    suppressed: list[AssignedAttendingWork] = []
    weeks = sorted(set(facts_by_week) | {key[1] for key in demand})
    needs = {
        week: {
            (key[0], key[2], key[3]): max(0, count - fixed[key])
            for key, count in demand.items()
            if key[1] == week and count - fixed[key] > 0
        }
        for week in weeks
    }
    opportunities = {
        week: {
            facts.attending_id: precepting_opportunities(problem, facts)
            for facts in facts_by_week.get(week, [])
        }
        for week in weeks
    }
    balances = {
        week: PreceptingBalance(workload_coefficients(opportunities[week])) for week in weeks
    }
    # Complete coverage for every week before spending time on quality. A
    # timed-out refinement keeps its feasible baseline, including named staff.
    workers = max(1, min(num_workers, _WEEK_THREADS))
    now = time.perf_counter()
    baseline_deadline = (
        None if deadline is None else min(deadline, now + max(0, deadline - now) * 0.5)
    )
    baseline = None
    baseline_costs = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        if deadline is not None:
            baseline = list(pool.map(
                lambda week: _solve_week(
                    problem, week, facts_by_week.get(week, []), needs[week], cp_model,
                    deadline=baseline_deadline, balance=balances[week], baseline_only=True,
                ), weeks,
            ))
            for week, result in zip(weeks, baseline, strict=True):
                if result is not None and not result[2]:
                    balances[week].hint = tuple(result[0])
                # Baseline costs are not proven objectives: only use its work as
                # hints, never turn an arbitrary feasible cost into a hard rule.
                baseline_costs[week] = balances[week].quality_limits
                balances[week].quality_limits = None
        if baseline is not None and time.perf_counter() >= deadline:
            solved = list(baseline)
        else:
            # Give any weeks without an incumbent first use of the remaining time.
            order = list(range(len(weeks)))
            if baseline is not None:
                order.sort(key=lambda i: baseline[i] is not None)
            results = pool.map(
                lambda week: _solve_week(
                    problem, week, facts_by_week.get(week, []), needs[week], cp_model,
                    deadline=deadline, balance=balances[week],
                ), (weeks[i] for i in order),
            )
            solved = [None] * len(weeks)
            for index, result in zip(order, results, strict=True):
                solved[index] = result
    if baseline is not None:
        for index, (original, candidate) in enumerate(zip(baseline, solved, strict=True)):
            if original is None:
                continue
            week = weeks[index]
            prior_cost = baseline_costs[week]
            cost = balances[week].quality_limits
            worse = prior_cost is not None and (cost is None or cost > prior_cost)
            if candidate is None or (
                not original[2] and (candidate[2] or worse or (original[0] and not candidate[0]))
            ):
                solved[index] = original
                balances[week].quality_limits = prior_cost
    unfinished = tuple(
        week for week, result in zip(weeks, solved, strict=True) if result is None
    )
    if not unfinished:
        _balance_across_year(
            problem, facts_by_week, needs, weeks, solved, balances, opportunities,
            cp_model, deadline=deadline,
        )
    for week, result in zip(weeks, solved, strict=True):
        week_work, violated, short = result if result is not None else ([], False, needs[week])
        weekly = facts_by_week.get(week, [])
        work.extend(week_work)
        placed += len(week_work)
        if violated:
            relaxed_weeks.append(week)
        uncovered.extend(
            ((clinic_id, week, weekday, session), missing)
            for (clinic_id, weekday, session), missing in short.items()
        )
        for facts in weekly:
            work.extend(facts.locked_work)
            work.extend(facts.suppressed_work)
            suppressed.extend(facts.suppressed_work)
            released.extend(facts.released_locks)
    suppressed_keys = {item.key for item in suppressed}
    return AttendingPassResult(
        work=tuple(work),
        relaxed_weeks=tuple(relaxed_weeks),
        unfinished_weeks=unfinished,
        uncovered=tuple(uncovered),
        released_locks=tuple(released),
        suppressed_work=tuple(suppressed),
        scheduled_half_days=placed,
        precepting_half_days=sum(
            item.work_type is AttendingWorkType.PRECEPTING_CLINIC
            and item.clinic_id in managed
            and item.key not in suppressed_keys
            for item in work
        ),
    )


def _balance_across_year(
    problem, facts_by_week, needs, weeks, solved, balances, opportunities, cp_model,
    *, deadline,
) -> None:
    """Improve annual sharing while keeping a complete weekly solution in hand.

    The baseline stays parallel and usable even when no time remains for this
    refinement. Each replacement must preserve every achieved higher-priority
    cost and strictly improve annual balance; it never displaces a useful week
    with an incomplete or timed-out result.
    """
    if len(weeks) < 2 or any(violated or short for _work, violated, short in solved):
        return
    annual_opportunities: Counter[str] = Counter()
    counts: Counter[str] = Counter()
    for week, (work, _violated, _short) in zip(weeks, solved, strict=True):
        annual_opportunities.update(opportunities[week])
        counts.update(precepting_counts(work))
        for facts in facts_by_week.get(week, []):
            counts[facts.attending_id] += facts.fixed_count(AttendingWorkType.PRECEPTING_CLINIC)
    coefficients = workload_coefficients(annual_opportunities)
    for index, week in enumerate(weeks):
        if deadline is not None and time.perf_counter() >= deadline:
            break
        if not could_improve(counts, coefficients):
            break
        original, _violated, _short = solved[index]
        if balances[week].quality_limits is None:
            continue
        fixed = Counter({
            facts.attending_id: facts.fixed_count(AttendingWorkType.PRECEPTING_CLINIC)
            for facts in facts_by_week.get(week, [])
        })
        balance = PreceptingBalance(
            coefficients=coefficients,
            other_weeks=counts - precepting_counts(original) - fixed,
            quality_limits=balances[week].quality_limits,
            hint=tuple(original),
        )
        result = _solve_week(
            problem, week, facts_by_week.get(week, []), needs[week], cp_model,
            deadline=deadline, balance=balance,
        )
        if result is None:
            continue
        candidate, violated, short = result
        if violated or short:
            continue
        updated = counts.copy()
        updated.subtract(precepting_counts(original))
        updated.update(precepting_counts(candidate))
        if workload_cost(updated, coefficients) < workload_cost(counts, coefficients):
            solved[index] = candidate, violated, short
            counts = updated


def _solve_week(
    problem: SolverProblem,
    week: int,
    weekly: list[AttendingWeekFacts],
    need: dict[tuple[str, Weekday, Session], int],
    cp_model,
    *,
    deadline: float | None = None,
    balance: PreceptingBalance | None = None,
    baseline_only: bool = False,
) -> tuple[list[AssignedAttendingWork], bool, dict[tuple[str, Weekday, Session], int]] | None:
    """Return a weekly incumbent, or None if the search never found one."""
    placeable = [facts for facts in weekly if facts.open_half_days]
    if not placeable and not need:
        return [], False, {}
    if deadline is not None and time.perf_counter() >= deadline:
        return None
    precepting_already = Counter(
        (item.clinic_id, item.weekday, item.session)
        for facts in weekly
        for item in facts.fixed
        if item.work_type is AttendingWorkType.PRECEPTING_CLINIC
    )
    try:
        result = _build_and_solve(
            problem,
            week,
            placeable,
            need,
            precepting_already,
            cp_model,
            hard_coverage=True,
            deadline=deadline,
            balance=balance,
            baseline_only=baseline_only,
        )
        if result is None:
            # The envelope makes this unreachable for the rules it models, and
            # the search escalates its budget before giving up. If a rule outside
            # the envelope ever blocks coverage, keep every other placement and
            # let validation name the uncovered clinic sessions.
            result = _build_and_solve(
                problem,
                week,
                placeable,
                need,
                precepting_already,
                cp_model,
                hard_coverage=False,
                deadline=deadline,
                balance=balance,
                baseline_only=baseline_only,
            )
    except BudgetExpired:
        return None
    return result


def _build_and_solve(
    problem: SolverProblem,
    week: int,
    placeable: list[AttendingWeekFacts],
    need: dict[tuple[str, Weekday, Session], int],
    precepting_already: Counter[tuple[str | None, Weekday, Session]],
    cp_model,
    *,
    hard_coverage: bool,
    deadline: float | None = None,
    balance: PreceptingBalance | None = None,
    baseline_only: bool = False,
):
    if deadline is not None and time.perf_counter() >= deadline:
        raise BudgetExpired("attending search time exhausted")
    model = cp_model.CpModel()
    first_week_start = problem.calendar.first_week_start

    def clinic_open(clinic_id: str, weekday: Weekday, session: Session) -> bool:
        return precepting_allowed(
            problem,
            clinic_id,
            clinic_slot_date(first_week_start, week, weekday),
            session,
        )

    handles = [
        add_attending_week(
            model,
            facts,
            prefix=f"w{week}:a{index}",
            clinic_open=clinic_open,
            relaxed=True,
        )
        for index, facts in enumerate(placeable)
    ]
    terms = _WeekTerms()
    precepting: dict[tuple[str, Weekday, Session], list[Any]] = defaultdict(list)
    every_clinic: dict[tuple[str, Weekday, Session], list[Any]] = defaultdict(list)
    managed = problem.attending_managed_clinic_ids
    for week_model in handles:
        for (half_day, work_type, clinic_id), literal in week_model.choices.items():
            if work_type is not AttendingWorkType.PRECEPTING_CLINIC or clinic_id is None:
                continue
            every_clinic[clinic_id, half_day[0], half_day[1]].append(literal)
            if clinic_id in managed:
                precepting[clinic_id, half_day[0], half_day[1]].append(literal)
    for (clinic_id, weekday, session), literals in every_clinic.items():
        # No clinic half-day may have more attendings precepting than its
        # maximum, whether it is capacity- or attending-managed.
        maximum = problem.clinic_max_attendings_on(
            clinic_id,
            clinic_slot_date(first_week_start, week, weekday),
            session,
        )
        room = max(0, maximum - precepting_already[clinic_id, weekday, session])
        if room < len(literals):
            model.Add(sum(literals) <= room)

    shortfalls: dict[tuple[str, Weekday, Session], Any] = {}
    for key, required in need.items():
        literals = precepting.get(key, [])
        if hard_coverage:
            if len(literals) < required:
                return None
            model.Add(sum(literals) >= required)
        else:
            missing = model.NewIntVar(0, required, f"w{week}:uncovered:{key[0]}")
            if literals:
                model.Add(sum(literals) + missing >= required)
            else:
                model.Add(missing == required)
            shortfalls[key] = missing
    for literals in precepting.values():
        # Precepting beyond need is idle faculty time; the need itself is
        # constant, so minimizing the count minimizes the excess.
        terms.add(_IDLE, sum(literals), len(literals))

    for week_model in handles:
        _add_attending_terms(model, week_model, terms)
    if balance is None:
        balance = PreceptingBalance(workload_coefficients({
            facts.attending_id: precepting_opportunities(problem, facts)
            for facts in placeable
        }))
    terms.tiers[_BALANCE].extend(add_workload_terms(model, handles, balance))

    # Tiers are listed most important first. Uncovered sessions, which only
    # the fallback allows, outrank everything.
    tiers = [
        [(variable, need[key]) for key, variable in shortfalls.items()],
        *terms.tiers,
    ]
    if balance.quality_limits is not None:
        for tier, limit in zip(tiers, balance.quality_limits, strict=False):
            model.Add(sum(expression for expression, _bound in tier) <= limit)
    if balance.hint:
        selected = {
            (item.attending_id, item.weekday, item.session, item.work_type, item.clinic_id)
            for item in balance.hint
        }
        for handle in handles:
            for (half_day, work_type, clinic_id), literal in handle.choices.items():
                model.AddHint(literal, int((
                    handle.facts.attending_id, *half_day, work_type, clinic_id,
                ) in selected))
    solver = solve_in_tiers(
        model,
        [[expression for expression, _bound in tier]
         for tier in (tiers[:_TOTAL + 2] if baseline_only else tiers)],
        (
            literal
            for week_model in handles
            for literal in week_model.choices.values()
        ),
        cp_model,
        deadline=deadline,
    )
    phase = solver
    solver = phase.checked_solver()
    if solver is None and phase.status != "infeasible":
        raise BudgetExpired("attending search did not finish")
    if solver is None:
        return None
    if balance.quality_limits is None:
        balance.quality_limits = tuple(
            _value(solver, sum(expression for expression, _bound in tier))
            for tier in tiers[:_BALANCE + 1]
        )

    work: list[AssignedAttendingWork] = []
    violated = False
    for week_model in handles:
        facts = week_model.facts
        for (half_day, work_type, clinic_id), literal in week_model.choices.items():
            if not solver.Value(literal):
                continue
            previous = facts.reference.get(half_day)
            retained = (
                previous is not None
                and previous.work_type == work_type and previous.clinic_id == clinic_id
            )
            work.append(
                AssignedAttendingWork(
                    attending_id=facts.attending_id,
                    week=week,
                    weekday=half_day[0],
                    session=half_day[1],
                    work_type=work_type,
                    clinic_id=clinic_id,
                    automatic_lock_exempt=bool(retained and previous.automatic_lock_exempt),
                    manual_override=bool(retained and previous.manual_override),
                )
            )
        violated = violated or any(
            _value(solver, expression) > 0 for expression, _bound in week_model.violations
        )
    short = {
        key: _value(solver, variable)
        for key, variable in shortfalls.items()
        if _value(solver, variable) > 0
    }
    return work, violated, short


def _add_attending_terms(model, week_model: AttendingWeekModel, terms: _WeekTerms) -> None:
    facts = week_model.facts
    for expression, bound in week_model.fixed_shortfalls:
        terms.add(_FIXED, expression, bound)
    for expression, bound in week_model.total_shortfalls:
        terms.add(_TOTAL, expression, bound)

    for half_day, previous in facts.reference.items():
        literal = week_model.choices.get((half_day, previous.work_type, previous.clinic_id))
        if literal is not None:
            terms.add(_STABILITY, 1 - literal, 1)

    most = len(facts.fixed) + facts.remaining
    for work_type, (minimum, maximum) in facts.flexible_ranges:
        count = facts.fixed_count(work_type) + week_model.generated_count(work_type)
        if facts.full_week and minimum > facts.fixed_count(work_type):
            below = model.NewIntVar(0, minimum, f"{facts.attending_id}:{work_type.value}:below")
            model.Add(count + below >= minimum)
            terms.add(_FLEXIBLE, below, minimum)
        if most > maximum:
            above = model.NewIntVar(
                0,
                most - maximum,
                f"{facts.attending_id}:{work_type.value}:above",
            )
            model.Add(count - above <= maximum)
            terms.add(_FLEXIBLE, above, most - maximum)

    for half_day, preferred in facts.preferred.items():
        literal = week_model.choices.get((half_day, preferred.work_type, preferred.clinic_id))
        if literal is not None:
            terms.add(_PREFERRED, 1 - literal, 1)
        # A preference the attending can no longer take (for example a
        # category a Fixed range now excludes) is simply unmatched.

    if not facts.full_week and facts.fill_goal > 0:
        generated = list(week_model.choices.values())
        if generated:
            unfilled = model.NewIntVar(0, facts.fill_goal, f"{facts.attending_id}:unfilled")
            model.Add(sum(generated) + unfilled >= facts.fill_goal)
            terms.add(_FILL, unfilled, facts.fill_goal)


def _value(solver, expression) -> int:
    if isinstance(expression, int):
        return expression
    return int(solver.Value(expression))


__all__ = [
    "AttendingPassResult",
    "precepting_demand",
    "schedule_attending_work",
]
