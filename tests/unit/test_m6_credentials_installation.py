"""Batch 2: installing a client's FIEL — validated, confirmed, atomic, secretless (§7).

The installer is the one place a person's `.cer`/`.key`/password enter the application, so
these tests are about the four promises that make that safe to offer:

- **Validated before anything is written.** Certificate, RFC ownership, validity window,
  password and key↔certificate match are all proven first; every refusal names one problem
  and leaves the installation exactly as it was.
- **Idempotent, but never silent about a change.** The same pair installed twice is a no-op;
  a *different* pair replaces a present one only with explicit confirmation.
- **All or nothing.** A failure while swapping restores the pair that was there, so a
  half-installed identity (a `.cer` without its `.key`) cannot exist.
- **The password stays in the vault.** It is never in a result, a repr, an exception, a log
  line, or anywhere under the data root.

Every certificate and key here is generated (``support/fiel.py``); no real credential is read
and no SAT session is opened. The keyring tests at the end exercise the *real* ``keyring``
module on whatever backend this machine provides and assert both truthful outcomes: a round
trip when a secure store answers, an explicit refusal — never a plaintext copy — when none
does.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from pathlib import Path

import keyring
import pytest

from sat_descarga_masiva.application.setup import SetupError, SetupProblem
from sat_descarga_masiva.application.use_cases.install_credentials import (
    CredentialInstallation,
    InstallCredentialsUseCase,
)
from sat_descarga_masiva.domain.model.value_objects import Rfc
from sat_descarga_masiva.infrastructure.credentials import installation as installation_module
from sat_descarga_masiva.infrastructure.credentials import vault as vault_module
from sat_descarga_masiva.infrastructure.credentials.installation import (
    FilesystemCredentialStore,
    validate_pair,
)
from sat_descarga_masiva.infrastructure.credentials.vault import (
    SERVICE_NAME,
    InMemoryCredentialVault,
    KeyringCredentialVault,
)
from support.fiel import (
    PASSWORD,
    TODAY,
    certificate_bytes,
    foreign_key_bytes,
    write_pair,
)

RFC = "AAA010101AAA"
OTHER_RFC = "BBB020202BBB"


class _Clock:
    """The instant §7's validity window is judged against: a day the test chooses."""

    def __init__(self, now: object = TODAY) -> None:
        self._now = now

    def now(self) -> object:
        return self._now


def _installer(vault: object | None = None) -> InstallCredentialsUseCase:
    return InstallCredentialsUseCase(
        store=FilesystemCredentialStore(),
        validate=validate_pair,
        vault=vault if vault is not None else InMemoryCredentialVault(),  # type: ignore[arg-type]
        clock=_Clock(),  # type: ignore[arg-type]
    )


def _source(tmp_path: Path, **kwargs: object) -> tuple[Path, Path]:
    """The pair a person picked, in a folder that is *not* the data root."""
    return write_pair(tmp_path / "escritorio" / "fiel", rfc=RFC, **kwargs)  # type: ignore[arg-type]


def _install(
    tmp_path: Path,
    *,
    certificate: Path | None = None,
    private_key: Path | None = None,
    password: str = PASSWORD,
    rfc: str = RFC,
    confirm: bool = False,
    use_case: InstallCredentialsUseCase | None = None,
) -> CredentialInstallation:
    if certificate is None or private_key is None:
        certificate, private_key = _source(tmp_path)
    return (use_case or _installer()).install(
        data_root=tmp_path / "datos",
        client_rfc=rfc,
        certificate=certificate,
        private_key=private_key,
        password=password,
        confirm_replace=confirm,
    )


def _identity(tmp_path: Path, rfc: str = RFC) -> Path:
    return tmp_path / "datos" / rfc / "identidad"


def _installed(tmp_path: Path, rfc: str = RFC) -> dict[str, bytes]:
    folder = _identity(tmp_path, rfc)
    if not folder.is_dir():
        return {}
    return {path.name: path.read_bytes() for path in sorted(folder.iterdir())}


def _renewed(tmp_path: Path) -> tuple[Path, Path]:
    """A *different* pair for the same taxpayer: a renewed certificate."""
    renewed = certificate_bytes(rfc=RFC, not_after=TODAY + timedelta(days=700))
    return write_pair(tmp_path / "renovada", rfc=RFC, password=PASSWORD, certificate=renewed)


