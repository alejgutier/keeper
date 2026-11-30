"""Genera el proyecto comprimido en un TXT Base64 y su reconstruidor Python."""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
from pathlib import Path
import tarfile
import textwrap


ROOT = Path(__file__).resolve().parent
PROJECT_FILES = (
    ".gitignore",
    "README.md",
    "compilar_keeper.py",
    "empaquetar_keeper.py",
    "requirements-compilacion.txt",
    "requirements-windows.txt",
    "run_keeper.py",
    "src/keeper_app/resources/keeper-brand.svg",
    "src/keeper_app/resources/keeper.ico",
)
SOURCE_DIRECTORIES = ("src/keeper_app", "src/keeper_engine", "tests")

RESTORE_SOURCE = '''"""Reconstruye Keeper a partir de Keeper_fuentes.txt."""

import argparse
import base64
import hashlib
import io
from pathlib import Path, PureWindowsPath
import shutil
import tarfile
import tempfile


def checked_entries(archive):
    entries = archive.getmembers()
    seen = set()
    for entry in entries:
        name = entry.name
        parts = name.split("/")
        if (
            not entry.isfile()
            or name.casefold() in seen
            or any(
                part in ("", ".", "..")
                or part.endswith((".", " "))
                or any(char in part for char in '\\x00\\\\:<>|"*?')
                or PureWindowsPath(part).is_reserved()
                for part in parts
            )
        ):
            raise ValueError("Ruta no válida en el paquete: " + repr(name))
        seen.add(name.casefold())
    return entries


def restore(archive, entries, destination):
    if destination.exists() or destination.is_symlink():
        raise FileExistsError("El destino ya existe: " + str(destination))
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="keeper-", dir=destination.parent) as temp:
        staging = Path(temp) / "proyecto"
        staging.mkdir()
        for entry in entries:
            path = staging.joinpath(*entry.name.split("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(entry) as source, path.open("xb") as target:
                shutil.copyfileobj(source, target)
        if destination.exists() or destination.is_symlink():
            raise FileExistsError("El destino ya existe: " + str(destination))
        staging.rename(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    script_dir = Path(__file__).resolve().parent
    parser.add_argument(
        "archivo", nargs="?", type=Path, default=script_dir / "Keeper_fuentes.txt",
        help="TXT Base64. Por defecto, Keeper_fuentes.txt junto a este .py.",
    )
    parser.add_argument("--listar", action="store_true", help="Mostrar los archivos incluidos")
    parser.add_argument(
        "--destino", type=Path, default=script_dir / "Keeper",
        help="Carpeta nueva. Por defecto, Keeper junto a este .py.",
    )
    args = parser.parse_args()
    try:
        encoded = "".join(args.archivo.expanduser().read_text(encoding="utf-8-sig").split())
        payload = base64.b64decode(encoded, validate=True)
        if hashlib.sha256(payload).hexdigest() != ARCHIVE_SHA256:
            raise ValueError("La huella del TXT no coincide con la esperada por este .py.")
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
            entries = checked_entries(archive)
            if args.listar:
                for entry in entries:
                    print(entry.name)
                return
            destination = args.destino.expanduser().absolute()
            restore(archive, entries, destination)
    except (OSError, ValueError, tarfile.TarError) as error:
        parser.exit(1, "Error: " + str(error) + "\\n")
    print("Keeper reconstruido en {}".format(destination))
    print("{} archivos extraídos.".format(len(entries)))
'''


def project_files() -> list[Path]:
    files = [ROOT / name for name in PROJECT_FILES]
    for name in SOURCE_DIRECTORIES:
        directory = ROOT / name
        if not directory.is_dir():
            raise FileNotFoundError("Falta la carpeta del proyecto: " + name)
        files.extend(
            path for path in directory.rglob("*.py")
            if not any(
                part.startswith(".") or part == "__pycache__"
                for part in path.relative_to(directory).parts
            )
        )
    for path in files:
        if path.resolve() != path or not path.is_file():
            raise ValueError("Se esperaba un archivo del proyecto: " + str(path))
    return sorted(files)


def build_archive(files: list[Path]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for path in files:
            content = path.read_bytes()
            entry = tarfile.TarInfo(path.relative_to(ROOT).as_posix())
            entry.size = len(content)
            archive.addfile(entry, io.BytesIO(content))
    return buffer.getvalue()


def build_restore_script(payload: bytes) -> str:
    digest = hashlib.sha256(payload).hexdigest()
    return (
        RESTORE_SOURCE
        + "\nARCHIVE_SHA256 = {!r}\n".format(digest)
        + '\n\nif __name__ == "__main__":\n    main()\n'
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--salida", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    try:
        files = project_files()
        payload = build_archive(files)
        restore_source = build_restore_script(payload)
        compile(restore_source, "reconstruir_keeper.py", "exec")
        output = args.salida.expanduser().absolute()
        output.mkdir(parents=True, exist_ok=True)
        text_path = output / "Keeper_fuentes.txt"
        script_path = output / "reconstruir_keeper.py"
        encoded = base64.b64encode(payload).decode("ascii")
        text_path.write_text("\n".join(textwrap.wrap(encoded, 76)) + "\n", encoding="ascii")
        script_path.write_text(restore_source, encoding="utf-8")
    except (OSError, ValueError, SyntaxError) as error:
        parser.exit(1, "Error: " + str(error) + "\n")
    print("{} archivos del proyecto".format(len(files)))
    print(text_path)
    print(script_path)


if __name__ == "__main__":
    main()
