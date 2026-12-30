"""Shared confirmation prompts for workspace edits."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

from rbs.ui.buttons import DESTRUCTIVE_BUTTON_PROPS, TERTIARY_BUTTON_PROPS
from rbs.ui.editor_common import _validation_message

if TYPE_CHECKING:
    from nicegui.elements.dialog import Dialog


@contextmanager
def confirmation_actions(
    title: str,
    description: str,
    *,
    detail: str | None = None,
    wrap: bool = True,
) -> Iterator[Dialog]:
    """Keep actions visible while long names and explanations scroll above them."""
    from nicegui import ui

    with (
        ui.dialog() as dialog,
        ui.card().classes("rbs-popout-dialog w-full max-w-lg p-0 gap-0"),
    ):
        dialog.props["aria-label"] = title
        with ui.column().classes(
            "rbs-confirmation-body w-full min-h-0 overflow-y-auto gap-3 p-5"
        ):
            ui.label(title).classes("rbs-type-dialog-title")
            ui.label(description).classes("rbs-type-body rbs-text-muted")
            if detail:
                ui.label(detail).classes("rbs-type-body")
        ui.separator()
        with ui.row().classes(
            "rbs-confirmation-actions w-full shrink-0 items-center justify-end gap-2 px-5 py-3"
            + ("" if wrap else " flex-nowrap")
        ):
            yield dialog
    dialog.open()


def confirm_removal(
    *,
    title: str,
    description: str,
    action_label: str,
    on_remove: Callable[[], None],
    success_message: str,
    detail: str | None = None,
) -> None:
    """Confirm a destructive edit and report success only after it is saved."""
    from nicegui import ui

    def remove() -> None:
        try:
            on_remove()
        except ValueError as exc:
            ui.notify(_validation_message(exc), type="negative", multi_line=True)
            return
        # Saving can redraw the owning panel and dispose of this dialog.
        if not dialog.is_deleted:
            dialog.close()
        ui.notify(success_message, type="positive")

    with confirmation_actions(title, description, detail=detail) as dialog:
        ui.button("Cancel", on_click=dialog.close).props(TERTIARY_BUTTON_PROPS)
        ui.button(action_label, icon="delete_outline", on_click=remove).props(
            DESTRUCTIVE_BUTTON_PROPS
        )
