"""Batch 2 correction: an installation the process never finished is settled on the next start.

The installer writes two files and a password in three places, so a kill between them can leave
the pair and the password describing different installations. Ordering closes every window the
application can *report*; the journal and this recovery close the one it cannot, by deciding —
from the files and the store, never from a flag — which of the two consistent states to keep.

Each test below is one *boundary* at which a process can die:

    after staging            -> nothing was swapped: forget it            ("discarded")
    after commit, before save-> files are new, password is old: restore   ("restored"/"removed")
    after save, before finalize -> both are new: finish the cleanup       ("finalized")
    during backup cleanup    -> the pair is right, debris remains: retry  ("finalized")

The pair is generated (``support/fiel.py``); the vault is a double whose contents are the fact
under test; no real credential and no network are involved.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from sat_descarga_masiva.application.setup import SetupError, SetupProblem
from sat_descarga_masiva.application.use_cases.install_credentials import (
    InstallCredentialsUseCase,
)
from sat_descarga_masiva.application.use_cases.recover_credentials import (
    CredentialRecovery,
    RecoverCredentialsUseCase,
)
from sat_descarga_masiva.composition.downloader import (
    build_desktop_client,
    recover_pending_credentials,
)
from sat_descarga_masiva.composition.providers.desktop import ScriptedSatGateway
from sat_descarga_masiva.domain.enums.request_state import RequestState
from sat_descarga_masiva.domain.model.value_objects import Rfc
from sat_descarga_masiva.infrastructure.client_layout import client_paths, resolve_fiel_pair
from sat_descarga_masiva.infrastructure.credentials import installation as installation_module
from sat_descarga_masiva.infrastructure.credentials import journal
from sat_descarga_masiva.infrastructure.credentials.fiel import CryptographyFielLoader
from sat_descarga_masiva.infrastructure.credentials.installation import (
    FilesystemCredentialStore,
    validate_pair,
)
from sat_descarga_masiva.infrastructure.credentials.vault import (
    SERVICE_NAME,
    InMemoryCredentialVault,
)
from support.fiel import PASSWORD, TODAY, certificate_bytes, write_pair

RFC = "AAA010101AAA"
OLD_PASSWORD = PASSWORD
NEW_PASSWORD = "clave-del-certificado-renovado"
"""Two different passwords on purpose: the renewal re-encrypts the key, so the pair on disk and
the password in the store can be told apart — which is the whole of the mixed state under test."""

_ROOT: list[Path] = []


@pytest.fixture(autouse=True)
def _root(tmp_path: Path) -> None:
    """One data root per test, so a recovery can never see a previous test's journal."""
    _ROOT[:] = [tmp_path / "datos"]


def _data_root() -> Path:
    return _ROOT[0]


def _identity(rfc: str = RFC) -> Path:
    return _data_root() / rfc / "identidad"


def _files(rfc: str = RFC) -> dict[str, bytes]:
    folder = _identity(rfc)
    if not folder.is_dir():
        return {}
    return {path.name: path.read_bytes() for path in sorted(folder.iterdir())}


def _pair_files(rfc: str = RFC) -> dict[str, bytes]:
    """Only the pair itself — never the journal, a temp or a backup."""
    return {
        name: payload
        for name, payload in _files(rfc).items()
        if Path(name).suffix.lower() in {".cer", ".key"}
    }


def _installer(vault: object) -> InstallCredentialsUseCase:
    return InstallCredentialsUseCase(
        store=FilesystemCredentialStore(),
        validate=validate_pair,
        vault=vault,  # type: ignore[arg-type]
        clock=_Clock(),  # type: ignore[arg-type]
    )


class _Clock:
    def now(self) -> object:
        return TODAY


def _install_pair(
    cer: Path,
    key: Path,
    *,
    vault: object,
    confirm: bool = True,
    password: str = PASSWORD,
) -> None:
    _installer(vault).install(
        data_root=_data_root(),
        client_rfc=RFC,
        certificate=cer,
        private_key=key,
        password=password,
        confirm_replace=confirm,
    )


def _install_old(vault: object) -> tuple[Path, Path]:
    """A complete installation to replace: the state a crash must be able to return to."""
    cer, key = write_pair(_ROOT[0] / "escritorio" / "vieja", rfc=RFC)
    _install_pair(cer, key, vault=vault, confirm=False, password=OLD_PASSWORD)
    return cer, key


