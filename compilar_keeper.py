"""Asistente corporativo para empaquetar Keeper con Nuitka.

Este archivo no instala, descarga, descifra ni ejecuta PowerShell. Solamente valida
el entorno existente, actualiza los metadatos visibles y llama a Nuitka mediante
el mismo Python 3.9.12 con el que fue iniciado.
"""

from __future__ import annotations

import argparse
import compileall
import importlib.util
import os
import platform
import re
import struct
import subprocess
import sys
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Iterable, List, Optional, Sequence


ROOT = Path(__file__).resolve().parent
SOURCE_DIR = ROOT / "src"
ENTRY_POINT = ROOT / "run_keeper.py"
BUILD_INFO = SOURCE_DIR / "keeper_app" / "build_info.py"
RESOURCE_DIR = SOURCE_DIR / "keeper_app" / "resources"
EXPECTED_PYTHON = (3, 9, 12)
DEFAULT_VERSION = "1.0.0"


class BuildError(RuntimeError):
    """Error esperado con una explicación utilizable por el usuario o por TI."""


class BuildCancelled(RuntimeError):
    """El usuario decidió no comenzar la compilación."""


@dataclass(frozen=True)
class BuildMetadata:
    version: str
    file_version: str
    production_date_iso: str
    production_date_display: str
    company: str
    mode: str


def parse_version(value: str) -> tuple[str, str]:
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


def parse_production_date(value: str) -> tuple[str, str]:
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

    company = input("3. Empresa [Empresa]: ").strip() or "Empresa"
    print("\n4. Formato de salida")
    print("   1 - Carpeta portable (recomendada para la primera prueba)")
    print("   2 - Un único Keeper.exe")
    while True:
        mode_option = input("   Selección [1]: ").strip() or "1"
        if mode_option in {"1", "2"}:
            mode = "standalone" if mode_option == "1" else "onefile"
            break
        print("   Escriba 1 o 2.\n")

    metadata = BuildMetadata(
        version=version,
        file_version=file_version,
        production_date_iso=production_iso,
        production_date_display=production_display,
        company=company,
        mode=mode,
    )
    print("\nResumen")
    print("  Versión:       {}".format(metadata.version))
    print("  Producción:    {}".format(metadata.production_date_display))
    print("  Empresa:       {}".format(metadata.company))
    print(
        "  Salida:        {}".format(
            "carpeta portable" if metadata.mode == "standalone" else "Keeper.exe"
        )
    )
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
            "No use el Python de Microsoft Store. Solicite CPython 3.9.12 x64."
        )


def missing_modules() -> List[str]:
    required = {
        "nuitka": "Nuitka",
        "PySide6": "PySide6-Essentials",
        "pyodbc": "pyodbc",
    }
    return [label for module, label in required.items() if importlib.util.find_spec(module) is None]


def validate_files() -> None:
    required = (
        ENTRY_POINT,
        BUILD_INFO,
        RESOURCE_DIR / "keeper.svg",
        SOURCE_DIR / "keeper_app" / "main.py",
        SOURCE_DIR / "keeper_engine" / "service.py",
    )
    missing = [str(path.relative_to(ROOT)) for path in required if not path.is_file()]
    if missing:
        raise BuildError("Faltan archivos de Keeper: {}".format(", ".join(missing)))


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


def generate_brand_assets(metadata: BuildMetadata, destination: Path) -> tuple[Path, Path]:
    destination.mkdir(parents=True, exist_ok=True)
    if str(SOURCE_DIR) not in sys.path:
        sys.path.insert(0, str(SOURCE_DIR))
    from PySide6.QtWidgets import QApplication
    from keeper_app.splash import render_keeper_icon, render_keeper_splash

    application = QApplication.instance() or QApplication([])
    icon_path = destination / "keeper-icon.png"
    splash_path = destination / "keeper-splash.png"
    icon_saved = render_keeper_icon(512).save(str(icon_path), "PNG")
    splash_saved = render_keeper_splash(
        version=metadata.version,
        production_date=metadata.production_date_display,
    ).save(str(splash_path), "PNG")
    if not icon_saved or not splash_saved:
        raise BuildError("Qt no pudo generar el icono o el splash de Keeper.")
    application.processEvents()
    return icon_path, splash_path


def output_directory(metadata: BuildMetadata) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_version = metadata.version.replace(".", "_")
    return ROOT / "dist" / "Keeper_{}_{}".format(safe_version, stamp)


