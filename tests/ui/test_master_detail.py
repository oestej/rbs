"""Shared directory behavior across people and rotations."""

import pytest

from rbs.catalog import blank_instance
from rbs.ui.attendings.tab import render_attendings_tab
from rbs.ui.residents.tab import render_residents_tab
from rbs.ui.rotations.editor import render_rotations_tab


@pytest.mark.parametrize(
    ("render", "selection", "empty_title", "action"),
    [
        (render_residents_tab, {"selected_resident_id": None}, "No residents yet", "New resident"),
        (
            render_attendings_tab,
            {"selected_attending_id": None},
            "No attendings yet",
            "New attending",
        ),
        (
            render_rotations_tab,
            {"selected_rotation_id": None, "active_section": "standard_rotations"},
            "No mandatory rotations yet",
            "New rotation",
        ),
        (
            render_rotations_tab,
            {"selected_rotation_id": None, "active_section": "elective_configuration"},
            "No electives configured",
            "New elective",
        ),
    ],
)
def test_empty_directory_offers_creation_without_a_search_field(
    render,
    selection,
    empty_title,
    action,
) -> None:
    from nicegui import ui

    with ui.column() as page:
        render(blank_instance(), on_select=lambda _: None, on_save=lambda *_: None, **selection)
    directory = next(e for e in page.descendants() if "rbs-master-directory-empty" in e.classes)
    assert any(getattr(e, "_text", None) == empty_title for e in directory.descendants())
    assert any(e.props.get("label") == action for e in directory.descendants())
    assert not any(isinstance(e, ui.input) for e in directory.descendants())


def test_filtering_and_clearing_preserve_current_resident_and_search(instance) -> None:
    from nicegui import ui

    resident = instance.residents[0]
    updates = []
    with ui.column() as page:
        render_residents_tab(
            instance,
            selected_resident_id=None,
            on_select=lambda _: None,
            on_save=lambda *_: None,
            on_directory_ready=updates.append,
        )
    directory = next(e for e in page.descendants() if "rbs-master-directory" in e.classes)
    search = next(e for e in directory.descendants() if isinstance(e, ui.input))
    search.set_value("not a resident")
    assert any(
        getattr(e, "_text", None) == "No matching residents" for e in directory.descendants()
    )
    assert "rbs-master-directory-empty" not in directory.classes
    search.set_value(f"  {resident.name.upper()}  ")
    (item,) = (e for e in directory.descendants() if isinstance(e, ui.item))
    assert item.props["clickable"]
    assert updates[0](resident.id)
    assert item.props["aria-current"] == "true"
    search.set_value("")
    rows = [e for e in directory.descendants() if isinstance(e, ui.item)]
    assert len(rows) == len(instance.residents)
    (current,) = (row for row in rows if row.props["aria-current"] == "true")
    assert "rbs-master-selected" in current.classes
    assert any(getattr(e, "_text", None) == resident.name for e in current.descendants())
    assert updates[0](None)
    assert current.props["aria-current"] == "false"
    assert "rbs-master-selected" not in current.classes