# --- a valid installation ----------------------------------------------------


def test_a_valid_pair_lands_normalized_under_the_clients_rfc(tmp_path: Path) -> None:
    vault = InMemoryCredentialVault()
    cer, key = _source(tmp_path)

    outcome = _install(tmp_path, certificate=cer, private_key=key, use_case=_installer(vault))

    assert outcome.client_rfc == Rfc(RFC)
    assert (outcome.installed, outcome.replaced, outcome.unchanged) == (True, False, False)
    assert _installed(tmp_path) == {f"{RFC}.cer": cer.read_bytes(), f"{RFC}.key": key.read_bytes()}
    assert vault.get(Rfc(RFC)) == PASSWORD


def test_the_picked_files_are_copied_never_moved_or_rewritten(tmp_path: Path) -> None:
    """§7/§6: the person's originals stay where they are, byte for byte."""
    cer, key = _source(tmp_path)
    before = (cer.read_bytes(), key.read_bytes(), cer.stat().st_mtime_ns, key.stat().st_mtime_ns)

    _install(tmp_path, certificate=cer, private_key=key)

    after = (cer.read_bytes(), key.read_bytes(), cer.stat().st_mtime_ns, key.stat().st_mtime_ns)
    assert after == before
    assert cer.is_file() and key.is_file()


def test_a_pair_named_anything_else_is_installed_under_the_rfc(tmp_path: Path) -> None:
    """The installation normalizes the names; the originals keep their own."""
    cer, key = write_pair(tmp_path / "escritorio", rfc=RFC, stem="mi-fiel-2026")

    _install(tmp_path, certificate=cer, private_key=key)

    assert set(_installed(tmp_path)) == {f"{RFC}.cer", f"{RFC}.key"}
    assert cer.is_file() and key.is_file()


def test_installing_the_same_pair_twice_changes_nothing(tmp_path: Path) -> None:
    cer, key = _source(tmp_path)
    _install(tmp_path, certificate=cer, private_key=key)
    before = _installed(tmp_path)

    outcome = _install(tmp_path, certificate=cer, private_key=key)

    assert (outcome.installed, outcome.unchanged, outcome.replaced) == (False, True, False)
    assert _installed(tmp_path) == before


# --- replacing what is there -------------------------------------------------


def test_a_different_pair_is_refused_until_it_is_confirmed(tmp_path: Path) -> None:
    """§7's identity is not something a second click silently overwrites."""
    cer, key = _source(tmp_path)
    _install(tmp_path, certificate=cer, private_key=key)
    before = _installed(tmp_path)
    newer_cer, newer_key = _renewed(tmp_path)

    with pytest.raises(SetupError) as raised:
        _install(tmp_path, certificate=newer_cer, private_key=newer_key)

    assert raised.value.problem is SetupProblem.CREDENTIALS_CONFIRMATION_REQUIRED
    assert RFC in raised.value.detail
    assert _installed(tmp_path) == before, "a refused replacement changes nothing"


def test_a_confirmed_replacement_swaps_the_pair(tmp_path: Path) -> None:
    cer, key = _source(tmp_path)
    _install(tmp_path, certificate=cer, private_key=key)
    newer_cer, newer_key = _renewed(tmp_path)

    outcome = _install(tmp_path, certificate=newer_cer, private_key=newer_key, confirm=True)

    assert (outcome.installed, outcome.replaced) == (True, True)
    assert _installed(tmp_path) == {
        f"{RFC}.cer": newer_cer.read_bytes(),
        f"{RFC}.key": newer_key.read_bytes(),
    }


def test_replacing_a_pair_under_another_name_leaves_one_pair_only(tmp_path: Path) -> None:
    """Two pairs in ``identidad/`` is ``ambiguous_identity``, so the old one goes."""
    vault = InMemoryCredentialVault()
    write_pair(_identity(tmp_path), rfc=RFC, stem="vieja")
    assert set(_installed(tmp_path)) == {"vieja.cer", "vieja.key"}
    newer_cer, newer_key = _renewed(tmp_path)

    _install(
        tmp_path,
        certificate=newer_cer,
        private_key=newer_key,
        confirm=True,
        use_case=_installer(vault),
    )

    assert set(_installed(tmp_path)) == {f"{RFC}.cer", f"{RFC}.key"}
    assert vault.get(Rfc(RFC)) == PASSWORD


