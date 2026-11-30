"""Reconstruye Keeper a partir de Keeper_fuentes.txt."""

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
                or any(char in part for char in '\x00\\:<>|"*?')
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
        parser.exit(1, "Error: " + str(error) + "\n")
    print("Keeper reconstruido en {}".format(destination))
    print("{} archivos extraídos.".format(len(entries)))

ARCHIVE_SHA256 = 'b563ed2574facf999edcb360fe3529280acca52bdd122c639bfb770738c566f8'


if __name__ == "__main__":
    main()
