from __future__ import annotations

from copy import deepcopy
from datetime import date
from typing import Dict, Iterable, List, Optional

from PySide6.QtCore import QDate, Qt, QTime
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from keeper_engine import CatalogEntry

from .config import AppSettings, ReminderRule


WEEK_LABELS = {
    "first": "Primera semana",
    "penultimate": "Penúltima semana",
    "last": "Última semana",
}

DAY_LABELS = {
    0: "Lunes",
    1: "Martes",
    2: "Miércoles",
    3: "Jueves",
    4: "Viernes",
    5: "Sábado",
    6: "Domingo",
}

TRIGGER_LABELS = {
    "threshold": "Umbral automático",
    "weekly": "Día semanal",
    "date": "Fecha específica",
    "monthly_week": "Semana del mes",
}


def reminder_rule_display(
    rule: ReminderRule,
    risk_window_start_day: int,
) -> tuple[str, str, str]:
    trigger = TRIGGER_LABELS.get(rule.trigger_type, rule.trigger_type)
    time_text = "{:02d}:{:02d}".format(
        rule.notification_hour, rule.notification_minute
    )
    if rule.trigger_type == "threshold":
        schedule = "Inmediato al detectar riesgo"
    elif rule.trigger_type == "date":
        try:
            date_text = date.fromisoformat(rule.notification_date).strftime("%d/%m/%Y")
        except ValueError:
            date_text = rule.notification_date or "Sin fecha"
        schedule = "{} · {}".format(date_text, time_text)
    elif rule.trigger_type == "weekly":
        schedule = "Cada {} · {}".format(
            DAY_LABELS.get(rule.weekday, str(rule.weekday)), time_text
        )
    else:
        schedule = "{} · {} · {}".format(
            WEEK_LABELS.get(rule.week_of_month, rule.week_of_month),
            DAY_LABELS.get(rule.weekday, str(rule.weekday)),
            time_text,
        )
    if rule.trigger_type == "threshold" or rule.follow_risk_window:
        threshold = "Inicio de riesgo · {} días".format(risk_window_start_day)
    else:
        threshold = "Desde {} días".format(rule.minimum_age_days)
    return trigger, schedule, threshold


def reminder_rule_status(
    rule: ReminderRule,
    enabled: bool,
    today: Optional[date] = None,
) -> str:
    if not enabled:
        return "Pausado"
    if rule.trigger_type == "threshold":
        return "Vigilando"
    if rule.trigger_type != "date":
        return "Programado"
    try:
        target = date.fromisoformat(rule.notification_date)
    except ValueError:
        return "Revisar"
    current = today or date.today()
    if target < current:
        return "Finalizado"
    if target == current and rule.last_notified_slot.startswith(current.isoformat()):
        return "Enviado"
    return "Programado"