def _renewed() -> tuple[bytes, bytes]:
    """A *different* pair for the same taxpayer: a renewed certificate, re-encrypted key."""
    cer = certificate_bytes(rfc=RFC, not_after=TODAY + timedelta(days=700))
    cer_path, key_path = write_pair(
        _ROOT[0] / "renovada", rfc=RFC, certificate=cer, password=NEW_PASSWORD
    )
    return cer_path.read_bytes(), key_path.read_bytes()


def _recover(vault: object) -> CredentialRecovery:
    return RecoverCredentialsUseCase(
        store=FilesystemCredentialStore(),
        vault=vault,  # type: ignore[arg-type]
        loader=CryptographyFielLoader(),
    ).recover(data_root=_data_root(), client_rfc=Rfc(RFC))


def _stage_renewed(vault: InMemoryCredentialVault, *, save: bool) -> None:
    """Take a transaction to the boundary the test is about, then stop as if killed."""
    cer, key = _renewed()
    staging = FilesystemCredentialStore().stage(
        _data_root(), Rfc(RFC), certificate=cer, private_key=key
    )
    staging.commit()
    if save:
        vault.save(Rfc(RFC), NEW_PASSWORD)


def _opens_with(password: str) -> bool:
    """Does the pair on disk open with ``password``? The invariant, asked directly."""
    paths = client_paths(_data_root(), RFC)
    cer_path, key_path = resolve_fiel_pair(paths)
    try:
        CryptographyFielLoader().load(cer_path.read_bytes(), key_path.read_bytes(), password)
    except Exception:  # noqa: BLE001 - "does not open" is the answer this helper reports
        return False
    return True


def _journal_exists() -> bool:
    return (_identity() / journal.JOURNAL_NAME).is_file()


# --- nothing to do -----------------------------------------------------------


def test_nothing_to_recover_is_a_no_op() -> None:
    outcome = _recover(InMemoryCredentialVault())

    assert (outcome.action, outcome.clean) == ("none", True)
    assert _files() == {}


def test_an_unreadable_journal_is_refused_instead_of_ignored() -> None:
    """``absent`` and ``unreadable`` are different facts, and only one means "nothing happened"."""
    cer, key = write_pair(_ROOT[0] / "escritorio", rfc=RFC)
    _install_pair(cer, key, vault=InMemoryCredentialVault(), confirm=False)
    before = _files()
    (_identity() / journal.JOURNAL_NAME).write_text("{ esto no es json", encoding="utf-8")

    with pytest.raises(SetupError) as raised:
        _recover(InMemoryCredentialVault())

    assert raised.value.problem is SetupProblem.CREDENTIALS_RECOVERY_UNAVAILABLE
    assert _pair_files() == before, "an unreadable record changes no file"


# --- boundary 1: after staging ----------------------------------------------


def test_an_installation_that_died_while_staging_is_discarded() -> None:
    """Only temp files exist, so undoing is forgetting them — there is nothing to restore."""
    cer, key = _renewed()
    FilesystemCredentialStore().stage(_data_root(), Rfc(RFC), certificate=cer, private_key=key)
    assert any(journal.STAGING_MARK in name for name in _files())
    assert _journal_exists()

    outcome = _recover(InMemoryCredentialVault())

    assert (outcome.action, outcome.clean) == ("discarded", True)
    assert _files() == {}, "no pair, no temp, no journal"
    assert _recover(InMemoryCredentialVault()).action == "none", "and it is idempotent"


# --- boundary 2: after commit, before the vault write -----------------------


def test_a_first_installation_that_died_before_the_vault_write_is_removed() -> None:
    """No pair existed and no password was stored: the honest state is neither."""
    _stage_renewed(InMemoryCredentialVault(), save=False)

    outcome = _recover(InMemoryCredentialVault())

    assert (outcome.action, outcome.clean) == ("removed", True)
    assert _files() == {}


def test_a_replacement_that_died_before_the_vault_write_is_restored() -> None:
    """The store still holds the *old* password, so the old pair is the one that belongs to it."""
    vault = InMemoryCredentialVault()
    _install_old(vault)
    before = _pair_files()
    assert _opens_with(OLD_PASSWORD)
    _stage_renewed(vault, save=False)

    outcome = _recover(vault)

    assert (outcome.action, outcome.clean) == ("restored", True)
    assert _pair_files() == before, "the previous pair is back, byte for byte"
    assert _opens_with(OLD_PASSWORD), "and it is the pair its password belongs to"
    assert set(_files()) == set(before), "no backup and no journal are left behind"


