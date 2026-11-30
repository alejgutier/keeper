from __future__ import annotations

from copy import deepcopy
from datetime import date
from typing import Callable, Dict, Iterable, List, Optional

from PySide6.QtCore import QDate, QPointF, QRectF, Qt, QThreadPool, QTime
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStyle,
    QStyleOptionButton,
    QStyleOptionSpinBox,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from keeper_engine import CatalogEntry

from .config import (
    DEFAULT_TEMPORARY_DATABASE,
    AppSettings,
    AutomaticRecreationCandidate,
    DsnOperationalProfile,
    ImpalaSettings,
    ReminderRule,
)
from .error_messages import technical_summary
from .theme import KeeperComboBox
from .workers import FunctionWorker


_SORT_ROLE = int(Qt.ItemDataRole.UserRole) + 1


class _SortableTableItem(QTableWidgetItem):
    def __init__(self, text: object = "", sort_value: object = None) -> None:
        super().__init__(str(text))
        self.setData(
            _SORT_ROLE,
            str(text).casefold() if sort_value is None else sort_value,
        )

    def __lt__(self, other: QTableWidgetItem) -> bool:
        left = self.data(_SORT_ROLE)
        right = other.data(_SORT_ROLE)
        try:
            return left < right
        except TypeError:
            return str(left).casefold() < str(right).casefold()


class _VisibleArrowSpinBox(QSpinBox):
    """Spin box whose arrows remain visible under the corporate Windows theme."""

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        option = QStyleOptionSpinBox()
        self.initStyleOption(option)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor("#183344"), 1.8)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        for sub_control, upward in (
            (QStyle.SubControl.SC_SpinBoxUp, True),
            (QStyle.SubControl.SC_SpinBoxDown, False),
        ):
            rect = self.style().subControlRect(
                QStyle.ComplexControl.CC_SpinBox,
                option,
                sub_control,
                self,
            )
            center = rect.center()
            offset = 3.3
            vertical = -2.0 if upward else 2.0
            painter.drawLine(
                QPointF(center.x() - offset, center.y() + vertical),
                QPointF(center.x(), center.y() - vertical),
            )
            painter.drawLine(
                QPointF(center.x(), center.y() - vertical),
                QPointF(center.x() + offset, center.y() + vertical),
            )