class RiskWindowDialog(QDialog):
    def __init__(self, start_day: int, end_day: int, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Ventana de riesgo")
        self.setMinimumWidth(420)
        layout = QVBoxLayout(self)
        explanation = QLabel(
            "Define cuándo una tabla entra en acción prioritaria. Las tablas que "
            "superen el día final se mostrarán como críticas."
        )
        explanation.setWordWrap(True)
        layout.addWidget(explanation)
        form = QFormLayout()
        self.start_day = QSpinBox()
        self.start_day.setRange(1, 365)
        self.start_day.setSuffix(" días")
        self.start_day.setValue(start_day)
        self.end_day = QSpinBox()
        self.end_day.setRange(1, 365)
        self.end_day.setSuffix(" días")
        self.end_day.setValue(end_day)
        form.addRow("Día inicial", self.start_day)
        form.addRow("Día final", self.end_day)
        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._validate_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _validate_and_accept(self) -> None:
        if self.end_day.value() < self.start_day.value():
            QMessageBox.warning(
                self,
                "Ventana no válida",
                "El día final debe ser igual o mayor que el día inicial.",
            )
            return
        self.accept()

    def values(self) -> tuple[int, int]:
        return self.start_day.value(), self.end_day.value()


class ReminderRuleDialog(QDialog):
    def __init__(
        self,
        rule: Optional[ReminderRule] = None,
        parent=None,
        *,
        risk_window_start_day: int = 14,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Configurar recordatorio")
        self.resize(540, 390)
        self._source = deepcopy(rule or ReminderRule())
        self._risk_window_start_day = risk_window_start_day
        root = QVBoxLayout(self)
        intro = QLabel(
            "El aviso puede reaccionar automáticamente al umbral de riesgo o "
            "ejecutarse en un día, fecha o semana concreta."
        )
        intro.setWordWrap(True)
        root.addWidget(intro)
        form = QFormLayout()
        self.rule_form = form
        self.trigger = QComboBox()
        for value in ("threshold", "weekly", "date", "monthly_week"):
            self.trigger.addItem(TRIGGER_LABELS[value], value)
        self.trigger.setCurrentIndex(
            max(0, self.trigger.findData(self._source.trigger_type))
        )
        self.week = QComboBox()
        for value, label in WEEK_LABELS.items():
            self.week.addItem(label, value)
        self.week.setCurrentIndex(max(0, self.week.findData(self._source.week_of_month)))
        self.day = QComboBox()
        for value, label in DAY_LABELS.items():
            self.day.addItem(label, value)
        self.day.setCurrentIndex(max(0, self.day.findData(self._source.weekday)))
        self.date = QDateEdit()
        self.date.setCalendarPopup(True)
        self.date.setDisplayFormat("dd/MM/yyyy")
        source_date = QDate.fromString(self._source.notification_date, "yyyy-MM-dd")
        self.date.setDate(source_date if source_date.isValid() else QDate.currentDate())
        self.minimum_age = QSpinBox()
        self.minimum_age.setRange(0, 60)
        self.minimum_age.setSuffix(" días")
        self.minimum_age.setValue(self._source.minimum_age_days)
        self.notification_time = QTimeEdit()
        self.notification_time.setDisplayFormat("HH:mm")
        self.notification_time.setTime(
            QTime(
                self._source.notification_hour,
                self._source.notification_minute,
            )
        )
        self.threshold_help = QLabel(
            "Usará automáticamente el inicio de la ventana de riesgo: {} días. "
            "Se evalúa al actualizar el catálogo y evita repetir durante el día "
            "el mismo conjunto de tablas."
            .format(self._risk_window_start_day)
        )
        self.threshold_help.setWordWrap(True)
        self.threshold_help.setObjectName("DialogHint")
        form.addRow("Tipo de aviso", self.trigger)
        form.addRow("Semana del mes", self.week)
        form.addRow("Día", self.day)
        form.addRow("Fecha", self.date)
        form.addRow("Tablas desde", self.minimum_age)
        form.addRow("Hora", self.notification_time)
        form.addRow("", self.threshold_help)
        root.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        self.trigger.currentIndexChanged.connect(self._update_visible_fields)
        self._update_visible_fields()

    def _set_field_visible(self, field: QWidget, visible: bool) -> None:
        label = self._form_label(field)
        if label is not None:
            label.setVisible(visible)
        field.setVisible(visible)

    def _form_label(self, field: QWidget):
        return self.rule_form.labelForField(field)

    def _update_visible_fields(self, *_args) -> None:
        trigger = str(self.trigger.currentData())
        self._set_field_visible(self.week, trigger == "monthly_week")
        self._set_field_visible(self.day, trigger in {"weekly", "monthly_week"})
        self._set_field_visible(self.date, trigger == "date")
        self._set_field_visible(self.minimum_age, trigger != "threshold")
        self._set_field_visible(self.notification_time, trigger != "threshold")
        self.threshold_help.setVisible(trigger == "threshold")

    def rule(self) -> ReminderRule:
        selected_time = self.notification_time.time()
        trigger = str(self.trigger.currentData())
        return ReminderRule(
            rule_id=self._source.rule_id,
            trigger_type=trigger,
            week_of_month=str(self.week.currentData()),
            weekday=int(self.day.currentData()),
            notification_date=self.date.date().toString("yyyy-MM-dd"),
            minimum_age_days=self.minimum_age.value(),
            follow_risk_window=trigger == "threshold",
            notification_hour=selected_time.hour(),
            notification_minute=selected_time.minute(),
            last_notified_slot=self._source.last_notified_slot,
        )


class SettingsDialog(QDialog):
    def __init__(
        self,
        settings: AppSettings,
        available_dsns: Iterable[str] = (),
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Configuración de Keeper")
        self.resize(760, 640)
        self._settings = deepcopy(settings)
        self._risk_window_start_day = settings.risk_window_start_day
        self._reminder_rules = deepcopy(settings.reminders.rules)
        root = QVBoxLayout(self)
        tabs = QTabWidget()
        root.addWidget(tabs)

        general = QWidget()
        form = QFormLayout(general)
        self.default_owner = QLabel(settings.default_owner)
        self.default_owner.setToolTip(
            "Keeper obtiene este usuario de la sesión del equipo en cada inicio. "
            "Para consultar otro usuario use el selector de la pantalla Tablas."
        )
        self.parallel = QSpinBox()
        self.parallel.setRange(1, 4)
        self.parallel.setValue(settings.max_parallel_jobs)
        self.parallel_recreate = QSpinBox()
        self.parallel_recreate.setRange(1, 4)
        self.parallel_recreate.setValue(settings.max_parallel_recreations)
        self.parallel_recreate.setToolTip(
            "Una recreación consume más memoria, red y espacio temporal; 1 es lo recomendado."
        )
        self.parallel_stats = QSpinBox()
        self.parallel_stats.setRange(1, 4)
        self.parallel_stats.setValue(settings.max_parallel_stats)
        self.parallel_light = QSpinBox()
        self.parallel_light.setRange(1, 4)
        self.parallel_light.setValue(settings.max_parallel_light_operations)
        configured_times = list(settings.refresh_times[:2])
        while len(configured_times) < 2:
            configured_times.append(("10:00", "15:00")[len(configured_times)])
        first_time = QTime.fromString(configured_times[0], "HH:mm")
        second_time = QTime.fromString(configured_times[1], "HH:mm")
        self.refresh_time_1 = QTimeEdit()
        self.refresh_time_1.setDisplayFormat("HH:mm")
        self.refresh_time_1.setTime(first_time if first_time.isValid() else QTime(10, 0))
        self.refresh_time_2 = QTimeEdit()
        self.refresh_time_2.setDisplayFormat("HH:mm")
        self.refresh_time_2.setTime(
            second_time if second_time.isValid() else QTime(15, 0)
        )
        self.tray = QCheckBox("Mantener Keeper en ejecución al cerrar la ventana")
        self.tray.setChecked(settings.minimize_to_tray)
        self.automatic_recovery = QCheckBox(
            "Reanudar automáticamente recreaciones interrumpidas"
        )
        self.automatic_recovery.setChecked(settings.automatic_recovery)
        self.automatic_backup_cleanup = QCheckBox(
            "Limpiar automáticamente backups heredados o retenidos"
        )
        self.automatic_backup_cleanup.setChecked(settings.automatic_backup_cleanup)
        self.backup_retention = QSpinBox()
        self.backup_retention.setRange(0, 720)
        self.backup_retention.setSuffix(" horas")
        self.backup_retention.setSpecialValueText("Sin retención")
        self.backup_retention.setValue(settings.backup_retention_hours)
        form.addRow("Usuario del equipo", self.default_owner)
        form.addRow("Máximo total simultáneo", self.parallel)
        form.addRow("Recreaciones simultáneas", self.parallel_recreate)
        form.addRow("Compute stats simultáneos", self.parallel_stats)
        form.addRow("Operaciones livianas", self.parallel_light)
        form.addRow("Primera actualización", self.refresh_time_1)
        form.addRow("Segunda actualización", self.refresh_time_2)
        form.addRow("Retención tras validar", self.backup_retention)
        form.addRow("", self.tray)
        form.addRow("", self.automatic_recovery)
        form.addRow("", self.automatic_backup_cleanup)
        tabs.addTab(general, "General")

        impala = QWidget()
        impala_form = QFormLayout(impala)
        self.dsn = QComboBox()
        self.dsn.setEditable(True)
        for dsn in available_dsns:
            self.dsn.addItem(dsn)
        if settings.impala.dsn and self.dsn.findText(settings.impala.dsn) < 0:
            self.dsn.addItem(settings.impala.dsn)
        self.dsn.setCurrentText(settings.impala.dsn)
        self.dsn.setToolTip(
            "Keeper detecta los DSN de Impala configurados en Windows, excluye perfiles "
            "Sample y prioriza impala-virtual-prd. También puede escribir uno manualmente."
        )
        self.source_table = QLineEdit(settings.impala.source_table)
        self.timeout = QSpinBox()
        self.timeout.setRange(5, 300)
        self.timeout.setValue(settings.impala.connection_timeout_seconds)
        warning = QLabel(
            "Keeper usa la identidad configurada en el DSN. Cambiar el usuario visible "
            "solo filtra el catálogo y no suplanta credenciales."
        )
        warning.setWordWrap(True)
        warning.setStyleSheet("color:#8A5A00; background:#FFF7DF; padding:10px;")
        impala_form.addRow("DSN detectado", self.dsn)
        impala_form.addRow("Tabla central", self.source_table)
        impala_form.addRow("Timeout (segundos)", self.timeout)
        impala_form.addRow(warning)
        tabs.addTab(impala, "Impala")

        reminders = QWidget()
        reminders_layout = QVBoxLayout(reminders)
        self.reminders_enabled = QCheckBox("Activar notificaciones")
        self.reminders_enabled.setChecked(settings.reminders.enabled)
        self.reminders_enabled.stateChanged.connect(self._render_reminders)
        reminders_layout.addWidget(self.reminders_enabled)
        explanation = QLabel(
            "Combine avisos por umbral, día semanal, fecha específica o semana del "
            "mes. El umbral automático sigue la ventana de riesgo configurada."
        )
        explanation.setWordWrap(True)
        reminders_layout.addWidget(explanation)
        self.reminder_rules = QTableWidget(0, 4)
        self.reminder_rules.setObjectName("ReminderRulesTable")
        self.reminder_rules.setHorizontalHeaderLabels(
            ("Tipo de aviso", "Programación", "Umbral", "Estado")
        )
        self.reminder_rules.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.reminder_rules.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.reminder_rules.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.reminder_rules.verticalHeader().setVisible(False)
        self.reminder_rules.verticalHeader().setDefaultSectionSize(44)
        self.reminder_rules.setAlternatingRowColors(True)
        self.reminder_rules.setShowGrid(False)
        self.reminder_rules.setWordWrap(True)
        self.reminder_rules.setMinimumHeight(210)
        self.reminder_rules.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        rules_header = self.reminder_rules.horizontalHeader()
        rules_header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        rules_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        rules_header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        rules_header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.reminder_rules.doubleClicked.connect(self._edit_reminder)
        reminders_layout.addWidget(self.reminder_rules, 1)
        rule_actions = QHBoxLayout()
        add_rule = QPushButton("＋ Añadir")
        edit_rule = QPushButton("Editar")
        delete_rule = QPushButton("Eliminar")
        add_rule.clicked.connect(self._add_reminder)
        edit_rule.clicked.connect(self._edit_reminder)
        delete_rule.clicked.connect(self._delete_reminder)
        rule_actions.addWidget(add_rule)
        rule_actions.addWidget(edit_rule)
        rule_actions.addWidget(delete_rule)
        rule_actions.addStretch(1)
        reminders_layout.addLayout(rule_actions)
        self._render_reminders()
        tabs.addTab(reminders, "Recordatorios")

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    @property
    def settings(self) -> AppSettings:
        return self._settings

    def _render_reminders(self, *_args) -> None:
        self.reminder_rules.setRowCount(len(self._reminder_rules))
        for row, rule in enumerate(self._reminder_rules):
            trigger, schedule, threshold = reminder_rule_display(
                rule, self._risk_window_start_day
            )
            values = (
                trigger,
                schedule,
                threshold,
                reminder_rule_status(
                    rule, self.reminders_enabled.isChecked()
                ),
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column != 1:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.reminder_rules.setItem(row, column, item)

    def _add_reminder(self) -> None:
        dialog = ReminderRuleDialog(
            parent=self,
            risk_window_start_day=self._risk_window_start_day,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._reminder_rules.append(dialog.rule())
            self._render_reminders()

    def _edit_reminder(self, *_args) -> None:
        row = self.reminder_rules.currentRow()
        if row < 0 or row >= len(self._reminder_rules):
            return
        dialog = ReminderRuleDialog(
            self._reminder_rules[row],
            self,
            risk_window_start_day=self._risk_window_start_day,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._reminder_rules[row] = dialog.rule()
            self._render_reminders()
            self.reminder_rules.selectRow(row)

    def _delete_reminder(self) -> None:
        row = self.reminder_rules.currentRow()
        if row < 0 or row >= len(self._reminder_rules):
            return
        if len(self._reminder_rules) == 1:
            QMessageBox.warning(
                self,
                "Recordatorios",
                "Debe conservar al menos un recordatorio; puede desactivar los avisos.",
            )
            return
        del self._reminder_rules[row]
        self._render_reminders()

    def _save(self) -> None:
        value = deepcopy(self._settings)
        value.default_owner = self._settings.default_owner
        value.max_parallel_jobs = self.parallel.value()
        value.max_parallel_recreations = self.parallel_recreate.value()
        value.max_parallel_stats = self.parallel_stats.value()
        value.max_parallel_light_operations = self.parallel_light.value()
        value.refresh_times = sorted(
            [
                self.refresh_time_1.time().toString("HH:mm"),
                self.refresh_time_2.time().toString("HH:mm"),
            ]
        )
        value.minimize_to_tray = self.tray.isChecked()
        value.automatic_recovery = self.automatic_recovery.isChecked()
        value.automatic_backup_cleanup = self.automatic_backup_cleanup.isChecked()
        value.backup_retention_hours = self.backup_retention.value()
        value.impala.enabled = True
        value.impala.dsn = self.dsn.currentText().strip()
        value.impala.source_table = self.source_table.text().strip()
        value.impala.connection_timeout_seconds = self.timeout.value()
        value.reminders.enabled = self.reminders_enabled.isChecked()
        value.reminders.rules = deepcopy(self._reminder_rules)
        if not value.impala.dsn:
            QMessageBox.warning(self, "Configuración", "Debe indicar el DSN de Impala.")
            return
        if not value.impala.source_table:
            QMessageBox.warning(
                self,
                "Configuración",
                "Debe indicar la tabla central de Impala.",
            )
            return
        try:
            value.validate()
        except ValueError as error:
            QMessageBox.warning(self, "Configuración", str(error))
            return
        self._settings = value
        self.accept()


class RecreateDialog(QDialog):
    def __init__(
        self,
        entries: List[CatalogEntry],
        max_parallel_recreations: int = 1,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Recrear tablas")
        self.resize(760, 590)
        self._entries = list(entries)
        self._max_parallel_recreations = max(1, max_parallel_recreations)
        any_partitioned = any(entry.is_partitioned for entry in entries)
        all_partitioned = all(entry.is_partitioned for entry in entries)
        layout = QVBoxLayout(self)
        title = QLabel("Vista previa · {} tabla(s)".format(len(entries)))
        title.setStyleSheet("font-size:18px; font-weight:700;")
        layout.addWidget(title)
        self.preview = QTableWidget(len(entries), 4)
        self.preview.setHorizontalHeaderLabels(
            ("Tabla", "Tamaño", "Estructura", "Plan previsto")
        )
        self.preview.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.preview.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.preview.verticalHeader().setVisible(False)
        self.preview.setAlternatingRowColors(True)
        self.preview.setMaximumHeight(190)
        preview_header = self.preview.horizontalHeader()
        preview_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        preview_header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        preview_header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        preview_header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.preview)
        form = QFormLayout()
        self.quality = QComboBox()
        self.quality.addItem(
            "Estricto: esquema, contenido, total y registros por partición",
            "strict",
        )
        self.quality.addItem("Estándar: esquema, total y particiones", "standard")
        self.quality.addItem("Rápido: esquema y total", "rapid")
        self.copy_mode = QComboBox()
        self.copy_mode.addItem(
            "Automática: Keeper decide según volumen y particiones", "auto"
        )
        self.copy_mode.addItem(
            "Completa: una sola inserción dinámica", "full"
        )
        if any_partitioned:
            self.copy_mode.addItem(
                "Por particiones: reanudable con checkpoints", "partitions"
            )
        self.compute = QCheckBox("Calcular estadísticas al finalizar")
        self.compute.setChecked(False)
        self.compute.setToolTip(
            "Opcional. Puede aumentar considerablemente la duración; también puede "
            "ejecutarse después desde Compute stats."
        )
        form.addRow("Estrategia de copia", self.copy_mode)
        form.addRow("Control de calidad", self.quality)
        form.addRow("", self.compute)
        layout.addLayout(form)
        self.strategy_note = QLabel()
        self.strategy_note.setWordWrap(True)
        self.strategy_note.setStyleSheet(
            "color:#475569; background:#EEF6FB; padding:10px;"
        )
        layout.addWidget(self.strategy_note)
        self.preview_summary = QLabel()
        self.preview_summary.setWordWrap(True)
        self.preview_summary.setStyleSheet(
            "font-weight:600; color:#0F4C5C; background:#E7F8FA; padding:10px;"
        )
        layout.addWidget(self.preview_summary)
        self._all_partitioned = all_partitioned
        self._any_partitioned = any_partitioned
        self.copy_mode.currentIndexChanged.connect(self._update_strategy_note)
        self.quality.currentIndexChanged.connect(self._update_strategy_note)
        self._update_strategy_note()
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def options(self) -> Dict[str, object]:
        return {
            "copy_mode": self.copy_mode.currentData(),
            "quality_level": self.quality.currentData(),
            "compute_stats_after": self.compute.isChecked(),
        }

    def _update_strategy_note(self) -> None:
        mode = str(self.copy_mode.currentData())
        if mode == "partitions":
            message = (
                "Keeper sobrescribirá cada partición de forma idempotente y validará "
                "grupos adaptativos. Si la conexión se interrumpe, podrá continuar "
                "desde el último lote correcto."
            )
            if not self._all_partitioned:
                message += (
                    " Las tablas del lote que no tengan particiones se recrearán "
                    "automáticamente mediante copia completa."
                )
        elif mode == "full":
            message = (
                "Keeper hará una sola inserción. Es la ruta más rápida para tablas "
                "pequeñas o medianas y para todas las tablas sin particiones."
            )
        else:
            message = (
                "Keeper usará checkpoints para tablas grandes o con muchas particiones, "
                "y una sola inserción para las demás. El umbral automático actual es "
                "20 GB o 64 particiones."
            )
            if not self._any_partitioned:
                message += " La selección actual no tiene particiones."
        self.strategy_note.setText(
            message
            + " La candidata completa se valida antes del intercambio y el backup "
            "transitorio se elimina al verificar la tabla productiva."
        )
        total_size = sum(max(0.0, float(entry.size_gb or 0.0)) for entry in self._entries)
        peak_sizes = sorted(
            (max(0.0, float(entry.size_gb or 0.0)) for entry in self._entries),
            reverse=True,
        )[: self._max_parallel_recreations]
        peak_size = sum(peak_sizes)
        for row, entry in enumerate(self._entries):
            if not entry.is_partitioned:
                plan = "Completa"
            elif mode == "partitions":
                plan = "Por particiones"
            elif mode == "full":
                plan = "Completa"
            elif float(entry.size_gb or 0.0) >= 20.0:
                plan = "Por particiones"
            else:
                plan = "Auto al inspeccionar*"
            values = (
                entry.table_name,
                "{:.2f} GB".format(float(entry.size_gb or 0.0)),
                "Particionada" if entry.is_partitioned else "Sin particiones",
                plan,
            )
            for column, value in enumerate(values):
                item = self.preview.item(row, column) or QTableWidgetItem()
                item.setText(value)
                if column > 0:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.preview.setItem(row, column, item)
        self.preview_summary.setText(
            "Volumen origen: {:.2f} GB  ·  Pico temporal estimado: hasta {:.2f} GB  ·  "
            "Concurrencia de recreación: {}  ·  Calidad: {}.  "
            "*El número real de particiones se "
            "confirma en Impala antes de copiar.".format(
                total_size,
                peak_size,
                self._max_parallel_recreations,
                self.quality.currentText().split(":", 1)[0],
            )
        )


class StatsDialog(QDialog):
    def __init__(self, count: int, any_partitioned: bool, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Calcular estadísticas")
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Procesar {} tabla(s)".format(count)))
        self.mode = QComboBox()
        self.mode.addItem("COMPUTE STATS completo", "stats_full")
        if any_partitioned:
            self.mode.addItem(
                "COMPUTE INCREMENTAL STATS (solo particiones faltantes)",
                "stats_incremental",
            )
        layout.addWidget(self.mode)
        info = QLabel(
            "Para tablas no particionadas Keeper utilizará COMPUTE STATS aunque se "
            "seleccione el modo incremental."
        )
        info.setWordWrap(True)
        layout.addWidget(info)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @property
    def operation(self) -> str:
        return str(self.mode.currentData())


class OwnerDialog(QDialog):
    def __init__(self, count: int, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Cambiar propietario")
        layout = QFormLayout(self)
        layout.addRow(QLabel("Cambiar propietario de {} tabla(s)".format(count)))
        self.owner = QLineEdit()
        self.kind = QComboBox()
        self.kind.addItem("Usuario", "USER")
        self.kind.addItem("Rol", "ROLE")
        layout.addRow("Nuevo propietario", self.owner)
        layout.addRow("Tipo", self.kind)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._accept_if_valid)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def _accept_if_valid(self) -> None:
        if not self.owner.text().strip():
            QMessageBox.warning(self, "Propietario", "Indique el nuevo propietario.")
            return
        self.accept()

    def options(self) -> Dict[str, str]:
        return {
            "new_owner": self.owner.text().strip(),
            "owner_kind": str(self.kind.currentData()),
        }


class PurgeDialog(QDialog):
    def __init__(self, table_names: List[str], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Depurar con PURGE")
        self.resize(520, 390)
        self.phrase = "DEPURAR {} TABLAS".format(len(table_names))
        layout = QVBoxLayout(self)
        warning = QLabel("Esta operación elimina las tablas y sus archivos de forma inmediata.")
        warning.setWordWrap(True)
        warning.setStyleSheet(
            "font-size:16px; font-weight:700; color:#B42318; background:#FFF0EE; padding:12px;"
        )
        layout.addWidget(warning)
        names = QPlainTextEdit("\n".join(table_names))
        names.setReadOnly(True)
        names.setMaximumHeight(135)
        layout.addWidget(names)
        layout.addWidget(QLabel("Escriba exactamente: {}".format(self.phrase)))
        self.confirmation = QLineEdit()
        layout.addWidget(self.confirmation)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._confirm)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _confirm(self) -> None:
        if self.confirmation.text().strip() != self.phrase:
            QMessageBox.warning(self, "Confirmación", "La frase no coincide.")
            return
        self.accept()
