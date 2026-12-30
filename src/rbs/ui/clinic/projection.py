"""Pure clinic-schedule queries shared by screens, exports, and editors."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from typing import Literal

from rbs.attending_schedule import effective_attending_schedule_week
from rbs.models.attending import ATTENDING_WORK_TYPE_LABELS, AttendingWorkType
from rbs.models.clinic import ClinicPolicy, clinic_slot_date
from rbs.models.curriculum import default_training_level_code
from rbs.models.enums import WEEKDAYS_MF, RotationKind, Session, Weekday
from rbs.models.instance import SchedulerInput
from rbs.models.resident import Resident
from rbs.models.schedule import Assignment, Schedule
from rbs.models.special import SpecialRotation, SpecialRotationKind

ACADEMIC_LABEL = "Academic Half Day"
ClinicScheduleView = Literal["residents", "attendings"]


@dataclass(frozen=True)
class AttendingOccupant:
    attending_id: str
    name: str
    work_type: AttendingWorkType
    site: str | None = None
    site_name: str | None = None
    description: str | None = None

    def work_label(self) -> str:
        label = ATTENDING_WORK_TYPE_LABELS[self.work_type]
        return f"{label} · {self.site_name}" if self.site_name else label

    def label(self) -> str:
        label = f"{self.name} · {self.work_label()}"
        return f"{label} · {self.description}" if self.description else label


def attending_occupancy(
    instance: SchedulerInput,
    schedule: Schedule | None = None,
    *,
    site: str | None = None,
) -> dict[tuple[int, Weekday, Session], list[AttendingOccupant]]:
    """Project accepted attending work, including dates, vacation and Admin Time."""
    board: dict[tuple[int, Weekday, Session], list[AttendingOccupant]] = {
        (week, day, session): []
        for week in range(1, instance.calendar.weeks + 1)
        for day in Weekday
        for session in Session
    }
    attendings = {attending.id: attending for attending in instance.attendings}
    work_by_week = instance.scheduled_attending_work(schedule)
    effective_weeks = (
        effective_attending_schedule_week(
            instance, attending, week, work_by_week=work_by_week,
        )
        for attending in instance.attendings
        for week in range(1, instance.calendar.weeks + 1)
    )
    for effective in effective_weeks:
        for assignment in effective.assignments:
            clinic_id = assignment.clinic_id
            if site is not None and clinic_id != site:
                continue
            calendar_day = clinic_slot_date(
                instance.calendar.first_week_start, effective.week, assignment.weekday,
            )
            if clinic_id and instance.clinic_policy.is_site_closed(clinic_id, calendar_day):
                continue
            board[(effective.week, assignment.weekday, assignment.session)].append(
                AttendingOccupant(
                    attending_id=effective.attending_id,
                    name=attendings[effective.attending_id].name,
                    work_type=assignment.work_type,
                    site=clinic_id,
                    site_name=instance.clinic_policy.site_name(clinic_id) if clinic_id else None,
                    description=assignment.description,
                )
            )
    for people in board.values():
        people.sort(key=lambda person: (
            person.name.rsplit(" ", 1)[-1].casefold(), person.name.casefold(), person.attending_id,
        ))
    return board

WEEKDAY_SHORT = {
    Weekday.MONDAY: "Mon",
    Weekday.TUESDAY: "Tue",
    Weekday.WEDNESDAY: "Wed",
    Weekday.THURSDAY: "Thu",
    Weekday.FRIDAY: "Fri",
    Weekday.SATURDAY: "Sat",
    Weekday.SUNDAY: "Sun",
}

SESSION_SHORT = {
    Session.MORNING: "AM",
    Session.AFTERNOON: "PM",
}


@dataclass(frozen=True)
class ClinicOccupant:
    resident_id: str
    name: str
    pgy: int
    admin: bool = False
    capacity_points: int = 1
    site: str | None = None
    site_name: str | None = None
    site_color: str | None = None
    site_light_color: str | None = None
    manual_override: bool = False
    training_level_code: str | None = None
    training_level_order: int | None = None

    def display_label(self) -> str:
        code = self.training_level_code or default_training_level_code(self.pgy)
        return f"{code} {self.name}"

    def label(self) -> str:
        text = self.display_label()
        if self.admin:
            return text + " · Admin"
        if self.site_name or self.site is not None:
            text += f" · {self.site_name or self.site}"
        return text


@dataclass(frozen=True)
class ClinicClosureView:
    """Closure details scoped to the clinic sites visible in one calendar view."""

    closed_site_ids: tuple[str, ...] = ()
    closed_site_names: tuple[str, ...] = ()
    name: str = ""
    all_selected_sites_closed: bool = False

    @property
    def is_closed(self) -> bool:
        return bool(self.closed_site_ids)

    @property
    def is_partial(self) -> bool:
        return self.is_closed and not self.all_selected_sites_closed

    def label(self) -> str:
        if self.all_selected_sites_closed:
            status = "Closed"
        else:
            status = f"{', '.join(self.closed_site_names)} closed"
        return f"{self.name} · {status}" if self.name else status


def clinic_weekdays(
    instance: SchedulerInput | None = None,
    *,
    view: ClinicScheduleView = "residents",
    schedule: Schedule | None = None,
) -> tuple[Weekday, ...]:
    """Return the weekdays needed by the clinic calendar projection."""
    days = set(WEEKDAYS_MF)
    if instance is not None:
        for site in instance.clinic_policy.sites:
            days.update(half_day.weekday for half_day in site.half_days)
            days.update(
                tuple(Weekday)[override.date.weekday()]
                for override in site.capacity_overrides
            )
        for rotation in instance.rotations:
            if rotation.clinic is not None:
                days.update(
                    slot.weekday
                    for slot in rotation.clinic.slots
                    if slot.weekday is not None
                )
        for resident in instance.residents:
            days.update(half_day.weekday for half_day in resident.clinic_half_days)
        days.update(
            tuple(Weekday)[special.start_date.weekday()]
            for special in instance.special_rotations
            if special.kind is SpecialRotationKind.EVENT
        )
        if view == "attendings":
            days.update(
                assignment.weekday
                for schedule in instance.attending_schedules
                for week in schedule.weeks
                for assignment in week.half_days
            )
            days.update(
                item.weekday
                for items in instance.scheduled_attending_work(schedule).values()
                for item in items
            )
            if (
                instance.attendings
                and instance.clinic_policy.academic_half_day_is_attending_admin_time
            ):
                # A program may run no recurring academic half-day, and a
                # one-week override may cancel its week instead of moving it.
                recurring = instance.clinic_policy.recurring_academic_half_day
                if recurring is not None:
                    days.add(recurring[0])
                days.update(
                    override.weekday
                    for override in instance.academic_half_day_overrides
                    if override.weekday is not None
                )
    return tuple(day for day in Weekday if day in days)


def half_days(
    instance: SchedulerInput | None = None,
    *,
    view: ClinicScheduleView = "residents",
    schedule: Schedule | None = None,
) -> list[tuple[Weekday, Session]]:
    return [
        (day, session)
        for day in clinic_weekdays(instance, view=view, schedule=schedule) for session in Session
    ]


def is_academic(policy: ClinicPolicy, weekday: Weekday, session: Session) -> bool:
    """Whether a slot matches the recurring program academic half-day."""
    return (weekday, session) == policy.recurring_academic_half_day


def is_academic_week(
    instance: SchedulerInput,
    week: int,
    weekday: Weekday,
    session: Session,
) -> bool:
    """Whether a slot is Academic after applying a week-specific override."""
    return instance.is_academic_half_day(week, weekday, session)


def clinic_kind_slots(instance: SchedulerInput) -> list[tuple[Weekday, Session]]:
    """Configured recurring sessions for all dedicated Clinic blocks."""
    slots = {
        (slot.weekday, slot.session)
        for rotation in instance.rotations
        if rotation.kind is RotationKind.CLINIC
        and rotation.clinic is not None
        and not rotation.clinic_hours_disabled
        for slot in rotation.clinic.slots
        if slot.weekday is not None
        and slot.session is not None
        and not is_academic(instance.clinic_policy, slot.weekday, slot.session)
    }
    return [slot for slot in half_days(instance) if slot in slots]


def clinic_kind_slots_for_week(
    instance: SchedulerInput,
    week: int,
    rotation_id: str | None = None,
) -> list[tuple[Weekday, Session]]:
    """Configured Clinic-block sessions after that week's Academic override."""
    rotations = [
        rotation
        for rotation in instance.rotations
        if rotation.kind is RotationKind.CLINIC
        and (rotation_id is None or rotation.id == rotation_id)
    ]
    configured = {
        (slot.weekday, slot.session)
        for rotation in rotations
        if rotation.clinic is not None and not rotation.clinic_hours_disabled
        for slot in rotation.clinic.slots
        if slot.weekday is not None and slot.session is not None
    }
    return [
        slot
        for slot in half_days(instance)
        if slot in configured and not is_academic_week(instance, week, *slot)
    ]


