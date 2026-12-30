"""Document save/open/about surface for native and browser packagings."""

from __future__ import annotations

from rbs import __version__
from rbs.logging import (
    get_logger,
)
from rbs.models.instance import SchedulerInput
from rbs.models.workspace import Workspace
from rbs.product import ProductConfig
from rbs.ui import page_shells
from rbs.ui.app_branding import (
    ABOUT_COPYRIGHT_NOTICE,
    ABOUT_LICENSE_NOTICE,
    dialog_wordmark,
)
from rbs.ui.buttons import (
    ICON_BUTTON_PROPS,
    TERTIARY_BUTTON_PROPS,
    button_props,
)
from rbs.ui.session import WorkspaceSession
from rbs.ui.workspaces.close import save_binding, save_target_props
from rbs.ui.workspaces.io import (
    _open_workspace_file,
    _rbsc_restore_upload,
    _workspace_tab,
)
from rbs.ui.workspaces.native_documents import (
    close_native_document,
    new_native_document,
    open_native_document,
    save_native_document,
)
from rbs.ui.workspaces.status import (
    PILL_ALERT,
    PILL_OK,
    PILL_WARN,
)
from rbs.workspaces import InstanceEditImpact


def _document_io(session: WorkspaceSession):
    """Return this packaging's native document capability, when it has one."""
    return getattr(session.workspace_host, "document_io", None)


def document_summary(documents, *, dirty: bool | None = None) -> tuple[str, str]:
    """Describe native document state without browser/download terminology."""
    if documents.path is None:
        return "Not saved", PILL_ALERT
    if dirty is None:
        dirty = documents.dirty
    if dirty:
        return "Changes to save", PILL_WARN
    return "Saved", PILL_OK


def _notify_recovery_error(session: WorkspaceSession, documents) -> None:
    """Surface desktop persistence failures once without blocking document edits."""
    from nicegui import ui

    recovery_error = getattr(documents, "recovery_error", None)
    settings_error = getattr(documents, "settings_error", None)
    signature = " | ".join(error for error in (recovery_error, settings_error) if error)
    if not signature:
        session._recovery_error = None
        return
    if signature == session._recovery_error:
        return
    session._recovery_error = signature
    if recovery_error:
        get_logger("desktop.recovery").error(
            "document.recovery_failed",
            error_code="checkpoint_failed",
        )
        message = (
            f"Automatic draft recovery is unavailable. Save this document now. {recovery_error}"
        )
    else:
        get_logger("settings").error(
            "settings.persistence_failed",
            error_code="settings_write_failed",
        )
        message = (
            "Application settings could not be saved; the workspace document is "
            f"unaffected. {settings_error}"
        )
    ui.notify(
        message,
        type="negative",
        multi_line=True,
    )


