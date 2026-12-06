"""InstallCredentialsUseCase — accept a client's FIEL, once, safely (§7, §7a).

This is the policy of "put a `.cer`/`.key`/password on this machine", separated from the two
things that actually touch the machine (the filesystem and the keyring). Its decisions:

- **Nothing is written before everything is proven.** The validator is called first and it
  owns §7's whole preflight (readable certificate, RFC ownership, validity window, password,
  key↔certificate match), so every refusal leaves the installation exactly as it was.
- **A blank password is missing, not wrong.** Checked here rather than in the validator,
  because "the field is empty" is a form fact and does not deserve a key-decryption attempt.
- **Identical content is idempotent; different content needs a person's word.** §7's identity
  is not something a second click overwrites silently, so a different pair raises
  ``CREDENTIALS_CONFIRMATION_REQUIRED`` — with the RFC in ``detail`` — until the caller says
  ``confirm_replace``.
- **The vault write and the file swap are one transaction.** Files are *staged*, the password
  is saved, and only then does the staging commit. A failure on either side rolls the files
  back, so the two facts cannot disagree: no password without a pair, and no pair without the
  password that opens it.
- **The result says what happened, not what it contained.** ``installed``/``unchanged``/
  ``replaced`` are the three outcomes a surface can draw, and the password is not a field of
  any of them (§2 #6).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sat_descarga_masiva.application.ports.credentials import (
    CredentialStore,
    FielPairValidator,
    InstalledPair,
)
from sat_descarga_masiva.application.ports.services import Clock, CredentialVault
from sat_descarga_masiva.application.setup import SetupError, SetupProblem
from sat_descarga_masiva.domain.model.value_objects import Rfc


@dataclass(frozen=True)
class CredentialInstallation:
    """What one installation did — three flags, and the taxpayer they belong to.

    ``unchanged`` and ``installed`` are never both true, and ``replaced`` implies
    ``installed``: the surface has one sentence per case ("instalada", "sin cambios",
    "reemplazada") and must not have to combine two booleans to find it.

    ``cleaned`` is about the *directory*, not the credential: ``False`` means the pair and the
    password are installed and correct but some temporary or backup file could not be removed.
    It is reported separately so nobody can claim an identity folder holds exactly its two files
    when the cleanup did not actually finish — the journal stays, and the next start retries.
    """

    client_rfc: Rfc
    installed: bool = False
    unchanged: bool = False
    replaced: bool = False
    cleaned: bool = True


class InstallCredentialsUseCase:
    """Validate, then install a taxpayer's FIEL pair and its password (§7, §7a)."""

    def __init__(
        self,
        *,
        store: CredentialStore,
        validate: FielPairValidator,
        vault: CredentialVault,
        clock: Clock,
    ) -> None:
        self._store = store
        self._validate = validate
        self._vault = vault
        self._clock = clock

    def install(  # noqa: PLR0913 (the inputs *are* the form: one per argument, none optional)
        self,
        *,
        data_root: Path,
        client_rfc: str,
        certificate: Path,
        private_key: Path,
        password: str,
        confirm_replace: bool = False,
    ) -> CredentialInstallation:
        """Install the picked pair for ``client_rfc`` under ``data_root``.

        ``data_root`` is the installation's folder — the same one every screen resolves
        against — so the pair lands where the *run* will look for it
        (``<data_root>/<RFC>/identidad/``), not where the person's file happens to live.
        """
        rfc = _rfc(client_rfc)
        secret = _secret(password)
        cer = self._store.read_certificate(certificate)
        key = self._store.read_private_key(private_key)
        self._validate(
            client_rfc=rfc,
            certificate=cer,
            private_key=key,
            password=secret,
            now=self._clock.now(),
        )
        return self._install(data_root, rfc, cer, key, secret, confirm_replace)

    def _install(  # noqa: PLR0913, PLR0917 (one argument per fact the form supplied)
        self,
        data_root: Path,
        rfc: Rfc,
        cer: bytes,
        key: bytes,
        password: str,
        confirm_replace: bool,
    ) -> CredentialInstallation:
        """Write the pair and its password together, or leave the previous one in place.

        Every refusal this method can *report* leaves the two in agreement: the previous pair
        with the previous password, or no pair with no password. The one gap no ordering can
        close is a process that dies between ``commit`` and the vault write — the files are the
        new pair and the store still holds the old password. That state is detectable rather
        than silent (the next resolve reports ``invalid_password``) and repairable by installing
        again, which is the best a filesystem and a keyring can promise without a transaction
        coordinator neither of them offers. The order still matters: it is the only one where a
        *reported* vault failure can undo the files, and where a *reported* file failure never
        reaches the store at all.
        """
        previous = self._store.installed(data_root, rfc)
        if previous == InstalledPair(certificate=cer, private_key=key):
            # Same bytes already installed: the pair is right, but the password may have been
            # lost (a new machine, a cleared keyring), and it has just been proven to open the
            # key — so storing it is the one change that cannot be wrong.
            self._vault.save(rfc, password)
            return CredentialInstallation(client_rfc=rfc, unchanged=True)
        replaced = previous is not None
        if replaced and not confirm_replace:
            raise SetupError(
                "ya hay credenciales distintas instaladas; confirma el reemplazo",
                problem=SetupProblem.CREDENTIALS_CONFIRMATION_REQUIRED,
                detail=f"RFC: {rfc.value}",
            )
        staging = self._store.stage(data_root, rfc, certificate=cer, private_key=key)
        try:
            # Files first, then the vault, then finalize — and the order is the invariant.
            # Committing *before* the vault write keeps the previous pair recoverable right up
            # to the moment the password is stored, so a vault that refuses restores the old
            # pair and leaves the old password in place: the two never disagree. (Saving the
            # password first had the opposite defect — a file failure restored the old pair
            # under a *new* password, which is a mixed state neither the run nor the person
            # could reconcile.)
            staging.commit()
            self._vault.save(rfc, password)
        except BaseException:
            staging.rollback()
            raise
        cleaned = staging.finalize()
        return CredentialInstallation(
            client_rfc=rfc, installed=True, replaced=replaced, cleaned=cleaned
        )


def _rfc(value: str) -> Rfc:
    """The typed RFC, refused as a form problem rather than as a ``ValueError``."""
    try:
        return Rfc(value)
    except ValueError as error:
        raise SetupError(
            "el RFC no tiene la forma de un RFC",
            problem=SetupProblem.INVALID_RFC,
            detail=f"capturado: {value.strip() or '(vacío)'}",
        ) from error


def _secret(value: str) -> str:
    """The password as given — trimmed only for the emptiness test, never for use.

    A password is a string a person copied from somewhere; trimming it would silently change
    the secret. What *is* refused here is an empty field, because trying to decrypt a key with
    ``""`` would report ``invalid_password`` for a form nobody filled in.
    """
    if not value.strip():
        raise SetupError(
            "falta la contraseña de la llave privada",
            problem=SetupProblem.MISSING_PASSWORD,
            detail="contraseña vacía",
        )
    return value
