from collections.abc import Iterable
from datetime import UTC, datetime

from pydantic import Field, field_validator, model_validator

from rbs.models.attending import AttendingWorkAssignment, AttendingWorkType
from rbs.models.clinic import normalize_clinic_site_ids
from rbs.models.common import StrictModel
from rbs.models.enums import (
    RotationKind,
    Session,
    SolverEngineName,
    SolverStatus,
    Weekday,
)

_WEEKDAY_ORDER = {weekday: index for index, weekday in enumerate(Weekday)}
_SESSION_ORDER = {session: index for index, session in enumerate(Session)}


class AssignedAttendingWork(AttendingWorkAssignment):
    """One attending half-day of work carried by a schedule.

    The solve places these around hand-entered week-by-week work, which stays
    in the workspace case, and schedule editing can change them afterwards.
    The lock fields mirror :class:`AssignedClinic`: a locked item is a hard
    input for the next solve, and an unlocked one is only a stability
    preference.

    Hand-entered work moves here only while it needs a lock field: while it
    is locked, or explicitly unlocked inside the automatic lock window. It
    keeps ``hand_entered`` so it stays a hard input either way, and it
    returns to the case once neither field applies. Protected work masked by
    vacation, schedule dates, or another accepted assignment stays here as
    nonparticipating input; effective projections exclude it until the conflict
    is removed.
    """

    attending_id: str = Field(min_length=1)
    work_type: AttendingWorkType
    week: int = Field(ge=1)
    weekday: Weekday
    session: Session
    locked: bool = Field(
        default=False,
        description="Keeps this half-day unchanged when the schedule is solved again.",
    )
    automatic_lock_exempt: bool = Field(
        default=False,
        description=(
            "Records an explicit unlock while automatic through-today locking is enabled."
        ),
    )
    manual_override: bool = Field(
        default=False,
        description="Marks work placed or changed by hand after the solve.",
    )
    hand_entered: bool = Field(
        default=False,
        description=(
            "Hand-entered week-by-week work kept here for its lock state. A solve "
            "keeps it whether or not it is locked."
        ),
    )

    @model_validator(mode="after")
    def hand_entered_work_is_a_manual_override(self) -> "AssignedAttendingWork":
        if self.hand_entered and not self.manual_override:
            raise ValueError("hand-entered attending work must be marked as placed by hand")
        return self

    @property
    def is_protected_input(self) -> bool:
        """Durable work which temporary date or placement conflicts must not erase."""
        return self.hand_entered or self.locked or self.work_type is AttendingWorkType.SPECIAL_OTHER

    @property
    def key(self) -> tuple[str, int, Weekday, Session]:
        return self.attending_id, self.week, self.weekday, self.session


def ordered_attending_work(
    items: Iterable[AssignedAttendingWork],
) -> list[AssignedAttendingWork]:
    """Return attending work in schedule order, rejecting a doubled half-day."""
    ordered = sorted(
        items,
        key=lambda item: (
            item.attending_id,
            item.week,
            _WEEKDAY_ORDER[item.weekday],
            _SESSION_ORDER[item.session],
        ),
    )
    keys = [item.key for item in ordered]
    if len(keys) != len(set(keys)):
        raise ValueError("attending work must use each attending half-day at most once")
    return ordered


class AssignedClinic(StrictModel):
    weekday: Weekday
    session: Session
    site: str | None = None
    allowed_sites: list[str] = Field(
        default_factory=list,
        description="Sites allowed by the source rotation half-day; empty for legacy output.",
    )
    admin: bool = False
    locked: bool = Field(
        default=False,
        description="Prevents this clinic occurrence from being moved in the schedule editor.",
    )
    automatic_lock_exempt: bool = Field(
        default=False,
        description=(
            "Records an explicit unlock while automatic through-today locking is enabled."
        ),
    )
    manual_override: bool = Field(
        default=False,
        description=(
            "Marks a clinic occurrence that was deliberately placed outside the generated "
            "schedule or its ordinary assignment rules."
        ),
    )
    manual_override_added: bool = Field(
        default=False,
        description="Marks an occurrence added beyond the generated weekly clinic load.",
    )
    manual_override_original_site: str | None = Field(
        default=None,
        description="Original site retained while a manual site reassignment is active.",
    )
    week: int | None = Field(
        default=None,
        description="When set, this slot applies to that week only.",
    )

    @model_validator(mode="before")
    @classmethod
    def normalize_site_fields(cls, value):
        if not isinstance(value, dict):
            return value
        normalized = dict(value)
        if normalized.get("site") is not None:
            normalized["site"] = normalize_clinic_site_ids([normalized["site"]])[0]
        if normalized.get("manual_override_original_site") is not None:
            normalized["manual_override_original_site"] = normalize_clinic_site_ids(
                [normalized["manual_override_original_site"]]
            )[0]
        if "allowed_sites" in normalized:
            normalized["allowed_sites"] = normalize_clinic_site_ids(
                list(normalized.get("allowed_sites") or [])
            )
        return normalized


