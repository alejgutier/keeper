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


def main() -> int:
    QCoreApplication.setOrganizationName("Keeper")
    QCoreApplication.setApplicationName("Keeper")
    app = QApplication(sys.argv)
    # Fusion plus an application-wide stylesheet keeps combo popups and
    # QMessageBox/QInputDialog windows readable regardless of the Windows
    # light/dark palette.  This must happen before any startup message box.
    app.setStyle("Fusion")
    app.setStyleSheet(APP_STYLE)
    app.setApplicationDisplayName("Keeper")
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(QIcon(str(Path(__file__).parent / "resources" / "keeper.svg")))
    startup_clock = QElapsedTimer()
    startup_clock.start()
    splash = create_splash()
    splash.show()
    app.processEvents()

    instance_lock = QLockFile(str(app_data_dir() / "keeper.lock"))
    if not instance_lock.tryLock(100):
        splash.close()
        QMessageBox.information(
            None,
            "Keeper ya está abierto",
            "Ya existe una instancia de Keeper ejecutándose, posiblemente en la bandeja.",
        )
        return 2
    try:
        runtime = KeeperRuntime()
        window = MainWindow(runtime)
    except Exception as error:
        splash.close()
        QMessageBox.critical(None, "Keeper no pudo iniciar", str(error))
        return 1
    window.showMaximized()

    def finish_splash() -> None:
        splash.finish(window)
        window.raise_()
        window.activateWindow()

    minimum_splash_ms = 1100
    remaining = max(0, minimum_splash_ms - startup_clock.elapsed())
    QTimer.singleShot(remaining, finish_splash)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
