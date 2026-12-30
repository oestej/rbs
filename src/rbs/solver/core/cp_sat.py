"""OR-Tools CP-SAT scheduler facade.

Compilation, hard constraints, objective construction, decoding, post-processing,
and final validation live in separate modules so their statuses and metrics do
not get conflated.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

from rbs.models.enums import Session, SolverEngineName, SolverStatus
from rbs.models.instance import SolverConfig, SolverProblem
from rbs.models.schedule import Schedule, SolverDiagnostic, ordered_attending_work
from rbs.solver.attending_availability import AttendingWeekFacts, attending_week_facts
from rbs.solver.budget import BudgetExpired, SolveBudget, check_deadline
from rbs.solver.core.attending_assignment import schedule_attending_work
from rbs.solver.core.base import SchedulerEngine, empty_schedule
from rbs.solver.core.compile import compile_problem
from rbs.solver.core.context import CompiledProblem, ModelBuildError
from rbs.solver.core.decode import decode_solution, final_status_for
from rbs.solver.core.diagnostics import explain_infeasibility
from rbs.solver.diagnostic_summaries import validation_failure_diagnostics
from rbs.solver.failure_report import MODEL_NOT_BUILT_NOTE
from rbs.solver.planning import resolve_clinic_block_band
from rbs.solver.readiness import ReadinessIssue, ReadinessResult, check_solve_readiness
from rbs.solver.reference import (
    REFERENCE_LOCK_CONFLICT,
    honored_reference_lock_diagnostic,
    reference_clinic_lock_barriers,
    reference_lock_conflict_diagnostic,
    viable_reference_clinic_locks,
)
from rbs.solver.tuning import portfolio_plan


class CpSatEngine:
    name = SolverEngineName.CP_SAT

    def solve(
        self,
        instance: SolverProblem,
        *,
        options: SolverConfig,
        reference_schedule: Schedule | None = None,
    ) -> Schedule:
        reference_schedule = _compatible_reference(instance, reference_schedule)
        # Readiness does not depend on solver options, so relaxing the clinic
        # band below could never clear a configuration conflict.
        started = time.perf_counter()
        budget = SolveBudget(started, options.time_limit_seconds)
        readiness = check_solve_readiness(instance, reference_schedule=reference_schedule)
        if not readiness.ready:
            return self._model_not_built(
                instance, ModelBuildError("; ".join(readiness.errors), readiness.issues), started,
            )
        attending_facts = attending_week_facts(instance, reference_schedule)
        search_deadline = budget.search_deadline(attendings=any(
            facts.open_half_days for weekly in attending_facts.values() for facts in weekly
        ))
        automatic = resolve_clinic_block_band(instance, options)[2]
        candidates: list[Schedule] = []
        schedule = self._solve_portfolio(
            instance, options=options, reference_schedule=reference_schedule,
            attending_facts=attending_facts, readiness=readiness, started=started,
            deadline=budget.first_attempt_deadline(search_deadline, fallback=automatic),
            decode_deadline=budget.deadline,
            candidates=candidates,
        )
        if _needs_band_relaxation(instance, options, schedule):
            # Only the relaxed model can establish infeasibility of the program's
            # rules. Never return a proof about our optional band after a timeout.
            options = options.revised(auto_balance_clinic_blocks=False)
            candidates = []
            schedule = self._solve_portfolio(
                instance, options=options, reference_schedule=reference_schedule,
                attending_facts=attending_facts, readiness=readiness, started=started,
                deadline=search_deadline,
                decode_deadline=budget.deadline,
                candidates=candidates,
            )
            for candidate in candidates or [schedule]:
                candidate.meta.notes.append(
                    "Automatic clinic balance was dropped to allow more scheduling choices."
                )
        schedule = _complete_candidates(
            instance, candidates or [schedule], attending_facts,
            options=options, deadline=budget.deadline,
        )
        schedule = _with_infeasibility_diagnostics(
            instance, options, schedule, reference_schedule,
            deadline=budget.diagnostic_deadline(),
        )
        schedule.meta.wall_time_seconds = time.perf_counter() - started
        return schedule

    def _solve_portfolio(
        self,
        instance: SolverProblem,
        *,
        options: SolverConfig,
        reference_schedule: Schedule | None,
        attending_facts: dict[int, list[AttendingWeekFacts]] | None = None,
        readiness: ReadinessResult | None = None,
        started: float | None = None,
        deadline: float | None = None,
        decode_deadline: float | None = None,
        candidates: list[Schedule] | None = None,
    ) -> Schedule:
        """Race a few independent seeds and keep the best schedule.

        The search settles into one of two basins roughly at random, and extra
        time does not escape the worse one - measured flat from 30s to 240s. A
        handful of concurrent seeds does escape it. CP-SAT releases the GIL, so
        threads give real parallelism and the attempts share one wall clock.
        """
        try:
            from ortools.sat.python import cp_model
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError("the cp_sat engine requires the 'ortools' package") from exc

        if started is None:
            started = time.perf_counter()
        try:
            check_deadline(deadline)
            problem = compile_problem(
                instance,
                options,
                cp_model,
                reference_schedule=reference_schedule,
                attending_facts=attending_facts,
                readiness=readiness,
                deadline=deadline,
            )
        except BudgetExpired:
            return empty_schedule(
                instance, engine=self.name, status=SolverStatus.UNKNOWN,
                notes=["Solve time was exhausted while preparing the schedule."],
                diagnostics=[
                    SolverDiagnostic(
                        code="time_limit_exceeded",
                        message="Solve time was exhausted while preparing the schedule.",
                    )
                ],
                wall_time_seconds=time.perf_counter() - started,
            )
        except ModelBuildError as exc:
            return self._model_not_built(instance, exc, started)

        attempts, workers = portfolio_plan(options)
        decode_kwargs = (
            {"decode_deadline": decode_deadline}
            if decode_deadline is not None
            else {}
        )
        if attempts == 1:
            schedule = self._solve_once(
                problem,
                started=started,
                workers=workers,
                deadline=deadline,
                **decode_kwargs,
            )
            if candidates is not None:
                candidates.append(schedule)
            return schedule

        base = options.random_seed or 0
        with ThreadPoolExecutor(max_workers=attempts) as pool:
            schedules = list(
                pool.map(
                    lambda index: self._solve_once(
                        problem.clone_for_search(),
                        started=started,
                        workers=workers,
                        seed=base + index,
                        deadline=deadline,
                        **decode_kwargs,
                    ),
                    range(attempts),
                )
            )
        if candidates is not None:
            candidates.extend(schedules)
        best = min(schedules, key=_attempt_rank)
        best.meta.wall_time_seconds = time.perf_counter() - started
        if not best.is_empty():
            best.meta.notes = [
                *best.meta.notes,
                f"best of {attempts} concurrent solves x {workers} workers",
            ]
        return best

    def _model_not_built(
        self,
        instance: SolverProblem,
        error: ModelBuildError,
        started: float,
    ) -> Schedule:
        message = str(error)
        return empty_schedule(
            instance,
            engine=self.name,
            status=SolverStatus.INFEASIBLE,
            notes=[MODEL_NOT_BUILT_NOTE, message],
            diagnostics=_model_build_diagnostics(message, error.issues),
            wall_time_seconds=time.perf_counter() - started,
        )

    def _solve_once(
        self,
        problem: CompiledProblem,
        *,
        started: float,
        workers: int | None = None,
        seed: int | None = None,
        deadline: float | None = None,
        decode_deadline: float | None = None,
    ) -> Schedule:
        from ortools.sat.python import cp_model

        instance = problem.context.instance
        options = problem.context.options
        reference_schedule = problem.reference_schedule

        if deadline is None:
            deadline = started + options.time_limit_seconds
        effective_decode_deadline = decode_deadline if decode_deadline is not None else deadline
        search_deadline = deadline
        if effective_decode_deadline <= search_deadline:
            # Reserve a small slice of the budget for post-search staffing
            # polish and unequal-weight seating repair so search exhaustion
            # does not systematically starve decode_solution().
            polish_margin = min(1.0, options.time_limit_seconds * 0.05)
            if search_deadline - time.perf_counter() > polish_margin * 2:
                search_deadline = effective_decode_deadline - polish_margin
        worker_count = max(1, workers if workers is not None else options.num_workers)
        chosen_seed = seed if seed is not None else options.random_seed
        best_solver = None
        honored_locks, lock_barriers = _reference_lock_state(problem)

        has_stability = problem.clinic.stability_comparisons > 0
        has_quality = problem.clinic.quality_bound > 0
        stability_achieved: int | None = None
        stability_proven = not has_stability

        def new_solver(*, final_phase: bool, time_cap: float | None = None):
            remaining = search_deadline - time.perf_counter()
            if remaining <= 0:
                raise BudgetExpired("search time exhausted")
            if time_cap is not None:
                remaining = min(remaining, time_cap)
            phase_solver = cp_model.CpSolver()
            phase_solver.parameters.max_time_in_seconds = remaining
            phase_solver.parameters.num_search_workers = worker_count
            # Matching and stability tiers are exact lexicographic phases. The
            # configured relative gap applies only to the clinic quality phase.
            if final_phase and options.relative_gap is not None:
                phase_solver.parameters.relative_gap_limit = options.relative_gap
            if chosen_seed is not None:
                phase_solver.parameters.random_seed = chosen_seed
            return phase_solver

        def finish(
            phase_solver,
            status: SolverStatus,
            *,
            final_phase: bool,
        ) -> Schedule:
            if problem.clinic.has_objective:
                stability_value = _eval_expr(phase_solver, problem.clinic.stability_cost)
                quality_value = _eval_expr(phase_solver, problem.clinic.quality_cost)
                # Combine lexicographic tiers in arbitrary-precision Python ints
                # for portfolio ranking without imposing Big-M distortion or
                # int64 overflow risk inside CP-SAT.
                objective: float | None = float(
                    (problem.clinic.quality_bound + 1) * stability_value + quality_value
                )
            else:
                objective = None
            best_bound: float | None = None
            if final_phase and problem.clinic.has_objective:
                if has_quality:
                    if stability_proven:
                        pinned_stability = stability_achieved or 0
                        best_bound = float(
                            (problem.clinic.quality_bound + 1) * pinned_stability
                            + phase_solver.BestObjectiveBound()
                        )
                else:
                    best_bound = float(phase_solver.BestObjectiveBound())
            schedule = decode_solution(
                problem,
                phase_solver,
                status,
                solver_objective=objective,
                solver_best_bound=best_bound,
                deadline=effective_decode_deadline,
            )
            for key in sorted(
                honored_locks,
                key=_lock_sort_key,
            ):
                schedule.meta.diagnostics.append(
                    honored_reference_lock_diagnostic(
                        instance, reference_schedule, key
                    )
                )
            if honored_locks:
                count = len(honored_locks)
                schedule.meta.notes.append(
                    f"{count} locked clinic "
                    f"{'session' if count == 1 else 'sessions'} "
                    "fell on a clinic day the rotation doesn't allow; an extra "
                    f"{'session was' if count == 1 else 'sessions were'} scheduled "
                    "to keep the lock"
                )
            schedule.meta.wall_time_seconds = time.perf_counter() - started
            return schedule

        def no_solution(phase_solver, result) -> Schedule:
            solver_status = _status(result, cp_model)
            notes = [f"CP-SAT returned {phase_solver.StatusName(result)}"]
            diagnostics: list[SolverDiagnostic] = []
            if solver_status is SolverStatus.UNKNOWN:
                notes.append(
                    f"no feasible schedule within {options.time_limit_seconds:g}s"
                )
                diagnostics.append(
                    SolverDiagnostic(
                        code="time_limit_exceeded",
                        message=(
                            f"No feasible schedule was found within "
                            f"{options.time_limit_seconds:g}s."
                        ),
                    )
                )
            if solver_status is SolverStatus.INFEASIBLE and lock_barriers:
                diagnostics.append(
                    reference_lock_conflict_diagnostic(
                        instance, reference_schedule, lock_barriers
                    )
                )
            return empty_schedule(
                instance,
                engine=self.name,
                status=solver_status,
                notes=notes,
                diagnostics=diagnostics,
                wall_time_seconds=time.perf_counter() - started,
            )

        matching_phases = []
        if problem.matching.fallback_literals:
            matching_phases.append(
                ("fallback", problem.matching.fallback_count, False, 0)
            )
        matching_phases.extend(
            (f"rank-{rank}", expression, True, len(literals))
            for rank, (expression, literals) in enumerate(
                zip(
                    problem.matching.rank_counts,
                    problem.matching.rank_literals,
                    strict=True,
                ),
                start=1,
            )
            if literals
        )

        try:
            for _label, expression, maximize, theoretical_best in matching_phases:
                if best_solver is not None and time.perf_counter() >= search_deadline:
                    return finish(best_solver, SolverStatus.FEASIBLE, final_phase=False)
                if maximize:
                    problem.context.model.Maximize(expression)
                else:
                    problem.context.model.Minimize(expression)
                phase_solver = new_solver(final_phase=False)
                result = phase_solver.Solve(problem.context.model)
                phase_status = _status(result, cp_model)
                if phase_status not in {SolverStatus.OPTIMAL, SolverStatus.FEASIBLE}:
                    if best_solver is not None:
                        return finish(
                            best_solver,
                            SolverStatus.FEASIBLE,
                            final_phase=False,
                        )
                    return no_solution(phase_solver, result)
                best_solver = phase_solver
                achieved = int(round(phase_solver.ObjectiveValue()))
                tier_proven = (
                    phase_status is SolverStatus.OPTIMAL
                    or achieved == theoretical_best
                )
                if not tier_proven:
                    return finish(
                        phase_solver,
                        SolverStatus.FEASIBLE,
                        final_phase=False,
                    )
                problem.context.model.Add(expression == achieved)
                _hint_from_solver(problem, phase_solver)

            if has_stability:
                if best_solver is not None and time.perf_counter() >= search_deadline:
                    return finish(best_solver, SolverStatus.FEASIBLE, final_phase=False)
                problem.context.model.Minimize(problem.clinic.stability_cost)
                remaining_for_stability = search_deadline - time.perf_counter()
                stability_cap = (
                    remaining_for_stability * 0.6
                    if has_quality and remaining_for_stability > 0
                    else None
                )
                stability_solver = new_solver(final_phase=False, time_cap=stability_cap)
                result = stability_solver.Solve(problem.context.model)
                phase_status = _status(result, cp_model)
                if phase_status not in {SolverStatus.OPTIMAL, SolverStatus.FEASIBLE}:
                    if best_solver is not None:
                        return finish(
                            best_solver,
                            SolverStatus.FEASIBLE,
                            final_phase=False,
                        )
                    return no_solution(stability_solver, result)
                best_solver = stability_solver
                stability_achieved = int(round(stability_solver.ObjectiveValue()))
                stability_proven = (
                    phase_status is SolverStatus.OPTIMAL or stability_achieved == 0
                )
                if not has_quality:
                    return finish(
                        stability_solver,
                        SolverStatus.OPTIMAL if stability_proven else SolverStatus.FEASIBLE,
                        final_phase=True,
                    )
                if stability_proven:
                    problem.context.model.Add(
                        problem.clinic.stability_cost == stability_achieved
                    )
                else:
                    problem.context.model.Add(
                        problem.clinic.stability_cost <= stability_achieved
                    )
                _hint_from_solver(problem, stability_solver)

            if not has_quality and best_solver is not None:
                return finish(best_solver, SolverStatus.OPTIMAL, final_phase=True)

            if best_solver is not None and time.perf_counter() >= search_deadline:
                return finish(best_solver, SolverStatus.FEASIBLE, final_phase=False)
            if has_quality:
                problem.context.model.Minimize(problem.clinic.quality_cost)
            else:
                problem.context.model.Minimize(0)
            final_solver = new_solver(final_phase=has_quality)
            result = final_solver.Solve(problem.context.model)
        except (KeyboardInterrupt, BudgetExpired) as exc:
            if best_solver is not None:
                return finish(best_solver, SolverStatus.FEASIBLE, final_phase=False)
            timed_out = isinstance(exc, BudgetExpired)
            note = (
                "Solve time was exhausted before a complete schedule was found."
                if timed_out
                else "solve interrupted"
            )
            return empty_schedule(
                instance,
                engine=self.name,
                status=SolverStatus.UNKNOWN,
                notes=[note],
                diagnostics=[
                    SolverDiagnostic(
                        code="time_limit_exceeded" if timed_out else "solve_interrupted",
                        message=(
                            "Solve time was exhausted before a complete schedule was found."
                            if timed_out
                            else "The solve was interrupted before a complete schedule was found."
                        ),
                    )
                ],
                wall_time_seconds=time.perf_counter() - started,
            )

        solver_status = _status(result, cp_model)
        if solver_status not in {SolverStatus.OPTIMAL, SolverStatus.FEASIBLE}:
            if best_solver is not None:
                return finish(best_solver, SolverStatus.FEASIBLE, final_phase=False)
            return no_solution(final_solver, result)
        effective_final_status = (
            solver_status
            if stability_proven
            else SolverStatus.FEASIBLE
        )
        return finish(final_solver, effective_final_status, final_phase=True)


def _complete_candidates(
    instance: SolverProblem,
    candidates: list[Schedule],
    facts: dict[int, list[AttendingWeekFacts]],
    *, options: SolverConfig, deadline: float,
) -> Schedule:
    """Keep alternatives until a complete schedule passes independent validation."""
    ordered = sorted(candidates, key=_attempt_rank)
    usable = [candidate for candidate in ordered
              if candidate.meta.status in {SolverStatus.OPTIMAL, SolverStatus.FEASIBLE}
              and not candidate.meta.validation_errors]
    completed = []
    for index, candidate in enumerate(usable):
        now = time.perf_counter()
        # A difficult first candidate must not consume every alternative's chance.
        candidate_deadline = min(
            deadline, now + max(0.0, deadline - now) / (len(usable) - index),
        )
        result = _with_attending_work(
            instance, candidate, facts, options=options, deadline=candidate_deadline,
        )
        completed.append(result)
        if (result.meta.status in {SolverStatus.OPTIMAL, SolverStatus.FEASIBLE}
                and not result.meta.validation_errors):
            return result
    return min(completed or ordered, key=_attempt_rank)


def _with_attending_work(
    instance: SolverProblem,
    schedule: Schedule,
    facts: dict[int, list[AttendingWeekFacts]],
    *,
    options: SolverConfig,
    deadline: float,
) -> Schedule:
    """Name the attendings the chosen schedule needs and fill their weeks.

    The portfolio retains alternatives until this pass succeeds. The block
    solve reserved enough precepting at attending-managed clinics, so the
    pass only has to decide who precepts and what everyone does with the
    rest of their week. The finished schedule is validated again against
    the preceptors it actually names.
    """
    # A successful attending-only solve has no resident assignments. It still
    # needs this pass to restore reference locks and fill the attending weeks.
    if (
        not instance.attendings
        or schedule.meta.validation_errors
        or schedule.meta.status not in {SolverStatus.OPTIMAL, SolverStatus.FEASIBLE}
    ):
        return schedule
    from ortools.sat.python import cp_model

    from rbs.solver.validation import validate_schedule

    started = time.perf_counter()
    result = schedule_attending_work(
        instance, schedule, facts, cp_model,
        num_workers=options.num_workers, deadline=deadline,
    )
    if result.unfinished_weeks:
        count = len(result.unfinished_weeks)
        message = (
            f"Solve time ran out with {count} attending "
            f"{'week' if count == 1 else 'weeks'} unfinished. Increase the time limit and retry."
        )
        return empty_schedule(
            instance,
            engine=schedule.meta.engine,
            status=SolverStatus.UNKNOWN,
            notes=[message],
            diagnostics=[SolverDiagnostic(code="time_limit_exceeded", message=message)],
        )
    notes = [
        *schedule.meta.notes,
        (
            f"attending schedule: {result.scheduled_half_days} half-days placed around "
            "hand-entered work"
        ),
    ]
    if result.relaxed_weeks:
        count = len(result.relaxed_weeks)
        notes.append(
            f"attending rules could not all be met in {count} "
            f"{'week' if count == 1 else 'weeks'}; see the attending schedule checks"
        )
    if result.suppressed_work:
        count = len(result.suppressed_work)
        notes.append(
            f"{count} protected attending "
            f"{'half-day' if count == 1 else 'half-days'} preserved while unavailable; "
            "see attending Schedule checks for dates and reasons"
        )
    if result.released_locks:
        count = len(result.released_locks)
        notes.append(
            f"{count} locked attending {'half-day was' if count == 1 else 'half-days were'} "
            "released because vacation, schedule dates, hand-entered work, or changed "
            "clinic staffing no longer allow that work"
        )
    metrics = schedule.meta.metrics.model_copy(
        update={
            "attending_scheduled_half_days": result.scheduled_half_days,
            "attending_precepting_half_days": result.precepting_half_days,
            "attending_relaxed_weeks": len(result.relaxed_weeks),
        }
    )
    attending_work = ordered_attending_work(result.work)
    postprocessed = schedule.meta.postprocessed or attending_work != schedule.attending_work
    updated = schedule.model_copy(
        update={
            "attending_work": attending_work,
            "meta": schedule.meta.model_copy(
                update={
                    "metrics": metrics,
                    "notes": notes,
                    "postprocessed": postprocessed,
                    "status": final_status_for(
                        schedule.meta.status, postprocessed=postprocessed, valid=True,
                    ),
                    "wall_time_seconds": (schedule.meta.wall_time_seconds or 0.0)
                    + (time.perf_counter() - started),
                }
            ),
        }
    )
    validation = validate_schedule(instance, updated)
    if not validation.errors:
        return updated
    diagnostics = [
        *validation_failure_diagnostics(instance, updated, validation.errors),
        *(
            _uncovered_precepting_diagnostic(instance, key, missing)
            for key, missing in result.uncovered
        ),
    ]
    updated.meta = updated.meta.model_copy(
        update={
            "status": final_status_for(
                updated.meta.solver_status or updated.meta.status,
                postprocessed=updated.meta.postprocessed,
                valid=False,
            ),
            "validation_errors": list(validation.errors),
            "diagnostics": diagnostics,
        }
    )
    return updated


def _uncovered_precepting_diagnostic(
    instance: SolverProblem,
    key: tuple,
    missing: int,
) -> SolverDiagnostic:
    clinic_id, week, weekday, session = key
    clinic = instance.clinic_policy.site_name(clinic_id)
    half_day = "AM" if session is Session.MORNING else "PM"
    noun = "attending" if missing == 1 else "attendings"
    return SolverDiagnostic(
        code="attending_precepting_shortfall",
        message=(
            f"{clinic} needs {missing} more precepting {noun} on "
            f"{weekday.value.title()} {half_day} in week {week}."
        ),
        weeks=[week],
        suggestions=[
            f"Check vacation, schedule dates, and Fixed ranges for attendings who "
            f"could precept at {clinic}.",
            f"Add Precepting Clinic work at {clinic} by hand for that half-day.",
        ],
    )


def _attempt_rank(schedule: Schedule) -> tuple:
    """Order attempts by the same lexicographic tiers used inside each solve.

    Validity outranks every tier below it. Clinic-site allocation runs after the
    search, so one seed can post-process into a capacity violation while another
    stays valid, and the invalid attempt is free to carry the better objective.
    The caller cannot use it either way: an attempt with validation errors is
    reported as ``unknown`` and refused downstream.
    """
    objective = schedule.meta.solver_objective
    metrics = schedule.meta.metrics
    return (
        schedule.is_empty(),
        bool(schedule.meta.validation_errors),
        metrics.elective_fallback_blocks,
        *(-count for count in metrics.elective_preference_rank_counts),
        objective if objective is not None else float("inf"),
    )


def _needs_band_relaxation(
    instance: SolverProblem,
    options: SolverConfig,
    schedule: Schedule,
) -> bool:
    """Whether an automatic clinic band is what made this solve come back empty."""
    if not schedule.is_empty():
        return False
    _low, _high, automatic = resolve_clinic_block_band(instance, options)
    return automatic


def _lock_sort_key(item) -> tuple:
    return (item[0], item[1], item[2].value, item[3].value)


def _reference_lock_state(problem) -> tuple[dict, dict]:
    """Split reference clinic locks into honored ones and barriers.

    Honored locks were kept through a one-off extra session and warn on
    success. Barriers explain the locks no extra session can rescue; they
    stay enforced, so they are the prime suspects when the solve is
    infeasible.
    """
    reference = problem.reference_schedule
    if reference is None:
        return {}, {}
    instance = problem.context.instance
    occurrences = {
        occurrence.key: occurrence for occurrence in problem.context.occurrences
    }
    viable = viable_reference_clinic_locks(
        instance,
        reference,
        occurrences,
        problem.context.starts,
    )
    recorded = problem.clinic.synthetic_reference_locks
    honored = {key: state for key, state in viable.items() if key in recorded}
    barriers = {
        key: barrier
        for key, barrier in reference_clinic_lock_barriers(
            instance,
            reference,
            occurrences,
            problem.context.starts,
        ).items()
        # Only a lock that compiled to a hard equality can contradict the
        # model. A barrier without entries (a vacation week, for example)
        # adds no constraint, so it cannot be the cause.
        if any(
            weekday is key[2] and session is key[3]
            for _keys, weekday, session, _literal in problem.clinic.in_clinic.get(
                (key[0], key[1]), ()
            )
        )
    }
    return honored, barriers


def _with_infeasibility_diagnostics(
    instance: SolverProblem,
    options: SolverConfig,
    schedule: Schedule,
    reference_schedule: Schedule | None = None,
    *, deadline: float | None = None,
) -> Schedule:
    if schedule.meta.status is not SolverStatus.INFEASIBLE:
        return schedule
    # A reference-lock conflict is provisional: the focused probes below run
    # without the previous draft, so a conclusive one supersedes it. The
    # reference explanation is restored only when the probes find nothing.
    provisional = [
        diagnostic
        for diagnostic in schedule.meta.diagnostics
        if diagnostic.code == REFERENCE_LOCK_CONFLICT
    ]
    if provisional:
        schedule.meta.diagnostics = [
            diagnostic
            for diagnostic in schedule.meta.diagnostics
            if diagnostic.code != REFERENCE_LOCK_CONFLICT
        ]
    # A compile-time configuration error already names the exact problem. Do
    # not replace it with resident-level probes that will all fail for the same
    # shared reason. Coverage-build errors are the exception: the focused
    # probes can tell whether vacation-like weeks are the actual cause.
    if schedule.meta.diagnostics and not _needs_coverage_diagnosis(schedule):
        return schedule
    diagnostics = explain_infeasibility(
        instance, options, reference_schedule, deadline=deadline,
    )
    if not diagnostics:
        if provisional:
            schedule.meta.diagnostics = [
                *schedule.meta.diagnostics,
                *provisional,
            ]
            schedule.meta.notes = [
                *schedule.meta.notes,
                *(diagnostic.message for diagnostic in provisional),
            ]
        return schedule
    schedule.meta.diagnostics = diagnostics
    schedule.meta.notes = [
        *schedule.meta.notes,
        *(diagnostic.message for diagnostic in diagnostics),
    ]
    return schedule


def _model_build_diagnostics(
    message: str,
    issues: tuple[ReadinessIssue, ...],
) -> list[SolverDiagnostic]:
    """Keep each readiness conflict structured instead of joining them.

    Compilation checks solve readiness before building the model and raises
    with the issues it found, so reporting each one keeps its code and
    suggestions; any other build error keeps the single consolidated
    diagnostic.
    """
    if not issues:
        return [
            SolverDiagnostic(
                code="model_build_error",
                message=message,
                suggestions=[
                    "Review the named rotation, block, or lock configuration."
                ],
            )
        ]
    return [
        SolverDiagnostic(
            code=issue.code,
            message=issue.message,
            suggestions=list(issue.suggestions),
        )
        for issue in issues
    ]


def _needs_coverage_diagnosis(schedule: Schedule) -> bool:
    if len(schedule.meta.diagnostics) != 1:
        return False
    diagnostic = schedule.meta.diagnostics[0]
    if diagnostic.code != "model_build_error":
        return False
    return any(
        marker in diagnostic.message
        for marker in (
            " has no covering block",
            " has no legal start weeks for ",
        )
    )


def _compatible_reference(
    instance: SolverProblem,
    reference_schedule: Schedule | None,
) -> Schedule | None:
    if (
        reference_schedule is None
        or (reference_schedule.is_empty() and not reference_schedule.attending_work)
        or reference_schedule.meta.academic_year != instance.academic_year
    ):
        # A draft with no resident assignments can still hold attending work
        # locked by hand, which the solve must keep.
        return None
    return reference_schedule


def get_cp_sat_engine() -> SchedulerEngine:
    return CpSatEngine()


def _eval_expr(solver, expression) -> int:
    if isinstance(expression, int):
        return expression
    return int(solver.Value(expression))


def _hint_from_solver(problem: CompiledProblem, phase_solver) -> None:
    """Warm-start the next lexicographic phase from the current incumbent."""
    model = problem.context.model
    model.ClearHints()
    for literal in problem.context.placements.values():
        model.AddHint(literal, int(phase_solver.Value(literal)))
    for decision in problem.clinic.decisions.values():
        for literal in decision.selected:
            model.AddHint(literal, int(phase_solver.Value(literal)))
    envelope = getattr(problem.context, "attending_envelope", None)
    if envelope is not None:
        for variable in envelope.generated.values():
            model.AddHint(variable, int(phase_solver.Value(variable)))


def _status(result, cp_model) -> SolverStatus:
    if result == cp_model.MODEL_INVALID:
        raise RuntimeError("CP-SAT rejected the block model as invalid")
    return {
        cp_model.OPTIMAL: SolverStatus.OPTIMAL,
        cp_model.FEASIBLE: SolverStatus.FEASIBLE,
        cp_model.INFEASIBLE: SolverStatus.INFEASIBLE,
        cp_model.UNKNOWN: SolverStatus.UNKNOWN,
    }.get(result, SolverStatus.UNKNOWN)