class Assignment(StrictModel):
    resident_id: str
    rotation_id: str
    kind: RotationKind = RotationKind.STANDARD
    elective: bool = Field(
        default=False,
        description=(
            "The service fills Elective curriculum time. Mandatory services retain their "
            "normal kind while this marker supplies Elective display semantics."
        ),
    )
    elective_fallback: bool = Field(
        default=False,
        description=(
            "The assignment is Clinic filling otherwise unmatched direct Elective time."
        ),
    )
    start_week: int = Field(ge=1)
    end_week: int = Field(ge=1)
    weeks: list[int] = Field(min_length=1)
    block_start_week: int | None = Field(
        default=None,
        ge=1,
        description="Start of the source block configuration.",
    )
    block_duration_weeks: int | None = Field(
        default=None,
        ge=1,
        le=5,
        description="Duration of the source training-level block configuration.",
    )
    clinic_slots: list[AssignedClinic] = Field(default_factory=list)
    manual_clinic_baselines: dict[int, int] = Field(
        default_factory=dict,
        description=(
            "Original weekly clinic-slot counts captured before manual additions or removals."
        ),
    )
    vacation_weeks_during_block: list[int] = Field(default_factory=list)
    locked_weeks: list[int] = Field(default_factory=list)

    @property
    def has_empty_clinic_schedule(self) -> bool:
        """An explicit block with no slots has no scheduled attendance.

        Older, unshaped Clinic assignments used an empty template to mean
        the regular week. An edited template can also be deliberately empty.
        """
        return not self.clinic_slots and (
            self.block_start_week is not None or bool(self.manual_clinic_baselines)
        )

    @model_validator(mode="after")
    def consistent_range(self) -> "Assignment":
        expected = list(range(self.start_week, self.end_week + 1))
        if self.end_week < self.start_week or self.weeks != expected:
            raise ValueError(
                "assignment weeks must be the contiguous range from start_week through end_week"
            )
        if (self.block_start_week is None) != (self.block_duration_weeks is None):
            raise ValueError("block_start_week and block_duration_weeks must be set together")
        if self.block_start_week is not None and self.block_duration_weeks is not None:
            block_end = self.block_start_week + self.block_duration_weeks - 1
            if self.start_week < self.block_start_week or self.end_week > block_end:
                raise ValueError("assignment range must fit inside its source block")
        week_set = set(self.weeks)
        if not set(self.vacation_weeks_during_block) <= week_set:
            raise ValueError("vacation_weeks_during_block must be within assignment weeks")
        if not set(self.locked_weeks) <= week_set:
            raise ValueError("locked_weeks must be within assignment weeks")
        if not set(self.manual_clinic_baselines) <= week_set:
            raise ValueError("manual_clinic_baselines must be within assignment weeks")
        if any(count < 0 for count in self.manual_clinic_baselines.values()):
            raise ValueError("manual_clinic_baselines cannot contain negative counts")
        for slot in self.clinic_slots:
            if slot.week is not None and slot.week not in week_set:
                raise ValueError("week-specific clinic slots must be within assignment weeks")
        if self.elective_fallback and (
            not self.elective or self.kind is not RotationKind.CLINIC
        ):
            raise ValueError(
                "elective_fallback requires an Elective-marked Clinic assignment"
            )
        return self


class WeekCoverage(StrictModel):
    week: int = Field(ge=1)
    rotation_id: str
    elective: bool = False
    resident_ids: list[str]


class ScheduleMetrics(StrictModel):
    elective_fallback_blocks: int = Field(default=0, ge=0)
    elective_preference_rank_counts: list[int] = Field(
        default_factory=list,
        description="Matched request counts by one-based preference rank.",
    )
    primary_site_attending_sessions: int | None = Field(default=None, ge=0)
    primary_site_weekly_min: int | None = Field(default=None, ge=0)
    primary_site_weekly_max: int | None = Field(default=None, ge=0)
    primary_site_weekly_spread: int | None = Field(default=None, ge=0)
    clinic_block_weekly_min: int | None = Field(default=None, ge=0)
    clinic_block_weekly_max: int | None = Field(default=None, ge=0)
    clinic_block_weekly_spread: int | None = Field(default=None, ge=0)
    clinic_weekly_session_min: int | None = Field(default=None, ge=0)
    clinic_weekly_session_max: int | None = Field(default=None, ge=0)
    clinic_weekly_session_spread: int | None = Field(default=None, ge=0)
    allocation_target_sessions: int | None = Field(default=None, ge=0)
    allocation_assigned_sessions: int | None = Field(default=None, ge=0)
    allocation_target_shortfall: int | None = Field(default=None, ge=0)
    attending_scheduled_half_days: int | None = Field(
        default=None,
        ge=0,
        description="Attending half-days the solve placed around hand-entered work.",
    )
    attending_precepting_half_days: int | None = Field(
        default=None,
        ge=0,
        description="Scheduled Precepting Clinic half-days at attending-managed clinics.",
    )
    attending_relaxed_weeks: int | None = Field(
        default=None,
        ge=0,
        description="Academic weeks in which some attending's required rules could not all be met.",
    )

    @field_validator("elective_preference_rank_counts")
    @classmethod
    def nonnegative_elective_rank_counts(cls, values: list[int]) -> list[int]:
        if any(value < 0 for value in values):
            raise ValueError("elective preference rank counts cannot be negative")
        return values