def nuitka_command(
    metadata: BuildMetadata,
    output_dir: Path,
    icon_path: Path,
    splash_path: Path,
) -> List[str]:
    command = [
        sys.executable,
        "-m",
        "nuitka",
        "--mode={}".format(metadata.mode),
        "--msvc=latest",
        "--enable-plugin=pyside6",
        "--include-package=keeper_app",
        "--include-package=keeper_engine",
        "--include-module=pyodbc",
        "--include-data-dir={}={}".format(
            RESOURCE_DIR,
            "keeper_app/resources",
        ),
        "--windows-console-mode=disable",
        "--windows-icon-from-ico={}".format(icon_path),
        "--company-name={}".format(metadata.company),
        "--product-name=Keeper",
        "--file-version={}".format(metadata.file_version),
        "--product-version={}".format(metadata.file_version),
        "--file-description=Keeper · Impala Table Operations · Producción {}".format(
            metadata.production_date_display
        ),
        "--copyright=Uso interno corporativo",
        "--output-dir={}".format(output_dir),
        "--output-filename=Keeper.exe",
        "--report={}".format(output_dir / "nuitka-report.xml"),
        str(ENTRY_POINT),
    ]
    if metadata.mode == "onefile":
        command.insert(
            -1,
            "--onefile-windows-splash-screen-image={}".format(splash_path),
        )
    return command


def run_nuitka(command: Sequence[str], output_dir: Path) -> None:
    environment = os.environ.copy()
    current_pythonpath = environment.get("PYTHONPATH", "")
    environment["PYTHONPATH"] = str(SOURCE_DIR) + (
        os.pathsep + current_pythonpath if current_pythonpath else ""
    )
    environment["NUITKA_UPDATE_CHECK"] = "never"
    log_path = output_dir / "compilacion.log.txt"
    print("\nComando transparente que se ejecutará:\n")
    print(subprocess.list2cmdline(list(command)))
    print("\nIniciando Nuitka. Esto puede tardar varios minutos...\n")
    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            list(command),
            cwd=str(ROOT),
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        assert process.stdout is not None
        for line in process.stdout:
            print(line, end="")
            log.write(line)
        return_code = process.wait()
    if return_code:
        raise BuildError(
            "Nuitka terminó con código {}. Entregue a TI el archivo {}.".format(
                return_code, log_path
            )
        )


def find_outputs(output_dir: Path) -> List[Path]:
    return sorted(output_dir.rglob("Keeper.exe"))


def compile_keeper(metadata: BuildMetadata) -> List[Path]:
    print("\n[1/5] Validando el equipo...")
    validate_machine()
    validate_files()
    missing = missing_modules()
    if missing:
        raise BuildError(
            "Faltan dependencias aprobadas: {}. Solicite a TI ejecutar: "
            "python -m pip install -r requirements-compilacion.txt".format(
                ", ".join(missing)
            )
        )

    print("[2/5] Verificando sintaxis Python...")
    if not compileall.compile_dir(str(SOURCE_DIR), quiet=1, force=True):
        raise BuildError("Hay un error de sintaxis dentro de src.")

    print("[3/5] Actualizando versión, fecha, icono y splash...")
    write_build_info(metadata)
    destination = output_directory(metadata)
    destination.mkdir(parents=True, exist_ok=False)
    icon_path, splash_path = generate_brand_assets(
        metadata, destination / "branding"
    )

    print("[4/5] Compilando con Nuitka y MSVC...")
    command = nuitka_command(
        metadata,
        destination,
        icon_path,
        splash_path,
    )
    run_nuitka(command, destination)

    print("[5/5] Localizando el ejecutable...")
    outputs = find_outputs(destination)
    if not outputs:
        raise BuildError(
            "Nuitka finalizó, pero no se encontró Keeper.exe dentro de {}.".format(
                destination
            )
        )
    return outputs


def parse_args(arguments: Optional[Iterable[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Asistente seguro para compilar Keeper con Nuitka."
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
            missing = missing_modules()
            if missing:
                raise BuildError("Faltan: {}".format(", ".join(missing)))
            print("Equipo listo para compilar Keeper.")
            return 0
        metadata = collect_metadata()
        outputs = compile_keeper(metadata)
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
    for output in outputs:
        print("  {}".format(output))
    print("=" * 66)
    print("Pruebe primero este ejecutable con tablas desechables de Impala.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