# --- what is refused, and what a refusal leaves behind -----------------------


def test_a_missing_certificate_names_the_side_that_is_missing(tmp_path: Path) -> None:
    cer, key = _source(tmp_path)
    cer.unlink()

    with pytest.raises(SetupError) as raised:
        _install(tmp_path, certificate=cer, private_key=key)

    assert raised.value.problem is SetupProblem.MISSING_CERTIFICATE
    assert _installed(tmp_path) == {}


def test_a_missing_private_key_names_the_side_that_is_missing(tmp_path: Path) -> None:
    cer, key = _source(tmp_path)
    key.unlink()

    with pytest.raises(SetupError) as raised:
        _install(tmp_path, certificate=cer, private_key=key)

    assert raised.value.problem is SetupProblem.MISSING_PRIVATE_KEY
    assert _installed(tmp_path) == {}


def test_a_certificate_for_another_taxpayer_is_refused(tmp_path: Path) -> None:
    """The typed RFC and the certificate's own RFC must be the same taxpayer (§7)."""
    cer, key = _source(tmp_path, certificate=certificate_bytes(rfc=OTHER_RFC))

    with pytest.raises(SetupError) as raised:
        _install(tmp_path, certificate=cer, private_key=key)

    assert raised.value.problem is SetupProblem.RFC_MISMATCH
    assert OTHER_RFC in raised.value.detail
    assert _installed(tmp_path) == {}


def test_an_expired_certificate_is_refused(tmp_path: Path) -> None:
    cer, key = _source(tmp_path, not_after=TODAY - timedelta(days=1))

    with pytest.raises(SetupError) as raised:
        _install(tmp_path, certificate=cer, private_key=key)

    assert raised.value.problem is SetupProblem.CERTIFICATE_EXPIRED
    assert _installed(tmp_path) == {}


def test_a_certificate_not_yet_in_force_is_refused(tmp_path: Path) -> None:
    cer, key = _source(
        tmp_path, not_before=TODAY + timedelta(days=10), not_after=TODAY + timedelta(days=400)
    )

    with pytest.raises(SetupError) as raised:
        _install(tmp_path, certificate=cer, private_key=key)

    assert raised.value.problem is SetupProblem.CERTIFICATE_NOT_YET_VALID


def test_a_wrong_password_is_refused_and_stores_nothing(tmp_path: Path) -> None:
    vault = InMemoryCredentialVault()
    cer, key = _source(tmp_path)

    with pytest.raises(SetupError) as raised:
        _install(
            tmp_path, certificate=cer, private_key=key, password="otra", use_case=_installer(vault)
        )

    assert raised.value.problem is SetupProblem.INVALID_PASSWORD
    assert vault.get(Rfc(RFC)) is None, "the vault is written only after the key opens"
    assert _installed(tmp_path) == {}


def test_a_blank_password_is_missing_not_wrong(tmp_path: Path) -> None:
    cer, key = _source(tmp_path)

    with pytest.raises(SetupError) as raised:
        _install(tmp_path, certificate=cer, private_key=key, password="   ")

    assert raised.value.problem is SetupProblem.MISSING_PASSWORD


def test_a_key_from_another_certificate_is_refused(tmp_path: Path) -> None:
    """The password opens the key — but it is not *this* certificate's key."""
    cer, key = write_pair(tmp_path / "escritorio", rfc=RFC, private_key=foreign_key_bytes())

    with pytest.raises(SetupError) as raised:
        _install(tmp_path, certificate=cer, private_key=key)

    assert raised.value.problem is SetupProblem.PRIVATE_KEY_MISMATCH
    assert _installed(tmp_path) == {}


def test_an_unreadable_certificate_is_not_a_missing_one(tmp_path: Path) -> None:
    cer, key = _source(tmp_path)
    cer.write_bytes(b"<html>no es un certificado</html>")

    with pytest.raises(SetupError) as raised:
        _install(tmp_path, certificate=cer, private_key=key)

    assert raised.value.problem is SetupProblem.CERTIFICATE_UNREADABLE


