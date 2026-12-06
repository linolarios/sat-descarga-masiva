"""The on-disk record of an unfinished credential installation (§7, §7a).

A FIEL installation touches three places — two files in ``identidad/`` and one password in the
OS keyring — and no filesystem or keyring offers a transaction across them. So the one window
that cannot be closed by ordering (the process dying between the swap and the vault write) is
closed *afterwards*, by a journal: before anything is written, the intention is recorded here,
and startup recovery reads it to decide how to finish what was started.

What is written is **names and a phase, never material**:

    {"version": 1, "client_rfc": "AAA010101AAA", "token": "<32 hex>",
     "phase": "staged" | "committed",
     "targets": ["AAA010101AAA.cer", "AAA010101AAA.key"],
     "removed": ["vieja.cer", "vieja.key"]}

No password, no certificate bytes, no key bytes, no hash of either: a copy of this file tells
an attacker nothing they could not learn from ``ls``. The token is what makes the temporary and
backup names derivable, so recovery finds every file the transaction created *without* the
journal having to list them — which is what lets the journal be written before them.

The file is dot-prefixed and lives in ``identidad/``, beside what it describes, and it carries a
``.json`` suffix — so it is neither a ``.cer`` nor a ``.key``, and ``resolve_fiel_pair`` can
never mistake it (or the files it names) for the installed pair.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from uuid import uuid4

from sat_descarga_masiva.application.setup import SetupError, SetupProblem

__all__ = [
    "BACKUP_MARK",
    "COMMITTED",
    "JOURNAL_NAME",
    "STAGED",
    "STAGING_MARK",
    "JournalEntry",
    "Phase",
    "backup_name",
    "clear",
    "is_transaction_file",
    "new_token",
    "entry_of",
    "read",
    "staging_name",
    "write",
]

#: The journal's own name, inside ``identidad/``.
JOURNAL_NAME = ".instalacion.json"

#: How a half-written file is named while it is staged, and how a displaced one is kept. Both
#: markers sit *inside* the name, so such a file's suffix is the marker itself — never ``.cer``
#: or ``.key``, which is what keeps them out of ``resolve_fiel_pair``.
STAGING_MARK = ".installing-"
BACKUP_MARK = ".replacing-"

#: The journal's two phases: the files are being prepared, or the swap already happened.
STAGED = "staged"
COMMITTED = "committed"

#: Bumped when the record's shape changes. A record this build cannot read is refused rather
#: than guessed at, because guessing would mean restoring the wrong files.
VERSION = 1


class Phase(StrEnum):
    """How far the interrupted transaction got."""

    STAGED = STAGED
    COMMITTED = COMMITTED


@dataclass(frozen=True)
class JournalEntry:
    """One unfinished installation, as far as the disk can say.

    ``targets`` are the two normalized names the installation writes; ``existed`` are the ones
    of those that were already on disk (and were therefore copied aside before the swap);
    ``removed`` are the files of a superseded pair the swap deletes. ``replaced`` is what
    recovery asks before it decides how to settle: a transaction that displaced something can be
    *restored*, one that displaced nothing can only be *removed*.
    """

    client_rfc: str
    token: str
    phase: Phase
    targets: tuple[str, ...]
    existed: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()

    @property
    def replaced(self) -> bool:
        """Whether this transaction displaced a pair — i.e. whether there is one to put back."""
        return bool(self.existed) or bool(self.removed)


def staging_name(name: str, token: str) -> str:
    """The temporary name a staged file is written under."""
    return f"{name}{STAGING_MARK}{token}"


def backup_name(name: str, token: str) -> str:
    """The name a displaced file is kept under until the transaction is settled."""
    return f"{name}{BACKUP_MARK}{token}"


def is_transaction_file(path: Path) -> bool:
    """Whether ``path`` is a staged file, a backup, or the journal — never part of the pair."""
    return path.name == JOURNAL_NAME or STAGING_MARK in path.name or BACKUP_MARK in path.name


def new_token() -> str:
    """A per-transaction token, so two installations cannot collide or inherit each other."""
    return uuid4().hex


def write(folder: Path, entry: JournalEntry) -> None:
    """Record the intention, atomically, before anything it describes is touched.

    Written to a temporary name and ``os.replace``d into place, so a crash during this write
    leaves either the previous record or none — never half a JSON document that recovery would
    have to guess at.
    """
    payload = {
        "version": VERSION,
        "client_rfc": entry.client_rfc,
        "token": entry.token,
        "phase": entry.phase.value,
        "targets": list(entry.targets),
        "existed": list(entry.existed),
        "removed": list(entry.removed),
    }
    temp = folder / f"{JOURNAL_NAME}{STAGING_MARK}{entry.token}"
    try:
        temp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        os.replace(temp, folder / JOURNAL_NAME)
    except OSError as error:
        temp.unlink(missing_ok=True)
        raise SetupError(
            "no se pudo registrar la instalación en curso",
            problem=SetupProblem.CREDENTIALS_NOT_INSTALLED,
            detail="diario: no se pudo escribir",
        ) from error


def read(folder: Path, *, client_rfc: str) -> JournalEntry | None:
    """The record, ``None`` when there is none, or a refusal when it cannot be trusted.

    Everything here is a *check before any filesystem operation*: the record is the only thing
    that tells recovery which files to delete or restore, so a record that does not describe
    exactly this taxpayer's two normalized files is refused rather than acted upon. A refusal is
    not "absent" — absent means "nothing was interrupted", and settling that as if it were true
    is how the wrong files get restored — and it touches nothing on disk.

    The rules, in the order they are asked (cheapest and most fundamental first):

    - the record names **this** taxpayer (a journal from another folder is not this one's);
    - the ``version`` is one this build writes, and the ``phase`` is one it recognises;
    - the ``targets`` are exactly ``<RFC>.cer`` and ``<RFC>.key``, in that order — not "a pair
      of names that happens to end in .cer", which is what a traversal or an absolute path would
      smuggle in;
    - the ``token`` is 32 lowercase hex characters, because every temporary and backup name is
      *derived* from it and a token with a separator would move those names out of the folder;
    - ``existed`` is a subset of the targets (nothing was displaced from elsewhere);
    - every ``removed`` name is a plain filename of a ``.cer``/``.key`` pair — no directory, no
      traversal, no dot-file, and never one of the targets or another transaction's file.

    A payload can satisfy ``json.loads`` and still fail every one of these; the checks are on
    the *content*, not on its syntax.
    """
    path = folder / JOURNAL_NAME
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise _unreadable("diario ilegible") from error
    return entry_of(payload, client_rfc=client_rfc)


def entry_of(payload: object, *, client_rfc: str) -> JournalEntry:
    """Validate a decoded record and turn it into an entry, or refuse it."""
    if not isinstance(payload, dict):
        raise _unreadable("diario sin forma de objeto")
    if payload.get("version") != VERSION:
        raise _unreadable("versión del diario desconocida")
    try:
        phase = Phase(payload["phase"])
    except (KeyError, ValueError) as error:
        raise _unreadable("fase del diario desconocida") from error
    declared = payload.get("client_rfc")
    if not isinstance(declared, str) or declared != client_rfc:
        raise _unreadable("el diario es de otro contribuyente")
    token = _token(payload.get("token"))
    targets = _targets(payload.get("targets"), client_rfc=client_rfc)
    existed = _existed(payload.get("existed", ()), targets=targets)
    removed = _removed(payload.get("removed", ()), targets=targets, token=token)
    return JournalEntry(
        client_rfc=client_rfc,
        token=token,
        phase=phase,
        targets=targets,
        existed=existed,
        removed=removed,
    )


def clear(folder: Path) -> None:
    """Forget the transaction. Idempotent, and the last step of every settlement."""
    (folder / JOURNAL_NAME).unlink(missing_ok=True)


# --- what a record has to say to be acted upon -------------------------------

#: The token's exact shape: 32 lowercase hex characters, nothing else. It is *derived from* into
#: every temporary and backup name, so anything a separator could hide is refused here.
_TOKEN = re.compile(r"^[0-9a-f]{32}$")

#: The only suffixes an identity pair may carry (§7).
_PAIR_SUFFIXES = (".cer", ".key")


def _token(value: object) -> str:
    if not isinstance(value, str) or not _TOKEN.match(value):
        raise _unreadable("token del diario inválido")
    return value


def _targets(value: object, *, client_rfc: str) -> tuple[str, str]:
    """Exactly this taxpayer's normalized pair, in this order — never "whatever was listed"."""
    expected = (f"{client_rfc}.cer", f"{client_rfc}.key")
    if not isinstance(value, (list, tuple)) or tuple(value) != expected:
        raise _unreadable("el diario no nombra el par de este contribuyente")
    return expected


def _existed(value: object, *, targets: tuple[str, ...]) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        raise _unreadable("diario: archivos previos ilegibles")
    names = tuple(_pair_name(name) for name in value)
    if any(name not in targets for name in names) or len(set(names)) != len(names):
        raise _unreadable("diario: archivos previos fuera del par")
    return names


def _removed(value: object, *, targets: tuple[str, ...], token: str) -> tuple[str, ...]:
    """The superseded pair's filenames: plain ``.cer``/``.key`` names, never the targets."""
    if not isinstance(value, (list, tuple)):
        raise _unreadable("diario: archivos reemplazados ilegibles")
    names = tuple(_pair_name(name) for name in value)
    if len(set(names)) != len(names):
        raise _unreadable("diario: archivos reemplazados repetidos")
    for name in names:
        if name in targets:
            raise _unreadable("diario: el reemplazo nombra el archivo nuevo")
        if is_transaction_file(Path(name)) or _token_of(name) == token:
            raise _unreadable("diario: el reemplazo nombra un archivo de la transacción")
    return names


def _pair_name(value: object) -> str:
    """One filename of an identity pair: no directory, no traversal, no dot-file, real suffix.

    This is the check that makes every later filesystem operation a *rename inside* ``identidad/``:
    a name that survives it cannot address anything else on the machine.
    """
    if not isinstance(value, str) or not value.strip():
        raise _unreadable("diario: nombre de archivo vacío")
    if value != value.strip() or value != Path(value).name:
        raise _unreadable("diario: el nombre no es un nombre de archivo")
    if value in {".", ".."} or value.startswith("."):
        raise _unreadable("diario: nombre de archivo oculto")
    if any(char in value for char in ("/", "\\", "\x00")):
        raise _unreadable("diario: separador en el nombre de archivo")
    if Path(value).is_absolute() or len(Path(value).parts) != 1:
        raise _unreadable("diario: ruta en lugar de nombre de archivo")
    if Path(value).suffix.lower() not in _PAIR_SUFFIXES:
        raise _unreadable("diario: extensión inesperada")
    if Path(value).stem in {"", JOURNAL_NAME}:
        raise _unreadable("diario: nombre sin par")
    return value


def _token_of(name: str) -> str:
    """The token a transaction filename carries, or ``""`` when it carries none."""
    for mark in (STAGING_MARK, BACKUP_MARK):
        if mark in name:
            return name.rsplit(mark, 1)[1]
    return ""


def _unreadable(detail: str) -> SetupError:
    """A record that cannot be settled is a refusal, not a shrug (§7a)."""
    return SetupError(
        "la instalación anterior no se puede continuar",
        problem=SetupProblem.CREDENTIALS_RECOVERY_UNAVAILABLE,
        detail=detail,
    )
