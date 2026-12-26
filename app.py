"""Desktop browser for the Wireless Telegraphy Register (WTR) database."""

from __future__ import annotations

import datetime
import html
import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

import wtr_backend
from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QSettings,
    QStandardPaths,
    Qt,
    QThread,
    QUrl,
    Signal,
)
from PySide6.QtGui import QAction, QColor, QDesktopServices, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSplitter,
    QSpinBox,
    QStatusBar,
    QTableView,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)


APP_NAME = "UK Radio Licence Database"
ORGANIZATION = "UK Radio Licence Database"
PAGE_SIZE_DEFAULT = 100
DATE_PRESETS = (
    ("Any date", None),
    ("Last 7 days", 7),
    ("Last 30 days", 30),
    ("Last 90 days", 90),
    ("Last 12 months", 365),
    ("Custom date...", "custom"),
)
DISPLAY_COLUMNS = (
    ("frequency_mhz", "Frequency (MHz)"),
    ("licensee", "Licensee"),
    ("mode", "Mode"),
    ("distance_miles", "Distance (mi)"),
    ("issue_date", "Issued / Updated"),
    ("licence_number", "Licence number"),
    ("site", "Site"),
    ("ngr", "NGR"),
    ("emission", "Emission"),
    ("sector", "Sector"),
)


def _backend() -> Any:
    """Validate the statically imported backend API."""
    module = wtr_backend
    expected = (
        "initialize_database",
        "import_csv",
        "query_licences",
        "list_sectors",
        "database_status",
        "resolve_location",
        "export_scanner_csv",
        "generate_map",
    )
    missing = [name for name in expected if not callable(getattr(module, name, None))]
    if missing:
        raise RuntimeError(f"The backend is missing required functions: {', '.join(missing)}")
    return module


BAND_PRESETS = (
    ("All Bands", None, None),
    ("Airband", 118.0, 137.0),
    ("VHF Business", 138.0, 174.0),
    ("Marine VHF", 156.0, 163.0),
    ("PMR446", 446.0, 446.2),
    ("UHF Business", 400.0, 470.0),
)


class TaskWorker(QThread):
    """Run one backend operation away from the GUI thread."""

    progress = Signal(int, int)
    succeeded = Signal(object)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, function: Callable[..., Any], *, progress: bool = False):
        super().__init__()
        self.function = function
        self.has_progress = progress
        self._cancel_event = threading.Event()
        self._last_progress_at = 0.0

    def cancel(self) -> None:
        self._cancel_event.set()

    def _report_progress(self, current: int, total: int) -> None:
        now = time.monotonic()
        if (total > 0 and current >= total) or now - self._last_progress_at >= 0.1:
            self._last_progress_at = now
            self.progress.emit(int(current), int(total))

    def run(self) -> None:
        try:
            result = self.function(
                self._report_progress if self.has_progress else None,
                self._cancel_event.is_set,
            )
            if self._cancel_event.is_set():
                self.cancelled.emit()
            else:
                self.succeeded.emit(result)
        except Exception as exc:
            if self._cancel_event.is_set() or isinstance(exc, (InterruptedError,)) or (
                "cancel" in type(exc).__name__.lower()
            ):
                self.cancelled.emit()
            else:
                self.failed.emit(str(exc) or type(exc).__name__)


class LicenceTableModel(QAbstractTableModel):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.rows: list[dict[str, Any]] = []

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(DISPLAY_COLUMNS)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid() or not (0 <= index.row() < len(self.rows)):
            return None
        key = DISPLAY_COLUMNS[index.column()][0]
        value = self.rows[index.row()].get(key)
        if role == Qt.ItemDataRole.DisplayRole:
            if value is None:
                return ""
            if key == "frequency_mhz":
                try:
                    return f"{float(value):.5f}".rstrip("0").rstrip(".")
                except (TypeError, ValueError):
                    return str(value)
            if key == "distance_miles":
                try:
                    return f"{float(value):.2f}"
                except (TypeError, ValueError):
                    return str(value)
            return str(value)
        if role == Qt.ItemDataRole.TextAlignmentRole and key in (
            "frequency_mhz",
            "distance_miles",
        ):
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.ToolTipRole and key == "site":
            return str(value or "")
        return None

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Horizontal and 0 <= section < len(DISPLAY_COLUMNS):
            return DISPLAY_COLUMNS[section][1]
        if orientation == Qt.Orientation.Vertical:
            return section + 1
        return None

    def replace_rows(self, rows: list[dict[str, Any]]) -> None:
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()


