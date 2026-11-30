from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QComboBox,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
)


BASE_STYLE = """
QWidget {
    color: #13202D;
    font-family: "Aptos", "Segoe UI";
    font-size: 13px;
}
QMainWindow, #AppRoot, #Page { background: #E9EFF1; }
/*
 * Keep transient windows independent from the Windows light/dark system
 * palette.  Without these explicit colours a corporate dark palette can
 * produce black text over a black popup or message box.
 */
QDialog, QMessageBox, QInputDialog {
    background: #F5F8F9;
    color: #13202D;
}
QDialog QLabel, QMessageBox QLabel, QInputDialog QLabel {
    background: transparent;
    color: #13202D;
}
QMessageBox QLabel#qt_msgbox_label,
QMessageBox QLabel#qt_msgboxex_icon_label {
    background: transparent;
    color: #13202D;
}
QDialogButtonBox { background: transparent; }
QStatusBar, #ExecutionFooter {
    background: #07131F;
    color: #91A4B6;
    border-top: 1px solid #173044;
    min-height: 24px;
}
#ExecutionFooter QLabel { color: #91A4B6; }
#FooterExecutionState {
    min-width: 220px;
    padding: 0 9px;
    font-size: 9px;
    font-weight: 850;
    letter-spacing: 1px;
}
#FooterExecutionState[state="idle"] { color: #50DBAA; }
#FooterExecutionState[state="running"] { color: #4DDEF4; }
#FooterExecutionState[state="paused"] { color: #FFCA67; }
#FooterExecutionState[state="waiting"] { color: #9BB0C1; }
#FooterExecutionProgress {
    background: #132638;
    border: 1px solid #284158;
    border-radius: 3px;
}
#FooterExecutionProgress::chunk { background: #31D7F4; border-radius: 2px; }

/* Navigation rail */
#Sidebar, #SidebarScroll, #SidebarViewport, #SidebarContent {
    background: #07131F;
    border: none;
}
#SideEyebrow, #SideSection {
    color: #607286;
    font-size: 9px;
    font-weight: 800;
    letter-spacing: 2px;
}
#Brand { color: #F5FAFC; font-size: 20px; font-weight: 800; }
#BrandSub { color: #77899D; font-size: 9px; font-weight: 700; }
#SideVersion { color: #5E7388; font-size: 8px; font-weight: 750; }
QPushButton[nav="true"] {
    color: #91A2B4;
    background: transparent;
    border: none;
    border-radius: 8px;
    min-height: 36px;
    padding: 0 11px;
    text-align: left;
    font-weight: 650;
}
QPushButton[nav="true"]:hover { background: #0E2031; color: #F4FBFD; }
QPushButton[nav="true"][active="true"] {
    background: #102B3D;
    color: #7BEAFF;
    border-left: 3px solid #31D7F4;
}
QPushButton[nav="true"][compactNav="true"] {
    padding: 0;
    text-align: center;
}
#SidebarToggle {
    color: #71E5F7;
    background: #0D2232;
    border: 1px solid #234156;
    border-radius: 7px;
    padding: 0;
}
#SidebarToggle:hover {
    background: #153248;
    border-color: #31D7F4;
}
#SideStatus {
    background: #0B1D2C;
    border: 1px solid #183349;
    border-radius: 10px;
}
#ModeLabel { color: #49D9A8; font-weight: 800; }
#SideDsn {
    color: #A9B8C5;
    font-family: "Cascadia Mono", "Consolas";
    font-size: 10px;
    padding-top: 3px;
}
#SideControlLabel {
    color: #71859A;
    font-size: 8px;
    font-weight: 850;
    letter-spacing: 1px;
    margin-top: 2px;
}
#SideContextCombo {
    color: #E4EEF3;
    background: #0D2232;
    border: 1px solid #234156;
    border-radius: 7px;
    min-height: 29px;
    padding: 0 8px;
    font-size: 10px;
}
QPushButton[sidePrimary="true"] {
    color: #07131F;
    background: #31D7F4;
    border: 1px solid #31D7F4;
    min-height: 30px;
    font-size: 10px;
    font-weight: 850;
}
QPushButton[sidePrimary="true"]:hover { background: #74E8F8; }
QPushButton[sidePrimary="true"]:disabled {
    color: #6E8190;
    background: #193044;
    border-color: #294256;
}

/* Page framing */
#TopEyebrow, #ControlLabel {
    color: #617280;
    font-size: 9px;
    font-weight: 800;
    letter-spacing: 1px;
}
#PageTitle { font-size: 22px; font-weight: 800; color: #0B1824; }
#PageSubtitle { color: #637381; font-size: 10px; }
#Card {
    background: #FFFFFF;
    border: 1px solid #D0DADD;
    border-radius: 10px;
}
#MetricValue {
    color: #122633;
    font-size: 22px;
    font-weight: 900;
}
#MetricLabel {
    color: #687985;
    font-size: 8px;
    font-weight: 850;
    letter-spacing: 1px;
}

/* Automation control plane */
#AutomationPolicyBanner {
    background: #F5F8F8;
    border: 1px solid #CCD8DC;
    border-left: 4px solid #80919A;
    border-radius: 10px;
}
#AutomationPolicyBanner[state="active"] {
    background: #EAF8F3;
    border-color: #8ACDB6;
    border-left-color: #178A68;
}
#AutomationPolicyBanner[state="waiting"] {
    background: #FFF8E8;
    border-color: #E7C875;
    border-left-color: #B87900;
}
#AutomationPolicyBanner[state="paused"] {
    background: #F1F4F5;
    border-color: #CBD4D8;
    border-left-color: #7B8990;
}
#AutomationPolicyBanner[state="blocked"] {
    background: #FFF0EF;
    border-color: #E9B3AF;
    border-left-color: #C43E38;
}
#AutomationPolicyState {
    color: #172C38;
    font-size: 11px;
    font-weight: 900;
    letter-spacing: 1px;
}
#AutomationPolicyDetail {
    color: #526973;
    font-size: 10px;
}
#AutomationNextWindow {
    color: #294B58;
    font-family: "Cascadia Mono", "Consolas";
    font-size: 9px;
    font-weight: 850;
    padding-left: 14px;
}
#AutomationTable {
    border: 1px solid #C8D5D9;
    border-radius: 10px;
}
#AutomationEmptyHint {
    color: #3F5B67;
    background: #EAF6F8;
    border: 1px dashed #8EC7D1;
    border-radius: 8px;
    padding: 9px 12px;
    font-size: 10px;
}

/* The operational radar is Keeper's visual signature */
#CommandDeck {
    background: #0B1927;
    border: 1px solid #173044;
    border-radius: 11px;
}
#DeckEyebrow {
    color: #71859A;
    font-size: 9px;
    font-weight: 800;
    letter-spacing: 2px;
}
#RadarValue {
    color: #FF796F;
    font-size: 25px;
    font-weight: 900;
}
#RadarCopy {
    color: #DDE7EC;
    font-size: 10px;
    font-weight: 650;
}
#SignalCell {
    background: #102333;
    border: 1px solid #1D384C;
    border-radius: 9px;
}
#SignalValue { color: #F6FBFD; font-size: 16px; font-weight: 850; }
QPushButton#SignalCell { padding: 0; min-height: 0; }
QPushButton#SignalCell:hover,
QPushButton#SignalCell:checked { background: #1B3B50; }
QPushButton#SignalCell:checked #SignalLabel { color: #BAECF5; }
#SignalLabel { color: #768A9D; font-size: 8px; font-weight: 800; }
#PolicyCell {
    background: #101F30;
    border: 1px dashed #355064;
    border-radius: 9px;
}
#PolicyValue { color: #FFCC6E; font-size: 14px; font-weight: 850; }
#PolicyCopy { color: #8193A5; font-size: 8px; }
#CompactCatalogTools { background: transparent; }
#CatalogOwnerPill {
    color: #36515E;
    background: #E8F2F4;
    border: 1px solid #C7DCE1;
    border-radius: 8px;
    min-height: 26px;
    padding: 0 10px;
    font-size: 9px;
    font-weight: 850;
    letter-spacing: 1px;
}
#CatalogMeasurementPill {
    color: #49636F;
    background: #F2F6F7;
    border: 1px solid #D1DEE2;
    border-radius: 8px;
    min-height: 26px;
    padding: 0 10px;
    font-size: 9px;
    font-weight: 850;
    letter-spacing: 0.5px;
}
#CatalogMeasurementPill[tone="ready"] {
    color: #086B63;
    background: #E2F7F0;
    border-color: #A9DDD0;
}
#CatalogMeasurementPill[tone="syncing"] {
    color: #08677A;
    background: #DDF6FA;
    border-color: #9CDCE7;
}
#CatalogMeasurementPill[tone="stale"] {
    color: #855300;
    background: #FFF2D6;
    border-color: #DBB96B;
}
#QueueIssue {
    background: #FFF6E4;
    border: 1px solid #E0CA9E;
    border-radius: 8px;
}
#QueueIssue QLabel { color: #5C471E; font-size: 11px; }
QPushButton[filterActive="true"] {
    color: #08677A;
    background: #DDF6FA;
    border-color: #69CFE0;
}

QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QTimeEdit, QDateEdit,
QDateTimeEdit, QTextEdit, QPlainTextEdit {
    background: #F9FBFB;
    color: #142330;
    border: 1px solid #C9D5DA;
    border-radius: 8px;
    min-height: 35px;
    padding: 0 10px;
    selection-background-color: #9DEBFA;
    selection-color: #07131F;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus,
QTimeEdit:focus, QDateEdit:focus, QDateTimeEdit:focus,
QTextEdit:focus, QPlainTextEdit:focus {
    border: 1px solid #19AEC9;
    background: #FFFFFF;
}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled,
QDoubleSpinBox:disabled, QTimeEdit:disabled, QDateEdit:disabled,
QDateTimeEdit:disabled, QTextEdit:disabled, QPlainTextEdit:disabled {
    background: #E7ECEE;
    color: #77858D;
    border-color: #D3DCDF;
}
QCheckBox {
    color: #20313E;
    spacing: 8px;
}
QCheckBox:disabled { color: #819099; }
QCheckBox[visibleIndicator="true"]::indicator {
    width: 18px;
    height: 18px;
}

/* Explicit popup palette: QComboBox menus are separate top-level windows. */
QComboBox QAbstractItemView {
    background-color: #FFFFFF;
    color: #142330;
    border: 1px solid #AFC1C8;
    border-radius: 6px;
    outline: 0;
    padding: 4px;
    selection-background-color: #CDEFF4;
    selection-color: #07131F;
}
QComboBox QAbstractItemView::item {
    min-height: 30px;
    padding: 4px 8px;
    background-color: #FFFFFF;
    color: #142330;
}
QComboBox QAbstractItemView::item:hover,
QComboBox QAbstractItemView::item:selected {
    background-color: #CDEFF4;
    color: #07131F;
}
QComboBox QAbstractItemView::item:disabled {
    background-color: #F1F4F5;
    color: #8A969D;
}
/* Terminal filters use a deliberate dark popup. The explicit object selector
   also survives Windows creating the popup as a separate native window. */
QAbstractItemView#TerminalLevelPopup {
    background-color: #0B1927;
    color: #E5EFF4;
    border: 1px solid #31536B;
    outline: 0;
    selection-background-color: #176078;
    selection-color: #FFFFFF;
}
QAbstractItemView#TerminalLevelPopup::item {
    min-height: 29px;
    padding: 4px 9px;
    background-color: #0B1927;
    color: #E5EFF4;
}
QAbstractItemView#TerminalLevelPopup::item:hover,
QAbstractItemView#TerminalLevelPopup::item:selected {
    background-color: #176078;
    color: #FFFFFF;
}
QComboBox::drop-down {
    background: transparent;
    border: none;
    width: 28px;
}
QCalendarWidget QWidget {
    background-color: #FFFFFF;
    color: #142330;
}
QCalendarWidget QToolButton {
    background-color: #F0F5F6;
    color: #142330;
    border: 1px solid #CAD6DB;
}
QCalendarWidget QAbstractItemView:enabled {
    background-color: #FFFFFF;
    color: #142330;
    selection-background-color: #0D8FA8;
    selection-color: #FFFFFF;
}
QCalendarWidget QSpinBox {
    background-color: #FFFFFF;
    color: #142330;
}
QMenu {
    background-color: #FFFFFF;
    color: #142330;
    border: 1px solid #AFC1C8;
    padding: 5px;
}
QMenu::item {
    background-color: transparent;
    color: #142330;
    border-radius: 5px;
    padding: 7px 26px 7px 10px;
}
QMenu::item:selected {
    background-color: #CDEFF4;
    color: #07131F;
}
QMenu::item:disabled { color: #8A969D; }
QPushButton {
    background: #F9FBFB;
    color: #20313E;
    border: 1px solid #C9D5DA;
    border-radius: 8px;
    min-height: 35px;
    padding: 0 13px;
    font-weight: 700;
}
QPushButton:hover { background: #FFFFFF; border-color: #8EA4AE; }
QMessageBox QPushButton, QInputDialog QPushButton,
QDialogButtonBox QPushButton {
    background: #F9FBFB;
    color: #20313E;
    border: 1px solid #AFC1C8;
    min-width: 82px;
}
QMessageBox QPushButton:hover, QInputDialog QPushButton:hover,
QDialogButtonBox QPushButton:hover {
    background: #E8F6F8;
    color: #0B2932;
    border-color: #19AEC9;
}
QPushButton:disabled {
    color: #9AA7AE;
    background: #E4E9EB;
    border-color: #D7DEE1;
}
QPushButton[primary="true"] {
    background: #0D8FA8;
    border-color: #0D8FA8;
    color: #FFFFFF;
}
QPushButton[primary="true"]:hover { background: #087B91; }
QPushButton[primary="true"]:disabled {
    color: #91A2A9;
    background: #D4DCDF;
    border-color: #D4DCDF;
}
QPushButton[danger="true"] {
    color: #C23E38;
    border-color: #ECB4AF;
    background: #FFF9F7;
}
QPushButton[danger="true"]:hover { background: #FFEDEA; }
QPushButton[danger="true"]:disabled {
    color: #9AA7AE;
    background: #E4E9EB;
    border-color: #D7DEE1;
}
QPushButton[subtle="true"] {
    color: #8395A5;
    background: transparent;
    border: 1px solid #30485B;
    border-radius: 6px;
    min-height: 21px;
    max-height: 21px;
    padding: 0 7px;
    font-size: 8px;
    font-weight: 800;
}
QPushButton[subtle="true"]:hover {
    color: #CDEAF0;
    background: #162B3C;
    border-color: #4E6C80;
}
QPushButton[conflict="true"] {
    color: #E5D5FF;
    background: #38245D;
    border-color: #6844A8;
}
QPushButton[conflict="true"]:hover { background: #4A3078; }
#AutomaticPolicyButton,
#PendingPill {
    background: #FFF0C9;
    color: #785300;
    border: 1px solid #E9D08A;
    border-radius: 8px;
    min-height: 26px;
    max-height: 28px;
    padding: 0 10px;
    font-weight: 700;
}
#AutomaticPolicyButton:hover,
#PendingPill:hover {
    background: #FFE7A8;
    border-color: #D8B557;
}
#AutomaticPolicyButton[policyActive="false"] {
    background: #F9FBFB;
    color: #596C77;
    border-color: #C9D5DA;
}
#AutomaticPolicyButton[policyActive="false"]:hover {
    background: #FFFFFF;
    border-color: #8EA4AE;
}
#PendingPill[hasConflicts="true"] {
    background: #F0E7FF;
    color: #5B2A86;
    border-color: #C5A7ED;
}
#PendingPill[hasConflicts="true"]:hover {
    background: #E7DAFC;
    border-color: #A981D9;
}

/* Work surface */
#TableShell {
    background: #FFFFFF;
    border: 1px solid #CAD6DB;
    border-radius: 12px;
}
#CatalogStack, #CatalogEmptyState {
    background: #FFFFFF;
    border: none;
}
#CatalogSyncState {
    background: #0B1D2C;
    border: none;
}
#CatalogSyncMark {
    color: #EAFBFF;
    background: #123F52;
    border: 1px solid #31D7F4;
    border-radius: 15px;
}
#CatalogSyncTitle {
    color: #F2FBFD;
    font-size: 19px;
    font-weight: 850;
}
#CatalogSyncContext {
    color: #71E5F7;
    font-family: "Cascadia Mono", "Consolas";
    font-size: 11px;
    font-weight: 800;
}
#CatalogSyncDetail {
    color: #A9BAC5;
    font-size: 11px;
}
#CatalogSyncProgress {
    background: #132F42;
    border: 1px solid #285069;
    border-radius: 9px;
    color: #F2FBFD;
    font-size: 10px;
    font-weight: 800;
    text-align: center;
}
#CatalogSyncProgress::chunk {
    background: #31D7F4;
    border-radius: 8px;
}
#CatalogEmptyTitle {
    color: #102433;
    font-size: 19px;
    font-weight: 850;
}
#CatalogEmptyContext {
    color: #087D94;
    font-family: "Cascadia Mono", "Consolas";
    font-size: 11px;
    font-weight: 800;
}
#CatalogEmptyDetail {
    color: #657782;
    font-size: 11px;
}
#CatalogEmptyRetry {
    color: #07131F;
    background: #31D7F4;
    border: 1px solid #19BBD7;
    border-radius: 8px;
    min-height: 32px;
    padding: 0 14px;
    font-weight: 850;
}
#CatalogEmptyRetry:hover { background: #74E8F8; }
#CatalogEmptyRetry:disabled {
    color: #7D8A90;
    background: #E3EBED;
    border-color: #CFDADD;
}
QTableWidget {
    background: #FFFFFF;
    alternate-background-color: #F8FAFA;
    border: none;
    border-radius: 12px;
    gridline-color: transparent;
    selection-background-color: #D9F4F7;
    selection-color: #0C2630;
    outline: none;
}
QTableWidget::item { padding: 5px 7px; border-bottom: 1px solid #E8EDEF; }
QTableWidget#CatalogTable::item:selected {
    color: #073642;
    background: #C8F1F6;
    border: 1px solid #14A8C0;
    font-weight: 800;
}
QHeaderView::section {
    background: #F0F4F5;
    color: #536570;
    border: none;
    border-bottom: 1px solid #D4DEE2;
    padding: 10px 8px;
    font-size: 10px;
    font-weight: 800;
}
#CommandBar {
    background: #F4F7F7;
    border-top: 1px solid #D7E0E3;
    border-bottom-left-radius: 12px;
    border-bottom-right-radius: 12px;
}
#CommandBar QPushButton[actionRole] {
    color: #FFFFFF;
    border: 1px solid transparent;
    min-height: 38px;
    padding: 0 17px;
    font-weight: 850;
}
#CommandBar QPushButton[actionRole="stats"] {
    background: #7656B5;
    border-color: #6847A8;
}
#CommandBar QPushButton[actionRole="stats"]:hover {
    background: #6544A6;
    border-color: #52348E;
}
#CommandBar QPushButton[actionRole="recreate"] {
    background: #0D8FA8;
    border-color: #087B91;
}
#CommandBar QPushButton[actionRole="recreate"]:hover {
    background: #087B91;
    border-color: #066779;
}
#CommandBar QPushButton[actionRole="purge"] {
    background: #C65378;
    border-color: #B64268;
}
#CommandBar QPushButton[actionRole="purge"]:hover {
    background: #B64268;
    border-color: #9E3458;
}
#CommandBar QPushButton[actionRole="owner"] {
    background: #A56A0A;
    border-color: #8D5907;
}
#CommandBar QPushButton[actionRole="owner"]:hover {
    background: #8D5907;
    border-color: #744805;
}
#CommandBar QPushButton[actionRole]:disabled {
    color: #87959C;
    background: #DCE3E5;
    border-color: #CDD7DA;
}
#SelectionCount {
    color: #536873;
    font-size: 10px;
    font-weight: 800;
    letter-spacing: 1px;
}
#WorkspaceSplitter::handle {
    background: transparent;
    width: 10px;
}
#MainSplitter::handle {
    background: #284354;
    height: 7px;
}
#MainSplitter::handle:hover { background: #31D7F4; }

/* Live table inspector */
#Inspector {
    background: #101C2C;
    border: 1px solid #20364A;
    border-radius: 12px;
}
#InspectorEyebrow {
    color: #647C91;
    font-size: 9px;
    font-weight: 850;
    letter-spacing: 2px;
}
#InspectorDatabase { color: #31D7F4; font-size: 10px; font-weight: 850; }
#InspectorName { color: #F3F8FA; font-size: 16px; font-weight: 800; }
#InspectorRisk { color: #8293A3; font-size: 10px; font-weight: 800; }
#InspectorFact {
    background: #162538;
    border: 1px solid #243A50;
    border-radius: 8px;
}
#InspectorFactValue { color: #F2F8FA; font-size: 14px; font-weight: 800; }
#InspectorFactLabel { color: #6F8295; font-size: 8px; font-weight: 800; }
#InspectorDivider { background: #26394A; border: none; }
#InspectorMeta { color: #A9B6C2; padding: 1px 0; }
#InspectorAction {
    color: #E1E9ED;
    background: #17283A;
    border-left: 3px solid #31D7F4;
    padding: 8px;
    line-height: 1.35;
}

#ActivityDeck, #ReminderDeck {
    background: #0E2130;
    border: 1px solid #1D3B4F;
    border-radius: 10px;
}
#HistoryFilters {
    background: #F4F7F8;
    border: 1px solid #CAD7DC;
    border-radius: 11px;
}
#HistoryDetail {
    background: #0B1927;
    border: 1px solid #1D3B4F;
    border-left: 3px solid #31D7F4;
    border-radius: 9px;
}
#HistoryDetailTitle {
    color: #63E5F8;
    font-size: 9px;
    font-weight: 850;
    letter-spacing: 1px;
}
#HistoryDetailLog {
    background: #07111C;
    color: #D9E5EB;
    border: 1px solid #1A3144;
    border-radius: 6px;
    font-family: "Cascadia Mono", "Consolas";
    font-size: 10px;
    padding: 6px;
}
#ActionableReminder {
    background: #102536;
    border: 1px solid #2B5368;
    border-left: 4px solid #FFBE55;
    border-radius: 11px;
}
#WatchSummary {
    background: #102536;
    border: 1px solid #2B5368;
    border-left: 4px solid #31D7F4;
    border-radius: 10px;
}
#WatchSummaryCount {
    color: #F4FAFC;
    font-size: 13px;
    font-weight: 850;
}
#WatchSummaryDetail {
    color: #A9BAC5;
    font-size: 11px;
}
#ActivityMark {
    color: #53DDF5;
    font-size: 10px;
    font-weight: 850;
    letter-spacing: 1px;
}
#ActivityCopy { color: #B5C3CD; }
#ActivityHint {
    color: #FFCA67;
    font-size: 9px;
    font-weight: 800;
    letter-spacing: 1px;
}
#DialogHint {
    color: #35515F;
    background: #EAF6F8;
    border-left: 3px solid #19AEC9;
    padding: 9px;
}
#ReminderRulesTable, #ReminderScheduleTable {
    border: 1px solid #C7D4D9;
    border-radius: 9px;
}
#RecoveryCount {
    color: #FFCA67;
    background: #342A17;
    border: 1px solid #5B4722;
    border-radius: 7px;
    padding: 5px 8px;
    font-size: 9px;
    font-weight: 850;
}
QPushButton[recovery="true"] {
    color: #07131F;
    background: #FFCA67;
    border: 1px solid #FFCA67;
}
QPushButton[recovery="true"]:hover { background: #FFD98A; }
QPushButton[recovery="true"]:disabled {
    color: #607386;
    background: #17283A;
    border-color: #294056;
}

QTabWidget::pane {
    border: 1px solid #C7D4D9;
    background: #FFFFFF;
    top: -1px;
}
#SettingsScrollArea,
#SettingsScrollViewport,
#SettingsImpalaPage {
    background: #F5F8F9;
    color: #13202D;
    border: none;
}
QTabBar::tab {
    background: #E8EEF0;
    color: #425563;
    border: 1px solid #C7D4D9;
    border-bottom-color: #AEBFC6;
    min-width: 108px;
    padding: 9px 18px;
    font-weight: 750;
}
QTabBar::tab:hover {
    background: #DDF5F8;
    color: #08677A;
}
QTabBar::tab:selected {
    background: #FFFFFF;
    color: #08677A;
    border-top: 3px solid #19AEC9;
    border-bottom-color: #FFFFFF;
    padding-top: 7px;
}

/* Permanent execution console */
#Terminal {
    background: #07111C;
    color: #D9E5EB;
    border: none;
    font-family: "Cascadia Mono", "Consolas";
    font-size: 12px;
    padding: 7px;
}
#TerminalHeader { background: #0B1927; }
#TerminalHeader QLineEdit, #TerminalHeader QComboBox {
    color: #DCE8ED;
    background: #102536;
    border-color: #284459;
    min-height: 27px;
}
#TerminalHeader QPushButton[terminalOption="true"] {
    color: #D8E6EC;
    background: #102536;
    border: 1px solid #36536A;
    border-radius: 7px;
    min-height: 25px;
    padding: 0 11px;
    font-size: 10px;
    font-weight: 800;
}
#TerminalHeader QPushButton[terminalOption="true"]:hover {
    color: #FFFFFF;
    background: #173348;
    border-color: #5B7A90;
}
#TerminalHeader QPushButton[terminalOption="true"]:checked {
    color: #07131F;
    background: #31D7F4;
    border-color: #71E8F9;
}
#TerminalHeader QPushButton[terminalOption="true"]:checked:hover {
    background: #71E8F9;
}
#TerminalHeader QPushButton {
    color: #B9C8D2;
    background: #102536;
    border-color: #284459;
    min-height: 25px;
    padding: 0 9px;
}
#FooterTerminalToggle {
    color: #C7D6DE;
    background: #102536;
    border: 1px solid #2A485D;
    border-radius: 6px;
    padding: 0 9px;
    font-size: 9px;
    font-weight: 800;
}
#FooterTerminalToggle:hover {
    color: #FFFFFF;
    background: #173348;
    border-color: #5B7A90;
}
#TerminalProgress {
    background: #0B1927;
    border-top: 1px solid #173044;
}
#ExecutionTimeline {
    background: #091725;
    border-top: 1px solid #132D40;
    border-bottom: 1px solid #132D40;
}
#ProgressLabel {
    color: #94A3B8;
    font-family: "Cascadia Mono", "Consolas";
    font-size: 10px;
}
#ElapsedTimeLabel {
    color: #AFC3D0;
    background: #102536;
    border: 1px solid #284459;
    border-radius: 7px;
    padding: 5px 9px;
    font-family: "Cascadia Mono", "Consolas";
    font-size: 10px;
    font-weight: 800;
}
#ElapsedTimeLabel[active="true"] {
    color: #07131F;
    background: #67E8F9;
    border-color: #67E8F9;
}
QProgressBar {
    color: #D9E5EB;
    background: #132638;
    border: 1px solid #284158;
    border-radius: 6px;
    height: 13px;
    text-align: center;
    font-size: 8px;
    font-weight: 800;
}
QProgressBar::chunk {
    background: #22B8CF;
    border-radius: 5px;
}
#TerminalTableProgress, #TerminalBatchProgress {
    color: #07131F;
    background: #E4EDF0;
    border: 2px solid #90A7B1;
    border-radius: 8px;
    min-height: 22px;
    max-height: 22px;
    text-align: center;
    font-size: 10px;
    font-weight: 900;
}
#TerminalTableProgress::chunk {
    background: #57DCC4;
    border-radius: 5px;
}
#TerminalBatchProgress::chunk {
    background: #75D7F3;
    border-radius: 5px;
}
#TerminalTitle { color: #DBE7EC; font-size: 10px; font-weight: 800; letter-spacing: 1px; }
#TerminalLive {
    color: #ECFFF9;
    background: #0B5B4D;
    border: 1px solid #32C99A;
    border-radius: 7px;
    padding: 4px 9px;
    font-size: 10px;
    font-weight: 800;
}
QScrollBar:vertical {
    background: transparent;
    width: 10px;
    margin: 2px;
}
QScrollBar::handle:vertical {
    background: #A9B7BD;
    min-height: 28px;
    border-radius: 4px;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QToolTip { background: #07131F; color: white; border: none; padding: 6px; }
"""