def clinic_closure_view(
    policy: ClinicPolicy,
    calendar_day: date,
    site: str | None = None,
) -> ClinicClosureView:
    """Return full/partial closure state for the selected clinic sites."""
    closure = policy.closure_on(calendar_day)
    if closure is None:
        return ClinicClosureView()
    selected_sites = (site,) if site is not None else policy.site_ids
    configured_closed = set(closure.sites)
    closed_ids = tuple(
        site_id for site_id in selected_sites if site_id in configured_closed
    )
    if not closed_ids:
        return ClinicClosureView()
    return ClinicClosureView(
        closed_site_ids=closed_ids,
        closed_site_names=tuple(policy.site_name(site_id) for site_id in closed_ids),
        name=closure.name,
        all_selected_sites_closed=len(closed_ids) == len(selected_sites),
    )


def occupancy(
    instance: SchedulerInput,
    schedule: Schedule | None,
) -> dict[tuple[int, Weekday, Session], list[ClinicOccupant]]:
    """Project resident attendance into each academic-week half-day."""
    policy = instance.clinic_policy
    board: dict[tuple[int, Weekday, Session], list[ClinicOccupant]] = {
        (week, day, session): []
        for week in range(1, instance.calendar.weeks + 1)
        for day, session in half_days(instance)
    }
    if schedule is None or schedule.is_empty():
        return board

    residents = instance.residents_by_id
    seen: dict[tuple[int, Weekday, Session], set[str]] = {
        key: set() for key in board
    }
    for assignment in schedule.assignments:
        resident = residents.get(assignment.resident_id)
        if resident is None:
            continue
        try:
            rotation = instance.rotation(assignment.rotation_id)
        except KeyError:
            continue
        vacation = set(resident.vacation_weeks)
        for occupant, week, weekday, session in _occupants_for(
            assignment,
            resident,
            instance,
            working_draft=schedule.is_working_draft,
        ):
            occupant = replace(
                occupant, capacity_points=instance.clinic_capacity_for_pgy(resident.pgy)
            )
            if rotation.away and not occupant.manual_override:
                continue
            if week in vacation and not occupant.manual_override:
                continue
            calendar_day = clinic_slot_date(
                instance.calendar.first_week_start,
                week,
                weekday,
            )
            if instance.special_rotations_for_resident(
                resident.id,
                calendar_day=calendar_day,
                session=session,
            ):
                continue
            if not occupant.manual_override and calendar_day in resident.days_off:
                continue
            if is_academic_week(instance, week, weekday, session):
                continue
            if occupant.site is not None and policy.is_site_closed(
                occupant.site,
                calendar_day,
            ):
                continue
            key = (week, weekday, session)
            if key not in board or occupant.resident_id in seen[key]:
                continue
            seen[key].add(occupant.resident_id)
            board[key].append(occupant)

    for people in board.values():
        people.sort(
            key=lambda person: (
                person.training_level_order
                if person.training_level_order is not None
                else person.pgy,
                person.admin,
                person.site is None,
                person.site or "",
                person.name,
                person.resident_id,
            )
        )
    return board


