"""Clinic policy: the composition root for sites, rules, and allocation."""

from __future__ import annotations

from datetime import date
from functools import cached_property
from typing import Any

from pydantic import Field, field_validator, model_validator

from rbs.models.clinic_rules import ClinicAllocationRule, ClinicClosureDay, ClinicSlot
from rbs.models.clinic_site import (
    ALL_CLINIC_SITES,
    ClinicSiteConfig,
    normalize_clinic_site_ids,
)
from rbs.models.common import StrictModel
from rbs.models.enums import Session, Weekday


class ClinicPolicy(StrictModel):
    """Clinic directory, allocation targets, and shared academic rules."""

    sites: list[ClinicSiteConfig] = Field(min_length=1)
    allocation_rules: list[ClinicAllocationRule] = Field(default_factory=list)
    primary_site_id: str = Field(
        description=(
            "Configurable deterministic fallback for flexible sessions and "
            "solver-stage staffing estimates."
        )
    )
    # The aggregate closure list is a read view rebuilt from the sites on
    # every validation. The editor and scheduling code use each
    # ClinicSiteConfig.closure_days list as the source of truth.
    closure_days: list[ClinicClosureDay] = Field(default_factory=list)
    academic: ClinicSlot = Field(description="Recurring program-wide academic half-day.")
    academic_half_day_is_attending_admin_time: bool = Field(
        default=True,
        description=(
            "Whether each week's effective academic half-day is automatically "
            "reserved as Admin Time for active attendings."
        ),
    )
    notes: str = ""

    @field_validator("primary_site_id")
    @classmethod
    def normalize_site_reference(cls, value: str) -> str:
        normalized = normalize_clinic_site_ids([value])
        if normalized == [ALL_CLINIC_SITES]:
            raise ValueError("clinic policy site references must select one configured site")
        return normalized[0]

    @field_validator("closure_days")
    @classmethod
    def unique_closure_dates(
        cls,
        closure_days: list[ClinicClosureDay],
    ) -> list[ClinicClosureDay]:
        dates = [closure.date for closure in closure_days]
        if len(dates) != len(set(dates)):
            raise ValueError("clinic closure dates must be unique")
        return sorted(closure_days, key=lambda closure: closure.date)

    def revised(self, **updates: Any) -> ClinicPolicy:
        """Revalidate edits while keeping derived policy views aligned with ``sites``."""
        cls = type(self)
        allowed = set(cls.model_fields) | {
            field.alias for field in cls.model_fields.values() if field.alias is not None
        }
        unknown = {key: value for key, value in updates.items() if key not in allowed}
        known_updates = {key: value for key, value in updates.items() if key in allowed}
        draft = self.model_copy(update=known_updates) if known_updates else self
        payload = draft.model_dump(mode="json")
        if "sites" in known_updates:
            if "closure_days" not in known_updates:
                payload.pop("closure_days", None)
            if "allocation_rules" not in known_updates:
                payload.pop("allocation_rules", None)
        if unknown:
            payload.update(unknown)
        return cls.model_validate(payload)

    @model_validator(mode="before")
    @classmethod
    def sync_derived_views(cls, value: Any) -> Any:
        """Keep each site's lists and the policy-level views in sync.

        Site-authored allocation rules are hoisted to the policy level,
        missing overall allocation entries default to zero targets, and
        every rule is distributed back to its clinic. A top-level closure
        list wins when present and is persisted under each clinic without
        clobbering distinct per-site closure names on round trips; otherwise
        the aggregate is rebuilt from the sites.
        """
        if not isinstance(value, dict):
            return value
        migrated = dict(value)
        raw_sites = migrated.get("sites")
        if isinstance(raw_sites, list):
            migrated["sites"] = [
                site.model_dump(mode="json")
                if isinstance(site, ClinicSiteConfig)
                else dict(site)
                if isinstance(site, dict)
                else site
                for site in raw_sites
            ]
        sites = migrated.get("sites", [])

        def _normalized_id(raw_id: Any) -> str:
            if not isinstance(raw_id, str):
                return str(raw_id)
            return raw_id.strip().lower().replace("-", "_")

        site_ids = [
            _normalized_id(site.get("id")) for site in sites if isinstance(site, dict)
        ]

        nested_rules: list[dict[str, Any]] = []
        for site in sites:
            if not isinstance(site, dict):
                continue
            site_key = _normalized_id(site.get("id"))
            for rule_value in site.get("allocation_rules") or []:
                rule = (
                    rule_value.model_dump(mode="json")
                    if isinstance(rule_value, ClinicAllocationRule)
                    else dict(rule_value)
                    if isinstance(rule_value, dict)
                    else None
                )
                if rule is None:
                    continue
                rule["clinic_id"] = site_key
                nested_rules.append(rule)
        if "allocation_rules" not in migrated and nested_rules:
            migrated["allocation_rules"] = nested_rules
        top_rules = migrated.get("allocation_rules")
        if isinstance(top_rules, list) and any(
            not isinstance(rule, (dict, ClinicAllocationRule)) for rule in top_rules
        ):
            # Let Pydantic reject malformed non-dict entries cleanly.
            return migrated
        raw_rules = [
            rule.model_dump(mode="json")
            if isinstance(rule, ClinicAllocationRule)
            else dict(rule)
            for rule in (top_rules or [])
        ]
        grouped_rules: dict[tuple[str, Any], list[dict[str, Any]]] = {}
        for rule in raw_rules:
            if isinstance(rule.get("clinic_id"), str):
                rule["clinic_id"] = _normalized_id(rule["clinic_id"])
            raw_pgy = rule.get("pgy")
            if rule.get("resident_id") is not None:
                scope: tuple[str, Any] = ("resident", str(rule["resident_id"]))
            elif raw_pgy is not None:
                try:
                    scope = ("pgy", int(raw_pgy))
                except (TypeError, ValueError):
                    return migrated
            else:
                scope = ("overall", None)
            grouped_rules.setdefault(scope, []).append(rule)
        for scope, rules in grouped_rules.items():
            if scope[0] != "overall":
                continue
            referenced = {str(rule.get("clinic_id")) for rule in rules}
            for site_id in site_ids:
                if site_id in referenced:
                    continue
                rules.append(
                    {
                        "clinic_id": site_id,
                        "pgy": None,
                        "resident_id": None,
                        "min_percent": 0,
                        "target_percent": 0,
                        "max_percent": 100,
                    }
                )
        raw_rules = [rule for rules in grouped_rules.values() for rule in rules]
        migrated["allocation_rules"] = raw_rules
        by_clinic: dict[str, list[dict[str, Any]]] = {site_id: [] for site_id in site_ids}
        for rule in raw_rules:
            clinic_id = str(rule.get("clinic_id"))
            if clinic_id in by_clinic:
                by_clinic[clinic_id].append(dict(rule))
        for site in sites:
            if isinstance(site, dict):
                site["allocation_rules"] = by_clinic.get(_normalized_id(site.get("id")), [])

        top_level = migrated.get("closure_days")
        if isinstance(top_level, list):
            if any(
                not isinstance(closure_value, (dict, ClinicClosureDay))
                for closure_value in top_level
            ):
                # Let Pydantic reject malformed non-dict entries cleanly.
                return migrated
            existing_site_names: dict[tuple[str, str], str] = {}
            for site in sites:
                if not isinstance(site, dict):
                    continue
                site_key = _normalized_id(site.get("id"))
                for existing in site.get("closure_days") or []:
                    existing_dict = (
                        existing.model_dump(mode="json")
                        if hasattr(existing, "model_dump")
                        else existing
                    )
                    if not isinstance(existing_dict, dict) or existing_dict.get("date") is None:
                        continue
                    existing_name = str(existing_dict.get("name") or "").strip()
                    if existing_name:
                        existing_site_names[(site_key, str(existing_dict["date"]))] = existing_name

            by_site: dict[str, list[dict[str, Any]]] = {
                site_id: [] for site_id in site_ids
            }
            for closure_value in top_level:
                closure = (
                    closure_value.model_dump(mode="json")
                    if isinstance(closure_value, ClinicClosureDay)
                    else closure_value
                )
                top_name = str(closure.get("name") or "")
                top_name_parts = [part.strip() for part in top_name.split(" / ") if part.strip()]
                closure_date = closure.get("date")
                for site_id in closure.get("sites") or []:
                    normalized = normalize_clinic_site_ids([site_id])[0]
                    if normalized in by_site:
                        existing_name = existing_site_names.get((normalized, str(closure_date)))
                        # Preserve per-site closure names on round-trips when the
                        # top-level label is the combined multi-site summary.
                        chosen_name = (
                            existing_name
                            if existing_name
                            and (
                                existing_name in top_name_parts
                                or (
                                    len(top_name) == 120
                                    and top_name.endswith("…")
                                    and existing_name.startswith(top_name[:-1].split(" / ")[-1])
                                )
                            )
                            else top_name
                        )
                        by_site[normalized].append(
                            {
                                "date": closure_date,
                                "name": chosen_name,
                            }
                        )
            for site in sites:
                if isinstance(site, dict):
                    site["closure_days"] = by_site.get(_normalized_id(site.get("id")), [])
        elif top_level is None:
            grouped: dict[str, dict[str, Any]] = {}
            for site in sites:
                if not isinstance(site, dict):
                    continue
                site_key = _normalized_id(site.get("id"))
                for closure_value in site.get("closure_days") or []:
                    closure = (
                        closure_value.model_dump(mode="json")
                        if hasattr(closure_value, "model_dump")
                        else closure_value
                    )
                    if not isinstance(closure, dict) or closure.get("date") is None:
                        continue
                    item = grouped.setdefault(
                        str(closure["date"]),
                        {"date": closure["date"], "sites": [], "name": ""},
                    )
                    item["sites"].append(site_key)
                    name = str(closure.get("name") or "").strip()
                    if name and name not in str(item["name"]).split(" / "):
                        combined = " / ".join(filter(None, (str(item["name"]), name)))
                        if len(combined) > 120:
                            combined = combined[:119].rstrip() + "…"
                        item["name"] = combined
            migrated["closure_days"] = list(grouped.values())
        return migrated

    @model_validator(mode="after")
    def validate_policy(self) -> ClinicPolicy:
        if (self.academic.weekday is None) != (self.academic.session is None):
            raise ValueError(
                "academic half day must select both a day and a session, or neither "
                "to run no academic half-day"
            )
        ids = [site.id for site in self.sites]
        if len(ids) != len(set(ids)):
            raise ValueError("clinic site IDs must be unique")
        names = [site.name.casefold() for site in self.sites]
        if len(names) != len(set(names)):
            raise ValueError("clinic site names must be unique (case-insensitive)")
        known = set(ids)
        if self.primary_site_id not in known:
            raise ValueError("primary_site_id must reference a configured clinic site")
        allocation_groups: dict[
            tuple[str, int | str | None],
            list[ClinicAllocationRule],
        ] = {}
        for rule in self.allocation_rules:
            allocation_groups.setdefault(rule.scope_key, []).append(rule)
        if ("overall", None) not in allocation_groups:
            raise ValueError("clinic allocation rules require an overall rule")
        for scope, rules in allocation_groups.items():
            allocation_ids = [rule.clinic_id for rule in rules]
            if len(allocation_ids) != len(set(allocation_ids)):
                raise ValueError(
                    f"clinic allocation {scope[0]} override must reference each clinic once"
                )
            unknown_allocations = set(allocation_ids) - known
            if unknown_allocations:
                raise ValueError(
                    "clinic allocation references unknown clinic(s): "
                    + ", ".join(sorted(unknown_allocations))
                )
            missing_allocations = known - set(allocation_ids)
            if scope == ("overall", None) and missing_allocations:
                raise ValueError(
                    f"clinic allocation {scope[0]} override is missing clinic(s): "
                    + ", ".join(sorted(missing_allocations))
                )
        for closure in self.closure_days:
            unknown = set(closure.sites) - known
            if unknown:
                raise ValueError(
                    "clinic closure references unknown clinic site(s): "
                    + ", ".join(sorted(unknown))
                )
        return self

    @property
    def site_ids(self) -> tuple[str, ...]:
        return tuple(site.id for site in self.sites)

    @cached_property
    def _site_by_id(self) -> dict[str, ClinicSiteConfig]:
        return {site.id: site for site in self.sites}

    def site(self, site_id: str) -> ClinicSiteConfig:
        site = self._site_by_id.get(site_id)
        if site is not None:
            return site
        normalized = normalize_clinic_site_ids([site_id])[0]
        try:
            return self._site_by_id[normalized]
        except KeyError:
            raise KeyError(site_id) from None

    def site_name(self, site_id: str) -> str:
        return self.site(site_id).name

    def allocation_rules_for(
        self,
        *,
        pgy: int | None = None,
        resident_id: str | None = None,
    ) -> list[ClinicAllocationRule]:
        """Resolve resident, then training level, then overall allocation rules."""
        resolved: list[ClinicAllocationRule] = []
        for clinic_id in self.site_ids:
            candidates = [rule for rule in self.allocation_rules if rule.clinic_id == clinic_id]
            selected = None
            if resident_id is not None:
                selected = next(
                    (rule for rule in candidates if rule.resident_id == resident_id),
                    None,
                )
            if selected is None and pgy is not None:
                selected = next(
                    (rule for rule in candidates if rule.pgy == pgy),
                    None,
                )
            if selected is None:
                selected = next(
                    (rule for rule in candidates if rule.scope_key == ("overall", None)),
                    None,
                )
            if selected is not None:
                resolved.append(selected)
        return resolved

    def allocation(
        self,
        site_id: str,
        *,
        pgy: int | None = None,
        resident_id: str | None = None,
    ) -> ClinicAllocationRule:
        normalized = normalize_clinic_site_ids([site_id])[0]
        for rule in self.allocation_rules_for(pgy=pgy, resident_id=resident_id):
            if rule.clinic_id == normalized:
                return rule
        raise KeyError(site_id)

    def resolve_site_ids(self, site_ids: list[str]) -> list[str]:
        normalized = normalize_clinic_site_ids(site_ids)
        if normalized == [ALL_CLINIC_SITES]:
            return list(self.site_ids)
        return normalized

    def closure_on(self, calendar_day: date) -> ClinicClosureDay | None:
        return next(
            (closure for closure in self.closure_days if closure.date == calendar_day),
            None,
        )

    def closed_site_ids(self, calendar_day: date) -> tuple[str, ...]:
        closure = self.closure_on(calendar_day)
        return tuple(closure.sites) if closure is not None else ()

    def is_site_closed(self, site_id: str, calendar_day: date) -> bool:
        return self.site(site_id).is_closed(calendar_day)

    def open_site_ids(self, calendar_day: date, site_ids: list[str]) -> list[str]:
        resolved = self.resolve_site_ids(site_ids)
        closed = set(self.closed_site_ids(calendar_day))
        return [site_id for site_id in resolved if site_id not in closed]

    @property
    def academic_enabled(self) -> bool:
        """Whether the program runs a recurring academic half-day at all."""
        return self.academic.weekday is not None and self.academic.session is not None

    @property
    def recurring_academic_half_day(self) -> tuple[Weekday, Session] | None:
        """The program-wide academic half-day, or None where it runs none."""
        if not self.academic_enabled:
            return None
        assert self.academic.weekday is not None and self.academic.session is not None
        return self.academic.weekday, self.academic.session

    def is_academic(self, slot: ClinicSlot) -> bool:
        # A disabled academic half-day is stored as an empty slot, which would
        # otherwise compare equal to a wildcard clinic slot.
        if not self.academic_enabled:
            return False
        return slot.weekday is self.academic.weekday and slot.session is self.academic.session

    def max_capacity(
        self,
        site_id: str,
        weekday: Weekday,
        session: Session,
    ) -> int:
        return self.site(site_id).max_capacity(weekday, session)

    def min_capacity(
        self,
        site_id: str,
        weekday: Weekday,
        session: Session,
    ) -> int:
        half_day = self.site(site_id).half_day(weekday, session)
        return half_day.min_residents if half_day is not None else 0

    def available_site_ids(
        self,
        weekday: Weekday,
        session: Session,
    ) -> list[str]:
        return [site.id for site in self.sites if site.max_capacity(weekday, session) > 0]

    def attendings_needed(self, resident_count: int, site_id: str | None = None) -> int:
        """Attendings required for this many capacity points at one site in a half-day."""
        if resident_count <= 0:
            return 0
        ratio = self.site(site_id or self.primary_site_id).residents_per_attending
        return (resident_count + ratio - 1) // ratio