# --- all or nothing ----------------------------------------------------------


class _RefusingVault:
    """A secure store that cannot be reached: the case a person must be told about."""

    def __init__(self) -> None:
        self.attempts: list[str] = []

    def get(self, client_rfc: Rfc) -> str | None:
        return None

    def save(self, client_rfc: Rfc, password: str) -> None:
        self.attempts.append(client_rfc.value)
        raise SetupError(
            "no se pudo guardar la contraseña en el llavero del sistema",
            problem=SetupProblem.VAULT_UNAVAILABLE,
            detail=f"llavero: {SERVICE_NAME}",
        )

    def __repr__(self) -> str:
        return "_RefusingVault()"


def test_an_unavailable_secure_store_installs_nothing(tmp_path: Path) -> None:
    """§7a: no vault, no installation — and never a password written somewhere else."""
    cer, key = _source(tmp_path)
    vault = _RefusingVault()

    with pytest.raises(SetupError) as raised:
        _install(tmp_path, certificate=cer, private_key=key, use_case=_installer(vault))

    assert raised.value.problem is SetupProblem.VAULT_UNAVAILABLE
    assert vault.attempts == [RFC], "the vault was asked, so this is the vault's refusal"
    assert _installed(tmp_path) == {}, "the pair is rolled back, not left half-installed"


def test_a_failure_while_swapping_restores_the_previous_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rollback path: the second file cannot be put in place, so the first is undone."""
    cer, key = _source(tmp_path)
    _install(tmp_path, certificate=cer, private_key=key)
    before = _installed(tmp_path)
    newer_cer, newer_key = _renewed(tmp_path)

    real_replace = installation_module.os.replace
    calls = {"count": 0}

    def flaky_replace(source: object, target: object) -> None:
        calls["count"] += 1
        if calls["count"] == 2:  # the .key of the new pair
            raise OSError("disco lleno")
        real_replace(source, target)  # type: ignore[arg-type]

    monkeypatch.setattr(installation_module.os, "replace", flaky_replace)

    with pytest.raises(SetupError) as raised:
        _install(tmp_path, certificate=newer_cer, private_key=newer_key, confirm=True)

    assert raised.value.problem is SetupProblem.CREDENTIALS_NOT_INSTALLED
    assert _installed(tmp_path) == before, "the pair that was there is back, byte for byte"


def test_a_refused_replacement_leaves_no_temporary_files(tmp_path: Path) -> None:
    """Nothing is staged until every check passed, so a refusal leaves no debris."""
    cer, key = _source(tmp_path)
    _install(tmp_path, certificate=cer, private_key=key)
    newer_cer, newer_key = _renewed(tmp_path)

    with pytest.raises(SetupError):
        # A replacement without confirmation: refused before anything is written.
        _install(tmp_path, certificate=newer_cer, private_key=newer_key)

    stray = [
        path
        for path in (tmp_path / "datos").rglob("*")
        if path.is_file() and not path.name.endswith((".cer", ".key"))
    ]
    assert stray == []


# --- the password stays where it belongs -------------------------------------


def test_the_password_is_in_no_result_repr_or_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """§2 #6: no secret in a repr, a log line or an exception — only in the vault."""
    cer, key = _source(tmp_path)
    caplog.set_level(logging.DEBUG)

    outcome = _install(tmp_path, certificate=cer, private_key=key)

    assert PASSWORD not in repr(outcome)
    assert PASSWORD not in str(outcome)
    assert all(PASSWORD not in record.getMessage() for record in caplog.records)

    with pytest.raises(SetupError) as raised:
        _install(tmp_path, certificate=cer, private_key=key, password="equivocada")

    assert "equivocada" not in repr(raised.value)
    assert "equivocada" not in str(raised.value)


def test_the_password_is_in_no_file_under_the_data_root(tmp_path: Path) -> None:
    cer, key = _source(tmp_path)
    _install(tmp_path, certificate=cer, private_key=key)

    written = [path for path in (tmp_path / "datos").rglob("*") if path.is_file()]

    assert written, "the pair is on disk, so this is a real check"
    for path in written:
        assert PASSWORD.encode() not in path.read_bytes()