def clinic_headcount(people: list[ClinicOccupant]) -> int:
    """Residents who need an attending (Admin does not)."""
    return sum(1 for person in people if not person.admin)


def occupant_site(person: ClinicOccupant) -> str | None:
    if person.admin:
        return None
    return person.site


def site_capacity_points(people: list[ClinicOccupant], site: str) -> int:
    """Staffing load, excluding administrative sessions."""
    return sum(person.capacity_points for person in people if occupant_site(person) == site)


def site_headcount(people: list[ClinicOccupant], site: str) -> int:
    return sum(1 for person in people if occupant_site(person) == site)


def occupants_for_site(
    people: list[ClinicOccupant],
    site: str | None,
) -> list[ClinicOccupant]:
    """Return occupants visible in an all-sites or single-site view."""
    if site is None:
        return people
    return [person for person in people if occupant_site(person) == site]


def calendar_occupants(
    people: list[ClinicOccupant],
    policy: ClinicPolicy,
) -> list[ClinicOccupant]:
    """Order a calendar session by site, training level, and last name."""
    site_order = {site_id: index for index, site_id in enumerate(policy.site_ids)}

    def sort_key(person: ClinicOccupant) -> tuple:
        last_name = person.name.rsplit(" ", 1)[-1]
        site_index = (
            len(site_order)
            if person.admin
            else site_order.get(person.site or "", 999)
        )
        return (
            site_index,
            person.training_level_order
            if person.training_level_order is not None
            else person.pgy,
            last_name[:1].casefold(),
            last_name.casefold(),
            person.name.casefold(),
            person.resident_id,
        )

    return sorted(people, key=sort_key)