# --- boundary 3: after the vault write, before finalize ---------------------


def test_a_transaction_that_died_after_the_vault_write_is_finalized() -> None:
    """The pair opens with the stored password, so the only thing left is the cleanup."""
    vault = InMemoryCredentialVault()
    _install_old(vault)
    _stage_renewed(vault, save=True)
    staged = _pair_files()  # the swap already happened; this is what must survive

    outcome = _recover(vault)

    assert (outcome.action, outcome.clean) == ("finalized", True)
    assert _pair_files() == staged
    assert _opens_with(NEW_PASSWORD)
    assert set(_files()) == {f"{RFC}.cer", f"{RFC}.key"}, "exactly the pair, nothing else"
    assert _journal_exists() is False


# --- boundary 4: during the backup cleanup ----------------------------------


def test_a_cleanup_that_could_not_finish_keeps_the_journal_and_is_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A locked backup must not be reported as a clean directory, and must be retried later."""
    vault = InMemoryCredentialVault()
    _install_old(vault)
    renewed = certificate_bytes(rfc=RFC, not_after=TODAY + timedelta(days=700))
    renewed_cer, renewed_key = write_pair(
        _ROOT[0] / "renovada", rfc=RFC, certificate=renewed, password=NEW_PASSWORD
    )
    real_remove = installation_module._remove  # noqa: SLF001 - the seam under test

    def refuses_backups(path: Path) -> bool:
        if journal.BACKUP_MARK in path.name:
            return False  # as a locked file on Windows would
        return real_remove(path)

    monkeypatch.setattr(installation_module, "_remove", refuses_backups)
    outcome = _installer(vault).install(
        data_root=_data_root(),
        client_rfc=RFC,
        certificate=renewed_cer,
        private_key=renewed_key,
        password=NEW_PASSWORD,
        confirm_replace=True,
    )

    assert outcome.installed is True, "the credential landed; only the cleanup did not"
    assert outcome.cleaned is False
    assert _journal_exists(), "the record stays, so the retry has something to retry"
    assert any(journal.BACKUP_MARK in name for name in _files())

    monkeypatch.setattr(installation_module, "_remove", real_remove)
    recovered = _recover(vault)

    assert (recovered.action, recovered.clean) == ("finalized", True)
    assert _journal_exists() is False, "the retry cleared the record"
    assert journal.BACKUP_MARK not in "".join(_files()), "and the backup is gone"
    assert set(_files()) == {f"{RFC}.cer", f"{RFC}.key"}


# --- what the journal may never contain -------------------------------------


def test_the_journal_names_files_and_nothing_else() -> None:
    """No password, no certificate, no key: a copy of this file must tell an attacker nothing."""
    vault = InMemoryCredentialVault()
    _install_old(vault)
    cer = certificate_bytes(rfc=RFC, not_after=TODAY + timedelta(days=700))
    key = write_pair(_ROOT[0] / "renovada", rfc=RFC, certificate=cer, password=NEW_PASSWORD)[
        1
    ].read_bytes()
    FilesystemCredentialStore().stage(_data_root(), Rfc(RFC), certificate=cer, private_key=key)

    text = (_identity() / journal.JOURNAL_NAME).read_text(encoding="utf-8")
    payload = json.loads(text)

    assert set(payload) == {
        "version",
        "client_rfc",
        "token",
        "phase",
        "targets",
        "existed",
        "removed",
    }
    assert PASSWORD not in text and NEW_PASSWORD not in text
    assert cer.hex()[:32] not in text, "not even a fragment of the certificate"
    assert payload["targets"] == [f"{RFC}.cer", f"{RFC}.key"]
    assert payload["phase"] == journal.STAGED


def test_debris_is_never_mistaken_for_the_pair() -> None:
    """A backup and a temp carry key material, so the resolver must ignore both, always."""
    cer, key = write_pair(_ROOT[0] / "escritorio", rfc=RFC)
    _install_pair(cer, key, vault=InMemoryCredentialVault(), confirm=False)
    installed = _pair_files()
    identity = _identity()
    (identity / f"{RFC}.cer{journal.BACKUP_MARK}deadbeef").write_bytes(b"viejo")
    (identity / f"{RFC}.key{journal.STAGING_MARK}deadbeef").write_bytes(b"a-medio-escribir")

    cer_path, key_path = resolve_fiel_pair(client_paths(_data_root(), RFC))

    assert (cer_path.name, key_path.name) == (f"{RFC}.cer", f"{RFC}.key")
    assert _pair_files() == installed


# --- idempotence, stated once per boundary ---------------------------------


@pytest.mark.parametrize("boundary", ["staged", "committed", "saved"])
def test_recovery_twice_settles_once_and_then_does_nothing(boundary: str) -> None:
    vault = InMemoryCredentialVault()
    _install_old(vault)
    cer, key = _renewed()
    staging = FilesystemCredentialStore().stage(
        _data_root(), Rfc(RFC), certificate=cer, private_key=key
    )
    if boundary != "staged":
        staging.commit()
    if boundary == "saved":
        vault.save(Rfc(RFC), NEW_PASSWORD)

    first = _recover(vault)
    after_first = _files()
    second = _recover(vault)

    assert first.action != "none"
    assert (second.action, second.clean) == ("none", True)
    assert _files() == after_first, "the second run changed nothing at all"
    assert second.settled is True


# --- where recovery runs -----------------------------------------------------


class _Progress:
    """The reporter a facade needs; it records nothing, so the run's facts stay the subject."""

    def waiting(self, activity: object) -> None:
        return None

    def units_completed(self, progress: object) -> None:
        return None


