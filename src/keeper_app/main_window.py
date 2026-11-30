from __future__ import annotations

import csv
import html
import json
import math
import sqlite3
from copy import deepcopy
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from PySide6.QtCore import (
    QByteArray,
    QPointF,
    QObject,
    QRectF,
    QSettings,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QCloseEvent,
    QIcon,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QFrame,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QProgressBar,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from keeper_engine import (
    CancellationToken,
    CatalogEntry,
    EngineEvent,
    timeline_stages,
    timeline_title,
)
from keeper_engine.errors import InvalidIdentifierError

from .build_info import APP_VERSION, PRODUCTION_DATE_DISPLAY
from .automatic_recreation import (
    AutomaticRecreationDecision,
    automatic_maintenance_window,
    automatic_recreation_decision,
)
from .config import AutomaticRecreationCandidate, DEFAULT_TEMPORARY_DATABASE
from .dialogs import (
    AutomaticRecreationCandidateDialog,
    AutomaticRecreationPolicyDialog,
    OwnerDialog,
    PurgeDialog,
    RecreateDialog,
    RiskWindowDialog,
    SettingsDialog,
    StatsDialog,
    reminder_rule_display,
    reminder_rule_status,
)
from .error_messages import (
    FailureKind,
    catalog_failure_message,
    classify_impala_failure,
    operation_failure_message,
    technical_summary,
)
from .impala import discover_impala_dsns
from .reminders import ReminderEvaluator, classify_entry
from .queueing import QueueItem
from .runtime import BatchProgress, BatchResult, KeeperRuntime
from .scheduling import (
    catalog_refresh_due,
    catalog_slot_completion_at,
    format_bogota_timestamp,
    format_measurement_date,
    format_timezone_timestamp,
    timezone_datetime,
    timezone_for_name,
)
from .splash import create_keeper_app_icon, render_keeper_brand
from .theme import APP_STYLE, KeeperComboBox
from .windows_startup import configure_windows_startup
from .workers import FunctionWorker


def _navigation_icon(kind: str, size: int = 22) -> QIcon:
    """Draw crisp, font-independent navigation symbols for the sidebar."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor("#71E5F7"), 1.8)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    if kind == "tables":
        painter.drawRoundedRect(QRectF(3.0, 3.5, 16.0, 15.0), 2.5, 2.5)
        painter.drawLine(QPointF(3.5, 8.5), QPointF(18.5, 8.5))
        painter.drawLine(QPointF(8.3, 4.0), QPointF(8.3, 18.0))
    elif kind == "queue":
        for row, width in enumerate((11.0, 14.0, 9.0)):
            y = 5.0 + row * 5.8
            painter.drawRoundedRect(QRectF(3.0, y - 1.5, 3.0, 3.0), 0.8, 0.8)
            painter.drawLine(QPointF(8.5, y), QPointF(8.5 + width, y))
    elif kind == "history":
        painter.drawEllipse(QRectF(3.0, 3.0, 16.0, 16.0))
        painter.drawLine(QPointF(11.0, 6.7), QPointF(11.0, 11.0))
        painter.drawLine(QPointF(11.0, 11.0), QPointF(14.6, 13.0))
    elif kind == "watch":
        path = QPainterPath(QPointF(2.5, 11.0))
        path.cubicTo(6.0, 5.2, 16.0, 5.2, 19.5, 11.0)
        path.cubicTo(16.0, 16.8, 6.0, 16.8, 2.5, 11.0)
        painter.drawPath(path)
        painter.drawEllipse(QRectF(8.2, 8.2, 5.6, 5.6))
    elif kind == "automation":
        star = QPainterPath()
        for index in range(10):
            angle = math.radians(-90.0 + index * 36.0)
            radius = 8.0 if index % 2 == 0 else 3.5
            point = QPointF(
                11.0 + math.cos(angle) * radius,
                11.0 + math.sin(angle) * radius,
            )
            if index == 0:
                star.moveTo(point)
            else:
                star.lineTo(point)
        star.closeSubpath()
        painter.drawPath(star)
        painter.drawEllipse(QRectF(9.2, 9.2, 3.6, 3.6))
    elif kind == "alerts":
        bell = QPainterPath(QPointF(6.2, 15.5))
        bell.lineTo(7.3, 13.6)
        bell.lineTo(7.3, 9.2)
        bell.cubicTo(7.3, 4.6, 14.7, 4.6, 14.7, 9.2)
        bell.lineTo(14.7, 13.6)
        bell.lineTo(15.8, 15.5)
        bell.closeSubpath()
        painter.drawPath(bell)
        painter.drawLine(QPointF(9.4, 18.0), QPointF(12.6, 18.0))
        painter.drawLine(QPointF(11.0, 3.2), QPointF(11.0, 4.5))
    elif kind == "settings":
        painter.drawEllipse(QRectF(6.0, 6.0, 10.0, 10.0))
        painter.drawEllipse(QRectF(9.0, 9.0, 4.0, 4.0))
        for start, end in (
            ((11.0, 2.5), (11.0, 5.0)),
            ((11.0, 17.0), (11.0, 19.5)),
            ((2.5, 11.0), (5.0, 11.0)),
            ((17.0, 11.0), (19.5, 11.0)),
        ):
            painter.drawLine(QPointF(*start), QPointF(*end))
    elif kind in {"collapse", "expand"}:
        direction = -1.0 if kind == "collapse" else 1.0
        center = 11.0
        for offset in (-2.3, 2.3):
            x = center + offset
            painter.drawLine(
                QPointF(x - 3.0 * direction, 6.0), QPointF(x + 1.0 * direction, 11.0)
            )
            painter.drawLine(
                QPointF(x + 1.0 * direction, 11.0), QPointF(x - 3.0 * direction, 16.0)
            )

    painter.end()
    return QIcon(pixmap)


def _operation_icon(kind: str, color: str = "#173242", size: int = 20) -> QIcon:
    """Draw consistent, legible action icons without relying on font glyphs."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(color), 1.8)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    if kind == "sync":
        painter.drawArc(QRectF(3.0, 3.0, 14.0, 14.0), 30 * 16, 145 * 16)
        painter.drawArc(QRectF(3.0, 3.0, 14.0, 14.0), 210 * 16, 145 * 16)
        painter.drawLine(QPointF(15.6, 3.8), QPointF(17.5, 7.0))
        painter.drawLine(QPointF(15.6, 3.8), QPointF(12.1, 4.2))
        painter.drawLine(QPointF(4.4, 16.2), QPointF(2.5, 13.0))
        painter.drawLine(QPointF(4.4, 16.2), QPointF(7.9, 15.8))
    elif kind == "stats":
        painter.drawLine(QPointF(3.0, 17.0), QPointF(17.0, 17.0))
        painter.drawRoundedRect(QRectF(4.0, 10.0, 2.8, 6.5), 0.7, 0.7)
        painter.drawRoundedRect(QRectF(8.6, 6.5, 2.8, 10.0), 0.7, 0.7)
        painter.drawRoundedRect(QRectF(13.2, 3.0, 2.8, 13.5), 0.7, 0.7)
    elif kind == "recreate":
        painter.drawArc(QRectF(3.0, 3.0, 14.0, 14.0), 35 * 16, 285 * 16)
        painter.drawLine(QPointF(15.7, 3.8), QPointF(17.7, 7.0))
        painter.drawLine(QPointF(15.7, 3.8), QPointF(12.2, 4.1))
    elif kind == "purge":
        painter.drawLine(QPointF(5.0, 6.0), QPointF(15.0, 6.0))
        painter.drawLine(QPointF(8.0, 3.8), QPointF(12.0, 3.8))
        painter.drawRoundedRect(QRectF(6.0, 7.0, 8.0, 10.0), 1.2, 1.2)
        painter.drawLine(QPointF(9.0, 9.2), QPointF(9.0, 14.8))
        painter.drawLine(QPointF(11.0, 9.2), QPointF(11.0, 14.8))
    elif kind == "owner":
        painter.drawEllipse(QRectF(7.0, 2.8, 6.0, 6.0))
        painter.drawArc(QRectF(4.0, 9.0, 12.0, 9.0), 0, 180 * 16)
        painter.drawLine(QPointF(14.0, 13.0), QPointF(18.0, 13.0))
        painter.drawLine(QPointF(16.0, 11.0), QPointF(18.0, 13.0))
        painter.drawLine(QPointF(16.0, 15.0), QPointF(18.0, 13.0))

    painter.end()
    return QIcon(pixmap)


def _automatic_star_icon(active: bool, size: int = 24) -> QIcon:
    """Draw a stable gold/outline star without depending on emoji fonts."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    center = size / 2.0
    outer_radius = size * 0.39
    inner_radius = size * 0.18
    path = QPainterPath()
    for index in range(10):
        angle = math.radians(-90.0 + index * 36.0)
        radius = outer_radius if index % 2 == 0 else inner_radius
        point = QPointF(
            center + math.cos(angle) * radius,
            center + math.sin(angle) * radius,
        )
        if index == 0:
            path.moveTo(point)
        else:
            path.lineTo(point)
    path.closeSubpath()
    painter.setPen(QPen(QColor("#B57900" if active else "#84949C"), 1.6))
    painter.setBrush(
        QColor("#F3B61F") if active else Qt.BrushStyle.NoBrush
    )
    painter.drawPath(path)
    painter.end()
    return QIcon(pixmap)


_SORT_ROLE = int(Qt.ItemDataRole.UserRole) + 1
_TABLE_NAME_ROLE = int(Qt.ItemDataRole.UserRole) + 2
_AUTOMATION_TARGET_ROLE = int(Qt.ItemDataRole.UserRole) + 3
_AUTOMATION_DSN_ROLE = int(Qt.ItemDataRole.UserRole) + 4


class SortableTableItem(QTableWidgetItem):
    """Table item with a typed sort key instead of display-text sorting."""

    def __init__(self, text: object = "", sort_value: object = None) -> None:
        super().__init__(str(text))
        key = str(text).casefold() if sort_value is None else sort_value
        self.setData(_SORT_ROLE, key)

    def __lt__(self, other: QTableWidgetItem) -> bool:
        left = self.data(_SORT_ROLE)
        right = other.data(_SORT_ROLE)
        try:
            return left < right
        except TypeError:
            return str(left).casefold() < str(right).casefold()


class EventBridge(QObject):
    engine_event = Signal(object)
    batch_progress = Signal(object)
    timeline_progress = Signal(str, int, str)


class AgeGauge(QWidget):
    """Compact operational scale: healthy, planning, action and critical."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._age = 0
        self._risk_start = 14
        self._risk_end = 15
        self.setMinimumHeight(46)
        self.setMaximumHeight(50)

    def set_age(self, age: int) -> None:
        self._age = max(0, age)
        self.update()

    def set_window(self, start_day: int, end_day: int) -> None:
        self._risk_start = max(1, start_day)
        self._risk_end = max(self._risk_start, end_day)
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        left = 9.0
        right = max(left + 20.0, float(self.width()) - 9.0)
        width = right - left
        top = 18.0
        height = 7.0
        maximum = float(max(18, self._risk_end + 3))
        planning_start = min(10, self._risk_start)
        segments = (
            (0.0, float(planning_start), "#35C99A"),
            (float(planning_start), float(self._risk_start), "#FFBE55"),
            (float(self._risk_start), float(self._risk_end + 1), "#FF6B6B"),
            (float(self._risk_end + 1), maximum, "#A78BFA"),
        )
        for start, end, color in segments:
            if end <= start:
                continue
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(color))
            rect = QRectF(
                left + width * start / maximum,
                top,
                width * (end - start) / maximum - 1.0,
                height,
            )
            painter.drawRoundedRect(rect, 3.5, 3.5)
        position = left + width * min(float(self._age), maximum) / maximum
        painter.setPen(QPen(QColor("#FFFFFF"), 2.0))
        painter.setBrush(QColor("#101C2C"))
        painter.drawEllipse(QRectF(position - 5.5, top - 2.0, 11.0, 11.0))
        painter.setPen(QColor("#7D8999"))
        painter.drawText(QRectF(left, 31, 25, 16), "0")
        if self._risk_start > 10:
            painter.drawText(QRectF(left + width * 10 / maximum - 8, 31, 28, 16), "10")
        painter.drawText(
            QRectF(left + width * self._risk_start / maximum - 8, 31, 28, 16),
            str(self._risk_start),
        )
        painter.drawText(
            QRectF(right - 29, 31, 34, 16), "{}+".format(self._risk_end + 1)
        )