def attending_load(
    instance: SchedulerInput,
    schedule: Schedule | None,
    *,
    site: str | None = None,
) -> tuple[int, int]:
    """Return peak half-day attendings and total attending-sessions."""
    board = occupancy(instance, schedule)
    policy = instance.clinic_policy
    sites = (site,) if site is not None else policy.site_ids
    peak = 0
    total = 0
    for people in board.values():
        half_day = 0
        for this_site in sites:
            needed = policy.attendings_needed(
                site_capacity_points(people, this_site),
                this_site,
            )
            half_day += needed
            total += needed
        peak = max(peak, half_day)
    return peak, total


def weekly_attending_sessions(
    instance: SchedulerInput,
    schedule: Schedule | None,
    *,
    site: str | None = None,
) -> dict[int, int]:
    """Attending-sessions per week at one site or the primary site."""
    board = occupancy(instance, schedule)
    policy = instance.clinic_policy
    selected_site = site or policy.primary_site_id
    by_week = {
        week: 0 for week in range(1, instance.calendar.weeks + 1)
    }
    for (week, _weekday, _session), people in board.items():
        by_week[week] += policy.attendings_needed(
            site_capacity_points(people, selected_site),
            selected_site,
        )
    return by_week


def special_events_for_slot(
    instance: SchedulerInput,
    calendar_day: date,
    session: Session,
) -> tuple[SpecialRotation, ...]:
    """Return Clinic Calendar events occupying one dated half-day."""
    return tuple(
        special
        for special in instance.special_rotations
        if special.kind is SpecialRotationKind.EVENT
        and special.blocks(calendar_day, session)
    )


def _occupants_for(
    assignment: Assignment,
    resident: Resident,
    instance: SchedulerInput,
    *,
    working_draft: bool,
) -> list[tuple[ClinicOccupant, int, Weekday, Session]]:
    policy = instance.clinic_policy
    if assignment.has_empty_clinic_schedule:
        return []
    if any(slot.week is not None for slot in assignment.clinic_slots):
        rows: list[tuple[ClinicOccupant, int, Weekday, Session]] = []
        for slot in assignment.clinic_slots:
            if slot.week is None:
                continue
            # Reconciling a stale schedule clears removed sites while
            # retaining their half-days. Leave them open for reassignment.
            site = slot.site
            if site is None and not working_draft:
                site = policy.primary_site_id
            rows.append(
                (
                    _occupant(
                        resident,
                        instance,
                        admin=slot.admin,
                        site=None if slot.admin else site,
                        manual_override=slot.manual_override,
                    ),
                    slot.week,
                    slot.weekday,
                    slot.session,
                )
            )
        return rows
    if assignment.kind is RotationKind.CLINIC:
        templates = {
            (slot.weekday, slot.session): slot for slot in assignment.clinic_slots
        }
        admin_keys = {
            (slot.weekday, slot.session)
            for slot in assignment.clinic_slots
            if slot.admin
        }
        rows = []
        for week in assignment.weeks:
            for weekday, session in clinic_kind_slots_for_week(
                instance,
                week,
                assignment.rotation_id,
            ):
                admin = (weekday, session) in admin_keys
                template = templates.get((weekday, session))
                rows.append(
                    (
                        _occupant(
                            resident,
                            instance,
                            admin=admin,
                            site=None if admin else policy.primary_site_id,
                            manual_override=bool(
                                template and template.manual_override
                            ),
                        ),
                        week,
                        weekday,
                        session,
                    )
                )
        return rows
    rows = []
    for slot in assignment.clinic_slots:
        if slot.admin:
            continue
        for week in assignment.weeks:
            rows.append(
                (
                    _occupant(
                        resident,
                        instance,
                        site=slot.site or policy.primary_site_id,
                        manual_override=slot.manual_override,
                    ),
                    week,
                    slot.weekday,
                    slot.session,
                )
            )
    return rows


def _occupant(
    resident: Resident,
    instance: SchedulerInput,
    *,
    admin: bool = False,
    site: str | None = None,
    manual_override: bool = False,
) -> ClinicOccupant:
    policy = instance.clinic_policy
    # A stale schedule can outlive its clinic. Keep the half-day visible
    # without charging it to a different clinic's capacity.
    removed = site is not None and site not in policy.site_ids
    site_config = None if admin or site is None or removed else policy.site(site)
    site_name = None
    if not admin:
        site_name = site_config.name if site_config else (
            "Clinic removed" if removed else "Clinic unassigned"
        )
    return ClinicOccupant(
        resident_id=resident.id,
        name=resident.name,
        pgy=resident.pgy,
        training_level_code=instance.training_level_label(
            resident.pgy,
            compact=True,
        ),
        training_level_order=instance.training_level_sort_key(resident.pgy),
        admin=admin,
        site=site_config.id if site_config else None,
        site_name=site_name,
        site_color=site_config.color if site_config else None,
        site_light_color=site_config.light_color if site_config else None,
        manual_override=manual_override,
    )
