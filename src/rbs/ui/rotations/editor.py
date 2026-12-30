"""Structured editor for standard rotation definitions."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from rbs.models.curriculum import (
    default_training_level_code,
)
from rbs.models.enums import RotationKind
from rbs.models.instance import SchedulerInput
from rbs.models.rotation import (
    Rotation,
    rotation_display_sort_key,
)
from rbs.models.schedule import Schedule
from rbs.ui import master_detail, page_shells
from rbs.ui.buttons import export_buttons
from rbs.ui.deferred_sections import defer_sections
from rbs.ui.rotations.academic import _academic_configuration
from rbs.ui.rotations.csv_export import build_rotations_csv, rotations_csv_filename
from rbs.ui.rotations.elective import _elective_configuration
from rbs.ui.rotations.fmed import _dedicated_rotation_cards
from rbs.ui.rotations.forms import (
    RotationEditorGuard,
    confirm_guarded_navigation,
)
from rbs.ui.rotations.mandatory import _rotation_detail_panel
from rbs.ui.rotations.ops import standard_rotations
from rbs.ui.rotations.special import _special_configuration
from rbs.ui.rotations.summary import _rotation_summary
from rbs.ui.rotations.types import (
    NEW_MANDATORY_ROTATION_ID,
    ExportRotationsCsv,
    SaveRotation,
    SelectRotation,
)
from rbs.ui.rotations.widgets import rotation_directory_item

__all__ = ["render_rotations_tab"]


def render_rotations_tab(
    instance: SchedulerInput,
    *,
    schedule: Schedule | None = None,
    selected_rotation_id: str | None,
    on_select: SelectRotation,
    on_save: SaveRotation,
    on_color_save: SaveRotation | None = None,
    active_section: str = "rotation_summary",
    on_section_change=None,
    resident_edit_url: str | None = None,
    on_export_csv: ExportRotationsCsv | None = None,
    can_preload: Callable[[], bool] | None = None,
    is_active: Callable[[], bool] | None = None,
) -> None:
    """Render rotation-summary and rotation-configuration workspaces."""
    from nicegui import ui

    rotations = standard_rotations(instance)
    creating = selected_rotation_id == NEW_MANDATORY_ROTATION_ID
    selected = next(
        (rotation for rotation in rotations if rotation.id == selected_rotation_id),
        None,
    )
    # One guard per detail panel: editors can stay open (and dirty) in both
    # sections at once, since switching sections only hides the panels.
    # Navigation checks each guard in turn so no dirty editor is skipped.
    mandatory_guard = RotationEditorGuard()
    elective_guard = RotationEditorGuard()

    def guarded_select(rotation_id: str | None) -> None:
        confirm_guarded_navigation(
            mandatory_guard,
            lambda: confirm_guarded_navigation(
                elective_guard,
                partial(on_select, rotation_id),
            ),
        )

    def export_csv() -> object:
        content = build_rotations_csv(instance)
        filename = rotations_csv_filename(instance.academic_year)
        if on_export_csv is not None:
            return on_export_csv(content, filename)
        ui.download.content(content, filename, "text/csv")
        return None

    with page_shells.configuration(
        "Rotations",
        subtitle="Review and configure rotations, curricula, and scheduling rules.",
        with_header_actions=True,
    ) as header_actions:
        assert header_actions is not None
        with header_actions:
            export_buttons(on_csv=export_csv)
        tabs, panels = page_shells.configuration_sections(
            {
                "rotation_summary": "Summary",
                "standard_rotations": "Mandatory",
                "fmed_configuration": "FMED/Inpatient",
                "elective_configuration": "Electives",
                "special_configuration": "Special",
                "academic_configuration": "Academic",
            },
            active_section=active_section,
        )

        def render_section(name: str) -> None:
            if name == "rotation_summary":
                _rotation_summary(
                    instance,
                    schedule=schedule,
                    resident_edit_url=resident_edit_url,
                )
            elif name == "standard_rotations":
                with master_detail.split(detail_selected=selected is not None or creating):
                    _rotation_directory(
                        instance,
                        rotations,
                        selected_rotation_id=selected_rotation_id,
                        on_select=guarded_select,
                    )
                    _rotation_detail_panel(
                        instance,
                        rotation=selected,
                        creating=creating,
                        missing_id=(
                            selected_rotation_id
                            if selected_rotation_id
                            and selected_rotation_id not in instance.rotations_by_id
                            and not creating
                            else None
                        ),
                        on_select=guarded_select,
                        on_save=on_save,
                        guard=mandatory_guard,
                    )
            elif name == "fmed_configuration":
                _dedicated_rotation_cards(
                    instance,
                    RotationKind.FMED,
                    selected_rotation_id=selected_rotation_id,
                    on_save=on_save,
                    on_color_save=on_color_save,
                )
            elif name == "elective_configuration":
                _elective_configuration(
                    instance,
                    selected_rotation_id=selected_rotation_id,
                    on_select=guarded_select,
                    on_save=on_save,
                    on_color_save=on_color_save or on_save,
                    guard=elective_guard,
                )
            elif name == "special_configuration":
                _special_configuration(
                    instance,
                    selected_rotation_id=selected_rotation_id,
                    on_save=on_save,
                )
            elif name == "academic_configuration":
                _academic_configuration(
                    instance,
                    selected_rotation_id=selected_rotation_id,
                    on_save=on_save,
                )

        defer_sections(
            tabs,
            panels,
            render_section,
            active_section=active_section,
            on_section_change=on_section_change,
            can_preload=can_preload,
            is_active=is_active,
        )


def _rotation_directory(
    instance: SchedulerInput,
    rotations: list[Rotation],
    *,
    selected_rotation_id: str | None,
    on_select: SelectRotation,
) -> None:
    def render_results(query: str) -> None:
        filtered = sorted(
            (
                rotation
                for rotation in rotations
                if not query
                or query in rotation.code.casefold()
                or query in rotation.name.casefold()
                or query in rotation.kind.value.casefold()
                or any(
                    query in instance.training_level_label(rule.pgy).casefold()
                    or query
                    in instance.training_level_label(
                        rule.pgy,
                        compact=True,
                    ).casefold()
                    or query in f"pgy {rule.pgy}"
                    or query in f"year {rule.pgy}"
                    for rule in rotation.pgy_rules
                )
            ),
            key=rotation_display_sort_key,
        )
        if not filtered:
            master_detail.no_matches("rotations", "Try a different code, name, or training level.")
            return
        with master_detail.directory_group("Rotations by code", len(filtered)):
            for rotation in filtered:
                _rotation_list_item(rotation, selected_rotation_id, on_select, instance=instance)

    master_detail.directory(
        "Rotation directory",
        search_label="Search rotations",
        search_placeholder="Code, name, or training level",
        action_label="New rotation",
        action_icon="add",
        on_action=partial(on_select, NEW_MANDATORY_ROTATION_ID),
        render_results=render_results,
        empty_message=None if rotations else (
            "No mandatory rotations yet",
            "Add a rotation to define its block lengths and training levels.",
        ),
    )


def _rotation_list_item(
    rotation: Rotation,
    selected_rotation_id: str | None,
    on_select: SelectRotation,
    *,
    instance: SchedulerInput | None = None,
) -> None:
    details = [
        instance.training_level_code(rule.pgy)
        if instance is not None
        else default_training_level_code(rule.pgy)
        for rule in rotation.pgy_rules
    ]
    if rotation.away:
        details.append("Away")
    rotation_directory_item(
        rotation,
        " · ".join(details),
        selected=rotation.id == selected_rotation_id,
        on_click=partial(on_select, rotation.id),
    )
