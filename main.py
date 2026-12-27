#!/usr/bin/env python3
"""Cross-platform desktop uninstaller built with PySide6 / Qt 6."""
from __future__ import annotations

import platform
import shutil
import sys
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
    QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QSplitter,
    QStatusBar, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from uninstaller_core import (
    CommandError, DependencyReport, InstalledApp, apt_removal_preview,
    build_file_removal_plan, discover_installed_apps, find_managed_app_for_file, scan_dependencies,
    uninstall_app, uninstall_file_plan,
)


class UninstallerWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Uninstaller")
        self.resize(1120, 740)
        self.setMinimumSize(820, 560)
        self.apps: list[InstalledApp] = []
        self.by_key: dict[str, InstalledApp] = {}
        self.file_entries: dict[str, InstalledApp] = {}
        self.current: InstalledApp | None = None
        self._build_ui()
        self.refresh_apps()

    def _build_ui(self) -> None:
        central = QWidget(self)
        root = QVBoxLayout(central)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(12)

        heading = QHBoxLayout()
        title_col = QVBoxLayout()
        title = QLabel("Installed applications")
        title.setObjectName("pageTitle")
        subtitle = QLabel(f"Discover, inspect and remove software · {platform.system()} {platform.machine()}")
        subtitle.setObjectName("subtitle")
        title_col.addWidget(title)
        title_col.addWidget(subtitle)
        heading.addLayout(title_col)
        heading.addStretch(1)
        self.refresh_button = QPushButton("Refresh list")
        self.refresh_button.clicked.connect(self.refresh_apps)
        heading.addWidget(self.refresh_button)
        root.addLayout(heading)

        toolbar = QHBoxLayout()
        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText("Search installed applications…")
        self.search_box.textChanged.connect(self.apply_filters)
        toolbar.addWidget(self.search_box, 1)
        self.source_filter = QComboBox()
        self.source_filter.addItem("All sources")
        self.source_filter.currentTextChanged.connect(self.apply_filters)
        self.source_filter.setMinimumWidth(190)
        toolbar.addWidget(self.source_filter)
        self.choose_file_button = QPushButton("Select executable / file…")
        self.choose_file_button.clicked.connect(self.choose_file)
        toolbar.addWidget(self.choose_file_button)
        root.addLayout(toolbar)

        splitter = QSplitter(Qt.Orientation.Vertical)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Application / package", "Version", "Source", "Publisher"])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setSortingEnabled(True)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().setMinimumSectionSize(105)
        self.table.horizontalHeader().resizeSection(0, 340)
        self.table.horizontalHeader().resizeSection(1, 140)
        self.table.horizontalHeader().resizeSection(2, 190)
        self.table.itemSelectionChanged.connect(self.selection_changed)
        splitter.addWidget(self.table)

        detail_panel = QWidget()
        detail_layout = QVBoxLayout(detail_panel)
        detail_layout.setContentsMargins(0, 10, 0, 0)
        action_row = QHBoxLayout()
        self.details_heading = QLabel("Application details")
        self.details_heading.setObjectName("sectionTitle")
        action_row.addWidget(self.details_heading)
        action_row.addStretch(1)
        self.scan_button = QPushButton("Scan dependencies")
        self.scan_button.setEnabled(False)
        self.scan_button.clicked.connect(self.scan_selected)
        self.uninstall_button = QPushButton("Uninstall selected…")
        self.uninstall_button.setObjectName("dangerButton")
        self.uninstall_button.setEnabled(False)
        self.uninstall_button.clicked.connect(self.uninstall_selected)
        action_row.addWidget(self.scan_button)
        action_row.addWidget(self.uninstall_button)
        detail_layout.addLayout(action_row)

        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setPlaceholderText("Select an application to view its details and uninstall information.")
        self.details.setMaximumBlockCount(5000)
        detail_layout.addWidget(self.details, 1)
        splitter.addWidget(detail_panel)
        splitter.setSizes([440, 230])
        root.addWidget(splitter, 1)

        # Storage meter: the disk containing the current user's home directory.
        storage_row = QHBoxLayout()
        storage_row.setSpacing(12)
        self.storage_bar = QProgressBar()
        self.storage_bar.setObjectName("storageBar")
        self.storage_bar.setRange(0, 100)
        self.storage_bar.setValue(0)
        self.storage_bar.setTextVisible(False)
        self.storage_bar.setFixedHeight(14)
        self.storage_bar.setSizePolicy(
            self.storage_bar.sizePolicy().Policy.Expanding,
            self.storage_bar.sizePolicy().Policy.Fixed,
        )
        self.storage_percentage = QLabel("--%")
        self.storage_percentage.setObjectName("storagePercentage")
        self.storage_percentage.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.storage_percentage.setMinimumWidth(52)
        storage_row.addWidget(self.storage_bar, 1)
        storage_row.addWidget(self.storage_percentage)
        root.addLayout(storage_row)

        self.storage_timer = QTimer(self)
        self.storage_timer.setInterval(15000)
        self.storage_timer.timeout.connect(self._refresh_storage_usage)
        self.storage_timer.start()
        self._refresh_storage_usage()

        self.setCentralWidget(central)
        self.setStatusBar(QStatusBar(self))
        self.statusBar().showMessage("Ready")
        self.setStyleSheet("""
            QMainWindow, QWidget { background: #171a20; color: #e8eaf0; font-size: 13px; }
            QLabel#pageTitle { font-size: 25px; font-weight: 700; color: #ffffff; }
            QLabel#subtitle { color: #aab2c0; font-size: 12px; }
            QLabel#sectionTitle { font-size: 15px; font-weight: 650; }
            QLineEdit, QComboBox, QPlainTextEdit, QTableWidget {
                background: #20252e; border: 1px solid #353d49; border-radius: 7px;
                padding: 7px; selection-background-color: #345b8c;
            }
            QHeaderView::section { background: #252b35; color: #cbd2de; padding: 8px; border: 0; }
            QTableWidget { gridline-color: #303744; alternate-background-color: #1d222b; }
            QProgressBar#storageBar {
                background: #252b35; border: 1px solid #414b5a; border-radius: 6px;
                padding: 1px;
            }
            QProgressBar#storageBar::chunk { background: #4d91dc; border-radius: 4px; }
            QLabel#storagePercentage { color: #dce5f2; font-weight: 700; }
            QPushButton { background: #2b3441; border: 1px solid #414d5d; border-radius: 7px; padding: 8px 13px; }
            QPushButton:hover { background: #374456; }
            QPushButton:disabled { color: #6d7480; background: #232832; }
            QPushButton#dangerButton { background: #8e343b; border-color: #a64a51; font-weight: 650; }
            QPushButton#dangerButton:hover { background: #a33e47; }
            QStatusBar { color: #aab2c0; }
        """)

    @staticmethod
    def _format_bytes(value: int) -> str:
        units = ("B", "KiB", "MiB", "GiB", "TiB", "PiB")
        amount = float(value)
        for unit in units:
            if amount < 1024 or unit == units[-1]:
                return f"{amount:.1f} {unit}"
            amount /= 1024
        return f"{amount:.1f} PiB"

    def _refresh_storage_usage(self) -> None:
        """Update the storage meter for the volume containing the user's home folder."""
        home = Path.home()
        try:
            usage = shutil.disk_usage(home)
            percentage = round((usage.used / usage.total) * 100) if usage.total else 0
            self.storage_bar.setValue(max(0, min(100, percentage)))
            self.storage_percentage.setText(f"{percentage}%")
            description = (
                f"Storage used on the volume containing {home}: "
                f"{self._format_bytes(usage.used)} used of "
                f"{self._format_bytes(usage.total)} total "
                f"({self._format_bytes(usage.free)} free)."
            )
            self.storage_bar.setToolTip(description)
            self.storage_percentage.setToolTip(description)
        except OSError as exc:
            self.storage_bar.setValue(0)
            self.storage_percentage.setText("--%")
            self.storage_bar.setToolTip(f"Unable to read disk usage for {home}: {exc}")
            self.storage_percentage.setToolTip(f"Unable to read disk usage for {home}: {exc}")

    def refresh_apps(self) -> None:
        self.refresh_button.setEnabled(False)
        self.statusBar().showMessage("Scanning installed applications and packages…")
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self.apps = discover_installed_apps()
            # Keep selected loose files in the list until the next refresh.
            self.apps.extend(self.file_entries.values())
            self.by_key = {app.key: app for app in self.apps}
            self._populate_sources()
            self.apply_filters()
            self.statusBar().showMessage(f"Found {len(self.apps):,} installed records")
        except Exception as exc:  # discovery errors are visible rather than fatal
            self.statusBar().showMessage(f"Discovery error: {exc}")
            QMessageBox.warning(self, "Discovery warning", str(exc))
        finally:
            QApplication.restoreOverrideCursor()
            self.refresh_button.setEnabled(True)

    def _populate_sources(self) -> None:
        current = self.source_filter.currentText()
        sources = sorted({app.source for app in self.apps}, key=str.casefold)
        self.source_filter.blockSignals(True)
        self.source_filter.clear()
        self.source_filter.addItem("All sources")
        self.source_filter.addItems(sources)
        index = self.source_filter.findText(current)
        if index >= 0:
            self.source_filter.setCurrentIndex(index)
        self.source_filter.blockSignals(False)

    def apply_filters(self) -> None:
        query = self.search_box.text().casefold().strip()
        source = self.source_filter.currentText()
        selected_key = self.current.key if self.current else None
        rows = [app for app in self.apps
                if (source == "All sources" or app.source == source)
                and (not query or query in app.name.casefold() or query in app.publisher.casefold()
                     or query in app.version.casefold() or query in app.location.casefold())]
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(rows))
        for row, app in enumerate(rows):
            values = (app.name, app.version, app.source, app.publisher)
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                if col == 0:
                    item.setData(Qt.ItemDataRole.UserRole, app.key)
                self.table.setItem(row, col, item)
        self.table.setSortingEnabled(True)
        self.table.sortItems(0, Qt.SortOrder.AscendingOrder)
        self.current = None
        self.scan_button.setEnabled(False)
        self.uninstall_button.setEnabled(False)
        self.details.clear()
        if selected_key:
            for row in range(self.table.rowCount()):
                item = self.table.item(row, 0)
                if item and item.data(Qt.ItemDataRole.UserRole) == selected_key:
                    self.table.selectRow(row)
                    break

    def selection_changed(self) -> None:
        selected = self.table.selectedItems()
        if not selected:
            self.current = None
            self.scan_button.setEnabled(False)
            self.uninstall_button.setEnabled(False)
            return
        key = self.table.item(selected[0].row(), 0).data(Qt.ItemDataRole.UserRole)
        self.current = self.by_key.get(key)
        if not self.current:
            return
        self.details.setPlainText(self.current.details())
        self.details_heading.setText(self.current.name)
        self.scan_button.setEnabled(True)
        self.uninstall_button.setEnabled(self.current.uninstallable)
        if not self.current.uninstallable:
            self.statusBar().showMessage("This entry has no registered uninstaller.")

    def choose_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose an executable or file", str(Path.home()),
            "Programs and executables (*.exe *.com *.bat *.cmd *.sh *.AppImage *.bin *.run);;All files (*)",
        )
        if not path:
            return
        candidate = Path(path)
        managed = find_managed_app_for_file(candidate, self.apps)
        if managed:
            self.search_box.clear()
            self.source_filter.setCurrentIndex(0)
            self.apply_filters()
            for row in range(self.table.rowCount()):
                item = self.table.item(row, 0)
                if item and item.data(Qt.ItemDataRole.UserRole) == managed.key:
                    self.table.selectRow(row)
                    break
            self.statusBar().showMessage(
                f"Matched this executable to the registered {managed.source} uninstall record: {managed.name}."
            )
            return
        key = f"file:{candidate.absolute()}"
        app = InstalledApp(
            key=key, name=candidate.name, version="", source="Selected file / portable program",
            location=str(candidate), command="file-remove", metadata={"path": str(candidate)},
        )
        self.file_entries[key] = app
        self.apps = [entry for entry in self.apps if entry.key != key] + [app]
        self.by_key[key] = app
        self._populate_sources()
        self.apply_filters()
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item and item.data(Qt.ItemDataRole.UserRole) == key:
                self.table.selectRow(row)
                break
        self.statusBar().showMessage("Loose executable selected. A file alone does not reveal everything its installer added.")

    def scan_selected(self) -> None:
        app = self.current
        if not app:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        self.scan_button.setEnabled(False)
        try:
            if app.source == "Selected file / portable program":
                plan = build_file_removal_plan(Path(app.metadata["path"]))
                report = DependencyReport(notes=[plan.explanation] + [f"Removal target: {p}" for p in plan.targets])
            else:
                report = scan_dependencies(app)
            lines = ["DEPENDENCIES", "=============="]
            lines.append("Required by this app:\n" + ("\n".join(f"  • {x}" for x in report.dependencies) or "  (not reported)"))
            lines.append("\nOther installed packages that depend on it:\n" + ("\n".join(f"  • {x}" for x in report.dependents) or "  (none found / not reported)"))
            lines.append("\nNotes:\n" + ("\n".join(f"  • {x}" for x in report.notes) or "  No additional notes."))
            self.details.setPlainText(app.details() + "\n\n" + "\n".join(lines))
            self.statusBar().showMessage("Dependency scan completed")
        except Exception as exc:
            QMessageBox.warning(self, "Dependency scan failed", str(exc))
        finally:
            QApplication.restoreOverrideCursor()
            self.scan_button.setEnabled(self.current is not None)

    def uninstall_selected(self) -> None:
        app = self.current
        if not app:
            return
        try:
            if app.source == "Selected file / portable program":
                plan = build_file_removal_plan(Path(app.metadata["path"]))
                preview = [plan.explanation, "", "Permanent removal target(s):"]
                preview.extend(f"  • {target}" for target in plan.targets)
                preview.extend(["", "No other files or packages can be inferred unless a Git checkout or installation manifest identifies them."])
                answer = QMessageBox.warning(
                    self, "Confirm file removal", "\n".join(preview),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Cancel,
                )
                if answer != QMessageBox.StandardButton.Yes:
                    return
                result_text = uninstall_file_plan(plan)
            else:
                extra = ""
                if app.source.startswith("APT"):
                    extra = "\n\nAPT removal simulation:\n" + apt_removal_preview(str(app.metadata["package"]))
                elif app.source.startswith("Python pip"):
                    report = scan_dependencies(app)
                    extra = "\n\nPackages depending on this distribution:\n" + (
                        "\n".join(report.dependents) if report.dependents else "None detected"
                    ) + "\n\nOnly the selected distribution will be passed to pip uninstall."
                elif app.source == "Windows registry":
                    extra = "\n\nRegistered uninstall command:\n" + str(app.command)
                elif app.source == "Windows Store / MSIX":
                    extra = "\n\nWindows will remove the selected MSIX package."
                elif app.source.startswith("Homebrew"):
                    report = scan_dependencies(app)
                    extra = "\n\nInstalled dependents:\n" + ("\n".join(report.dependents) or "None detected")
                message = f"Uninstall {app.name} ({app.version or 'version unknown'})?\n\nSource: {app.source}{extra}\n\nContinue?"
                answer = QMessageBox.warning(
                    self, "Confirm uninstall", message,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Cancel,
                )
                if answer != QMessageBox.StandardButton.Yes:
                    return
                QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
                result_text = uninstall_app(app)
            QMessageBox.information(self, "Uninstall started / completed", result_text[:12000])
            if app.source == "Selected file / portable program":
                self.file_entries.pop(app.key, None)
            self.current = None
            self.refresh_apps()
        except (CommandError, OSError, ValueError, KeyError) as exc:
            QMessageBox.critical(self, "Uninstall failed", str(exc))
            self.statusBar().showMessage("Uninstall failed; no success was reported")
        finally:
            QApplication.restoreOverrideCursor()


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("Uninstaller")
    app.setOrganizationName("D3F4ULT64")
    app.setFont(QFont("Segoe UI" if platform.system() == "Windows" else "Sans Serif", 10))
    window = UninstallerWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