# Keeper uses its original single visual language: a light operational surface
# with dark navigation, inspector and execution terminal.
APP_STYLE = BASE_STYLE


class _ComboPopupDelegate(QStyledItemDelegate):
    """Paint every popup row explicitly instead of trusting the OS palette."""

    def __init__(
        self,
        parent,
        background: QColor,
        foreground: QColor,
        highlight: QColor,
        highlighted_text: QColor,
    ) -> None:
        super().__init__(parent)
        self._background = background
        self._foreground = foreground
        self._highlight = highlight
        self._highlighted_text = highlighted_text

    def paint(self, painter, option, index) -> None:
        current = QStyleOptionViewItem(option)
        active = bool(
            current.state
            & (QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver)
        )
        painter.save()
        painter.fillRect(
            current.rect, self._highlight if active else self._background
        )
        painter.setPen(self._highlighted_text if active else self._foreground)
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        text_rect = current.rect.adjusted(9, 0, -9, 0)
        text = current.fontMetrics.elidedText(
            text, Qt.TextElideMode.ElideRight, max(1, text_rect.width())
        )
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            text,
        )
        painter.restore()

    def sizeHint(self, option, index):
        hint = super().sizeHint(option, index)
        hint.setHeight(max(32, hint.height()))
        return hint


