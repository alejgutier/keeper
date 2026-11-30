import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from keeper_app.windows_startup import (
    RUN_KEY,
    VALUE_NAME,
    configure_windows_startup,
    startup_command,
)


class _FakeKey:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class WindowsStartupTests(unittest.TestCase):
    def test_packaged_command_is_quoted_and_starts_minimized(self):
        executable = Path("C:/Program Files/Keeper/Keeper.exe")
        self.assertEqual(
            startup_command(executable=executable, packaged=True),
            subprocess.list2cmdline(
                [str(executable.resolve()), "--minimized"]
            ),
        )

    def test_source_command_includes_entry_point(self):
        executable = Path("C:/Python/python.exe")
        entry = Path("C:/Keeper Source/run_keeper.py")
        self.assertEqual(
            startup_command(
                executable=executable,
                packaged=False,
                entry_point=entry,
            ),
            subprocess.list2cmdline(
                [str(executable.resolve()), str(entry.resolve()), "--minimized"]
            ),
        )

    def test_registration_uses_current_user_without_admin_rights(self):
        calls = []
        fake = SimpleNamespace(
            HKEY_CURRENT_USER="HKCU",
            KEY_SET_VALUE=2,
            REG_SZ=1,
            CreateKeyEx=lambda *args: calls.append(("create", args)) or _FakeKey(),
            SetValueEx=lambda *args: calls.append(("set", args)),
            OpenKey=lambda *args: calls.append(("open", args)) or _FakeKey(),
            DeleteValue=lambda *args: calls.append(("delete", args)),
        )
        with patch("keeper_app.windows_startup.sys.platform", "win32"):
            with patch.dict(sys.modules, {"winreg": fake}):
                with patch(
                    "keeper_app.windows_startup.startup_command",
                    return_value='"C:\\Keeper.exe" --minimized',
                ):
                    configure_windows_startup(True)
                    configure_windows_startup(False)

        self.assertEqual(calls[0][1][0:2], ("HKCU", RUN_KEY))
        self.assertEqual(calls[1][1][1], VALUE_NAME)
        self.assertEqual(calls[1][1][4], '"C:\\Keeper.exe" --minimized')
        self.assertEqual(calls[2][1][0:2], ("HKCU", RUN_KEY))
        self.assertEqual(calls[3][1][1], VALUE_NAME)

    def test_non_windows_enable_is_rejected(self):
        with patch("keeper_app.windows_startup.sys.platform", "linux"):
            with self.assertRaises(RuntimeError):
                configure_windows_startup(True)
            configure_windows_startup(False)


if __name__ == "__main__":
    unittest.main()
