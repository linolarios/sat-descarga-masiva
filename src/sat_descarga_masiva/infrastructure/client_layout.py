"""Client data-root layout: the only place a client path is built (§7).

One folder per client, pre-created by the user:

    <data-root>/<cliente>/identidad/<RFC>.cer      # cryptographic identity
    <data-root>/<cliente>/identidad/<RFC>.key
    <data-root>/<cliente>/identidad/constancia_situacion_fiscal.pdf
    <data-root>/<cliente>/source/raw/...            # downloadable evidence (§6)

A client is addressed by **name** and resolved under the data root here, so name
validation and containment live in exactly one place: no caller concatenates a
path, and a name can never escape the root (``..``, a separator, an absolute
path) nor smuggle a symlinked folder from outside it. Copy is in Spanish because
it reaches the user verbatim; the codes it raises are language-neutral.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sat_descarga_masiva.application.setup import SetupError, SetupProblem

_UNSAFE_IN_NAME = ("/", "\\", "\x00")

#: The installation's one report directory, directly under the data root (§11 M4/M5 write
#: ``/output/<Cliente>_<AAAAMM>.xlsx``). It is created by the sink, never by discovery, and
#: it is named here because the code that *creates* it and the code that must never *offer*
#: it as a client need the same string.
OUTPUT_DIR_NAME = "output"


@dataclass(frozen=True)
class ClientPaths:
    """The three folders one client owns; everything below them is an adapter's concern."""

    root: Path
    identity: Path
    source: Path


def client_paths(data_root: Path, client: str) -> ClientPaths:
    """Build the layout for a client name without touching the filesystem."""
    root = data_root / _validated_name(client)
    return ClientPaths(root=root, identity=root / "identidad", source=root / "source")


def discover_clients(data_root: Path) -> tuple[str, ...]:
    """Every client folder the data root holds, sorted; ``()`` when there is none.

    Hidden entries and anything resolving outside the data root are not clients, so
    a stray file or a symlinked folder cannot become a menu entry. Neither is
    :data:`OUTPUT_DIR_NAME`: the reports directory lives at the data root by design, and a
    directory the application itself writes is not a taxpayer somebody configured.
    """
    if not data_root.is_dir():
        return ()
    resolved_root = data_root.resolve()
    names = [
        entry.name
        for entry in data_root.iterdir()
        if not entry.name.startswith(".")
        and entry.name != OUTPUT_DIR_NAME
        and entry.is_dir()
        and _stays_inside(entry, resolved_root)
    ]
    return tuple(sorted(names))


def resolve_client(data_root: Path, client: str) -> ClientPaths:
    """Resolve a named client that must already exist under the data root."""
    paths = client_paths(data_root, client)
    available = discover_clients(data_root)
    if paths.root.name not in available:
        raise SetupError(
            f"no existe el cliente {paths.root.name!r} en {data_root}",
            problem=SetupProblem.CLIENT_NOT_FOUND,
            detail=f"clientes: {', '.join(available) or 'ninguno'}",
        )
    return paths


def resolve_fiel_pair(paths: ClientPaths) -> tuple[Path, Path]:
    """The client's ``(.cer, .key)`` pair, matched **by stem**, never by guesswork.

    Two complete pairs are ambiguous and raise instead of picking one; a half pair
    names the side that is missing, so the message says what to copy where.
    """
    if not paths.identity.is_dir():
        raise SetupError(
            "el cliente no tiene carpeta de identidad",
            problem=SetupProblem.MISSING_CERTIFICATE,
            detail="faltante: identidad/",
        )
    certificates = _with_suffix(paths.identity, ".cer")
    keys = _with_suffix(paths.identity, ".key")
    cer_stems = {path.stem for path in certificates}
    key_stems = {path.stem for path in keys}

    if not cer_stems:
        raise SetupError(
            "falta el certificado de la FIEL",
            problem=SetupProblem.MISSING_CERTIFICATE,
            detail="faltante: identidad/*.cer",
        )
    if not key_stems:
        raise _orphan(sorted(cer_stems)[0])

    complete = sorted(cer_stems & key_stems)
    if len(complete) > 1:
        raise SetupError(
            "hay más de un par de credenciales FIEL",
            problem=SetupProblem.AMBIGUOUS_IDENTITY,
            detail=f"candidatos: {', '.join(complete)}",
        )
    if not complete:
        raise _orphan(sorted(cer_stems)[0])

    stem = complete[0]
    return (_by_stem(certificates, stem), _by_stem(keys, stem))


def _validated_name(client: str) -> str:
    name = client.strip()
    if not name or name in {".", ".."} or any(char in name for char in _UNSAFE_IN_NAME):
        raise SetupError(
            f"nombre de cliente inválido: {client!r}",
            problem=SetupProblem.CLIENT_NOT_FOUND,
        )
    return name


def _stays_inside(path: Path, resolved_root: Path) -> bool:
    try:
        resolved = path.resolve()
    except OSError:
        return False
    return resolved.is_relative_to(resolved_root)


def _with_suffix(folder: Path, suffix: str) -> tuple[Path, ...]:
    return tuple(sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() == suffix))


def _by_stem(files: tuple[Path, ...], stem: str) -> Path:
    return next(path for path in files if path.stem == stem)


def _orphan(stem: str) -> SetupError:
    return SetupError(
        "la llave privada no corresponde al certificado",
        problem=SetupProblem.MISSING_PRIVATE_KEY,
        detail=f"faltante: {stem}.key",
    )
