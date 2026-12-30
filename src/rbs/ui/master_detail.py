"""Shared master-detail layout primitives for workspace editors."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, Literal

from rbs.ui import page_shells
from rbs.ui.buttons import (
    DESTRUCTIVE_ICON_BUTTON_PROPS,
    ICON_BUTTON_PROPS,
    PRIMARY_BUTTON_PROPS,
    SECONDARY_BUTTON_PROPS,
)

PersonKind = Literal["resident", "attending"]


@contextmanager
def split(*, detail_selected: bool | None = None) -> Iterator[Any]:
    from nicegui import ui

    state_class = (
        ""
        if detail_selected is None
        else " rbs-master-has-selection"
        if detail_selected
        else " rbs-master-no-selection"
    )
    with ui.row().classes(f"rbs-master-split{state_class} w-full items-stretch gap-5") as row:
        yield row


def directory(
    title: str,
    *,
    search_label: str,
    search_placeholder: str,
    action_label: str,
    action_icon: str,
    on_action: Callable[[], None],
    render_results: Callable[[str], None],
    empty_message: tuple[str, str] | None = None,
) -> None:
    """Keep the creation action visible and offer search only once there are entries."""
    from nicegui import ui

    with (
        ui.card()
        .props("flat bordered")
        .classes("rbs-master-directory w-full lg:w-96 lg:shrink-0 p-0 gap-0") as card
    ):
        with ui.column().classes("w-full gap-3 p-4"):
            with ui.row().classes("w-full items-center justify-between gap-2"):
                ui.label(title).classes("rbs-type-section-title")
                ui.button(action_label, icon=action_icon, on_click=on_action).props(
                    PRIMARY_BUTTON_PROPS
                )
            if empty_message is None:
                search = (
                    ui.input(search_label, placeholder=search_placeholder)
                    .props("outlined dense clearable")
                    .classes("w-full")
                )
                with search.add_slot("prepend"):
                    ui.icon("search")
        ui.separator()
        body = ui.column().classes("rbs-master-directory-body w-full gap-0")
        if empty_message is not None:
            card.classes("rbs-master-directory-empty")
            with body:
                _directory_message("add_circle_outline", *empty_message)
            return

    def refresh() -> None:
        body.clear()
        with body:
            render_results(str(search.value or "").strip().casefold())

    search.on_value_change(refresh)
    refresh()


@contextmanager
def directory_group(label: str, count: int) -> Iterator[None]:
    from nicegui import ui

    with ui.row().classes(
        "rbs-master-directory-heading w-full items-center justify-between px-4 py-2"
    ):
        ui.label(label).classes("rbs-type-caption uppercase rbs-font-semibold rbs-text-muted")
        ui.label(str(count)).classes("rbs-type-caption rbs-text-muted")
    with ui.list().props("separator").classes("w-full"):
        yield


def no_matches(plural: str, description: str) -> None:
    _directory_message("search_off", f"No matching {plural}", description)


def _directory_message(icon: str, title: str, description: str) -> None:
    from nicegui import ui

    with ui.column().props("role=status").classes("w-full items-center gap-1 p-6 text-center"):
        ui.icon(icon).classes("rbs-icon-lg rbs-text-disabled")
        ui.label(title).classes("rbs-type-control-label")
        ui.label(description).classes("rbs-type-secondary rbs-text-muted")


def mark_selected(item, selected: bool) -> None:
    """Update the visible and accessible selection together, including in-place changes."""
    item.classes(remove="rbs-master-selected", add="rbs-master-selected" if selected else "")
    item.props["aria-current"] = "true" if selected else "false"


def directory_item(
    name: str,
    summary: str,
    *,
    selected: bool,
    on_click: Callable[[], None],
    render_avatar: Callable[[], None],
    compact: bool = False,
) -> Any:
    """Use a single-line summary for people and let longer rotation rules wrap."""
    from nicegui import ui

    with ui.item(on_click=on_click).props("v-ripple").classes("rbs-master-directory-item") as item:
        mark_selected(item, selected)
        with ui.item_section().props("avatar"):
            render_avatar()
        with ui.item_section().classes("min-w-0"):
            ui.item_label(name).classes("rbs-type-section-title")
            caption = ui.item_label(summary).props("caption").classes("rbs-text-muted")
            if compact:
                item.classes("rbs-person-directory-item")
                caption.classes("rbs-person-directory-summary")
                caption.props["title"] = summary
        with ui.item_section().props("side"):
            ui.icon("chevron_right").classes("rbs-icon-md rbs-text-subtle")
    return item


def _person_avatar(kind: PersonKind, name: str) -> None:
    from nicegui import ui

    initials = "".join(part[0].upper() for part in name.split()[:2]) or "?"
    with ui.avatar(color=None).props("aria-hidden=true").classes(f"rbs-{kind}-avatar"):
        ui.label(initials).classes(f"rbs-{kind}-initials")


def person_directory_item(
    kind: PersonKind,
    name: str,
    summary: str,
    *,
    selected: bool,
    on_click: Callable[[], None],
) -> Any:
    return directory_item(
        name,
        summary,
        selected=selected,
        on_click=on_click,
        render_avatar=lambda: _person_avatar(kind, name),
        compact=True,
    )


def detail_panel():
    from nicegui import ui

    return ui.column().classes("rbs-master-detail-panel w-full min-w-0 flex-1")


@contextmanager
def detail_card() -> Iterator[Any]:
    from nicegui import ui

    with ui.card().props("flat bordered").classes("rbs-master-detail w-full p-0 gap-0") as card:
        yield card


@contextmanager
def editor_card(
    title: str,
    *,
    save_label: str,
    on_save: Callable[[], object],
    close_label: str,
    on_close: Callable[[], None],
    save_icon: str = "save",
) -> Iterator[None]:
    """One visible identity and one set of actions for the entire draft."""
    from nicegui import ui

    with detail_card() as card:
        card.classes("rbs-editor-card")
        with ui.row().classes("rbs-editor-header w-full items-center gap-3 px-5 py-4"):
            ui.label(title).props("role=heading aria-level=2").classes(
                "rbs-type-dialog-title min-w-0"
            )
            with ui.row().classes("rbs-master-detail-actions items-center gap-2"):
                ui.button(save_label, icon=save_icon, on_click=on_save).props(PRIMARY_BUTTON_PROPS)
                with ui.button(icon="close", on_click=on_close).props(ICON_BUTTON_PROPS) as close:
                    close.props["aria-label"] = close_label
                    ui.tooltip(close_label)
        yield


@contextmanager
def detail_actions(
    directory_name: str,
    *,
    on_edit: Callable[[], None],
    on_back: Callable[[], None] | None,
    edit_label: str = "Edit",
) -> Iterator[None]:
    """Keep Edit first and navigation last, with any item-specific actions between."""
    from nicegui import ui

    with ui.row().classes("rbs-master-detail-actions items-center gap-2"):
        ui.button(edit_label, icon="edit", on_click=on_edit).props(SECONDARY_BUTTON_PROPS)
        yield
        if on_back is not None:
            label = f"Back to {directory_name} directory"
            with ui.button(icon="arrow_back", on_click=on_back).props(ICON_BUTTON_PROPS) as back:
                back.props["aria-label"] = label
                ui.tooltip(label)


def person_summary(
    kind: PersonKind,
    name: str,
    summary: str,
    *,
    on_edit: Callable[[], None],
    on_back: Callable[[], None] | None,
    on_remove: Callable[[], None] | None = None,
) -> None:
    from nicegui import ui

    with detail_card(), ui.row().classes(f"rbs-{kind}-summary w-full items-center gap-4 p-4"):
        _person_avatar(kind, name)
        with ui.column().classes("rbs-person-summary-title min-w-0 gap-0"):
            ui.label(name).classes("rbs-type-dialog-title")
            ui.label(summary).classes("rbs-type-body rbs-text-muted")
        with detail_actions(kind, edit_label=f"Edit {kind}", on_edit=on_edit, on_back=on_back):
            if on_remove is not None:
                with ui.button(icon="delete_outline", on_click=on_remove).props(
                    DESTRUCTIVE_ICON_BUTTON_PROPS
                ) as remove:
                    remove.props["aria-label"] = f"Remove {kind} {name}"
                    ui.tooltip(f"Remove {kind}")


def empty_detail(*, icon: str, title: str, description: str) -> None:
    page_shells.empty_state(icon=icon, title=title, description=description).classes(
        "rbs-master-detail"
    )