def _save_button(
    session: WorkspaceSession,
    workspace: Workspace,
    *,
    apply_theme=None,
) -> None:
    """Render the selected workspace's save, close, and overflow actions."""
    from nicegui import ui

    from rbs.ui.workspaces.close import close_workspace

    documents = _document_io(session)

    async def handle_open(event) -> None:
        await _open_workspace_file(session.store, session, session.rebuild, event)

    def close_current():
        if documents is None:
            current = session.workspace()
            if current is not None:
                close_workspace(session, current)
            return None
        return close_native_document(session)

    def open_settings() -> None:
        current = session.workspace()
        if current is not None:
            open_workspace_dialog(session, current, apply_theme=apply_theme)

    with (
        ui.button(
            "Settings",
            icon="settings",
            on_click=open_settings,
        )
        .props(
            button_props(
                TERTIARY_BUTTON_PROPS,
                "color=white",
                "aria-label='Workspace settings'",
            )
        )
        .classes("rbs-workspace-settings-button whitespace-nowrap")
    ):
        ui.tooltip("Workspace settings")

    if documents is None:
        record, js = save_binding(session, workspace, live=True)
        save_button = (
            ui.button("Save", icon="save")
            .props(
                button_props(
                    TERTIARY_BUTTON_PROPS,
                    "color=white",
                    "aria-label='Save'",
                    save_target_props(workspace, force_picker=False),
                )
            )
            .classes("rbs-save-button whitespace-nowrap")
            .on("click", handler=record, js_handler=js)
        )
        session.save_button = save_button
        pick_record, pick_js = save_binding(
            session,
            workspace,
            force_picker=True,
            live=True,
        )
    else:
        save_button = (
            ui.button(
                "Save",
                icon="save",
                on_click=lambda: save_native_document(session),
            )
            .props(button_props(TERTIARY_BUTTON_PROPS, "color=white", "aria-label='Save'"))
            .classes("rbs-save-button whitespace-nowrap")
        )
        session.save_button = None
    save_button.tooltip("Save workspace")
    if workspace.is_sample:
        save_button.props("disable")

    ui.button(
        "Close",
        icon="close",
        on_click=close_current,
    ).props(
        button_props(
            TERTIARY_BUTTON_PROPS,
            "color=white",
            "aria-label='Close workspace'",
        )
    ).classes("rbs-close-button whitespace-nowrap").tooltip("Close workspace")

    # Less frequent document/workspace commands stay with Save and Close, not
    # beside the views into the schedule.
    with ui.button(icon="more_vert").props(
        button_props(
            ICON_BUTTON_PROPS,
            "color=white",
            "aria-label='More workspace actions'",
        )
    ):
        with ui.menu():
            if documents is not None:
                ui.menu_item("New", on_click=lambda: new_native_document(session))
                ui.menu_item("Open", on_click=lambda: open_native_document(session))
            else:
                ui.menu_item("New", on_click=session.create_blank)
                _rbsc_restore_upload(handle_open, label="Open", in_menu=True)
            ui.separator()
            if documents is not None:
                ui.menu_item(
                    "Save as…",
                    on_click=lambda: save_native_document(session, save_as=True),
                )
                session.save_as_item = None
            else:
                session.save_as_item = (
                    ui.menu_item("Save as…")
                    .props(save_target_props(workspace, force_picker=True))
                    .on("click", handler=pick_record, js_handler=pick_js)
                )


def _open_about_dialog(product: ProductConfig) -> None:
    """Show the wordmark, installed version, and legal notices."""
    from nicegui import ui

    with (
        ui.dialog().props("aria-label='About RBS'") as dialog,
        ui.card().classes("rbs-popout-dialog rbs-branded-dialog rbs-about-dialog p-0 gap-0"),
    ):
        ui.button(icon="close", on_click=dialog.close).props(
            button_props(ICON_BUTTON_PROPS, "aria-label='Close about dialog'")
        ).classes("rbs-popout-close rbs-about-close").tooltip("Close about dialog")
        dialog_wordmark()
        ui.label(f"Version {__version__}").classes("rbs-about-version")
        ui.button(
            "View release notes",
            icon="new_releases",
            on_click=_open_release_notes_dialog,
        ).props(TERTIARY_BUTTON_PROPS).classes("rbs-about-release-notes-button")
        ui.label(ABOUT_COPYRIGHT_NOTICE).classes("rbs-about-copyright")
        with ui.column().classes("rbs-about-licensing gap-3"):
            with ui.row().classes("rbs-about-licensing-heading items-center gap-2"):
                ui.icon("balance").classes("rbs-about-licensing-icon")
                ui.label("Licensing & notices").classes("rbs-about-licensing-title")
            ui.label(ABOUT_LICENSE_NOTICE).classes("rbs-about-licensing-copy")
            ui.button(
                "View license",
                icon="description",
                on_click=_open_application_license_dialog,
            ).props(TERTIARY_BUTTON_PROPS).classes("rbs-about-license-button")
            if product.bundles_third_party_licenses:
                ui.separator().classes("rbs-about-license-divider")
                with ui.column().classes("rbs-about-license-item gap-0"):
                    ui.label("Third-party components").classes("rbs-about-license-name")
                    ui.button(
                        "View third-party licenses",
                        icon="description",
                        on_click=_open_third_party_licenses_dialog,
                    ).props(TERTIARY_BUTTON_PROPS).classes("rbs-about-notices-button")
    dialog.open()


