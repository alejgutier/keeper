"""Asistente corporativo para empaquetar Keeper con PyInstaller.

El asistente no instala ni descarga componentes, no usa BAT o PowerShell y no
ejecuta el resultado. Valida el entorno existente, actualiza los metadatos
visibles y genera una única entrega: ``Keeper.exe``.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple


ROOT = Path(__file__).resolve().parent
SOURCE_DIR = ROOT / "src"
ENTRY_POINT = ROOT / "run_keeper.py"
BUILD_INFO = SOURCE_DIR / "keeper_app" / "build_info.py"
RESOURCE_DIR = SOURCE_DIR / "keeper_app" / "resources"
EXPECTED_PYTHON = (3, 9, 12)
DEFAULT_VERSION = "1.0.0"
DEFAULT_COMPANY = "Empresa"
MINIMUM_EXE_SIZE = 1024 * 1024


class BuildError(RuntimeError):
    """Error esperado con una explicación utilizable por el usuario."""


class BuildCancelled(RuntimeError):
    """El usuario decidió no comenzar la compilación."""


@dataclass(frozen=True)
class BuildMetadata:
    version: str
    file_version: str
    production_date_iso: str
    production_date_display: str
    company: str


def parse_version(value: str) -> Tuple[str, str]:
    candidate = value.strip()
    if not re.fullmatch(r"\d+(?:\.\d+){1,3}", candidate):
        raise BuildError(
            "La versión debe tener entre 2 y 4 números, por ejemplo 1.2.0."
        )
    parts = [int(part) for part in candidate.split(".")]
    if any(part > 65535 for part in parts):
        raise BuildError("Cada componente de versión debe estar entre 0 y 65535.")
    visible = ".".join(str(part) for part in parts)
    windows = ".".join(str(part) for part in parts + [0] * (4 - len(parts)))
    return visible, windows


def parse_production_date(value: str) -> Tuple[str, str]:
    candidate = value.strip()
    for pattern in ("%d/%m/%Y", "%Y-%m-%d"):
        try:
            parsed = datetime.strptime(candidate, pattern).date()
            return parsed.isoformat(), parsed.strftime("%d/%m/%Y")
        except ValueError:
            continue
    raise BuildError(
        "La fecha debe usar DD/MM/AAAA o AAAA-MM-DD, por ejemplo 08/09/2026."
    )


def collect_metadata(
    *,
    default_version: str = DEFAULT_VERSION,
    default_date: Optional[str] = None,
) -> BuildMetadata:
    production_default = default_date or date.today().strftime("%d/%m/%Y")
    print("\n" + "=" * 66)
    print("             COMPILADOR ASISTIDO DE KEEPER")
    print("=" * 66)
    print("Enter acepta el valor sugerido. El asistente no descarga componentes.\n")

    while True:
        requested_version = input(
            "1. Número de versión [{}]: ".format(default_version)
        ).strip() or default_version
        try:
            version, file_version = parse_version(requested_version)
            break
        except BuildError as error:
            print("   ERROR: {}\n".format(error))

    while True:
        requested_date = input(
            "2. Fecha de producción [{}]: ".format(production_default)
        ).strip() or production_default
        try:
            production_iso, production_display = parse_production_date(
                requested_date
            )
            break
        except BuildError as error:
            print("   ERROR: {}\n".format(error))

    metadata = BuildMetadata(
        version=version,
        file_version=file_version,
        production_date_iso=production_iso,
        production_date_display=production_display,
        company=DEFAULT_COMPANY,
    )
    print("\nResumen")
    print("  Versión:       {}".format(metadata.version))
    print("  Producción:    {}".format(metadata.production_date_display))
    print("  Salida:        un único Keeper.exe")
    print("  Compresor UPX: desactivado")
    print("  Autoejecución: desactivada")
    confirmation = input("\n¿Comenzar? [S/n]: ").strip().casefold()
    if confirmation not in {"", "s", "si", "sí", "y", "yes"}:
        raise BuildCancelled("Compilación cancelada.")
    return metadata


def validate_machine() -> None:
    if platform.system() != "Windows":
        raise BuildError("Keeper.exe debe compilarse desde un equipo Windows.")
    if sys.version_info[:3] != EXPECTED_PYTHON:
        raise BuildError(
            "Se requiere Python 3.9.12 exacto; se encontró {}.".format(
                platform.python_version()
            )
        )
    if struct.calcsize("P") * 8 != 64:
        raise BuildError("Python debe ser de 64 bits.")
    executable = Path(sys.executable)
    if "windowsapps" in str(executable).casefold():
        raise BuildError(
            "No use el Python de Microsoft Store. Use CPython 3.9.12 x64."
        )


def missing_modules() -> List[str]:
    required = {
        "PyInstaller": "PyInstaller",
        "PySide6": "PySide6-Essentials",
        "pyodbc": "pyodbc",
        "PIL": "Pillow",
    }
    return [
        label
        for module, label in required.items()
        if importlib.util.find_spec(module) is None
    ]


def validate_files() -> None:
    required = (
        ENTRY_POINT,
        BUILD_INFO,
        RESOURCE_DIR / "keeper.svg",
        SOURCE_DIR / "keeper_app" / "main.py",
        SOURCE_DIR / "keeper_app" / "coordination.py",
        SOURCE_DIR / "keeper_app" / "windows_startup.py",
        SOURCE_DIR / "keeper_engine" / "service.py",
    )
    missing = [str(path.relative_to(ROOT)) for path in required if not path.is_file()]
    if missing:
        raise BuildError("Faltan archivos de Keeper: {}".format(", ".join(missing)))


def validate_python_syntax() -> None:
    python_files = [Path(__file__), ENTRY_POINT]
    python_files.extend(sorted(SOURCE_DIR.rglob("*.py")))
    for path in python_files:
        try:
            source = path.read_text(encoding="utf-8")
            compile(source, str(path), "exec")
        except (OSError, SyntaxError, UnicodeError) as error:
            raise BuildError("Error de sintaxis en {}: {}".format(path, error))


def write_build_info(metadata: BuildMetadata) -> None:
    BUILD_INFO.write_text(
        "\n".join(
            (
                '"""Metadatos de la compilación actual."""',
                "",
                "APP_VERSION = {!r}".format(metadata.version),
                "FILE_VERSION = {!r}".format(metadata.file_version),
                "PRODUCTION_DATE_ISO = {!r}".format(
                    metadata.production_date_iso
                ),
                "PRODUCTION_DATE_DISPLAY = {!r}".format(
                    metadata.production_date_display
                ),
                "",
            )
        ),
        encoding="utf-8",
    )


def _version_tuple(file_version: str) -> Tuple[int, int, int, int]:
    parts = tuple(int(part) for part in file_version.split("."))
    if len(parts) != 4:
        raise BuildError("La versión de Windows debe tener cuatro componentes.")
    return parts  # type: ignore[return-value]


def write_windows_version_file(metadata: BuildMetadata, destination: Path) -> Path:
    destination.mkdir(parents=True, exist_ok=True)
    version_file = destination / "keeper-version-info.txt"
    version_tuple = _version_tuple(metadata.file_version)
    description = "Keeper - Impala Table Operations - Produccion {}".format(
        metadata.production_date_display
    )
    fields = (
        ("CompanyName", metadata.company),
        ("FileDescription", description),
        ("FileVersion", metadata.file_version),
        ("InternalName", "Keeper"),
        ("LegalCopyright", "Uso interno corporativo"),
        ("OriginalFilename", "Keeper.exe"),
        ("ProductName", "Keeper"),
        ("ProductVersion", metadata.file_version),
        ("Comments", "Produccion {}".format(metadata.production_date_display)),
    )
    string_structs = ",\n          ".join(
        "StringStruct({!r}, {!r})".format(name, value) for name, value in fields
    )
    version_file.write_text(
        """VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={version_tuple!r},
    prodvers={version_tuple!r},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable(
        '040904B0',
        [
          {string_structs}
        ]
      )
    ]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