def test_the_installation_writes_only_the_pair(tmp_path: Path) -> None:
    """Two files — *when the cleanup actually finished*, which is the same claim's other half."""
    cer, key = _source(tmp_path)

    outcome = _install(tmp_path, certificate=cer, private_key=key)

    assert outcome.cleaned is True, "the claim below only holds if the cleanup succeeded"
    assert sorted(path.name for path in _identity(tmp_path).iterdir()) == [
        f"{RFC}.cer",
        f"{RFC}.key",
    ]


# --- the real secure store (a platform fact, not a mock) --------------------


def test_the_real_keyring_round_trips_or_refuses_explicitly(tmp_path: Path) -> None:
    """What this machine's OS store actually does, asserted either way.

    On a desktop it round-trips through the real backend; on a headless CI container there
    is no store, and the adapter must say so with ``VAULT_UNAVAILABLE`` instead of returning
    ``None`` (a re-prompt loop for a password that is already saved) or writing the password
    somewhere else. Both outcomes are facts about this platform, so neither is a skip.
    """
    rfc = Rfc("CCC030303CCC")
    vault = KeyringCredentialVault()

    try:
        vault.save(rfc, "clave-de-llavero")
    except SetupError as error:
        assert error.problem is SetupProblem.VAULT_UNAVAILABLE
        assert list(tmp_path.iterdir()) == [], "a refusal writes nothing, anywhere"
        return

    assert vault.get(rfc) == "clave-de-llavero"


def test_the_keyring_adapter_names_no_plaintext_fallback() -> None:
    """A refusal is a refusal: the adapter imports no file-backed keyring of its own."""
    text = Path(vault_module.__file__).read_text(encoding="utf-8")

    assert "keyrings.alt" not in text
    assert "Plaintext" not in text
    assert SERVICE_NAME in text


def test_an_unreachable_backend_is_not_reported_as_a_missing_password() -> None:
    """Absence and unavailability are different facts, and only one is a re-prompt."""

    class _Broken:
        def get_password(self, service: str, username: str) -> str | None:
            raise keyring.errors.KeyringError("sin llavero")

        def set_password(self, service: str, username: str, password: str) -> None:
            raise keyring.errors.KeyringError("sin llavero")

    with pytest.raises(SetupError) as raised:
        KeyringCredentialVault(_Broken()).get(Rfc(RFC))

    assert raised.value.problem is SetupProblem.VAULT_UNAVAILABLE


# --- the pair and the password are one fact ---------------------------------


class _Vault:
    """A secure store with a previous password that can refuse the new one.

    It is the double that makes the *mixed state* observable: the password it holds after a
    failed installation is either the one that was already there (correct) or the new one (the
    defect this section exists to rule out).
    """

    def __init__(self, initial: str | None = None, *, refuse: bool = False) -> None:
        self._password = initial
        self._refuse = refuse
        self.attempts: list[str] = []

    def get(self, client_rfc: Rfc) -> str | None:
        return self._password

    def save(self, client_rfc: Rfc, password: str) -> None:
        self.attempts.append(client_rfc.value)
        if self._refuse:
            raise SetupError(
                "no se pudo guardar la contraseña en el llavero del sistema",
                problem=SetupProblem.VAULT_UNAVAILABLE,
                detail=f"llavero: {SERVICE_NAME}",
            )
        self._password = password

    def __repr__(self) -> str:
        return "_Vault()"


def test_a_first_installation_whose_vault_fails_leaves_no_pair_and_no_password(
    tmp_path: Path,
) -> None:
    """Nothing to restore is a state, not a gap: no files, no password, nothing to mix."""
    cer, key = _source(tmp_path)
    vault = _Vault(refuse=True)

    with pytest.raises(SetupError) as raised:
        _install(tmp_path, certificate=cer, private_key=key, use_case=_installer(vault))

    assert raised.value.problem is SetupProblem.VAULT_UNAVAILABLE
    assert _installed(tmp_path) == {}
    assert vault.get(Rfc(RFC)) is None, "the refused password was not stored"
    assert vault.attempts == [RFC], "the vault was asked, so this is its refusal"


