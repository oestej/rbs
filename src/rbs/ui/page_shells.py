"""Application-level page shells and toolbar rhythm."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from nicegui.elements.card import Card
    from nicegui.elements.row import Row
    from nicegui.elements.tabs import TabPanel, Tabs


def page_header(title: str, *, subtitle: str | None = None, actions: bool = False) -> Row | None:
    """Keep titles aligned and let related actions wrap together below the heading."""
    from nicegui import ui

    with ui.row().classes("rbs-page-heading-row w-full min-w-0 items-center gap-3"):
        with ui.column().classes("rbs-page-shell-heading min-w-0 gap-1"):
            ui.label(title).props("role=heading aria-level=1").classes("rbs-type-page-title")
            if subtitle:
                ui.label(subtitle).classes("rbs-type-body rbs-text-muted")
        if actions:
            return ui.row().classes("rbs-page-heading-actions items-center gap-2")
    return None


def empty_state(*, icon: str, title: str, description: str) -> Card:
    """Provide a next step when there are no rows or no selected item."""
    from nicegui import ui

    with ui.card().props("flat bordered").classes(
        "w-full min-h-72 items-center justify-center gap-2 p-8 text-center"
    ) as card:
        ui.icon(icon).classes("rbs-icon-xl rbs-text-muted").props("aria-hidden=true")
        ui.label(title).classes("rbs-type-dialog-title")
        ui.label(description).classes("rbs-type-body rbs-text-muted")
    return card


@contextmanager
def schedule_canvas(title: str, *, subtitle: str | None = None) -> Iterator[Row]:
    """Wide shell for a schedule with its controls beside the title."""
    from nicegui import ui

    with ui.column().classes("rbs-page-shell rbs-schedule-canvas w-full min-w-0 gap-4"):
        actions = page_header(title, subtitle=subtitle, actions=True)
        assert actions is not None
        yield actions


@contextmanager
def master_detail(title: str, *, subtitle: str | None = None) -> Iterator[None]:
    """Centered shell for a searchable directory and focused detail view."""
    from nicegui import ui

    with ui.column().classes("rbs-page-shell rbs-master-page w-full max-w-7xl mx-auto gap-4"):
        page_header(title, subtitle=subtitle)
        yield


@contextmanager
def configuration(
    title: str,
    *,
    subtitle: str | None = None,
    with_header_actions: bool = False,
) -> Iterator[Row | None]:
    """Centered shell for settings and other tabbed configuration pages."""
    from nicegui import ui

    with ui.column().classes(
        "rbs-page-shell rbs-configuration-page w-full max-w-7xl mx-auto gap-4"
    ):
        yield page_header(title, subtitle=subtitle, actions=with_header_actions)


def section_tabs(*, on_change: Callable | None = None) -> Tabs:
    """Use the same navigation affordances for page, card and dialog sections."""
    from nicegui import ui

    return (
        ui.tabs(on_change=on_change)
        .props("dense no-caps inline-label align=left mobile-arrows outside-arrows")
        .classes("rbs-section-tabs min-w-0")
    )


@contextmanager
def editor_section(title: str, *, description: str | None = None) -> Iterator[None]:
    """Group related fields with a heading, without adding a nested card."""
    from nicegui import ui

    with ui.column().classes("w-full min-w-0 gap-3"):
        with ui.column().classes("w-full gap-1"):
            ui.label(title).props("role=heading aria-level=3").classes("rbs-type-section-title")
            if description:
                ui.label(description).classes("rbs-type-secondary rbs-text-muted")
        yield


def configuration_sections(
    labels: Mapping[str, str], *, active_section: str,
) -> tuple[Tabs, dict[str, TabPanel]]:
    """Build stable panel slots. Each page decides when to populate them."""
    from nicegui import ui

    with section_tabs().classes("rbs-configuration-tabs w-full") as tabs:
        sections = {name: ui.tab(name, label=label) for name, label in labels.items()}
    selected = sections.get(active_section, next(iter(sections.values())))
    with ui.tab_panels(tabs, value=selected, animated=False).classes(
        "rbs-configuration-panels w-full min-w-0"
    ):
        panels = {name: ui.tab_panel(tab).classes("p-0") for name, tab in sections.items()}
    return tabs, panels


@contextmanager
def toolbar(*, extra_classes: str = "") -> Iterator[None]:
    """Place context on the left and filters before actions on the right."""
    from nicegui import ui

    with ui.row().classes(
        f"rbs-page-toolbar w-full min-w-0 items-center justify-between gap-3 {extra_classes}"
    ):
        yield


@contextmanager
def toolbar_actions(*, extra_classes: str = "") -> Iterator[None]:
    """Right-aligned, wrapping toolbar controls in filter-then-action order."""
    from nicegui import ui

    with ui.row().classes(f"rbs-page-toolbar-actions items-center gap-2 {extra_classes}"):
        yield