def _open_document_viewer(
    content: str,
    *,
    title: str,
    intro: str,
    close_label: str,
    region_label: str,
    dialog_classes: str,
    markdown: bool = False,
) -> None:
    """Keep the title and close action visible while the document scrolls."""
    from nicegui import ui

    with (
        ui.dialog() as dialog,
        ui.card().classes(f"rbs-popout-dialog {dialog_classes} p-0 gap-0"),
    ):
        dialog.props["aria-label"] = title
        with ui.row().classes("rbs-viewer-header items-start no-wrap"):
            with ui.column().classes("gap-1 min-w-0"):
                ui.label(title).classes("rbs-viewer-title")
                ui.label(intro).classes("rbs-viewer-intro")
            ui.button(icon="close", on_click=dialog.close).props(
                button_props(ICON_BUTTON_PROPS, f"aria-label='{close_label}'")
            ).classes("rbs-popout-close rbs-viewer-close").tooltip(close_label)
        ui.separator().classes("rbs-viewer-divider")
        with (
            ui.scroll_area()
            .props(f"role=region aria-label='{region_label}'")
            .classes("rbs-viewer-scroll")
        ):
            if markdown:
                ui.markdown(content, sanitize=True).classes("rbs-release-notes-markdown")
            else:
                ui.label(content).classes("rbs-third-party-text")
    dialog.open()


def _open_application_license_dialog() -> None:
    """Show the full license governing RBS in the in-app text viewer."""
    # Keep the bundled document loaders replaceable at their existing app seam.
    from rbs.ui import app as app_module

    _open_document_viewer(
        app_module.load_application_license(),
        title="Open Software License 3.0",
        intro="License terms governing RBS.",
        close_label="Close RBS license",
        region_label="RBS license text",
        dialog_classes="rbs-third-party-dialog rbs-application-license-dialog",
    )


def _open_release_notes_dialog() -> None:
    """Show the changelog bundled with this application build."""
    from rbs.ui import app as app_module

    _open_document_viewer(
        app_module.load_release_notes(),
        title="Release notes",
        intro="Notable changes included with this build of RBS.",
        close_label="Close release notes",
        region_label="RBS release notes",
        dialog_classes="rbs-release-notes-dialog",
        markdown=True,
    )


def _open_third_party_licenses_dialog() -> None:
    """Show the generated dependency license and attribution files."""
    from rbs.ui import app as app_module

    _open_document_viewer(
        app_module.load_third_party_licenses(),
        title="Third-party licenses",
        intro="License terms and attributions for components bundled with RBS Desktop.",
        close_label="Close third-party licenses",
        region_label="Third-party license notices",
        dialog_classes="rbs-third-party-dialog",
    )


def open_workspace_dialog(
    session: WorkspaceSession,
    workspace: Workspace,
    *,
    apply_theme=None,
) -> None:
    """Edit settings for the selected workspace."""
    from nicegui import ui

    from rbs.ui.settings.view import _colors_settings

    def persist_colors(
        updated: SchedulerInput,
        *,
        impact: InstanceEditImpact = InstanceEditImpact.PRESENTATION,
    ) -> None:
        session.persist_instance(workspace, updated, impact=impact)
        dialog.close()
        session.workspace_dialog = None

    with (
        ui.dialog() as dialog,
        ui.card().classes("rbs-popout-dialog rbs-workspace-dialog p-0 gap-0"),
    ):
        with ui.row().classes(
            "rbs-workspace-dialog-header w-full items-start justify-between gap-3"
        ):
            with ui.column().classes("rbs-workspace-dialog-heading gap-1"):
                ui.label("Workspace Settings").classes("rbs-workspace-dialog-title")
                ui.label("Manage workspace identity and its visual theme.").classes(
                    "rbs-workspace-dialog-intro"
                )
            ui.button(icon="close", on_click=dialog.close).props(
                button_props(ICON_BUTTON_PROPS, "aria-label='Close workspace panel'")
            ).classes("rbs-popout-close rbs-workspace-dialog-close")
        with (
            page_shells.section_tabs()
            .classes("rbs-workspace-dialog-tabs w-full") as tabs
        ):
            general_tab = ui.tab("workspace_general", label="General")
            colors_tab = ui.tab("workspace_colors", label="Colors")
        with (
            ui.tab_panels(tabs, value=general_tab)
            .props("animated")
            .classes("rbs-workspace-dialog-panels w-full")
        ):
            with ui.tab_panel(general_tab).classes("rbs-workspace-dialog-panel"):
                _workspace_tab(
                    session.store,
                    workspace,
                    session,
                    session.rebuild,
                    dialog=dialog,
                    settings_only=True,
                )
            with ui.tab_panel(colors_tab).classes(
                "rbs-workspace-dialog-panel rbs-workspace-dialog-colors"
            ):
                _colors_settings(
                    workspace,
                    persist_colors,
                    apply_theme,
                )
    session.workspace_dialog = dialog
    dialog.open()