class _VisibleCheckBox(QCheckBox):
    """Checkbox with explicit contrast independent of the Windows theme."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.setProperty("visibleIndicator", True)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        option = QStyleOptionButton()
        self.initStyleOption(option)
        rect = self.style().subElementRect(
            QStyle.SubElement.SE_CheckBoxIndicator,
            option,
            self,
        )
        if not rect.isValid():
            return
        checked = self.checkState() != Qt.CheckState.Unchecked
        enabled = self.isEnabled()
        fill = (
            QColor("#0D8FA8" if enabled else "#91ADB4")
            if checked
            else QColor("#FFFFFF" if enabled else "#E7ECEE")
        )
        border = QColor(
            "#086F83"
            if checked and enabled
            else ("#71838D" if enabled else "#B9C4C9")
        )
        if enabled and (self.underMouse() or self.hasFocus()):
            border = QColor("#0D8FA8")
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        box = QRectF(rect).adjusted(0.75, 0.75, -0.75, -0.75)
        painter.setPen(QPen(border, 1.5))
        painter.setBrush(fill)
        painter.drawRoundedRect(box, 3.0, 3.0)
        if self.checkState() == Qt.CheckState.Checked:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            pen = QPen(QColor("#FFFFFF"), 2.0)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.drawLine(
                QPointF(box.left() + box.width() * 0.23, box.center().y()),
                QPointF(
                    box.left() + box.width() * 0.43,
                    box.bottom() - box.height() * 0.25,
                ),
            )
            painter.drawLine(
                QPointF(
                    box.left() + box.width() * 0.43,
                    box.bottom() - box.height() * 0.25,
                ),
                QPointF(
                    box.right() - box.width() * 0.18,
                    box.top() + box.height() * 0.25,
                ),
            )
        elif self.checkState() == Qt.CheckState.PartiallyChecked:
            painter.setPen(QPen(QColor("#FFFFFF"), 2.0))
            painter.drawLine(
                QPointF(box.left() + 4.0, box.center().y()),
                QPointF(box.right() - 4.0, box.center().y()),
            )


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
        self.start_day = _VisibleArrowSpinBox()
        self.start_day.setRange(1, 365)
        self.start_day.setSuffix(" días")
        self.start_day.setValue(start_day)
        self.end_day = _VisibleArrowSpinBox()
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
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Guardar")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancelar")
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


class AutomaticRecreationPolicyDialog(QDialog):
    def __init__(
        self,
        enabled: bool,
        threshold_days: int,
        candidate_count: int,
        maintenance_window_enabled: bool,
        maintenance_window_start: str,
        maintenance_window_end: str,
        maintenance_weekdays: Iterable[int],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Recreación automática")
        self.setMinimumWidth(590)
        layout = QVBoxLayout(self)
        explanation = QLabel(
            "Keeper solo encolará las tablas marcadas con estrella. Antes de "
            "recrear volverá a validar conexión, permisos, estructura y candados."
        )
        explanation.setWordWrap(True)
        layout.addWidget(explanation)
        self.enabled = _VisibleCheckBox("Activar recreaciones automáticas")
        self.enabled.setChecked(enabled)
        layout.addWidget(self.enabled)
        form = QFormLayout()
        self.threshold = _VisibleArrowSpinBox()
        self.threshold.setRange(1, 9999)
        self.threshold.setSuffix(" días")
        self.threshold.setValue(threshold_days)
        form.addRow("Umbral del DSN", self.threshold)
        form.addRow("Tablas candidatas", QLabel(str(candidate_count)))
        layout.addLayout(form)
        self.maintenance_window = _VisibleCheckBox(
            "Ejecutar solamente dentro de una ventana de mantenimiento"
        )
        self.maintenance_window.setChecked(maintenance_window_enabled)
        layout.addWidget(self.maintenance_window)
        window_form = QFormLayout()
        self.maintenance_start = QTimeEdit()
        self.maintenance_start.setDisplayFormat("HH:mm")
        parsed_start = QTime.fromString(maintenance_window_start, "HH:mm")
        self.maintenance_start.setTime(
            parsed_start if parsed_start.isValid() else QTime(20, 0)
        )
        self.maintenance_end = QTimeEdit()
        self.maintenance_end.setDisplayFormat("HH:mm")
        parsed_end = QTime.fromString(maintenance_window_end, "HH:mm")
        self.maintenance_end.setTime(
            parsed_end if parsed_end.isValid() else QTime(5, 0)
        )
        window_form.addRow("Desde", self.maintenance_start)
        window_form.addRow("Hasta", self.maintenance_end)
        layout.addLayout(window_form)
        weekday_row = QHBoxLayout()
        configured_days = {int(value) for value in maintenance_weekdays}
        self.maintenance_days = {}
        for weekday, short_label in enumerate(("L", "M", "X", "J", "V", "S", "D")):
            checkbox = _VisibleCheckBox(short_label)
            checkbox.setChecked(weekday in configured_days)
            checkbox.setToolTip(DAY_LABELS[weekday])
            self.maintenance_days[weekday] = checkbox
            weekday_row.addWidget(checkbox)
        weekday_row.addStretch(1)
        weekday_host = QWidget()
        weekday_host.setLayout(weekday_row)
        days_form = QFormLayout()
        days_form.addRow("Días de inicio", weekday_host)
        layout.addLayout(days_form)
        window_note = QLabel(
            "Si la hora final es anterior a la inicial, la ventana termina al día "
            "siguiente. El día seleccionado corresponde al inicio de la ventana."
        )
        window_note.setObjectName("DialogHint")
        window_note.setWordWrap(True)
        layout.addWidget(window_note)
        note = QLabel(
            "El umbral de este perfil ODBC aplica a sus estrellas configuradas por edad. "
            "Cada tabla también puede programarse para una fecha concreta."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        self.maintenance_window.toggled.connect(self._update_window_fields)
        self._update_window_fields()
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Guardar")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancelar")
        buttons.accepted.connect(self._validate_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _update_window_fields(self) -> None:
        enabled = self.maintenance_window.isChecked()
        self.maintenance_start.setEnabled(enabled)
        self.maintenance_end.setEnabled(enabled)
        for checkbox in self.maintenance_days.values():
            checkbox.setEnabled(enabled)

    def _validate_and_accept(self) -> None:
        if self.maintenance_window.isChecked() and not any(
            checkbox.isChecked() for checkbox in self.maintenance_days.values()
        ):
            QMessageBox.warning(
                self,
                "Ventana de mantenimiento",
                "Seleccione al menos un día para iniciar la ventana.",
            )
            return
        self.accept()

    def values(self) -> tuple[bool, int, bool, str, str, List[int]]:
        return (
            self.enabled.isChecked(),
            self.threshold.value(),
            self.maintenance_window.isChecked(),
            self.maintenance_start.time().toString("HH:mm"),
            self.maintenance_end.time().toString("HH:mm"),
            [
                weekday
                for weekday, checkbox in self.maintenance_days.items()
                if checkbox.isChecked()
            ],
        )


class AutomaticRecreationCandidateDialog(QDialog):
    def __init__(
        self,
        table_name: str,
        threshold_days: int,
        candidate: Optional[AutomaticRecreationCandidate] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(
            "Editar recreación automática"
            if candidate is not None
            else "Programar recreación automática"
        )
        self.setMinimumWidth(560)
        self._remove_requested = False
        root = QVBoxLayout(self)
        title = QLabel(table_name)
        title.setWordWrap(True)
        title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(title)
        warning = QLabel(
            "La estrella autoriza a Keeper a encolar esta tabla cuando se cumpla "
            "la regla. La ejecución conservará todos los controles de seguridad. "
            "Quitarla no cancela un trabajo que ya esté en la cola."
        )
        warning.setWordWrap(True)
        root.addWidget(warning)
        form = QFormLayout()
        self.trigger = KeeperComboBox()
        self.trigger.addItem(
            "Umbral del perfil ODBC ({} días)".format(threshold_days), "threshold"
        )
        self.trigger.addItem("Fecha concreta", "date")
        self.target_date = QDateEdit()
        self.target_date.setCalendarPopup(True)
        self.target_date.setDisplayFormat("dd/MM/yyyy")
        minimum_date = QDate.currentDate()
        if candidate is not None:
            configured_date = QDate.fromString(candidate.target_date, "yyyy-MM-dd")
            if configured_date.isValid() and configured_date < minimum_date:
                minimum_date = configured_date
        self.target_date.setMinimumDate(minimum_date)
        self.target_date.setDate(QDate.currentDate())
        if candidate is not None:
            self.trigger.setCurrentIndex(
                max(0, self.trigger.findData(candidate.trigger_type))
            )
            parsed = QDate.fromString(candidate.target_date, "yyyy-MM-dd")
            if parsed.isValid():
                self.target_date.setDate(parsed)
        form.addRow("Ejecutar al alcanzar", self.trigger)
        form.addRow("Fecha", self.target_date)
        root.addLayout(form)
        self.trigger.currentIndexChanged.connect(self._update_fields)
        self._update_fields()

        actions = QHBoxLayout()
        if candidate is not None:
            remove = QPushButton("Quitar estrella")
            remove.setProperty("danger", True)
            remove.clicked.connect(self._remove)
            actions.addWidget(remove)
        actions.addStretch(1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Guardar")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancelar")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        actions.addWidget(buttons)
        root.addLayout(actions)

    def _update_fields(self) -> None:
        self.target_date.setEnabled(self.trigger.currentData() == "date")

    def _remove(self) -> None:
        self._remove_requested = True
        self.accept()

    @property
    def remove_requested(self) -> bool:
        return self._remove_requested

    def values(self) -> tuple[str, str]:
        trigger = str(self.trigger.currentData() or "threshold")
        target_date = (
            self.target_date.date().toString("yyyy-MM-dd")
            if trigger == "date"
            else ""
        )
        return trigger, target_date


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
        self.trigger = KeeperComboBox()
        for value in ("threshold", "weekly", "date", "monthly_week"):
            self.trigger.addItem(TRIGGER_LABELS[value], value)
        self.trigger.setCurrentIndex(
            max(0, self.trigger.findData(self._source.trigger_type))
        )
        self.week = KeeperComboBox()
        for value, label in WEEK_LABELS.items():
            self.week.addItem(label, value)
        self.week.setCurrentIndex(max(0, self.week.findData(self._source.week_of_month)))
        self.day = KeeperComboBox()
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
        catalog_test_callback: Optional[
            Callable[[ImpalaSettings, str], Dict[str, object]]
        ] = None,
        catalog_owner: str = "",
        reminders_only: bool = False,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(
            "Recordatorios de Keeper" if reminders_only else "Configuración de Keeper"
        )
        preferred_height = 570 if reminders_only else 680
        screen = self.screen()
        available_height = (
            screen.availableGeometry().height() if screen is not None else preferred_height
        )
        self.resize(820, min(preferred_height, max(480, available_height - 72)))
        self.setMinimumSize(680, 460)
        self._settings = deepcopy(settings)
        self._catalog_test_callback = catalog_test_callback
        self._catalog_owner = catalog_owner.strip() or settings.default_owner
        self._catalog_test_worker: Optional[FunctionWorker] = None
        self._catalog_test_signature: Optional[tuple[str, str]] = None
        self._catalog_test_abandoned = False
        self._initial_catalog_signature = (
            settings.impala.dsn.strip().casefold(),
            settings.impala.source_table.strip().casefold(),
        )
        self._risk_window_start_day = settings.risk_window_start_day
        self._reminder_rules = deepcopy(settings.reminders.rules)
        self._profile_source_dsn = settings.impala.dsn.strip()
        root = QVBoxLayout(self)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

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
        self.tray = _VisibleCheckBox(
            "Mantener Keeper en ejecución al cerrar la ventana"
        )
        self.tray.setChecked(settings.minimize_to_tray)
        self.start_with_windows = _VisibleCheckBox(
            "Iniciar Keeper al iniciar sesión en Windows"
        )
        self.start_with_windows.setChecked(settings.start_with_windows)
        self.start_with_windows.setToolTip(
            "Se registra únicamente para su usuario y se abre minimizado en la "
            "bandeja. No instala servicios ni requiere permisos de administrador."
        )
        self.automatic_recovery = _VisibleCheckBox(
            "Reanudar automáticamente recreaciones interrumpidas"
        )
        self.automatic_recovery.setChecked(settings.automatic_recovery)
        self.automatic_backup_cleanup = _VisibleCheckBox(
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
        form.addRow("", self.start_with_windows)
        form.addRow("", self.automatic_recovery)
        form.addRow("", self.automatic_backup_cleanup)
        self.tabs.addTab(general, "General")

        impala = QWidget()
        impala.setObjectName("SettingsImpalaPage")
        impala.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        impala_form = QFormLayout(impala)
        self.dsn = KeeperComboBox()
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
        self.source_table.setPlaceholderText("base_de_datos.nombre_tabla")
        self.temporary_database = QLineEdit(
            settings.impala.temporary_database.strip()
            or DEFAULT_TEMPORARY_DATABASE
        )
        self.temporary_database.setPlaceholderText(DEFAULT_TEMPORARY_DATABASE)
        self.temporary_database.setToolTip(
            "Base de datos de Impala donde Keeper crea la tabla candidata, el backup "
            "transitorio y una eventual cuarentena. La tabla final siempre conserva "
            "su base productiva original. Si la deja vacía, Keeper usará proceso."
        )
        self.test_source_button = QPushButton("✓  Probar tabla")
        self.test_source_button.setToolTip(
            "Comprueba el DSN, el contrato de columnas y el filtro por usuario "
            "sin guardar cambios."
        )
        self.test_source_button.setEnabled(catalog_test_callback is not None)
        self.test_source_button.clicked.connect(self._test_catalog_source)
        source_row = QWidget()
        source_layout = QHBoxLayout(source_row)
        source_layout.setContentsMargins(0, 0, 0, 0)
        source_layout.setSpacing(8)
        source_layout.addWidget(self.source_table, 1)
        source_layout.addWidget(self.test_source_button)
        self.catalog_test_status = QLabel(
            "Valide la tabla antes de cambiar la fuente del catálogo."
        )
        self.catalog_test_status.setObjectName("CatalogNotice")
        self.catalog_test_status.setProperty("tone", "neutral")
        self.catalog_test_status.setWordWrap(True)
        self.timeout = QSpinBox()
        self.timeout.setRange(5, 3600)
        self.timeout.setValue(settings.impala.connection_timeout_seconds)
        active_profile = settings.profile_for_dsn(settings.impala.dsn)
        if active_profile is None:
            active_profile = DsnOperationalProfile(
                dsn=settings.impala.dsn or "perfil",
                source_table=settings.impala.source_table,
                temporary_database=settings.impala.temporary_database,
                connection_timeout_seconds=settings.impala.connection_timeout_seconds,
                refresh_times=list(settings.refresh_times),
                threshold_days=settings.automatic_recreation.threshold_days,
                maintenance_window_enabled=(
                    settings.automatic_recreation.maintenance_window_enabled
                ),
                maintenance_window_start=(
                    settings.automatic_recreation.maintenance_window_start
                ),
                maintenance_window_end=(
                    settings.automatic_recreation.maintenance_window_end
                ),
                maintenance_weekdays=list(
                    settings.automatic_recreation.maintenance_weekdays
                ),
                max_parallel_jobs=settings.max_parallel_jobs,
                max_parallel_recreations=settings.max_parallel_recreations,
                max_parallel_stats=settings.max_parallel_stats,
                max_parallel_light_operations=settings.max_parallel_light_operations,
            )
        self.profile_enabled = _VisibleCheckBox(
            "Perfil habilitado para ejecutar trabajos"
        )
        self.profile_enabled.setChecked(active_profile.enabled)
        self.profile_scheduler = _VisibleCheckBox(
            "Este perfil puede liderar recreaciones automáticas"
        )
        self.profile_scheduler.setChecked(active_profile.scheduler_enabled)
        self.profile_timezone = QLineEdit(active_profile.timezone_name)
        self.profile_timezone.setPlaceholderText("America/Bogota")
        self.profile_threshold = QSpinBox()
        self.profile_threshold.setRange(1, 9999)
        self.profile_threshold.setSuffix(" días")
        self.profile_threshold.setValue(active_profile.threshold_days)
        self.profile_catalog_age = QSpinBox()
        self.profile_catalog_age.setRange(0, 365)
        self.profile_catalog_age.setSuffix(" días")
        self.profile_catalog_age.setValue(active_profile.catalog_max_age_days)
        self.profile_catalog_age.setToolTip(
            "Antigüedad máxima de la medición central para recrear automáticamente. "
            "Cero exige una medición de hoy."
        )
        profile_times = list(active_profile.refresh_times[:2])
        while len(profile_times) < 2:
            profile_times.append(("10:00", "15:00")[len(profile_times)])
        self.profile_refresh_1 = QTimeEdit()
        self.profile_refresh_1.setDisplayFormat("HH:mm")
        self.profile_refresh_1.setTime(QTime.fromString(profile_times[0], "HH:mm"))
        self.profile_refresh_2 = QTimeEdit()
        self.profile_refresh_2.setDisplayFormat("HH:mm")
        self.profile_refresh_2.setTime(QTime.fromString(profile_times[1], "HH:mm"))
        self.profile_window = _VisibleCheckBox(
            "Restringir a ventana de mantenimiento"
        )
        self.profile_window.setChecked(active_profile.maintenance_window_enabled)
        self.profile_window_start = QTimeEdit()
        self.profile_window_start.setDisplayFormat("HH:mm")
        self.profile_window_start.setTime(
            QTime.fromString(active_profile.maintenance_window_start, "HH:mm")
        )
        self.profile_window_end = QTimeEdit()
        self.profile_window_end.setDisplayFormat("HH:mm")
        self.profile_window_end.setTime(
            QTime.fromString(active_profile.maintenance_window_end, "HH:mm")
        )
        self.profile_parallel = QSpinBox()
        self.profile_parallel.setRange(1, 4)
        self.profile_parallel.setValue(active_profile.max_parallel_jobs)
        self.profile_parallel_recreate = QSpinBox()
        self.profile_parallel_recreate.setRange(1, 4)
        self.profile_parallel_recreate.setValue(
            active_profile.max_parallel_recreations
        )
        self.profile_parallel_stats = QSpinBox()
        self.profile_parallel_stats.setRange(1, 4)
        self.profile_parallel_stats.setValue(active_profile.max_parallel_stats)
        self.profile_parallel_light = QSpinBox()
        self.profile_parallel_light.setRange(1, 4)
        self.profile_parallel_light.setValue(
            active_profile.max_parallel_light_operations
        )
        warning = QLabel(
            "Keeper usa la identidad configurada en el DSN. Cambiar el usuario visible "
            "solo filtra el catálogo y no suplanta credenciales."
        )
        warning.setObjectName("WarningNotice")
        warning.setWordWrap(True)
        impala_form.addRow("DSN detectado", self.dsn)
        impala_form.addRow("Tabla central", source_row)
        impala_form.addRow("", self.catalog_test_status)
        impala_form.addRow("Zona temporal", self.temporary_database)
        impala_form.addRow("Timeout (segundos)", self.timeout)
        impala_form.addRow("Zona horaria", self.profile_timezone)
        impala_form.addRow("Actualización 1", self.profile_refresh_1)
        impala_form.addRow("Actualización 2", self.profile_refresh_2)
        impala_form.addRow("Umbral automático", self.profile_threshold)
        impala_form.addRow("Vigencia del catálogo", self.profile_catalog_age)
        profile_window_row = QWidget()
        profile_window_layout = QHBoxLayout(profile_window_row)
        profile_window_layout.setContentsMargins(0, 0, 0, 0)
        profile_window_layout.addWidget(self.profile_window_start)
        profile_window_layout.addWidget(QLabel("a"))
        profile_window_layout.addWidget(self.profile_window_end)
        impala_form.addRow("Ventana", profile_window_row)
        impala_form.addRow("Máximo simultáneo", self.profile_parallel)
        impala_form.addRow("Recreaciones simultáneas", self.profile_parallel_recreate)
        impala_form.addRow("Estadísticas simultáneas", self.profile_parallel_stats)
        impala_form.addRow("Operaciones livianas", self.profile_parallel_light)
        impala_form.addRow("", self.profile_enabled)
        impala_form.addRow("", self.profile_scheduler)
        impala_form.addRow("", self.profile_window)
        impala_form.addRow(warning)
        self.dsn.currentTextChanged.connect(self._invalidate_catalog_test)
        self.dsn.currentIndexChanged.connect(self._load_dsn_profile)
        self.source_table.textChanged.connect(self._invalidate_catalog_test)
        impala_scroll = QScrollArea()
        impala_scroll.setObjectName("SettingsScrollArea")
        impala_scroll.viewport().setObjectName("SettingsScrollViewport")
        impala_scroll.setWidgetResizable(True)
        impala_scroll.setFrameShape(QFrame.Shape.NoFrame)
        impala_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        impala_scroll.setWidget(impala)
        self.tabs.addTab(impala_scroll, "Impala")

        reminders = QWidget()
        reminders_layout = QVBoxLayout(reminders)
        self.reminders_enabled = _VisibleCheckBox("Activar notificaciones")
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
        self.reminder_rules.setSortingEnabled(True)
        rules_header.setSortIndicatorShown(True)
        rules_header.setSectionsClickable(True)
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
        self.tabs.addTab(reminders, "Recordatorios")
        if reminders_only:
            self.tabs.setCurrentWidget(reminders)
            self.tabs.setTabVisible(0, False)
            self.tabs.setTabVisible(1, False)
            self.tabs.tabBar().hide()

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Guardar")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancelar")
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    @property
    def settings(self) -> AppSettings:
        return self._settings

    def _render_reminders(self, *_args) -> None:
        selected_rule_id = ""
        selected = self.reminder_rules.item(self.reminder_rules.currentRow(), 0)
        if selected:
            selected_rule_id = str(
                selected.data(Qt.ItemDataRole.UserRole) or ""
            )
        sort_column = self.reminder_rules.horizontalHeader().sortIndicatorSection()
        sort_order = self.reminder_rules.horizontalHeader().sortIndicatorOrder()
        sorting_enabled = self.reminder_rules.isSortingEnabled()
        self.reminder_rules.setSortingEnabled(False)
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
                item = _SortableTableItem(value)
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, rule.rule_id)
                if column != 1:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.reminder_rules.setItem(row, column, item)
        self.reminder_rules.setSortingEnabled(sorting_enabled)
        if sorting_enabled and sort_column >= 0:
            self.reminder_rules.sortItems(sort_column, sort_order)
        if selected_rule_id:
            self._select_reminder_rule(selected_rule_id)

    def _selected_reminder_index(self) -> int:
        item = self.reminder_rules.item(self.reminder_rules.currentRow(), 0)
        rule_id = str(item.data(Qt.ItemDataRole.UserRole) or "") if item else ""
        return next(
            (
                index
                for index, rule in enumerate(self._reminder_rules)
                if rule.rule_id == rule_id
            ),
            -1,
        )

    def _select_reminder_rule(self, rule_id: str) -> None:
        for row in range(self.reminder_rules.rowCount()):
            item = self.reminder_rules.item(row, 0)
            if item and item.data(Qt.ItemDataRole.UserRole) == rule_id:
                self.reminder_rules.selectRow(row)
                return

    def _add_reminder(self) -> None:
        dialog = ReminderRuleDialog(
            parent=self,
            risk_window_start_day=self._risk_window_start_day,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._reminder_rules.append(dialog.rule())
            self._render_reminders()

    def _edit_reminder(self, *_args) -> None:
        row = self._selected_reminder_index()
        if row < 0:
            return
        dialog = ReminderRuleDialog(
            self._reminder_rules[row],
            self,
            risk_window_start_day=self._risk_window_start_day,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._reminder_rules[row] = dialog.rule()
            selected_rule_id = self._reminder_rules[row].rule_id
            self._render_reminders()
            self._select_reminder_rule(selected_rule_id)

    def _delete_reminder(self) -> None:
        row = self._selected_reminder_index()
        if row < 0:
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

    def _catalog_signature(self) -> tuple[str, str]:
        return (
            self.dsn.currentText().strip().casefold(),
            self.source_table.text().strip().casefold(),
        )

    def _load_dsn_profile(self, *_args) -> None:
        dsn = self.dsn.currentText().strip()
        profile = self._settings.profile_for_dsn(dsn)
        if profile is None:
            profile = DsnOperationalProfile(
                dsn=dsn or "perfil",
                source_table=self._settings.impala.source_table,
                temporary_database=self._settings.impala.temporary_database,
                connection_timeout_seconds=(
                    self._settings.impala.connection_timeout_seconds
                ),
                refresh_times=list(self._settings.refresh_times),
                threshold_days=self._settings.automatic_recreation.threshold_days,
                maintenance_window_enabled=(
                    self._settings.automatic_recreation.maintenance_window_enabled
                ),
                maintenance_window_start=(
                    self._settings.automatic_recreation.maintenance_window_start
                ),
                maintenance_window_end=(
                    self._settings.automatic_recreation.maintenance_window_end
                ),
                maintenance_weekdays=list(
                    self._settings.automatic_recreation.maintenance_weekdays
                ),
                max_parallel_jobs=self._settings.max_parallel_jobs,
                max_parallel_recreations=(
                    self._settings.max_parallel_recreations
                ),
                max_parallel_stats=self._settings.max_parallel_stats,
                max_parallel_light_operations=(
                    self._settings.max_parallel_light_operations
                ),
            )
        self._profile_source_dsn = dsn
        self.source_table.setText(profile.source_table)
        self.temporary_database.setText(profile.temporary_database)
        self.timeout.setValue(profile.connection_timeout_seconds)
        self.profile_enabled.setChecked(profile.enabled)
        self.profile_scheduler.setChecked(profile.scheduler_enabled)
        self.profile_timezone.setText(profile.timezone_name)
        self.profile_threshold.setValue(profile.threshold_days)
        self.profile_catalog_age.setValue(profile.catalog_max_age_days)
        times = list(profile.refresh_times[:2])
        while len(times) < 2:
            times.append(("10:00", "15:00")[len(times)])
        self.profile_refresh_1.setTime(QTime.fromString(times[0], "HH:mm"))
        self.profile_refresh_2.setTime(QTime.fromString(times[1], "HH:mm"))
        self.profile_window.setChecked(profile.maintenance_window_enabled)
        self.profile_window_start.setTime(
            QTime.fromString(profile.maintenance_window_start, "HH:mm")
        )
        self.profile_window_end.setTime(
            QTime.fromString(profile.maintenance_window_end, "HH:mm")
        )
        self.profile_parallel.setValue(profile.max_parallel_jobs)
        self.profile_parallel_recreate.setValue(profile.max_parallel_recreations)
        self.profile_parallel_stats.setValue(profile.max_parallel_stats)
        self.profile_parallel_light.setValue(
            profile.max_parallel_light_operations
        )

    def _set_catalog_notice_tone(self, tone: str) -> None:
        self.catalog_test_status.setProperty("tone", tone)
        self.catalog_test_status.style().unpolish(self.catalog_test_status)
        self.catalog_test_status.style().polish(self.catalog_test_status)
        self.catalog_test_status.update()

    def _invalidate_catalog_test(self, *_args) -> None:
        if self._catalog_test_signature == self._catalog_signature():
            return
        self._catalog_test_signature = None
        if self._catalog_test_worker is None:
            self.catalog_test_status.setText(
                "Configuración sin probar. La validación no reemplazará el snapshot local."
            )
            self._set_catalog_notice_tone("warning")

    def _test_catalog_source(self) -> None:
        if self._catalog_test_callback is None or self._catalog_test_worker is not None:
            return
        dsn = self.dsn.currentText().strip()
        source_table = self.source_table.text().strip()
        if not dsn or not source_table:
            QMessageBox.warning(
                self,
                "Probar tabla central",
                "Indique el DSN y la tabla central antes de ejecutar la prueba.",
            )
            return
        candidate = ImpalaSettings(
            enabled=True,
            dsn=dsn,
            source_table=source_table,
            temporary_database=(
                self.temporary_database.text().strip()
                or DEFAULT_TEMPORARY_DATABASE
            ),
            connection_timeout_seconds=self.timeout.value(),
        )
        signature = self._catalog_signature()
        self.test_source_button.setEnabled(False)
        self.test_source_button.setText("Probando…")
        self.catalog_test_status.setText(
            "Conectando a Impala y validando la consulta para {}…".format(
                self._catalog_owner
            )
        )
        self._set_catalog_notice_tone("info")
        worker = FunctionWorker(
            lambda: self._catalog_test_callback(candidate, self._catalog_owner)
        )
        self._catalog_test_worker = worker
        worker.signals.result.connect(
            lambda result: self._catalog_test_passed(result, signature)
        )
        worker.signals.error.connect(self._catalog_test_failed)
        worker.signals.finished.connect(self._catalog_test_finished)
        QThreadPool.globalInstance().start(worker)

    def _catalog_test_passed(
        self,
        result: Dict[str, object],
        signature: tuple[str, str],
    ) -> None:
        if self._catalog_test_abandoned:
            return
        if signature != self._catalog_signature():
            self.catalog_test_status.setText(
                "El DSN o la tabla cambiaron durante la prueba. Vuelva a validar."
            )
            self._set_catalog_notice_tone("warning")
            return
        self._catalog_test_signature = signature
        matched_rows = bool(result.get("matched_rows"))
        if matched_rows:
            message = (
                "Tabla compatible. La consulta y el filtro encontraron datos para {}."
            ).format(self._catalog_owner)
        else:
            message = (
                "Tabla compatible, pero no contiene filas para {} en la carga más reciente."
            ).format(self._catalog_owner)
        self.catalog_test_status.setText(message)
        self._set_catalog_notice_tone("success")
        if matched_rows:
            QMessageBox.information(self, "Tabla central verificada", message)
        else:
            QMessageBox.warning(self, "Tabla central compatible", message)

    def _catalog_test_failed(self, raw_error: str) -> None:
        if self._catalog_test_abandoned:
            return
        summary = technical_summary(raw_error)
        self._catalog_test_signature = None
        self.catalog_test_status.setText(
            "No se pudo validar la tabla. No se guardaron ni sincronizaron cambios."
        )
        self._set_catalog_notice_tone("error")
        QMessageBox.warning(
            self,
            "Tabla central no válida",
            "Keeper no pudo validar la fuente propuesta.\n\n{}\n\n"
            "Revise el DSN, los permisos, el nombre de tabla y el contrato de columnas.".format(
                summary
            ),
        )

    def _catalog_test_finished(self) -> None:
        if self._catalog_test_abandoned:
            self._catalog_test_worker = None
            return
        self._catalog_test_worker = None
        self.test_source_button.setText("✓  Probar tabla")
        self.test_source_button.setEnabled(self._catalog_test_callback is not None)

    def reject(self) -> None:
        self._catalog_test_abandoned = True
        super().reject()

    def _save(self) -> None:
        if self._catalog_test_worker is not None:
            QMessageBox.information(
                self,
                "Configuración",
                "Espere a que termine la prueba de la tabla central.",
            )
            return
        current_catalog_signature = self._catalog_signature()
        if (
            current_catalog_signature != self._initial_catalog_signature
            and current_catalog_signature != self._catalog_test_signature
        ):
            QMessageBox.warning(
                self,
                "Configuración sin validar",
                "Antes de guardar un DSN o una tabla central diferente, use "
                "\"✓ Probar tabla\". La configuración actual no fue modificada.",
            )
            return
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
        value.start_with_windows = self.start_with_windows.isChecked()
        value.automatic_recovery = self.automatic_recovery.isChecked()
        value.automatic_backup_cleanup = self.automatic_backup_cleanup.isChecked()
        value.backup_retention_hours = self.backup_retention.value()
        selected_dsn = self.dsn.currentText().strip()
        profile = value.profile_for_dsn(selected_dsn, create=True)
        assert profile is not None
        profile.enabled = self.profile_enabled.isChecked()
        profile.scheduler_enabled = self.profile_scheduler.isChecked()
        profile.source_table = self.source_table.text().strip()
        profile.temporary_database = self.temporary_database.text()
        profile.connection_timeout_seconds = self.timeout.value()
        profile.timezone_name = self.profile_timezone.text().strip()
        profile.refresh_times = sorted(
            [
                self.profile_refresh_1.time().toString("HH:mm"),
                self.profile_refresh_2.time().toString("HH:mm"),
            ]
        )
        profile.threshold_days = self.profile_threshold.value()
        profile.catalog_max_age_days = self.profile_catalog_age.value()
        profile.maintenance_window_enabled = self.profile_window.isChecked()
        profile.maintenance_window_start = (
            self.profile_window_start.time().toString("HH:mm")
        )
        profile.maintenance_window_end = (
            self.profile_window_end.time().toString("HH:mm")
        )
        profile.max_parallel_jobs = self.profile_parallel.value()
        profile.max_parallel_recreations = self.profile_parallel_recreate.value()
        profile.max_parallel_stats = self.profile_parallel_stats.value()
        profile.max_parallel_light_operations = self.profile_parallel_light.value()
        value.impala = profile.impala_settings()
        value.reminders.enabled = self.reminders_enabled.isChecked()
        value.reminders.rules = deepcopy(self._reminder_rules)
        if not selected_dsn:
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
        self.temporary_database.setText(value.impala.temporary_database)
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
        self.preview.setSortingEnabled(True)
        preview_header.setSortIndicatorShown(True)
        preview_header.setSectionsClickable(True)
        layout.addWidget(self.preview)
        form = QFormLayout()
        self.quality = KeeperComboBox()
        self.quality.addItem(
            "Estricto: esquema, contenido, total y registros por partición",
            "strict",
        )
        self.quality.addItem("Estándar: esquema, total y particiones", "standard")
        self.quality.addItem("Rápido: esquema y total", "rapid")
        self.copy_mode = KeeperComboBox()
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
        self.compute = _VisibleCheckBox("Calcular estadísticas al finalizar")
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
        self.strategy_note.setObjectName("DialogHint")
        self.strategy_note.setWordWrap(True)
        layout.addWidget(self.strategy_note)
        self.preview_summary = QLabel()
        self.preview_summary.setObjectName("DialogSuccessHint")
        self.preview_summary.setWordWrap(True)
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
        sort_column = self.preview.horizontalHeader().sortIndicatorSection()
        sort_order = self.preview.horizontalHeader().sortIndicatorOrder()
        sorting_enabled = self.preview.isSortingEnabled()
        self.preview.setSortingEnabled(False)
        self.preview.setRowCount(len(self._entries))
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
            sort_values = (
                entry.table_name.casefold(),
                float(entry.size_gb or 0.0),
                1 if entry.is_partitioned else 0,
                plan.casefold(),
            )
            for column, (value, sort_value) in enumerate(zip(values, sort_values)):
                item = _SortableTableItem(value, sort_value)
                if column > 0:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.preview.setItem(row, column, item)
        self.preview.setSortingEnabled(sorting_enabled)
        if sorting_enabled and sort_column >= 0:
            self.preview.sortItems(sort_column, sort_order)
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
        self.mode = KeeperComboBox()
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
        self.kind = KeeperComboBox()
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
        warning.setObjectName("DangerNotice")
        warning.setWordWrap(True)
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
