from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QElapsedTimer, QLockFile, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from .config import app_data_dir
from .main_window import MainWindow
from .runtime import KeeperRuntime
from .splash import create_splash
from .theme import APP_STYLE
from .windows_startup import configure_windows_startup


WINDOW_TITLE = "Keeper · Gobierno de tablas Impala"


def _configure_windows_identity() -> None:
    """Give the unpackaged and packaged process a stable Windows identity."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "Keeper.GobiernoDeTablas.1.0"
        )
    except (AttributeError, OSError):
        # Older or restricted Windows sessions can reject this optional hint.
        pass


def _set_native_window_title(window: MainWindow) -> None:
    """Keep the exact product title on Windows without a duplicated suffix."""
    window.setWindowTitle(WINDOW_TITLE)
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes

        set_window_text = ctypes.windll.user32.SetWindowTextW
        set_window_text.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
        set_window_text.restype = wintypes.BOOL
        set_window_text(wintypes.HWND(int(window.winId())), WINDOW_TITLE)
    except (AttributeError, OSError, TypeError, ValueError):
        # Qt's title remains valid if the native Windows hint is unavailable.
        pass


def main() -> int:
    start_minimized = "--minimized" in sys.argv[1:]
    if start_minimized:
        sys.argv = [value for value in sys.argv if value != "--minimized"]
    _configure_windows_identity()
    QCoreApplication.setOrganizationName("Keeper")
    QCoreApplication.setApplicationName("Keeper")
    app = QApplication(sys.argv)
    # Matching the native window caption prevents Qt/Windows from composing
    # "<window title> - Keeper" while retaining Keeper as the process identity.
    app.setApplicationDisplayName(WINDOW_TITLE)
    # Fusion plus an application-wide stylesheet keeps combo popups and
    # QMessageBox/QInputDialog windows readable regardless of the Windows
    # light/dark palette.  This must happen before any startup message box.
    app.setStyle("Fusion")
    app.setStyleSheet(APP_STYLE)
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(QIcon(str(Path(__file__).parent / "resources" / "keeper.svg")))
    startup_clock = QElapsedTimer()
    startup_clock.start()
    splash = None
    if not start_minimized:
        splash = create_splash()
        splash.show()
        app.processEvents()

    instance_lock = QLockFile(str(app_data_dir() / "keeper.lock"))
    if not instance_lock.tryLock(100):
        if splash is not None:
            splash.close()
        if not start_minimized:
            QMessageBox.information(
                None,
                "Keeper ya está abierto",
                "Ya existe una instancia de Keeper ejecutándose, posiblemente en la bandeja.",
            )
        return 0 if start_minimized else 2
    startup_warning = ""
    try:
        runtime = KeeperRuntime()
        if runtime.settings.start_with_windows:
            try:
                # Refresh the command in case Keeper.exe was upgraded or moved.
                configure_windows_startup(True)
            except (OSError, RuntimeError) as error:
                startup_warning = str(error)
        window = MainWindow(runtime)
    except Exception as error:
        if splash is not None:
            splash.close()
        QMessageBox.critical(None, "Keeper no pudo iniciar", str(error))
        return 1
    if startup_warning:
        window._append_terminal(
            "WARNING",
            "Inicio con Windows",
            "No se pudo renovar el registro de inicio automático: {}".format(
                startup_warning
            ),
        )
    hidden_in_tray = start_minimized and window.tray.isVisible()
    if hidden_in_tray:
        window.hide()
    else:
        window.showMaximized()
    _set_native_window_title(window)

    def finish_splash() -> None:
        assert splash is not None
        splash.finish(window)
        _set_native_window_title(window)
        window.raise_()
        window.activateWindow()

    if splash is not None:
        minimum_splash_ms = 1100
        remaining = max(0, minimum_splash_ms - startup_clock.elapsed())
        QTimer.singleShot(remaining, finish_splash)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