def test_the_composition_settles_every_pending_installation_it_is_given() -> None:
    """``recover_pending_credentials`` is the one entry point both surfaces call."""
    vault = InMemoryCredentialVault()
    _install_old(vault)
    before = _pair_files()
    _stage_renewed(vault, save=False)

    outcomes = recover_pending_credentials(data_root=_data_root(), taxpayers=(RFC,), vault=vault)

    assert [outcome.action for outcome in outcomes] == ["restored"]
    assert _pair_files() == before
    assert recover_pending_credentials(data_root=_data_root(), taxpayers=(RFC,), vault=vault) == (
        CredentialRecovery(client_rfc=Rfc(RFC), action="none"),
    )


def test_a_launch_with_no_vault_has_nothing_to_recover_with() -> None:
    assert recover_pending_credentials(data_root=_data_root(), taxpayers=(RFC,), vault=None) == ()


def test_a_run_settles_the_transaction_before_it_reads_the_fiel() -> None:
    """The proof that recovery runs first: without it this build would fail on a wrong password.

    A killed replacement left the *new* pair on disk and the *old* password in the store, so
    resolving the FIEL directly would refuse with ``invalid_password``. The build succeeds, and
    the pair on disk is the previous one — which can only mean the transaction was settled
    before the resolver looked.
    """
    vault = InMemoryCredentialVault()
    _install_old(vault)
    before = _pair_files()
    _stage_renewed(vault, save=False)

    try:
        build_desktop_client(
            data_root=_data_root(),
            taxpayer=RFC,
            environment="produccion",
            clock=_Clock(),  # type: ignore[arg-type]
            progress=_Progress(),  # type: ignore[arg-type]
            application_version="1.2.3",
            vault=vault,
            gateway=ScriptedSatGateway((RequestState.COMPLETED, "5000", ())),
        )
    finally:
        pass

    assert _pair_files() == before, "the previous pair is the one the run resolved"
    assert _journal_exists() is False


def test_a_run_stops_when_the_transaction_cannot_be_settled(tmp_path: Path) -> None:
    """A mixed identity is not something to download on: the run refuses, naming the record."""
    vault = InMemoryCredentialVault()
    _install_old(vault)
    _stage_renewed(vault, save=False)
    (_identity() / journal.JOURNAL_NAME).write_text("no es json", encoding="utf-8")

    with pytest.raises(SetupError) as raised:
        build_desktop_client(
            data_root=_data_root(),
            taxpayer=RFC,
            environment="produccion",
            clock=_Clock(),  # type: ignore[arg-type]
            progress=_Progress(),  # type: ignore[arg-type]
            application_version="1.2.3",
            vault=vault,
            gateway=ScriptedSatGateway((RequestState.COMPLETED, "5000", ())),
        )

    assert raised.value.problem is SetupProblem.CREDENTIALS_RECOVERY_UNAVAILABLE


