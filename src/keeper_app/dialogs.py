from __future__ import annotations

from copy import deepcopy
from typing import Dict, Iterable, List, Optional

from PySide6.QtCore import QTime
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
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


class ReminderRuleDialog(QDialog):
    def __init__(
        self,
        rule: Optional[ReminderRule] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Configurar recordatorio")
        self._source = deepcopy(rule or ReminderRule())
        form = QFormLayout(self)
        self.week = QComboBox()
        for value, label in WEEK_LABELS.items():
            self.week.addItem(label, value)
        self.week.setCurrentIndex(max(0, self.week.findData(self._source.week_of_month)))
        self.day = QComboBox()
        for value, label in DAY_LABELS.items():
            self.day.addItem(label, value)
        self.day.setCurrentIndex(max(0, self.day.findData(self._source.weekday)))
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
        form.addRow("Semana del mes", self.week)
        form.addRow("Día", self.day)
        form.addRow("Tablas desde", self.minimum_age)
        form.addRow("Hora", self.notification_time)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def rule(self) -> ReminderRule:
        selected_time = self.notification_time.time()
        return ReminderRule(
            rule_id=self._source.rule_id,
            week_of_month=str(self.week.currentData()),
            weekday=int(self.day.currentData()),
            minimum_age_days=self.minimum_age.value(),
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
        self.resize(650, 560)
        self._settings = deepcopy(settings)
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
        self.refresh_times = QLineEdit(", ".join(settings.refresh_times))
        self.tray = QCheckBox("Mantener Keeper en ejecución al cerrar la ventana")
        self.tray.setChecked(settings.minimize_to_tray)
        self.automatic_recovery = QCheckBox(
            "Reanudar automáticamente recreaciones interrumpidas"
        )
        self.automatic_recovery.setChecked(settings.automatic_recovery)
        self.automatic_backup_cleanup = QCheckBox(
            "Eliminar backups automáticamente al vencer la retención"
        )
        self.automatic_backup_cleanup.setChecked(settings.automatic_backup_cleanup)
        self.backup_retention = QSpinBox()
        self.backup_retention.setRange(1, 720)
        self.backup_retention.setSuffix(" horas")
        self.backup_retention.setValue(settings.backup_retention_hours)
        form.addRow("Usuario del equipo", self.default_owner)
        form.addRow("Trabajos simultáneos", self.parallel)
        form.addRow("Actualizar catálogo (HH:MM)", self.refresh_times)
        form.addRow("Retención del backup", self.backup_retention)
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
        reminders_layout.addWidget(self.reminders_enabled)
        explanation = QLabel(
            "Puede combinar varios avisos. Cada uno define semana, día, hora y la "
            "antigüedad mínima de las tablas que se deben recrear."
        )
        explanation.setWordWrap(True)
        reminders_layout.addWidget(explanation)
        self.reminder_rules = QTableWidget(0, 4)
        self.reminder_rules.setHorizontalHeaderLabels(
            ("Semana", "Día", "Desde", "Hora")
        )
        self.reminder_rules.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.reminder_rules.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.reminder_rules.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.reminder_rules.verticalHeader().setVisible(False)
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

    def _render_reminders(self) -> None:
        self.reminder_rules.setRowCount(len(self._reminder_rules))
        for row, rule in enumerate(self._reminder_rules):
            values = (
                WEEK_LABELS[rule.week_of_month],
                DAY_LABELS[rule.weekday],
                "{} días".format(rule.minimum_age_days),
                "{:02d}:{:02d}".format(
                    rule.notification_hour, rule.notification_minute
                ),
            )
            for column, value in enumerate(values):
                self.reminder_rules.setItem(row, column, QTableWidgetItem(value))
        self.reminder_rules.resizeColumnsToContents()

    def _add_reminder(self) -> None:
        dialog = ReminderRuleDialog(parent=self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._reminder_rules.append(dialog.rule())
            self._render_reminders()

    def _edit_reminder(self, *_args) -> None:
        row = self.reminder_rules.currentRow()
        if row < 0 or row >= len(self._reminder_rules):
            return
        dialog = ReminderRuleDialog(self._reminder_rules[row], self)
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
        value.refresh_times = [
            part.strip() for part in self.refresh_times.text().split(",") if part.strip()
        ]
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
    def __init__(self, table_names: List[str], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Recrear tablas")
        self.resize(520, 390)
        layout = QVBoxLayout(self)
        title = QLabel("Se recrearán {} tabla(s)".format(len(table_names)))
        title.setStyleSheet("font-size:18px; font-weight:700;")
        layout.addWidget(title)
        names = QPlainTextEdit("\n".join(table_names))
        names.setReadOnly(True)
        names.setMaximumHeight(135)
        layout.addWidget(names)
        form = QFormLayout()
        self.quality = QComboBox()
        self.quality.addItem(
            "Estricto: esquema, contenido, total y registros por partición",
            "strict",
        )
        self.quality.addItem("Estándar: esquema, total y particiones", "standard")
        self.quality.addItem("Rápido: esquema y total", "rapid")
        self.compute = QCheckBox("Calcular estadísticas al finalizar")
        self.compute.setChecked(True)
        form.addRow("Control de calidad", self.quality)
        form.addRow("", self.compute)
        layout.addLayout(form)
        note = QLabel(
            "Keeper no elimina la original durante el intercambio: la renombra como backup, "
            "activa la copia validada y conserva ambos estados para recuperación automática."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color:#475569; background:#EEF6FB; padding:10px;")
        layout.addWidget(note)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def options(self) -> Dict[str, object]:
        return {
            "quality_level": self.quality.currentData(),
            "compute_stats_after": self.compute.isChecked(),
        }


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