class ExecutionTimeline(QWidget):
    """Compact operation-aware map designed for the live terminal."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._operation = ""
        self._stages: tuple[str, ...] = ()
        self._current = 0
        self._state = "idle"
        self.setMinimumHeight(52)
        self.setMaximumHeight(56)
        self._refresh_tooltip()

    @property
    def operation(self) -> str:
        return self._operation

    @property
    def current(self) -> int:
        return self._current

    def set_operation(self, operation: str) -> None:
        candidate = str(operation or "").strip()
        stages = timeline_stages(candidate)
        if candidate == self._operation and stages == self._stages:
            return
        self._operation = candidate
        self._stages = stages
        self._current = 0
        self._state = "pending" if stages else "idle"
        self._refresh_tooltip()
        self.update()

    def set_progress(
        self,
        current: int,
        state: str = "running",
        *,
        operation: Optional[str] = None,
    ) -> None:
        if operation is not None:
            self.set_operation(operation)
        self._current = max(0, min(len(self._stages), int(current)))
        self._state = state
        self._refresh_tooltip()
        self.update()

    def reset(self) -> None:
        self._operation = ""
        self._stages = ()
        self._current = 0
        self._state = "idle"
        self._refresh_tooltip()
        self.update()

    def mark_failed(self) -> None:
        if self._stages:
            self._state = "failed"
            self._current = max(1, self._current)
            self._refresh_tooltip()
            self.update()

    def _refresh_tooltip(self) -> None:
        if not self._stages:
            self.setToolTip("Keeper listo; no hay una ejecución activa.")
            return
        self.setToolTip(
            "{} · etapa {} de {} · {}".format(
                timeline_title(self._operation),
                self._current,
                len(self._stages),
                self._state,
            )
        )

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self._stages:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#27C9A0"))
            center_x = float(self.width()) / 2.0 - 92.0
            painter.drawEllipse(QRectF(center_x, 21.0, 7.0, 7.0))
            idle_font = painter.font()
            idle_font.setPointSizeF(8.0)
            idle_font.setBold(True)
            painter.setFont(idle_font)
            painter.setPen(QColor("#8FA4B6"))
            painter.drawText(
                QRectF(center_x + 13.0, 14.0, 190.0, 22.0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                "KEEPER LISTO · SIN EJECUCIÓN",
            )
            return

        count = len(self._stages)
        title_width = min(205.0, max(150.0, float(self.width()) * 0.18))
        title_font = painter.font()
        title_font.setPointSizeF(7.0)
        title_font.setBold(True)
        painter.setFont(title_font)
        painter.setPen(QColor("#42DCF2" if self._state != "failed" else "#FF8C91"))
        painter.drawText(
            QRectF(14.0, 6.0, title_width - 18.0, 15.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            timeline_title(self._operation).upper(),
        )
        painter.setPen(QColor("#73889B"))
        painter.drawText(
            QRectF(14.0, 23.0, title_width - 18.0, 15.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            "{} / {} · {}".format(
                self._current,
                count,
                "FALLÓ" if self._state == "failed" else "EN ESPERA"
                if self._state == "pending"
                else "COMPLETO" if self._state == "complete" else "EN CURSO",
            ),
        )

        left = title_width + 14.0
        available_width = max(140.0, float(self.width()) - left - 12.0)
        y = 20.0
        # Each stage owns one complete horizontal cell. Unlike positioning the
        # first and last nodes on the widget edges, this keeps both labels
        # inside the paint area even on compact corporate laptop screens.
        step_width = available_width / float(max(1, count))
        points = [left + (index + 0.5) * step_width for index in range(count)]

        for index in range(count - 1):
            color = "#27C9A0" if index + 1 < self._current else "#294156"
            if self._state == "failed" and index + 1 >= self._current:
                color = "#56303A"
            painter.setPen(QPen(QColor(color), 3.0))
            painter.drawLine(
                int(points[index] + 8),
                int(y),
                int(points[index + 1] - 8),
                int(y),
            )

        number_font = painter.font()
        number_font.setPointSizeF(7.0)
        number_font.setBold(True)
        label_font = painter.font()
        label_font.setPointSizeF(7.0)
        for index, label in enumerate(self._stages, start=1):
            x = points[index - 1]
            completed = index < self._current or (
                self._state == "complete" and index <= self._current
            )
            active = index == self._current and self._state in {"running", "failed"}
            fill = "#27C9A0" if completed else "#20364A"
            outline = "#42DCF2" if active else "#385269"
            if active and self._state == "failed":
                fill, outline = "#C84D57", "#FF8C91"
            elif active:
                fill = "#123F52"
            painter.setBrush(QColor(fill))
            painter.setPen(QPen(QColor(outline), 2.0 if active else 1.0))
            painter.drawEllipse(QRectF(x - 8.0, y - 8.0, 16.0, 16.0))
            painter.setFont(number_font)
            painter.setPen(QColor("#F5FBFD" if completed or active else "#8193A4"))
            painter.drawText(
                QRectF(x - 8.0, y - 8.0, 16.0, 16.0),
                Qt.AlignmentFlag.AlignCenter,
                str(index),
            )
            painter.setFont(label_font)
            painter.setPen(QColor("#B8C7D0" if completed or active else "#607489"))
            visible_label = painter.fontMetrics().elidedText(
                label,
                Qt.TextElideMode.ElideRight,
                max(16, int(step_width - 6.0)),
            )
            painter.drawText(
                QRectF(x - step_width / 2.0, 32.0, step_width, 17.0),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                visible_label,
            )


class MainWindow(QMainWindow):
    OTHER_USER = "__keeper_other_user__"
    AUTOMATIC_COLUMN = 9
    TABLE_COLUMNS = (
        "",
        "Tabla",
        "Dueño",
        "Edad",
        "Tamaño",
        "Part.",
        "Stats",
        "Riesgo",
        "Estado",
        "Auto",
    )

    def __init__(
        self,
        runtime: KeeperRuntime,
        *,
        defer_startup: bool = False,
    ) -> None:
        super().__init__()
        self.runtime = runtime
        self.thread_pool = QThreadPool.globalInstance()
        self.bridge = EventBridge()
        self.bridge.engine_event.connect(self._append_engine_event)
        self.bridge.batch_progress.connect(self._batch_progressed)
        self.bridge.timeline_progress.connect(self._timeline_progressed)
        self._workers = set()
        self._busy = False
        self._active_operation: Optional[str] = None
        self._busy_started_at: Optional[datetime] = None
        self._force_exit = False
        self._tray_notice_shown = False
        self._last_sync_attempt_at: Optional[datetime] = None
        self._last_recovery_attempt_at: Optional[datetime] = None
        self._last_cleanup_attempt_at: Optional[datetime] = None
        self._entries_by_name: Dict[str, CatalogEntry] = {}
        self._catalog_filter = ""
        self._catalog_selection_scope = ("", "")
        self._marked_table_names: set[str] = set()
        self._nav_buttons: List[QPushButton] = []
        self._sidebar_collapsed = False
        self._sidebar_expanded_widgets: List[QWidget] = []
        self.operation_queue = self.runtime.operation_queue
        self._progress_batch_id = ""
        self._queue_workers: Dict[str, FunctionWorker] = {}
        self._queue_cancellations: Dict[str, CancellationToken] = {}
        self._terminal_records: List[Dict[str, Any]] = []
        self._terminal_job_focus = ""
        self._active_reminder_rule_ids: List[str] = []
        self._active_reminder_tables: List[str] = []
        self._active_reminder_owner = ""
        self._watch_table_names: List[str] = []
        self._active_owner = self.runtime.pc_username
        self._sync_owner = self._active_owner
        self._sync_dsn = self.runtime.settings.impala.dsn.strip()
        self._sync_is_manual = False
        self._sync_notify_failure = True
        self._sync_updates_active_view = True
        self._automatic_sync_attempts: Dict[tuple[str, str], datetime] = {}
        self._catalog_sync_in_progress = False
        self._terminal_expanded = False
        self._terminal_splitter_sizes: List[int] = []
        self._terminal_visible_sizes: List[int] = [610, 260]
        self._terminal_was_visible_before_expand = True
        self._terminal_previous_window_state = Qt.WindowState.WindowNoState
        self._recovery_table_keys: set[tuple[str, str]] = set()
        self._history_detail_job_id = ""
        self._startup_completed = False
        self._terminal_history_loaded = False
        self._scheduler_started = False
        self._dsn_discovery_worker: Optional[FunctionWorker] = None

        self.setWindowTitle("Keeper · Gobierno de tablas Impala")
        self.resize(1440, 900)
        self.setMinimumSize(1080, 700)
        application = QApplication.instance()
        if application is None or application.styleSheet() != APP_STYLE:
            self.setStyleSheet(APP_STYLE)
        application_icon = (
            application.windowIcon() if application is not None else QIcon()
        )
        self.setWindowIcon(
            application_icon if not application_icon.isNull() else create_keeper_app_icon()
        )
        self._build_ui()
        self._workspace_settings = QSettings(
            str(self.runtime.database_path.parent / "workspace.ini"),
            QSettings.Format.IniFormat,
        )
        self._restore_workspace_preferences()
        if application is not None:
            application.aboutToQuit.connect(self._save_workspace_preferences)
        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(1_000)
        self._elapsed_timer.timeout.connect(self._update_elapsed_display)
        self._elapsed_timer.start()
        self._queue_lease_timer = QTimer(self)
        self._queue_lease_timer.setInterval(60_000)
        self._queue_lease_timer.timeout.connect(
            self.operation_queue.renew_owned_leases
        )
        self._queue_lease_timer.start()
        self._queue_observer_timer = QTimer(self)
        self._queue_observer_timer.setInterval(3_000)
        self._queue_observer_timer.timeout.connect(self._observe_durable_queue)
        self._queue_observer_timer.start()
        self._build_tray()
        self._populate_dsns()
        if (
            self.runtime.dsn_discovery_complete
            and not self.runtime.settings.impala_ready
            and len(self.runtime.impala_dsns) > 1
        ):
            self._append_terminal(
                "WARNING",
                "ODBC",
                "Se detectaron varios DSN de Impala. Seleccione explícitamente uno "
                "en la barra lateral para continuar.",
            )
            self.statusBar().showMessage(
                "Seleccione el DSN de Impala que desea utilizar", 10_000
            )
        if not defer_startup:
            self.complete_startup()

    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("AppRoot")
        self.setCentralWidget(root)
        root_layout = QHBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        self.sidebar = self._build_sidebar()
        root_layout.addWidget(self.sidebar)

        self.pages = QStackedWidget()
        self.pages.setObjectName("Page")
        self.pages.addWidget(self._build_tables_page())
        self.pages.addWidget(self._build_queue_page())
        self.pages.addWidget(self._build_activity_page())
        self.pages.addWidget(self._build_watch_page())
        self.pages.addWidget(self._build_alerts_page())
        self.pages.addWidget(self._build_automation_page())

        self.main_splitter = QSplitter(Qt.Orientation.Vertical)
        self.main_splitter.setObjectName("MainSplitter")
        self.main_splitter.setHandleWidth(7)
        self.main_splitter.setChildrenCollapsible(True)
        self.main_splitter.addWidget(self.pages)
        self.terminal_frame = self._build_terminal()
        self.terminal_frame.setMinimumHeight(0)
        self.main_splitter.addWidget(self.terminal_frame)
        self.main_splitter.setCollapsible(0, False)
        self.main_splitter.setCollapsible(1, True)
        self.main_splitter.setStretchFactor(0, 4)
        self.main_splitter.setStretchFactor(1, 3)
        self.main_splitter.setSizes(self._terminal_visible_sizes)
        self.main_splitter.splitterMoved.connect(self._terminal_splitter_moved)
        root_layout.addWidget(self.main_splitter, 1)

        terminal_toggle = QAction("Alternar terminal en pantalla completa", self)
        terminal_toggle.setShortcut("F11")
        terminal_toggle.triggered.connect(self._toggle_terminal_fullscreen)
        self.addAction(terminal_toggle)
        terminal_restore = QAction("Restaurar espacio de trabajo", self)
        terminal_restore.setShortcut("Esc")
        terminal_restore.triggered.connect(self._restore_terminal_workspace)
        self.addAction(terminal_restore)
        terminal_visibility = QAction("Mostrar u ocultar consola", self)
        terminal_visibility.setShortcut("Ctrl+J")
        terminal_visibility.triggered.connect(self._toggle_terminal_visibility)
        self.addAction(terminal_visibility)
        sidebar_toggle = QAction("Contraer o expandir navegación", self)
        sidebar_toggle.setShortcut("Ctrl+B")
        sidebar_toggle.triggered.connect(self._toggle_sidebar)
        self.addAction(sidebar_toggle)
        self._build_execution_footer()
        self.statusBar().showMessage("Keeper listo")

    def _build_sidebar(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("Sidebar")
        panel.setFixedWidth(208)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 12, 12, 9)
        layout.setSpacing(4)
        self._sidebar_layout = layout
        brand_row = QHBoxLayout()
        brand_row.setSpacing(5)
        self.sidebar_brand_mark = QLabel()
        self.sidebar_brand_mark.setObjectName("BrandMark")
        self.sidebar_brand_mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.sidebar_brand_mark.setFixedSize(38, 38)
        self.sidebar_brand_mark.setPixmap(QPixmap.fromImage(render_keeper_brand(128)))
        self.sidebar_brand_mark.setScaledContents(True)
        brand_text_host = QWidget()
        brand_text = QVBoxLayout(brand_text_host)
        brand_text.setContentsMargins(0, 0, 0, 0)
        brand_text.setSpacing(0)
        brand = QLabel("Keeper")
        brand.setObjectName("Brand")
        sub = QLabel("GOBIERNO DE TABLAS")
        sub.setObjectName("BrandSub")
        brand_text.addWidget(brand)
        brand_text.addWidget(sub)
        brand_row.addWidget(self.sidebar_brand_mark)
        brand_row.addWidget(brand_text_host, 1)
        self.sidebar_toggle = QPushButton()
        self.sidebar_toggle.setObjectName("SidebarToggle")
        self.sidebar_toggle.setIcon(_navigation_icon("collapse", 18))
        self.sidebar_toggle.setIconSize(QSize(18, 18))
        self.sidebar_toggle.setFixedSize(25, 28)
        self.sidebar_toggle.setToolTip("Contraer navegación (Ctrl+B)")
        self.sidebar_toggle.clicked.connect(self._toggle_sidebar)
        brand_row.addWidget(self.sidebar_toggle)
        layout.addLayout(brand_row)
        layout.addSpacing(9)
        self._sidebar_expanded_widgets.append(brand_text_host)

        # Keep the settings button outside the scrolling navigation and status.
        scroll = QScrollArea()
        scroll.setObjectName("SidebarScroll")
        scroll.viewport().setObjectName("SidebarViewport")
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        content.setObjectName("SidebarContent")
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(4)

        section = QLabel("NAVEGACIÓN")
        section.setObjectName("SideSection")
        content_layout.addWidget(section)
        self._sidebar_expanded_widgets.append(section)
        self._add_nav(content_layout, "Tablas", 0, "tables")
        self._add_nav(content_layout, "Automatización", 5, "automation")
        self._add_nav(content_layout, "Cola", 1, "queue")
        self._add_nav(content_layout, "Historial", 2, "history")
        self._add_nav(content_layout, "Vigilancia", 3, "watch")
        self._add_nav(content_layout, "Recordatorios", 4, "alerts")

        content_layout.addSpacing(6)
        context = QLabel("CONTEXTO IMPALA")
        context.setObjectName("SideSection")
        content_layout.addWidget(context)
        self._sidebar_expanded_widgets.append(context)
        owner_label = QLabel("USUARIO")
        owner_label.setObjectName("SideControlLabel")
        content_layout.addWidget(owner_label)
        self._sidebar_expanded_widgets.append(owner_label)
        self.owner_combo = KeeperComboBox()
        self.owner_combo.setObjectName("SideContextCombo")
        self.owner_combo.setEditable(False)
        self.owner_combo.setToolTip(
            "Usuario consultado. La última opción permite cargar y conservar "
            "un snapshot independiente para otro usuario."
        )
        self.owner_combo.view().setMinimumWidth(245)
        self.owner_combo.activated.connect(self._owner_selected)
        content_layout.addWidget(self.owner_combo)
        self._sidebar_expanded_widgets.append(self.owner_combo)

        dsn_label = QLabel("DSN ODBC")
        dsn_label.setObjectName("SideControlLabel")
        content_layout.addWidget(dsn_label)
        self._sidebar_expanded_widgets.append(dsn_label)
        self.dsn_combo = KeeperComboBox()
        self.dsn_combo.setObjectName("SideContextCombo")
        self.dsn_combo.setToolTip(
            "DSN de Impala activo. Solo puede cambiarse cuando no hay trabajos "
            "activos ni pendientes."
        )
        self.dsn_combo.view().setMinimumWidth(245)
        self.dsn_combo.activated.connect(self._dsn_selected)
        content_layout.addWidget(self.dsn_combo)
        self._sidebar_expanded_widgets.append(self.dsn_combo)

        temporary_database_label = QLabel("ZONA TEMPORAL")
        temporary_database_label.setObjectName("SideControlLabel")
        content_layout.addWidget(temporary_database_label)
        self._sidebar_expanded_widgets.append(temporary_database_label)
        self.temporary_database_input = QLineEdit(
            self.runtime.settings.impala.temporary_database.strip()
            or DEFAULT_TEMPORARY_DATABASE
        )
        self.temporary_database_input.setObjectName("SideContextCombo")
        self.temporary_database_input.setPlaceholderText(
            DEFAULT_TEMPORARY_DATABASE
        )
        self.temporary_database_input.setClearButtonEnabled(True)
        self.temporary_database_input.setToolTip(
            "Zona de Impala para las tablas temporales de recreación. La tabla "
            "final conserva su zona original. Si deja el campo vacío se usará proceso."
        )
        self.temporary_database_input.editingFinished.connect(
            self._temporary_database_edited
        )
        content_layout.addWidget(self.temporary_database_input)
        self._sidebar_expanded_widgets.append(self.temporary_database_input)

        self.refresh_button = QPushButton("Sincronizar")
        self.refresh_button.setProperty("sidePrimary", True)
        self.refresh_button.setIcon(_operation_icon("sync", "#07131F", 21))
        self.refresh_button.setIconSize(QSize(19, 19))
        self.refresh_button.setToolTip(
            "Sincronizar ahora el catálogo de Impala para el usuario seleccionado"
        )
        self.refresh_button.clicked.connect(
            lambda checked=False: self.refresh_catalog(manual=True)
        )
        content_layout.addSpacing(4)
        content_layout.addWidget(self.refresh_button)
        content_layout.addStretch(1)

        self.sidebar_status = QFrame()
        self.sidebar_status.setObjectName("SideStatus")
        # The timestamp and catalog state can legitimately occupy four lines.
        # Keep enough vertical room so neither the date nor the final line is
        # clipped by the card's internal margins.
        self.sidebar_status.setMinimumHeight(110)
        status_layout = QVBoxLayout(self.sidebar_status)
        status_layout.setContentsMargins(12, 10, 12, 11)
        status_layout.setSpacing(3)
        sync_label = QLabel("CONEXIÓN IMPALA")
        sync_label.setObjectName("SideSection")
        status_layout.addWidget(sync_label)
        self.mode_label = QLabel()
        self.mode_label.setObjectName("ModeLabel")
        self.mode_label.setWordWrap(True)
        status_layout.addWidget(self.mode_label)
        self.last_refresh_label = QLabel("Sin actualización")
        self.last_refresh_label.setStyleSheet("color:#8F9DB2; font-size:11px;")
        self.last_refresh_label.setWordWrap(True)
        self.last_refresh_label.setMinimumHeight(48)
        self.last_refresh_label.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
        )
        status_layout.addWidget(self.last_refresh_label)
        content_layout.addWidget(self.sidebar_status)
        self._sidebar_expanded_widgets.append(self.sidebar_status)

        scroll.setWidget(content)
        layout.addWidget(scroll, 1)
        layout.addSpacing(4)
        self.settings_button = QPushButton("Configuración")
        self.settings_button.setProperty("nav", True)
        self.settings_button.setProperty("expandedText", "Configuración")
        self.settings_button.setIcon(_navigation_icon("settings"))
        self.settings_button.setIconSize(QSize(21, 21))
        self.settings_button.setToolTip("Configuración")
        self.settings_button.clicked.connect(self.open_settings)
        layout.addWidget(self.settings_button)
        self.sidebar_version = QLabel(
            "KEEPER {}\nPROD. {}".format(APP_VERSION, PRODUCTION_DATE_DISPLAY)
        )
        self.sidebar_version.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.sidebar_version.setObjectName("SideVersion")
        self.sidebar_version.setWordWrap(True)
        self.sidebar_version.setMinimumHeight(30)
        layout.addWidget(self.sidebar_version)
        self._sidebar_expanded_widgets.append(self.sidebar_version)
        return panel

    def _restore_workspace_preferences(self) -> None:
        settings = self._workspace_settings
        geometry = settings.value("window/geometry")
        if not isinstance(geometry, QByteArray) or not self.restoreGeometry(geometry):
            self.setWindowState(Qt.WindowState.WindowMaximized)
        self._set_sidebar_collapsed(settings.value("sidebar/collapsed", False, type=bool))
        header = settings.value("history/header")
        if isinstance(header, QByteArray):
            self.history_table.horizontalHeader().restoreState(header)
        top = settings.value("terminal/workspaceHeight", 610, type=int)
        bottom = settings.value("terminal/consoleHeight", 260, type=int)
        self._terminal_visible_sizes = [max(1, top), max(1, bottom)]
        self.main_splitter.setSizes(self._terminal_visible_sizes)
        if settings.value("terminal/hidden", False, type=bool):
            self.terminal_frame.hide()
        QTimer.singleShot(0, self._sync_terminal_visibility_controls)

    def _save_workspace_preferences(self) -> None:
        if self._terminal_expanded:
            return  # The prior workspace was saved before entering fullscreen.
        settings = self._workspace_settings
        settings.setValue("window/geometry", self.saveGeometry())
        settings.setValue("sidebar/collapsed", self._sidebar_collapsed)
        settings.setValue("history/header", self.history_table.horizontalHeader().saveState())
        sizes = self.main_splitter.sizes()
        visible = not self.terminal_frame.isHidden() and sizes[1] > 0
        top, bottom = sizes if visible else self._terminal_visible_sizes
        settings.setValue("terminal/workspaceHeight", top)
        settings.setValue("terminal/consoleHeight", bottom)
        settings.setValue("terminal/hidden", not visible)
        settings.sync()

    def _build_execution_footer(self) -> None:
        footer = self.statusBar()
        footer.setObjectName("ExecutionFooter")
        footer.setSizeGripEnabled(False)
        self.footer_execution_state = QLabel("●  LISTO · SIN PROCESOS")
        self.footer_execution_state.setObjectName("FooterExecutionState")
        self.footer_execution_progress = QProgressBar()
        self.footer_execution_progress.setObjectName("FooterExecutionProgress")
        self.footer_execution_progress.setTextVisible(False)
        self.footer_execution_progress.setFixedSize(150, 7)
        self.footer_execution_progress.setRange(0, 1)
        self.footer_execution_progress.setValue(1)
        self.footer_terminal_toggle = QPushButton("▾  Ocultar consola")
        self.footer_terminal_toggle.setObjectName("FooterTerminalToggle")
        self.footer_terminal_toggle.setFixedHeight(22)
        self.footer_terminal_toggle.setToolTip(
            "Mostrar u ocultar la consola de ejecución (Ctrl+J)"
        )
        self.footer_terminal_toggle.clicked.connect(
            self._toggle_terminal_visibility
        )
        footer.addPermanentWidget(self.footer_terminal_toggle)
        footer.addPermanentWidget(self.footer_execution_state)
        footer.addPermanentWidget(self.footer_execution_progress)

    def _add_nav(
        self, layout: QVBoxLayout, text: str, index: int, icon_kind: str
    ) -> None:
        button = QPushButton(text)
        button.setProperty("nav", True)
        button.setProperty("active", index == 0)
        button.setProperty("pageIndex", index)
        button.setProperty("expandedText", text)
        button.setIcon(_navigation_icon(icon_kind))
        button.setIconSize(QSize(21, 21))
        button.setToolTip(text)
        button.clicked.connect(lambda checked=False, page=index: self._navigate(page))
        layout.addWidget(button)
        self._nav_buttons.append(button)

    def _toggle_sidebar(self) -> None:
        self._set_sidebar_collapsed(not self._sidebar_collapsed)

    def _set_sidebar_collapsed(self, collapsed: bool) -> None:
        self._sidebar_collapsed = bool(collapsed)
        expanded = not self._sidebar_collapsed
        self.sidebar.setFixedWidth(76 if self._sidebar_collapsed else 208)
        self._sidebar_layout.setContentsMargins(
            6 if self._sidebar_collapsed else 12,
            12,
            6 if self._sidebar_collapsed else 12,
            9,
        )
        for widget in self._sidebar_expanded_widgets:
            widget.setVisible(expanded)
        self.sidebar_brand_mark.setFixedSize(
            34 if self._sidebar_collapsed else 38,
            34 if self._sidebar_collapsed else 38,
        )

        for button in [*self._nav_buttons, self.settings_button]:
            label = str(button.property("expandedText") or "")
            button.setText(label if expanded else "")
            button.setProperty("compactNav", self._sidebar_collapsed)
            button.style().unpolish(button)
            button.style().polish(button)

        self.refresh_button.setText("Sincronizar" if expanded else "")
        self.refresh_button.setToolTip(
            "Sincronizar ahora el catálogo de Impala para el usuario seleccionado"
            if expanded
            else "Sincronizar Impala · usuario {} · DSN {}".format(
                self._active_owner,
                self.runtime.settings.impala.dsn or "sin DSN",
            )
        )
        self.sidebar_toggle.setIcon(
            _navigation_icon("expand" if self._sidebar_collapsed else "collapse", 18)
        )
        self.sidebar_toggle.setToolTip(
            "Expandir navegación (Ctrl+B)"
            if self._sidebar_collapsed
            else "Contraer navegación (Ctrl+B)"
        )

    def _navigate(self, index: int, *, history_job_id: str = "") -> None:
        self.pages.setCurrentIndex(index)
        for button in self._nav_buttons:
            button.setProperty("active", int(button.property("pageIndex")) == index)
            button.style().unpolish(button)
            button.style().polish(button)
        if index == 1:
            self._refresh_queue()
        elif index == 2:
            self._refresh_history(focus_job_id=history_job_id)
        elif index in {3, 4}:
            self._refresh_reminders()
        elif index == 5:
            self._refresh_automation_center()
        self._update_queue_progress()

    def _toggle_catalog_search(self) -> None:
        visible = not self.search.isVisible()
        self.search.setVisible(visible)
        self.search_toggle_button.setText("×  Ocultar" if visible else "⌕  Buscar")
        if visible:
            self.search.setFocus()
            self.search.selectAll()

    def _catalog_search_changed(self, text: str) -> None:
        active = bool(str(text).strip())
        self.search_toggle_button.setProperty("filterActive", active)
        self.search_toggle_button.setToolTip(
            "Filtro activo; pulsa para mostrarlo u ocultarlo"
            if active
            else "Mostrar u ocultar el filtro de tablas"
        )
        self.search_toggle_button.style().unpolish(self.search_toggle_button)
        self.search_toggle_button.style().polish(self.search_toggle_button)
        self._refresh_table()

    def _build_tables_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("Page")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(14, 6, 14, 7)
        layout.setSpacing(5)

        layout.addWidget(self._build_command_deck())

        controls_host = QWidget()
        controls_host.setObjectName("CompactCatalogTools")
        controls_host.setFixedHeight(30)
        controls = QHBoxLayout(controls_host)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(6)
        self.search_toggle_button = QPushButton("⌕  Buscar")
        self.search_toggle_button.setFixedHeight(28)
        self.search_toggle_button.setToolTip("Mostrar u ocultar el filtro de tablas")
        self.search_toggle_button.clicked.connect(self._toggle_catalog_search)
        controls.addWidget(self.search_toggle_button)
        self.catalog_owner_label = QLabel()
        self.catalog_owner_label.setObjectName("CatalogOwnerPill")
        controls.addWidget(self.catalog_owner_label)
        self._refresh_catalog_owner_label()
        self.catalog_measurement_label = QLabel("DATOS AL · —")
        self.catalog_measurement_label.setObjectName("CatalogMeasurementPill")
        self.catalog_measurement_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.catalog_measurement_label.setMinimumWidth(170)
        self.catalog_measurement_label.setFixedHeight(28)
        self.catalog_measurement_label.setSizePolicy(
            QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed
        )
        controls.addWidget(self.catalog_measurement_label)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Tabla, zona o señal…")
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(430)
        self.search.setFixedHeight(28)
        self.search.hide()
        self.search.textChanged.connect(self._catalog_search_changed)
        controls.addWidget(self.search, 1)
        controls.addStretch(1)
        self.automatic_policy_button = QPushButton("☆  Auto · 0")
        self.automatic_policy_button.setObjectName("AutomaticPolicyButton")
        self.automatic_policy_button.setFixedHeight(28)
        self.automatic_policy_button.setMinimumWidth(112)
        self.automatic_policy_button.setProperty("policyActive", False)
        self.automatic_policy_button.setSizePolicy(
            QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed
        )
        self.automatic_policy_button.setAccessibleName(
            "Centro de recreación automática"
        )
        self.automatic_policy_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.automatic_policy_button.clicked.connect(
            self._edit_automatic_recreation_policy
        )
        controls.addWidget(self.automatic_policy_button)
        self.pending_label = QPushButton("")
        self.pending_label.setObjectName("PendingPill")
        self.pending_label.setFixedHeight(28)
        self.pending_label.setMinimumWidth(112)
        self.pending_label.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pending_label.setToolTip(
            "Ver los cambios locales pendientes y resolver sus conflictos"
        )
        self.pending_label.clicked.connect(self._show_pending_changes)
        controls.addWidget(self.pending_label)
        self.select_all_button = QPushButton("✓  Visibles")
        self.select_all_button.setFixedHeight(28)
        self.select_all_button.setToolTip(
            "Seleccionar o deseleccionar todas las tablas visibles"
        )
        self.select_all_button.clicked.connect(self._toggle_all_visible)
        controls.addWidget(self.select_all_button)
        layout.addWidget(controls_host)

        self.table = QTableWidget(0, len(self.TABLE_COLUMNS))
        self.table.setObjectName("CatalogTable")
        self.table.setHorizontalHeaderLabels(self.TABLE_COLUMNS)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setIconSize(QSize(24, 24))
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(40)
        self.table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        header_view = self.table.horizontalHeader()
        header_view.setMinimumSectionSize(40)
        compact_widths = {
            0: 40,
            2: 84,
            # Reserve enough room for the operational extremes without taking
            # meaningful space away from the full Impala identifier.
            3: 82,   # 9999 días
            4: 96,   # 9999.00 GB
            5: 48,   # Sí / No
            6: 88,   # Pendientes
            7: 96,   # ● Saludable
            8: 98,   # Sin cambios
            9: 58,   # Estrella de automatización
        }
        for column, width in compact_widths.items():
            header_view.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
            header_view.resizeSection(column, width)
        header_view.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnHidden(2, True)
        self.table.horizontalHeaderItem(1).setToolTip(
            "Identificador completo de Impala en formato esquema.tabla. "
            "Haz clic para seleccionarlo; usa Ctrl+C, doble clic o el menú "
            "contextual para copiarlo."
        )
        header_tooltips = {
            2: "Dueño actual de la tabla",
            3: "Antigüedad en días",
            4: "Tamaño en GB",
            5: "Indica si la tabla está particionada",
            6: "Estado de las estadísticas",
            7: "Nivel de riesgo",
            8: "Estado de sincronización local",
            9: (
                "Candidata a recreación automática. Pulsa la estrella para "
                "usar el umbral general o programar una fecha concreta"
            ),
        }
        for column, tooltip in header_tooltips.items():
            self.table.horizontalHeaderItem(column).setToolTip(tooltip)
        self.table.itemChanged.connect(self._selection_changed)
        self.table.cellClicked.connect(self._row_clicked)
        self.table.cellDoubleClicked.connect(self._table_cell_double_clicked)
        copy_table_name = QAction("Copiar nombre de tabla seleccionado", self.table)
        copy_table_name.setShortcut(QKeySequence(QKeySequence.StandardKey.Copy))
        copy_table_name.setShortcutContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut
        )
        copy_table_name.triggered.connect(self._copy_current_table_name)
        self.table.addAction(copy_table_name)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_table_context_menu)
        self.table.setSortingEnabled(True)
        header_view.setSortIndicatorShown(True)
        header_view.setSectionsClickable(True)
        header_view.setSortIndicator(3, Qt.SortOrder.DescendingOrder)
        self.table.sortItems(3, Qt.SortOrder.DescendingOrder)

        actions = QHBoxLayout()
        actions.setContentsMargins(14, 10, 14, 10)
        actions.setSpacing(8)
        self.selection_label = QLabel("0  TABLAS EN LOTE")
        self.selection_label.setObjectName("SelectionCount")
        actions.addWidget(self.selection_label)
        actions.addStretch(1)
        self.stats_button = QPushButton("Compute stats")
        self.stats_button.setProperty("actionRole", "stats")
        self.stats_button.setIcon(_operation_icon("stats", "#FFFFFF"))
        self.stats_button.clicked.connect(self._open_stats)
        self.recreate_button = QPushButton("Recrear")
        self.recreate_button.setProperty("actionRole", "recreate")
        self.recreate_button.setIcon(_operation_icon("recreate", "#FFFFFF"))
        self.recreate_button.clicked.connect(self._open_recreate)
        self.purge_button = QPushButton("Depurar")
        self.purge_button.setProperty("actionRole", "purge")
        self.purge_button.setIcon(_operation_icon("purge", "#FFFFFF"))
        self.purge_button.clicked.connect(self._open_purge)
        self.owner_button = QPushButton("Cambiar dueño")
        self.owner_button.setProperty("actionRole", "owner")
        self.owner_button.setIcon(_operation_icon("owner", "#FFFFFF"))
        self.owner_button.clicked.connect(self._open_owner)
        self.action_buttons = [
            self.stats_button,
            self.recreate_button,
            self.purge_button,
            self.owner_button,
        ]
        for button in self.action_buttons:
            button.setIconSize(QSize(18, 18))
            button.setEnabled(False)
            actions.addWidget(button)

        table_shell = QFrame()
        table_shell.setObjectName("TableShell")
        table_layout = QVBoxLayout(table_shell)
        table_layout.setContentsMargins(0, 0, 0, 0)
        table_layout.setSpacing(0)
        self.catalog_stack = QStackedWidget()
        self.catalog_stack.setObjectName("CatalogStack")
        self.catalog_stack.addWidget(self.table)
        self.catalog_empty_state = self._build_catalog_empty_state()
        self.catalog_stack.addWidget(self.catalog_empty_state)
        self.catalog_sync_state = self._build_catalog_sync_state()
        self.catalog_stack.addWidget(self.catalog_sync_state)
        table_layout.addWidget(self.catalog_stack, 1)
        command_bar = QFrame()
        command_bar.setObjectName("CommandBar")
        command_bar.setLayout(actions)
        table_layout.addWidget(command_bar)

        layout.addWidget(table_shell, 1)
        return page

    def _build_catalog_empty_state(self) -> QWidget:
        state = QFrame()
        state.setObjectName("CatalogEmptyState")
        layout = QVBoxLayout(state)
        layout.setContentsMargins(28, 22, 28, 22)
        layout.setSpacing(8)
        layout.addStretch(1)

        mark = QLabel()
        mark.setObjectName("CatalogEmptyMark")
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mark.setFixedSize(54, 54)
        mark.setPixmap(QPixmap.fromImage(render_keeper_brand(128)))
        mark.setScaledContents(True)
        layout.addWidget(mark, 0, Qt.AlignmentFlag.AlignHCenter)

        self.catalog_empty_title = QLabel("Sin información para este DSN")
        self.catalog_empty_title.setObjectName("CatalogEmptyTitle")
        self.catalog_empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.catalog_empty_title)

        self.catalog_empty_context = QLabel()
        self.catalog_empty_context.setObjectName("CatalogEmptyContext")
        self.catalog_empty_context.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.catalog_empty_context)

        self.catalog_empty_detail = QLabel()
        self.catalog_empty_detail.setObjectName("CatalogEmptyDetail")
        self.catalog_empty_detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.catalog_empty_detail.setWordWrap(True)
        self.catalog_empty_detail.setMaximumWidth(620)
        layout.addWidget(
            self.catalog_empty_detail, 0, Qt.AlignmentFlag.AlignHCenter
        )

        self.catalog_empty_retry = QPushButton("Reintentar sincronización")
        self.catalog_empty_retry.setObjectName("CatalogEmptyRetry")
        self.catalog_empty_retry.setIcon(_operation_icon("sync", "#07131F", 20))
        self.catalog_empty_retry.setIconSize(QSize(18, 18))
        self.catalog_empty_retry.clicked.connect(
            lambda checked=False: self.refresh_catalog(manual=True)
        )
        layout.addWidget(
            self.catalog_empty_retry, 0, Qt.AlignmentFlag.AlignHCenter
        )
        layout.addStretch(1)
        return state

    def _build_catalog_sync_state(self) -> QWidget:
        state = QFrame()
        state.setObjectName("CatalogSyncState")
        layout = QVBoxLayout(state)
        layout.setContentsMargins(28, 22, 28, 22)
        layout.setSpacing(9)
        layout.addStretch(1)

        mark = QLabel()
        mark.setObjectName("CatalogSyncMark")
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mark.setFixedSize(54, 54)
        mark.setPixmap(_operation_icon("sync", "#EAFBFF", 42).pixmap(42, 42))
        layout.addWidget(mark, 0, Qt.AlignmentFlag.AlignHCenter)

        title = QLabel("Sincronizando con Impala")
        title.setObjectName("CatalogSyncTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)

        self.catalog_sync_context = QLabel()
        self.catalog_sync_context.setObjectName("CatalogSyncContext")
        self.catalog_sync_context.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.catalog_sync_context)

        self.catalog_sync_detail = QLabel(
            "Preparando una vista actualizada de tus tablas. Puedes seguir "
            "consultando la terminal mientras finaliza."
        )
        self.catalog_sync_detail.setObjectName("CatalogSyncDetail")
        self.catalog_sync_detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.catalog_sync_detail.setWordWrap(True)
        self.catalog_sync_detail.setMaximumWidth(720)
        self.catalog_sync_detail.setMinimumHeight(42)
        self.catalog_sync_detail.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Minimum,
        )
        layout.addWidget(
            self.catalog_sync_detail, 0, Qt.AlignmentFlag.AlignHCenter
        )

        self.catalog_sync_progress = QProgressBar()
        self.catalog_sync_progress.setObjectName("CatalogSyncProgress")
        self.catalog_sync_progress.setRange(
            0, max(1, len(timeline_stages("catalog_sync")))
        )
        self.catalog_sync_progress.setValue(0)
        self.catalog_sync_progress.setFormat("SINCRONIZACIÓN   %p%")
        self.catalog_sync_progress.setTextVisible(True)
        self.catalog_sync_progress.setFixedSize(460, 20)
        layout.addWidget(
            self.catalog_sync_progress, 0, Qt.AlignmentFlag.AlignHCenter
        )
        layout.addStretch(1)
        return state

    def _build_command_deck(self) -> QWidget:
        deck = QFrame()
        deck.setObjectName("CommandDeck")
        deck.setFixedHeight(68)
        layout = QHBoxLayout(deck)
        layout.setContentsMargins(8, 5, 8, 5)
        layout.setSpacing(5)

        radar = QVBoxLayout()
        radar.setSpacing(1)
        radar_label = QLabel("ATENCIÓN")
        radar_label.setObjectName("DeckEyebrow")
        radar.addWidget(radar_label)
        radar_row = QHBoxLayout()
        radar_row.setSpacing(10)
        recreate_value = QLabel("0")
        recreate_value.setObjectName("RadarValue")
        recreate_value.setMinimumWidth(36)
        recreate_value.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        radar_copy = QLabel("tablas necesitan\nrevisión")
        radar_copy.setObjectName("RadarCopy")
        radar_copy.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        radar_row.addWidget(recreate_value, 0, Qt.AlignmentFlag.AlignVCenter)
        radar_row.addWidget(radar_copy, 0, Qt.AlignmentFlag.AlignVCenter)
        radar_row.addStretch(1)
        radar.addLayout(radar_row)
        layout.addLayout(radar, 2)

        total = self._signal_cell("0", "TABLAS", "#31D7F4")
        soon = self._signal_cell("0", "PLANIFICAR", "#FFBE55", filter_key="plan")
        stats = self._signal_cell("0", "STATS PEND.", "#A78BFA", filter_key="stats")
        volume = self._signal_cell("0.00 GB", "VOLUMEN TOTAL", "#49D9A8")
        selected_volume = self._signal_cell(
            "0.00 GB", "LOTE SELECCIONADO", "#F58CCB"
        )
        self.metric_total = total
        self.metric_recreate = (deck, recreate_value)
        self.metric_soon = soon
        self.metric_stats = stats
        self.metric_volume = volume
        self.metric_selected_volume = selected_volume
        for signal in (total[0], soon[0], stats[0], volume[0], selected_volume[0]):
            layout.addWidget(signal, 1)

        policy = QFrame()
        policy.setObjectName("PolicyCell")
        policy_layout = QVBoxLayout(policy)
        policy_layout.setContentsMargins(10, 5, 10, 5)
        policy_layout.setSpacing(1)
        policy_header = QHBoxLayout()
        policy_header.setSpacing(4)
        policy_title = QLabel("VENTANA DE RIESGO")
        policy_title.setObjectName("DeckEyebrow")
        self.risk_policy_button = QPushButton("AJUSTAR")
        self.risk_policy_button.setProperty("subtle", True)
        self.risk_policy_button.setToolTip("Modificar los días de la ventana de riesgo")
        self.risk_policy_button.clicked.connect(self._edit_risk_window)
        policy_header.addWidget(policy_title)
        policy_header.addStretch(1)
        policy_header.addWidget(self.risk_policy_button)
        self.policy_value = QLabel()
        self.policy_value.setObjectName("PolicyValue")
        policy_copy = QLabel("prioridad antes del corte")
        policy_copy.setObjectName("PolicyCopy")
        policy_layout.addLayout(policy_header)
        policy_layout.addWidget(self.policy_value)
        policy_layout.addWidget(policy_copy)
        layout.addWidget(policy, 2)
        return deck

    def _signal_cell(self, value: str, label: str, accent: str, *, filter_key: str = ""):
        cell = QPushButton() if filter_key else QFrame()
        cell.setObjectName("SignalCell")
        if filter_key:
            cell.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            cell.setCheckable(True)
            cell.setAccessibleName("Filtrar por " + label)
            cell.setToolTip("Pulse para aplicar o quitar este filtro")
            cell.setCursor(Qt.CursorShape.PointingHandCursor)
            cell.clicked.connect(
                lambda checked: self._set_catalog_filter(filter_key if checked else "")
            )
        cell.setStyleSheet(
            "#SignalCell { border-top: 2px solid %s; }" % accent
        )
        layout = QVBoxLayout(cell)
        layout.setContentsMargins(10, 5, 10, 5)
        layout.setSpacing(1)
        value_label = QLabel(value)
        value_label.setObjectName("SignalValue")
        label_widget = QLabel(label)
        label_widget.setObjectName("SignalLabel")
        if filter_key:
            value_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            label_widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout.addWidget(value_label)
        layout.addWidget(label_widget)
        return cell, value_label

    def _build_inspector(self) -> QWidget:
        inspector = QFrame()
        inspector.setObjectName("Inspector")
        inspector.setMinimumWidth(270)
        inspector.setMaximumWidth(340)
        layout = QVBoxLayout(inspector)
        layout.setContentsMargins(14, 9, 14, 9)
        layout.setSpacing(3)

        eyebrow = QLabel("SEÑAL DE TABLA")
        eyebrow.setObjectName("InspectorEyebrow")
        layout.addWidget(eyebrow)
        self.inspector_database = QLabel("—")
        self.inspector_database.setObjectName("InspectorDatabase")
        layout.addWidget(self.inspector_database)
        self.inspector_name = QLabel("Selecciona una fila")
        self.inspector_name.setObjectName("InspectorName")
        self.inspector_name.setWordWrap(True)
        layout.addWidget(self.inspector_name)
        self.inspector_risk = QLabel("SIN SEÑAL")
        self.inspector_risk.setObjectName("InspectorRisk")
        layout.addWidget(self.inspector_risk)
        self.age_gauge = AgeGauge()
        layout.addWidget(self.age_gauge)

        facts = QHBoxLayout()
        age_box, self.inspector_age = self._inspector_fact("EDAD", "—")
        size_box, self.inspector_size = self._inspector_fact("VOLUMEN", "—")
        facts.addWidget(age_box)
        facts.addWidget(size_box)
        layout.addLayout(facts)

        divider = QFrame()
        divider.setObjectName("InspectorDivider")
        divider.setFixedHeight(1)
        layout.addWidget(divider)
        self.inspector_layout = QLabel("Particionado  ·  —")
        self.inspector_layout.setObjectName("InspectorMeta")
        self.inspector_stats = QLabel("Estadísticas  ·  —")
        self.inspector_stats.setObjectName("InspectorMeta")
        self.inspector_local = QLabel("Ajuste local  ·  —")
        self.inspector_local.setObjectName("InspectorMeta")
        layout.addWidget(self.inspector_layout)
        layout.addWidget(self.inspector_stats)
        layout.addWidget(self.inspector_local)
        layout.addSpacing(1)

        next_label = QLabel("SIGUIENTE MOVIMIENTO")
        next_label.setObjectName("InspectorEyebrow")
        layout.addWidget(next_label)
        self.inspector_action = QLabel("Marca una tabla para habilitar acciones seguras.")
        self.inspector_action.setObjectName("InspectorAction")
        self.inspector_action.setWordWrap(True)
        self.inspector_action.setMinimumHeight(54)
        self.inspector_action.setSizePolicy(
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Expanding,
        )
        self.inspector_action.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
        )
        layout.addWidget(self.inspector_action, 1)
        self.resolve_conflict_button = QPushButton("⚖  Resolver conflicto")
        self.resolve_conflict_button.setProperty("conflict", True)
        self.resolve_conflict_button.clicked.connect(self._resolve_current_conflict)
        self.resolve_conflict_button.hide()
        layout.addWidget(self.resolve_conflict_button)
        return inspector

    @staticmethod
    def _inspector_fact(label: str, value: str):
        frame = QFrame()
        frame.setObjectName("InspectorFact")
        frame.setMinimumHeight(44)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(9, 6, 9, 6)
        value_label = QLabel(value)
        value_label.setObjectName("InspectorFactValue")
        label_widget = QLabel(label)
        label_widget.setObjectName("InspectorFactLabel")
        layout.addWidget(value_label)
        layout.addWidget(label_widget)
        return frame, value_label

    @staticmethod
    def _metric_card(value: str, label: str, accent: str):
        card = QFrame()
        card.setObjectName("Card")
        card.setStyleSheet("#Card { border-top: 3px solid %s; }" % accent)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(15, 12, 15, 12)
        value_label = QLabel(value)
        value_label.setObjectName("MetricValue")
        label_widget = QLabel(label)
        label_widget.setObjectName("MetricLabel")
        layout.addWidget(value_label)
        layout.addWidget(label_widget)
        return card, value_label

    def _build_queue_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("Page")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(28, 22, 28, 18)
        layout.setSpacing(14)

        title_row = QHBoxLayout()
        titles = QVBoxLayout()
        eyebrow = QLabel("KEEPER  /  EXECUTION ORCHESTRATOR")
        eyebrow.setObjectName("TopEyebrow")
        title = QLabel("Cola de trabajos")
        title.setObjectName("PageTitle")
        self.queue_policy_label = QLabel()
        self.queue_policy_label.setObjectName("PageSubtitle")
        titles.addWidget(eyebrow)
        titles.addWidget(title)
        titles.addWidget(self.queue_policy_label)
        title_row.addLayout(titles)
        title_row.addStretch(1)
        self.queue_pause_button = QPushButton("Ⅱ  Pausar pendientes")
        self.queue_pause_button.clicked.connect(self._toggle_queue_pause)
        title_row.addWidget(self.queue_pause_button)
        layout.addLayout(title_row)

        summary = QFrame()
        summary.setObjectName("ActivityDeck")
        summary_layout = QHBoxLayout(summary)
        summary_layout.setContentsMargins(18, 13, 18, 13)
        summary_mark = QLabel("LIVE QUEUE")
        summary_mark.setObjectName("ActivityMark")
        self.queue_summary_label = QLabel("Sin trabajos")
        self.queue_summary_label.setObjectName("ActivityCopy")
        self.queue_state_label = QLabel("ACTIVA")
        self.queue_state_label.setObjectName("RecoveryCount")
        summary_layout.addWidget(summary_mark)
        summary_layout.addSpacing(12)
        summary_layout.addWidget(self.queue_summary_label, 1)
        summary_layout.addWidget(self.queue_state_label)
        layout.addWidget(summary)

        self.queue_table = QTableWidget(0, 9)
        self.queue_table.setHorizontalHeaderLabels(
            (
                "ID",
                "Operación",
                "Conexión ODBC",
                "Tabla",
                "Estado",
                "Etapa",
                "Progreso",
                "Intento",
                "Error",
            )
        )
        self.queue_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.queue_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.queue_table.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self.queue_table.setAlternatingRowColors(True)
        self.queue_table.verticalHeader().setVisible(False)
        queue_header = self.queue_table.horizontalHeader()
        for column, width in (
            (0, 86),
            (1, 108),
            (2, 175),
            (4, 116),
            (5, 155),
            (6, 132),
            (7, 72),
            (8, 205),
        ):
            queue_header.setSectionResizeMode(
                column, QHeaderView.ResizeMode.Interactive
            )
            self.queue_table.setColumnWidth(column, width)
        queue_header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.queue_table.setSortingEnabled(True)
        queue_header.setSortIndicatorShown(True)
        queue_header.setSectionsClickable(True)
        self.queue_table.itemSelectionChanged.connect(self._queue_selection_changed)
        layout.addWidget(self.queue_table, 1)

        self.queue_issue_frame = QFrame()
        self.queue_issue_frame.setObjectName("QueueIssue")
        issue_layout = QHBoxLayout(self.queue_issue_frame)
        issue_layout.setContentsMargins(10, 4, 6, 4)
        self.queue_issue_label = QLabel()
        self.queue_issue_label.setTextFormat(Qt.TextFormat.PlainText)
        self.queue_issue_label.setWordWrap(True)
        self.queue_issue_button = QPushButton("Ver recuperación")
        self.queue_issue_button.setMinimumWidth(self.queue_issue_button.sizeHint().width())
        self.queue_issue_button.clicked.connect(self._open_queue_issue)
        issue_layout.addWidget(self.queue_issue_label, 1)
        issue_layout.addWidget(self.queue_issue_button)
        self.queue_issue_frame.hide()
        layout.addWidget(self.queue_issue_frame)

        actions = QHBoxLayout()
        self.queue_cancel_selected = QPushButton("Cancelar selección")
        self.queue_cancel_selected.clicked.connect(self._cancel_selected_pending)
        self.queue_cancel_all = QPushButton("Cancelar todo")
        self.queue_cancel_all.clicked.connect(self._cancel_all_pending)
        self.queue_retry_button = QPushButton("↻  Reintentar fallidos")
        self.queue_retry_button.setProperty("primary", True)
        self.queue_retry_button.clicked.connect(self._retry_failed_queue_items)
        actions.addWidget(self.queue_cancel_selected)
        actions.addWidget(self.queue_cancel_all)
        actions.addStretch(1)
        actions.addWidget(self.queue_retry_button)
        layout.addLayout(actions)
        return page

    def _build_activity_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("Page")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(14, 7, 14, 8)
        layout.setSpacing(5)
        history_header_row = QHBoxLayout()
        title = QLabel("Historial")
        title.setObjectName("PageTitle")
        title.setStyleSheet("font-size:18px;")
        trace_hint = QLabel("Doble clic en una fila para expandir su log")
        trace_hint.setObjectName("PageSubtitle")
        self.recovery_count_label = QLabel("0 POR RECUPERAR")
        self.recovery_count_label.setObjectName("RecoveryCount")
        self.recovery_button = QPushButton("↺  Recuperar selección")
        self.recovery_button.setProperty("recovery", True)
        self.recovery_button.clicked.connect(lambda: self._start_recovery(False))
        self.recovery_discard_button = QPushButton("Descartar selección")
        self.recovery_discard_button.setProperty("danger", True)
        self.recovery_discard_button.setToolTip(
            "Descartar únicamente la recuperación seleccionada en Historial"
        )
        self.recovery_button.setEnabled(False)
        self.recovery_discard_button.setEnabled(False)
        self.recovery_discard_button.clicked.connect(
            self._dismiss_pending_recoveries
        )
        history_header_row.addWidget(title)
        history_header_row.addSpacing(10)
        history_header_row.addWidget(trace_hint)
        history_header_row.addStretch(1)
        history_header_row.addWidget(self.recovery_count_label)
        history_header_row.addWidget(self.recovery_discard_button)
        history_header_row.addWidget(self.recovery_button)
        layout.addLayout(history_header_row)

        filters = QFrame()
        filters.setObjectName("HistoryFilters")
        filter_layout = QVBoxLayout(filters)
        filter_layout.setContentsMargins(8, 5, 8, 5)
        filter_layout.setSpacing(4)
        first_row = QHBoxLayout()
        first_row.setSpacing(5)
        self.history_filter_user = KeeperComboBox()
        self.history_filter_user.addItem("Todos los usuarios", "")
        self.history_filter_equipment = KeeperComboBox()
        self.history_filter_equipment.addItem("Todos los equipos", "")
        self.history_filter_dsn = KeeperComboBox()
        self.history_filter_dsn.addItem("Todas las conexiones", "")
        self.history_filter_operation = KeeperComboBox()
        self.history_filter_operation.addItems(
            ("Todas las operaciones", "Recreación", "Depuración", "Compute stats", "Cambio de dueño")
        )
        for index, value in enumerate(("", "recreate", "purge", "compute_stats", "change_owner")):
            self.history_filter_operation.setItemData(index, value)
        self.history_filter_status = KeeperComboBox()
        self.history_filter_status.addItems(
            (
                "Todos los resultados",
                "Completado",
                "Fallido",
                "En ejecución",
                "Recuperación pendiente",
                "Interrumpido",
                "Revertido",
                "Descartado",
            )
        )
        for index, value in enumerate(
            (
                "",
                "succeeded",
                "failed",
                "running",
                "recovery_required",
                "interrupted",
                "rolled_back",
                "canceled",
            )
        ):
            self.history_filter_status.setItemData(index, value)
        for widget in (
            self.history_filter_user,
            self.history_filter_equipment,
            self.history_filter_dsn,
            self.history_filter_operation,
            self.history_filter_status,
        ):
            first_row.addWidget(widget, 1)
        filter_layout.addLayout(first_row)
        second_row = QHBoxLayout()
        second_row.setSpacing(5)
        self.history_filter_table = QLineEdit()
        self.history_filter_table.setPlaceholderText("Tabla contiene…")
        self.history_date_from = QLineEdit()
        self.history_date_from.setPlaceholderText("Desde YYYY-MM-DD")
        self.history_date_from.setMaximumWidth(150)
        self.history_date_to = QLineEdit()
        self.history_date_to.setPlaceholderText("Hasta YYYY-MM-DD")
        self.history_date_to.setMaximumWidth(150)
        apply_filters = QPushButton("Aplicar filtros")
        apply_filters.clicked.connect(self._refresh_history)
        clear_filters = QPushButton("Limpiar")
        clear_filters.clicked.connect(self._clear_history_filters)
        export_history = QPushButton("⇩  Exportar CSV / JSON")
        export_history.setProperty("primary", True)
        export_history.clicked.connect(self._export_history)
        self.history_detail_button = QPushButton("▾  Ver detalle y log")
        self.history_detail_button.setEnabled(False)
        self.history_detail_button.clicked.connect(self._toggle_selected_history_detail)
        second_row.addWidget(self.history_filter_table, 1)
        second_row.addWidget(self.history_date_from)
        second_row.addWidget(self.history_date_to)
        second_row.addWidget(apply_filters)
        second_row.addWidget(clear_filters)
        second_row.addWidget(self.history_detail_button)
        second_row.addWidget(export_history)
        filter_layout.addLayout(second_row)
        self.history_filter_table.returnPressed.connect(self._refresh_history)
        self.history_date_from.returnPressed.connect(self._refresh_history)
        self.history_date_to.returnPressed.connect(self._refresh_history)
        layout.addWidget(filters)

        self.history_table = QTableWidget(0, 11)
        self.history_table.setHorizontalHeaderLabels(
            (
                "",
                "Fecha",
                "Usuario",
                "Equipo",
                "Conexión ODBC",
                "Proceso",
                "Tabla",
                "Estado",
                "Duración",
                "Finalización",
                "Error",
            )
        )
        self.history_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.history_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.history_table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.history_table.setAlternatingRowColors(True)
        self.history_table.verticalHeader().setVisible(False)
        self.history_table.cellDoubleClicked.connect(self._show_job_logs)
        self.history_table.itemSelectionChanged.connect(
            self._history_selection_changed
        )
        history_header = self.history_table.horizontalHeader()
        history_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.history_table.setColumnWidth(0, 28)
        # El equipo sigue disponible como filtro, en la exportación y en el
        # detalle del trabajo, pero no compite con la tabla ni con las fechas.
        self.history_table.setColumnHidden(3, True)
        for column, width in (
            (1, 152),
            (2, 62),
            (4, 105),
            (5, 92),
            (6, 340),
            (7, 84),
            (8, 78),
            (9, 152),
        ):
            history_header.setSectionResizeMode(
                column, QHeaderView.ResizeMode.Interactive
            )
            self.history_table.setColumnWidth(column, width)
        # El error completo vive también en el tooltip y en el panel de detalle,
        # así que esta es la columna que puede absorber el espacio restante.
        history_header.setSectionResizeMode(10, QHeaderView.ResizeMode.Stretch)
        self.history_table.setSortingEnabled(True)
        history_header.setSortIndicatorShown(True)
        history_header.setSectionsClickable(True)
        self.history_table.sortItems(1, Qt.SortOrder.DescendingOrder)
        layout.addWidget(self.history_table, 1)

        self.history_detail_frame = QFrame()
        self.history_detail_frame.setObjectName("HistoryDetail")
        detail_layout = QVBoxLayout(self.history_detail_frame)
        detail_layout.setContentsMargins(12, 8, 12, 10)
        detail_layout.setSpacing(5)
        detail_header = QHBoxLayout()
        self.history_detail_title = QLabel("DETALLE DEL TRABAJO")
        self.history_detail_title.setObjectName("HistoryDetailTitle")
        close_detail = QPushButton("Cerrar")
        close_detail.setFixedHeight(25)
        close_detail.clicked.connect(self._close_history_detail)
        detail_header.addWidget(self.history_detail_title)
        detail_header.addStretch(1)
        detail_header.addWidget(close_detail)
        detail_layout.addLayout(detail_header)
        self.history_recovery_context = QLabel()
        self.history_recovery_context.setTextFormat(Qt.TextFormat.PlainText)
        self.history_recovery_context.setObjectName("HistoryDetailTitle")
        self.history_recovery_context.setWordWrap(True)
        detail_layout.addWidget(self.history_recovery_context)
        self.history_detail_log = QTextEdit()
        self.history_detail_log.setObjectName("HistoryDetailLog")
        self.history_detail_log.setReadOnly(True)
        self.history_detail_log.setMaximumHeight(155)
        detail_layout.addWidget(self.history_detail_log)
        self.history_detail_frame.hide()
        layout.addWidget(self.history_detail_frame)
        return page

    def _build_watch_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("Page")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(22, 12, 22, 12)
        layout.setSpacing(7)
        title_row = QHBoxLayout()
        titles = QVBoxLayout()
        eyebrow = QLabel("KEEPER  /  VIGILANCIA")
        eyebrow.setObjectName("TopEyebrow")
        title = QLabel("Tablas que requieren atención")
        title.setObjectName("PageTitle")
        self.watch_policy_label = QLabel()
        self.watch_policy_label.setObjectName("PageSubtitle")
        titles.addWidget(eyebrow)
        titles.addWidget(title)
        titles.addWidget(self.watch_policy_label)
        title_row.addLayout(titles)
        title_row.addStretch(1)
        configure = QPushButton("Ajustar umbral")
        configure.clicked.connect(self._edit_risk_window)
        title_row.addWidget(configure)
        layout.addLayout(title_row)

        summary = QFrame()
        summary.setObjectName("WatchSummary")
        summary_layout = QHBoxLayout(summary)
        summary_layout.setContentsMargins(15, 8, 12, 8)
        summary_layout.setSpacing(12)
        self.watch_summary_count = QLabel("Sin tablas en riesgo")
        self.watch_summary_count.setObjectName("WatchSummaryCount")
        self.watch_summary_detail = QLabel("Vigilancia al día")
        self.watch_summary_detail.setObjectName("WatchSummaryDetail")
        summary_layout.addWidget(self.watch_summary_count)
        summary_layout.addWidget(self.watch_summary_detail, 1)
        self.open_watch_button = QPushButton("Abrir en Tablas")
        self.open_watch_button.setProperty("primary", True)
        self.open_watch_button.setEnabled(False)
        self.open_watch_button.clicked.connect(self._open_watch_tables)
        summary_layout.addWidget(self.open_watch_button)
        layout.addWidget(summary)

        self.reminder_table = QTableWidget(0, 5)
        self.reminder_table.setObjectName("WatchTable")
        self.reminder_table.setHorizontalHeaderLabels(
            ("Tabla", "Dueño", "Antigüedad", "Tamaño", "Prioridad")
        )
        self.reminder_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.reminder_table.setAlternatingRowColors(True)
        self.reminder_table.verticalHeader().setVisible(False)
        self.reminder_table.verticalHeader().setDefaultSectionSize(40)
        self.reminder_table.setShowGrid(False)
        self.reminder_table.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        reminder_header = self.reminder_table.horizontalHeader()
        reminder_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in range(1, 5):
            reminder_header.setSectionResizeMode(
                column, QHeaderView.ResizeMode.ResizeToContents
            )
        self.reminder_table.setSortingEnabled(True)
        reminder_header.setSortIndicatorShown(True)
        reminder_header.setSectionsClickable(True)
        layout.addWidget(self.reminder_table, 1)
        return page

    def _build_alerts_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("Page")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(22, 12, 22, 12)
        layout.setSpacing(8)
        self._automation_refresh_timer = QTimer(self)
        self._automation_refresh_timer.setSingleShot(True)
        self._automation_refresh_timer.setInterval(160)
        self._automation_refresh_timer.timeout.connect(
            self._refresh_automation_center
        )

        title_row = QHBoxLayout()
        titles = QVBoxLayout()
        eyebrow = QLabel("KEEPER  /  RECORDATORIOS")
        eyebrow.setObjectName("TopEyebrow")
        title = QLabel("Recordatorios")
        title.setObjectName("PageTitle")
        self.reminder_policy_label = QLabel()
        self.reminder_policy_label.setObjectName("PageSubtitle")
        titles.addWidget(eyebrow)
        titles.addWidget(title)
        titles.addWidget(self.reminder_policy_label)
        title_row.addLayout(titles)
        title_row.addStretch(1)
        configure = QPushButton("Configurar recordatorios")
        configure.clicked.connect(self.open_reminder_settings)
        title_row.addWidget(configure)
        layout.addLayout(title_row)

        self.reminder_action_banner = QFrame()
        self.reminder_action_banner.setObjectName("ActionableReminder")
        banner_layout = QHBoxLayout(self.reminder_action_banner)
        banner_layout.setContentsMargins(16, 10, 16, 10)
        banner_copy = QVBoxLayout()
        banner_title = QLabel("ACCIÓN RECOMENDADA")
        banner_title.setObjectName("ActivityMark")
        self.reminder_action_summary = QLabel()
        self.reminder_action_summary.setObjectName("ActivityCopy")
        self.reminder_action_summary.setWordWrap(True)
        banner_copy.addWidget(banner_title)
        banner_copy.addWidget(self.reminder_action_summary)
        banner_layout.addLayout(banner_copy, 1)
        open_risks = QPushButton("Abrir tablas en riesgo")
        open_risks.setProperty("primary", True)
        open_risks.clicked.connect(self._open_risky_tables)
        snooze = QPushButton("Posponer 1 hora")
        snooze.clicked.connect(self._snooze_reminders)
        mute_today = QPushButton("No recordar hoy")
        mute_today.clicked.connect(self._mute_reminders_today)
        banner_layout.addWidget(open_risks)
        banner_layout.addWidget(snooze)
        banner_layout.addWidget(mute_today)
        self.reminder_action_banner.hide()
        layout.addWidget(self.reminder_action_banner)

        watch = QFrame()
        watch.setObjectName("ReminderDeck")
        watch_layout = QHBoxLayout(watch)
        watch_layout.setContentsMargins(16, 10, 16, 10)
        watch_title = QLabel("PROGRAMACIÓN ACTIVA")
        watch_title.setObjectName("ActivityMark")
        watch_copy = QLabel(
            "Alertas por umbral y recordatorios opcionales por día, fecha o semana."
        )
        watch_copy.setObjectName("ActivityCopy")
        watch_copy.setWordWrap(True)
        watch_layout.addWidget(watch_title)
        watch_layout.addSpacing(10)
        watch_layout.addWidget(watch_copy, 1)
        layout.addWidget(watch)

        self.reminder_schedule_table = QTableWidget(0, 4)
        self.reminder_schedule_table.setObjectName("ReminderScheduleTable")
        self.reminder_schedule_table.setHorizontalHeaderLabels(
            ("Tipo de aviso", "Programación", "Umbral", "Estado")
        )
        self.reminder_schedule_table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.reminder_schedule_table.setSelectionMode(
            QAbstractItemView.SelectionMode.NoSelection
        )
        self.reminder_schedule_table.verticalHeader().setVisible(False)
        self.reminder_schedule_table.verticalHeader().setDefaultSectionSize(44)
        self.reminder_schedule_table.setAlternatingRowColors(True)
        self.reminder_schedule_table.setShowGrid(False)
        self.reminder_schedule_table.setWordWrap(True)
        self.reminder_schedule_table.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        schedule_header = self.reminder_schedule_table.horizontalHeader()
        schedule_header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        schedule_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        schedule_header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        schedule_header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.reminder_schedule_table.setSortingEnabled(True)
        schedule_header.setSortIndicatorShown(True)
        schedule_header.setSectionsClickable(True)
        layout.addWidget(self.reminder_schedule_table, 1)
        return page

    def _build_automation_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("Page")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(16, 6, 16, 7)
        layout.setSpacing(4)

        title_row = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(0)
        eyebrow = QLabel("KEEPER  /  AUTOMATIZACIÓN")
        eyebrow.setObjectName("TopEyebrow")
        eyebrow.hide()
        title = QLabel("Centro de automatización")
        title.setObjectName("PageTitle")
        title.setStyleSheet("font-size:18px;")
        self.automation_subtitle = QLabel()
        self.automation_subtitle.setObjectName("PageSubtitle")
        titles.addWidget(eyebrow)
        titles.addWidget(title)
        titles.addWidget(self.automation_subtitle)
        title_row.addLayout(titles)
        title_row.addStretch(1)
        self.automation_evaluate_button = QPushButton("Evaluar ahora")
        self.automation_evaluate_button.clicked.connect(
            self._evaluate_automation_from_center
        )
        self.automation_policy_edit_button = QPushButton("Editar política")
        self.automation_policy_edit_button.clicked.connect(
            self._edit_automatic_recreation_policy
        )
        self.automation_toggle_button = QPushButton()
        self.automation_toggle_button.setProperty("primary", True)
        self.automation_toggle_button.clicked.connect(
            self._toggle_automatic_recreation_policy
        )
        title_row.addWidget(self.automation_evaluate_button)
        title_row.addWidget(self.automation_policy_edit_button)
        title_row.addWidget(self.automation_toggle_button)
        layout.addLayout(title_row)

        self.automation_policy_banner = QFrame()
        self.automation_policy_banner.setObjectName("AutomationPolicyBanner")
        self.automation_policy_banner.setMaximumHeight(46)
        banner_layout = QHBoxLayout(self.automation_policy_banner)
        banner_layout.setContentsMargins(12, 4, 12, 4)
        banner_copy = QVBoxLayout()
        banner_copy.setSpacing(0)
        self.automation_policy_state = QLabel()
        self.automation_policy_state.setObjectName("AutomationPolicyState")
        self.automation_policy_detail = QLabel()
        self.automation_policy_detail.setObjectName("AutomationPolicyDetail")
        self.automation_policy_detail.setWordWrap(False)
        banner_copy.addWidget(self.automation_policy_state)
        banner_copy.addWidget(self.automation_policy_detail)
        banner_layout.addLayout(banner_copy, 1)
        self.automation_next_window = QLabel()
        self.automation_next_window.setObjectName("AutomationNextWindow")
        self.automation_next_window.setAlignment(Qt.AlignmentFlag.AlignRight)
        banner_layout.addWidget(self.automation_next_window)
        layout.addWidget(self.automation_policy_banner)

        metrics = QHBoxLayout()
        metrics.setSpacing(8)
        candidate_metric = self._metric_card("0", "CANDIDATAS", "#D99B08")
        due_metric = self._metric_card("0", "LISTAS AHORA", "#FF796F")
        active_metric = self._metric_card("0", "EN COLA / EJECUCIÓN", "#31D7F4")
        blocked_metric = self._metric_card("0", "BLOQUEADAS", "#A78BFA")
        self.automation_metric_candidates = candidate_metric[1]
        self.automation_metric_due = due_metric[1]
        self.automation_metric_active = active_metric[1]
        self.automation_metric_blocked = blocked_metric[1]
        for metric, _ in (
            candidate_metric,
            due_metric,
            active_metric,
            blocked_metric,
        ):
            metric.setFixedHeight(46)
            metric.layout().setContentsMargins(11, 3, 11, 3)
            metric.layout().setSpacing(0)
            metrics.addWidget(metric, 1)
        layout.addLayout(metrics)

        tools = QHBoxLayout()
        tools.setSpacing(6)
        self.automation_search = QLineEdit()
        self.automation_search.setPlaceholderText(
            "Filtrar por tabla, regla, estado o bloqueo…"
        )
        self.automation_search.setClearButtonEnabled(True)
        self.automation_search.textChanged.connect(
            lambda text: self._automation_refresh_timer.start()
        )
        tools.addWidget(self.automation_search, 1)
        self.automation_state_filter = KeeperComboBox()
        self.automation_state_filter.setToolTip(
            "Filtrar las candidatas por su estado operativo"
        )
        for label, value in (
            ("Todos los estados", ""),
            ("Requiere atención", "attention"),
            ("En curso", "active"),
            ("Listas / ventana", "ready"),
            ("Programadas", "scheduled"),
            ("Pausadas", "paused"),
        ):
            self.automation_state_filter.addItem(label, value)
        self.automation_state_filter.setMaximumWidth(190)
        self.automation_state_filter.currentIndexChanged.connect(
            lambda index: self._automation_refresh_timer.start()
        )
        tools.addWidget(self.automation_state_filter)
        self.automation_dsn_filter = KeeperComboBox()
        self.automation_dsn_filter.setToolTip(
            "Filtrar candidatas por su conexión ODBC de origen"
        )
        self.automation_dsn_filter.addItem("Todas las conexiones", "")
        self.automation_dsn_filter.setMaximumWidth(220)
        self.automation_dsn_filter.currentIndexChanged.connect(
            lambda index: self._automation_refresh_timer.start()
        )
        tools.addWidget(self.automation_dsn_filter)
        manage_button = QPushButton("Gestionar estrellas")
        manage_button.clicked.connect(lambda checked=False: self._navigate(0))
        tools.addWidget(manage_button)
        self.automation_open_button = QPushButton("Abrir en Tablas")
        self.automation_open_button.setEnabled(False)
        self.automation_open_button.clicked.connect(
            self._open_selected_automation_context
        )
        self.automation_edit_button = QPushButton("Editar regla")
        self.automation_edit_button.setProperty("primary", True)
        self.automation_edit_button.setEnabled(False)
        self.automation_edit_button.clicked.connect(
            self._edit_selected_automation_candidate
        )
        tools.addWidget(self.automation_open_button)
        tools.addWidget(self.automation_edit_button)
        layout.addLayout(tools)

        self.automation_empty_hint = QLabel()
        self.automation_empty_hint.setObjectName("AutomationEmptyHint")
        self.automation_empty_hint.setWordWrap(True)
        self.automation_empty_hint.hide()
        layout.addWidget(self.automation_empty_hint)

        self.automation_table = QTableWidget(0, 9)
        self.automation_table.setObjectName("AutomationTable")
        self.automation_table.setHorizontalHeaderLabels(
            (
                "",
                "Conexión ODBC",
                "Tabla",
                "Dueño",
                "Regla",
                "Próxima ejecución",
                "Edad",
                "Estado",
                "Detalle / bloqueo",
            )
        )
        self.automation_table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.automation_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.automation_table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.automation_table.setAlternatingRowColors(True)
        self.automation_table.setShowGrid(False)
        self.automation_table.setIconSize(QSize(24, 24))
        self.automation_table.verticalHeader().setVisible(False)
        self.automation_table.verticalHeader().setDefaultSectionSize(36)
        automation_header = self.automation_table.horizontalHeader()
        automation_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.automation_table.setColumnWidth(0, 42)
        automation_header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for column in (1, 3, 4, 5, 6, 7):
            automation_header.setSectionResizeMode(
                column, QHeaderView.ResizeMode.ResizeToContents
            )
        automation_header.setSectionResizeMode(8, QHeaderView.ResizeMode.Stretch)
        self.automation_table.setSortingEnabled(True)
        automation_header.setSortIndicatorShown(True)
        automation_header.setSectionsClickable(True)
        automation_header.setSortIndicator(7, Qt.SortOrder.DescendingOrder)
        self.automation_table.itemSelectionChanged.connect(
            self._automation_selection_changed
        )
        self.automation_table.cellDoubleClicked.connect(
            self._automation_table_double_clicked
        )
        layout.addWidget(self.automation_table, 1)
        return page

    def _build_terminal(self) -> QWidget:
        frame = QFrame()
        frame.setObjectName("TerminalHeader")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        header = QWidget()
        header.setObjectName("TerminalHeader")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(12, 4, 8, 4)
        header_layout.setSpacing(6)
        title = QLabel("●  TERMINAL")
        title.setObjectName("TerminalTitle")
        title.setToolTip("Terminal de ejecución auditable")
        header_layout.addWidget(title)
        self.terminal_level_filter = KeeperComboBox(dark_popup=True)
        self.terminal_level_filter.view().setObjectName("TerminalLevelPopup")
        self.terminal_level_filter.view().setStyleSheet(
            "QAbstractItemView { background:#0B1927; color:#E5EFF4; "
            "border:1px solid #31536B; outline:0; }"
            "QAbstractItemView::item { min-height:29px; padding:4px 9px; "
            "background:#0B1927; color:#E5EFF4; }"
            "QAbstractItemView::item:selected { background:#176078; color:#FFFFFF; }"
        )
        for label, value in (
            ("Todos", ""),
            ("Info", "INFO"),
            ("Correctos", "SUCCESS"),
            ("Alertas", "WARNING"),
            ("Errores", "ERROR"),
            ("SQL", "SQL"),
        ):
            self.terminal_level_filter.addItem(label, value)
            item_index = self.terminal_level_filter.count() - 1
            # Some corporate Windows palettes override popup text colours
            # after the application stylesheet is applied.  Persist the
            # foreground/background roles in the model as a second line of
            # defence so every level remains readable.
            self.terminal_level_filter.setItemData(
                item_index,
                QBrush(QColor("#E5EFF4")),
                Qt.ItemDataRole.ForegroundRole,
            )
            self.terminal_level_filter.setItemData(
                item_index,
                QBrush(QColor("#0B1927")),
                Qt.ItemDataRole.BackgroundRole,
            )
        self.terminal_level_filter.setFixedWidth(88)
        self.terminal_level_filter.currentIndexChanged.connect(self._render_terminal)
        header_layout.addWidget(self.terminal_level_filter)
        self.terminal_search_button = QPushButton("⌕")
        self.terminal_search_button.setFixedSize(30, 27)
        self.terminal_search_button.setToolTip("Mostrar búsqueda en la terminal")
        self.terminal_search_button.clicked.connect(self._toggle_terminal_search)
        header_layout.addWidget(self.terminal_search_button)
        self.terminal_search = QLineEdit()
        self.terminal_search.setPlaceholderText("Buscar en terminal…")
        self.terminal_search.setClearButtonEnabled(True)
        self.terminal_search.setMaximumWidth(155)
        self.terminal_search.hide()
        self._terminal_filter_timer = QTimer(self)
        self._terminal_filter_timer.setSingleShot(True)
        self._terminal_filter_timer.setInterval(140)
        self._terminal_filter_timer.timeout.connect(self._render_terminal)
        self.terminal_search.textChanged.connect(self._terminal_search_changed)
        header_layout.addWidget(self.terminal_search)
        self.terminal_show_sql = QPushButton("SQL")
        self.terminal_show_sql.setCheckable(True)
        self.terminal_show_sql.setProperty("terminalOption", True)
        self.terminal_show_sql.setFixedHeight(27)
        self.terminal_show_sql.setToolTip("Mostrar u ocultar las sentencias SQL")
        self.terminal_show_sql.setChecked(False)
        self.terminal_show_sql.toggled.connect(self._render_terminal)
        header_layout.addWidget(self.terminal_show_sql)
        self.terminal_show_details = QPushButton("Detalles")
        self.terminal_show_details.setCheckable(True)
        self.terminal_show_details.setProperty("terminalOption", True)
        self.terminal_show_details.setFixedHeight(27)
        self.terminal_show_details.setToolTip(
            "Mostrar u ocultar los detalles técnicos de cada evento"
        )
        self.terminal_show_details.toggled.connect(self._render_terminal)
        header_layout.addWidget(self.terminal_show_details)
        header_layout.addStretch(1)
        self.terminal_live_label = QLabel("PINNED · IDLE")
        self.terminal_live_label.setObjectName("TerminalLive")
        header_layout.addWidget(self.terminal_live_label)
        self.terminal_visibility_button = QPushButton("▾  Ocultar")
        self.terminal_visibility_button.setFixedHeight(27)
        self.terminal_visibility_button.setToolTip(
            "Ocultar la consola y dejar todo el espacio al contenido (Ctrl+J)"
        )
        self.terminal_visibility_button.clicked.connect(
            self._toggle_terminal_visibility
        )
        header_layout.addWidget(self.terminal_visibility_button)
        self.terminal_fullscreen_button = QPushButton("⛶  Expandir")
        self.terminal_fullscreen_button.setFixedHeight(27)
        self.terminal_fullscreen_button.setMinimumWidth(88)
        self.terminal_fullscreen_button.setToolTip(
            "Expandir la terminal sobre toda la pantalla (F11). Esc para volver."
        )
        self.terminal_fullscreen_button.clicked.connect(
            self._toggle_terminal_fullscreen
        )
        header_layout.addWidget(self.terminal_fullscreen_button)
        copy = QPushButton("Copiar")
        copy.setFixedHeight(27)
        copy.setToolTip("Copiar la línea o selección actual")
        copy.clicked.connect(self._copy_terminal_selection)
        header_layout.addWidget(copy)
        export = QPushButton("Descargar")
        export.setFixedHeight(27)
        export.clicked.connect(self._export_terminal)
        header_layout.addWidget(export)
        clear = QPushButton("Limpiar")
        clear.setFixedHeight(27)
        clear.setToolTip("Limpiar únicamente la vista de la terminal")
        clear.clicked.connect(self._clear_terminal_view)
        header_layout.addWidget(clear)
        layout.addWidget(header)
        progress_row = QWidget()
        progress_row.setObjectName("TerminalProgress")
        progress_layout = QHBoxLayout(progress_row)
        progress_layout.setContentsMargins(14, 5, 14, 7)
        progress_layout.setSpacing(9)
        self.table_progress_label = QLabel("Sin proceso activo")
        self.table_progress_label.setMinimumWidth(260)
        self.table_progress_label.setObjectName("ProgressLabel")
        progress_layout.addWidget(self.table_progress_label, 1)
        self.elapsed_time_label = QLabel("TRANSCURRIDO  00:00:00")
        self.elapsed_time_label.setObjectName("ElapsedTimeLabel")
        self.elapsed_time_label.setMinimumWidth(158)
        self.elapsed_time_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        progress_layout.addWidget(self.elapsed_time_label)
        self.table_progress = QProgressBar()
        self.table_progress.setObjectName("TerminalTableProgress")
        self.table_progress.setFixedSize(160, 26)
        self.table_progress.setRange(0, 1)
        self.table_progress.setValue(0)
        self.table_progress.setFormat("TABLA   %p%")
        progress_layout.addWidget(self.table_progress)
        self.batch_progress = QProgressBar()
        self.batch_progress.setObjectName("TerminalBatchProgress")
        self.batch_progress.setFixedSize(250, 26)
        self.batch_progress.setRange(0, 1)
        self.batch_progress.setValue(0)
        self.batch_progress.setFormat("LOTE   %v/%m   %p%")
        progress_layout.addWidget(self.batch_progress)
        layout.addWidget(progress_row)
        self.execution_timeline = ExecutionTimeline()
        self.execution_timeline.setObjectName("ExecutionTimeline")
        layout.addWidget(self.execution_timeline)
        self.terminal = QTextEdit()
        self.terminal.setObjectName("Terminal")
        self.terminal.setReadOnly(True)
        self.terminal.setAcceptRichText(True)
        layout.addWidget(self.terminal, 1)
        return frame

    def _toggle_terminal_search(self) -> None:
        visible = not self.terminal_search.isVisible()
        self.terminal_search.setVisible(visible)
        self.terminal_search_button.setText("×" if visible else "⌕")
        self.terminal_search_button.setToolTip(
            "Ocultar búsqueda en la terminal"
            if visible
            else "Mostrar búsqueda en la terminal"
        )
        if visible:
            self.terminal_search.setFocus()
            self.terminal_search.selectAll()

    def _toggle_terminal_fullscreen(self) -> None:
        if self._terminal_expanded:
            self._restore_terminal_workspace()
            return
        self._save_workspace_preferences()
        self._terminal_was_visible_before_expand = self._terminal_content_visible()
        if not self._terminal_was_visible_before_expand:
            self.terminal_frame.show()
            self.main_splitter.setSizes(self._terminal_visible_sizes)
        self._terminal_expanded = True
        self._terminal_splitter_sizes = self.main_splitter.sizes()
        self._terminal_previous_window_state = self.windowState()
        self.sidebar.hide()
        self.pages.hide()
        self.statusBar().hide()
        self.terminal_fullscreen_button.setText("↙  Volver")
        self.terminal_fullscreen_button.setToolTip(
            "Volver a tablas, navegación y terminal (F11 o Esc)."
        )
        self.showFullScreen()
        self.main_splitter.setSizes([0, max(1, self.height())])
        self.terminal.setFocus()

    def _restore_terminal_workspace(self) -> None:
        if not self._terminal_expanded:
            return
        self._terminal_expanded = False
        previous_state = self._terminal_previous_window_state
        self.sidebar.show()
        self.pages.show()
        self.statusBar().show()
        self.terminal_fullscreen_button.setText("⛶  Expandir")
        self.terminal_fullscreen_button.setToolTip(
            "Expandir la terminal sobre toda la pantalla (F11). Esc para volver."
        )
        if previous_state & Qt.WindowState.WindowFullScreen:
            self.showFullScreen()
        elif previous_state & Qt.WindowState.WindowMaximized:
            self.showMaximized()
        else:
            self.showNormal()
        sizes = self._terminal_splitter_sizes or self._terminal_visible_sizes

        def restore_splitter() -> None:
            self.main_splitter.setSizes(sizes)
            if not self._terminal_was_visible_before_expand:
                self.terminal_frame.hide()
            self._sync_terminal_visibility_controls()

        QTimer.singleShot(0, restore_splitter)

    def _terminal_splitter_moved(self, *_args) -> None:
        if self._terminal_expanded or not self.terminal_frame.isVisible():
            return
        sizes = self.main_splitter.sizes()
        if len(sizes) >= 2 and sizes[1] > 0:
            self._terminal_visible_sizes = list(sizes)
        self._sync_terminal_visibility_controls()

    def _terminal_content_visible(self) -> bool:
        if not self.terminal_frame.isVisible():
            return False
        sizes = self.main_splitter.sizes()
        return len(sizes) >= 2 and sizes[1] > 0

    def _sync_terminal_visibility_controls(self) -> None:
        visible = self._terminal_content_visible()
        if hasattr(self, "footer_terminal_toggle"):
            self.footer_terminal_toggle.setText(
                "▾  Ocultar consola" if visible else "▴  Mostrar consola"
            )
        if hasattr(self, "terminal_visibility_button"):
            self.terminal_visibility_button.setText("▾  Ocultar")

    def _toggle_terminal_visibility(self) -> None:
        if self._terminal_expanded:
            self._restore_terminal_workspace()
            QTimer.singleShot(0, self._toggle_terminal_visibility)
            return
        if self._terminal_content_visible():
            sizes = self.main_splitter.sizes()
            if len(sizes) >= 2 and sizes[1] > 0:
                self._terminal_visible_sizes = list(sizes)
            self.terminal_frame.hide()
        else:
            self.terminal_frame.show()
            QTimer.singleShot(
                0, lambda: self.main_splitter.setSizes(self._terminal_visible_sizes)
            )
        self._sync_terminal_visibility_controls()

    def _build_tray(self) -> None:
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        menu = QMenu()
        open_action = QAction("Abrir Keeper", self)
        open_action.triggered.connect(self._restore_window)
        sync_action = QAction("Actualizar catálogo", self)
        sync_action.triggered.connect(
            lambda checked=False: self.refresh_catalog(
                self._active_owner, manual=True
            )
        )
        self.tray_open_risks_action = QAction("Abrir tablas en riesgo", self)
        self.tray_open_risks_action.setEnabled(False)
        self.tray_open_risks_action.triggered.connect(self._open_risky_tables)
        self.tray_snooze_action = QAction("Posponer recordatorios 1 hora", self)
        self.tray_snooze_action.setEnabled(False)
        self.tray_snooze_action.triggered.connect(self._snooze_reminders)
        self.tray_mute_action = QAction("No recordar hoy", self)
        self.tray_mute_action.setEnabled(False)
        self.tray_mute_action.triggered.connect(self._mute_reminders_today)
        quit_action = QAction("Cerrar Keeper", self)
        quit_action.triggered.connect(self._quit_application)
        menu.addAction(open_action)
        menu.addAction(sync_action)
        menu.addSeparator()
        menu.addAction(self.tray_open_risks_action)
        menu.addAction(self.tray_snooze_action)
        menu.addAction(self.tray_mute_action)
        menu.addSeparator()
        menu.addAction(quit_action)
        self.tray.setContextMenu(menu)
        self.tray.setToolTip("Keeper · Gobierno de tablas Impala · Clic derecho: opciones")
        self.tray.activated.connect(self._tray_activated)
        self.tray.messageClicked.connect(self._open_reminder_center)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()

    def complete_startup(self) -> None:
        """Finish non-critical initialization after the first window paint."""

        if self._startup_completed:
            return
        self._startup_completed = True
        if not self.runtime.dsn_discovery_complete:
            self._start_background_dsn_discovery()
        self._load_terminal_history()
        self._populate_owners(self.runtime.pc_username)
        self.refresh_views()
        if self.runtime.dsn_discovery_complete:
            self._start_scheduler()

    def _start_background_dsn_discovery(self) -> None:
        if self._dsn_discovery_worker is not None:
            return
        self.statusBar().showMessage("Detectando conexiones ODBC de Impala…")
        worker = FunctionWorker(discover_impala_dsns)
        worker.signals.result.connect(self._impala_dsns_discovered)
        worker.signals.error.connect(self._impala_dsn_discovery_failed)
        worker.signals.finished.connect(
            lambda: self._finish_impala_dsn_discovery(worker)
        )
        self._dsn_discovery_worker = worker
        self.thread_pool.start(worker)

    def _impala_dsns_discovered(self, candidates: object) -> None:
        previous_dsn = self.runtime.settings.impala.dsn.strip()
        try:
            self.runtime.complete_impala_dsn_discovery(candidates or ())
        except (OSError, TypeError, ValueError) as error:
            self._append_terminal(
                "ERROR",
                "ODBC",
                "No fue posible publicar la detección de DSN: {}".format(error),
            )
            return
        active_dsn = self.runtime.settings.impala.dsn.strip()
        self._sync_dsn = active_dsn
        self._populate_dsns()
        if not active_dsn and len(self.runtime.impala_dsns) > 1:
            message = (
                "Se detectaron varios DSN de Impala. Seleccione explícitamente "
                "uno en la barra lateral para continuar."
            )
            self._append_terminal("WARNING", "ODBC", message)
            self.statusBar().showMessage(
                "Seleccione el DSN de Impala que desea utilizar", 10_000
            )
        elif active_dsn:
            detected = {
                value.casefold() for value in self.runtime.impala_dsns
            }
            if active_dsn.casefold() in detected:
                self._append_terminal(
                    "INFO",
                    "ODBC",
                    "DSN activo detectado: {}".format(active_dsn),
                )
            elif detected:
                self._append_terminal(
                    "WARNING",
                    "ODBC",
                    "El DSN activo {} no aparece disponible; Keeper conservará "
                    "su perfil sin reemplazarlo por otra conexión".format(active_dsn),
                )
            else:
                self._append_terminal(
                    "WARNING",
                    "ODBC",
                    "Windows no informó DSN de Impala; se conserva el perfil {} "
                    "para permitir la validación directa".format(active_dsn),
                )
            if active_dsn.casefold() != previous_dsn.casefold():
                self._populate_owners(self.runtime.pc_username)
        else:
            self._append_terminal(
                "WARNING",
                "ODBC",
                "No se detectaron conexiones ODBC de Impala",
            )
        self.refresh_views()

    def _impala_dsn_discovery_failed(self, trace: str) -> None:
        try:
            self.runtime.complete_impala_dsn_discovery(())
        except (OSError, TypeError, ValueError):
            self.runtime.dsn_discovery_complete = True
        self._append_terminal(
            "WARNING",
            "ODBC",
            "La detección de conexiones terminó con error: {}".format(
                technical_summary(trace)
            ),
        )
        self._populate_dsns()
        self.refresh_views()

    def _finish_impala_dsn_discovery(self, worker: FunctionWorker) -> None:
        if self._dsn_discovery_worker is worker:
            self._dsn_discovery_worker = None
        self._start_scheduler()

    def refresh_views(self) -> None:
        self._refresh_mode_status()
        self._refresh_last_refresh()
        self._refresh_automatic_policy_button()
        self._refresh_table()
        self._refresh_queue()
        self._refresh_history()
        self._refresh_reminders()
        self._refresh_automation_center()

    def _populate_dsns(self) -> None:
        current = self.runtime.settings.impala.dsn.strip()
        candidates = list(self.runtime.impala_dsns)
        known_keys = {candidate.casefold() for candidate in candidates}
        for profile in self.runtime.settings.dsn_profiles:
            profile_dsn = profile.dsn.strip()
            if profile_dsn and profile_dsn.casefold() not in known_keys:
                candidates.append(profile_dsn)
                known_keys.add(profile_dsn.casefold())
        for automatic_candidate in (
            self.runtime.settings.automatic_recreation.candidates
        ):
            candidate_dsn = automatic_candidate.dsn.strip()
            if candidate_dsn and candidate_dsn.casefold() not in known_keys:
                candidates.append(candidate_dsn)
                known_keys.add(candidate_dsn.casefold())
        if current and current.casefold() not in {
            candidate.casefold() for candidate in candidates
        }:
            candidates.append(current)
        candidates.sort(key=str.casefold)
        self.dsn_combo.blockSignals(True)
        self.dsn_combo.clear()
        if candidates:
            if not current:
                self.dsn_combo.addItem("Seleccione un DSN…", "")
            for dsn in candidates:
                self.dsn_combo.addItem(dsn, dsn)
            index = self.dsn_combo.findData(current)
            self.dsn_combo.setCurrentIndex(index if index >= 0 else 0)
        else:
            self.dsn_combo.addItem("Sin DSN de Impala", "")
        self.dsn_combo.setEnabled(
            self.runtime.dsn_discovery_complete
            and bool(candidates)
            and not self._busy
            and not self._queue_workers
        )
        self.dsn_combo.blockSignals(False)

    def _dsn_selected(self, index: int) -> None:
        selected = str(self.dsn_combo.itemData(index) or "").strip()
        current = self.runtime.settings.impala.dsn.strip()
        counts = self.operation_queue.counts()
        active_jobs = (
            counts.get("pending", 0)
            + counts.get("running", 0)
            + counts.get("canceling", 0)
        )
        if self._busy or self._queue_workers or active_jobs:
            self.statusBar().showMessage(
                "El DSN no puede cambiar mientras haya trabajos activos o pendientes",
                7000,
            )
            self._populate_dsns()
            return
        if not selected or selected.casefold() == current.casefold():
            self._populate_dsns()
            return
        had_profile = self.runtime.settings.profile_for_dsn(selected) is not None
        try:
            changed = self.runtime.select_impala_dsn(selected)
        except (OSError, TypeError, ValueError) as error:
            self._append_terminal("ERROR", "ODBC", str(error))
            QMessageBox.warning(self, "DSN no disponible", str(error))
            self._populate_dsns()
            return
        if not changed:
            return
        self._append_terminal(
            "SUCCESS",
            "ODBC",
            (
                "DSN activo cambiado a {}".format(selected)
                if had_profile
                else "DSN activo cambiado a {} · perfil base independiente creado"
                .format(selected)
            ),
        )
        # Hide the previous source immediately.  The newly selected DSN only
        # earns a visible catalog after its own query succeeds.
        self._populate_owners(self._active_owner)
        self.refresh_views()
        self.statusBar().showMessage(
            "{} {} con el usuario {}…".format(
                "Validando" if had_profile else "Preparando",
                selected,
                self._active_owner,
            )
        )
        # Selecting context is intentionally non-modal. A failed automatic
        # validation remains visible in the empty state, status bar and
        # terminal; only an explicit press on Sincronizar opens an error dialog.
        self.refresh_catalog(
            self._active_owner,
            manual=False,
            notify_failure=False,
        )

    def _refresh_temporary_database_input(self) -> None:
        if not hasattr(self, "temporary_database_input"):
            return
        value = (
            self.runtime.settings.impala.temporary_database.strip()
            or DEFAULT_TEMPORARY_DATABASE
        )
        self.temporary_database_input.blockSignals(True)
        self.temporary_database_input.setText(value)
        counts = self.operation_queue.counts()
        active_jobs = (
            counts.get("pending", 0)
            + counts.get("running", 0)
            + counts.get("canceling", 0)
        )
        self.temporary_database_input.setEnabled(
            not self._busy and not self._queue_workers and not active_jobs
        )
        self.temporary_database_input.blockSignals(False)

    def _temporary_database_edited(self) -> None:
        counts = self.operation_queue.counts()
        active_jobs = (
            counts.get("pending", 0)
            + counts.get("running", 0)
            + counts.get("canceling", 0)
        )
        if self._busy or self._queue_workers or active_jobs:
            self._refresh_temporary_database_input()
            self.statusBar().showMessage(
                "La zona temporal no puede cambiar mientras haya trabajos activos o pendientes",
                7000,
            )
            return
        previous = (
            self.runtime.settings.impala.temporary_database.strip()
            or DEFAULT_TEMPORARY_DATABASE
        )
        try:
            selected = self.runtime.select_temporary_database(
                self.temporary_database_input.text()
            )
        except (OSError, TypeError, ValueError) as error:
            self._append_terminal("ERROR", "Configuración", str(error))
            QMessageBox.warning(self, "Zona temporal no válida", str(error))
            self._refresh_temporary_database_input()
            return
        self._refresh_temporary_database_input()
        if selected == previous:
            return
        self._append_terminal(
            "SUCCESS",
            "Configuración",
            "Zona temporal configurada: {}".format(selected),
        )
        self.statusBar().showMessage(
            "Las nuevas recreaciones usarán la zona temporal {}".format(selected),
            7000,
        )

    def _populate_owners(self, preferred: str = "") -> None:
        current = (preferred or self._active_owner).strip()
        owners_by_key = {}
        for raw_owner in self.runtime.catalog.owners(
            self.runtime.settings.impala.dsn
        ):
            clean_owner = raw_owner.strip()
            if clean_owner:
                owners_by_key.setdefault(clean_owner.casefold(), clean_owner)
        owners = list(owners_by_key.values())
        if current and current.casefold() not in owners_by_key:
            owners.append(current)
        owners.sort(key=str.casefold)
        self.owner_combo.blockSignals(True)
        self.owner_combo.clear()
        for owner in owners:
            self.owner_combo.addItem(owner, owner)
        self.owner_combo.addItem("＋ Consultar otro usuario…", self.OTHER_USER)
        index = self.owner_combo.findData(current)
        self.owner_combo.setCurrentIndex(index if index >= 0 else 0)
        self.owner_combo.blockSignals(False)
        self._refresh_catalog_owner_label()

    def _refresh_catalog_owner_label(self) -> None:
        if not hasattr(self, "catalog_owner_label"):
            return
        owner = self._active_owner.strip() or self.runtime.pc_username
        self.catalog_owner_label.setText("DUEÑO · {}".format(owner))
        if owner.casefold() == self.runtime.pc_username.casefold():
            detail = "Usuario de red del equipo y dueño consultado: {}".format(owner)
        else:
            detail = (
                "Dueño consultado: {} · Usuario de red del equipo: {}".format(
                    owner, self.runtime.pc_username
                )
            )
        self.catalog_owner_label.setToolTip(detail)

    def _refresh_catalog_measurement_label(self) -> None:
        if not hasattr(self, "catalog_measurement_label"):
            return
        state, refresh = self._catalog_source_state()
        measured_at = str(refresh.get("measured_at") or "").strip()
        measurement_date = format_measurement_date(measured_at)
        if state in {"ready", "empty"} and measurement_date:
            text = "DATOS AL · {}".format(measurement_date)
            tone = "ready"
            tooltip = (
                "Fecha de medición central usada para calcular la edad y mostrar "
                "este catálogo: {}. No es la hora en que Keeper sincronizó."
                .format(measured_at.replace("T", " "))
            )
            age, limit = self.runtime.catalog_measurement_age(
                self.runtime.settings.impala.dsn, measured_at
            )
            if age is None or age > limit:
                tone = "stale"
                text = (
                    "{} · ATRASO {} d".format(measurement_date, age)
                    if age is not None
                    else "MEDICIÓN SIN VALIDAR"
                )
                tooltip += (
                    "\nAutomáticas en espera · tolerancia del DSN: {} días.".format(limit)
                )
        elif state == "syncing":
            text = "DATOS AL · CONSULTANDO…"
            tone = "syncing"
            tooltip = "Consultando la fecha de medición del DSN activo."
        elif state == "failed":
            text = "DATOS AL · SIN VALIDAR"
            tone = "unavailable"
            tooltip = (
                "No hay información validada visible para este usuario y DSN."
            )
        else:
            text = "DATOS AL · —"
            tone = "unavailable"
            tooltip = "Sin una fecha de medición validada para el contexto actual."
        self.catalog_measurement_label.setText(text)
        self.catalog_measurement_label.setToolTip(tooltip)
        if self.catalog_measurement_label.property("tone") != tone:
            self.catalog_measurement_label.setProperty("tone", tone)
            self.catalog_measurement_label.style().unpolish(self.catalog_measurement_label)
            self.catalog_measurement_label.style().polish(self.catalog_measurement_label)

    def _set_catalog_filter(self, filter_key: str) -> None:
        self._catalog_filter = filter_key
        self.metric_soon[0].setChecked(filter_key == "plan")
        self.metric_stats[0].setChecked(filter_key == "stats")
        self._refresh_table()

    def _visible_entries(self, entries: List[CatalogEntry]) -> List[CatalogEntry]:
        if self._catalog_filter == "plan":
            start = self.runtime.settings.risk_window_start_day
            entries = [entry for entry in entries if 10 <= entry.age_days < start]
        elif self._catalog_filter == "stats":
            entries = [entry for entry in entries if entry.stats_state != "current"]
        search = self.search.text().strip().casefold()
        if search:
            entries = [entry for entry in entries if search in entry.table_name.casefold()]
        return entries

    def _owner_entries(self) -> List[CatalogEntry]:
        """Return the complete active-owner catalog, independent of UI filters."""
        owner = self._active_owner.strip()
        if not owner:
            return []
        try:
            return self.runtime.catalog.list_for_owner(
                owner,
                self.runtime.settings.impala.dsn,
            )
        except InvalidIdentifierError:
            return []

    def _catalog_source_state(self, owner: Optional[str] = None) -> tuple[str, dict]:
        """Describe whether the active owner/DSN has a trustworthy snapshot."""
        scoped_owner = (owner or self._active_owner).strip()
        dsn = self.runtime.settings.impala.dsn.strip()
        if not dsn:
            return "no_dsn", {}
        if (
            self._catalog_sync_in_progress
            and scoped_owner.casefold() == self._sync_owner.casefold()
            and dsn.casefold() == self._sync_dsn.casefold()
        ):
            return "syncing", {}
        refresh = self.runtime.catalog.last_refresh(
            scoped_owner, self.runtime.settings.impala.dsn
        ) or {}
        if not refresh:
            return "unverified", refresh
        expected = dsn.casefold()
        snapshot_dsn = str(refresh.get("snapshot_dsn") or "").strip().casefold()
        checked_dsn = str(refresh.get("checked_dsn") or "").strip().casefold()
        if refresh.get("status") == "unavailable" and checked_dsn == expected:
            return "failed", refresh
        if snapshot_dsn != expected:
            return "mismatch", refresh
        if int(refresh.get("row_count") or 0) == 0:
            return "empty", refresh
        return "ready", refresh

    def _show_catalog_source_state(self, state: str) -> None:
        if not hasattr(self, "catalog_stack"):
            return
        dsn = self.runtime.settings.impala.dsn.strip() or "sin configurar"
        owner = self._active_owner.strip() or self.runtime.pc_username
        self.catalog_empty_context.setText(
            "DSN ODBC · {}    |    USUARIO · {}".format(dsn, owner)
        )
        if state == "no_dsn":
            if len(self.runtime.impala_dsns) > 1:
                title = "Seleccione el DSN ODBC de Impala"
                detail = (
                    "Keeper encontró varias conexiones y no elegirá un entorno por "
                    "usted. Seleccione el DSN correcto en la barra lateral para "
                    "habilitar la sincronización y las operaciones."
                )
            else:
                title = "No hay un DSN ODBC de Impala configurado"
                detail = (
                    "Keeper no mostrará información hasta que detecte una conexión de "
                    "Impala válida."
                )
        elif state == "failed":
            title = "Sin información para el DSN {}".format(dsn)
            detail = (
                "Keeper no pudo conectar o consultar este DSN. La lista se mantiene "
                "vacía para no confundirla con un snapshot de otra conexión."
            )
        elif state == "empty":
            title = "No se encontraron tablas para este usuario"
            detail = (
                "El DSN {} respondió correctamente, pero la carga central no devolvió "
                "tablas cuyo autor sea {}."
            ).format(dsn, owner)
        else:
            title = "Sin información para el DSN {}".format(dsn)
            detail = (
                "Todavía no existe un snapshot validado para esta combinación de "
                "usuario y DSN. Sincronice Impala para consultar la fuente correcta."
            )
        self.catalog_empty_title.setText(title)
        self.catalog_empty_detail.setText(detail)
        self.catalog_stack.setCurrentWidget(self.catalog_empty_state)

    def _show_catalog_syncing_state(
        self,
        owner: Optional[str] = None,
        *,
        reset: bool = False,
    ) -> None:
        if not hasattr(self, "catalog_stack"):
            return
        dsn = self.runtime.settings.impala.dsn.strip() or "sin configurar"
        scoped_owner = (owner or self._sync_owner or self._active_owner).strip()
        self.catalog_sync_context.setText(
            "DSN ODBC · {}    |    USUARIO · {}".format(dsn, scoped_owner)
        )
        if reset:
            total = max(1, len(timeline_stages("catalog_sync")))
            self.catalog_sync_progress.setRange(0, total)
            self.catalog_sync_progress.setValue(0)
            self.catalog_sync_detail.setText(
                "Preparando una vista actualizada de tus tablas. Puedes seguir "
                "consultando la terminal mientras finaliza."
            )
            self.table_progress.setRange(0, total)
            self.table_progress.setValue(0)
            self.table_progress.setFormat("SINCRONIZACIÓN   %p%")
            self.batch_progress.setRange(0, total)
            self.batch_progress.setValue(0)
            self.batch_progress.setFormat("SINCRONIZACIÓN   %p%")
            self.table_progress_label.setText(
                "Preparando sincronización con Impala"
            )
        self.catalog_stack.setCurrentWidget(self.catalog_sync_state)

    def _owner_selected(self, index: int) -> None:
        selected = str(self.owner_combo.itemData(index) or "").strip()
        if selected == self.OTHER_USER:
            selected, accepted = QInputDialog.getText(
                self,
                "Consultar otro usuario",
                "Nombre de usuario en la tabla central de Impala:",
            )
            selected = selected.strip()
            if not accepted or not selected:
                self._populate_owners(self._active_owner)
                return
        if not selected:
            self._populate_owners(self._active_owner)
            return
        try:
            self.runtime.catalog.list_for_owner(
                selected,
                self.runtime.settings.impala.dsn,
            )
        except (InvalidIdentifierError, OSError, ValueError) as error:
            self._append_terminal("ERROR", "Usuario", str(error))
            QMessageBox.warning(self, "Usuario no válido", str(error))
            self._populate_owners(self._active_owner)
            return
        self._active_owner = selected
        self._populate_owners(selected)
        self.refresh_views()
        self._append_terminal(
            "INFO", "Usuario", "Consultando las tablas de {} en Impala".format(selected)
        )
        self.statusBar().showMessage(
            "Usuario activo: {}".format(selected), 4500
        )
        self.refresh_catalog(selected, manual=True)

    def _classify_entry(self, entry: CatalogEntry):
        return classify_entry(
            entry,
            self.runtime.settings.risk_window_start_day,
            self.runtime.settings.risk_window_end_day,
        )

    def _automatic_candidate_for(
        self,
        table_name: str,
        source_dsn: str = "",
    ) -> Optional[AutomaticRecreationCandidate]:
        table_key = str(table_name or "").strip().casefold()
        dsn_key = str(
            source_dsn or self.runtime.settings.impala.dsn
        ).strip().casefold()
        return next(
            (
                candidate
                for candidate in self.runtime.settings.automatic_recreation.candidates
                if candidate.dsn.casefold() == dsn_key
                and candidate.table_name.casefold() == table_key
            ),
            None,
        )

    def _automatic_candidate_summary(
        self,
        candidate: AutomaticRecreationCandidate,
    ) -> str:
        policy = self.runtime.settings.automation_for_dsn(candidate.dsn)
        if candidate.trigger_type == "date":
            try:
                target = date.fromisoformat(candidate.target_date).strftime("%d/%m/%Y")
            except ValueError:
                target = candidate.target_date or "fecha no válida"
            summary = "Fecha concreta · {}".format(target)
        else:
            summary = "Umbral del DSN · {} días".format(policy.threshold_days)
        if candidate.last_enqueued_slot:
            outcome = {
                "queued": "en cola",
                "succeeded": "ciclo correcto",
                "failed": "último intento fallido",
                "canceled": "último intento cancelado",
                "interrupted": "ciclo interrumpido",
                "recovery_required": "requiere recuperación",
                "rolled_back": "ciclo revertido",
            }.get(candidate.last_outcome, "ciclo cerrado")
            summary += " · " + outcome
        if not policy.enabled:
            summary += " · automatización pausada"
        return summary

    def _automatic_maintenance_summary(self, source_dsn: str = "") -> str:
        selected_dsn = source_dsn or self.runtime.settings.impala.dsn
        policy = self.runtime.settings.automation_for_dsn(selected_dsn)
        if not policy.maintenance_window_enabled:
            return "sin restricción horaria"
        if policy.maintenance_weekdays == list(range(7)):
            days = "todos los días"
        else:
            labels = ("L", "M", "X", "J", "V", "S", "D")
            days = ", ".join(labels[index] for index in policy.maintenance_weekdays)
        return "{} · {}–{}".format(
            days,
            policy.maintenance_window_start,
            policy.maintenance_window_end,
        )

    def _set_automatic_star(
        self,
        item: QTableWidgetItem,
        entry: CatalogEntry,
        candidate: Optional[AutomaticRecreationCandidate],
    ) -> None:
        active = candidate is not None
        item.setData(_SORT_ROLE, 1 if active else 0)
        item.setText("")
        item.setIcon(_automatic_star_icon(active))
        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        if candidate is None:
            item.setToolTip(
                "Sin automatización · pulsa la silueta para marcar {} como candidata"
                .format(entry.table_name)
            )
        else:
            item.setToolTip(
                "Candidata automática · {}\nPulsa para editar la regla o quitar la estrella."
                .format(self._automatic_candidate_summary(candidate))
            )

    def _refresh_automatic_policy_button(self) -> None:
        if not hasattr(self, "automatic_policy_button"):
            return
        policy = self.runtime.settings.automatic_recreation
        active_dsn = self.runtime.settings.impala.dsn.strip().casefold()
        effective_policy = self.runtime.settings.automation_for_dsn(active_dsn)
        count = sum(
            1
            for candidate in policy.candidates
            if candidate.dsn.casefold() == active_dsn
        )
        if effective_policy.enabled:
            self.automatic_policy_button.setText(
                "★  Auto · {}".format(count)
            )
            active = True
            state = "activa"
        else:
            self.automatic_policy_button.setText(
                "☆  Auto · {}".format(count)
            )
            active = False
            state = (
                "pausada para este DSN"
                if policy.enabled
                else "pausada globalmente"
            )
        self.automatic_policy_button.setProperty("policyActive", active)
        self.automatic_policy_button.style().unpolish(
            self.automatic_policy_button
        )
        self.automatic_policy_button.style().polish(
            self.automatic_policy_button
        )
        self.automatic_policy_button.setToolTip(
            "Política {} · umbral del DSN: {} días · {} candidata(s) · {}"
            .format(
                state,
                effective_policy.threshold_days,
                count,
                self._automatic_maintenance_summary(active_dsn),
            )
        )

    def _edit_automatic_recreation_policy(self) -> None:
        policy = self.runtime.settings.automatic_recreation
        active_dsn = self.runtime.settings.impala.dsn.strip()
        profile = self.runtime.settings.profile_for_dsn(active_dsn)
        if profile is None:
            QMessageBox.warning(
                self, "Recreación automática", "Seleccione primero un DSN ODBC."
            )
            return
        dialog = AutomaticRecreationPolicyDialog(
            policy.enabled,
            profile.threshold_days,
            sum(1 for value in policy.candidates if value.dsn.casefold() == active_dsn.casefold()),
            profile.maintenance_window_enabled,
            profile.maintenance_window_start,
            profile.maintenance_window_end,
            profile.maintenance_weekdays,
            self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        previous = deepcopy(policy)
        previous_profile = deepcopy(profile)
        (
            policy.enabled,
            profile.threshold_days,
            profile.maintenance_window_enabled,
            profile.maintenance_window_start,
            profile.maintenance_window_end,
            profile.maintenance_weekdays,
        ) = dialog.values()
        try:
            self.runtime.update_settings(self.runtime.settings)
        except (OSError, TypeError, ValueError) as error:
            self.runtime.settings.automatic_recreation = previous
            profile_index = self.runtime.settings.dsn_profiles.index(profile)
            self.runtime.settings.dsn_profiles[profile_index] = previous_profile
            QMessageBox.warning(self, "Recreación automática", str(error))
            return
        self._append_terminal(
            "SUCCESS",
            "Automatización",
            "Política {} · umbral del DSN {} días · {} tabla(s) candidata(s) · {}".format(
                "activada" if policy.enabled else "pausada",
                profile.threshold_days,
                sum(1 for value in policy.candidates if value.dsn.casefold() == active_dsn.casefold()),
                self._automatic_maintenance_summary(active_dsn),
            ),
        )
        self._refresh_table()
        self._refresh_automatic_policy_button()
        self._refresh_automation_center()
        if policy.enabled:
            self._evaluate_due_automatic_recreations(datetime.now())

    def _edit_automatic_candidate(self, row: int) -> None:
        table_name = self._table_name_at_row(row)
        entry = self._entries_by_name.get(table_name)
        if entry is None:
            return
        self._edit_automatic_candidate_record(table_name, entry)

    def _edit_automatic_candidate_record(
        self,
        table_name: str,
        entry: Optional[CatalogEntry],
        *,
        source_dsn: str = "",
    ) -> None:
        candidate_dsn = str(
            source_dsn or self.runtime.settings.impala.dsn
        ).strip()
        if not candidate_dsn:
            QMessageBox.warning(
                self,
                "Recreación automática",
                "Seleccione y valide un DSN antes de programar esta tabla.",
            )
            return
        policy = self.runtime.settings.automatic_recreation
        existing = self._automatic_candidate_for(table_name, candidate_dsn)
        if entry is None and existing is None:
            return
        dialog = AutomaticRecreationCandidateDialog(
            table_name,
            self.runtime.settings.automation_for_dsn(candidate_dsn).threshold_days,
            existing,
            self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        previous = deepcopy(policy)
        candidates = [
            candidate
            for candidate in policy.candidates
            if not (
                candidate.dsn.casefold() == candidate_dsn.casefold()
                and candidate.table_name.casefold() == table_name.casefold()
            )
        ]
        if dialog.remove_requested:
            policy.candidates = candidates
            action = "Estrella retirada"
        else:
            trigger_type, target_date = dialog.values()
            candidates.append(
                AutomaticRecreationCandidate(
                    table_name=table_name,
                    owner=entry.owner if entry is not None else existing.owner,
                    dsn=candidate_dsn,
                    trigger_type=trigger_type,
                    target_date=target_date,
                    # Saving a rule is an explicit reprogramming action.
                    last_enqueued_slot="",
                )
            )
            policy.candidates = candidates
            if existing is None and not previous.candidates:
                policy.enabled = True
            action = "Estrella dorada activada"
        try:
            self.runtime.update_settings(
                self.runtime.settings,
                reprogrammed_automation_keys={(candidate_dsn, table_name)},
            )
        except (OSError, TypeError, ValueError) as error:
            self.runtime.settings.automatic_recreation = previous
            QMessageBox.warning(self, "Recreación automática", str(error))
            return
        self._append_terminal(
            "SUCCESS",
            table_name,
            "{} para recreación automática{}".format(
                action,
                (
                    " · {}".format(
                        self._automatic_candidate_summary(
                            self._automatic_candidate_for(table_name, candidate_dsn)
                        )
                    )
                    if not dialog.remove_requested
                    else ""
                ),
            ),
        )
        self._refresh_table()
        self._refresh_automatic_policy_button()
        self._refresh_automation_center()
        if policy.enabled and not dialog.remove_requested:
            self._evaluate_due_automatic_recreations(datetime.now())

    def _catalog_entry_for_automatic_candidate(
        self,
        candidate: AutomaticRecreationCandidate,
    ) -> Optional[CatalogEntry]:
        candidate_dsn = candidate.dsn.strip()
        owners = [candidate.owner]
        owners.extend(
            owner
            for owner in self.runtime.catalog.owners(candidate_dsn)
            if owner.casefold() != candidate.owner.casefold()
        )
        for owner in owners:
            try:
                entries = self.runtime.catalog.list_for_owner(owner, candidate_dsn)
            except (InvalidIdentifierError, OSError, ValueError):
                continue
            for entry in entries:
                if entry.table_name.casefold() == candidate.table_name.casefold():
                    return entry
        return None

    def _complete_automatic_recreation_cycle(
        self,
        table_name: str,
        *,
        source_dsn: str,
        explicit_slot: str = "",
        entry: Optional[CatalogEntry] = None,
        outcome: str = "",
        job_id: str = "",
    ) -> bool:
        if not source_dsn.strip():
            return False
        candidate = self._automatic_candidate_for(table_name, source_dsn)
        if candidate is None:
            return False
        profile = self.runtime.settings.profile_for_dsn(source_dsn)
        profile_now = (
            datetime.now(timezone_for_name(profile.timezone_name)).replace(
                tzinfo=None
            )
            if profile is not None
            else datetime.now()
        )
        slot = str(explicit_slot or "").removeprefix("pending:")
        if not slot:
            if candidate.trigger_type == "date":
                try:
                    target = date.fromisoformat(candidate.target_date)
                except ValueError:
                    return False
                if profile_now.date() >= target:
                    slot = "date:{}".format(target.isoformat())
            else:
                current_entry = entry or self._catalog_entry_for_automatic_candidate(
                    candidate
                )
                if current_entry is None:
                    return False
                decision = automatic_recreation_decision(
                    candidate,
                    current_entry,
                    self.runtime.settings.automation_for_dsn(
                        source_dsn
                    ).threshold_days,
                    profile_now.date(),
                )
                if decision.due:
                    slot = decision.slot
        if not slot:
            return False
        normalized_outcome = str(outcome or "").strip().lower()
        changed = candidate.last_enqueued_slot != slot
        candidate.last_enqueued_slot = slot
        if normalized_outcome and (
            candidate.last_outcome != normalized_outcome
            or candidate.last_job_id != str(job_id or "")
        ):
            candidate.last_outcome = normalized_outcome
            candidate.last_outcome_at = profile_now.isoformat(timespec="seconds")
            candidate.last_job_id = str(job_id or "")
            changed = True
        if not changed:
            return False
        try:
            self.runtime.settings = (
                self.runtime.settings_store.merge_automation_runtime(
                    self.runtime.settings
                )
            )
        except (OSError, TypeError, ValueError) as error:
            self._append_terminal(
                "ERROR",
                "Automatización",
                "No fue posible cerrar el ciclo automático de {}: {}".format(
                    table_name, error
                ),
            )
        return True

    def _complete_automatic_queue_item(
        self,
        item: QueueItem,
        *,
        outcome: str = "",
    ) -> bool:
        if item.operation != "recreate":
            return False
        slots = item.options.get("_automatic_slots") or {}
        slot = str(slots.get(item.entry.table_name.casefold()) or "")
        resolved_outcome = outcome or {
            "succeeded": "succeeded",
            "failed": "failed",
            "canceled": "canceled",
        }.get(item.status, "")
        return self._complete_automatic_recreation_cycle(
            item.entry.table_name,
            source_dsn=item.source_dsn,
            explicit_slot=slot,
            entry=item.entry,
            outcome=resolved_outcome,
            job_id=item.job_id,
        )

    def _automation_center_record(
        self,
        candidate: AutomaticRecreationCandidate,
        entry: Optional[CatalogEntry],
        queue_item: Optional[QueueItem],
        recovery: Optional[Dict[str, Any]],
        journal_job: Optional[Dict[str, Any]],
        now: datetime,
    ) -> Dict[str, Any]:
        profile = self.runtime.settings.profile_for_dsn(candidate.dsn)
        profile_timezone = (
            profile.timezone_name if profile is not None else "America/Bogota"
        )
        if profile is not None:
            now = datetime.now(timezone_for_name(profile_timezone)).replace(
                tzinfo=None
            )
        policy = self.runtime.settings.automation_for_dsn(candidate.dsn)
        window = automatic_maintenance_window(policy, now)

        def first_eligible_time(day: date) -> Optional[datetime]:
            baseline = datetime.combine(day, datetime.min.time())
            if not policy.maintenance_window_enabled:
                return baseline
            projected_window = automatic_maintenance_window(policy, baseline)
            return baseline if projected_window.open else projected_window.next_open

        if candidate.trigger_type == "date":
            try:
                target = date.fromisoformat(candidate.target_date)
                rule = "Fecha · {}".format(target.strftime("%d/%m/%Y"))
            except ValueError:
                target = None
                rule = "Fecha no válida"
        else:
            target = None
            rule = "Edad ≥ {} días".format(policy.threshold_days)

        decision = (
            automatic_recreation_decision(
                candidate,
                entry,
                policy.threshold_days,
                now.date(),
            )
            if entry is not None
            else None
        )
        next_sort = "9999-12-31T23:59:59"
        if candidate.trigger_type == "date":
            expected_slot = "date:{}".format(candidate.target_date)
            date_attended = candidate.last_enqueued_slot.removeprefix(
                "pending:"
            ) == expected_slot
            if date_attended:
                next_execution = (
                    "Ciclo atendido"
                    if candidate.last_outcome == "succeeded"
                    else "Ciclo cerrado"
                )
            elif target is not None and target > now.date():
                eligible = first_eligible_time(target)
                if eligible is None:
                    next_execution = "Sin ventana disponible"
                elif policy.maintenance_window_enabled:
                    next_execution = eligible.strftime("%d/%m/%Y %H:%M")
                    next_sort = eligible.isoformat()
                else:
                    next_execution = target.strftime("%d/%m/%Y")
                    next_sort = eligible.isoformat()
            elif not policy.enabled:
                next_execution = "Al activar"
                next_sort = now.isoformat()
            elif window.open:
                next_execution = "Ahora"
                next_sort = now.isoformat()
            elif window.next_open is not None:
                next_execution = window.next_open.strftime("%d/%m/%Y %H:%M")
                next_sort = window.next_open.isoformat()
            else:
                next_execution = "Sin ventana disponible"
        elif entry is None:
            next_execution = "Pendiente de catálogo"
        elif decision is not None and decision.rearm:
            missing_days = max(0, policy.threshold_days - int(entry.age_days))
            projected = now.date() + timedelta(days=missing_days)
            eligible = first_eligible_time(projected)
            if eligible is None:
                next_execution = "Sin ventana disponible"
            else:
                next_execution = "Est. {}".format(
                    eligible.strftime(
                        "%d/%m/%Y %H:%M"
                        if policy.maintenance_window_enabled
                        else "%d/%m/%Y"
                    )
                )
                next_sort = eligible.isoformat()
        elif candidate.last_enqueued_slot:
            next_execution = "Esperando rejuvenecimiento"
        elif decision is not None and decision.due:
            if not policy.enabled:
                next_execution = "Al activar"
                next_sort = now.isoformat()
            elif window.open:
                next_execution = "Ahora"
                next_sort = now.isoformat()
            elif window.next_open is not None:
                next_execution = window.next_open.strftime("%d/%m/%Y %H:%M")
                next_sort = window.next_open.isoformat()
            else:
                next_execution = "Sin ventana disponible"
        else:
            missing_days = max(0, policy.threshold_days - int(entry.age_days))
            projected = now.date() + timedelta(days=missing_days)
            eligible = first_eligible_time(projected)
            if eligible is None:
                next_execution = "Sin ventana disponible"
            else:
                next_execution = "Est. {}".format(
                    eligible.strftime(
                        "%d/%m/%Y %H:%M"
                        if policy.maintenance_window_enabled
                        else "%d/%m/%Y"
                    )
                )
                next_sort = eligible.isoformat()

        state_key = "waiting"
        state = "En espera"
        detail = decision.description if decision is not None else "Sin señal de catálogo"
        current_slot = candidate.last_enqueued_slot.removeprefix("pending:")
        journal_slot = str(
            ((journal_job or {}).get("request") or {}).get("schedule_slot") or ""
        )
        journal_is_current = bool(current_slot and journal_slot == current_slot)
        journal_status = str((journal_job or {}).get("status") or "")
        if recovery is not None:
            state_key = "recovery"
            state = "Recuperación"
            detail = "Existe una recreación interrumpida en estado {}".format(
                str(recovery.get("state") or "pendiente")
            )
        elif queue_item is not None and queue_item.status in {
            "pending",
            "running",
            "canceling",
        }:
            state_key = queue_item.status
            state = {
                "pending": "En cola",
                "running": "Ejecutando",
                "canceling": "Cancelando",
            }[queue_item.status]
            source = (
                "automática"
                if queue_item.options.get("_automatic_recreation")
                else "manual"
            )
            detail = "Recreación {} · {}".format(source, queue_item.stage_label)
            if queue_item.status == "pending" and self.operation_queue.paused:
                detail += " · cola pausada"
        elif not self.runtime.dsn_is_available(candidate.dsn):
            state_key = "blocked"
            state = "Bloqueada"
            detail = (
                "El DSN {} no está disponible; Keeper no cambiará a otra conexión"
                .format(candidate.dsn)
            )
        elif entry is None:
            state_key = "blocked"
            state = "Bloqueada"
            detail = "La tabla no está disponible en un catálogo validado para este DSN"
        elif entry.local_state == "conflict":
            state_key = "blocked"
            state = "Bloqueada"
            detail = "Conflicto local pendiente de resolución"
        elif (
            queue_item is not None
            and queue_item.options.get("_automatic_recreation")
            and queue_item.status in {"failed", "canceled"}
        ):
            state_key = "review"
            state = "Revisión" if queue_item.status == "failed" else "Cancelada"
            detail = queue_item.error or (
                "El ciclo automático falló y puede reintentarse desde Cola"
                if queue_item.status == "failed"
                else "El ciclo automático fue cancelado antes de completarse"
            )
        elif (
            journal_is_current
            and journal_status
            in {
                "failed",
                "interrupted",
                "recovery_required",
                "rolled_back",
                "canceled",
            }
        ):
            state_key = "review"
            state = {
                "rolled_back": "Revertida",
                "canceled": "Cancelada",
            }.get(journal_status, "Revisión")
            detail = str(
                (journal_job or {}).get("error")
                or (
                    "El último ciclo fue revertido de forma segura"
                    if journal_status == "rolled_back"
                    else "La recuperación fue descartada por el usuario"
                    if journal_status == "canceled"
                    else "El último ciclo requiere revisión"
                )
            )
        elif candidate.last_outcome in {
            "failed",
            "canceled",
            "interrupted",
            "recovery_required",
            "rolled_back",
        }:
            state_key = "review"
            state = {
                "canceled": "Cancelada",
                "rolled_back": "Revertida",
            }.get(candidate.last_outcome, "Revisión")
            outcome_at = format_timezone_timestamp(
                candidate.last_outcome_at, profile_timezone
            )
            detail = {
                "failed": "El último intento de este ciclo falló",
                "canceled": "El último intento de este ciclo fue cancelado",
                "interrupted": "El último intento quedó interrumpido",
                "recovery_required": "El ciclo requiere recuperación",
                "rolled_back": "El ciclo fue revertido de forma segura",
            }[candidate.last_outcome]
            if outcome_at:
                detail += " · " + outcome_at
        elif not policy.enabled:
            state_key = "paused"
            state = "Pausada"
            detail = "La política global está pausada; la estrella se conserva"
        elif decision is not None and (decision.due or decision.rearm) and (
            issue := self.runtime.catalog_measurement_issue(candidate.dsn, entry.measured_at)
        ):
            state_key = "blocked"
            state = "Bloqueada"
            detail = issue
        else:
            if decision is not None and decision.due:
                if window.open:
                    state_key = "due"
                    state = "Lista ahora"
                    detail = decision.description
                else:
                    state_key = "window"
                    state = "Fuera de ventana"
                    detail = window.description
            elif candidate.last_enqueued_slot and not (
                decision is not None and decision.rearm
            ):
                state_key = "attended"
                state = "Ciclo atendido"
                if journal_is_current and journal_status == "succeeded":
                    finished_at = str(
                        (journal_job or {}).get("finished_at")
                        or (journal_job or {}).get("created_at")
                        or ""
                    )
                    finished_label = format_timezone_timestamp(
                        finished_at, profile_timezone
                    )
                    detail = "Último ciclo automático correcto{} · trabajo {}".format(
                        " · " + finished_label if finished_label else "",
                        str((journal_job or {}).get("id") or "")[:8],
                    )
                else:
                    detail = "Keeper ya cerró esta condición; no se duplicará"
                    outcome_at = format_timezone_timestamp(
                        candidate.last_outcome_at, profile_timezone
                    )
                    if outcome_at:
                        detail += " · " + outcome_at
            elif candidate.trigger_type == "date":
                state_key = "scheduled"
                state = "Programada"
                detail = decision.description if decision is not None else rule
            else:
                state_key = "waiting"
                state = "En espera"
                detail = decision.description if decision is not None else rule

        action_target = "table"
        if state_key in {"pending", "running", "canceling"}:
            action_target = "queue"
        elif state_key == "review":
            if queue_item is not None:
                action_target = "queue"
            elif journal_job is not None or candidate.last_job_id:
                action_target = "history"
        elif state_key == "recovery" or (
            state_key in {"attended", "paused"}
            and (journal_is_current or bool(candidate.last_job_id))
        ):
            action_target = "history"
        return {
            "candidate": candidate,
            "entry": entry,
            "rule": rule,
            "next_execution": next_execution,
            "next_sort": next_sort,
            "age": int(entry.age_days) if entry is not None else -1,
            "state_key": state_key,
            "state": state,
            "detail": detail,
            "action_target": action_target,
        }

    def _refresh_automation_center(self) -> None:
        if not hasattr(self, "automation_table"):
            return
        policy = self.runtime.settings.automatic_recreation
        now = datetime.now()
        candidates = sorted(
            policy.candidates,
            key=lambda value: (value.dsn.casefold(), value.table_name.casefold()),
        )
        candidate_dsns_by_key: Dict[str, str] = {}
        for candidate in candidates:
            candidate_dsns_by_key.setdefault(
                candidate.dsn.casefold(), candidate.dsn
            )
        candidate_dsns = sorted(candidate_dsns_by_key.values(), key=str.casefold)
        profile_policies = [
            self.runtime.settings.automation_for_dsn(source_dsn)
            for source_dsn in candidate_dsns
        ]
        profile_windows = [
            automatic_maintenance_window(value, now) for value in profile_policies
        ]
        any_window_open = any(value.open for value in profile_windows)
        next_profile_window = min(
            (
                value.next_open
                for value in profile_windows
                if value.next_open is not None
            ),
            default=None,
        )
        selected_dsn_filter = str(self.automation_dsn_filter.currentData() or "")
        self.automation_dsn_filter.blockSignals(True)
        self.automation_dsn_filter.clear()
        self.automation_dsn_filter.addItem("Todas las conexiones", "")
        for source_dsn in candidate_dsns:
            self.automation_dsn_filter.addItem(source_dsn, source_dsn)
        selected_dsn_index = self.automation_dsn_filter.findData(
            selected_dsn_filter
        )
        self.automation_dsn_filter.setCurrentIndex(
            selected_dsn_index if selected_dsn_index >= 0 else 0
        )
        self.automation_dsn_filter.blockSignals(False)

        entries_by_key: Dict[tuple[str, str], CatalogEntry] = {}
        for source_dsn in candidate_dsns:
            try:
                owners = self.runtime.catalog.owners(source_dsn)
            except (InvalidIdentifierError, OSError, ValueError, sqlite3.Error):
                owners = []
            for owner in owners:
                try:
                    for entry in self.runtime.catalog.list_for_owner(
                        owner, source_dsn
                    ):
                        entries_by_key[
                            (source_dsn.casefold(), entry.table_name.casefold())
                        ] = entry
                except (InvalidIdentifierError, OSError, ValueError, sqlite3.Error):
                    continue
        recoveries: Dict[tuple[str, str], Dict[str, Any]] = {}
        try:
            pending_recoveries = self.runtime.pending_recoveries()
        except (OSError, ValueError, sqlite3.Error):
            pending_recoveries = []
        for recovery in pending_recoveries:
            recovery_dsn = str(
                (recovery.get("request") or {}).get("source_dsn") or ""
            ).strip()
            table_key = str(recovery.get("table_name") or "").casefold()
            if recovery_dsn:
                recoveries[(recovery_dsn.casefold(), table_key)] = recovery
            else:
                # Legacy recovery rows without a DSN are intentionally
                # ambiguous and therefore block every matching candidate.
                for candidate in candidates:
                    if candidate.table_name.casefold() == table_key:
                        recoveries[(candidate.dsn.casefold(), table_key)] = recovery
        latest_queue: Dict[tuple[str, str], QueueItem] = {}
        for item in reversed(self.operation_queue.snapshot()):
            key = (item.source_dsn.casefold(), item.entry.table_name.casefold())
            if (
                item.operation == "recreate"
                and (
                    item.status in {"pending", "running", "canceling"}
                    or item.options.get("_automatic_recreation")
                )
                and key not in latest_queue
            ):
                latest_queue[key] = item
        latest_jobs: Dict[tuple[str, str], Dict[str, Any]] = {}
        for source_dsn in candidate_dsns:
            try:
                dsn_jobs = self.runtime.journal.latest_automatic_recreations(
                    source_dsn
                )
            except (OSError, ValueError, sqlite3.Error):
                continue
            for table_key, job in dsn_jobs.items():
                latest_jobs[(source_dsn.casefold(), table_key)] = job
        records = [
            self._automation_center_record(
                candidate,
                entries_by_key.get(
                    (candidate.dsn.casefold(), candidate.table_name.casefold())
                ),
                latest_queue.get(
                    (candidate.dsn.casefold(), candidate.table_name.casefold())
                ),
                recoveries.get(
                    (candidate.dsn.casefold(), candidate.table_name.casefold())
                ),
                latest_jobs.get(
                    (candidate.dsn.casefold(), candidate.table_name.casefold())
                ),
                now,
            )
            for candidate in candidates
        ]

        query = self.automation_search.text().strip().casefold()
        state_filter = str(self.automation_state_filter.currentData() or "")
        dsn_filter = str(self.automation_dsn_filter.currentData() or "").casefold()
        state_groups = {
            "attention": {"blocked", "review", "recovery"},
            "active": {"pending", "running", "canceling", "recovery"},
            "ready": {"due", "window"},
            "scheduled": {"scheduled", "waiting", "attended"},
            "paused": {"paused"},
        }
        visible_records = [
            record
            for record in records
            if (not dsn_filter or record["candidate"].dsn.casefold() == dsn_filter)
            and (
                not state_filter
                or record["state_key"] in state_groups.get(state_filter, set())
            )
            and (
                not query
                or query
                in " ".join(
                    (
                        record["candidate"].table_name,
                        record["candidate"].dsn,
                        record["candidate"].owner,
                        record["rule"],
                        record["state"],
                        record["detail"],
                    )
                ).casefold()
            )
        ]
        selected_key = self._selected_automation_key()
        scroll_position = self.automation_table.verticalScrollBar().value()
        sort_column = self.automation_table.horizontalHeader().sortIndicatorSection()
        sort_order = self.automation_table.horizontalHeader().sortIndicatorOrder()
        sorting_enabled = self.automation_table.isSortingEnabled()
        self.automation_table.blockSignals(True)
        self.automation_table.setSortingEnabled(False)
        self.automation_table.setRowCount(len(visible_records))
        state_order = {
            "blocked": 9,
            "review": 8,
            "recovery": 7,
            "running": 6,
            "canceling": 6,
            "pending": 5,
            "due": 4,
            "window": 3,
            "scheduled": 2,
            "waiting": 1,
            "attended": 0,
            "paused": -1,
        }
        state_colors = {
            "blocked": "#805AD5",
            "review": "#C43E38",
            "recovery": "#805AD5",
            "running": "#087B91",
            "canceling": "#B87900",
            "pending": "#087B91",
            "due": "#D34F45",
            "window": "#B87900",
            "scheduled": "#356AA0",
            "waiting": "#526B76",
            "attended": "#178A68",
            "paused": "#7B8990",
        }
        for row, record in enumerate(visible_records):
            candidate = record["candidate"]
            star = SortableTableItem("", 1)
            star.setIcon(_automatic_star_icon(True))
            star.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            star.setToolTip(self._automatic_candidate_summary(candidate))
            self.automation_table.setItem(row, 0, star)
            values = (
                candidate.dsn,
                candidate.table_name,
                record["entry"].owner if record["entry"] is not None else candidate.owner,
                record["rule"],
                record["next_execution"],
                "{} días".format(record["age"]) if record["age"] >= 0 else "—",
                record["state"],
                record["detail"],
            )
            sort_values = (
                candidate.dsn.casefold(),
                candidate.table_name.casefold(),
                (record["entry"].owner if record["entry"] is not None else candidate.owner).casefold(),
                record["rule"].casefold(),
                record["next_sort"],
                record["age"],
                state_order.get(record["state_key"], 0),
                record["detail"].casefold(),
            )
            for column, (value, sort_value) in enumerate(
                zip(values, sort_values), start=1
            ):
                item = SortableTableItem(value, sort_value)
                item.setToolTip(str(value))
                if column == 2:
                    item.setData(_TABLE_NAME_ROLE, candidate.table_name)
                    item.setData(_AUTOMATION_DSN_ROLE, candidate.dsn)
                    item.setData(
                        _AUTOMATION_TARGET_ROLE, record["action_target"]
                    )
                if column in {1, 3, 4, 5, 6, 7}:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.automation_table.setItem(row, column, item)
            self.automation_table.item(row, 7).setForeground(
                QBrush(QColor(state_colors.get(record["state_key"], "#526B76")))
            )
        self.automation_table.setSortingEnabled(sorting_enabled)
        if sorting_enabled and sort_column >= 0:
            self.automation_table.sortItems(sort_column, sort_order)
        self.automation_table.blockSignals(False)
        selected_row = next(
            (
                row
                for row in range(self.automation_table.rowCount())
                if self._automation_key_at_row(row) == selected_key
            ),
            0 if visible_records else -1,
        )
        if selected_row >= 0:
            self.automation_table.setCurrentCell(selected_row, 2)
        self.automation_table.verticalScrollBar().setValue(scroll_position)

        due_count = sum(record["state_key"] == "due" for record in records)
        active_count = sum(
            record["state_key"] in {"pending", "running", "canceling", "recovery"}
            for record in records
        )
        blocked_count = sum(
            record["state_key"] in {"blocked", "review", "recovery"}
            for record in records
        )
        self.automation_metric_candidates.setText(str(len(records)))
        self.automation_metric_due.setText(str(due_count))
        self.automation_metric_active.setText(str(active_count))
        self.automation_metric_blocked.setText(str(blocked_count))
        if not records:
            self.automation_empty_hint.setText(
                "Todavía no hay candidatas. Ve a Tablas y activa "
                "la estrella de cada tabla que Keeper podrá recrear."
            )
            self.automation_empty_hint.show()
        elif not visible_records:
            self.automation_empty_hint.setText(
                "No hay candidatas que coincidan con los filtros actuales."
            )
            self.automation_empty_hint.show()
        else:
            self.automation_empty_hint.hide()
        self.automation_subtitle.setText(
            "{} candidata(s) en {} conexión(es) · políticas independientes por DSN".format(
                len(records),
                len(candidate_dsns),
            )
        )
        available_dsns = {
            source_dsn
            for source_dsn in candidate_dsns
            if self.runtime.dsn_is_available(source_dsn)
        }
        if candidates and not available_dsns:
            banner_state = "blocked"
            state_text = "CONEXIONES NO DISPONIBLES"
            detail = (
                "Ningún DSN candidato está disponible. Los trabajos permanecerán "
                "bloqueados y no usarán otra conexión."
            )
        elif not policy.enabled:
            banner_state = "paused"
            state_text = "AUTOMATIZACIÓN PAUSADA"
            detail = (
                "Las estrellas y sus reglas se conservan; no se agregarán "
                "trabajos nuevos."
            )
        elif any_window_open:
            banner_state = "active"
            state_text = "AUTOMATIZACIÓN ACTIVA"
            detail = (
                "Keeper evalúa y ejecuta mientras la aplicación permanezca "
                "abierta o minimizada en la bandeja."
            )
        else:
            banner_state = "waiting"
            state_text = "ESPERANDO VENTANA DE MANTENIMIENTO"
            detail = "Las condiciones vencidas permanecen listas sin entrar todavía en la cola."
        self.automation_policy_banner.setProperty("state", banner_state)
        self.automation_policy_banner.style().unpolish(self.automation_policy_banner)
        self.automation_policy_banner.style().polish(self.automation_policy_banner)
        self.automation_policy_state.setText(state_text)
        self.automation_policy_detail.setText(detail)
        if any(not value.maintenance_window_enabled for value in profile_policies):
            window_text = "PERFILES\nCON VENTANA PROPIA"
        elif any_window_open:
            window_text = "VENTANA ABIERTA\nEN AL MENOS UN DSN"
        else:
            window_text = "PRÓXIMA VENTANA\n{}".format(
                next_profile_window.strftime("%d/%m/%Y %H:%M")
                if next_profile_window is not None
                else "NO DISPONIBLE"
            )
        self.automation_next_window.setText(window_text)
        self.automation_toggle_button.setText(
            "Pausar" if policy.enabled else "Activar"
        )
        self.automation_evaluate_button.setEnabled(
            policy.enabled
            and bool(available_dsns)
            and not self._catalog_sync_in_progress
        )
        self.automation_evaluate_button.setToolTip(
            "Evaluar ahora los perfiles y candidatas disponibles"
        )
        self._automation_selection_changed()

    def _automation_key_at_row(self, row: int) -> tuple[str, str]:
        if row < 0 or row >= self.automation_table.rowCount():
            return ("", "")
        item = self.automation_table.item(row, 2)
        if item is None:
            return ("", "")
        return (
            str(item.data(_AUTOMATION_DSN_ROLE) or ""),
            self._qualified_table_name(item),
        )

    def _automation_table_name_at_row(self, row: int) -> str:
        return self._automation_key_at_row(row)[1]

    def _selected_automation_key(self) -> tuple[str, str]:
        if not hasattr(self, "automation_table"):
            return ("", "")
        return self._automation_key_at_row(self.automation_table.currentRow())

    def _selected_automation_table_name(self) -> str:
        return self._selected_automation_key()[1]

    def _automation_selection_changed(self) -> None:
        selected = bool(self._selected_automation_table_name())
        self.automation_edit_button.setEnabled(selected)
        self.automation_open_button.setEnabled(selected)
        target = self._selected_automation_action_target()
        self.automation_open_button.setText(
            {
                "queue": "Abrir en Cola",
                "history": "Ver en Historial",
            }.get(target, "Abrir en Tablas")
        )

    def _selected_automation_action_target(self) -> str:
        row = self.automation_table.currentRow()
        if row < 0:
            return ""
        item = self.automation_table.item(row, 2)
        return str(item.data(_AUTOMATION_TARGET_ROLE) or "table") if item else ""

    def _automation_table_double_clicked(self, row: int, column: int) -> None:
        source_dsn, table_name = self._automation_key_at_row(row)
        candidate = self._automatic_candidate_for(table_name, source_dsn)
        if candidate is not None:
            self._edit_automatic_candidate_record(
                table_name,
                self._catalog_entry_for_automatic_candidate(candidate),
                source_dsn=source_dsn,
            )

    def _edit_selected_automation_candidate(self) -> None:
        source_dsn, table_name = self._selected_automation_key()
        candidate = self._automatic_candidate_for(table_name, source_dsn)
        if candidate is None:
            return
        self._edit_automatic_candidate_record(
            table_name,
            self._catalog_entry_for_automatic_candidate(candidate),
            source_dsn=source_dsn,
        )

    def _open_selected_automation_context(self) -> None:
        source_dsn, table_name = self._selected_automation_key()
        target = self._selected_automation_action_target()
        if not table_name:
            return
        if target == "queue":
            self._navigate(1)
            for row in range(self.queue_table.rowCount()):
                dsn_item = self.queue_table.item(row, 2)
                item = self.queue_table.item(row, 3)
                if (
                    item
                    and dsn_item
                    and item.text().casefold() == table_name.casefold()
                    and dsn_item.text().casefold() == source_dsn.casefold()
                ):
                    self.queue_table.setCurrentCell(row, 3)
                    self.queue_table.scrollToItem(item)
                    break
            return
        if target == "history":
            self.history_filter_table.setText(table_name)
            dsn_index = self.history_filter_dsn.findData(source_dsn)
            if dsn_index >= 0:
                self.history_filter_dsn.setCurrentIndex(dsn_index)
            self._navigate(2)
            return
        self._open_selected_automation_table()

    def _open_selected_automation_table(self) -> None:
        source_dsn, table_name = self._selected_automation_key()
        candidate = self._automatic_candidate_for(table_name, source_dsn)
        if candidate is None:
            return
        entry = self._catalog_entry_for_automatic_candidate(candidate)
        if entry is None:
            self.statusBar().showMessage(
                "La tabla no está disponible en el catálogo validado de este DSN",
                6000,
            )
            return
        counts = self.operation_queue.counts()
        active_jobs = sum(
            counts.get(state, 0) for state in ("pending", "running", "canceling")
        )
        active_dsn = self.runtime.settings.impala.dsn.strip()
        if source_dsn.casefold() != active_dsn.casefold():
            if self._busy or self._queue_workers or active_jobs:
                self.statusBar().showMessage(
                    "La tabla pertenece a {}. Espere a que termine la cola para cambiar la vista."
                    .format(source_dsn),
                    7000,
                )
                return
            try:
                self.runtime.select_impala_dsn(source_dsn)
            except (OSError, TypeError, ValueError) as error:
                QMessageBox.warning(self, "DSN no disponible", str(error))
                return
            self._populate_dsns()
        self._active_owner = entry.owner
        self._populate_owners(entry.owner)
        self._set_catalog_filter("")
        self.search.clear()
        self._navigate(0)
        self._refresh_table()
        for row in range(self.table.rowCount()):
            if self._table_name_at_row(row).casefold() == table_name.casefold():
                self.table.setCurrentCell(row, 1)
                self.table.scrollToItem(self.table.item(row, 1))
                break

    def _toggle_automatic_recreation_policy(self) -> None:
        policy = self.runtime.settings.automatic_recreation
        previous = policy.enabled
        policy.enabled = not previous
        try:
            self.runtime.update_settings(self.runtime.settings)
        except (OSError, TypeError, ValueError) as error:
            policy.enabled = previous
            QMessageBox.warning(self, "Automatización", str(error))
            return
        self._append_terminal(
            "SUCCESS",
            "Automatización",
            "Política global {} desde el centro".format(
                "activada" if policy.enabled else "pausada"
            ),
        )
        self._refresh_automatic_policy_button()
        self._refresh_table()
        self._refresh_automation_center()
        if policy.enabled:
            self._evaluate_due_automatic_recreations(datetime.now())

    def _evaluate_automation_from_center(self) -> None:
        policy = self.runtime.settings.automatic_recreation
        if not policy.enabled:
            self.statusBar().showMessage(
                "Active la política para evaluar y encolar candidatas", 5000
            )
            return
        windows = [
            automatic_maintenance_window(
                self.runtime.settings.automation_for_dsn(dsn), datetime.now()
            )
            for dsn in {
                candidate.dsn for candidate in policy.candidates
            }
        ]
        queued = self._evaluate_due_automatic_recreations(datetime.now())
        self._refresh_automation_center()
        if queued:
            self.statusBar().showMessage(
                "{} recreación(es) automática(s) agregada(s) a la cola".format(
                    queued
                ),
                6000,
            )
        elif windows and not any(window.open for window in windows):
            next_open = min(
                (
                    window.next_open
                    for window in windows
                    if window.next_open is not None
                ),
                default=None,
            )
            self.statusBar().showMessage(
                "Fuera de las ventanas por DSN{}".format(
                    " · próxima {}".format(next_open.strftime("%d/%m %H:%M"))
                    if next_open is not None
                    else ""
                ),
                6000,
            )
        else:
            self.statusBar().showMessage(
                "Evaluación completa: no hay candidatas nuevas para encolar", 5000
            )

    @staticmethod
    def _is_selection_checked(item: Optional[QTableWidgetItem]) -> bool:
        return bool(item and item.data(Qt.ItemDataRole.UserRole))

    @staticmethod
    def _set_selection_checked(item: QTableWidgetItem, checked: bool) -> None:
        item.setData(Qt.ItemDataRole.UserRole, bool(checked))
        item.setData(_SORT_ROLE, 1 if checked else 0)
        item.setText("☑" if checked else "☐")
        font = item.font()
        font.setPointSize(17)
        font.setBold(True)
        item.setFont(font)
        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        item.setForeground(QBrush(QColor("#0789A2" if checked else "#657A86")))

    @staticmethod
    def _qualified_table_name(item: Optional[QTableWidgetItem]) -> str:
        if item is None:
            return ""
        return str(item.data(_TABLE_NAME_ROLE) or item.text())

    def _table_name_at_row(self, row: int) -> str:
        if row < 0 or row >= self.table.rowCount():
            return ""
        return self._qualified_table_name(self.table.item(row, 1))

    def _copy_table_name(self, row: int) -> None:
        table_name = self._table_name_at_row(row)
        if not table_name:
            return
        QApplication.clipboard().setText(table_name)
        self.statusBar().showMessage(
            "Identificador copiado: {}".format(table_name), 3500
        )

    def _copy_current_table_name(self) -> None:
        if self.table.currentColumn() != 1:
            return
        self._copy_table_name(self.table.currentRow())

    def _table_cell_double_clicked(self, row: int, column: int) -> None:
        if column == 1:
            self._copy_table_name(row)

    def _show_table_context_menu(self, position) -> None:
        row = self.table.rowAt(position.y())
        if row < 0:
            return
        self.table.setCurrentCell(row, 1)
        table_name = self._table_name_at_row(row)
        if not table_name:
            return
        menu = QMenu(self.table)
        copy_action = menu.addAction("Copiar identificador completo")
        entry = self._entries_by_name.get(table_name)
        automatic_action = menu.addAction(
            "Editar recreación automática…"
            if self._automatic_candidate_for(table_name) is not None
            else "Marcar con estrella automática…"
        )
        resolve_action = None
        if entry is not None and entry.local_state == "conflict":
            menu.addSeparator()
            resolve_action = menu.addAction("Resolver conflicto local…")
        selected = menu.exec(self.table.viewport().mapToGlobal(position))
        if selected is copy_action:
            self._copy_table_name(row)
        elif selected is automatic_action:
            self._edit_automatic_candidate(row)
        elif resolve_action is not None and selected is resolve_action:
            self._resolve_conflict(table_name)

    def _refresh_table(self) -> None:
        if not hasattr(self, "table"):
            return
        source_state, _ = self._catalog_source_state()
        scope = (
            self.runtime.settings.impala.dsn.strip().casefold(),
            self._active_owner.strip().casefold(),
        )
        if scope != self._catalog_selection_scope:
            self._marked_table_names.clear()
            self._catalog_selection_scope = scope
        rows = self._owner_entries() if source_state == "ready" else []
        if source_state == "ready":
            self.catalog_stack.setCurrentWidget(self.table)
            self._marked_table_names.intersection_update(row.table_name for row in rows)
            entries = self._visible_entries(rows)
        elif source_state == "syncing":
            self._show_catalog_syncing_state()
            entries = []
        else:
            self._show_catalog_source_state(source_state)
            entries = []
        active_table = ""
        if self.table.currentRow() >= 0 and self.table.item(self.table.currentRow(), 1):
            active_table = self._table_name_at_row(self.table.currentRow())
        self._entries_by_name = {entry.table_name: entry for entry in entries}
        sort_column = self.table.horizontalHeader().sortIndicatorSection()
        sort_order = self.table.horizontalHeader().sortIndicatorOrder()
        sorting_enabled = self.table.isSortingEnabled()
        self.table.blockSignals(True)
        self.table.setUpdatesEnabled(False)
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(entries))
        active_dsn_key = self.runtime.settings.impala.dsn.strip().casefold()
        automatic_candidates = {
            candidate.table_name.casefold(): candidate
            for candidate in self.runtime.settings.automatic_recreation.candidates
            if candidate.dsn.casefold() == active_dsn_key
        }
        for row, entry in enumerate(entries):
            check = SortableTableItem("", 0)
            check.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
            )
            self._set_selection_checked(
                check, entry.table_name in self._marked_table_names
            )
            self.table.setItem(row, 0, check)
            risk = self._classify_entry(entry)
            values = (
                entry.table_name,
                entry.owner,
                "{} días".format(entry.age_days),
                "{:.2f} GB".format(entry.size_gb),
                "Sí" if entry.is_partitioned else "No",
                "Al día" if entry.stats_state == "current" else "Pendientes",
                "●  {}".format(risk.label),
                self._local_state_label(entry.local_state),
            )
            sort_values = (
                entry.table_name.casefold(),
                entry.owner.casefold(),
                int(entry.age_days),
                float(entry.size_gb),
                1 if entry.is_partitioned else 0,
                1 if entry.stats_state == "current" else 0,
                {
                    "healthy": 0,
                    "soon": 1,
                    "recreate": 2,
                    "critical": 3,
                }.get(risk.key, 0),
                {None: 0, "pending_confirmation": 1, "conflict": 2}.get(
                    entry.local_state, 0
                ),
            )
            for column, (value, sort_value) in enumerate(
                zip(values, sort_values), start=1
            ):
                item = SortableTableItem(value, sort_value)
                item.setToolTip(str(value))
                if column == 1:
                    item.setData(_TABLE_NAME_ROLE, entry.table_name)
                    item.setToolTip(
                        "Nombre completo: {}\nEsquema: {}\n"
                        "Doble clic para copiar el identificador completo.".format(
                            entry.table_name,
                            entry.table_name.rpartition(".")[0] or "—",
                        )
                    )
                if column in {2, 3, 4, 5, 6, 7, 8}:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(row, column, item)
            star = SortableTableItem()
            star.setFlags(
                Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
            )
            self._set_automatic_star(
                star,
                entry,
                automatic_candidates.get(entry.table_name.casefold()),
            )
            self.table.setItem(row, self.AUTOMATIC_COLUMN, star)
            self._color_row(row, risk.key, entry.local_state)
        self.table.setSortingEnabled(sorting_enabled)
        if sorting_enabled and sort_column >= 0:
            self.table.sortItems(sort_column, sort_order)
        self.table.blockSignals(False)
        self.table.setUpdatesEnabled(True)
        active_row = next(
            (
                row
                for row in range(self.table.rowCount())
                if self._table_name_at_row(row) == active_table
            ),
            0 if entries else -1,
        )
        if active_row >= 0:
            self.table.setCurrentCell(active_row, 1)
        self._update_metrics(rows)
        self._selection_changed()
        self._update_inspector(active_row)
        pending = self.runtime.catalog.pending_changes(
            self.runtime.settings.impala.dsn
        )
        if pending:
            conflicts = sum(1 for change in pending if change["state"] == "conflict")
            text = "Cambios · {}".format(len(pending))
            if conflicts:
                text = "Conflictos · {}".format(conflicts)
            self.pending_label.setText(text)
            self.pending_label.setToolTip(
                "{} cambio(s) local(es) pendiente(s){}; pulse para revisarlos."
                .format(
                    len(pending),
                    " · {} conflicto(s)".format(conflicts) if conflicts else "",
                )
            )
            self.pending_label.setProperty("hasConflicts", bool(conflicts))
            self.pending_label.style().unpolish(self.pending_label)
            self.pending_label.style().polish(self.pending_label)
            self.pending_label.show()
        else:
            self.pending_label.setProperty("hasConflicts", False)
            self.pending_label.hide()

    @staticmethod
    def _local_state_label(value: Optional[str]) -> str:
        if value == "pending_confirmation":
            return "Pendiente de carga central"
        if value == "conflict":
            return "Conflicto"
        return "Sin cambios"

    def _color_row(self, row: int, risk: str, local_state: Optional[str]) -> None:
        color = {
            "critical": "#F7F2FF",
            "recreate": "#FFF4F1",
            "soon": "#FFF9EC",
            "healthy": "#FFFFFF",
        }[risk]
        if local_state == "conflict":
            color = "#F3E8FF"
        brush = QBrush(QColor(color))
        for column in range(self.table.columnCount()):
            self.table.item(row, column).setBackground(brush)
        risk_color = {
            "critical": "#805AD5",
            "recreate": "#D34F45",
            "soon": "#B87900",
            "healthy": "#178A68",
        }[risk]
        self.table.item(row, 7).setForeground(QBrush(QColor(risk_color)))

    def _update_metrics(self, rows: List[CatalogEntry]) -> None:
        risk_start = self.runtime.settings.risk_window_start_day
        recreate = sum(1 for entry in rows if entry.age_days >= risk_start)
        soon = sum(1 for entry in rows if 10 <= entry.age_days < risk_start)
        stats = sum(1 for entry in rows if entry.stats_state != "current")
        self.metric_total[1].setText(str(len(rows)))
        self.metric_recreate[1].setText(str(recreate))
        self.metric_soon[1].setText(str(soon))
        self.metric_stats[1].setText(str(stats))
        self.metric_volume[1].setText(
            "{:.2f} GB".format(sum(entry.size_gb for entry in rows))
        )
        self.policy_value.setText(
            "{}—{} DÍAS".format(
                self.runtime.settings.risk_window_start_day,
                self.runtime.settings.risk_window_end_day,
            )
        )

    def _row_clicked(self, row: int, column: int) -> None:
        if column == self.AUTOMATIC_COLUMN:
            self._edit_automatic_candidate(row)
            return
        if column == 1:
            self.statusBar().showMessage(
                "Nombre seleccionado · Ctrl+C o doble clic para copiar", 3500
            )
            return
        if column != 0:
            return
        item = self.table.item(row, 0)
        self.table.blockSignals(True)
        self._set_selection_checked(
            item, not self._is_selection_checked(item)
        )
        self.table.blockSignals(False)
        self._selection_changed()

    def _toggle_all_visible(self) -> None:
        items = [self.table.item(row, 0) for row in range(self.table.rowCount())]
        should_check = any(not self._is_selection_checked(item) for item in items)
        self.table.blockSignals(True)
        for item in items:
            self._set_selection_checked(item, should_check)
        self.table.blockSignals(False)
        self._selection_changed()

    def _selected_entries(self) -> List[CatalogEntry]:
        result = []
        for row in range(self.table.rowCount()):
            if not self._is_selection_checked(self.table.item(row, 0)):
                continue
            table_name = self._table_name_at_row(row)
            entry = self._entries_by_name.get(table_name)
            if entry:
                result.append(entry)
        return result

    def _selection_changed(self, item=None) -> None:
        selected_entries = self._selected_entries()
        self._marked_table_names.difference_update(self._entries_by_name)
        self._marked_table_names.update(entry.table_name for entry in selected_entries)
        count = len(selected_entries)
        hidden = (
            len(self._marked_table_names) - count
            if self.catalog_stack.currentWidget() is self.table
            else 0
        )
        self.selection_label.setText(
            "{}  TABLA{} EN LOTE{}".format(
                count,
                "" if count == 1 else "S",
                " · {} OCULTAS".format(hidden) if hidden else "",
            )
        )
        self.selection_label.setToolTip(
            "Las tablas ocultas conservan su marca. El lote incluye las marcadas visibles."
            if hidden else ""
        )
        selected_size = sum(entry.size_gb for entry in selected_entries)
        self.metric_selected_volume[1].setText("{:.2f} GB".format(selected_size))
        for button in self.action_buttons:
            button.setEnabled(
                count > 0
                and not self._busy
                and self.runtime.settings.impala_ready
            )
        if hasattr(self, "inspector_name"):
            self._update_inspector(self.table.currentRow())

    def _update_inspector(self, row: int = -1) -> None:
        if not hasattr(self, "inspector_name"):
            return
        risk_start = self.runtime.settings.risk_window_start_day
        risk_end = self.runtime.settings.risk_window_end_day
        self.age_gauge.set_window(risk_start, risk_end)
        if row < 0 or row >= self.table.rowCount():
            checked = [
                index
                for index in range(self.table.rowCount())
                if self._is_selection_checked(self.table.item(index, 0))
            ]
            row = checked[0] if checked else -1
        if row < 0:
            self.inspector_database.setText("—")
            self.inspector_name.setText("Selecciona una fila")
            self.inspector_risk.setText("SIN SEÑAL")
            self.inspector_risk.setStyleSheet("")
            self.inspector_age.setText("—")
            self.inspector_size.setText("—")
            self.inspector_layout.setText("Particionado  ·  —")
            self.inspector_stats.setText("Estadísticas  ·  —")
            self.inspector_local.setText("Ajuste local  ·  —")
            self.inspector_action.setText(
                "Marca una tabla para habilitar acciones seguras."
            )
            self.resolve_conflict_button.hide()
            self.age_gauge.set_age(0)
            return

        table_name = self._table_name_at_row(row)
        entry = self._entries_by_name.get(table_name)
        if entry is None:
            return
        risk = self._classify_entry(entry)
        database, _, short_name = entry.table_name.partition(".")
        self.inspector_database.setText(database.upper() if short_name else "IMPALA")
        self.inspector_name.setText(short_name or entry.table_name)
        self.inspector_risk.setText(risk.label.upper())
        risk_style = {
            "critical": "background:#38245D; color:#D8C4FF; border:1px solid #6844A8;",
            "recreate": "background:#4B2527; color:#FFB3AE; border:1px solid #864146;",
            "soon": "background:#493A20; color:#FFD78A; border:1px solid #806633;",
            "healthy": "background:#173D36; color:#83E8C4; border:1px solid #286959;",
        }[risk.key]
        self.inspector_risk.setStyleSheet(
            risk_style + "border-radius:8px; padding:5px 9px; font-weight:800;"
        )
        self.inspector_age.setText("{} días".format(entry.age_days))
        self.inspector_size.setText("{:.2f} GB".format(entry.size_gb))
        self.inspector_layout.setText(
            "Particionado  ·  {}".format("sí" if entry.is_partitioned else "no")
        )
        self.inspector_stats.setText(
            "Estadísticas  ·  {}".format(
                "al día" if entry.stats_state == "current" else "pendientes"
            )
        )
        self.inspector_local.setText(
            "Ajuste local  ·  {}".format(self._local_state_label(entry.local_state))
        )
        if entry.age_days > risk_end:
            action = "Recuperar o recrear inmediatamente; está en zona crítica."
        elif entry.age_days >= risk_start:
            action = "Priorizar recreación antes del siguiente corte de catálogo."
        elif entry.age_days >= 10:
            action = "Programar la recreación dentro de la ventana operativa."
        elif entry.stats_state != "current":
            action = "Actualizar estadísticas; no requiere recreación por edad."
        else:
            action = "Sin intervención. Continuar vigilancia automática."
        automatic_candidate = self._automatic_candidate_for(entry.table_name)
        if automatic_candidate is not None:
            action += "\nAutomática: {}.".format(
                self._automatic_candidate_summary(automatic_candidate)
            )
        self.inspector_action.setText(action)
        self.resolve_conflict_button.setVisible(entry.local_state == "conflict")
        self.age_gauge.set_age(entry.age_days)

    def _show_pending_changes(self) -> None:
        pending = self.runtime.catalog.pending_changes(
            self.runtime.settings.impala.dsn
        )
        if not pending:
            self.statusBar().showMessage("No hay cambios locales pendientes", 3500)
            return
        conflicts = [change for change in pending if change.get("state") == "conflict"]
        waiting = [
            change for change in pending if change.get("state") != "conflict"
        ]
        menu = QMenu(self.pending_label)
        summary = menu.addAction(
            "{} pendiente(s) · {} conflicto(s)".format(
                len(pending), len(conflicts)
            )
        )
        summary.setEnabled(False)
        if conflicts:
            menu.addSeparator()
            heading = menu.addAction("CONFLICTOS — seleccione uno para resolver")
            heading.setEnabled(False)
            for change in conflicts:
                table_name = str(change.get("table_name") or "")
                action = menu.addAction(table_name)
                action.setData(table_name)
        if waiting:
            menu.addSeparator()
            heading = menu.addAction("ESPERANDO CONFIRMACIÓN DE IMPALA")
            heading.setEnabled(False)
            for change in waiting:
                table_name = str(change.get("table_name") or "")
                operation = str(change.get("operation") or "cambio local")
                action = menu.addAction("{}  ·  {}".format(table_name, operation))
                action.setEnabled(False)
        selected = menu.exec(
            self.pending_label.mapToGlobal(
                self.pending_label.rect().bottomLeft()
            )
        )
        if selected is not None and selected.data():
            self._resolve_conflict(str(selected.data()))

    def _resolve_current_conflict(self) -> None:
        row = self.table.currentRow()
        if row >= 0:
            self._resolve_conflict(self._table_name_at_row(row))

    def _resolve_conflict(self, table_name: str) -> None:
        pending = next(
            (
                change
                for change in self.runtime.catalog.pending_changes(
                    self.runtime.settings.impala.dsn
                )
                if change.get("table_name") == table_name
                and change.get("state") == "conflict"
            ),
            None,
        )
        if pending is None:
            self.statusBar().showMessage(
                "Esta tabla ya no tiene un conflicto pendiente", 3500
            )
            return
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Resolver conflicto de catálogo")
        dialog.setIcon(QMessageBox.Icon.Warning)
        dialog.setText("Impala y Keeper tienen datos distintos para esta tabla.")
        dialog.setInformativeText(
            "Tabla: {}\nCambio local: {}\n\n"
            "Usar Impala descarta el ajuste pendiente. Mantener local conserva el "
            "cambio hasta que una carga central posterior lo confirme.".format(
                table_name,
                str(pending.get("operation") or "ajuste pendiente"),
            )
        )
        use_impala = dialog.addButton(
            "Usar Impala", QMessageBox.ButtonRole.AcceptRole
        )
        keep_local = dialog.addButton(
            "Mantener local", QMessageBox.ButtonRole.ActionRole
        )
        dialog.addButton(QMessageBox.StandardButton.Cancel)
        dialog.exec()
        if dialog.clickedButton() is use_impala:
            self.runtime.catalog.confirm_local_change(
                table_name, self.runtime.settings.impala.dsn
            )
            message = "Ajuste local descartado; se usa el dato de la carga central"
        elif dialog.clickedButton() is keep_local:
            self.runtime.catalog.keep_local_change(
                table_name, self.runtime.settings.impala.dsn
            )
            message = "Cambio local conservado hasta una carga central posterior"
        else:
            return
        self._append_terminal("WARNING", table_name, message)
        self.refresh_views()

    def _edit_risk_window(self) -> None:
        dialog = RiskWindowDialog(
            self.runtime.settings.risk_window_start_day,
            self.runtime.settings.risk_window_end_day,
            self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        start_day, end_day = dialog.values()
        previous = (
            self.runtime.settings.risk_window_start_day,
            self.runtime.settings.risk_window_end_day,
        )
        self.runtime.settings.risk_window_start_day = start_day
        self.runtime.settings.risk_window_end_day = end_day
        try:
            self.runtime.update_settings(self.runtime.settings)
        except (OSError, TypeError, ValueError) as error:
            (
                self.runtime.settings.risk_window_start_day,
                self.runtime.settings.risk_window_end_day,
            ) = previous
            QMessageBox.warning(self, "Ventana de riesgo", str(error))
            return
        self._append_terminal(
            "SUCCESS",
            "Política",
            "Ventana de riesgo actualizada: {} a {} días; crítica desde {} días".format(
                start_day, end_day, end_day + 1
            ),
        )
        self.refresh_views()

    def _open_recreate(self) -> None:
        entries = self._selected_entries()
        profile = self.runtime.settings.profile_for_dsn(
            self.runtime.settings.impala.dsn
        )
        dialog = RecreateDialog(
            entries,
            (
                profile.max_parallel_recreations
                if profile is not None
                else self.runtime.settings.max_parallel_recreations
            ),
            self,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._start_batch("recreate", entries, dialog.options())

    def _open_stats(self) -> None:
        entries = self._selected_entries()
        dialog = StatsDialog(
            len(entries), any(entry.is_partitioned for entry in entries), self
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._start_batch(dialog.operation, entries)

    def _open_owner(self) -> None:
        entries = self._selected_entries()
        dialog = OwnerDialog(len(entries), self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._start_batch("change_owner", entries, dialog.options())

    def _open_purge(self) -> None:
        entries = self._selected_entries()
        dialog = PurgeDialog([entry.table_name for entry in entries], self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._start_batch("purge", entries)

    def _start_batch(
        self,
        operation: str,
        entries: List[CatalogEntry],
        options: Optional[dict] = None,
    ) -> None:
        if not entries:
            return
        options = dict(options or {})
        source_dsn = self.runtime.settings.impala.dsn.strip()
        if not source_dsn:
            QMessageBox.warning(
                self,
                "Keeper · Conexión ODBC",
                "Seleccione un DSN antes de agregar trabajos a la cola.",
            )
            return
        options["_source_dsn"] = source_dsn
        options["_temporary_database"] = (
            self.runtime.impala_settings_for_dsn(source_dsn).temporary_database
        )
        recoveries = {
            str(recovery.get("table_name") or "").casefold(): recovery
            for recovery in self.runtime.pending_recoveries(source_dsn=source_dsn)
        }
        active_recoveries = set(self._recovery_table_keys)
        active_blocked = [
            entry.table_name
            for entry in entries
            if (source_dsn.casefold(), entry.table_name.casefold())
            in active_recoveries
        ]
        if active_blocked:
            entries = [
                entry
                for entry in entries
                if (source_dsn.casefold(), entry.table_name.casefold())
                not in active_recoveries
            ]
            self._append_terminal(
                "WARNING",
                "Cola",
                "{} tabla(s) no se agregaron porque su recuperación está ejecutándose ahora".format(
                    len(active_blocked)
                ),
                details={"tables": active_blocked},
            )
        if not entries:
            QMessageBox.information(
                self,
                "Keeper · Recuperación en curso",
                "La recuperación de la tabla seleccionada ya se está ejecutando. "
                "Puede seguir su avance en la terminal.",
            )
            return

        pending_entries = [
            entry for entry in entries if entry.table_name.casefold() in recoveries
        ]
        if operation == "recreate" and pending_entries:
            self._append_terminal(
                "INFO",
                "Recovery",
                "{} recreación(es) pausada(s) continuarán desde su último punto seguro; "
                "no se creará un trabajo duplicado".format(len(pending_entries)),
                details={"tables": [entry.table_name for entry in pending_entries]},
            )
        elif pending_entries:
            disposable_states = {"planned", "staging", "staged"}
            disposable = [
                entry
                for entry in pending_entries
                if str(recoveries[entry.table_name.casefold()].get("state") or "")
                in disposable_states
            ]
            requires_recovery = [
                entry for entry in pending_entries if entry not in disposable
            ]
            if requires_recovery:
                entries = [entry for entry in entries if entry not in requires_recovery]
                QMessageBox.warning(
                    self,
                    "Keeper · Recuperación necesaria",
                    "{} tabla(s) alcanzaron o pudieron alcanzar el intercambio productivo. "
                    "Por seguridad, primero selecciónelas y pulse Recrear: Keeper continuará "
                    "el mismo trabajo hasta confirmar o restaurar la tabla.".format(
                        len(requires_recovery)
                    ),
                )
            disposable = [entry for entry in disposable if entry in entries]
            if disposable:
                action_labels = {
                    "stats_full": "Compute stats",
                    "stats_incremental": "Compute incremental stats",
                    "purge": "Depurar",
                    "change_owner": "Cambiar dueño",
                }
                response = QMessageBox.question(
                    self,
                    "Keeper · Cerrar intento incompleto",
                    "{} tabla(s) tienen una recreación pausada antes del intercambio. "
                    "La tabla productiva sigue intacta.\n\nPara ejecutar {}, Keeper eliminará "
                    "únicamente la temporal incompleta, cerrará la recuperación anterior y "
                    "continuará con la operación solicitada. ¿Desea continuar?".format(
                        len(disposable), action_labels.get(operation, "la operación")
                    ),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if response != QMessageBox.StandardButton.Yes:
                    entries = [entry for entry in entries if entry not in disposable]
                else:
                    options["_discard_recovery_jobs"] = {
                        entry.table_name.casefold(): str(
                            recoveries[entry.table_name.casefold()]["id"]
                        )
                        for entry in disposable
                    }
        if not entries:
            return
        queued = self.operation_queue.enqueue(
            operation,
            entries,
            options,
            source_dsn=source_dsn,
        )
        if not queued.items:
            QMessageBox.information(
                self,
                "Keeper · Cola",
                "Las tablas seleccionadas ya tienen un trabajo pendiente o en ejecución.",
            )
            return
        self._progress_batch_id = queued.items[0].batch_id
        self._append_terminal(
            "INFO",
            "Cola",
            "Se agregaron {} trabajo(s) de {} al lote {}".format(
                len(queued.items), operation, queued.items[0].batch_id
            ),
        )
        if queued.duplicates:
            self._append_terminal(
                "WARNING",
                "Cola",
                "{} tabla(s) no se duplicaron porque ya están activas".format(
                    len(queued.duplicates)
                ),
            )
        self._refresh_queue()
        self._dispatch_queue()
        self.statusBar().showMessage(
            "{} trabajo(s) agregados a la cola".format(len(queued.items)), 5000
        )

    def _dispatch_queue(self) -> None:
        if self._busy:
            self._update_queue_progress()
            return
        automatic_scopes = {
            (item.source_dsn.casefold(), item.entry.owner.casefold())
            for item in self.operation_queue.snapshot()
            if item.operation == "recreate"
            and item.status in {"pending", "running"}
            and item.options.get("_automatic_recreation")
        }
        fresh_automatic_scopes = {
            (dsn, owner)
            for dsn, owner in automatic_scopes
            if not self.runtime.automatic_catalog_issue(owner, dsn)
        }
        available = self.operation_queue.take_available(
            self.runtime.settings.max_parallel_jobs,
            len(self._queue_workers),
            {
                "recreate": self.runtime.settings.max_parallel_recreations,
                "stats": self.runtime.settings.max_parallel_stats,
                "light": self.runtime.settings.max_parallel_light_operations,
            },
            self.runtime.queue_limits_by_dsn(),
            self.runtime.dispatchable_dsns(),
            fresh_automatic_scopes=fresh_automatic_scopes,
        )
        for item in available:
            cancellation = CancellationToken()
            self._queue_cancellations[item.queue_id] = cancellation
            worker = FunctionWorker(
                lambda queued_item=item, token=cancellation: self.runtime.run_operation(
                    queued_item.operation,
                    queued_item.entry,
                    queued_item.options,
                    event_sink=self.bridge.engine_event.emit,
                    cancellation_token=token,
                    source_dsn=queued_item.source_dsn,
                )
            )
            worker.signals.result.connect(
                lambda job_id, queue_id=item.queue_id: self._queue_succeeded(
                    queue_id, str(job_id)
                )
            )
            worker.signals.error.connect(
                lambda trace, queue_id=item.queue_id: self._queue_failed(queue_id, trace)
            )
            worker.signals.finished.connect(
                lambda queue_id=item.queue_id: self._queue_worker_finished(queue_id)
            )
            self._queue_workers[item.queue_id] = worker
            self.thread_pool.start(worker)
        self._refresh_queue()
        self._update_queue_progress()
        self._refresh_automation_center()

    def _observe_durable_queue(self) -> None:
        """Refresh durable state while Keeper remains open or in the tray."""

        if self.pages.currentIndex() == 1:
            self._refresh_queue()
            self._update_queue_progress()
        elif self.pages.currentIndex() == 5:
            self._refresh_automation_center()
        self._update_execution_footer()

    def _queue_succeeded(self, queue_id: str, job_id: str) -> None:
        try:
            item = self.operation_queue.mark_succeeded(queue_id, job_id)
        except (KeyError, ValueError) as error:
            self._append_terminal(
                "ERROR",
                "Cola durable",
                "El trabajo {} terminó después de perder su lease: {}".format(
                    queue_id[:8], error
                ),
            )
            return
        self._complete_automatic_queue_item(item)
        self._append_terminal(
            "SUCCESS",
            item.entry.table_name,
            "Trabajo {} completado".format(queue_id[:8]),
            job_id=job_id,
        )
        self.statusBar().showMessage(
            "{} completada".format(item.entry.table_name), 4500
        )
        self._populate_owners(self._active_owner)
        self.refresh_views()

    def _queue_failed(self, queue_id: str, trace: str) -> None:
        try:
            before = self.operation_queue.item(queue_id)
        except KeyError:
            return
        summary = technical_summary(trace)
        if (
            before.worker_id != self.operation_queue.worker_id
            or before.status not in {"running", "canceling"}
        ):
            self._append_terminal(
                "ERROR",
                "Cola durable",
                "El trabajo {} falló después de perder su lease; el journal "
                "conserva la recuperación".format(queue_id[:8]),
            )
            return
        if before.status == "canceling":
            item = self.operation_queue.mark_canceled(queue_id, summary)
            self._complete_automatic_queue_item(item)
            message = "Ejecución cancelada en un punto seguro"
            if item.operation == "recreate":
                message += "; la copia parcial queda recuperable y no reemplaza la original"
            self._append_terminal(
                "WARNING",
                item.entry.table_name,
                message,
                job_id=item.job_id,
                details={"trace": trace},
            )
            self.statusBar().showMessage(message, 8000)
            self.refresh_views()
            return
        item = self.operation_queue.mark_failed(queue_id, summary, before.job_id)
        self._complete_automatic_queue_item(item)
        failure = operation_failure_message(
            summary,
            operation=item.operation,
            table_name=item.entry.table_name,
        )
        self._append_terminal(
            "ERROR",
            item.entry.table_name,
            failure.message,
            job_id=item.job_id,
            details={"trace": trace},
        )
        if item.operation == "recreate":
            status_message = (
                "Recreación pausada · pulse Recrear o Reintentar; "
                "Keeper continuará el mismo trabajo"
            )
            tray_message = (
                "{} quedó en un punto seguro. Pulse Recrear sobre la tabla o "
                "Reintentar en Cola para continuar."
            ).format(item.entry.table_name)
        else:
            status_message = "Trabajo fallido · disponible para reintento en Cola"
            tray_message = "{} puede reintentarse desde la cola.".format(
                item.entry.table_name
            )
        self.statusBar().showMessage(status_message, 10000)
        if self.tray.isVisible():
            self.tray.showMessage(
                "Keeper · Trabajo con error",
                tray_message,
                QSystemTrayIcon.MessageIcon.Warning,
                12000,
            )
        self.refresh_views()

    def _queue_worker_finished(self, queue_id: str) -> None:
        self._queue_workers.pop(queue_id, None)
        self._queue_cancellations.pop(queue_id, None)
        self._refresh_queue()
        self._update_queue_progress()
        QTimer.singleShot(0, self._dispatch_queue)

    def _toggle_queue_pause(self) -> None:
        if self.operation_queue.paused:
            self.operation_queue.resume()
            self._append_terminal("INFO", "Cola", "Se reanudaron los trabajos pendientes")
            self._dispatch_queue()
        else:
            self.operation_queue.pause()
            self._append_terminal(
                "WARNING",
                "Cola",
                "Cola pausada; los trabajos que ya están ejecutándose continuarán",
            )
        self._refresh_queue()
        self._refresh_automation_center()

    def _selected_queue_ids(self) -> List[str]:
        identifiers = []
        for index in self.queue_table.selectionModel().selectedRows():
            item = self.queue_table.item(index.row(), 0)
            if item:
                identifiers.append(str(item.data(Qt.ItemDataRole.UserRole) or ""))
        return [value for value in identifiers if value]

    def _cancel_selected_pending(self) -> None:
        identifiers = self._selected_queue_ids()
        before_items = {
            item.queue_id: item for item in self.operation_queue.snapshot()
        }
        active = self.operation_queue.request_cancel(identifiers)
        automatic_cycles_closed = False
        for queue_id in identifiers:
            item = before_items.get(queue_id)
            if item is not None and item.status == "pending":
                automatic_cycles_closed = (
                    self._complete_automatic_queue_item(
                        item, outcome="canceled"
                    )
                    or automatic_cycles_closed
                )
        for queue_id in active:
            token = self._queue_cancellations.get(queue_id)
            if token:
                token.cancel()
        count = sum(
            before_items.get(queue_id) is not None
            and before_items[queue_id].status in {"pending", "running"}
            for queue_id in identifiers
        )
        self._append_terminal(
            "WARNING",
            "Cola",
            "Cancelación solicitada para {} trabajo(s); {} estaban activos".format(
                count, len(active)
            ),
        )
        self._refresh_queue()
        self._update_queue_progress()
        self._refresh_automation_center()
        if automatic_cycles_closed:
            self._refresh_table()

    def _cancel_all_pending(self) -> None:
        cancellable = [
            item
            for item in self.operation_queue.snapshot()
            if item.status in {"pending", "running"}
        ]
        active = self.operation_queue.request_cancel()
        automatic_cycles_closed = False
        for item in cancellable:
            if item.status == "pending":
                automatic_cycles_closed = (
                    self._complete_automatic_queue_item(
                        item, outcome="canceled"
                    )
                    or automatic_cycles_closed
                )
        for queue_id in active:
            token = self._queue_cancellations.get(queue_id)
            if token:
                token.cancel()
        self._append_terminal(
            "WARNING",
            "Cola",
            "Cancelación solicitada para {} trabajo(s); {} estaban activos".format(
                len(cancellable), len(active)
            ),
        )
        self._refresh_queue()
        self._update_queue_progress()
        self._refresh_automation_center()
        if automatic_cycles_closed:
            self._refresh_table()

    def _retry_failed_queue_items(self) -> None:
        selected = self._selected_queue_ids()
        result = self.operation_queue.retry_failed(selected or None)
        if result.items:
            self._progress_batch_id = result.items[0].batch_id
            self._append_terminal(
                "INFO",
                "Cola",
                "Se programaron {} reintento(s), únicamente de trabajos fallidos".format(
                    len(result.items)
                ),
            )
        self._refresh_queue()
        self._refresh_automation_center()
        self._dispatch_queue()

    def _refresh_queue(self) -> None:
        if not hasattr(self, "queue_table"):
            return
        selected_ids = set(self._selected_queue_ids())
        items = list(self.operation_queue.snapshot())
        operation_labels = {
            "recreate": "Recrear",
            "purge": "Depurar",
            "compute_stats": "Compute stats",
            "stats_full": "Compute stats completo",
            "stats_incremental": "Compute incremental",
            "change_owner": "Cambiar dueño",
        }
        status_labels = {
            "pending": "Pendiente",
            "running": "En ejecución",
            "canceling": "Cancelando…",
            "succeeded": "Completado",
            "failed": "Fallido",
            "canceled": "Cancelado",
        }
        status_colors = {
            "pending": "#B87900",
            "running": "#0A83A3",
            "canceling": "#B87900",
            "succeeded": "#178A68",
            "failed": "#D34F45",
            "canceled": "#718096",
        }
        status_order = {
            "running": 0,
            "canceling": 1,
            "pending": 2,
            "failed": 3,
            "succeeded": 4,
            "canceled": 5,
        }
        sort_column = self.queue_table.horizontalHeader().sortIndicatorSection()
        sort_order = self.queue_table.horizontalHeader().sortIndicatorOrder()
        sorting_enabled = self.queue_table.isSortingEnabled()
        self.queue_table.blockSignals(True)
        self.queue_table.setUpdatesEnabled(False)
        self.queue_table.setSortingEnabled(False)
        self.queue_table.setRowCount(len(items))
        for row, item in enumerate(items):
            values = (
                item.queue_id[:8].upper(),
                operation_labels.get(item.operation, item.operation),
                item.source_dsn,
                item.entry.table_name,
                status_labels.get(item.status, item.status),
                item.stage_label,
                "{} / {}  ·  {}%".format(
                    item.stage_current, item.stage_total, item.progress_percent
                ),
                str(item.attempt),
                item.error,
            )
            sort_values = (
                item.queue_id.casefold(),
                operation_labels.get(item.operation, item.operation).casefold(),
                item.source_dsn.casefold(),
                item.entry.table_name.casefold(),
                status_order.get(item.status, 99),
                item.stage_label.casefold(),
                int(item.progress_percent),
                int(item.attempt),
                item.error.casefold(),
            )
            for column, (value, sort_value) in enumerate(zip(values, sort_values)):
                cell = SortableTableItem(value, sort_value)
                cell.setToolTip(str(value))
                if column == 0:
                    cell.setData(Qt.ItemDataRole.UserRole, item.queue_id)
                if column in {0, 1, 2, 4, 6, 7}:
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if column == 4:
                    cell.setForeground(
                        QBrush(QColor(status_colors.get(item.status, "#475569")))
                    )
                self.queue_table.setItem(row, column, cell)
        self.queue_table.setSortingEnabled(sorting_enabled)
        if sorting_enabled and sort_column >= 0:
            self.queue_table.sortItems(sort_column, sort_order)
        for row in range(self.queue_table.rowCount()):
            marker = self.queue_table.item(row, 0)
            if marker and marker.data(Qt.ItemDataRole.UserRole) in selected_ids:
                self.queue_table.selectRow(row)
        self.queue_table.setUpdatesEnabled(True)
        self.queue_table.blockSignals(False)
        counts = self.operation_queue.counts()
        self.queue_summary_label.setText(
            "{} en ejecución  ·  {} pendientes  ·  {} correctos  ·  {} fallidos".format(
                counts.get("running", 0) + counts.get("canceling", 0),
                counts.get("pending", 0),
                counts.get("succeeded", 0),
                counts.get("failed", 0),
            )
            if items
            else "Sin trabajos registrados"
        )
        paused = self.operation_queue.paused
        self.queue_state_label.setText("PAUSADA" if paused else "ACTIVA")
        self.queue_pause_button.setText(
            "▶  Reanudar pendientes" if paused else "Ⅱ  Pausar pendientes"
        )
        self.queue_policy_label.setText(
            "Total {} · recrear {} · stats {} · livianas {} · navegación disponible".format(
                self.runtime.settings.max_parallel_jobs,
                self.runtime.settings.max_parallel_recreations,
                self.runtime.settings.max_parallel_stats,
                self.runtime.settings.max_parallel_light_operations,
            )
        )
        self._update_queue_actions()
        self._update_queue_progress()

    def _update_queue_actions(self) -> None:
        if not hasattr(self, "queue_table"):
            return
        selected = set(self._selected_queue_ids())
        items = self.operation_queue.snapshot()
        selected_items = [item for item in items if item.queue_id in selected]
        self.queue_cancel_selected.setEnabled(
            any(item.status in {"pending", "running"} for item in selected_items)
        )
        self.queue_cancel_all.setEnabled(
            any(item.status in {"pending", "running"} for item in items)
        )
        failed_items = (
            selected_items if selected_items else list(items)
        )
        self.queue_retry_button.setEnabled(
            any(item.status == "failed" for item in failed_items)
        )
        issue = self._queue_issue(selected_items[0]) if len(selected_items) == 1 else None
        if issue is not None:
            description, action, _ = issue
            self.queue_issue_label.setText(description)
            self.queue_issue_button.setText(action)
        self.queue_issue_frame.setVisible(issue is not None)

    def _queue_issue(self, item: QueueItem) -> Optional[tuple[str, str, str]]:
        if item.status not in {"pending", "failed", "canceled"}:
            return None
        if item.operation == "recreate" and item.status in {"failed", "canceled"}:
            recovery = self.runtime.pending_recovery_for_table(
                item.entry.table_name, item.source_dsn
            )
            if recovery and (
                recovery["id"] == item.job_id
                or (
                    not item.job_id
                    and str((recovery.get("request") or {}).get("source_dsn") or "")
                    .casefold() == item.source_dsn.casefold()
                )
            ):
                return (
                    "Recreación interrumpida · Revise el punto de recuperación",
                    "Ver recuperación",
                    recovery["id"],
                )
        if item.status != "canceled":
            if not item.source_dsn:
                return ("DSN original sin registrar", "Ver conexión", "")
            profile = self.runtime.settings.profile_for_dsn(item.source_dsn)
            if profile is None or not profile.enabled:
                return ("Perfil ODBC sin habilitar · " + item.source_dsn, "Ver conexión", "")
            if not self.runtime.dsn_is_available(item.source_dsn):
                return ("DSN no disponible · " + item.source_dsn, "Ver conexión", "")
        if item.status == "pending" and item.options.get("_automatic_recreation"):
            issue = self.runtime.automatic_catalog_issue(item.entry.owner, item.source_dsn)
            if issue:
                return (issue, "Ver conexión", "")
        if item.status == "failed":
            kind = classify_impala_failure(item.error)
            description = {
                FailureKind.DSN: "No se pudo abrir el DSN del trabajo",
                FailureKind.AUTHENTICATION: "La sesión de Impala requiere autenticación",
                FailureKind.PERMISSION: "Impala rechazó los permisos de la operación",
                FailureKind.CONNECTION: "Se perdió la conexión con Impala",
                FailureKind.TIMEOUT: "Se agotó el tiempo de espera",
                FailureKind.LOCKED: "La tabla está bloqueada",
                FailureKind.SOURCE: "Impala rechazó la tabla o la consulta",
            }.get(kind, "La operación quedó incompleta")
            if kind is FailureKind.DSN:
                return (description, "Ver conexión", "")
            return (description, "Ver detalle", item.job_id)
        return None

    def _open_queue_issue(self) -> None:
        selected = self._selected_queue_ids()
        if len(selected) != 1:
            return
        try:
            item = self.operation_queue.item(selected[0])
        except KeyError:
            return
        issue = self._queue_issue(item)
        if issue is None:
            return
        description, action, job_id = issue
        if job_id and self.runtime.journal.get_job(job_id):
            self._navigate(2, history_job_id=job_id)
            return
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Keeper · " + action.removeprefix("Ver ").capitalize())
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(description)
        reference = "DSN: {}\nTabla: {}".format(item.source_dsn, item.entry.table_name)
        if action == "Ver conexión":
            profile = self.runtime.settings.profile_for_dsn(item.source_dsn)
            guidance = (
                "El trabajo puede continuar cuando Keeper valide una medición vigente para este DSN."
                if item.status == "pending"
                and item.options.get("_automatic_recreation")
                and profile is not None
                and profile.enabled
                and self.runtime.dsn_is_available(item.source_dsn)
                else "Revise el DSN instalado y su perfil en Configuración > Impala."
            )
        else:
            guidance = operation_failure_message(
                item.error, operation=item.operation, table_name=item.entry.table_name
            ).message
        dialog.setInformativeText(reference + "\n\n" + guidance)
        if item.error:
            dialog.setDetailedText(item.error)
        dialog.exec()

    def _queue_selection_changed(self) -> None:
        self._update_queue_actions()
        self._update_queue_progress()

    def _focused_queue_item(
        self,
        items: List[QueueItem],
        running: List[QueueItem],
    ) -> Optional[QueueItem]:
        if self.pages.currentIndex() == 1:
            by_id = {item.queue_id: item for item in items}
            for queue_id in self._selected_queue_ids():
                selected = by_id.get(queue_id)
                if selected is not None:
                    return selected
        if running:
            return running[0]
        pending = [item for item in items if item.status == "pending"]
        if pending:
            return pending[0]
        return items[-1] if items else None

    def _update_queue_progress(self) -> None:
        if not hasattr(self, "batch_progress"):
            return
        # Catalog synchronization is a first-class operation outside the job
        # queue.  Do not let an empty queue overwrite its four-step progress
        # with the generic "TABLA 0%" / "LOTE 0%" state.
        if (
            self._catalog_sync_in_progress
            and self._active_operation == "catalog_sync"
        ):
            total = max(1, len(timeline_stages("catalog_sync")))
            current = max(0, min(self.execution_timeline.current, total))
            self.table_progress.setRange(0, total)
            self.table_progress.setValue(current)
            self.table_progress.setFormat("SINCRONIZACIÓN   %p%")
            self.batch_progress.setRange(0, total)
            self.batch_progress.setValue(current)
            self.batch_progress.setFormat("SINCRONIZACIÓN   %p%")
            self._update_live_indicator()
            return

        self.table_progress.setFormat("TABLA   %p%")
        self.batch_progress.setFormat("LOTE   %v/%m   %p%")
        session_items = [
            item for item in self.operation_queue.snapshot() if item.status != "canceled"
        ]
        if self._progress_batch_id:
            items = [
                item
                for item in session_items
                if item.batch_id == self._progress_batch_id
            ]
        else:
            live = [
                item
                for item in session_items
                if item.status in {"pending", "running", "canceling"}
            ]
            if live:
                self._progress_batch_id = live[-1].batch_id
                items = [
                    item
                    for item in session_items
                    if item.batch_id == self._progress_batch_id
                ]
            else:
                items = []
        completed = sum(
            1 for item in items if item.status in {"succeeded", "failed"}
        )
        self.batch_progress.setRange(0, max(1, len(items)))
        self.batch_progress.setValue(completed)
        running = [item for item in items if item.status in {"running", "canceling"}]
        if running:
            lead = running[0]
            self.table_progress.setRange(0, 100)
            self.table_progress.setValue(lead.progress_percent)
            self.table_progress_label.setText(
                "{} · {}/{} {}{}".format(
                    lead.entry.table_name,
                    lead.stage_current,
                    lead.stage_total,
                    lead.stage_label,
                    " · +{} en paralelo".format(len(running) - 1)
                    if len(running) > 1
                    else "",
                )
            )
        elif any(item.status == "pending" for item in items):
            self.table_progress.setRange(0, 1)
            self.table_progress.setValue(0)
            self.table_progress_label.setText(
                "Cola pausada" if self.operation_queue.paused else "Esperando ejecución"
            )
        else:
            self.table_progress.setRange(0, 1)
            self.table_progress.setValue(0)
            self.table_progress_label.setText("Sin proceso activo")

        # A selected queue row owns the timeline while the queue page is open.
        # Otherwise the latest live operation wins, including catalog sync and
        # recovery jobs that do not belong to the normal queue.
        selected_queue_ids = self._selected_queue_ids()
        explicit_queue_focus = bool(
            self.pages.currentIndex() == 1 and selected_queue_ids
        )
        # The counters always describe the active batch. On the Queue page,
        # however, the user may inspect any historical row without changing
        # that denominator or losing its timeline.
        focus_items = session_items if explicit_queue_focus else items
        focus_running = [
            item
            for item in focus_items
            if item.status in {"running", "canceling"}
        ]
        focused = self._focused_queue_item(focus_items, focus_running)
        if self._busy and self._active_operation and not explicit_queue_focus:
            if self.execution_timeline.operation != self._active_operation:
                self.execution_timeline.set_operation(self._active_operation)
        elif focused is not None:
            state = {
                "pending": "pending",
                "running": "running",
                "succeeded": "complete",
                "failed": "failed",
                "canceled": "canceled",
            }.get(focused.status, "pending")
            current = focused.stage_current
            if focused.status == "succeeded":
                current = focused.stage_total
            elif focused.status == "failed" and focused.stage_total:
                current = max(1, current)
            self.execution_timeline.set_progress(
                current,
                state,
                operation=focused.operation,
            )
        elif not self._busy:
            self.execution_timeline.reset()
        self._update_live_indicator()

    def _update_live_indicator(self) -> None:
        if not hasattr(self, "terminal_live_label"):
            return
        running = self._busy or bool(self._queue_workers)
        self.terminal_live_label.setText(
            "LIVE · {} ACTIVO{}".format(
                len(self._queue_workers),
                "S" if len(self._queue_workers) != 1 else "",
            )
            if self._queue_workers
            else ("LIVE · SISTEMA" if self._busy else "PINNED · IDLE")
        )
        self.terminal_live_label.setStyleSheet(
            "color:#07131F; background:#50DBAA; border-radius:7px; "
            "padding:3px 8px; font-size:9px; font-weight:800;"
            if running
            else ""
        )
        if hasattr(self, "refresh_button"):
            self.refresh_button.setEnabled(
                not self._busy
                and not self._queue_workers
                and self.runtime.dsn_discovery_complete
                and self.runtime.settings.impala_ready
                and self.runtime.dsn_is_available(
                    self.runtime.settings.impala.dsn
                )
            )
        if hasattr(self, "dsn_combo"):
            counts = self.operation_queue.counts()
            active_jobs = (
                counts.get("pending", 0)
                + counts.get("running", 0)
                + counts.get("canceling", 0)
            )
            self.dsn_combo.setEnabled(
                bool(
                    self.runtime.impala_dsns
                    or self.runtime.settings.impala.dsn.strip()
                )
                and self.runtime.dsn_discovery_complete
                and not self._busy
                and not self._queue_workers
                and not active_jobs
            )
            if hasattr(self, "temporary_database_input"):
                self.temporary_database_input.setEnabled(
                    not self._busy
                    and not self._queue_workers
                    and not active_jobs
                )
        self._update_recovery_actions()
        self._update_execution_footer()

    def _update_execution_footer(self) -> None:
        if not hasattr(self, "footer_execution_state"):
            return
        active_count = len(self._queue_workers) + (1 if self._busy else 0)
        pending_count = self.operation_queue.counts().get("pending", 0)
        if active_count:
            elapsed = self._current_elapsed_seconds()
            self.footer_execution_state.setText(
                "●  EJECUTANDO · {} ACTIVO{}{} · {}".format(
                    active_count,
                    "S" if active_count != 1 else "",
                    " · {} EN COLA".format(pending_count) if pending_count else "",
                    self._format_duration(elapsed),
                )
            )
            self.footer_execution_state.setProperty("state", "running")
            self.footer_execution_progress.setRange(0, 0)
        elif pending_count and self.operation_queue.paused:
            self.footer_execution_state.setText(
                "Ⅱ  COLA PAUSADA · {} PENDIENTE{}".format(
                    pending_count, "S" if pending_count != 1 else ""
                )
            )
            self.footer_execution_state.setProperty("state", "paused")
            self.footer_execution_progress.setRange(0, max(1, pending_count))
            self.footer_execution_progress.setValue(0)
        elif pending_count:
            self.footer_execution_state.setText(
                "○  EN ESPERA · {} PENDIENTE{}".format(
                    pending_count, "S" if pending_count != 1 else ""
                )
            )
            self.footer_execution_state.setProperty("state", "waiting")
            self.footer_execution_progress.setRange(0, max(1, pending_count))
            self.footer_execution_progress.setValue(0)
        else:
            self.footer_execution_state.setText("●  LISTO · SIN PROCESOS ACTIVOS")
            self.footer_execution_state.setProperty("state", "idle")
            self.footer_execution_progress.setRange(0, 1)
            self.footer_execution_progress.setValue(1)
        self.footer_execution_state.style().unpolish(self.footer_execution_state)
        self.footer_execution_state.style().polish(self.footer_execution_state)

    def _current_elapsed_seconds(self) -> float:
        starts = []
        for item in self.operation_queue.snapshot():
            if item.status not in {"running", "canceling"} or not item.started_at:
                continue
            try:
                started = datetime.fromisoformat(item.started_at)
            except ValueError:
                continue
            if started.tzinfo is not None:
                started = started.astimezone().replace(tzinfo=None)
            starts.append(started)
        if self._busy and self._busy_started_at is not None:
            starts.append(self._busy_started_at)
        if not starts:
            return 0.0
        return max(0.0, (datetime.now() - min(starts)).total_seconds())

    def _update_elapsed_display(self) -> None:
        elapsed = self._current_elapsed_seconds()
        active = self._busy or bool(self._queue_workers)
        if hasattr(self, "elapsed_time_label"):
            self.elapsed_time_label.setText(
                "TRANSCURRIDO  {}".format(self._format_duration(elapsed))
                if active
                else "TRANSCURRIDO  00:00:00"
            )
            if bool(self.elapsed_time_label.property("active")) != active:
                self.elapsed_time_label.setProperty("active", active)
                self.elapsed_time_label.style().unpolish(self.elapsed_time_label)
                self.elapsed_time_label.style().polish(self.elapsed_time_label)
        self._update_execution_footer()

    def _selected_history_job_id(self) -> str:
        rows = self.history_table.selectionModel().selectedRows()
        return self._history_job_id_at(rows[0].row()) if rows else ""

    def _update_recovery_actions(self) -> None:
        if not hasattr(self, "history_table"):
            return
        recoveries = self.runtime.pending_recoveries()
        self.recovery_count_label.setText("{} POR RECUPERAR".format(len(recoveries)))
        job_id = self._selected_history_job_id()
        recovery = next((item for item in recoveries if item["id"] == job_id), None)
        request = (recovery or {}).get("request") or {}
        dsn = str(request.get("source_dsn") or "").strip()
        can_act = recovery is not None and not self._busy and not self._queue_workers
        can_recover = bool(dsn and self.runtime.dsn_is_available(dsn))
        self.recovery_discard_button.setEnabled(can_act)
        self.recovery_button.setEnabled(can_act and can_recover)
        self.recovery_button.setToolTip(
            "Seleccione una recuperación en el Historial"
            if recovery is None
            else "La recuperación requiere que esté disponible el DSN original: {}".format(
                dsn or "no registrado"
            )
        )

    def _dismiss_pending_recoveries(self) -> None:
        if self._busy or self._queue_workers:
            return
        job_id = self._selected_history_job_id()
        recovery = next(
            (item for item in self.runtime.pending_recoveries() if item["id"] == job_id),
            None,
        )
        if recovery is None:
            self._refresh_history()
            return
        dsn = (recovery.get("request") or {}).get("source_dsn") or "No registrado"
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Keeper · Descartar recuperaciones")
        dialog.setIcon(QMessageBox.Icon.Warning)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText("¿Descartar la recuperación de {}?\nDSN: {}".format(
            recovery["table_name"], dsn
        ))
        dialog.setInformativeText(
            "Keeper dejará de reintentar este trabajo y lo conservará en el Historial "
            "como descartado.\n\nEsta acción no ejecuta SQL ni elimina tablas "
            "temporales o backups en Impala. Úsela únicamente para registros "
            "obsoletos que ya fueron revisados."
        )
        dismiss_button = dialog.addButton(
            "Descartar recuperación",
            QMessageBox.ButtonRole.DestructiveRole,
        )
        dialog.addButton(QMessageBox.StandardButton.Cancel)
        dialog.exec()
        if dialog.clickedButton() is not dismiss_button or self._busy or self._queue_workers:
            return
        dismissed = self.runtime.dismiss_pending_recoveries((job_id,))
        for recovery in dismissed:
            request = recovery.get("request") or {}
            source_dsn = str(request.get("source_dsn") or "").strip()
            schedule_slot = str(request.get("schedule_slot") or "").strip()
            if (
                source_dsn
                and schedule_slot
                and request.get("request_source") == "automatic"
            ):
                self._complete_automatic_recreation_cycle(
                    str(recovery.get("table_name") or ""),
                    source_dsn=source_dsn,
                    explicit_slot=schedule_slot,
                    outcome="canceled",
                    job_id=str(recovery.get("id") or ""),
                )
        self._append_terminal(
            "WARNING",
            "Recovery",
            "{} recuperación(es) descartadas por el usuario; no se ejecutó "
            "ninguna acción en Impala".format(len(dismissed)),
        )
        self.refresh_views()
        self.statusBar().showMessage(
            "{} recuperación(es) descartadas".format(len(dismissed)),
            6000,
        )

    def _start_recovery(self, automatic: bool = False) -> None:
        recoveries = self.runtime.pending_recoveries(automatic_only=automatic)
        if not automatic:
            job_id = self._selected_history_job_id()
            recoveries = [recovery for recovery in recoveries if recovery["id"] == job_id]
            if recoveries:
                dsn = str((recoveries[0].get("request") or {}).get("source_dsn") or "")
                if not dsn or not self.runtime.dsn_is_available(dsn):
                    self._update_recovery_actions()
                    return
        if self._busy or self._queue_workers or not recoveries:
            return
        self._last_recovery_attempt_at = datetime.now()
        self._recovery_table_keys = {
            (
                str((recovery.get("request") or {}).get("source_dsn") or "")
                .strip()
                .casefold(),
                str(recovery.get("table_name") or "").casefold(),
            )
            for recovery in recoveries
        }
        self._active_operation = "recreate"
        self.execution_timeline.set_operation("recreate")
        self._set_busy(True)
        self._append_terminal(
            "WARNING",
            "Recovery",
            "{} recuperación de {} recreación(es)".format(
                "Iniciando" if automatic else "Ejecutando",
                len(recoveries),
            ),
        )
        worker = FunctionWorker(
            lambda: self.runtime.recover_recreations(
                event_sink=self.bridge.engine_event.emit,
                include_manual=not automatic,
                job_ids=tuple(recovery["id"] for recovery in recoveries),
            )
        )
        worker.signals.result.connect(self._recovery_completed)
        worker.signals.error.connect(self._worker_failed)
        worker.signals.finished.connect(lambda: self._finish_recovery_worker(worker))
        self._workers.add(worker)
        self.thread_pool.start(worker)

    def _finish_recovery_worker(self, worker: FunctionWorker) -> None:
        self._recovery_table_keys.clear()
        self._finish_worker(worker)

    def _recovery_completed(self, results: List[BatchResult]) -> None:
        automatic_cycles_closed = False
        for result in results:
            automatic_cycles_closed = (
                self._complete_automatic_recreation_cycle(
                    result.table_name,
                    source_dsn=result.source_dsn,
                    outcome="succeeded" if result.succeeded else "failed",
                    job_id=result.job_id,
                )
                or automatic_cycles_closed
            )
        succeeded = sum(1 for result in results if result.succeeded)
        failed = len(results) - succeeded
        self._append_terminal(
            "SUCCESS" if not failed else "WARNING",
            "Recovery",
            "Recuperación finalizada: {} resueltas, {} pendientes".format(
                succeeded, failed
            ),
        )
        if failed and self.tray.isVisible():
            self.tray.showMessage(
                "Keeper · Recuperación pendiente",
                "{} recreación(es) necesitan otro intento o revisión manual.".format(
                    failed
                ),
                QSystemTrayIcon.MessageIcon.Warning,
                12000,
            )
        if automatic_cycles_closed:
            self._refresh_table()
        self._refresh_automation_center()

    def _start_backup_cleanup(self) -> None:
        backups = self.runtime.expired_backups()
        if self._busy or self._queue_workers or not backups:
            return
        self._last_cleanup_attempt_at = datetime.now()
        self._active_operation = "backup_cleanup"
        self.execution_timeline.set_operation("backup_cleanup")
        self._set_busy(True)
        self._append_terminal(
            "INFO",
            "Retention",
            "Verificando {} backup(s) cuya retención terminó".format(len(backups)),
        )
        worker = FunctionWorker(
            lambda: self.runtime.cleanup_expired_backups(
                event_sink=self.bridge.engine_event.emit
            )
        )
        worker.signals.result.connect(self._backup_cleanup_completed)
        worker.signals.error.connect(self._worker_failed)
        worker.signals.finished.connect(lambda: self._finish_worker(worker))
        self._workers.add(worker)
        self.thread_pool.start(worker)

    def _backup_cleanup_completed(self, results: List[BatchResult]) -> None:
        succeeded = sum(1 for result in results if result.succeeded)
        failed = len(results) - succeeded
        self._append_terminal(
            "SUCCESS" if not failed else "WARNING",
            "Retention",
            "Limpieza finalizada: {} eliminados, {} conservados por seguridad".format(
                succeeded, failed
            ),
        )

    def refresh_catalog(
        self,
        owner: Optional[str] = None,
        *,
        manual: bool = False,
        source_dsn: str = "",
        background: bool = False,
        notify_failure: bool = True,
    ) -> None:
        if self._busy:
            return
        if self._queue_workers:
            self.statusBar().showMessage(
                "La sincronización estará disponible al terminar los trabajos activos", 6000
            )
            return
        selected_owner = (owner or self._active_owner).strip()
        selected_dsn = str(
            source_dsn or self.runtime.settings.impala.dsn
        ).strip()
        if not selected_owner or not selected_dsn:
            return
        self._sync_owner = selected_owner
        self._sync_dsn = selected_dsn
        self._sync_is_manual = manual
        self._sync_notify_failure = notify_failure
        self._sync_updates_active_view = not background
        selected_profile = self.runtime.settings.profile_for_dsn(selected_dsn)
        attempted_at = (
            datetime.now(
                timezone_for_name(selected_profile.timezone_name)
            ).replace(tzinfo=None)
            if selected_profile is not None
            else datetime.now()
        )
        self._automatic_sync_attempts[
            (selected_dsn.casefold(), selected_owner.casefold())
        ] = attempted_at
        if selected_dsn.casefold() == self.runtime.settings.impala.dsn.casefold():
            self._last_sync_attempt_at = attempted_at
        self._catalog_sync_in_progress = True
        self._active_operation = "catalog_sync"
        self.execution_timeline.set_operation("catalog_sync")
        self._set_busy(True)
        # Replace the catalog immediately with an explicit activity state. This
        # prevents a blank/old table from looking like a validated DSN result.
        if self._sync_updates_active_view:
            self._show_catalog_syncing_state(selected_owner, reset=True)
        self._refresh_mode_status()
        self._refresh_last_refresh()
        self._append_terminal(
            "INFO",
            "Catálogo",
            "Consultando usuario {} mediante DSN {}".format(
                selected_owner, selected_dsn
            ),
        )
        worker = FunctionWorker(
            lambda: self.runtime.refresh_catalog(
                selected_owner,
                progress_sink=lambda current, label: self.bridge.timeline_progress.emit(
                    "catalog_sync", current, label
                ),
                source_dsn=selected_dsn,
            )
        )
        worker.signals.result.connect(self._catalog_refreshed)
        worker.signals.error.connect(self._catalog_failed)
        worker.signals.finished.connect(lambda: self._finish_worker(worker))
        self._workers.add(worker)
        self.thread_pool.start(worker)

    def _catalog_refreshed(self, count: int) -> None:
        self._catalog_sync_in_progress = False
        refresh = self.runtime.catalog.last_refresh(
            self._sync_owner, self._sync_dsn
        ) or {}
        status = refresh.get("status")
        if status == "unchanged":
            self._append_terminal(
                "INFO",
                "Catálogo",
                "La tabla central aún no publicó una carga nueva; "
                "se conservan el snapshot y los ajustes locales pendientes",
            )
        elif status == "rejected_stale":
            self._append_terminal(
                "WARNING",
                "Catálogo",
                "Se rechazó una carga central anterior al snapshot local",
            )
        elif status == "rejected_mutation":
            self._append_terminal(
                "WARNING",
                "Catálogo",
                "Se rechazó una carga modificada sin una nueva fecha de medición",
            )
        elif status == "empty":
            self._append_terminal(
                "SUCCESS",
                "Catálogo",
                "El DSN respondió correctamente; no se encontraron tablas para {}".format(
                    self._sync_owner
                ),
            )
        else:
            self._append_terminal(
                "SUCCESS", "Catálogo", "Snapshot actualizado: {} tablas".format(count)
            )
        conflicts = [
            change
            for change in self.runtime.catalog.pending_changes(
                self._sync_dsn
            )
            if change["state"] == "conflict"
        ]
        if conflicts and status in {"advanced", "initialized"}:
            message = (
                "La carga nueva dejó {} conflicto(s) para resolución manual".format(
                    len(conflicts)
                )
            )
            self._append_terminal("WARNING", "Reconciliación", message)
            if self.tray.isVisible():
                self.tray.showMessage(
                    "Keeper · Conflictos de catálogo",
                    message,
                    QSystemTrayIcon.MessageIcon.Warning,
                    12000,
                )
        if self._sync_updates_active_view:
            self._active_owner = self._sync_owner
            self._populate_owners(self._active_owner)
        self._sync_is_manual = False
        self._sync_notify_failure = True
        self.refresh_views()
        # Automation and threshold reminders react to the fresh snapshot
        # immediately instead of waiting for the next scheduler tick.
        now = datetime.now()
        self._evaluate_due_automatic_recreations(now)
        self._evaluate_due_reminders(now)

    def _catalog_failed(self, trace: str) -> None:
        self._catalog_sync_in_progress = False
        if self.execution_timeline.operation == "catalog_sync":
            self.execution_timeline.mark_failed()
        refresh = self.runtime.catalog.last_refresh(
            self._sync_owner, self._sync_dsn
        ) or {}
        raw_error = str(refresh.get("last_error") or technical_summary(trace))
        local_count = self.runtime.catalog.count(
            self._sync_owner, self._sync_dsn
        )
        failure = catalog_failure_message(
            raw_error,
            local_count=local_count,
            measured_at=str(refresh.get("measured_at") or ""),
        )
        self._append_terminal(
            "ERROR",
            "Catálogo",
            "Usuario {} · DSN {} · {}".format(
                self._sync_owner,
                self._sync_dsn,
                technical_summary(trace),
            ),
        )
        self._append_terminal("WARNING", "Continuidad local", failure.message)
        self.refresh_views()
        local_status = (
            "snapshot retenido pero oculto" if local_count else "sin snapshot previo"
        )
        self.statusBar().showMessage(
            "{} · {}".format(failure.title, local_status), 10000
        )
        notify_failure = self._sync_notify_failure
        if self._sync_is_manual:
            QMessageBox.warning(self, failure.title, failure.message)
        self._sync_is_manual = False
        self._sync_notify_failure = True
        if notify_failure and self.tray.isVisible():
            self.tray.showMessage(
                "Keeper · {}".format(failure.title),
                (
                    "No se actualizó el catálogo. El snapshot retenido permanecerá "
                    "oculto hasta validar este DSN."
                    if local_count
                    else "No se actualizó el catálogo y la lista permanecerá vacía."
                ),
                QSystemTrayIcon.MessageIcon.Warning,
                12000,
            )

        # A connection failure must not disable risk alerts based on the last
        # valid local snapshot.
        self._evaluate_due_reminders(datetime.now())

    def _worker_failed(self, trace: str) -> None:
        self._append_terminal("ERROR", "Sistema", technical_summary(trace))
        self._active_operation = None
        QMessageBox.critical(
            self,
            "Keeper · Error inesperado",
            "Keeper detuvo el proceso porque encontró un error inesperado. "
            "El detalle técnico quedó en la terminal; revíselo antes de reintentar.",
        )

    def _finish_worker(self, worker: FunctionWorker) -> None:
        self._workers.discard(worker)
        # Defensive cleanup for unexpected worker exits. Normal catalog result
        # and error handlers clear this before rebuilding the table view.
        if self._active_operation == "catalog_sync":
            self._catalog_sync_in_progress = False
        self._active_operation = None
        self._set_busy(False)
        QTimer.singleShot(0, self._dispatch_queue)

    def _set_busy(self, busy: bool) -> None:
        if busy and not self._busy:
            self._busy_started_at = datetime.now()
        elif not busy:
            self._busy_started_at = None
        self._busy = busy
        self.refresh_button.setEnabled(not busy)
        self.owner_combo.setEnabled(not busy)
        self.dsn_combo.setEnabled(not busy)
        self.temporary_database_input.setEnabled(not busy)
        if hasattr(self, "catalog_empty_retry"):
            self.catalog_empty_retry.setEnabled(not busy)
        self._update_live_indicator()
        self._selection_changed()
        if busy:
            is_catalog_sync = self._active_operation == "catalog_sync"
            self.refresh_button.setText(
                "Sincronizando…"
                if is_catalog_sync and not self._sidebar_collapsed
                else ("" if self._sidebar_collapsed else "Sincronizar")
            )
            self.statusBar().showMessage(
                "Sincronizando catálogo con Impala…"
                if is_catalog_sync
                else "Procesando…"
            )
            return
        self.refresh_button.setText(
            "" if self._sidebar_collapsed else "Sincronizar"
        )
        self._refresh_mode_status()
        self._refresh_last_refresh()
        source_state, _ = self._catalog_source_state()
        if self.runtime.settings.impala_ready and source_state == "failed":
            self.statusBar().showMessage(
                "Impala no disponible · la lista del DSN activo permanece vacía"
            )
        else:
            self.statusBar().showMessage("Keeper listo")

    def _append_engine_event(self, event: EngineEvent) -> None:
        details = dict(event.details or {})
        timeline_key = str(details.get("timeline_key") or "")
        bound = self.operation_queue.bind_event(
            event.table or "",
            str(details.get("source_dsn") or ""),
            event.job_id or "",
            int(details.get("stage_current") or 0),
            int(details.get("stage_total") or 0),
            str(details.get("stage_label") or ""),
            timeline_key,
        )
        if bound is not None:
            self._refresh_queue()
            if self.pages.currentIndex() == 5:
                self._automation_refresh_timer.start()
        stage_current = int(details.get("stage_current") or 0)
        stage_total = int(details.get("stage_total") or 0)
        selected_queue_ids = set(self._selected_queue_ids())
        selected_queue_owns_timeline = bool(
            self.pages.currentIndex() == 1 and selected_queue_ids
        )
        event_owns_timeline = (
            not selected_queue_owns_timeline
            or (bound is not None and bound.queue_id in selected_queue_ids)
        )
        if stage_current and stage_total and timeline_key and event_owns_timeline:
            final_steps = {
                "complete",
                "complete_stats",
                "confirm_purge",
                "confirm_owner",
                "confirm_backup_cleanup",
            }
            timeline_state = (
                "failed"
                if event.level.upper() in {"ERROR", "FAILED"}
                else "complete"
                if event.step in final_steps and event.level.upper() == "SUCCESS"
                else "running"
            )
            self.execution_timeline.set_progress(
                stage_current,
                timeline_state,
                operation=timeline_key,
            )
        elif (
            event.level.upper() in {"ERROR", "FAILED"}
            and timeline_key
            and event_owns_timeline
            and self.execution_timeline.operation == timeline_key
        ):
            self.execution_timeline.mark_failed()
        self._append_terminal(
            event.level,
            event.table or event.step,
            event.message,
            job_id=event.job_id or "",
            details=details,
        )
        sql = details.get("sql")
        if sql:
            self._append_terminal(
                "SQL", event.step, str(sql), job_id=event.job_id or ""
            )

    def _batch_progressed(self, progress: BatchProgress) -> None:
        self.batch_progress.setRange(0, max(1, progress.total))
        self.batch_progress.setValue(progress.completed)
        self.table_progress.setRange(0, 1)
        self.table_progress.setValue(1)
        state = "completada" if progress.succeeded else "con error"
        self.table_progress_label.setText(
            "{} · {}".format(progress.table_name, state)
        )
        if self._active_operation and timeline_stages(self._active_operation):
            total = len(timeline_stages(self._active_operation))
            self.execution_timeline.set_progress(
                total if progress.succeeded else max(1, self.execution_timeline.current),
                "complete" if progress.succeeded else "failed",
                operation=self._active_operation,
            )
        self._append_terminal(
            "SUCCESS" if progress.succeeded else "FAILED",
            "Lote",
            "[{}/{}] {} · {}".format(
                progress.completed,
                progress.total,
                progress.table_name,
                state,
            ),
        )

    def _timeline_progressed(
        self,
        operation: str,
        current: int,
        label: str,
    ) -> None:
        stages = timeline_stages(operation)
        if not stages:
            return
        if operation == "catalog_sync":
            total = len(stages)
            current = max(0, min(current, total))
            friendly_labels = {
                1: "Conectando con Impala",
                2: "Consultando tus tablas",
                3: "Validando la información recibida",
                4: "Actualizando Keeper",
            }
            friendly = friendly_labels.get(current, label)
            state = "complete" if current >= total else "running"
            self.execution_timeline.set_progress(
                current,
                state,
                operation=operation,
            )
            if hasattr(self, "catalog_sync_progress"):
                self.catalog_sync_progress.setRange(0, total)
                self.catalog_sync_progress.setValue(current)
            if hasattr(self, "catalog_sync_detail"):
                self.catalog_sync_detail.setText(
                    "{}. Keeper mantendrá esta vista actualizada al finalizar.".format(
                        friendly
                    )
                )
            self.table_progress.setRange(0, total)
            self.table_progress.setValue(current)
            self.table_progress.setFormat("SINCRONIZACIÓN   %p%")
            self.batch_progress.setRange(0, total)
            self.batch_progress.setValue(current)
            self.batch_progress.setFormat("SINCRONIZACIÓN   %p%")
            self.table_progress_label.setText(
                "Sincronización · {}/{} · {}".format(current, total, friendly)
            )
            self._update_live_indicator()
            return

        self.execution_timeline.set_progress(
            current,
            "running",
            operation=operation,
        )
        # A timeline signal announces that an stage has started. Even the last
        # stage must remain below 100% until _batch_progressed confirms success.
        in_progress_percent = min(
            99,
            int(max(0, current) * 100 / max(1, len(stages))),
        )
        self.table_progress.setRange(0, 100)
        self.table_progress.setValue(in_progress_percent)
        self.table_progress.setFormat("TABLA   %p%")
        self.batch_progress.setFormat("LOTE   %v/%m   %p%")
        self.table_progress_label.setText(
            "{} · {}/{} {}".format(
                timeline_title(operation), current, len(stages), label
            )
        )

    def _append_terminal(
        self,
        level: str,
        context: str,
        message: str,
        *,
        job_id: str = "",
        details: Optional[Dict[str, Any]] = None,
        created_at: str = "",
    ) -> None:
        timestamp = self._short_datetime(created_at)[11:19] if created_at else ""
        record = {
            "time": timestamp or datetime.now().strftime("%H:%M:%S"),
            "level": level.upper(),
            "context": context.replace("\n", " "),
            "message": str(message),
            "job_id": job_id,
            "details": dict(details or {}),
        }
        self._terminal_records.append(record)
        if len(self._terminal_records) > 3000:
            del self._terminal_records[: len(self._terminal_records) - 3000]
        if self._terminal_record_matches(record):
            self.terminal.append(self._terminal_record_html(record))
            if self._busy or self._queue_workers:
                self._pin_terminal_to_latest()
                QTimer.singleShot(0, self._pin_terminal_to_latest)

    def _pin_terminal_to_latest(self) -> None:
        """Keep live output anchored to the newest event during execution."""
        if not hasattr(self, "terminal"):
            return
        cursor = self.terminal.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.terminal.setTextCursor(cursor)
        self.terminal.ensureCursorVisible()
        scroll = self.terminal.verticalScrollBar()
        scroll.setValue(scroll.maximum())

    def _terminal_record_matches(self, record: Dict[str, Any]) -> bool:
        requested_level = str(self.terminal_level_filter.currentData() or "")
        level = str(record["level"])
        normalized = "ERROR" if level == "FAILED" else level
        if requested_level and normalized != requested_level:
            return False
        if (
            level == "SQL"
            and not self.terminal_show_sql.isChecked()
            and requested_level != "SQL"
        ):
            return False
        query = self.terminal_search.text().strip().casefold()
        if query:
            haystack = " ".join(
                (
                    str(record.get("job_id") or ""),
                    str(record.get("context") or ""),
                    str(record.get("message") or ""),
                    json.dumps(record.get("details") or {}, ensure_ascii=False),
                )
            ).casefold()
            if query not in haystack:
                return False
        return True

    def _terminal_record_html(self, record: Dict[str, Any]) -> str:
        colors = {
            "INFO": "#7DD3FC",
            "SUCCESS": "#86EFAC",
            "ERROR": "#FDA4AF",
            "FAILED": "#FDA4AF",
            "WARNING": "#FCD34D",
            "SQL": "#C4B5FD",
        }
        level = str(record["level"])
        color = colors.get(level, "#CBD5E1")
        level_text = level[:7].ljust(7)
        short_id = str(record.get("job_id") or "")[:8].upper().ljust(8, "·")
        context_text = str(record["context"])[:28].ljust(28)
        rendered = (
            '<pre style="margin:0; white-space:pre-wrap; font-family:Consolas, '
            '\'Cascadia Mono\', monospace; font-size:11px">'
            '<span style="color:#64748B">{}</span>  '
            '<span style="color:{}; font-weight:600">{}</span>  '
            '<span style="color:#5F718A">#{}</span>  '
            '<span style="color:#94A3B8">{}</span>  '
            '<span style="color:#E2E8F0">{}</span></pre>'.format(
                html.escape(str(record["time"])),
                color,
                html.escape(level_text),
                html.escape(short_id),
                html.escape(context_text),
                html.escape(str(record["message"])),
            )
        )
        details = dict(record.get("details") or {})
        if not self.terminal_show_sql.isChecked():
            details.pop("sql", None)
        if self.terminal_show_details.isChecked() and details:
            rendered += (
                '<pre style="margin:0 0 2px 227px; white-space:pre-wrap; '
                'font-family:Consolas, monospace; font-size:10px; color:#7F91AA">'
                "↳ {}</pre>".format(
                    html.escape(json.dumps(details, ensure_ascii=False, default=str))
                )
            )
        return rendered

    def _render_terminal(self, *args) -> None:
        if not hasattr(self, "terminal"):
            return
        self.terminal.clear()
        records = [
            record
            for record in self._terminal_records
            if self._terminal_record_matches(record)
        ]
        for record in records[-1200:]:
            self.terminal.append(self._terminal_record_html(record))
        self._pin_terminal_to_latest()

    def _terminal_search_changed(self, text: str) -> None:
        if (
            self._terminal_job_focus
            and text.strip().casefold() != self._terminal_job_focus[:8].casefold()
        ):
            self._terminal_job_focus = ""
        self._terminal_filter_timer.start()

    def _visible_terminal_records(self) -> List[Dict[str, Any]]:
        return [
            record
            for record in self._terminal_records
            if self._terminal_record_matches(record)
        ]

    def _copy_terminal_selection(self) -> None:
        cursor = self.terminal.textCursor()
        selected = cursor.selectedText().replace("\u2029", "\n")
        QApplication.clipboard().setText(selected or cursor.block().text())
        self.statusBar().showMessage("Línea o selección copiada", 3500)

    def _export_terminal(self) -> None:
        export_token = self._terminal_job_focus[:8] or datetime.now().strftime(
            "%Y%m%d_%H%M%S"
        )
        path, selected_filter = QFileDialog.getSaveFileName(
            self,
            "Descargar log visible",
            "keeper_terminal_{}.txt".format(export_token),
            "Texto (*.txt);;JSON (*.json)",
        )
        if not path:
            return
        records = self._visible_terminal_records()
        target = Path(path)
        try:
            if target.suffix.casefold() == ".json" or "JSON" in selected_filter:
                if target.suffix.casefold() != ".json":
                    target = target.with_suffix(".json")
                target.write_text(
                    json.dumps(records, ensure_ascii=False, indent=2, default=str),
                    encoding="utf-8",
                )
            else:
                if target.suffix.casefold() != ".txt":
                    target = target.with_suffix(".txt")
                target.write_text(self.terminal.toPlainText(), encoding="utf-8")
        except (OSError, TypeError, ValueError) as error:
            self._append_terminal(
                "ERROR", "Terminal", "No fue posible guardar el log: {}".format(error)
            )
            QMessageBox.warning(
                self,
                "Keeper · Exportación",
                "No fue posible guardar el log.\n\n{}".format(error),
            )
            return
        self.statusBar().showMessage("Log guardado en {}".format(target), 6000)

    def _clear_terminal_view(self) -> None:
        self._terminal_records.clear()
        self.terminal.clear()
        self.statusBar().showMessage(
            "Vista de terminal limpia; la bitácora auditable se conserva", 5000
        )

    def _load_terminal_history(self) -> None:
        if self._terminal_history_loaded:
            return
        self._terminal_history_loaded = True
        for log in self.runtime.journal.recent_logs(100):
            self._append_terminal(
                log["level"],
                log["step"],
                log["message"],
                job_id=log["job_id"],
                details=log["details"],
                created_at=log["created_at"],
            )
            sql = log["details"].get("sql") if log["details"] else None
            if sql:
                self._append_terminal(
                    "SQL",
                    log["step"],
                    str(sql),
                    job_id=log["job_id"],
                    created_at=log["created_at"],
                )
        if not self.runtime.dsn_discovery_complete:
            self._append_terminal(
                "INFO",
                "ODBC",
                "Detectando conexiones de Impala en segundo plano",
            )
        elif self.runtime.settings.impala_ready:
            self._append_terminal(
                "INFO",
                "Sistema",
                "Keeper conectado para usar Impala mediante {}".format(
                    self.runtime.settings.impala.dsn
                ),
            )
        else:
            if len(self.runtime.impala_dsns) > 1:
                self._append_terminal(
                    "WARNING",
                    "ODBC",
                    "Hay varios DSN de Impala disponibles; seleccione uno en la "
                    "barra lateral para continuar",
                )
            else:
                self._append_terminal(
                    "ERROR",
                    "ODBC",
                    "No se detectó un DSN de Impala; configure uno para continuar",
                )
        pending = len(self.runtime.pending_recoveries())
        if pending:
            self._append_terminal(
                "WARNING",
                "Recovery",
                "{} recreación(es) interrumpidas están protegidas y pendientes de recuperación".format(
                    pending
                ),
            )

    def _refresh_history(self, *, focus_job_id: str = "") -> None:
        self._refresh_history_filters()
        try:
            jobs = self.runtime.journal.list_jobs(**self._history_filters())
        except ValueError:
            if focus_job_id:
                jobs = []
            else:
                self.statusBar().showMessage(
                    "Use fechas válidas en formato YYYY-MM-DD", 7000
                )
                return
        selected_id = focus_job_id or self._selected_history_job_id()
        if focus_job_id and not any(job["id"] == focus_job_id for job in jobs):
            jobs = self.runtime.journal.list_jobs(job_id=focus_job_id) + jobs
        self._visible_history_jobs = jobs
        self._history_job_ids = [job["id"] for job in jobs]
        sort_column = self.history_table.horizontalHeader().sortIndicatorSection()
        sort_order = self.history_table.horizontalHeader().sortIndicatorOrder()
        sorting_enabled = self.history_table.isSortingEnabled()
        self.history_table.blockSignals(True)
        self.history_table.clearSelection()
        self.history_table.setSortingEnabled(False)
        self.history_table.setRowCount(len(jobs))
        labels = {
            "recreate": "Recreación",
            "purge": "Depuración",
            "compute_stats": "Compute stats",
            "change_owner": "Cambio de dueño",
        }
        status_order = {
            "running": 0,
            "recovery_required": 1,
            "interrupted": 2,
            "failed": 3,
            "rolled_back": 4,
            "canceled": 5,
            "succeeded": 6,
        }
        for row, job in enumerate(jobs):
            values = (
                "▸",
                self._short_datetime(job["created_at"]),
                job.get("actor_user") or "—",
                job.get("computer_name") or "—",
                job.get("source_dsn") or "DSN no registrado",
                labels.get(job["operation"], job["operation"]),
                job["table_name"],
                {
                    "succeeded": "completado",
                    "recovery_required": "recuperación pendiente",
                    "interrupted": "interrumpido",
                    "rolled_back": "revertido con seguridad",
                    "canceled": "descartado",
                    "failed": "fallido",
                    "running": "en ejecución",
                }.get(job["status"], job["status"]),
                self._format_duration(float(job.get("duration_seconds") or 0.0)),
                self._short_datetime(job["finished_at"] or ""),
                job["error"] or "",
            )
            sort_values = (
                job["id"].casefold(),
                str(job["created_at"] or ""),
                str(job.get("actor_user") or "").casefold(),
                str(job.get("computer_name") or "").casefold(),
                str(job.get("source_dsn") or "").casefold(),
                labels.get(job["operation"], job["operation"]).casefold(),
                str(job["table_name"] or "").casefold(),
                status_order.get(job["status"], 99),
                float(job.get("duration_seconds") or 0.0),
                str(job["finished_at"] or ""),
                str(job["error"] or "").casefold(),
            )
            for column, (value, sort_value) in enumerate(zip(values, sort_values)):
                item = SortableTableItem(value, sort_value)
                item.setToolTip(str(value))
                if column == 0:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    item.setData(Qt.ItemDataRole.UserRole, job["id"])
                self.history_table.setItem(row, column, item)
        self.history_table.setSortingEnabled(sorting_enabled)
        if sorting_enabled and sort_column >= 0:
            self.history_table.sortItems(sort_column, sort_order)
        self.history_table.blockSignals(False)
        if self._history_detail_job_id not in self._history_job_ids:
            self._close_history_detail()
        elif self.history_detail_frame.isVisible():
            marker = next(
                (
                    self.history_table.item(row, 0)
                    for row in range(self.history_table.rowCount())
                    if self._history_job_id_at(row) == self._history_detail_job_id
                ),
                None,
            )
            if marker:
                marker.setText("▾")
        self._history_selection_changed()
        if selected_id:
            for row in range(self.history_table.rowCount()):
                if self._history_job_id_at(row) == selected_id:
                    self.history_table.setCurrentCell(row, 1)
                    if focus_job_id:
                        self.history_table.scrollToItem(self.history_table.item(row, 1))
                        if self._history_detail_job_id != focus_job_id:
                            self._show_job_logs(row, 1)
                    break

    def _refresh_history_filters(self) -> None:
        for combo, column, placeholder in (
            (self.history_filter_user, "actor_user", "Todos los usuarios"),
            (self.history_filter_equipment, "computer_name", "Todos los equipos"),
            (self.history_filter_dsn, "source_dsn", "Todas las conexiones"),
        ):
            current = str(combo.currentData() or "")
            values = self.runtime.journal.filter_values(column)
            combo.blockSignals(True)
            combo.clear()
            combo.addItem(placeholder, "")
            for value in values:
                combo.addItem(value, value)
            index = combo.findData(current)
            combo.setCurrentIndex(index if index >= 0 else 0)
            combo.blockSignals(False)

    def _history_filters(self) -> Dict[str, str]:
        return {
            "actor_user": str(self.history_filter_user.currentData() or ""),
            "computer_name": str(
                self.history_filter_equipment.currentData() or ""
            ),
            "source_dsn": str(self.history_filter_dsn.currentData() or ""),
            "operation": str(self.history_filter_operation.currentData() or ""),
            "status": str(self.history_filter_status.currentData() or ""),
            "table_query": self.history_filter_table.text().strip(),
            "date_from": self.history_date_from.text().strip(),
            "date_to": self.history_date_to.text().strip(),
        }

    def _clear_history_filters(self) -> None:
        self.history_filter_user.setCurrentIndex(0)
        self.history_filter_equipment.setCurrentIndex(0)
        self.history_filter_dsn.setCurrentIndex(0)
        self.history_filter_operation.setCurrentIndex(0)
        self.history_filter_status.setCurrentIndex(0)
        self.history_filter_table.clear()
        self.history_date_from.clear()
        self.history_date_to.clear()
        self._refresh_history()

    def _export_history(self) -> None:
        jobs = list(getattr(self, "_visible_history_jobs", []))
        if not jobs:
            QMessageBox.information(
                self, "Keeper · Historial", "No hay registros visibles para exportar."
            )
            return
        path, selected_filter = QFileDialog.getSaveFileName(
            self,
            "Exportar historial visible",
            "keeper_auditoria_{}.csv".format(datetime.now().strftime("%Y%m%d_%H%M%S")),
            "CSV (*.csv);;JSON (*.json)",
        )
        if not path:
            return
        target = Path(path)
        try:
            if target.suffix.casefold() == ".json" or "JSON" in selected_filter:
                if target.suffix.casefold() != ".json":
                    target = target.with_suffix(".json")
                target.write_text(
                    json.dumps(jobs, ensure_ascii=False, indent=2, default=str),
                    encoding="utf-8",
                )
            else:
                if target.suffix.casefold() != ".csv":
                    target = target.with_suffix(".csv")
                with target.open("w", encoding="utf-8-sig", newline="") as stream:
                    writer = csv.DictWriter(stream, fieldnames=list(jobs[0].keys()))
                    writer.writeheader()
                    writer.writerows(jobs)
        except (OSError, TypeError, ValueError, csv.Error) as error:
            self._append_terminal(
                "ERROR", "Historial", "No fue posible exportar: {}".format(error)
            )
            QMessageBox.warning(
                self,
                "Keeper · Exportación",
                "No fue posible guardar el reporte.\n\n{}".format(error),
            )
            return
        self.statusBar().showMessage(
            "Reporte de auditoría guardado en {}".format(target), 6000
        )

    def _history_selection_changed(self) -> None:
        if not hasattr(self, "history_detail_button"):
            return
        self.history_detail_button.setEnabled(
            bool(self.history_table.selectionModel().selectedRows())
        )
        self._update_recovery_actions()

    def _toggle_selected_history_detail(self) -> None:
        selected = self.history_table.selectionModel().selectedRows()
        if selected:
            self._show_job_logs(selected[0].row(), 0)

    def _close_history_detail(self) -> None:
        if not hasattr(self, "history_detail_frame"):
            return
        previous = self._history_detail_job_id
        self._history_detail_job_id = ""
        self.history_detail_frame.hide()
        self.history_detail_button.setText("▾  Ver detalle y log")
        for row in range(self.history_table.rowCount()):
            if self._history_job_id_at(row) == previous:
                marker = self.history_table.item(row, 0)
                if marker:
                    marker.setText("▸")
                break

    def _history_job_id_at(self, row: int) -> str:
        if row < 0 or row >= self.history_table.rowCount():
            return ""
        marker = self.history_table.item(row, 0)
        return str(marker.data(Qt.ItemDataRole.UserRole) or "") if marker else ""

    def _show_job_logs(self, row: int, column: int) -> None:
        job_id = self._history_job_id_at(row)
        if not job_id:
            return
        if self._history_detail_job_id == job_id and self.history_detail_frame.isVisible():
            self._close_history_detail()
            return
        self._close_history_detail()
        job = self.runtime.journal.get_job(job_id) or {}
        logs = self.runtime.journal.logs_for_job(job_id)
        lines = []
        for log in logs:
            created = self._short_datetime(log.get("created_at") or "")
            stamp = created[11:19] if len(created) >= 19 else created
            lines.append(
                "{:<8}  {:<7}  {:<24}  {}".format(
                    stamp,
                    str(log.get("level") or "INFO")[:7],
                    str(log.get("step") or "")[:24],
                    str(log.get("message") or "").replace("\n", " "),
                )
            )
            details = log.get("details") or {}
            sql = details.get("sql")
            if sql:
                lines.append("          SQL      {:<24}  {}".format("", sql))
            extra = {key: value for key, value in details.items() if key != "sql"}
            if extra:
                lines.append(
                    "          DETALLE  {:<24}  {}".format(
                        "", json.dumps(extra, ensure_ascii=False, default=str)
                    )
                )
        self._history_detail_job_id = job_id
        self.history_detail_title.setText(
            "TRABAJO #{}  ·  DURACIÓN {}  ·  {} EVENTO(S)".format(
                job_id[:8].upper(),
                self._format_duration(float(job.get("duration_seconds") or 0.0)),
                len(logs),
            )
        )
        recovery = next(
            (item for item in self.runtime.pending_recoveries() if item["id"] == job_id),
            None,
        )
        if recovery:
            stage = {
                "planned": "Preparación",
                "staging": "Copia en curso",
                "staged": "Copia preparada",
                "original_backed_up": "Original respaldada",
                "cutover": "Intercambio",
                "verified": "Verificación",
                "rolling_back": "Reversión",
                "manual_review": "Revisión manual",
            }.get(recovery["state"], recovery["state"])
            dsn = (recovery.get("request") or {}).get("source_dsn") or "No registrado"
            self.history_recovery_context.setText(
                "{} · DSN {} · Etapa registrada: {}".format(recovery["table_name"], dsn, stage)
            )
        self.history_recovery_context.setVisible(recovery is not None)
        self.history_detail_log.setPlainText(
            "\n".join(lines) if lines else "Este trabajo no tiene eventos registrados."
        )
        marker = self.history_table.item(row, 0)
        if marker:
            marker.setText("▾")
        self.history_detail_button.setText("▴  Ocultar detalle")
        self.history_detail_frame.show()
        self.statusBar().showMessage(
            "Log expandido para el trabajo #{}".format(job_id[:8].upper()), 5000
        )

    def _refresh_reminders(self) -> None:
        settings = self.runtime.settings.reminders
        evaluator = ReminderEvaluator(
            settings,
            self.runtime.settings.risk_window_start_day,
            self.runtime.settings.risk_window_end_day,
        )
        risks = evaluator.watch_candidates(self._owner_entries())
        start_day = self.runtime.settings.risk_window_start_day
        end_day = self.runtime.settings.risk_window_end_day
        soon = sum(1 for risk in risks if 10 <= risk.entry.age_days < start_day)
        urgent = sum(
            1 for risk in risks if start_day <= risk.entry.age_days <= end_day
        )
        critical = sum(1 for risk in risks if risk.entry.age_days > end_day)
        attention_start = min(10, start_day)
        self._watch_table_names = [risk.entry.table_name for risk in risks]
        self.open_watch_button.setEnabled(bool(risks))
        self.watch_policy_label.setText(
            "Usuario {} · atención vigente desde {} días · riesgo {}–{} días".format(
                self._active_owner, attention_start, start_day, end_day
            )
        )
        self.watch_summary_count.setText(
            "{} tabla(s) requieren atención".format(len(risks))
            if risks
            else "Sin tablas que requieran atención"
        )
        watch_bands = []
        if start_day > 10:
            watch_bands.append("10–{} días: {}".format(start_day - 1, soon))
        watch_bands.append("{}–{} días: {}".format(start_day, end_day, urgent))
        watch_bands.append("{}+ días: {}".format(end_day + 1, critical))
        self.watch_summary_detail.setText("  ·  ".join(watch_bands))
        policy_state = ""
        if settings.muted_until_date == datetime.now().date().isoformat():
            policy_state = " · silenciados por hoy"
        elif settings.snoozed_until:
            try:
                snoozed = datetime.fromisoformat(settings.snoozed_until)
                if snoozed > datetime.now():
                    policy_state = " · pospuestos hasta {}".format(
                        snoozed.strftime("%H:%M")
                    )
            except ValueError:
                pass
        self.reminder_policy_label.setText(
            "{} recordatorio(s) configurado(s) · usuario {}{}".format(
                len(settings.rules), self._active_owner, policy_state
            )
        )
        schedule_column = (
            self.reminder_schedule_table.horizontalHeader().sortIndicatorSection()
        )
        schedule_order = (
            self.reminder_schedule_table.horizontalHeader().sortIndicatorOrder()
        )
        schedule_sorting = self.reminder_schedule_table.isSortingEnabled()
        self.reminder_schedule_table.setSortingEnabled(False)
        self.reminder_schedule_table.setRowCount(len(settings.rules))
        for row, rule in enumerate(settings.rules):
            trigger, schedule, threshold = reminder_rule_display(
                rule, self.runtime.settings.risk_window_start_day
            )
            values = (
                trigger,
                schedule,
                threshold,
                reminder_rule_status(rule, settings.enabled),
            )
            for column, value in enumerate(values):
                item = SortableTableItem(value)
                if column != 1:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.reminder_schedule_table.setItem(row, column, item)
        self.reminder_schedule_table.setSortingEnabled(schedule_sorting)
        if schedule_sorting and schedule_column >= 0:
            self.reminder_schedule_table.sortItems(schedule_column, schedule_order)

        risk_column = self.reminder_table.horizontalHeader().sortIndicatorSection()
        risk_order = self.reminder_table.horizontalHeader().sortIndicatorOrder()
        risk_sorting = self.reminder_table.isSortingEnabled()
        self.reminder_table.setSortingEnabled(False)
        self.reminder_table.setRowCount(len(risks))
        for row, risk in enumerate(risks):
            values = (
                risk.entry.table_name,
                risk.entry.owner,
                "{} días".format(risk.entry.age_days),
                "{:.2f} GB".format(risk.entry.size_gb),
                risk.label,
            )
            sort_values = (
                risk.entry.table_name.casefold(),
                risk.entry.owner.casefold(),
                int(risk.entry.age_days),
                float(risk.entry.size_gb),
                {"soon": 1, "recreate": 2, "critical": 3}.get(risk.key, 0),
            )
            for column, (value, sort_value) in enumerate(zip(values, sort_values)):
                item = SortableTableItem(value, sort_value)
                if column >= 2:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.reminder_table.setItem(row, column, item)
        self.reminder_table.setSortingEnabled(risk_sorting)
        if risk_sorting and risk_column >= 0:
            self.reminder_table.sortItems(risk_column, risk_order)

    def _show_actionable_reminder(self, notifications) -> None:
        rule_ids = []
        for notification in notifications:
            rule_ids.append(notification.rule.rule_id)
        start_day = self.runtime.settings.risk_window_start_day
        end_day = self.runtime.settings.risk_window_end_day
        risks = [
            risk
            for notification in notifications
            for risk in notification.risks
        ]
        risks_by_table = {risk.entry.table_name: risk for risk in risks}
        risks = list(risks_by_table.values())
        soon = sum(1 for risk in risks if 10 <= risk.entry.age_days < start_day)
        urgent = sum(
            1 for risk in risks if start_day <= risk.entry.age_days <= end_day
        )
        critical = sum(1 for risk in risks if risk.entry.age_days > end_day)
        self._active_reminder_rule_ids = list(dict.fromkeys(rule_ids))
        self._active_reminder_tables = list(risks_by_table)
        self._active_reminder_owner = self._active_owner
        bands = []
        if start_day > 10:
            bands.append("10–{} días: {}".format(start_day - 1, soon))
        bands.append("{}–{} días: {}".format(start_day, end_day, urgent))
        bands.append("{}+ días: {}".format(end_day + 1, critical))
        self.reminder_action_summary.setText(
            "{} tablas requieren atención · {}".format(
                len(risks), " · ".join(bands)
            )
        )
        self.reminder_action_banner.show()
        self.tray_open_risks_action.setEnabled(bool(risks))
        self.tray_snooze_action.setEnabled(bool(risks))
        self.tray_mute_action.setEnabled(bool(risks))

    def _open_reminder_center(self) -> None:
        self._restore_window()
        if self._active_reminder_tables:
            self._navigate(4)

    def _open_watch_tables(self) -> None:
        tables = set(self._watch_table_names)
        if not tables:
            self.statusBar().showMessage("No hay tablas que requieran atención", 4000)
            return
        self._restore_window()
        self._navigate(0)
        self._marked_table_names.clear()
        self._set_catalog_filter("")
        self.search.clear()
        first_row = -1
        self.table.blockSignals(True)
        for row in range(self.table.rowCount()):
            is_risk = self._table_name_at_row(row) in tables
            self._set_selection_checked(self.table.item(row, 0), is_risk)
            if is_risk and first_row < 0:
                first_row = row
        self.table.blockSignals(False)
        self._selection_changed()
        if first_row >= 0:
            self.table.setCurrentCell(first_row, 1)
            self.table.scrollToItem(self.table.item(first_row, 1))

    def _open_risky_tables(self) -> None:
        tables = set(self._active_reminder_tables)
        self._restore_window()
        if self._active_reminder_owner:
            self._active_owner = self._active_reminder_owner
            self._populate_owners(self._active_owner)
        self._navigate(0)
        self._marked_table_names.clear()
        self._set_catalog_filter("")
        self.search.clear()
        first_row = -1
        self.table.blockSignals(True)
        for row in range(self.table.rowCount()):
            is_risk = self._table_name_at_row(row) in tables
            self._set_selection_checked(
                self.table.item(row, 0), is_risk
            )
            if is_risk and first_row < 0:
                first_row = row
        self.table.blockSignals(False)
        self._selection_changed()
        if first_row >= 0:
            self.table.setCurrentCell(first_row, 1)
            self.table.scrollToItem(self.table.item(first_row, 1))

    def _snooze_reminders(self) -> None:
        settings = self.runtime.settings.reminders
        previous_snooze = settings.snoozed_until
        previous_mute = settings.muted_until_date
        previous_slots = {
            rule.rule_id: rule.last_notified_slot for rule in settings.rules
        }
        settings.snoozed_until = (datetime.now() + timedelta(hours=1)).isoformat()
        settings.muted_until_date = ""
        active_ids = set(self._active_reminder_rule_ids)
        for rule in settings.rules:
            if rule.rule_id in active_ids:
                rule.last_notified_slot = ""
        try:
            self.runtime.settings = self.runtime.settings_store.save_user_settings(
                self.runtime.settings
            )
        except (OSError, TypeError, ValueError) as error:
            settings.snoozed_until = previous_snooze
            settings.muted_until_date = previous_mute
            for rule in settings.rules:
                rule.last_notified_slot = previous_slots.get(rule.rule_id, "")
            QMessageBox.warning(
                self,
                "Keeper · Recordatorios",
                "No fue posible guardar la pausa.\n\n{}".format(error),
            )
            return
        self.reminder_action_banner.hide()
        self.tray_open_risks_action.setEnabled(False)
        self.tray_snooze_action.setEnabled(False)
        self.tray_mute_action.setEnabled(False)
        self._active_reminder_rule_ids = []
        self._active_reminder_tables = []
        self._active_reminder_owner = ""
        self._append_terminal(
            "INFO", "Recordatorios", "Avisos pospuestos durante una hora"
        )
        self._refresh_reminders()

    def _mute_reminders_today(self) -> None:
        settings = self.runtime.settings.reminders
        previous_snooze = settings.snoozed_until
        previous_mute = settings.muted_until_date
        settings.muted_until_date = datetime.now().date().isoformat()
        settings.snoozed_until = ""
        try:
            self.runtime.settings = self.runtime.settings_store.save_user_settings(
                self.runtime.settings
            )
        except (OSError, TypeError, ValueError) as error:
            settings.snoozed_until = previous_snooze
            settings.muted_until_date = previous_mute
            QMessageBox.warning(
                self,
                "Keeper · Recordatorios",
                "No fue posible silenciar los avisos.\n\n{}".format(error),
            )
            return
        self.reminder_action_banner.hide()
        self.tray_open_risks_action.setEnabled(False)
        self.tray_snooze_action.setEnabled(False)
        self.tray_mute_action.setEnabled(False)
        self._active_reminder_rule_ids = []
        self._active_reminder_tables = []
        self._active_reminder_owner = ""
        self._append_terminal(
            "INFO", "Recordatorios", "Avisos silenciados por el resto del día"
        )
        self._refresh_reminders()

    @staticmethod
    def _short_datetime(value: str) -> str:
        return format_bogota_timestamp(value)

    @staticmethod
    def _snapshot_datetime(value: str) -> str:
        # Impala ODBC entrega fecha_medicion como UTC sin offset. Los valores que
        # ya incluyen zona se convierten una sola vez dentro del formateador.
        return format_bogota_timestamp(value, assume_utc_for_naive=True)

    @staticmethod
    def _format_duration(seconds: float) -> str:
        value = max(0, int(seconds))
        days, remainder = divmod(value, 86_400)
        hours, remainder = divmod(remainder, 3_600)
        minutes, secs = divmod(remainder, 60)
        clock = "{:02d}:{:02d}:{:02d}".format(hours, minutes, secs)
        return "{} d {}".format(days, clock) if days else clock

    def _refresh_mode_status(self) -> None:
        dsn = self.runtime.settings.impala.dsn.strip()
        if not self.runtime.dsn_discovery_complete:
            self.mode_label.setText("● DETECTANDO ODBC")
            self.mode_label.setStyleSheet("color:#53DDF5; font-weight:800;")
            self.mode_label.setToolTip(
                "Keeper está detectando las conexiones de Impala en segundo plano"
            )
            return
        if dsn and not self.runtime.dsn_is_available(dsn):
            self.mode_label.setText("● IMPALA NO DISPONIBLE")
            self.mode_label.setStyleSheet("color:#FF796F; font-weight:800;")
            self.mode_label.setToolTip(
                "El DSN activo {} no aparece entre las conexiones ODBC detectadas"
                .format(dsn)
            )
            return
        state, refresh = self._catalog_source_state()
        if state == "no_dsn" or not self.runtime.settings.impala_ready:
            if not dsn and len(self.runtime.impala_dsns) > 1:
                self.mode_label.setText("● SELECCIONE UN DSN")
                self.mode_label.setStyleSheet("color:#FFBE55; font-weight:800;")
                self.mode_label.setToolTip(
                    "Se encontraron varios DSN de Impala; Keeper requiere una "
                    "selección explícita"
                )
            else:
                self.mode_label.setText("● IMPALA SIN CONEXIÓN")
                self.mode_label.setStyleSheet("color:#FF796F; font-weight:800;")
                self.mode_label.setToolTip("No se detectó un DSN ODBC de Impala")
            return
        if state == "failed":
            failure_kind = classify_impala_failure(
                str(refresh.get("last_error") or "")
            )
            source_failure = failure_kind is FailureKind.SOURCE
            self.mode_label.setText(
                "● CATÁLOGO NO VÁLIDO"
                if source_failure
                else "● IMPALA NO DISPONIBLE"
            )
            self.mode_label.setStyleSheet("color:#FFBE55; font-weight:800;")
            tooltip = (
                "El DSN {} respondió, pero su catálogo central no pasó la validación"
                .format(dsn)
                if source_failure
                else "El DSN {} no conectó o no pudo completar la consulta".format(dsn)
            )
        elif state == "syncing":
            self.mode_label.setText("● SINCRONIZANDO IMPALA")
            self.mode_label.setStyleSheet("color:#53DDF5; font-weight:800;")
            tooltip = "Consultando DSN {} para el usuario {}".format(
                dsn, self._sync_owner
            )
        elif state in {"ready", "empty"}:
            self.mode_label.setText("● IMPALA DISPONIBLE")
            self.mode_label.setStyleSheet("color:#49D9A8; font-weight:800;")
            tooltip = "DSN validado: {}".format(dsn)
        else:
            self.mode_label.setText("● DSN SIN VALIDAR")
            self.mode_label.setStyleSheet("color:#53DDF5; font-weight:800;")
            tooltip = "DSN activo pendiente de sincronización: {}".format(dsn)
        self.mode_label.setToolTip(tooltip)

    def _refresh_last_refresh(self) -> None:
        self._refresh_catalog_measurement_label()
        dsn = self.runtime.settings.impala.dsn.strip() or "sin configurar"
        if not self.runtime.dsn_discovery_complete and dsn == "sin configurar":
            self.last_refresh_label.setText("Detectando DSN de Impala…")
            self.last_refresh_label.setToolTip(
                "La detección ODBC continúa sin bloquear la apertura de Keeper"
            )
            return
        state, refresh = self._catalog_source_state()
        if state == "no_dsn":
            if len(self.runtime.impala_dsns) > 1:
                self.last_refresh_label.setText(
                    "Varios DSN disponibles\nSeleccione el entorno"
                )
                self.last_refresh_label.setToolTip(
                    "Keeper no elegirá automáticamente entre varios entornos"
                )
            else:
                self.last_refresh_label.setText("Sin DSN de Impala")
                self.last_refresh_label.setToolTip(
                    "Configure o seleccione un DSN ODBC de Impala"
                )
            return
        if state == "failed":
            self.last_refresh_label.setText(
                "DSN: {}\nSin información visible".format(dsn)
            )
            self.last_refresh_label.setToolTip(
                "La última consulta al DSN {} no se completó".format(dsn)
            )
            return
        if state == "syncing":
            self.last_refresh_label.setText(
                "DSN: {}\nSincronizando usuario {}…".format(
                    dsn, self._sync_owner
                )
            )
            self.last_refresh_label.setToolTip(
                "Keeper está consultando Impala en este momento"
            )
            return
        if state in {"mismatch", "unverified"}:
            self.last_refresh_label.setText(
                "DSN: {}\nPendiente de sincronización".format(dsn)
            )
            self.last_refresh_label.setToolTip(
                "Todavía no hay información validada para este usuario y DSN"
            )
            return
        measured_at = self._snapshot_datetime(
            str(refresh.get("measured_at") or "")
        )
        checked_at = self._short_datetime(str(refresh.get("checked_at") or ""))
        loaded_at = self._short_datetime(str(refresh.get("loaded_at") or ""))
        verified_at = checked_at or loaded_at
        display_at = verified_at or measured_at or "validado"
        self.last_refresh_label.setToolTip(
            "Información central (hora de Bogotá): {}\n"
            "Verificada por Keeper (hora de Bogotá): {}\nDSN: {}".format(
                measured_at or "sin fecha informada",
                verified_at or "sin hora local registrada",
                dsn,
            )
        )
        if state == "empty":
            self.last_refresh_label.setText(
                "Actualizado: {}\nSin tablas para {}".format(
                    display_at, self._active_owner
                )
            )
            return
        status = {
            "initialized": "carga inicial",
            "advanced": "carga nueva",
            "unchanged": "esperando carga nueva",
            "rejected_stale": "carga antigua rechazada",
            "rejected_mutation": "carga inconsistente",
        }.get(refresh.get("status"), "snapshot válido")
        self.last_refresh_label.setText(
            "Actualizado: {}\n{} · {} tablas".format(
                display_at,
                status,
                refresh.get(
                    "row_count",
                    self.runtime.catalog.count(self._active_owner, dsn),
                ),
            )
        )

    def open_settings(self) -> None:
        self._open_settings_dialog(reminders_only=False)

    def open_reminder_settings(self) -> None:
        self._open_settings_dialog(reminders_only=True)

    def _open_settings_dialog(self, reminders_only: bool) -> None:
        dialog = SettingsDialog(
            self.runtime.settings,
            available_dsns=sorted(
                {
                    *self.runtime.impala_dsns,
                    *(profile.dsn for profile in self.runtime.settings.dsn_profiles),
                },
                key=str.casefold,
            ),
            catalog_test_callback=self.runtime.test_catalog_source,
            catalog_owner=self._active_owner,
            reminders_only=reminders_only,
            parent=self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        previous_start_with_windows = self.runtime.settings.start_with_windows
        startup_changed = (
            dialog.settings.start_with_windows != previous_start_with_windows
        )
        if startup_changed:
            try:
                configure_windows_startup(dialog.settings.start_with_windows)
            except (OSError, RuntimeError) as error:
                QMessageBox.critical(
                    self,
                    "Inicio con Windows",
                    "No se pudo actualizar el inicio automático.\n\n{}".format(
                        error
                    ),
                )
                return
        requested_dsn = dialog.settings.impala.dsn.strip()
        previous_profile = self.runtime.settings.profile_for_dsn(requested_dsn)
        previous_temporary_database = (
            previous_profile.temporary_database.strip()
            if previous_profile is not None
            else DEFAULT_TEMPORARY_DATABASE
        ) or DEFAULT_TEMPORARY_DATABASE
        requested_temporary_database = (
            dialog.settings.impala.temporary_database.strip()
            or DEFAULT_TEMPORARY_DATABASE
        )
        if (
            requested_temporary_database != previous_temporary_database
            and any(
                item.source_dsn.casefold() == requested_dsn.casefold()
                and item.status in {"pending", "running", "canceling"}
                for item in self.operation_queue.snapshot()
            )
        ):
            dialog.settings.impala.temporary_database = previous_temporary_database
            requested_profile = dialog.settings.profile_for_dsn(requested_dsn)
            if requested_profile is not None:
                requested_profile.temporary_database = previous_temporary_database
            QMessageBox.information(
                self,
                "Zona temporal sin cambios",
                "La zona temporal no puede cambiar mientras haya trabajos activos "
                "o pendientes. Los demás ajustes sí se guardarán.",
            )
        try:
            self.runtime.update_settings(dialog.settings)
        except Exception as error:
            if startup_changed:
                try:
                    configure_windows_startup(previous_start_with_windows)
                except (OSError, RuntimeError):
                    pass
            QMessageBox.critical(self, "Configuración", str(error))
            return
        self._populate_owners(self._active_owner)
        self._populate_dsns()
        self._refresh_temporary_database_input()
        self.refresh_views()
        self._append_terminal("SUCCESS", "Configuración", "Cambios guardados")
        self._dispatch_queue()

    def _start_scheduler(self) -> None:
        if self._scheduler_started:
            return
        self._scheduler_started = True
        refresh = self.runtime.catalog.last_refresh(
            self._active_owner, self.runtime.settings.impala.dsn
        )
        checked_dsn = str((refresh or {}).get("checked_dsn") or "").strip()
        active_dsn = self.runtime.settings.impala.dsn.strip()
        if (
            refresh
            and refresh.get("checked_at")
            and checked_dsn.casefold() == active_dsn.casefold()
        ):
            active_profile = self.runtime.settings.profile_for_dsn(active_dsn)
            self._last_sync_attempt_at = timezone_datetime(
                refresh["checked_at"],
                (
                    active_profile.timezone_name
                    if active_profile is not None
                    else "America/Bogota"
                ),
            )
        self.scheduler = QTimer(self)
        self.scheduler.setInterval(30_000)
        self.scheduler.timeout.connect(self._scheduled_tick)
        self.scheduler.start()
        QTimer.singleShot(300, self._initial_impala_sync)
        QTimer.singleShot(1500, self._scheduled_tick)

    def _initial_impala_sync(self) -> None:
        active_dsn = self.runtime.settings.impala.dsn.strip()
        if (
            self.runtime.settings.impala_ready
            and self.runtime.dsn_is_available(active_dsn)
            and not self._busy
        ):
            self.refresh_catalog(self._active_owner)

    def _scheduled_tick(self) -> None:
        self._refresh_catalog_measurement_label()
        now = datetime.now()
        recovery_due = (
            self._last_recovery_attempt_at is None
            or (now - self._last_recovery_attempt_at).total_seconds() >= 600
        )
        if (
            self.runtime.settings.automatic_recovery
            and not self._busy
            and not self._queue_workers
            and recovery_due
            and self.runtime.pending_recoveries(automatic_only=True)
        ):
            self._start_recovery(True)
            return
        cleanup_due = (
            self._last_cleanup_attempt_at is None
            or (now - self._last_cleanup_attempt_at).total_seconds() >= 600
        )
        if (
            self.runtime.settings.automatic_backup_cleanup
            and not self._busy
            and not self._queue_workers
            and cleanup_due
            and self.runtime.expired_backups()
        ):
            self._start_backup_cleanup()
            return
        refresh = self.runtime.catalog.last_refresh(
            self._active_owner, self.runtime.settings.impala.dsn
        )
        checked_dsn = str((refresh or {}).get("checked_dsn") or "").strip()
        active_dsn = self.runtime.settings.impala.dsn.strip()
        if checked_dsn.casefold() != active_dsn.casefold():
            refresh = None
        needs_refresh = catalog_refresh_due(
            (
                datetime.now(
                    timezone_for_name(
                        self.runtime.settings.profile_for_dsn(active_dsn).timezone_name
                    )
                ).replace(tzinfo=None)
                if self.runtime.settings.profile_for_dsn(active_dsn) is not None
                else now
            ),
            (
                self.runtime.settings.profile_for_dsn(active_dsn).refresh_times
                if self.runtime.settings.profile_for_dsn(active_dsn) is not None
                else self.runtime.settings.refresh_times
            ),
            catalog_slot_completion_at(refresh) if refresh else None,
            self._last_sync_attempt_at,
            timezone_name=(
                self.runtime.settings.profile_for_dsn(active_dsn).timezone_name
                if self.runtime.settings.profile_for_dsn(active_dsn) is not None
                else "America/Bogota"
            ),
        )
        if (
            self.runtime.settings.impala_ready
            and not self._busy
            and not self._queue_workers
            and needs_refresh
        ):
            self.refresh_catalog(self._active_owner)
            return
        automatic_scope = self._next_due_automatic_catalog_scope(now)
        if (
            automatic_scope is not None
            and not self._busy
            and not self._queue_workers
        ):
            source_dsn, owner = automatic_scope
            updates_active_view = (
                source_dsn.casefold()
                == self.runtime.settings.impala.dsn.strip().casefold()
                and owner.casefold() == self._active_owner.casefold()
            )
            self.refresh_catalog(
                owner,
                source_dsn=source_dsn,
                background=not updates_active_view,
            )
            return
        if self._evaluate_due_automatic_recreations(now):
            return
        self._evaluate_due_reminders(now)

    def _next_due_automatic_catalog_scope(
        self, now: datetime
    ) -> Optional[tuple[str, str]]:
        policy = self.runtime.settings.automatic_recreation
        if not policy.enabled:
            return None
        scopes_by_key: Dict[tuple[str, str], tuple[str, str]] = {}
        for candidate in policy.candidates:
            source_dsn = candidate.dsn.strip()
            owner = candidate.owner.strip()
            if source_dsn and owner:
                scopes_by_key.setdefault(
                    (source_dsn.casefold(), owner.casefold()),
                    (source_dsn, owner),
                )
        scopes = sorted(
            scopes_by_key.values(),
            key=lambda value: (value[0].casefold(), value[1].casefold()),
        )
        for source_dsn, owner in scopes:
            profile = self.runtime.settings.profile_for_dsn(source_dsn)
            if profile is None or not profile.enabled or not profile.scheduler_enabled:
                continue
            if not self.runtime.dsn_is_available(source_dsn):
                continue
            refresh = self.runtime.catalog.last_refresh(owner, source_dsn) or {}
            key = (source_dsn.casefold(), owner.casefold())
            last_attempt = self._automatic_sync_attempts.get(key)
            if last_attempt is None and refresh.get("checked_at"):
                try:
                    last_attempt = timezone_datetime(
                        str(refresh["checked_at"]), profile.timezone_name
                    )
                except (TypeError, ValueError):
                    last_attempt = None
            if catalog_refresh_due(
                datetime.now(timezone_for_name(profile.timezone_name)).replace(
                    tzinfo=None
                ),
                profile.refresh_times,
                catalog_slot_completion_at(refresh),
                last_attempt,
                timezone_name=profile.timezone_name,
            ):
                return source_dsn, owner
        return None

    def _evaluate_due_automatic_recreations(self, now: datetime) -> int:
        policy = self.runtime.settings.automatic_recreation
        if self._catalog_sync_in_progress:
            return 0

        candidate_dsns_by_key: Dict[str, str] = {}
        for candidate in policy.candidates:
            source_dsn = candidate.dsn.strip()
            if source_dsn:
                candidate_dsns_by_key.setdefault(source_dsn.casefold(), source_dsn)
        candidate_dsns = sorted(candidate_dsns_by_key.values(), key=str.casefold)
        entries_by_key: Dict[tuple[str, str], CatalogEntry] = {}
        for source_dsn in candidate_dsns:
            try:
                for owner in self.runtime.catalog.owners(source_dsn):
                    for entry in self.runtime.catalog.list_for_owner(
                        owner, source_dsn
                    ):
                        entries_by_key[
                            (source_dsn.casefold(), entry.table_name.casefold())
                        ] = entry
            except (InvalidIdentifierError, OSError, ValueError) as error:
                self._append_terminal(
                    "ERROR",
                    "Automatización",
                    "No fue posible evaluar el DSN {}: {}".format(
                        source_dsn, error
                    ),
                )

        decisions: Dict[tuple[str, str], AutomaticRecreationDecision] = {}
        due_entries_by_dsn: Dict[str, List[CatalogEntry]] = {}
        settings_changed = False
        active_recoveries = set(self._recovery_table_keys)
        pending_recoveries = {
            (
                str((recovery.get("request") or {}).get("source_dsn") or "")
                .strip()
                .casefold(),
                str(recovery.get("table_name") or "").casefold(),
            )
            for recovery in self.runtime.pending_recoveries()
        }
        ambiguous_recovery_tables = {
            table_name for source_dsn, table_name in pending_recoveries if not source_dsn
        }
        active_queued_recreations = {
            (item.source_dsn.casefold(), item.entry.table_name.casefold())
            for item in self.operation_queue.snapshot()
            if item.operation == "recreate"
            and item.status in {"pending", "running", "canceling"}
        }
        catalog_issues: Dict[tuple[str, str], str] = {}
        for candidate in policy.candidates:
            candidate_key = (
                candidate.dsn.casefold(),
                candidate.table_name.casefold(),
            )
            entry = entries_by_key.get(candidate_key)
            if entry is None:
                continue
            scope = (candidate_key[0], entry.owner.casefold())
            if scope not in catalog_issues:
                catalog_issues[scope] = self.runtime.automatic_catalog_issue(
                    entry.owner, candidate.dsn
                )
            if catalog_issues[scope] or self.runtime.catalog_measurement_issue(
                candidate.dsn, entry.measured_at
            ):
                continue
            if candidate.owner != entry.owner:
                candidate.owner = entry.owner
                settings_changed = True
            effective_policy = self.runtime.settings.automation_for_dsn(
                candidate.dsn
            )
            profile = self.runtime.settings.profile_for_dsn(candidate.dsn)
            profile_now = (
                datetime.now(timezone_for_name(profile.timezone_name)).replace(
                    tzinfo=None
                )
                if profile is not None
                else now
            )
            maintenance_window = automatic_maintenance_window(
                effective_policy, profile_now
            )
            decision = automatic_recreation_decision(
                candidate,
                entry,
                effective_policy.threshold_days,
                profile_now.date(),
            )
            if decision.rearm:
                candidate.last_enqueued_slot = ""
                candidate.last_outcome = ""
                candidate.last_outcome_at = ""
                candidate.last_job_id = ""
                settings_changed = True
            if not decision.due:
                continue
            if not effective_policy.enabled or not maintenance_window.open:
                continue
            if entry.local_state == "conflict":
                continue
            if (
                candidate_key in active_recoveries
                or candidate_key in active_queued_recreations
                or candidate_key in pending_recoveries
                or candidate_key[1] in ambiguous_recovery_tables
            ):
                # Existing queue/recovery state owns this table. Its completion
                # callback will close the due cycle without racing the engine.
                continue
            if not self.runtime.dsn_is_available(candidate.dsn):
                continue
            decisions[candidate_key] = decision
            due_entries_by_dsn.setdefault(candidate.dsn, []).append(entry)

        queued_count = 0
        queued_items: List[QueueItem] = []
        for source_dsn, due_entries in due_entries_by_dsn.items():
            try:
                if not self.runtime.try_acquire_automation_leadership(source_dsn):
                    continue
            except Exception as error:
                self._append_terminal(
                    "WARNING",
                    "Coordinación",
                    "El DSN {} no pudo adjudicar un planificador: {}".format(
                        source_dsn, error
                    ),
                )
                continue
            profile_settings = self.runtime.impala_settings_for_dsn(source_dsn)
            source_profile = self.runtime.settings.profile_for_dsn(source_dsn)
            queued_at = (
                datetime.now(
                    timezone_for_name(source_profile.timezone_name)
                ).replace(tzinfo=None)
                if source_profile is not None
                else now
            )
            queued = self.operation_queue.enqueue(
                "recreate",
                due_entries,
                {
                    "copy_mode": "auto",
                    "quality_level": "strict",
                    "compute_stats_after": False,
                    "_automatic_recreation": True,
                    "_automatic_dsn": source_dsn,
                    "_source_dsn": source_dsn,
                    "_temporary_database": (
                        profile_settings.temporary_database
                    ),
                    "_automatic_slots": {
                        table_key: decision.slot
                        for (dsn_key, table_key), decision in decisions.items()
                        if dsn_key == source_dsn.casefold()
                    },
                },
                source_dsn=source_dsn,
            )
            for item in queued.items:
                key = (item.source_dsn.casefold(), item.entry.table_name.casefold())
                decision = decisions[key]
                candidate = self._automatic_candidate_for(
                    item.entry.table_name, item.source_dsn
                )
                if candidate is not None:
                    candidate.last_enqueued_slot = "pending:" + decision.slot
                    candidate.last_outcome = "queued"
                    candidate.last_outcome_at = queued_at.isoformat(
                        timespec="seconds"
                    )
                    candidate.last_job_id = ""
                    settings_changed = True
            queued_items.extend(queued.items)
        queued_count = len(queued_items)

        if settings_changed:
            try:
                self.runtime.settings = (
                    self.runtime.settings_store.merge_automation_runtime(
                        self.runtime.settings
                    )
                )
            except (OSError, TypeError, ValueError) as error:
                self._append_terminal(
                    "ERROR",
                    "Automatización",
                    "No fue posible guardar el ciclo automático: {}".format(error),
                )

        if queued_count:
            targets = [
                {"dsn": item.source_dsn, "table": item.entry.table_name}
                for item in queued_items
            ]
            self._progress_batch_id = queued_items[0].batch_id
            self._append_terminal(
                "INFO",
                "Automatización",
                "{} recreación(es) automática(s) agregada(s) a la cola".format(
                    queued_count
                ),
                details={"targets": targets},
            )
            self._refresh_automatic_policy_button()
            self._refresh_table()
            self._refresh_queue()
            self._dispatch_queue()
            if self.tray.isVisible():
                self.tray.showMessage(
                    "Keeper · Recreación automática",
                    "Se agregaron {} tabla(s) candidatas a la cola.".format(
                        queued_count
                    ),
                    QSystemTrayIcon.MessageIcon.Information,
                    8000,
                )
        if self.pages.currentIndex() == 5:
            self._refresh_automation_center()
        return queued_count

    def _evaluate_due_reminders(self, now: datetime) -> None:
        notifications = ReminderEvaluator(
            self.runtime.settings.reminders,
            self.runtime.settings.risk_window_start_day,
            self.runtime.settings.risk_window_end_day,
        ).due_notifications(now, self._owner_entries())
        if notifications:
            self._show_actionable_reminder(notifications)
        for notification in notifications:
            rule = notification.rule
            message = (
                "Hay {} tabla(s) de {} con {} días o más para recrear.\n{}"
            ).format(
                len(notification.risks),
                self._active_owner,
                notification.minimum_age_days,
                self.reminder_action_summary.text(),
            )
            self.tray.showMessage(
                "Keeper · Recreación pendiente",
                message,
                QSystemTrayIcon.MessageIcon.Warning,
                12000,
            )
            rule.last_notified_slot = notification.slot
            self._append_terminal("WARNING", "Recordatorios", message)
        if notifications:
            try:
                self.runtime.settings = (
                    self.runtime.settings_store.save_user_settings(
                        self.runtime.settings
                    )
                )
            except (OSError, TypeError, ValueError) as error:
                self._append_terminal(
                    "ERROR",
                    "Recordatorios",
                    "No fue posible guardar el estado del aviso: {}".format(error),
                )
            self._refresh_reminders()

    def _tray_activated(self, reason) -> None:
        if reason in {
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        }:
            self._restore_window()

    def _restore_window(self) -> None:
        if self._terminal_expanded:
            self.showFullScreen()
        else:
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
            self.show()
            self._sync_terminal_visibility_controls()
        self.raise_()
        self.activateWindow()

    def _quit_application(self) -> None:
        counts = self.operation_queue.counts()
        if self._busy or self._queue_workers or counts.get("pending", 0):
            QMessageBox.warning(
                self,
                "Keeper está procesando",
                "No se puede cerrar completamente mientras haya operaciones en curso "
                "o pendientes. Puede cancelar los pendientes desde Cola; los que ya "
                "comenzaron deben terminar de forma segura. También puede ocultar la "
                "ventana y Keeper continuará en la bandeja.",
            )
            return
        self._force_exit = True
        self.tray.hide()
        QApplication.instance().quit()

    def closeEvent(self, event: QCloseEvent) -> None:
        if (
            not self._force_exit
            and self.runtime.settings.minimize_to_tray
            and self.tray.isVisible()
        ):
            event.ignore()
            self._save_workspace_preferences()
            self.hide()
            if not self._tray_notice_shown:
                self.tray.showMessage(
                    "Keeper sigue activo",
                    "Los recordatorios y las actualizaciones programadas continúan ejecutándose.",
                    QSystemTrayIcon.MessageIcon.Information,
                    6000,
                )
                self._tray_notice_shown = True
            return
        self._force_exit = True
        self.tray.hide()
        application = QApplication.instance()
        if application is not None:
            application.quit()
        event.accept()
