"""Filesystem adapter for installing a FIEL pair, and the §7 preflight that guards it (§7, §7a).

Two capabilities, both infrastructure-only for the same reason: they touch what the
application must not — ``cryptography``, and a client's ``identidad/`` folder.

:func:`validate_pair` is §7's preflight in one call, and it deliberately reuses the same
pieces a *run* uses (``read_certificate``, ``ensure_in_force``, ``CryptographyFielLoader``) so
accepting a credential and using one cannot disagree about what "valid" means. The order is
the one that spares a person a useless prompt: the certificate's RFC and window are checked
**before** anything tries the password.

:class:`FilesystemCredentialStore` is the folder. Its contract is *staging* — the caller
decides when the swap becomes visible — and its one hard rule is that a failure while swapping
puts back exactly what was there, including "nothing was there". That is why it copies the
existing files aside instead of trusting ``os.replace`` to be the last thing that can fail: on
a full disk the second rename is the one that fails, and by then the first file has already
been overwritten.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from sat_descarga_masiva.application.ports.credentials import (
    CredentialStaging,
    InstalledPair,
)
from sat_descarga_masiva.application.setup import SetupError, SetupProblem
from sat_descarga_masiva.domain.model.value_objects import Rfc
from sat_descarga_masiva.infrastructure.client_layout import client_paths, resolve_fiel_pair
from sat_descarga_masiva.infrastructure.credentials import journal
from sat_descarga_masiva.infrastructure.credentials.client_fiel import (
    as_utc,
    ensure_in_force,
    matched_rfc,
)
from sat_descarga_masiva.infrastructure.credentials.fiel import (
    CryptographyFielLoader,
    read_certificate,
)

__all__ = ["FilesystemCredentialStore", "validate_pair"]


def validate_pair(
    *,
    client_rfc: Rfc,
    certificate: bytes,
    private_key: bytes,
    password: str,
    now: datetime,
) -> None:
    """§7's preflight: readable, theirs, in force, and opened by exactly this password.

    Raises ``SetupError`` with the one problem that failed. The password is used and never
    stored, echoed or included in a ``detail``: ``detail`` is presentation-safe data, and a
    secret is not data.
    """
    facts = read_certificate(certificate)
    rfc = matched_rfc(client_rfc.value, facts)
    ensure_in_force(facts, rfc, now=as_utc(now))
    try:
        CryptographyFielLoader().load(certificate, private_key, password)
    except (ValueError, TypeError) as error:
        # `cryptography` cannot reliably tell "wrong password" from "not a key"; both mean
        # "this key did not open", and neither means the file is missing.
        raise SetupError(
            "la contraseña no abre la llave privada",
            problem=SetupProblem.INVALID_PASSWORD,
            detail=f"RFC: {rfc.value}",
        ) from error


class FilesystemCredentialStore:
    """Implements application.ports.credentials.CredentialStore over ``client_layout``."""

    def installed(self, data_root: Path, client_rfc: Rfc) -> InstalledPair | None:
        """The pair already in ``identidad/``, read as the run will read it (§7).

        Resolved through ``resolve_fiel_pair`` rather than by guessing ``<RFC>.cer``: a pair
        installed by hand under another name is still *the* pair a run would use, and calling
        it absent would let an install silently create a second one. Two complete pairs are
        ambiguous, and ambiguity is refused here instead of being papered over.
        """
        paths = client_paths(data_root, client_rfc.value)
        try:
            cer_path, key_path = resolve_fiel_pair(paths)
        except SetupError as error:
            if error.problem is SetupProblem.AMBIGUOUS_IDENTITY:
                raise
            return None
        return InstalledPair(
            certificate=_read(cer_path, problem=SetupProblem.CERTIFICATE_UNREADABLE),
            private_key=_read(key_path, problem=SetupProblem.PRIVATE_KEY_UNREADABLE),
        )

    def read_certificate(self, path: Path) -> bytes:
        """The ``.cer`` a person picked. A *missing* file is not an unreadable one."""
        if not path.is_file():
            raise SetupError(
                "no se encontró el certificado elegido",
                problem=SetupProblem.MISSING_CERTIFICATE,
                detail=f"archivo: {path.name or '(sin nombre)'}",
            )
        return _read(path, problem=SetupProblem.CERTIFICATE_UNREADABLE)

    def read_private_key(self, path: Path) -> bytes:
        """The ``.key`` a person picked, with the same missing-vs-unreadable distinction."""
        if not path.is_file():
            raise SetupError(
                "no se encontró la llave privada elegida",
                problem=SetupProblem.MISSING_PRIVATE_KEY,
                detail=f"archivo: {path.name or '(sin nombre)'}",
            )
        return _read(path, problem=SetupProblem.PRIVATE_KEY_UNREADABLE)

    def stage(
        self, data_root: Path, client_rfc: Rfc, *, certificate: bytes, private_key: bytes
    ) -> CredentialStaging:
        """Record the intention, write the temps, and hand back a settleable handle.

        The journal is written **before** the temporary files, so a crash between the two leaves
        a record naming temps that do not exist yet (recovery deletes what it finds) instead of
        key material no record mentions.
        """
        identity = client_paths(data_root, client_rfc.value).identity
        token = journal.new_token()
        targets = (identity / f"{client_rfc.value}.cer", identity / f"{client_rfc.value}.key")
        removed = _other_pair_files(identity, targets)
        entry = journal.JournalEntry(
            client_rfc=client_rfc.value,
            token=token,
            phase=journal.Phase.STAGED,
            targets=tuple(path.name for path in targets),
            existed=tuple(path.name for path in targets if path.is_file()),
            removed=tuple(path.name for path in removed),
        )
        try:
            identity.mkdir(parents=True, exist_ok=True)
            journal.write(identity, entry)
            for target, payload in zip(targets, (certificate, private_key), strict=True):
                (identity / journal.staging_name(target.name, token)).write_bytes(payload)
        except OSError as error:
            _forget(identity)
            raise _not_installed(error, detail=f"carpeta: {identity.name or '/'}") from error
        except SetupError:
            raise
        return _Staging(
            identity=identity, targets=targets, removed=removed, token=token, entry=entry
        )

    def resume(self, data_root: Path, client_rfc: Rfc) -> CredentialStaging | None:
        """A handle to the transaction the journal records, or ``None`` when there is none."""
        identity = client_paths(data_root, client_rfc.value).identity
        if not identity.is_dir():
            return None
        entry = journal.read(identity, client_rfc=client_rfc.value)
        if entry is None:
            return None
        return _Staging(
            identity=identity,
            targets=tuple(identity / name for name in entry.targets),
            removed=tuple(identity / name for name in entry.removed),
            token=entry.token,
            entry=entry,
        )


class _Staging:
    """A prepared or resumed swap, settleable from the journal at any point (§7a).

    It is the same object whether the transaction is in this process's memory or was left behind
    by a killed one: the journal is the only state, so recovery and installation settle through
    the same two verbs.
    """

    def __init__(
        self,
        *,
        identity: Path,
        targets: Sequence[Path],
        removed: Sequence[Path],
        token: str,
        entry: journal.JournalEntry,
    ) -> None:
        self._identity = identity
        self._targets = tuple(targets)
        self._removed = tuple(removed)
        self._token = token
        self._entry = entry
        self._committed = entry.phase is journal.Phase.COMMITTED
        self._settled = False

    @property
    def committed(self) -> bool:
        return self._committed

    @property
    def replaced(self) -> bool:
        return self._entry.replaced

    def commit(self) -> None:
        """Make the staged pair the installed one, **keeping what it replaced**.

        The backups stay on disk until :meth:`finalize`, which is what makes the vault write
        that follows recoverable: the caller can still put the previous pair back if the OS
        store refuses, so the files and the password cannot end up describing different
        installations.
        """
        if self._committed:  # a resumed transaction that already swapped
            return
        try:
            self._save_current()
            self._record(journal.Phase.COMMITTED)
            for target in self._targets:
                os.replace(self._temp(target), target)
            for path in self._removed:
                path.unlink(missing_ok=True)
        except OSError as error:
            self._restore()
            raise _not_installed(error, detail="se restauró el par anterior") from error
        self._committed = True

    def finalize(self) -> bool:
        """Discard the backups and forget the transaction. ``True`` when the directory is clean.

        Cleanup only, so it never turns a correct installation into a failure: a file that
        cannot be deleted keeps the journal (and with it the retry), and the caller reports a
        diagnostic instead of claiming a directory it did not verify.
        """
        temps_clean = self._remove_temps()
        clean = self._discard_backups() and temps_clean
        self._settled = True
        return clean

    def rollback(self) -> None:
        """Restore the state that preceded the swap — or remove a pair that never completed.

        Idempotent, and total: it serves a commit that failed halfway, a committed swap the vault
        then refused, and a resumed transaction from a killed process. In every case "restore"
        means the same thing, and the pair is only ever left in one of its two valid shapes.
        """
        self._restore()
        self._settled = True

    def _save_current(self) -> None:
        """Copy aside every file the swap can destroy, *before* the first rename."""
        for path in (*self._targets, *self._removed):
            if path.is_file():
                shutil.copy2(path, self._backup(path))

    def _restore(self) -> None:
        """Put every backup back, remove a target that had no predecessor, forget the temps.

        One path serves all three shapes a restore has to handle: a ``commit`` that failed
        halfway (the first file is the new one, the second is not), a committed swap the vault
        then refused, and a resumed transaction from a killed process. "Restore" means the same
        thing in all of them — the state before the swap — so the pair is only ever observed in
        one of its two valid shapes, never as the new certificate beside the old key.

        The journal is cleared **only** after the files are back: a crash inside this method
        leaves the record in place and the next start retries, which is what makes the whole
        thing idempotent.
        """
        if self._settled:
            return
        displaced = (*self._targets, *self._removed)
        restorable = [path for path in displaced if self._backup(path).is_file()]
        for path in restorable:
            try:
                shutil.copy2(self._backup(path), path)
            except OSError:  # a restore that cannot run must not mask the original failure
                continue
        restored = {path for path in restorable}
        for target in self._targets:
            if target in restored or target.name in self._entry.existed:
                continue
            # No predecessor and not recorded as pre-existing: this file is part of an
            # installation that never completed, so removing it *is* the restore.
            target.unlink(missing_ok=True)
        self._remove_temps()
        if self._discard_backups():
            self._forget()

    def _discard_backups(self) -> bool:
        """Delete the copies of what was replaced, and forget the transaction when none is left."""
        for path in (*self._targets, *self._removed):
            if not _remove(self._backup(path)):
                return False
        self._forget()
        return True

    def _remove_temps(self) -> bool:
        """Delete the staged files. ``False`` when one is still there.

        A temp is key material too, encrypted with the password the person typed — so it is
        deleted like a backup is, and a temp that survives keeps the journal for the next start
        rather than being forgotten as if the directory were clean.
        """
        return all([_remove(self._temp(target)) for target in self._targets])

    def _record(self, phase: journal.Phase) -> None:
        """Advance the journal, so a resumed transaction knows the swap already happened."""
        self._entry = journal.JournalEntry(
            client_rfc=self._entry.client_rfc,
            token=self._token,
            phase=phase,
            targets=self._entry.targets,
            existed=self._entry.existed,
            removed=self._entry.removed,
        )
        journal.write(self._identity, self._entry)

    def _forget(self) -> None:
        """Clear the journal, once nothing of the transaction is left to settle."""
        journal.clear(self._identity)

    def _temp(self, target: Path) -> Path:
        return self._identity / journal.staging_name(target.name, self._token)

    def _backup(self, path: Path) -> Path:
        return self._identity / journal.backup_name(path.name, self._token)


def _other_pair_files(identity: Path, targets: Sequence[Path]) -> tuple[Path, ...]:
    """The files in ``identidad/`` that would become a *second* pair next to ``targets``.

    Installing ``<RFC>.cer`` beside a pair named ``vieja.cer`` would leave two complete pairs,
    which ``resolve_fiel_pair`` refuses as ambiguous — so the pair being replaced is removed as
    part of the same swap. Only ``.cer``/``.key`` files are considered: a constancia, and
    anything else a person keeps in there, are not ours to touch.
    """
    if not identity.is_dir():
        return ()
    wanted = {path.name for path in targets}
    return tuple(
        path
        for path in sorted(identity.iterdir())
        if path.is_file()
        and path.suffix.lower() in {".cer", ".key"}
        and path.name not in wanted
        and not journal.is_transaction_file(path)
    )


def _read(path: Path, *, problem: SetupProblem) -> bytes:
    """The bytes of an existing file, or a refusal that keeps its filename and no content."""
    try:
        return path.read_bytes()
    except OSError as error:
        raise SetupError(
            "no se pudo leer el archivo de identidad",
            problem=problem,
            detail=f"archivo: {path.name}",
        ) from error


def _remove(path: Path) -> bool:
    """Delete one file of the transaction. ``False`` means it is still there.

    Deleting a backup or a staged file is the one cleanup step that can legitimately fail (a
    locked file on Windows, a read-only folder), so it reports rather than raises: the journal
    stays, the next start retries, and the caller can say "installed, cleanup pending" without
    inventing a failure after the password was already stored.
    """
    try:
        path.unlink(missing_ok=True)
    except OSError:
        return not path.exists()
    return True


def _forget(identity: Path) -> None:
    """Drop a journal the transaction could not even stage — best effort, retried next start."""
    try:
        journal.clear(identity)
    except OSError:
        return


def _not_installed(error: OSError, *, detail: str) -> SetupError:
    """The swap failed. ``detail`` names the folder or the restore, never a path or a secret."""
    return SetupError(
        "no se pudieron instalar las credenciales",
        problem=SetupProblem.CREDENTIALS_NOT_INSTALLED,
        detail=detail,
    )