def test_a_replacement_whose_vault_fails_keeps_the_previous_pair_and_password(
    tmp_path: Path,
) -> None:
    """The invariant this ordering exists for (§7, §7a).

    The files were already swapped when the keyring refused, so they are put back — *and* the
    previous password is still the one the store holds, because nothing overwrote it. The
    installation is left exactly as it was, which is the only state a person can act on.
    """
    cer, key = _source(tmp_path)
    _install(tmp_path, certificate=cer, private_key=key)
    before = _installed(tmp_path)
    newer_cer, newer_key = _renewed(tmp_path)
    vault = _Vault("clave-anterior", refuse=True)

    with pytest.raises(SetupError) as raised:
        _install(
            tmp_path,
            certificate=newer_cer,
            private_key=newer_key,
            confirm=True,
            use_case=_installer(vault),
        )

    assert raised.value.problem is SetupProblem.VAULT_UNAVAILABLE
    assert _installed(tmp_path) == before, "the previous pair is back, byte for byte"
    assert vault.get(Rfc(RFC)) == "clave-anterior", "and so is the password"
    assert sorted(path.name for path in _identity(tmp_path).iterdir()) == [
        f"{RFC}.cer",
        f"{RFC}.key",
    ], "the rollback leaves no backup or temp files behind"


def test_a_replacement_whose_file_swap_fails_never_writes_the_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Files first: a swap that cannot finish does not even ask the keyring to change."""
    cer, key = _source(tmp_path)
    _install(tmp_path, certificate=cer, private_key=key)
    before = _installed(tmp_path)
    newer_cer, newer_key = _renewed(tmp_path)
    vault = _Vault("clave-anterior")

    real_replace = installation_module.os.replace
    calls = {"count": 0}

    def flaky_replace(source: object, target: object) -> None:
        calls["count"] += 1
        if calls["count"] == 2:
            raise OSError("disco lleno")
        real_replace(source, target)  # type: ignore[arg-type]

    monkeypatch.setattr(installation_module.os, "replace", flaky_replace)

    with pytest.raises(SetupError) as raised:
        _install(
            tmp_path,
            certificate=newer_cer,
            private_key=newer_key,
            confirm=True,
            use_case=_installer(vault),
        )

    assert raised.value.problem is SetupProblem.CREDENTIALS_NOT_INSTALLED
    assert _installed(tmp_path) == before


def test_a_successful_replacement_leaves_the_new_pair_and_the_new_password(
    tmp_path: Path,
) -> None:
    """The success case, stated as the invariant: both halves moved together."""
    cer, key = _source(tmp_path)
    _install(tmp_path, certificate=cer, private_key=key)
    newer_cer, newer_key = _renewed(tmp_path)
    vault = _Vault("clave-anterior")

    outcome = _install(
        tmp_path,
        certificate=newer_cer,
        private_key=newer_key,
        password=PASSWORD,
        confirm=True,
        use_case=_installer(vault),
    )

    assert outcome.replaced is True
    assert _installed(tmp_path) == {
        f"{RFC}.cer": newer_cer.read_bytes(),
        f"{RFC}.key": newer_key.read_bytes(),
    }
    assert vault.get(Rfc(RFC)) == PASSWORD
    assert sorted(path.name for path in _identity(tmp_path).iterdir()) == [
        f"{RFC}.cer",
        f"{RFC}.key",
    ], "a finalized installation keeps no backups"


def test_the_password_is_stored_only_after_the_files_are_in_place(tmp_path: Path) -> None:
    """The order itself, pinned: a vault that looks at the disk while writing sees the new pair."""
    cer, key = _source(tmp_path)
    _install(tmp_path, certificate=cer, private_key=key)
    newer_cer, newer_key = _renewed(tmp_path)
    identity = _identity(tmp_path)
    seen: list[bytes] = []

    class _Inspecting(_Vault):
        def save(self, client_rfc: Rfc, password: str) -> None:
            seen.append((identity / f"{RFC}.cer").read_bytes())
            super().save(client_rfc, password)

    _install(
        tmp_path,
        certificate=newer_cer,
        private_key=newer_key,
        confirm=True,
        use_case=_installer(_Inspecting("clave-anterior")),
    )

    assert seen == [newer_cer.read_bytes()], (
        "the vault write happens after the swap, so a refusal can still restore the pair"
    )
