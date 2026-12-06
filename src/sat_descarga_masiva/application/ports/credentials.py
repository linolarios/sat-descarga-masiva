"""Ports for installing a client's cryptographic identity (§7, §7a).

Three capabilities, and each is a boundary a test can replace without a filesystem:

- :class:`CredentialStore` owns the ``identidad/`` folder: what is installed, how a picked
  file is read, and how a pair is staged. **Staging is not installing**: the store prepares
  the swap and hands back a handle, so the use case decides *whether* it commits — which is
  what lets the vault write and the file swap succeed or fail together.
- :class:`FielPairValidator` is §7's preflight as one question: does this certificate belong
  to this taxpayer, is it in force, does this password open this key, and is that key this
  certificate's? It raises ``SetupError`` with the one problem that failed, and it lives
  behind a port because answering it needs ``cryptography`` (infrastructure).
- :class:`CredentialStaging` is the rollback handle. ``commit`` makes the staged bytes the
  installed ones, ``rollback`` restores exactly what was there before — including "there was
  nothing", which is a state that must be restorable too.

``InstalledPair`` carries the *bytes*, not the paths: the caller's question is "is this the
same content?", and a path would tempt it to answer with ``samefile`` on a filesystem that
may not be the one the pair was written to.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from sat_descarga_masiva.domain.model.value_objects import Rfc

__all__ = [
    "CredentialStaging",
    "CredentialStore",
    "FielPairValidator",
    "InstalledPair",
]


@dataclass(frozen=True, repr=False)
class InstalledPair:
    """The pair already installed for a taxpayer, read from disk.

    ``repr=False`` on purpose: these are a taxpayer's certificate and encrypted private key,
    and a field printer must not be the thing that puts them in a traceback.
    """

    certificate: bytes
    private_key: bytes


class CredentialStaging(Protocol):
    """A prepared installation of a taxpayer's pair, with two outcomes: keep it, or undo it.

    The swap is *staged*, *committed*, and only then *finalized*, because the certificate, the
    key and the password in the OS store are one fact in three places and a failure in any of
    them must not leave them disagreeing:

    - :meth:`commit` makes the staged bytes the installed pair **while keeping what it
      replaced**. Until :meth:`finalize` is called, the swap is still undoable, so the caller
      can put the previous pair back after a later step fails.
    - :meth:`finalize` discards the backups. It is the point of no return, and the caller
      calls it only once *both* the files and the vault have succeeded.
    - :meth:`rollback` restores exactly what was there before — the previous pair, or "nothing
      was installed" — and is a no-op after a successful :meth:`finalize` and after its own
      first call.

    ``committed`` is what startup recovery reads: a handle resumed from the journal whose swap
    already happened must *not* be rolled back blindly, because the vault may already hold the
    new password. That decision belongs to the recovery use case, which asks the vault and the
    pair itself; the handle only reports the phase and offers the two settlements.
    """

    @property
    def committed(self) -> bool:
        """Whether the swap already happened (the new pair is on disk)."""
        ...

    @property
    def replaced(self) -> bool:
        """Whether this transaction displaced a pair — i.e. whether a restore is possible.

        Read *before* settling: a transaction that displaced nothing can only be removed, and
        that is the difference between "your previous FIEL is back" and "the incomplete one that
        never became a FIEL is gone".
        """
        ...

    def commit(self) -> None:
        """Install the staged pair, keeping the previous one recoverable."""
        ...

    def finalize(self) -> bool:
        """Discard the backups and forget the transaction.

        Returns ``True`` when nothing of the transaction is left on disk. ``False`` means a
        backup could not be removed: the pair is installed and correct, the journal is kept so
        the next startup retries the cleanup, and the caller reports a diagnostic instead of
        claiming a clean directory.
        """
        ...

    def rollback(self) -> None:
        """Restore the state that preceded the swap. Idempotent."""
        ...


class CredentialStore(Protocol):
    """The ``<data-root>/<RFC>/identidad/`` folder, as the installer sees it (§7).

    The root arrives per call rather than at construction: a launch can change its data
    folder while the window is open (``[C]``'s picker), and an adapter bound to the folder it
    saw at launch would install a pair where the next run never looks.
    """

    def installed(self, data_root: Path, client_rfc: Rfc) -> InstalledPair | None:
        """What is installed for this taxpayer now, or ``None`` when there is no pair."""
        ...

    def read_certificate(self, path: Path) -> bytes:
        """The bytes of the ``.cer`` a person picked, or ``SetupError`` naming why not."""
        ...

    def read_private_key(self, path: Path) -> bytes:
        """The bytes of the ``.key`` a person picked, or ``SetupError`` naming why not."""
        ...

    def stage(
        self, data_root: Path, client_rfc: Rfc, *, certificate: bytes, private_key: bytes
    ) -> CredentialStaging:
        """Prepare the swap to the normalized ``<RFC>.cer``/``<RFC>.key`` names.

        Staging is allowed to write temporary files and its journal entry; it is **not** allowed
        to change what is installed, so a failure here leaves the previous pair untouched.
        """
        ...

    def resume(self, data_root: Path, client_rfc: Rfc) -> CredentialStaging | None:
        """A handle to an installation that was interrupted, or ``None`` when there is none.

        This is what startup recovery is built on: the journal on disk says what the transaction
        intended, and the handle it returns offers exactly the two settlements any other staging
        handle offers — :meth:`CredentialStaging.finalize` to keep the new pair or
        :meth:`CredentialStaging.rollback` to put the previous one back. ``None`` also means
        "nothing to do", which is why recovery is idempotent: a second call finds no journal.
        """
        ...


class FielPairValidator(Protocol):
    """§7's preflight for a pair the application is about to accept.

    One call, one refusal: the certificate is readable, it declares this taxpayer, it is in
    force at ``now``, the password opens the key, and the key belongs to the certificate.
    Every failure is a ``SetupError`` whose ``problem`` names which of those it was.
    """

    def __call__(
        self,
        *,
        client_rfc: Rfc,
        certificate: bytes,
        private_key: bytes,
        password: str,
        now: datetime,
    ) -> None: ...
