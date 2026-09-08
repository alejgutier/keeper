from __future__ import annotations

import html
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from PySide6.QtCore import QObject, QRectF, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QAction, QBrush, QColor, QCloseEvent, QIcon, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from keeper_engine import CatalogEntry, EngineEvent
from keeper_engine.errors import InvalidIdentifierError

from .build_info import APP_VERSION, PRODUCTION_DATE_DISPLAY
from .dialogs import (
    OwnerDialog,
    PurgeDialog,
    RecreateDialog,
    SettingsDialog,
    StatsDialog,
    WEEK_LABELS,
)
from .error_messages import (
    catalog_failure_message,
    operation_failure_message,
    technical_summary,
)
from .reminders import ReminderEvaluator, classify_entry
from .runtime import BatchResult, KeeperRuntime
from .scheduling import catalog_refresh_due, local_datetime
from .theme import APP_STYLE
from .workers import FunctionWorker


class EventBridge(QObject):
    engine_event = Signal(object)


class AgeGauge(QWidget):
    """Compact operational scale: healthy, planning, action and critical."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._age = 0
        self.setMinimumHeight(46)
        self.setMaximumHeight(50)

    def set_age(self, age: int) -> None:
        self._age = max(0, age)
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        left = 9.0
        right = max(left + 20.0, float(self.width()) - 9.0)
        width = right - left
        top = 18.0
        height = 7.0
        maximum = 18.0
        segments = (
            (0.0, 10.0, "#35C99A"),
            (10.0, 14.0, "#FFBE55"),
            (14.0, 16.0, "#FF6B6B"),
            (16.0, 18.0, "#A78BFA"),
        )
        for start, end, color in segments:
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
        painter.drawText(QRectF(left + width * 10 / maximum - 8, 31, 28, 16), "10")
        painter.drawText(QRectF(left + width * 14 / maximum - 8, 31, 28, 16), "14")
        painter.drawText(QRectF(right - 24, 31, 30, 16), "16+")


class MainWindow(QMainWindow):
    TABLE_COLUMNS = (
        "",
        "Tabla",
        "Antigüedad",
        "Tamaño",
        "Particiones",
        "Estadísticas",
        "Riesgo",
        "Estado local",
    )

    def __init__(self, runtime: KeeperRuntime) -> None:
        super().__init__()
        self.runtime = runtime
        self.thread_pool = QThreadPool.globalInstance()
        self.bridge = EventBridge()
        self.bridge.engine_event.connect(self._append_engine_event)
        self._workers = set()
        self._busy = False
        self._active_operation: Optional[str] = None
        self._force_exit = False
        self._tray_notice_shown = False
        self._last_sync_attempt_at: Optional[datetime] = None
        self._last_recovery_attempt_at: Optional[datetime] = None
        self._last_cleanup_attempt_at: Optional[datetime] = None
        self._entries_by_name: Dict[str, CatalogEntry] = {}
        self._nav_buttons: List[QPushButton] = []

        self.setWindowTitle("Keeper · Gobierno de tablas Impala")
        self.resize(1440, 900)
        self.setMinimumSize(1080, 700)
        self.setStyleSheet(APP_STYLE)
        self.setWindowIcon(self._app_icon())
        self._build_ui()
        self._build_tray()
        self._load_terminal_history()
        self._populate_owners(self.runtime.settings.default_owner)
        self.refresh_views()
        self._start_scheduler()

    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("AppRoot")
        self.setCentralWidget(root)
        root_layout = QHBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        root_layout.addWidget(self._build_sidebar())

        self.pages = QStackedWidget()
        self.pages.setObjectName("Page")
        self.pages.addWidget(self._build_tables_page())
        self.pages.addWidget(self._build_activity_page())
        self.pages.addWidget(self._build_reminders_page())

        self.main_splitter = QSplitter(Qt.Orientation.Vertical)
        self.main_splitter.setChildrenCollapsible(False)
        self.main_splitter.addWidget(self.pages)
        self.main_splitter.addWidget(self._build_terminal())
        self.main_splitter.setStretchFactor(0, 4)
        self.main_splitter.setStretchFactor(1, 1)
        self.main_splitter.setSizes([650, 235])
        root_layout.addWidget(self.main_splitter, 1)
        self.statusBar().showMessage("Keeper listo")

    def _build_sidebar(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("Sidebar")
        panel.setFixedWidth(238)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(18, 26, 18, 18)
        layout.setSpacing(8)
        eyebrow = QLabel("DATA OPERATIONS  /  01")
        eyebrow.setObjectName("SideEyebrow")
        layout.addWidget(eyebrow)
        layout.addSpacing(13)
        brand_row = QHBoxLayout()
        icon = QLabel("K/")
        icon.setObjectName("BrandMark")
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon.setFixedSize(43, 43)
        brand_text = QVBoxLayout()
        brand = QLabel("Keeper")
        brand.setObjectName("Brand")
        sub = QLabel("IMPALA CONTROL ROOM")
        sub.setObjectName("BrandSub")
        brand_text.addWidget(brand)
        brand_text.addWidget(sub)
        brand_row.addWidget(icon)
        brand_row.addLayout(brand_text)
        layout.addLayout(brand_row)
        layout.addSpacing(28)

        section = QLabel("NAVEGACIÓN")
        section.setObjectName("SideSection")
        layout.addWidget(section)
        self._add_nav(layout, "▦   Mesa de tablas", 0)
        self._add_nav(layout, "◷   Bitácora operativa", 1)
        self._add_nav(layout, "◇   Vigilancia", 2)
        layout.addStretch(1)

        status = QFrame()
        status.setObjectName("SideStatus")
        status_layout = QVBoxLayout(status)
        status_layout.setContentsMargins(13, 12, 13, 12)
        sync_label = QLabel("SYNC FABRIC")
        sync_label.setObjectName("SideSection")
        status_layout.addWidget(sync_label)
        self.mode_label = QLabel()
        self.mode_label.setObjectName("ModeLabel")
        status_layout.addWidget(self.mode_label)
        self.last_refresh_label = QLabel("Sin actualización")
        self.last_refresh_label.setStyleSheet("color:#8F9DB2; font-size:11px;")
        self.last_refresh_label.setWordWrap(True)
        status_layout.addWidget(self.last_refresh_label)
        layout.addWidget(status)

        settings = QPushButton("⚙   Centro de configuración")
        settings.setProperty("nav", True)
        settings.clicked.connect(self.open_settings)
        layout.addWidget(settings)
        version = QLabel(
            "KEEPER CORE {}  ·  PROD. {}".format(
                APP_VERSION, PRODUCTION_DATE_DISPLAY
            )
        )
        version.setAlignment(Qt.AlignmentFlag.AlignCenter)
        version.setObjectName("SideVersion")
        layout.addWidget(version)
        return panel

    def _add_nav(self, layout: QVBoxLayout, text: str, index: int) -> None:
        button = QPushButton(text)
        button.setProperty("nav", True)
        button.setProperty("active", index == 0)
        button.clicked.connect(lambda checked=False, page=index: self._navigate(page))
        layout.addWidget(button)
        self._nav_buttons.append(button)

    def _navigate(self, index: int) -> None:
        self.pages.setCurrentIndex(index)
        for position, button in enumerate(self._nav_buttons):
            button.setProperty("active", position == index)
            button.style().unpolish(button)
            button.style().polish(button)
        if index == 1:
            self._refresh_history()
        elif index == 2:
            self._refresh_reminders()

    def _build_tables_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("Page")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(28, 22, 28, 18)
        layout.setSpacing(16)

        header = QHBoxLayout()
        titles = QVBoxLayout()
        eyebrow = QLabel("KEEPER  /  IMPALA CONTROL ROOM")
        eyebrow.setObjectName("TopEyebrow")
        title = QLabel("Custodia operativa")
        title.setObjectName("PageTitle")
        self.subtitle = QLabel("Snapshot local con continuidad entre cargas de Impala")
        self.subtitle.setObjectName("PageSubtitle")
        titles.addWidget(eyebrow)
        titles.addWidget(title)
        titles.addWidget(self.subtitle)
        header.addLayout(titles)
        header.addStretch(1)
        owner_label = QLabel("LENTE DE PROPIETARIO")
        owner_label.setObjectName("ControlLabel")
        header.addWidget(owner_label)
        self.owner_combo = QComboBox()
        self.owner_combo.setEditable(True)
        self.owner_combo.setMinimumWidth(210)
        self.owner_combo.setToolTip(
            "Inicia con el usuario de la sesión del PC. Escriba otro y presione Enter "
            "para consultar sus tablas y conservarlo como usuario inicial."
        )
        self.owner_combo.currentTextChanged.connect(self._refresh_table)
        self.owner_combo.activated.connect(lambda index: self._commit_owner())
        self.owner_combo.lineEdit().editingFinished.connect(self._commit_owner)
        header.addWidget(self.owner_combo)
        self.refresh_button = QPushButton("↻  Sincronizar Impala")
        self.refresh_button.setProperty("primary", True)
        self.refresh_button.clicked.connect(self.refresh_catalog)
        header.addWidget(self.refresh_button)
        layout.addLayout(header)

        layout.addWidget(self._build_command_deck())

        controls = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("⌕  Buscar tabla, zona o señal…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._refresh_table)
        controls.addWidget(self.search, 1)
        self.pending_label = QLabel("")
        self.pending_label.setObjectName("PendingPill")
        controls.addWidget(self.pending_label)
        self.select_all_button = QPushButton("✓  Seleccionar visibles")
        self.select_all_button.clicked.connect(self._toggle_all_visible)
        controls.addWidget(self.select_all_button)
        layout.addLayout(controls)

        self.table = QTableWidget(0, len(self.TABLE_COLUMNS))
        self.table.setHorizontalHeaderLabels(self.TABLE_COLUMNS)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(43)
        header_view = self.table.horizontalHeader()
        header_view.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header_view.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for column in range(2, len(self.TABLE_COLUMNS)):
            header_view.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.table.itemChanged.connect(self._selection_changed)
        self.table.cellClicked.connect(self._row_clicked)

        actions = QHBoxLayout()
        actions.setContentsMargins(14, 10, 14, 10)
        actions.setSpacing(8)
        self.selection_label = QLabel("0 seleccionadas")
        self.selection_label.setObjectName("SelectionCount")
        actions.addWidget(self.selection_label)
        actions.addStretch(1)
        self.stats_button = QPushButton("▥  Compute stats")
        self.stats_button.clicked.connect(self._open_stats)
        self.owner_button = QPushButton("♙  Cambiar dueño")
        self.owner_button.clicked.connect(self._open_owner)
        self.purge_button = QPushButton("♲  Depurar")
        self.purge_button.setProperty("danger", True)
        self.purge_button.clicked.connect(self._open_purge)
        self.recreate_button = QPushButton("↻  Recrear")
        self.recreate_button.setProperty("primary", True)
        self.recreate_button.clicked.connect(self._open_recreate)
        self.action_buttons = [
            self.stats_button,
            self.owner_button,
            self.purge_button,
            self.recreate_button,
        ]
        for button in self.action_buttons:
            button.setEnabled(False)
            actions.addWidget(button)

        table_shell = QFrame()
        table_shell.setObjectName("TableShell")
        table_layout = QVBoxLayout(table_shell)
        table_layout.setContentsMargins(0, 0, 0, 0)
        table_layout.setSpacing(0)
        table_layout.addWidget(self.table, 1)
        command_bar = QFrame()
        command_bar.setObjectName("CommandBar")
        command_bar.setLayout(actions)
        table_layout.addWidget(command_bar)

        workspace = QSplitter(Qt.Orientation.Horizontal)
        workspace.setObjectName("WorkspaceSplitter")
        workspace.setChildrenCollapsible(False)
        workspace.addWidget(table_shell)
        workspace.addWidget(self._build_inspector())
        workspace.setStretchFactor(0, 1)
        workspace.setStretchFactor(1, 0)
        workspace.setSizes([930, 310])
        layout.addWidget(workspace, 1)
        self.table.currentCellChanged.connect(
            lambda current_row, current_column, previous_row, previous_column: self._update_inspector(
                current_row
            )
        )
        return page

    def _build_command_deck(self) -> QWidget:
        deck = QFrame()
        deck.setObjectName("CommandDeck")
        layout = QHBoxLayout(deck)
        layout.setContentsMargins(22, 17, 22, 17)
        layout.setSpacing(20)

        radar = QVBoxLayout()
        radar_label = QLabel("RADAR OPERATIVO")
        radar_label.setObjectName("DeckEyebrow")
        radar.addWidget(radar_label)
        radar_row = QHBoxLayout()
        recreate_value = QLabel("0")
        recreate_value.setObjectName("RadarValue")
        radar_copy = QLabel("tablas cruzaron\nel umbral de acción")
        radar_copy.setObjectName("RadarCopy")
        radar_row.addWidget(recreate_value)
        radar_row.addWidget(radar_copy)
        radar_row.addStretch(1)
        radar.addLayout(radar_row)
        layout.addLayout(radar, 2)

        total = self._signal_cell("0", "EN CUSTODIA", "#31D7F4")
        soon = self._signal_cell("0", "PLANIFICAR", "#FFBE55")
        stats = self._signal_cell("0", "STATS PEND.", "#A78BFA")
        self.metric_total = total
        self.metric_recreate = (deck, recreate_value)
        self.metric_soon = soon
        self.metric_stats = stats
        for signal in (total[0], soon[0], stats[0]):
            layout.addWidget(signal, 1)

        policy = QFrame()
        policy.setObjectName("PolicyCell")
        policy_layout = QVBoxLayout(policy)
        policy_layout.setContentsMargins(15, 10, 15, 10)
        policy_title = QLabel("VENTANA DE RIESGO")
        policy_title.setObjectName("DeckEyebrow")
        policy_value = QLabel("14—15 DÍAS")
        policy_value.setObjectName("PolicyValue")
        policy_copy = QLabel("acción prioritaria\nantes del siguiente corte")
        policy_copy.setObjectName("PolicyCopy")
        policy_layout.addWidget(policy_title)
        policy_layout.addWidget(policy_value)
        policy_layout.addWidget(policy_copy)
        layout.addWidget(policy, 2)
        return deck

    @staticmethod
    def _signal_cell(value: str, label: str, accent: str):
        cell = QFrame()
        cell.setObjectName("SignalCell")
        cell.setStyleSheet(
            "#SignalCell { border-top: 2px solid %s; }" % accent
        )
        layout = QVBoxLayout(cell)
        layout.setContentsMargins(14, 9, 14, 9)
        value_label = QLabel(value)
        value_label.setObjectName("SignalValue")
        label_widget = QLabel(label)
        label_widget.setObjectName("SignalLabel")
        layout.addWidget(value_label)
        layout.addWidget(label_widget)
        return cell, value_label

    def _build_inspector(self) -> QWidget:
        inspector = QFrame()
        inspector.setObjectName("Inspector")
        inspector.setMinimumWidth(285)
        inspector.setMaximumWidth(355)
        layout = QVBoxLayout(inspector)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(6)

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
        self.inspector_local = QLabel("Overlay local  ·  —")
        self.inspector_local.setObjectName("InspectorMeta")
        layout.addWidget(self.inspector_layout)
        layout.addWidget(self.inspector_stats)
        layout.addWidget(self.inspector_local)
        layout.addSpacing(3)

        next_label = QLabel("SIGUIENTE MOVIMIENTO")
        next_label.setObjectName("InspectorEyebrow")
        layout.addWidget(next_label)
        self.inspector_action = QLabel("Marca una tabla para habilitar acciones seguras.")
        self.inspector_action.setObjectName("InspectorAction")
        self.inspector_action.setWordWrap(True)
        self.inspector_action.setMinimumHeight(46)
        layout.addWidget(self.inspector_action)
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
        frame.setMinimumHeight(50)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(11, 9, 11, 9)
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

    def _build_activity_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("Page")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(28, 22, 28, 18)
        eyebrow = QLabel("KEEPER  /  EVIDENCE STREAM")
        eyebrow.setObjectName("TopEyebrow")
        layout.addWidget(eyebrow)
        title = QLabel("Actividad e historial")
        title.setObjectName("PageTitle")
        layout.addWidget(title)
        subtitle = QLabel("Cada tabla genera un trabajo auditable con sus pasos y errores.")
        subtitle.setObjectName("PageSubtitle")
        layout.addWidget(subtitle)
        trace = QFrame()
        trace.setObjectName("ActivityDeck")
        trace_layout = QHBoxLayout(trace)
        trace_layout.setContentsMargins(18, 13, 18, 13)
        trace_mark = QLabel("LIVE / JOURNAL")
        trace_mark.setObjectName("ActivityMark")
        trace_copy = QLabel(
            "La bitácora conserva operación, tabla, resultado, SQL emitido y error técnico."
        )
        trace_copy.setObjectName("ActivityCopy")
        trace_hint = QLabel("DOBLE CLIC  →  TRAER TRAZA A TERMINAL")
        trace_hint.setObjectName("ActivityHint")
        self.recovery_count_label = QLabel("0 POR RECUPERAR")
        self.recovery_count_label.setObjectName("RecoveryCount")
        self.recovery_button = QPushButton("↺  Recuperar ahora")
        self.recovery_button.setProperty("recovery", True)
        self.recovery_button.clicked.connect(lambda: self._start_recovery(False))
        trace_layout.addWidget(trace_mark)
        trace_layout.addSpacing(12)
        trace_layout.addWidget(trace_copy, 1)
        trace_layout.addWidget(trace_hint)
        trace_layout.addWidget(self.recovery_count_label)
        trace_layout.addWidget(self.recovery_button)
        layout.addWidget(trace)
        self.history_table = QTableWidget(0, 6)
        self.history_table.setHorizontalHeaderLabels(
            ("Fecha", "Proceso", "Tabla", "Estado", "Finalización", "Error")
        )
        self.history_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.history_table.setAlternatingRowColors(True)
        self.history_table.verticalHeader().setVisible(False)
        self.history_table.cellDoubleClicked.connect(self._show_job_logs)
        history_header = self.history_table.horizontalHeader()
        history_header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        history_header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.history_table, 1)
        return page

    def _build_reminders_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("Page")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(28, 22, 28, 18)
        title_row = QHBoxLayout()
        titles = QVBoxLayout()
        eyebrow = QLabel("KEEPER  /  RISK WINDOWS")
        eyebrow.setObjectName("TopEyebrow")
        title = QLabel("Recordatorios de recreación")
        title.setObjectName("PageTitle")
        self.reminder_policy_label = QLabel()
        self.reminder_policy_label.setObjectName("PageSubtitle")
        titles.addWidget(eyebrow)
        titles.addWidget(title)
        titles.addWidget(self.reminder_policy_label)
        title_row.addLayout(titles)
        title_row.addStretch(1)
        configure = QPushButton("Configurar política")
        configure.clicked.connect(self.open_settings)
        title_row.addWidget(configure)
        layout.addLayout(title_row)
        watch = QFrame()
        watch.setObjectName("ReminderDeck")
        watch_layout = QHBoxLayout(watch)
        watch_layout.setContentsMargins(18, 13, 18, 13)
        watch_title = QLabel("VIGILANCIA ADAPTATIVA")
        watch_title.setObjectName("ActivityMark")
        watch_copy = QLabel(
            "Keeper cruza la semana activa, el umbral configurable y la edad del overlay local."
        )
        watch_copy.setObjectName("ActivityCopy")
        watch_layout.addWidget(watch_title)
        watch_layout.addSpacing(12)
        watch_layout.addWidget(watch_copy, 1)
        layout.addWidget(watch)
        self.reminder_table = QTableWidget(0, 5)
        self.reminder_table.setHorizontalHeaderLabels(
            ("Tabla", "Dueño", "Antigüedad", "Tamaño", "Prioridad")
        )
        self.reminder_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.reminder_table.setAlternatingRowColors(True)
        self.reminder_table.verticalHeader().setVisible(False)
        reminder_header = self.reminder_table.horizontalHeader()
        reminder_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.reminder_table, 1)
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
        header_layout.setContentsMargins(14, 5, 10, 5)
        title = QLabel("●  TERMINAL DE EJECUCIÓN")
        title.setObjectName("TerminalTitle")
        header_layout.addWidget(title)
        header_layout.addStretch(1)
        self.terminal_live_label = QLabel("PINNED · IDLE")
        self.terminal_live_label.setObjectName("TerminalLive")
        header_layout.addWidget(self.terminal_live_label)
        clear = QPushButton("Limpiar")
        clear.setFixedHeight(27)
        clear.clicked.connect(lambda: self.terminal.clear())
        header_layout.addWidget(clear)
        layout.addWidget(header)
        self.terminal = QTextEdit()
        self.terminal.setObjectName("Terminal")
        self.terminal.setReadOnly(True)
        self.terminal.setAcceptRichText(True)
        layout.addWidget(self.terminal, 1)
        return frame

    def _build_tray(self) -> None:
        self.tray = QSystemTrayIcon(self._app_icon(), self)
        menu = QMenu()
        open_action = QAction("Abrir Keeper", self)
        open_action.triggered.connect(self._restore_window)
        sync_action = QAction("Actualizar catálogo", self)
        sync_action.triggered.connect(self.refresh_catalog)
        quit_action = QAction("Cerrar Keeper", self)
        quit_action.triggered.connect(self._quit_application)
        menu.addAction(open_action)
        menu.addAction(sync_action)
        menu.addSeparator()
        menu.addAction(quit_action)
        self.tray.setContextMenu(menu)
        self.tray.setToolTip("Keeper · Gobierno de tablas Impala · Clic derecho: opciones")
        self.tray.activated.connect(self._tray_activated)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()

    @staticmethod
    def _app_icon() -> QIcon:
        return QIcon(str(Path(__file__).parent / "resources" / "keeper.svg"))

    def refresh_views(self) -> None:
        self._refresh_mode_status()
        self._refresh_last_refresh()
        self._refresh_table()
        self._refresh_history()
        self._refresh_reminders()

    def _populate_owners(self, preferred: str = "") -> None:
        current = preferred or self.owner_combo.currentText().strip()
        self.owner_combo.blockSignals(True)
        self.owner_combo.clear()
        self.owner_combo.addItems(list(self.runtime.catalog.owners()))
        if current:
            index = self.owner_combo.findText(current, Qt.MatchFlag.MatchFixedString)
            if index < 0:
                self.owner_combo.addItem(current)
                index = self.owner_combo.count() - 1
            self.owner_combo.setCurrentIndex(index)
        self.owner_combo.blockSignals(False)

    def _visible_entries(self) -> List[CatalogEntry]:
        owner = self.owner_combo.currentText().strip()
        if not owner:
            return []
        try:
            entries = self.runtime.catalog.list_for_owner(owner)
        except InvalidIdentifierError:
            return []
        search = self.search.text().strip().casefold()
        if search:
            entries = [entry for entry in entries if search in entry.table_name.casefold()]
        return entries

    def _commit_owner(self) -> None:
        owner = self.owner_combo.currentText().strip()
        if not owner or owner == self.runtime.settings.default_owner:
            return
        try:
            self.runtime.settings.default_owner = owner
            self.runtime.settings_store.save(self.runtime.settings)
        except (OSError, ValueError) as error:
            self._append_terminal("ERROR", "Usuario", str(error))
            return
        self._append_terminal(
            "INFO", "Usuario", "Usuario visible cambiado a {}".format(owner)
        )
        self.statusBar().showMessage(
            "Usuario inicial actualizado: {}".format(owner), 4500
        )

    def _refresh_table(self) -> None:
        if not hasattr(self, "table"):
            return
        entries = self._visible_entries()
        active_table = ""
        if self.table.currentRow() >= 0 and self.table.item(self.table.currentRow(), 1):
            active_table = self.table.item(self.table.currentRow(), 1).text()
        previously_checked = {
            self.table.item(row, 1).text()
            for row in range(self.table.rowCount())
            if self.table.item(row, 0).checkState() == Qt.CheckState.Checked
        }
        self._entries_by_name = {entry.table_name: entry for entry in entries}
        self.table.blockSignals(True)
        self.table.setRowCount(len(entries))
        for row, entry in enumerate(entries):
            check = QTableWidgetItem()
            check.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsUserCheckable
            )
            check.setCheckState(
                Qt.CheckState.Checked
                if entry.table_name in previously_checked
                else Qt.CheckState.Unchecked
            )
            self.table.setItem(row, 0, check)
            risk = classify_entry(entry)
            values = (
                entry.table_name,
                "{} días".format(entry.age_days),
                "{:.2f} GB".format(entry.size_gb),
                "Sí" if entry.is_partitioned else "No",
                "Al día" if entry.stats_state == "current" else "Pendientes",
                "●  {}".format(risk.label),
                self._local_state_label(entry.local_state),
            )
            for column, value in enumerate(values, start=1):
                item = QTableWidgetItem(value)
                if column in {2, 3, 4, 5, 6, 7}:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(row, column, item)
            self._color_row(row, risk.key, entry.local_state)
        self.table.blockSignals(False)
        active_row = next(
            (
                row
                for row in range(self.table.rowCount())
                if self.table.item(row, 1).text() == active_table
            ),
            0 if entries else -1,
        )
        if active_row >= 0:
            self.table.setCurrentCell(active_row, 1)
        self._update_metrics(entries)
        self._selection_changed()
        self._update_inspector(active_row)
        pending = self.runtime.catalog.pending_changes()
        if pending:
            conflicts = sum(1 for change in pending if change["state"] == "conflict")
            text = "{} cambio(s) local(es)".format(len(pending))
            if conflicts:
                text += " · {} conflicto(s)".format(conflicts)
            self.pending_label.setText(text)
            self.pending_label.show()
        else:
            self.pending_label.hide()

    @staticmethod
    def _local_state_label(value: Optional[str]) -> str:
        if value == "pending_confirmation":
            return "Pendiente de snapshot"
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
        self.table.item(row, 6).setForeground(QBrush(QColor(risk_color)))

    def _update_metrics(self, entries: Iterable[CatalogEntry]) -> None:
        rows = list(entries)
        recreate = sum(1 for entry in rows if entry.age_days >= 14)
        soon = sum(1 for entry in rows if 10 <= entry.age_days <= 13)
        stats = sum(1 for entry in rows if entry.stats_state != "current")
        self.metric_total[1].setText(str(len(rows)))
        self.metric_recreate[1].setText(str(recreate))
        self.metric_soon[1].setText(str(soon))
        self.metric_stats[1].setText(str(stats))

    def _row_clicked(self, row: int, column: int) -> None:
        if column == 0:
            return
        item = self.table.item(row, 0)
        item.setCheckState(
            Qt.CheckState.Unchecked
            if item.checkState() == Qt.CheckState.Checked
            else Qt.CheckState.Checked
        )

    def _toggle_all_visible(self) -> None:
        should_check = any(
            self.table.item(row, 0).checkState() != Qt.CheckState.Checked
            for row in range(self.table.rowCount())
        )
        self.table.blockSignals(True)
        for row in range(self.table.rowCount()):
            self.table.item(row, 0).setCheckState(
                Qt.CheckState.Checked if should_check else Qt.CheckState.Unchecked
            )
        self.table.blockSignals(False)
        self._selection_changed()

    def _selected_entries(self) -> List[CatalogEntry]:
        result = []
        for row in range(self.table.rowCount()):
            if self.table.item(row, 0).checkState() != Qt.CheckState.Checked:
                continue
            table_name = self.table.item(row, 1).text()
            entry = self._entries_by_name.get(table_name)
            if entry:
                result.append(entry)
        return result

    def _selection_changed(self, item=None) -> None:
        count = len(self._selected_entries())
        self.selection_label.setText(
            "{}  TABLA{} EN LOTE".format(count, "" if count == 1 else "S")
        )
        for button in self.action_buttons:
            button.setEnabled(
                count > 0
                and not self._busy
                and not self.runtime.settings.offline_mode
            )
        if hasattr(self, "inspector_name"):
            self._update_inspector(self.table.currentRow())

    def _update_inspector(self, row: int = -1) -> None:
        if not hasattr(self, "inspector_name"):
            return
        if row < 0 or row >= self.table.rowCount():
            checked = [
                index
                for index in range(self.table.rowCount())
                if self.table.item(index, 0).checkState() == Qt.CheckState.Checked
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
            self.inspector_local.setText("Overlay local  ·  —")
            self.inspector_action.setText(
                "Marca una tabla para habilitar acciones seguras."
            )
            self.resolve_conflict_button.hide()
            self.age_gauge.set_age(0)
            return

        table_name = self.table.item(row, 1).text()
        entry = self._entries_by_name.get(table_name)
        if entry is None:
            return
        risk = classify_entry(entry)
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
        self.inspector_age.setText("{} d".format(entry.age_days))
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
            "Overlay local  ·  {}".format(self._local_state_label(entry.local_state))
        )
        if entry.age_days >= 16:
            action = "Recuperar o recrear inmediatamente; está en zona crítica."
        elif entry.age_days >= 14:
            action = "Priorizar recreación antes del siguiente corte de catálogo."
        elif entry.age_days >= 10:
            action = "Programar la recreación dentro de la ventana operativa."
        elif entry.stats_state != "current":
            action = "Actualizar estadísticas; no requiere recreación por edad."
        else:
            action = "Sin intervención. Continuar vigilancia automática."
        self.inspector_action.setText(action)
        self.resolve_conflict_button.setVisible(entry.local_state == "conflict")
        self.age_gauge.set_age(entry.age_days)

    def _resolve_current_conflict(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            return
        table_name = self.table.item(row, 1).text()
        entry = self._entries_by_name.get(table_name)
        if entry is None or entry.local_state != "conflict":
            return
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Resolver conflicto de catálogo")
        dialog.setIcon(QMessageBox.Icon.Warning)
        dialog.setText("La nueva carga de Impala contradice el cambio local.")
        dialog.setInformativeText(
            "Usar Impala descarta el overlay local. Mantener local conserva el cambio "
            "visible y espera que una carga central posterior lo confirme."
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
            self.runtime.catalog.confirm_local_change(table_name)
            message = "Overlay descartado; se usa el dato de la carga central"
        elif dialog.clickedButton() is keep_local:
            self.runtime.catalog.keep_local_change(table_name)
            message = "Cambio local conservado hasta una carga central posterior"
        else:
            return
        self._append_terminal("WARNING", table_name, message)
        self.refresh_views()

    def _open_recreate(self) -> None:
        entries = self._selected_entries()
        dialog = RecreateDialog([entry.table_name for entry in entries], self)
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
        if self._busy or not entries:
            return
        self._active_operation = operation
        self._set_busy(True)
        self._append_terminal(
            "INFO",
            "Lote",
            "Iniciando {} para {} tabla(s)".format(operation, len(entries)),
        )
        worker = FunctionWorker(
            lambda: self.runtime.run_batch(
                operation,
                entries,
                options,
                event_sink=self.bridge.engine_event.emit,
            )
        )
        worker.signals.result.connect(self._batch_completed)
        worker.signals.error.connect(self._worker_failed)
        worker.signals.finished.connect(lambda: self._finish_worker(worker))
        self._workers.add(worker)
        self.thread_pool.start(worker)

    def _batch_completed(self, results: List[BatchResult]) -> None:
        succeeded = sum(1 for result in results if result.succeeded)
        failed = len(results) - succeeded
        self._append_terminal(
            "SUCCESS" if not failed else "ERROR",
            "Lote",
            "Lote finalizado: {} correctas, {} con error".format(succeeded, failed),
        )
        self._populate_owners(self.owner_combo.currentText().strip())
        self.refresh_views()
        if failed:
            failures = []
            for result in results:
                if result.succeeded:
                    continue
                self._append_terminal(
                    "ERROR", result.table_name, technical_summary(result.error)
                )
                failures.append(
                    operation_failure_message(
                        result.error,
                        operation=self._active_operation or "",
                        table_name=result.table_name,
                    ).message
                )
            visible = failures[:5]
            if len(failures) > len(visible):
                visible.append(
                    "{} error(es) adicionales están disponibles en la terminal.".format(
                        len(failures) - len(visible)
                    )
                )
            QMessageBox.warning(
                self,
                "Keeper · Operación incompleta",
                "\n\n".join(visible),
            )
        else:
            self.statusBar().showMessage(
                "{} tabla(s) procesadas correctamente".format(succeeded), 6000
            )
        self._active_operation = None

    def _start_recovery(self, automatic: bool = False) -> None:
        recoveries = self.runtime.pending_recoveries(automatic_only=automatic)
        if self._busy or not recoveries:
            return
        self._last_recovery_attempt_at = datetime.now()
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
            )
        )
        worker.signals.result.connect(self._recovery_completed)
        worker.signals.error.connect(self._worker_failed)
        worker.signals.finished.connect(lambda: self._finish_worker(worker))
        self._workers.add(worker)
        self.thread_pool.start(worker)

    def _recovery_completed(self, results: List[BatchResult]) -> None:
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

    def _start_backup_cleanup(self) -> None:
        backups = self.runtime.expired_backups()
        if self._busy or not backups:
            return
        self._last_cleanup_attempt_at = datetime.now()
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

    def refresh_catalog(self) -> None:
        if self._busy:
            return
        self._last_sync_attempt_at = datetime.now()
        self._set_busy(True)
        self._append_terminal("INFO", "Catálogo", "Consultando el último snapshot")
        worker = FunctionWorker(self.runtime.refresh_catalog)
        worker.signals.result.connect(self._catalog_refreshed)
        worker.signals.error.connect(self._catalog_failed)
        worker.signals.finished.connect(lambda: self._finish_worker(worker))
        self._workers.add(worker)
        self.thread_pool.start(worker)

    def _catalog_refreshed(self, count: int) -> None:
        refresh = self.runtime.catalog.last_refresh() or {}
        status = refresh.get("status")
        if status == "unchanged":
            self._append_terminal(
                "INFO",
                "Catálogo",
                "La tabla central aún no publicó una carga nueva; "
                "se conservan el snapshot y el overlay local",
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
        else:
            self._append_terminal(
                "SUCCESS", "Catálogo", "Snapshot actualizado: {} tablas".format(count)
            )
        conflicts = [
            change
            for change in self.runtime.catalog.pending_changes()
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
        self._populate_owners(self.owner_combo.currentText().strip())
        self.refresh_views()

    def _catalog_failed(self, trace: str) -> None:
        refresh = self.runtime.catalog.last_refresh() or {}
        raw_error = str(refresh.get("last_error") or technical_summary(trace))
        local_count = self.runtime.catalog.count()
        failure = catalog_failure_message(
            raw_error,
            local_count=local_count,
            measured_at=str(refresh.get("measured_at") or ""),
        )
        self._append_terminal("ERROR", "Catálogo", technical_summary(trace))
        self._append_terminal("WARNING", "Continuidad local", failure.message)
        local_status = "usando copia local" if local_count else "sin copia local"
        self.statusBar().showMessage(
            "{} · {}".format(failure.title, local_status), 10000
        )
        QMessageBox.warning(self, failure.title, failure.message)
        if self.tray.isVisible():
            self.tray.showMessage(
                "Keeper · {}".format(failure.title),
                (
                    "No se actualizó el catálogo. Keeper conserva la copia local."
                    if local_count
                    else "No se actualizó el catálogo y todavía no hay una copia local."
                ),
                QSystemTrayIcon.MessageIcon.Warning,
                12000,
            )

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
        self._set_busy(False)
        self.refresh_views()

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.refresh_button.setEnabled(not busy)
        self.owner_combo.setEnabled(not busy)
        if hasattr(self, "recovery_button"):
            self.recovery_button.setEnabled(
                not busy
                and not self.runtime.settings.offline_mode
                and bool(self.runtime.pending_recoveries())
            )
        self.terminal_live_label.setText("LIVE · RUNNING" if busy else "PINNED · IDLE")
        self.terminal_live_label.setStyleSheet(
            "color:#07131F; background:#50DBAA; border-radius:7px; "
            "padding:3px 8px; font-size:9px; font-weight:800;"
            if busy
            else ""
        )
        self._selection_changed()
        if busy:
            self.statusBar().showMessage("Procesando…")
            return
        refresh = self.runtime.catalog.last_refresh() or {}
        if (
            not self.runtime.settings.offline_mode
            and refresh.get("status") == "unavailable"
        ):
            suffix = "usando copia local" if self.runtime.catalog.count() else "sin copia local"
            self.statusBar().showMessage("Impala no disponible · {}".format(suffix))
        else:
            self.statusBar().showMessage("Keeper listo")

    def _append_engine_event(self, event: EngineEvent) -> None:
        self._append_terminal(event.level, event.table or event.step, event.message)
        sql = event.details.get("sql") if event.details else None
        if sql:
            self._append_terminal("SQL", event.step, str(sql))

    def _append_terminal(self, level: str, context: str, message: str) -> None:
        colors = {
            "INFO": "#7DD3FC",
            "SUCCESS": "#86EFAC",
            "ERROR": "#FDA4AF",
            "FAILED": "#FDA4AF",
            "WARNING": "#FCD34D",
            "SQL": "#C4B5FD",
        }
        now = datetime.now().strftime("%H:%M:%S")
        color = colors.get(level.upper(), "#CBD5E1")
        self.terminal.append(
            '<span style="color:#64748B">{}</span>&nbsp; '
            '<span style="color:{}; font-weight:600">{}</span>&nbsp; '
            '<span style="color:#94A3B8">[{}]</span>&nbsp; '
            '<span style="color:#E2E8F0">{}</span>'.format(
                now,
                color,
                html.escape(level.upper()),
                html.escape(context),
                html.escape(message),
            )
        )

    def _load_terminal_history(self) -> None:
        for log in self.runtime.journal.recent_logs(100):
            self._append_terminal(log["level"], log["step"], log["message"])
        self._append_terminal(
            "INFO",
            "Sistema",
            "Keeper iniciado en modo {}".format(
                "local de solo lectura"
                if self.runtime.settings.offline_mode
                else "Impala"
            ),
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

    def _refresh_history(self) -> None:
        jobs = self.runtime.journal.list_jobs()
        pending_recoveries = len(self.runtime.pending_recoveries())
        self.recovery_count_label.setText(
            "{} POR RECUPERAR".format(pending_recoveries)
        )
        self.recovery_button.setEnabled(not self._busy and pending_recoveries > 0)
        if self.runtime.settings.offline_mode:
            self.recovery_button.setEnabled(False)
        self._history_job_ids = [job["id"] for job in jobs]
        self.history_table.setRowCount(len(jobs))
        labels = {
            "recreate": "Recreación",
            "purge": "Depuración",
            "compute_stats": "Compute stats",
            "change_owner": "Cambio de dueño",
        }
        for row, job in enumerate(jobs):
            values = (
                self._short_datetime(job["created_at"]),
                labels.get(job["operation"], job["operation"]),
                job["table_name"],
                {
                    "succeeded": "completado",
                    "recovery_required": "recuperación pendiente",
                    "interrupted": "interrumpido",
                    "rolled_back": "revertido con seguridad",
                    "failed": "fallido",
                    "running": "en ejecución",
                }.get(job["status"], job["status"]),
                self._short_datetime(job["finished_at"] or ""),
                job["error"] or "",
            )
            for column, value in enumerate(values):
                self.history_table.setItem(row, column, QTableWidgetItem(value))

    def _show_job_logs(self, row: int, column: int) -> None:
        if row < 0 or row >= len(getattr(self, "_history_job_ids", [])):
            return
        job_id = self._history_job_ids[row]
        self._append_terminal("INFO", "Historial", "Detalle del trabajo {}".format(job_id))
        for log in self.runtime.journal.logs_for_job(job_id):
            self._append_terminal(log["level"], log["step"], log["message"])
            sql = log["details"].get("sql") if log["details"] else None
            if sql:
                self._append_terminal("SQL", log["step"], str(sql))

    def _all_entries(self) -> List[CatalogEntry]:
        entries: Dict[str, CatalogEntry] = {}
        for owner in self.runtime.catalog.owners():
            try:
                for entry in self.runtime.catalog.list_for_owner(owner):
                    entries[entry.table_name] = entry
            except InvalidIdentifierError:
                continue
        return list(entries.values())

    def _refresh_reminders(self) -> None:
        settings = self.runtime.settings.reminders
        evaluator = ReminderEvaluator(settings)
        risks = evaluator.candidates(self._all_entries())
        week = WEEK_LABELS.get(settings.week_of_month, settings.week_of_month)
        self.reminder_policy_label.setText(
            "{} · tablas desde {} días · aviso a las {:02d}:{:02d}".format(
                week,
                settings.minimum_age_days,
                settings.notification_hour,
                settings.notification_minute,
            )
        )
        self.reminder_table.setRowCount(len(risks))
        for row, risk in enumerate(risks):
            values = (
                risk.entry.table_name,
                risk.entry.owner,
                "{} días".format(risk.entry.age_days),
                "{:.2f} GB".format(risk.entry.size_gb),
                risk.label,
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column >= 2:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.reminder_table.setItem(row, column, item)

    @staticmethod
    def _short_datetime(value: str) -> str:
        if not value:
            return ""
        return value.replace("T", " ")[:19]

    def _refresh_mode_status(self) -> None:
        if self.runtime.settings.offline_mode:
            self.mode_label.setText("● Local · solo lectura")
            self.subtitle.setText("Configure Impala para habilitar operaciones")
        else:
            self.mode_label.setText("● Impala · {}".format(self.runtime.settings.impala.dsn))
            self.subtitle.setText("Snapshot local con continuidad entre cargas de Impala")

    def _refresh_last_refresh(self) -> None:
        refresh = self.runtime.catalog.last_refresh()
        if refresh:
            status = {
                "initialized": "carga inicial",
                "advanced": "carga nueva",
                "unchanged": "esperando carga nueva",
                "rejected_stale": "carga antigua rechazada",
                "rejected_mutation": "carga inconsistente",
                "unavailable": "Impala no disponible · copia local",
            }.get(refresh.get("status"), "snapshot válido")
            measured_at = self._short_datetime(str(refresh.get("measured_at") or ""))
            if refresh.get("status") == "unavailable" and not measured_at:
                self.last_refresh_label.setText("Impala no disponible\nSin snapshot local")
            else:
                self.last_refresh_label.setText(
                    "Snapshot: {}\n{} · {} tablas".format(
                        measured_at,
                        status,
                        refresh.get("row_count", self.runtime.catalog.count()),
                    )
                )
        else:
            self.last_refresh_label.setText("Sin snapshot local")

    def open_settings(self) -> None:
        dialog = SettingsDialog(self.runtime.settings, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.runtime.update_settings(dialog.settings)
        except Exception as error:
            QMessageBox.critical(self, "Configuración", str(error))
            return
        self._populate_owners(dialog.settings.default_owner)
        self.refresh_views()
        self._append_terminal("SUCCESS", "Configuración", "Cambios guardados")

    def _start_scheduler(self) -> None:
        refresh = self.runtime.catalog.last_refresh()
        if refresh and refresh.get("checked_at"):
            self._last_sync_attempt_at = local_datetime(refresh["checked_at"])
        self.scheduler = QTimer(self)
        self.scheduler.setInterval(30_000)
        self.scheduler.timeout.connect(self._scheduled_tick)
        self.scheduler.start()
        QTimer.singleShot(1500, self._scheduled_tick)

    def _scheduled_tick(self) -> None:
        now = datetime.now()
        recovery_due = (
            self._last_recovery_attempt_at is None
            or (now - self._last_recovery_attempt_at).total_seconds() >= 600
        )
        if (
            self.runtime.settings.automatic_recovery
            and not self.runtime.settings.offline_mode
            and not self._busy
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
            and not self.runtime.settings.offline_mode
            and not self._busy
            and cleanup_due
            and self.runtime.expired_backups()
        ):
            self._start_backup_cleanup()
            return
        refresh = self.runtime.catalog.last_refresh()
        needs_refresh = catalog_refresh_due(
            now,
            self.runtime.settings.refresh_times,
            refresh.get("loaded_at") if refresh else None,
            self._last_sync_attempt_at,
        )
        if (
            not self.runtime.settings.offline_mode
            and not self._busy
            and needs_refresh
        ):
            self.refresh_catalog()
        risks = ReminderEvaluator(self.runtime.settings.reminders).notification_due(
            now, self._all_entries()
        )
        if risks:
            message = "Hay {} tabla(s) con {} días o más para recrear.".format(
                len(risks), self.runtime.settings.reminders.minimum_age_days
            )
            self.tray.showMessage(
                "Keeper · Recreación pendiente",
                message,
                QSystemTrayIcon.MessageIcon.Warning,
                12000,
            )
            self.runtime.settings.reminders.last_notified_date = now.date().isoformat()
            self.runtime.settings_store.save(self.runtime.settings)
            self._append_terminal("WARNING", "Recordatorios", message)

    def _tray_activated(self, reason) -> None:
        if reason in {
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        }:
            self._restore_window()

    def _restore_window(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _quit_application(self) -> None:
        if self._busy:
            QMessageBox.warning(
                self,
                "Keeper está procesando",
                "No se puede cerrar completamente mientras haya operaciones en curso. "
                "Puede ocultar la ventana y Keeper continuará en la bandeja.",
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
