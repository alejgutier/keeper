from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Optional


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "Keeper"
MINIMIZED_ARGUMENT = "--minimized"


def startup_command(
    *,
    executable: Optional[Path] = None,
    packaged: Optional[bool] = None,
    entry_point: Optional[Path] = None,
) -> str:
    """Return the correctly quoted per-user Windows startup command."""

    program = Path(executable or sys.executable).resolve()
    is_packaged = (
        bool(getattr(sys, "frozen", False)) if packaged is None else packaged
    )
    parts = [str(program)]
    if not is_packaged:
        source_entry = entry_point or Path(__file__).resolve().parents[2] / "run_keeper.py"
        parts.append(str(Path(source_entry).resolve()))
    parts.append(MINIMIZED_ARGUMENT)
    return subprocess.list2cmdline(parts)


def configure_windows_startup(enabled: bool) -> None:
    """Enable or disable Keeper at sign-in for the current Windows user.

    HKCU deliberately avoids administrator rights and never creates a service.
    The registered command starts Keeper hidden in its notification-area icon.
    """

    if sys.platform != "win32":
        if enabled:
            raise RuntimeError(
                "El inicio automático de Keeper solo está disponible en Windows"
            )
        return

    import winreg

    if enabled:
        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER,
            RUN_KEY,
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            winreg.SetValueEx(
                key,
                VALUE_NAME,
                0,
                winreg.REG_SZ,
                startup_command(),
            )
        return

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            RUN_KEY,
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            winreg.DeleteValue(key, VALUE_NAME)
    except FileNotFoundError:
        return