class KeeperComboBox(QComboBox):
    """Combo whose popup remains readable under managed Windows palettes."""

    def __init__(self, *args, dark_popup: bool = False, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._dark_popup = bool(dark_popup)
        self._apply_popup_contrast()

    def _apply_popup_contrast(self) -> None:
        if self._dark_popup:
            background = QColor("#0B1927")
            foreground = QColor("#EAF3F7")
            highlight = QColor("#176078")
            highlighted_text = QColor("#FFFFFF")
            border = "#31536B"
        else:
            background = QColor("#FFFFFF")
            foreground = QColor("#10232F")
            highlight = QColor("#BDEBF2")
            highlighted_text = QColor("#07131F")
            border = "#8FA9B3"

        popup = self.view()
        palette = popup.palette()
        for role in (
            QPalette.ColorRole.Base,
            QPalette.ColorRole.AlternateBase,
            QPalette.ColorRole.Window,
            QPalette.ColorRole.Button,
        ):
            palette.setColor(role, background)
        for role in (
            QPalette.ColorRole.Text,
            QPalette.ColorRole.WindowText,
            QPalette.ColorRole.ButtonText,
        ):
            palette.setColor(role, foreground)
        palette.setColor(QPalette.ColorRole.Highlight, highlight)
        palette.setColor(QPalette.ColorRole.HighlightedText, highlighted_text)
        popup.setPalette(palette)
        popup.viewport().setPalette(palette)
        popup.setAutoFillBackground(True)
        popup.viewport().setAutoFillBackground(True)
        popup.setStyleSheet(
            "QAbstractItemView {{ background-color:{background}; color:{foreground}; "
            "border:1px solid {border}; outline:0; padding:4px; }}"
            "QAbstractItemView::item {{ min-height:30px; padding:5px 9px; "
            "background-color:{background}; color:{foreground}; }}"
            "QAbstractItemView::item:hover, QAbstractItemView::item:selected {{ "
            "background-color:{highlight}; color:{highlighted}; }}".format(
                background=background.name(),
                foreground=foreground.name(),
                border=border,
                highlight=highlight.name(),
                highlighted=highlighted_text.name(),
            )
        )
        # A delegate is the final authority for every row.  This avoids the
        # Windows bug where normal rows are invisible until the first hover.
        if not getattr(self, "_popup_delegate", None):
            self._popup_delegate = _ComboPopupDelegate(
                popup, background, foreground, highlight, highlighted_text
            )
        popup.setItemDelegate(self._popup_delegate)

    def showPopup(self) -> None:
        self._apply_popup_contrast()
        super().showPopup()