""".format(version_tuple=version_tuple, string_structs=string_structs),
        encoding="utf-8",
    )
    return version_file


def generate_windows_icon(destination: Path) -> Path:
    destination.mkdir(parents=True, exist_ok=True)
    if str(SOURCE_DIR) not in sys.path:
        sys.path.insert(0, str(SOURCE_DIR))

    from PIL import Image
    from PySide6.QtWidgets import QApplication
    from keeper_app.splash import render_keeper_icon

    application = QApplication.instance() or QApplication([])
    png_path = destination / "keeper-icon-source.png"
    icon_path = destination / "keeper.ico"
    if not render_keeper_icon(512).save(str(png_path), "PNG"):
        raise BuildError("Qt no pudo generar el icono temporal de Keeper.")
    application.processEvents()

    icon_sizes = [
        (16, 16),
        (24, 24),
        (32, 32),
        (48, 48),
        (64, 64),
        (128, 128),
        (256, 256),
    ]
    try:
        with Image.open(str(png_path)) as image:
            image.convert("RGBA").save(
                str(icon_path), format="ICO", sizes=icon_sizes
            )
    except (OSError, ValueError) as error:
        raise BuildError("No se pudo crear keeper.ico: {}".format(error))
    if not icon_path.is_file() or icon_path.stat().st_size < 100:
        raise BuildError("El icono de Windows quedó vacío o incompleto.")
    return icon_path


def output_directory(metadata: BuildMetadata) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_version = metadata.version.replace(".", "_")
    return ROOT / "dist" / "Keeper_{}_{}".format(safe_version, stamp)


def pyinstaller_command(
    output_dir: Path,
    work_dir: Path,
    spec_dir: Path,
    icon_path: Path,
    version_file: Path,
) -> List[str]:
    return [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--onefile",
        "--windowed",
        "--noupx",
        "--name=Keeper",
        "--distpath={}".format(output_dir),
        "--workpath={}".format(work_dir),
        "--specpath={}".format(spec_dir),
        "--paths={}".format(SOURCE_DIR),
        "--icon={}".format(icon_path),
        "--version-file={}".format(version_file),
        # PyInstaller 6 usa ':' para separar origen y destino también en Windows.
        "--add-data={}:keeper_app/resources".format(RESOURCE_DIR),
        "--collect-submodules=keeper_app",
        "--collect-submodules=keeper_engine",
        "--hidden-import=pyodbc",
        "--log-level=INFO",
        str(ENTRY_POINT),
    ]


def run_pyinstaller(command: Sequence[str], log_path: Path) -> None:
    environment = os.environ.copy()
    current_pythonpath = environment.get("PYTHONPATH", "")
    environment["PYTHONPATH"] = str(SOURCE_DIR) + (
        os.pathsep + current_pythonpath if current_pythonpath else ""
    )
    log_path.parent.mkdir(parents=True, exist_ok=True)
    print("\nComando transparente que se ejecutará:\n")
    print(subprocess.list2cmdline(list(command)))
    print("\nIniciando PyInstaller. No se descargará ni abrirá nada.\n")
    with log_path.open("w", encoding="utf-8") as log:
        log.write("Comando:\n{}\n\n".format(subprocess.list2cmdline(list(command))))
        process = subprocess.Popen(
            list(command),
            cwd=str(ROOT),
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
        )
        assert process.stdout is not None
        for line in process.stdout:
            print(line, end="")
            log.write(line)
        return_code = process.wait()
    if return_code:
        raise BuildError(
            "PyInstaller terminó con código {}. Revise el registro {}.".format(
                return_code, log_path
            )
        )


def validate_executable(executable: Path) -> Tuple[int, str]:
    if not executable.is_file():
        raise BuildError("PyInstaller finalizó, pero no generó Keeper.exe.")
    size = executable.stat().st_size
    if size < MINIMUM_EXE_SIZE:
        raise BuildError(
            "Keeper.exe es demasiado pequeño ({} bytes) y no se publicará.".format(
                size
            )
        )
    with executable.open("rb") as stream:
        if stream.read(2) != b"MZ":
            raise BuildError("El resultado no contiene una cabecera ejecutable de Windows.")
        digest = hashlib.sha256()
        stream.seek(0)
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return size, digest.hexdigest()


def cleanup_staging_directory(directory: Path) -> bool:
    """Remove staging without turning a valid build into a failure.

    On Python 3.9 for Windows, ``TemporaryDirectory`` may recurse indefinitely
    through its permission-recovery callback when Defender or a corporate
    antivirus still has a PyInstaller artifact open. The published executable
    is outside this directory, so cleanup is intentionally best effort.
    """

    if not directory.exists():
        return True
    try:
        # ``ignore_errors`` avoids tempfile's recursive reset-permissions path.
        shutil.rmtree(str(directory), ignore_errors=True)
    except (OSError, RecursionError):
        return False
    return not directory.exists()


def compile_keeper(metadata: BuildMetadata) -> Tuple[Path, int, str, Path]:
    print("\n[1/6] Validando el equipo y las dependencias...")
    validate_machine()
    validate_files()
    missing = missing_modules()
    if missing:
        raise BuildError(
            "Faltan dependencias aprobadas: {}. Instálelas con Python 3.9.12 "
            "desde el repositorio autorizado usando: python -m pip install -r "
            "requirements-compilacion.txt".format(", ".join(missing))
        )

    print("[2/6] Verificando sintaxis Python sin generar archivos auxiliares...")
    validate_python_syntax()

    print("[3/6] Actualizando versión, fecha, icono y splash interno...")
    write_build_info(metadata)
    build_root = ROOT / "build"
    build_root.mkdir(parents=True, exist_ok=True)
    log_stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = build_root / "logs" / "compilacion_{}.log.txt".format(log_stamp)

    # Avoid TemporaryDirectory here. Its Python 3.9 cleanup can fail recursively
    # on Windows when security software briefly retains a generated file.
    temporary = Path(
        tempfile.mkdtemp(prefix="keeper-pyinstaller-", dir=str(build_root))
    )
    cleanup_warning = ""
    try:
        icon_path = generate_windows_icon(temporary / "branding")
        version_file = write_windows_version_file(metadata, temporary / "metadata")

        print("[4/6] Empaquetando un único Keeper.exe con PyInstaller...")
        temporary_dist = temporary / "dist"
        command = pyinstaller_command(
            temporary_dist,
            temporary / "work",
            temporary / "spec",
            icon_path,
            version_file,
        )
        run_pyinstaller(command, log_path)

        print("[5/6] Validando la cabecera, tamaño e integridad SHA-256...")
        temporary_executable = temporary_dist / "Keeper.exe"
        size, digest = validate_executable(temporary_executable)

        print("[6/6] Publicando una carpeta que contiene solamente Keeper.exe...")
        destination = output_directory(metadata)
        destination_created = False
        try:
            destination.mkdir(parents=True, exist_ok=False)
            destination_created = True
            final_executable = destination / "Keeper.exe"
            # build/ y dist/ viven en el mismo proyecto: os.replace publica el
            # ejecutable validado de forma atómica y evita una segunda copia.
            os.replace(str(temporary_executable), str(final_executable))
            final_size, final_digest = validate_executable(final_executable)
        except Exception:
            if (
                destination_created
                and destination.is_dir()
                and not any(destination.iterdir())
            ):
                destination.rmdir()
            raise
        if final_size != size or final_digest != digest:
            raise BuildError("El Keeper.exe publicado no coincide con el validado.")
    finally:
        if not cleanup_staging_directory(temporary):
            cleanup_warning = (
                "Windows no permitió limpiar la carpeta temporal {}. "
                "Keeper.exe no se afecta; puede eliminar esa carpeta manualmente "
                "cuando el antivirus termine de revisarla."
            ).format(temporary)
            print("\nADVERTENCIA: {}".format(cleanup_warning))

    with log_path.open("a", encoding="utf-8") as log:
        log.write("\nResultado validado: {}\n".format(final_executable))
        log.write("Tamaño: {} bytes\n".format(size))
        log.write("SHA-256: {}\n".format(digest))
        log.write("Autoejecución: no\n")
        if cleanup_warning:
            log.write("ADVERTENCIA: {}\n".format(cleanup_warning))

    return final_executable, size, digest, log_path


def parse_args(arguments: Optional[Iterable[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Asistente seguro para generar un Keeper.exe con PyInstaller."
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Solo valida el equipo, archivos y dependencias; no compila.",
    )
    return parser.parse_args(arguments)


def main(arguments: Optional[Iterable[str]] = None) -> int:
    args = parse_args(arguments)
    try:
        if args.check:
            validate_machine()
            validate_files()
            validate_python_syntax()
            missing = missing_modules()
            if missing:
                raise BuildError("Faltan: {}".format(", ".join(missing)))
            print("Equipo listo para generar Keeper.exe con PyInstaller.")
            return 0
        metadata = collect_metadata()
        executable, size, digest, log_path = compile_keeper(metadata)
    except BuildCancelled as error:
        print("\n{}".format(error))
        return 2
    except (BuildError, OSError, subprocess.SubprocessError) as error:
        print("\nERROR: {}".format(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nCompilación interrumpida por el usuario.", file=sys.stderr)
        return 130

    print("\n" + "=" * 66)
    print("KEEPER COMPILADO CORRECTAMENTE")
    print("  Ejecutable: {}".format(executable))
    print("  Tamaño:     {:.1f} MB".format(size / (1024 * 1024)))
    print("  SHA-256:    {}".format(digest))
    print("  Registro:   {}".format(log_path))
    print("=" * 66)
    print("La carpeta de entrega contiene únicamente Keeper.exe.")
    print("El asistente NO ejecutó Keeper.exe al terminar.")
    print("Valídelo primero con tablas desechables de Impala.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
