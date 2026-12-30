"""Shared visual hierarchy for application buttons.

Visible labels use sentence case. Quasar's default all-caps transform is also
disabled in the application stylesheet so buttons created outside these shared
variants still follow the product convention.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from nicegui.elements.row import Row

PRIMARY_BUTTON_PROPS = "unelevated no-caps"
SECONDARY_BUTTON_PROPS = "outline no-caps"
TERTIARY_BUTTON_PROPS = "flat no-caps"
DESTRUCTIVE_BUTTON_PROPS = "unelevated no-caps color=negative"
ICON_BUTTON_PROPS = "flat round dense"
DESTRUCTIVE_ICON_BUTTON_PROPS = "flat round dense color=negative"


def button_props(variant: str, *extra: str) -> str:
    """Add contextual Quasar properties to one shared button variant."""
    return " ".join((variant, *extra))


def export_buttons(
    *,
    on_csv: Callable[[], object] | None = None,
    on_pdf: Callable[[], object] | None = None,
) -> Row:
    """Keep available formats together, in the same order across schedules."""
    from nicegui import ui

    with ui.row().classes("rbs-export-actions items-center gap-2") as actions:
        if on_csv is not None:
            ui.button("Export CSV", icon="table_view", on_click=on_csv).props(
                button_props(SECONDARY_BUTTON_PROPS, "dense")
            )
        if on_pdf is not None:
            ui.button("Export PDF", icon="picture_as_pdf", on_click=on_pdf).props(
                button_props(SECONDARY_BUTTON_PROPS, "dense")
            )
    return actions