class SolverDiagnostic(StrictModel):
    """A structured, actionable explanation produced by the solver."""

    code: str = Field(min_length=1)
    message: str = Field(min_length=1)
    resident_ids: list[str] = Field(default_factory=list)
    special_rotation_ids: list[str] = Field(default_factory=list)
    weeks: list[int] = Field(default_factory=list)
    suggestions: list[str] = Field(default_factory=list)


class ScheduleMeta(StrictModel):
    """Final schedule outcome plus the raw solver-stage result."""

    academic_year: str
    engine: SolverEngineName
    # Final status after decode, post-processing, and invariant validation. A
    # heuristic post-process can produce a feasible final schedule even when
    # the underlying mathematical model was solved to optimality.
    status: SolverStatus
    solver_status: SolverStatus | None = None
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    wall_time_seconds: float | None = None
    solver_objective: float | None = None
    solver_best_bound: float | None = None
    postprocessed: bool = False
    source_instance_revision: int | None = Field(default=None, ge=1)
    metrics: ScheduleMetrics = Field(default_factory=ScheduleMetrics)
    validation_errors: list[str] = Field(default_factory=list)
    validation_warnings: list[str] = Field(default_factory=list)
    diagnostics: list[SolverDiagnostic] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

_SOLVER_FAILURE_DIAGNOSTIC_CODES = frozenset(
    {
        "time_limit_exceeded",
        "solve_interrupted",
        "model_build_error",
        "solver_error",
    }
)


class Schedule(StrictModel):
    meta: ScheduleMeta
    assignments: list[Assignment] = Field(default_factory=list)
    unassigned: list[str] = Field(
        default_factory=list,
        description="resident ids with no assignments",
    )
    attending_work: list[AssignedAttendingWork] = Field(
        default_factory=list,
        description=(
            "Attending half-days placed by the solve or edited in the schedule, outside "
            "hand-entered week-by-week work and the automatic academic Admin Time. "
            "May retain protected input temporarily hidden by dates or other accepted work."
        ),
    )

    @field_validator("attending_work")
    @classmethod
    def attending_work_is_distinct_and_ordered(
        cls,
        items: list[AssignedAttendingWork],
    ) -> list[AssignedAttendingWork]:
        return ordered_attending_work(items)

    @model_validator(mode="after")
    def assignments_do_not_overlap(self) -> "Schedule":
        seen: set[tuple[str, int]] = set()
        for assignment in self.assignments:
            for week in assignment.weeks:
                key = (assignment.resident_id, week)
                if key in seen:
                    raise ValueError(
                        f"overlapping assignments for {assignment.resident_id} in week {week}"
                    )
                seen.add(key)
        return self

    @property
    def week_grid(self) -> dict[str, dict[str, str]]:
        grid: dict[str, dict[str, str]] = {}
        for assignment in self.assignments:
            resident = grid.setdefault(assignment.resident_id, {})
            for week in assignment.weeks:
                resident[str(week)] = assignment.rotation_id
        return grid

    @property
    def elective_grid(self) -> dict[str, dict[str, bool]]:
        """Whether each assigned resident-week is Elective time."""
        grid: dict[str, dict[str, bool]] = {}
        for assignment in self.assignments:
            resident = grid.setdefault(assignment.resident_id, {})
            for week in assignment.weeks:
                resident[str(week)] = assignment.elective
        return grid

    def assignment_for(self, resident_id: str, week: int) -> Assignment | None:
        return next(
            (
                assignment
                for assignment in self.assignments
                if assignment.resident_id == resident_id and week in assignment.weeks
            ),
            None,
        )

    @property
    def is_working_draft(self) -> bool:
        """Whether this is an intentionally unsolved, editable schedule."""
        return (
            self.meta.status is SolverStatus.UNKNOWN
            and self.meta.solver_status is SolverStatus.UNKNOWN
            and not self.meta.validation_errors
            and not any(
                diagnostic.code in _SOLVER_FAILURE_DIAGNOSTIC_CODES
                for diagnostic in self.meta.diagnostics
            )
        )

    @property
    def coverage(self) -> list[WeekCoverage]:
        grouped: dict[tuple[int, str, bool], list[str]] = {}
        for assignment in self.assignments:
            for week in assignment.weeks:
                grouped.setdefault(
                    (week, assignment.rotation_id, assignment.elective),
                    [],
                ).append(assignment.resident_id)
        return [
            WeekCoverage(
                week=week,
                rotation_id=rotation_id,
                elective=elective,
                resident_ids=sorted(set(ids)),
            )
            for (week, rotation_id, elective), ids in sorted(grouped.items())
        ]

    def is_empty(self) -> bool:
        return not self.assignments