class RecordDetailsDialog(QDialog):
    def __init__(self, row: dict[str, Any], parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Licence details")
        self.resize(720, 560)
        layout = QVBoxLayout(self)
        summary = QFormLayout()
        for key, title in (
            ("frequency_mhz", "Frequency (MHz)"),
            ("licensee", "Licensee"),
            ("licence_number", "Licence number"),
            ("site", "Site"),
            ("ngr", "National Grid Reference"),
            ("emission", "Emission"),
            ("mode", "Mode"),
            ("sector", "Sector"),
            ("latitude", "Latitude"),
            ("longitude", "Longitude"),
            ("distance_miles", "Distance (miles)"),
            ("issue_date", "Issued / Updated"),
        ):
            value = row.get(key)
            if value is not None and value != "":
                value_label = QLabel(str(value))
                value_label.setTextFormat(Qt.TextFormat.PlainText)
                summary.addRow(f"{title}:", value_label)
        layout.addLayout(summary)

        raw = row.get("raw_json")
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except (TypeError, ValueError):
                raw = {"raw_json": raw}
        if isinstance(raw, dict):
            all_fields = dict(raw)
        elif raw is None:
            all_fields = {}
        else:
            all_fields = {"raw_json": raw}
        for key, value in row.items():
            if key != "raw_json" and key not in all_fields:
                all_fields[key] = value
        raw_view = QTextEdit()
        raw_view.setReadOnly(True)
        raw_view.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
        raw_view.setPlainText(json.dumps(all_fields, ensure_ascii=False, indent=2, default=str))
        layout.addWidget(QLabel("All source and database fields:"))
        layout.addWidget(raw_view, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1360, 850)
        self.settings = QSettings(ORGANIZATION, APP_NAME)
        self.home_directory = self.settings.value("home", os.path.expanduser("~"), type=str)
        self.db_path = self._default_database_path()
        self._worker: TaskWorker | None = None
        self._workers: list[TaskWorker] = []
        self._busy = False
        self._close_when_idle = False
        self._sort_field = "frequency_mhz"
        self._descending = False
        self._page = 0
        self._total = 0
        self._location: tuple[float, float] | None = None
        self._resolved_location_text: str | None = None

        self._build_ui()
        self._apply_adaptive_style()
        self._make_actions()
        saved_postcode = self.settings.value("home_postcode", "", type=str)
        saved_radius = self.settings.value("home_radius_miles", 10.0, type=float)
        if saved_postcode:
            self.location_text.setText(saved_postcode)
            self.radius.setText(str(saved_radius))
        self._run_task(
            self._load_database,
            self._database_loaded,
            label="Preparing database…",
        )

    def _default_database_path(self) -> str:
        base = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation)
        if not base:
            base = os.path.join(os.path.expanduser("~"), ".uk-radio-licence-database")
        os.makedirs(base, exist_ok=True)
        return os.path.join(base, "wtr_database.db")

    def _build_ui(self) -> None:
        root = QWidget()
        outer = QVBoxLayout(root)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(10)

        title_row = QHBoxLayout()
        title = QLabel("UK Radio Licence Database")
        title.setObjectName("title")
        title_row.addWidget(title)
        self.import_button = QPushButton("Import CSV / Index")
        self.import_button.clicked.connect(self.import_csv)
        self.export_button = QPushButton("Export Scanner CSV")
        self.export_button.clicked.connect(self.export_scanner_csv)
        self.export_button.setToolTip(
            "CHIRP-compatible RX-only CSV. Mode, step, and tones use defaults; review them before use."
        )
        self.map_button = QPushButton("Generate Map")
        self.map_button.clicked.connect(self.generate_map)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.clicked.connect(self.apply_filters)
        title_row.addWidget(self.import_button)
        title_row.addWidget(self.export_button)
        title_row.addWidget(self.map_button)
        title_row.addWidget(self.refresh_button)
        title_row.addStretch(1)
        self.status_label = QLabel("Starting…")
        self.status_label.setObjectName("databaseStatus")
        title_row.addWidget(self.status_label)
        outer.addLayout(title_row)

        filters = QGroupBox("Search licences")
        grid = QGridLayout(filters)
        self.frequency = self._line("e.g. 145.500")
        self.min_frequency = self._line()
        self.max_frequency = self._line()
        self.tolerance = self._line("MHz")
        self.tolerance.setText("0.025")
        self.use_tolerance = QCheckBox("± tolerance")
        self.use_tolerance.toggled.connect(self.tolerance.setEnabled)
        self.tolerance.setEnabled(False)
        tolerance_control = QWidget()
        tolerance_layout = QHBoxLayout(tolerance_control)
        tolerance_layout.setContentsMargins(0, 0, 0, 0)
        tolerance_layout.addWidget(self.tolerance, 1)
        tolerance_layout.addWidget(self.use_tolerance)
        self.licensee = self._line("Name contains…")
        self.licence_number = self._line("Licence number")
        self.emission = self._line("Emission")
        self.sector = QComboBox()
        self.sector.addItem("All sectors", "")
        self.sector.setMinimumWidth(160)
        self.mode = QComboBox()
        self.mode.addItem("All modes", "")
        for label in wtr_backend.MODES:
            self.mode.addItem(label, label)
        self.location_text = self._line("Postcode or place")
        self.location_text.textChanged.connect(self._location_text_changed)
        self.radius = self._line("Miles")
        self.radius.setText("10")
        self.include_unmapped = QCheckBox("Include unmapped sites")
        self.dedupe = QCheckBox("Hide duplicate freq + licensee")
        self.date_range = QComboBox()
        for label, days in DATE_PRESETS:
            self.date_range.addItem(label, days)
        self.date_since = self._line("YYYY-MM-DD")
        self.date_since.setEnabled(False)
        self.date_range.currentIndexChanged.connect(
            lambda _i: self.date_since.setEnabled(self.date_range.currentData() == "custom")
        )
        self.resolve_button = QPushButton("Find location")
        self.resolve_button.clicked.connect(self.resolve_location)
        self.save_home_button = QPushButton("Save as home")
        self.save_home_button.clicked.connect(self.save_home_location)
        self.apply_button = QPushButton("Search")
        self.apply_button.setDefault(True)
        self.apply_button.clicked.connect(self.apply_filters)
        self.clear_button = QPushButton("Clear")
        self.clear_button.clicked.connect(self.clear_filters)

        preset_row = QHBoxLayout()
        for label, low, high in BAND_PRESETS:
            button = QPushButton(label)
            button.clicked.connect(lambda _checked=False, lo=low, hi=high: self.apply_band_preset(lo, hi))
            preset_row.addWidget(button)
        preset_row.addStretch(1)
        grid.addLayout(preset_row, 0, 0, 1, 4)

        self._add_field(grid, 1, 0, "Frequency (MHz)", self.frequency)
        self._add_field(grid, 1, 1, "Minimum (MHz)", self.min_frequency)
        self._add_field(grid, 1, 2, "Maximum (MHz)", self.max_frequency)
        self._add_field(grid, 1, 3, "Tolerance (MHz)", tolerance_control)
        self._add_field(grid, 2, 0, "Licensee", self.licensee)
        self._add_field(grid, 2, 1, "Licence number", self.licence_number)
        self._add_field(grid, 2, 2, "Emission", self.emission)
        self._add_field(grid, 2, 3, "Sector", self.sector)
        self._add_field(grid, 4, 0, "Mode", self.mode)
        self._add_field(grid, 4, 1, "Date / Recency", self.date_range)
        self._add_field(grid, 4, 2, "Issued/Changed since (YYYY-MM-DD)", self.date_since)
        self._add_field(grid, 3, 0, "Near postcode/place", self.location_text)
        self._add_field(grid, 3, 1, "Radius (miles)", self.radius)
        location_controls = QHBoxLayout()
        location_controls.addWidget(self.resolve_button)
        location_controls.addWidget(self.save_home_button)
        location_controls.addWidget(self.include_unmapped)
        location_controls.addWidget(self.dedupe)
        grid.addLayout(location_controls, 3, 2, 1, 2)
        action_row = QHBoxLayout()
        action_row.addWidget(self.apply_button)
        action_row.addWidget(self.clear_button)
        action_row.addStretch(1)
        self.location_label = QLabel("No location selected")
        action_row.addWidget(self.location_label)
        grid.setRowMinimumHeight(5, 36)
        grid.setVerticalSpacing(8)
        grid.addLayout(action_row, 5, 0, 1, 4)
        outer.addWidget(filters)

        table_row = QHBoxLayout()
        self.result_label = QLabel("No results loaded")
        table_row.addWidget(self.result_label)
        table_row.addStretch(1)
        table_row.addWidget(QLabel("Rows per page:"))
        self.page_size = QSpinBox()
        self.page_size.setRange(10, 1000)
        self.page_size.setSingleStep(50)
        self.page_size.setValue(PAGE_SIZE_DEFAULT)
        self.page_size.valueChanged.connect(self._page_size_changed)
        table_row.addWidget(self.page_size)
        self.details_button = QPushButton("Details")
        self.details_button.clicked.connect(self.show_selected_details)
        table_row.addWidget(self.details_button)
        outer.addLayout(table_row)

        self.table_model = LicenceTableModel(self)
        self.table = QTableView()
        self.table.setModel(self.table_model)
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setSortingEnabled(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().sectionClicked.connect(self._sort_clicked)
        self.table.doubleClicked.connect(lambda _index: self.show_selected_details())
        self.table.setColumnWidth(0, 125)
        self.table.setColumnWidth(1, 220)
        self.table.setColumnWidth(2, 150)
        self.table.setColumnWidth(3, 240)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self.table)
        inspector = QWidget()
        inspector.setMinimumWidth(300)
        inspector_layout = QVBoxLayout(inspector)
        inspector_layout.setContentsMargins(10, 4, 4, 4)
        inspector_layout.addWidget(QLabel("Licence inspector"))
        self.inspector_title = QLabel("Select a licence to inspect its fields.")
        self.inspector_title.setWordWrap(True)
        self.inspector_title.setObjectName("inspectorTitle")
        self.inspector_title.setTextFormat(Qt.TextFormat.PlainText)
        inspector_layout.addWidget(self.inspector_title)
        self.copy_frequency_button = QPushButton("Copy frequency")
        self.copy_frequency_button.setEnabled(False)
        self.copy_frequency_button.clicked.connect(self.copy_selected_frequency)
        inspector_layout.addWidget(self.copy_frequency_button)
        self.inspector_link = QTextBrowser()
        self.inspector_link.setMaximumHeight(48)
        self.inspector_link.setOpenExternalLinks(True)
        self.inspector_link.setPlaceholderText("Coordinates will appear here when available.")
        inspector_layout.addWidget(self.inspector_link)
        self.inspector_text = QTextEdit()
        self.inspector_text.setReadOnly(True)
        self.inspector_text.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
        self.inspector_text.setPlaceholderText("All source and database fields will appear here.")
        inspector_layout.addWidget(self.inspector_text, 1)
        splitter.addWidget(inspector)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        outer.addWidget(splitter, 1)
        self.table.selectionModel().selectionChanged.connect(self._selection_changed)
        self.table_model.modelReset.connect(self._clear_inspector)

        navigation = QHBoxLayout()
        self.previous_button = QPushButton("← Previous")
        self.previous_button.clicked.connect(self.previous_page)
        self.page_label = QLabel("Page 1")
        self.page_label.setMinimumWidth(110)
        self.page_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.next_button = QPushButton("Next →")
        self.next_button.clicked.connect(self.next_page)
        navigation.addStretch(1)
        navigation.addWidget(self.previous_button)
        navigation.addWidget(self.page_label)
        navigation.addWidget(self.next_button)
        navigation.addStretch(1)
        outer.addLayout(navigation)

        task_row = QHBoxLayout()
        self.task_label = QLabel("Ready")
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setMaximumWidth(260)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel_task)
        task_row.addWidget(self.task_label, 1)
        task_row.addWidget(self.progress_bar)
        task_row.addWidget(self.cancel_button)
        outer.addLayout(task_row)

        self.setCentralWidget(root)
        self.setStatusBar(QStatusBar())
        self.statusBar().showMessage(f"Database: {self.db_path}")

    @staticmethod
    def _line(placeholder: str = "") -> QLineEdit:
        field = QLineEdit()
        field.setPlaceholderText(placeholder)
        return field

    @staticmethod
    def _add_field(grid: QGridLayout, row: int, col: int, label: str, widget: QWidget) -> None:
        cell = QWidget()
        layout = QVBoxLayout(cell)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        label_widget = QLabel(label)
        label_widget.setObjectName("fieldLabel")
        layout.addWidget(label_widget)
        layout.addWidget(widget)
        grid.addWidget(cell, row, col)

    def _make_actions(self) -> None:
        file_menu = self.menuBar().addMenu("&Database")
        import_action = QAction("Import CSV / build database indexes…", self)
        import_action.triggered.connect(self.import_csv)
        file_menu.addAction(import_action)
        file_menu.addSeparator()
        home_action = QAction("Set default folder…", self)
        home_action.triggered.connect(self.choose_home)
        file_menu.addAction(home_action)
        file_menu.addAction("Exit", self.close)

        export_menu = self.menuBar().addMenu("&Export")
        scanner_action = QAction("Export scanner CSV…", self)
        scanner_action.triggered.connect(self.export_scanner_csv)
        export_menu.addAction(scanner_action)
        map_action = QAction("Generate map…", self)
        map_action.triggered.connect(self.generate_map)
        export_menu.addAction(map_action)

        help_menu = self.menuBar().addMenu("&Help")
        scanner_notes = QAction("Scanner CSV assumptions and counts…", self)
        scanner_notes.triggered.connect(self.show_scanner_notes)
        help_menu.addAction(scanner_notes)

        refresh_action = QAction("Refresh results", self)
        refresh_action.setShortcut("F5")
        refresh_action.triggered.connect(self.apply_filters)
        self.addAction(refresh_action)

    def _apply_adaptive_style(self) -> None:
        palette = QApplication.palette()
        bg = palette.color(QPalette.ColorRole.Window)
        text = palette.color(QPalette.ColorRole.WindowText)
        base = palette.color(QPalette.ColorRole.Base)
        if bg.lightness() >= 128:
            base, alternate, cell_text = QColor("#FFFFFF"), QColor("#F4F6F9"), QColor("#111111")
        else:
            cell_text = palette.color(QPalette.ColorRole.Text)
            alternate = base.lighter(115)
        accent = palette.color(QPalette.ColorRole.Highlight)
        self.setStyleSheet(
            "QGroupBox { font-weight: 600; border: 1px solid palette(mid); "
            "border-radius: 6px; margin-top: 8px; padding-top: 8px; }"
            "QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; }"
            "QLabel#title { font-size: 20px; font-weight: 700; }"
            "QLabel#databaseStatus, QLabel#fieldLabel { color: palette(mid); }"
            "QPushButton { padding: 6px 12px; }"
            f"QTableView {{ background: {base.name()}; alternate-background-color: {alternate.name()}; "
            f"color: {cell_text.name()}; }}"
            f"QTableView::item {{ color: {cell_text.name()}; }}"
            f"QTableView::item:alternate {{ background: {alternate.name()}; color: {cell_text.name()}; }}"
            f"QTableView::item:selected {{ background: {accent.name()}; color: "
            f"{palette.color(QPalette.ColorRole.HighlightedText).name()}; }}"
            f"QWidget {{ color: {text.name()}; }}"
            f"QMainWindow, QWidget#centralWidget {{ background: {bg.name()}; }}"
        )

    def _run_task(
        self,
        function: Callable[[Callable[[int, int], None] | None, Callable[[], bool]], Any],
        on_success: Callable[[Any], None] | None = None,
        *,
        progress: bool = False,
        label: str = "Working…",
    ) -> None:
        if self._busy:
            return
        self._active_success = on_success
        worker = TaskWorker(function, progress=progress)
        self._worker = worker
        self._workers.append(worker)
        worker.progress.connect(self._progress_changed)
        worker.succeeded.connect(self._task_succeeded)
        worker.failed.connect(self._task_failed)
        worker.cancelled.connect(self._task_cancelled)
        worker.finished.connect(self._worker_finished)
        self._set_busy(True, label)
        worker.start()

    def _worker_finished(self) -> None:
        worker = self.sender()
        if worker in self._workers:
            self._workers.remove(worker)
        if self._worker is worker:
            self._worker = None
        worker.deleteLater()
        if self._close_when_idle and not self._workers:
            self.close()

    def _set_busy(self, busy: bool, label: str = "Ready") -> None:
        self._busy = busy
        self.task_label.setText(label)
        self.cancel_button.setEnabled(busy)
        self.apply_button.setEnabled(not busy)
        self.resolve_button.setEnabled(not busy)
        self.save_home_button.setEnabled(not busy)
        self.import_button.setEnabled(not busy)
        self.export_button.setEnabled(not busy)
        self.map_button.setEnabled(not busy)
        self.refresh_button.setEnabled(not busy)
        self.previous_button.setEnabled(not busy and self._page > 0)
        self.next_button.setEnabled(not busy and (self._page + 1) * self.page_size.value() < self._total)
        if busy:
            self.progress_bar.setRange(0, 0)
            self.progress_bar.setValue(0)
        else:
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(0)

    def _progress_changed(self, current: int, total: int) -> None:
        if total > 0:
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(max(0, min(100, int(current * 100 / total))))
            self.task_label.setText(f"Working… {current:,} / {total:,}")
        else:
            self.progress_bar.setRange(0, 0)

    def _task_succeeded(self, result: Any) -> None:
        self._set_busy(False)
        callback = getattr(self, "_active_success", None)
        self._active_success = None
        if self._close_when_idle:
            return
        if callback:
            try:
                callback(result)
            except Exception as exc:
                QMessageBox.critical(self, "Operation failed", str(exc))

    def _task_failed(self, message: str) -> None:
        self._set_busy(False, "Operation failed")
        self._active_success = None
        self.statusBar().showMessage("Operation failed", 8000)
        if not self._close_when_idle:
            QMessageBox.critical(self, "Operation failed", message)

    def _task_cancelled(self) -> None:
        self._set_busy(False, "Cancelled")
        self.statusBar().showMessage("Operation cancelled", 5000)
        self._active_success = None

    def closeEvent(self, event: Any) -> None:
        if self._workers:
            self._close_when_idle = True
            self.task_label.setText("Cancelling background work before closing…")
            self.cancel_button.setEnabled(False)
            for worker in self._workers:
                worker.cancel()
            event.ignore()
            return
        event.accept()

    def cancel_task(self) -> None:
        if self._worker and self._busy:
            self._worker.cancel()
            self.cancel_button.setEnabled(False)
            self.task_label.setText("Cancelling…")

    def _load_database(
        self, _progress: Callable[[int, int], None] | None, _cancelled: Callable[[], bool]
    ) -> tuple[int, Any, list[str]]:
        backend = _backend()
        backend.initialize_database(self.db_path)
        count, updated = backend.database_status(self.db_path)
        sectors = backend.list_sectors(self.db_path)
        return count, updated, sectors

    def _database_loaded(self, result: tuple[int, Any, list[str]]) -> None:
        count, updated, sectors = result
        if updated:
            updated_date = str(updated).split("T", 1)[0].split(" ", 1)[0]
            self.status_label.setText(f"{count:,} licences · Updated {updated_date}")
            self.status_label.setToolTip(f"Last updated: {updated}")
        else:
            self.status_label.setText(f"{count:,} licences · Not yet imported")
        self.sector.clear()
        self.sector.addItem("All sectors", "")
        for item in sectors:
            self.sector.addItem(str(item), str(item))
        if self.location_text.text().strip():
            self.resolve_location()
        else:
            self._start_query()

    def _build_filters(self) -> dict[str, Any]:
        location_text = self.location_text.text().strip()
        filters: dict[str, Any] = {
            "frequency": self._optional_float(self.frequency, "Frequency"),
            "min_frequency": self._optional_float(self.min_frequency, "Minimum frequency"),
            "max_frequency": self._optional_float(self.max_frequency, "Maximum frequency"),
            "tolerance": (
                self._optional_float(self.tolerance, "Tolerance")
                if self.use_tolerance.isChecked()
                else None
            ),
            "licensee": self.licensee.text().strip(),
            "licence_number": self.licence_number.text().strip(),
            "emission": self.emission.text().strip(),
            "sector": self.sector.currentData() or "",
            "mode": self.mode.currentData() or "",
            "include_unmapped": self.include_unmapped.isChecked(),
            "dedupe": self.dedupe.isChecked(),
            "issued_since": self._issued_since(),
        }
        if location_text and (
            self._location is None or location_text != self._resolved_location_text
        ):
            raise ValueError("Resolve the entered postcode or place before searching or exporting.")
        if location_text and self._location is not None:
            filters["latitude"], filters["longitude"] = self._location
            radius = self._optional_float(self.radius, "Radius")
            radius = 10.0 if radius is None else radius
            if radius < 0:
                raise ValueError("Radius must be zero or more miles.")
            filters["radius_miles"] = radius
        else:
            filters["latitude"] = None
            filters["longitude"] = None
            filters["radius_miles"] = None
        return filters

    def _issued_since(self) -> str | None:
        choice = self.date_range.currentData()
        if choice is None:
            return None
        if choice == "custom":
            text = self.date_since.text().strip()
            if not text:
                return None
            since = _backend().normalise_date(text)
            if since is None:
                raise ValueError("Issued/Changed since must be a date in YYYY-MM-DD format.")
            return since
        return (datetime.date.today() - datetime.timedelta(days=int(choice))).isoformat()

    @staticmethod
    def _optional_float(field: QLineEdit, name: str) -> float | None:
        text = field.text().strip()
        if not text:
            return None
        try:
            return float(text)
        except ValueError as exc:
            raise ValueError(f"{name} must be a number.") from exc

    def apply_filters(self) -> None:
        try:
            filters = self._build_filters()
        except ValueError as exc:
            QMessageBox.warning(self, "Check search criteria", str(exc))
            return
        self._page = 0
        self._start_query(filters)

    def _start_query(self, filters: dict[str, Any] | None = None) -> None:
        if filters is None:
            try:
                filters = self._build_filters()
            except ValueError as exc:
                QMessageBox.warning(self, "Resolve search location", str(exc))
                return
        page = self._page
        size = self.page_size.value()
        sort_field, descending = self._sort_field, self._descending

        def query(_progress: Any, _cancelled: Any) -> tuple[list[dict[str, Any]], int]:
            backend = _backend()
            return backend.query_licences(
                self.db_path,
                filters,
                limit=size,
                offset=page * size,
                sort=sort_field,
                descending=descending,
            )

        self._run_task(query, self._results_loaded, label="Searching licences…")

    def _results_loaded(self, result: tuple[list[dict[str, Any]], int]) -> None:
        rows, self._total = result
        self.table_model.replace_rows(rows)
        self.table.setColumnHidden(
            [key for key, _ in DISPLAY_COLUMNS].index("distance_miles"), self._location is None
        )
        self.result_label.setText(f"{self._total:,} matching licences")
        pages = max(1, (self._total + self.page_size.value() - 1) // self.page_size.value())
        self.page_label.setText(f"Page {self._page + 1} of {pages}")
        self._set_busy(False)

    def _sort_clicked(self, column: int) -> None:
        field = DISPLAY_COLUMNS[column][0]
        if self._sort_field == field:
            self._descending = not self._descending
        else:
            self._sort_field = field
            self._descending = field == "issue_date"
        self._page = 0
        self._start_query()

    def previous_page(self) -> None:
        if self._page > 0:
            self._page -= 1
            self._start_query()

    def next_page(self) -> None:
        if (self._page + 1) * self.page_size.value() < self._total:
            self._page += 1
            self._start_query()

    def _page_size_changed(self, _value: int) -> None:
        self._page = 0
        if not self._busy:
            self._start_query()

    def apply_band_preset(self, low: float | None, high: float | None) -> None:
        self.min_frequency.setText("" if low is None else f"{low:.1f}")
        self.max_frequency.setText("" if high is None else f"{high:.1f}")
        self.apply_filters()

    def clear_filters(self) -> None:
        for field in (
            self.frequency,
            self.min_frequency,
            self.max_frequency,
            self.tolerance,
            self.licensee,
            self.licence_number,
            self.emission,
            self.location_text,
        ):
            field.clear()
        self.radius.setText("10")
        self.sector.setCurrentIndex(0)
        self.mode.setCurrentIndex(0)
        self.date_range.setCurrentIndex(0)
        self.date_since.clear()
        self.include_unmapped.setChecked(False)
        self.dedupe.setChecked(False)
        self._location = None
        self._resolved_location_text = None
        self.location_label.setText("No location selected")
        self.apply_filters()

    def _location_text_changed(self, text: str) -> None:
        if self._location is not None and text.strip() != self._resolved_location_text:
            self._location = None
            self._resolved_location_text = None
            self.location_label.setText("Location changed; resolve again")

    def resolve_location(self) -> None:
        text = self.location_text.text().strip()
        if not text:
            QMessageBox.information(self, "Location required", "Enter a postcode or place name.")
            return

        def resolve(_progress: Any, cancelled: Callable[[], bool]) -> tuple[float, float]:
            return _backend().resolve_location(self.db_path, text, cancelled=cancelled)

        def resolved(location: tuple[float, float]) -> None:
            self._location = (float(location[0]), float(location[1]))
            self._resolved_location_text = text
            self.location_label.setText(f"Location: {self._location[0]:.5f}, {self._location[1]:.5f}")
            self.apply_filters()

        self._run_task(resolve, resolved, label=f"Finding {text}…")

    def save_home_location(self) -> None:
        postcode = self.location_text.text().strip()
        if not postcode:
            QMessageBox.information(self, "Home location required", "Enter a postcode or place name.")
            return
        try:
            radius = self._optional_float(self.radius, "Radius")
        except ValueError as exc:
            QMessageBox.warning(self, "Check radius", str(exc))
            return
        if radius is None or radius < 0:
            QMessageBox.warning(self, "Check radius", "Radius must be zero or more miles.")
            return
        self.settings.setValue("home_postcode", postcode)
        self.settings.setValue("home_radius_miles", radius)
        self.statusBar().showMessage(
            f"Saved {postcode} as your home location ({radius:g} mile radius)", 6000
        )
        if self._location is not None and postcode == self._resolved_location_text:
            self.apply_filters()
        else:
            self.resolve_location()

    def show_selected_details(self) -> None:
        selection = self.table.selectionModel().selectedRows()
        if not selection:
            return
        row = self.table_model.rows[selection[0].row()]
        dialog = RecordDetailsDialog(row, self)
        if row.get("latitude") is not None and row.get("longitude") is not None:
            coords = f"{row['latitude']},{row['longitude']}"
            link = QLabel(f'<a href="https://www.google.com/maps/search/?api=1&query={coords}">Open coordinates in map</a>')
            link.setOpenExternalLinks(True)
            dialog.layout().insertWidget(1, link)
        dialog.exec()

    @staticmethod
    def _all_fields(row: dict[str, Any]) -> dict[str, Any]:
        raw = row.get("raw_json")
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except (TypeError, ValueError):
                raw = {"raw_json": raw}
        fields = dict(raw) if isinstance(raw, dict) else ({"raw_json": raw} if raw is not None else {})
        for key, value in row.items():
            if key != "raw_json" and key not in fields:
                fields[key] = value
        return fields

    def _selection_changed(self, *_args: Any) -> None:
        selection = self.table.selectionModel().selectedRows()
        if not selection:
            self._clear_inspector()
            return
        row = self.table_model.rows[selection[0].row()]
        frequency = row.get("frequency_mhz")
        licensee = row.get("licensee") or "Unknown licensee"
        title = f"{licensee} — {frequency} MHz" if frequency is not None else str(licensee)
        number = row.get("licence_number")
        if number:
            title += f" ({number})"
        mode = row.get("mode")
        if mode:
            title += f" — {mode}"
        self.inspector_title.setText(title)
        self.copy_frequency_button.setEnabled(frequency is not None)
        latitude, longitude = row.get("latitude"), row.get("longitude")
        if latitude is not None and longitude is not None:
            coordinates = f"{latitude},{longitude}"
            escaped = html.escape(coordinates, quote=True)
            self.inspector_link.setHtml(
                f'<a href="https://www.google.com/maps/search/?api=1&amp;query={escaped}">'
                f"Open coordinates in map ({html.escape(coordinates)})</a>"
            )
        else:
            self.inspector_link.clear()
        self.inspector_text.setPlainText(
            json.dumps(self._all_fields(row), ensure_ascii=False, indent=2, default=str)
        )

    def _clear_inspector(self) -> None:
        self.inspector_title.setText("Select a licence to inspect its fields.")
        self.copy_frequency_button.setEnabled(False)
        self.inspector_link.clear()
        self.inspector_text.clear()

    def copy_selected_frequency(self) -> None:
        selection = self.table.selectionModel().selectedRows()
        if not selection:
            return
        frequency = self.table_model.rows[selection[0].row()].get("frequency_mhz")
        if frequency is not None:
            QApplication.clipboard().setText(str(frequency))
            self.statusBar().showMessage(f"Copied frequency {frequency} MHz", 4000)

    def _selected_home(self) -> str:
        return self.home_directory if os.path.isdir(self.home_directory) else os.path.expanduser("~")

    def choose_home(self) -> None:
        directory = QFileDialog.getExistingDirectory(
            self, "Choose default file-dialog folder", self._selected_home()
        )
        if directory:
            self.home_directory = directory
            self.settings.setValue("home", directory)
            self.statusBar().showMessage(f"Default folder: {directory}", 5000)

    def import_csv(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Import WTR CSV",
            self._selected_home(),
            "CSV files (*.csv);;All files (*)",
        )
        if not path:
            return

        def import_data(progress: Callable[[int, int], None], cancelled: Callable[[], bool]) -> int:
            backend = _backend()
            backend.initialize_database(self.db_path)
            return backend.import_csv(path, self.db_path, progress=progress, cancelled=cancelled)

        def imported(count: int) -> None:
            QMessageBox.information(self, "Import complete", f"Imported {count:,} licence records.")
            self._run_task(self._load_database, self._database_loaded, label="Updating database status…")

        self._run_task(import_data, imported, progress=True, label="Importing CSV and building indexes…")

    def export_scanner_csv(self) -> None:
        answer = QMessageBox.warning(
            self,
            "Scanner compatibility defaults",
            "This creates a CHIRP-compatible, receive-only CSV (Duplex=off). Mode defaults "
            "to FM rather than being inferred from licence emissions; TStep defaults to "
            "12.5 kHz and inactive tones use defaults. Verify and correct the mode, step, "
            "tones, and all other settings before importing or using the file. "
            "Non-frequency records are skipped; the completion count is the number of "
            "exported rows.\n\nContinue?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Export scanner CSV", os.path.join(self._selected_home(), "scanner-export.csv"),
            "CSV files (*.csv);;All files (*)",
        )
        if not path:
            return
        try:
            filters = self._build_filters()
        except ValueError as exc:
            QMessageBox.warning(self, "Check search criteria", str(exc))
            return

        def export(progress: Callable[[int, int], None], cancelled: Callable[[], bool]) -> int:
            return _backend().export_scanner_csv(
                self.db_path, filters, path, progress=progress, cancelled=cancelled
            )

        self._run_task(
            export,
            lambda count: QMessageBox.information(
                self, "Export complete", f"Exported {count:,} licences to:\n{path}"
            ),
            progress=True,
            label="Exporting scanner CSV…",
        )

    def generate_map(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Generate licence map", os.path.join(self._selected_home(), "wtr-map.html"),
            "HTML files (*.html *.htm);;All files (*)",
        )
        if not path:
            return
        try:
            filters = self._build_filters()
        except ValueError as exc:
            QMessageBox.warning(self, "Check search criteria", str(exc))
            return
        if not Path(path).suffix:
            path += ".html"

        def make_map(progress: Callable[[int, int], None], cancelled: Callable[[], bool]) -> int:
            return _backend().generate_map(
                self.db_path, filters, path, progress=progress, cancelled=cancelled
            )

        def map_ready(count: int) -> None:
            answer = QMessageBox.question(
                self,
                "Map ready",
                f"Generated {count:,} map markers (unmapped records are skipped).\n\n"
                "Open the generated map in your browser?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if answer == QMessageBox.StandardButton.Yes:
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(path).resolve())))

        self._run_task(make_map, map_ready, progress=True, label="Generating map…")

    def show_scanner_notes(self) -> None:
        QMessageBox.information(
            self,
            "Scanner CSV assumptions and counts",
            "Scanner export defaults:\n"
            "• CHIRP-compatible, receive-only entries with Duplex=off.\n"
            "• Mode defaults to FM; it is not inferred from licence emission.\n"
            "• TStep defaults to 12.5 kHz; inactive tones use scanner defaults.\n\n"
            "Always verify and correct the mode, step, tones, and every other setting "
            "before importing or using the CSV. Non-frequency records are skipped in "
            "scanner export. The export completion count is the number of rows written. "
            "Map completion counts are actual markers; unmapped records are skipped."
        )


def main() -> int:
    app = QApplication([])
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(ORGANIZATION)
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
