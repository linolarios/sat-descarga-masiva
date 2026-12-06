"""RecoverCredentialsUseCase — settle an installation the process never finished (§7, §7a).

The installer writes two files and a password in three places, and a crash between them leaves
the pair and the password describing different installations. Ordering closes every window the
application can *report*; this closes the one it cannot — the process dying mid-transaction — by
deciding, on the next start, which of the two consistent states to keep.

The decision is made from facts, never from a flag:

1. **Is there a journal?** No ⇒ nothing happened (or it was already settled): ``none``. This is
   what makes recovery idempotent — the second call finds no journal.
2. **Did the swap happen?** A ``staged`` record means only temporary files exist: roll back,
   which here means "delete the temps and forget the record". Nothing was installed.
3. **Does the pair on disk open with the password the store holds?** The store holds exactly one
   of two values: the previous password (the crash came before the vault write) or the new one
   (the crash came after). If the installed pair opens with it, files and password already agree
   ⇒ **finalize** and retry the backup cleanup. If it does not, they disagree ⇒ **roll back** to
   the previous pair, which is exactly the pair that password belongs to.
4. **Was there a previous pair at all?** If the transaction displaced nothing, rollback removes
   the incomplete pair instead of restoring one — an interrupted *first* installation leaves no
   FIEL and no password, which is the honest state to return to.

The two facts the decision needs are the store's, not this module's: the password (from
``CredentialVault``) and the pair's own bytes (from ``CredentialStore``). Both are read here and
none of them is kept: the result is a verdict, an action name, and whether the directory is now
clean.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from sat_descarga_masiva.application.ports.credentials import CredentialStore
from sat_descarga_masiva.application.ports.services import CredentialVault, FielLoader
from sat_descarga_masiva.application.setup import SetupError, SetupProblem
from sat_descarga_masiva.domain.model.value_objects import Rfc

__all__ = ["CredentialRecovery", "RecoveryAction", "RecoverCredentialsUseCase"]

#: What recovery did, in the words a caller can log without exposing anything.
RecoveryAction = Literal["none", "discarded", "finalized", "restored", "removed", "unavailable"]


@dataclass(frozen=True)
class CredentialRecovery:
    """The verdict for one taxpayer: what was found, what was done, whether it is clean.

    ``settled`` is the fact a caller must branch on: ``False`` means the transaction is still
    open and **nothing was touched** — the pair, the backups and the journal are exactly as they
    were — because the password could not be read. A run must not proceed on that; the next
    start, with a working store, retries and settles it.

    ``clean`` is narrower: every file of *this* transaction is gone, so the identity folder holds
    its pair and nothing else. It is ``False`` for an unsettled transaction (nothing was cleaned)
    and for a settled one whose backup could not be deleted — two different reasons, and
    ``action`` is what tells them apart.

    ``detail`` is a code, never a sentence and never a secret: ``"vault_unavailable"`` is the only
    value produced today, and it exists so the caller can say *why* a run is refusing without
    re-interpreting an exception.
    """

    client_rfc: Rfc
    action: RecoveryAction
    clean: bool = True
    detail: str | None = None

    @property
    def settled(self) -> bool:
        """Whether the installation is now in one of its two consistent states."""
        return self.action != "unavailable"


class RecoverCredentialsUseCase:
    """Settle a pending installation for one taxpayer, before anything reads its FIEL."""

    def __init__(
        self, *, store: CredentialStore, vault: CredentialVault, loader: FielLoader
    ) -> None:
        self._store = store
        self._vault = vault
        self._loader = loader

    def recover(self, *, data_root: Path, client_rfc: Rfc) -> CredentialRecovery:
        """Settle whatever an interrupted installation left, or nothing at all (§7a).

        Three cases, and the third is the one that must never be mistaken for the others:

        - the store answers with a password and the pair opens with it → settle and keep the new
          pair;
        - the store answers with a password the pair does **not** open with → settle and restore
          the previous pair;
        - the store **cannot be reached** → touch nothing and report ``unavailable``.

        A store that is down is neither "there is no password" (which would justify removing an
        interrupted first installation) nor "the password is wrong" (which would justify putting
        the old pair back under it). Reporting ``unavailable`` keeps the transaction exactly as it
        is, so the next start — with a working store — can still decide; and `settled` is ``False``
        precisely so a caller refuses to resolve a FIEL on top of it.
        """
        pending = self._store.resume(data_root, client_rfc)
        if pending is None:
            return CredentialRecovery(client_rfc=client_rfc, action="none")
        if not pending.committed:
            # Only temporary files exist: nothing was swapped, so undoing is just forgetting.
            pending.rollback()
            return CredentialRecovery(client_rfc=client_rfc, action="discarded")
        try:
            password = self._vault.get(client_rfc)
        except SetupError as error:
            if error.problem is not SetupProblem.VAULT_UNAVAILABLE:
                raise
            return CredentialRecovery(
                client_rfc=client_rfc,
                action="unavailable",
                clean=False,
                detail=error.problem.value,
            )
        if password is not None and self._opens(data_root, client_rfc, password):
            clean = pending.finalize()
            return CredentialRecovery(client_rfc=client_rfc, action="finalized", clean=clean)
        # Read before settling: after the rollback the handle no longer knows what it displaced.
        action: RecoveryAction = "restored" if pending.replaced else "removed"
        pending.rollback()
        return CredentialRecovery(client_rfc=client_rfc, action=action)

    def _opens(self, data_root: Path, client_rfc: Rfc, password: str) -> bool:
        """Does the pair currently on disk open with this password?

        The loader also proves the key belongs to the certificate, so "it opens" is the whole of
        the invariant: these bytes, this secret, one identity. A pair that cannot be read is not
        an error here — it is an answer of *no*, and recovery restores what came before.
        """
        installed = self._store.installed(data_root, client_rfc)
        if installed is None:
            return False
        try:
            self._loader.load(installed.certificate, installed.private_key, password)
        except Exception:  # noqa: BLE001 - any failure means "this pair does not open"
            return False
        return True