# --- the secure store itself is unavailable ---------------------------------


class _UnreachableVault:
    """A store that cannot be *reached*: neither "no password" nor "wrong password".

    It is the third answer the adapter already distinguishes (``KeyringCredentialVault`` raises
    ``VAULT_UNAVAILABLE`` rather than returning ``None``) and the only one recovery may not
    decide anything from.
    """

    def __init__(self) -> None:
        self.reads: list[str] = []

    def get(self, client_rfc: Rfc) -> str | None:
        self.reads.append(client_rfc.value)
        raise SetupError(
            "no se pudo leer la contraseña del llavero del sistema",
            problem=SetupProblem.VAULT_UNAVAILABLE,
            detail=f"llavero: {SERVICE_NAME}",
        )

    def save(self, client_rfc: Rfc, password: str) -> None:
        raise AssertionError("recovery must never write to the vault")

    def __repr__(self) -> str:
        return "_UnreachableVault()"


def _everything() -> dict[str, bytes]:
    """Every file in ``identidad/`` — pair, backups and journal — as bytes."""
    return _files()


def test_an_unreachable_store_leaves_the_transaction_exactly_as_it_was() -> None:
    """The whole point: no decision can be made, so no file and no record may change.

    The transaction is at its most dangerous boundary — committed, with the previous pair in
    backups and the journal open — and the store cannot answer. Restoring would be a guess;
    removing would be worse; so nothing moves, and the caller is told ``unavailable``.
    """
    vault = InMemoryCredentialVault()
    _install_old(vault)
    _stage_renewed(vault, save=True)
    before = _everything()
    assert any(journal.BACKUP_MARK in name for name in before), "this is a real open transaction"

    outcome = _recover(_UnreachableVault())

    assert (outcome.action, outcome.settled, outcome.clean) == ("unavailable", False, False)
    assert outcome.detail == SetupProblem.VAULT_UNAVAILABLE.value
    assert _everything() == before, "the pair, the backups and the journal are untouched"
    assert _opens_with(NEW_PASSWORD), "and the pair is still the new one, not restored"


def test_an_unreachable_store_is_never_read_as_a_missing_password() -> None:
    """An interrupted first installation is not *removed* just because the store is down."""
    vault = InMemoryCredentialVault()
    _stage_renewed(vault, save=False)  # no previous pair, so a "missing password" would remove it
    before = _everything()

    outcome = _recover(_UnreachableVault())

    assert outcome.action == "unavailable"
    assert outcome.action not in {"removed", "restored", "finalized"}
    assert _everything() == before


def test_recovery_is_retried_once_the_store_answers() -> None:
    """Nothing was undone, so the next start — with a working store — still settles it."""
    vault = InMemoryCredentialVault()
    _install_old(vault)
    _stage_renewed(vault, save=True)
    assert _recover(_UnreachableVault()).action == "unavailable"

    outcome = _recover(vault)

    assert (outcome.action, outcome.clean) == ("finalized", True)
    assert set(_files()) == {f"{RFC}.cer", f"{RFC}.key"}
    assert _journal_exists() is False


def test_a_run_refuses_while_the_store_is_unreachable() -> None:
    """FIEL resolution must not proceed on an open transaction, whatever the reason."""
    vault = InMemoryCredentialVault()
    _install_old(vault)
    _stage_renewed(vault, save=True)
    before = _everything()

    with pytest.raises(SetupError) as raised:
        build_desktop_client(
            data_root=_data_root(),
            taxpayer=RFC,
            environment="produccion",
            clock=_Clock(),  # type: ignore[arg-type]
            progress=_Progress(),  # type: ignore[arg-type]
            application_version="1.2.3",
            vault=_UnreachableVault(),
            gateway=ScriptedSatGateway((RequestState.COMPLETED, "5000", ())),
        )

    assert raised.value.problem is SetupProblem.CREDENTIALS_RECOVERY_UNAVAILABLE
    assert raised.value.problem is not SetupProblem.MISSING_PASSWORD
    assert raised.value.problem is not SetupProblem.INVALID_PASSWORD
    assert _everything() == before, "a refused run changed nothing either"
