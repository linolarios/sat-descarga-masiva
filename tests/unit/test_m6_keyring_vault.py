"""CLI-4B: the FIEL password lives in the OS keyring, behind the vault port (§6, §7a, §2 #6).

The port carries one distinction that matters: ``None`` means *the vault answered
and holds no password*. An unavailable or locked keyring is a different fact with
a different fix, so it raises ``SetupProblem.VAULT_UNAVAILABLE`` and is never
translated into ``None`` — doing that would send a user into a re-prompt loop for a
password that is already saved.

Two consequences shape this suite:

- the backend is injected, because the platform keyring on a headless machine is a
  SecretService backend that blocks or raises the moment it is touched, and a test
  must never reach a real one;
- the adapter resolves its default backend **lazily**, so merely importing or
  constructing the vault cannot open a session on a machine that has no keyring.

The fake records the calls but never the password, so a failing assertion cannot
print the secret it was asked to store.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from keyring.errors import KeyringLocked, NoKeyringError, PasswordSetError

import sat_descarga_masiva
from sat_descarga_masiva.application.setup import SetupError, SetupProblem
from sat_descarga_masiva.domain.model.value_objects import Rfc
from sat_descarga_masiva.infrastructure.credentials import vault as vault_module
from sat_descarga_masiva.infrastructure.credentials.vault import (
    SERVICE_NAME,
    KeyringCredentialVault,
)

SERVICE = "sat-descarga-masiva"
RFC = Rfc("AAA010101AAA")
OTHER_RFC = Rfc("BBB020202BBB")

_SRC_ROOT = Path(sat_descarga_masiva.__file__ or "").parent


class FakeBackend:
    """The two calls the adapter makes, with no keyring and no D-Bus behind them."""

    def __init__(self, error: Exception | None = None) -> None:
        self.stored: dict[tuple[str, str], str] = {}
        self.error = error
        self.calls: list[tuple[str, str, str]] = []

    def get_password(self, service_name: str, username: str) -> str | None:
        self.calls.append(("get", service_name, username))
        if self.error is not None:
            raise self.error
        return self.stored.get((service_name, username))

    def set_password(self, service_name: str, username: str, password: str) -> None:
        self.calls.append(("set", service_name, username))
        if self.error is not None:
            raise self.error
        self.stored[(service_name, username)] = password


# --- the round trip ----------------------------------------------------------


def test_save_then_get_round_trips_through_the_backend() -> None:
    backend = FakeBackend()
    vault = KeyringCredentialVault(backend=backend)

    vault.save(RFC, "s3cret")

    assert vault.get(RFC) == "s3cret"
    assert backend.calls == [
        ("set", SERVICE, "AAA010101AAA"),
        ("get", SERVICE, "AAA010101AAA"),
    ]


def test_the_service_namespace_is_pinned() -> None:
    # Renaming it orphans every password already stored under the old name.
    assert SERVICE_NAME == SERVICE


def test_the_username_is_the_normalized_rfc() -> None:
    backend = FakeBackend()

    KeyringCredentialVault(backend=backend).save(Rfc("aaa010101aaa"), "s3cret")

    # A case-sensitive key would make a stored password look absent.
    assert backend.calls == [("set", SERVICE, "AAA010101AAA")]


def test_an_absent_password_is_none_without_raising() -> None:
    # The vault answered: this client simply has no password yet.
    assert KeyringCredentialVault(backend=FakeBackend()).get(RFC) is None


def test_two_clients_never_share_a_password() -> None:
    vault = KeyringCredentialVault(backend=FakeBackend())

    vault.save(RFC, "uno")
    vault.save(OTHER_RFC, "dos")

    assert (vault.get(RFC), vault.get(OTHER_RFC)) == ("uno", "dos")


# --- failure is not absence --------------------------------------------------


@pytest.mark.parametrize("error", [NoKeyringError("no backend"), KeyringLocked("locked")])
def test_a_read_failure_is_a_setup_problem_not_an_absent_password(error: Exception) -> None:
    vault = KeyringCredentialVault(backend=FakeBackend(error=error))

    with pytest.raises(SetupError) as caught:
        vault.get(RFC)

    assert caught.value.problem is SetupProblem.VAULT_UNAVAILABLE
    assert caught.value.__cause__ is error


@pytest.mark.parametrize("error", [PasswordSetError("denied"), NoKeyringError("no backend")])
def test_a_write_failure_is_a_setup_problem(error: Exception) -> None:
    vault = KeyringCredentialVault(backend=FakeBackend(error=error))

    with pytest.raises(SetupError) as caught:
        vault.save(RFC, "s3cret")

    assert caught.value.problem is SetupProblem.VAULT_UNAVAILABLE
    assert caught.value.__cause__ is error


def test_an_unavailable_keyring_at_first_use_is_a_setup_problem(monkeypatch) -> None:
    def unavailable():
        raise NoKeyringError("no backend")

    monkeypatch.setattr(vault_module.keyring, "get_keyring", unavailable)

    with pytest.raises(SetupError) as caught:
        KeyringCredentialVault().get(RFC)

    assert caught.value.problem is SetupProblem.VAULT_UNAVAILABLE


# --- secrets -----------------------------------------------------------------


def test_the_failure_never_echoes_the_password() -> None:
    sentinel = "secreto-centinela"
    vault = KeyringCredentialVault(backend=FakeBackend(error=NoKeyringError(sentinel)))

    with pytest.raises(SetupError) as caught:
        vault.save(RFC, sentinel)

    for text in (str(caught.value), repr(caught.value), caught.value.detail):
        assert sentinel not in text


def test_the_backend_message_never_becomes_the_detail() -> None:
    # The runtime twin of the raise-site guard: `detail` is authored, not borrowed.
    vault = KeyringCredentialVault(backend=FakeBackend(error=KeyringLocked("mensaje-del-backend")))

    with pytest.raises(SetupError) as caught:
        vault.get(RFC)

    assert caught.value.detail == f"llavero: {SERVICE}"
    assert "mensaje-del-backend" not in str(caught.value)


def test_the_vault_repr_shows_the_service_and_no_secret() -> None:
    vault = KeyringCredentialVault(backend=FakeBackend())

    assert repr(vault) == f"KeyringCredentialVault(service={SERVICE!r})"

    vault.save(RFC, "supersecretvalue")

    assert "supersecretvalue" not in repr(vault)
    assert "supersecretvalue" not in str(vault)


def test_the_vault_never_logs_or_prints() -> None:
    tree = ast.parse(Path(vault_module.__file__).read_text(encoding="utf-8"))
    imported = {
        node.module.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    } | {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    printed = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "print"
    ]

    assert "logging" not in imported
    assert printed == []


# --- hermeticity -------------------------------------------------------------


def test_an_injected_backend_never_touches_the_platform_keyring(monkeypatch) -> None:
    def explode():
        raise AssertionError("the platform keyring must not be resolved")

    monkeypatch.setattr(vault_module.keyring, "get_keyring", explode)
    vault = KeyringCredentialVault(backend=FakeBackend())

    vault.save(RFC, "s3cret")

    assert vault.get(RFC) == "s3cret"


def test_the_default_backend_is_resolved_lazily(monkeypatch) -> None:
    backend = FakeBackend()
    resolutions: list[str] = []

    def resolve():
        resolutions.append("resolved")
        return backend

    monkeypatch.setattr(vault_module.keyring, "get_keyring", resolve)

    vault = KeyringCredentialVault()
    assert resolutions == []  # constructing the vault opens nothing

    vault.get(RFC)
    vault.get(RFC)

    assert resolutions == ["resolved"]  # resolved on first use, then cached


# --- boundaries --------------------------------------------------------------


def _import_roots() -> dict[str, set[str]]:
    """Every module in the package, with the roots it imports."""
    roots: dict[str, set[str]] = {}
    for path in sorted(_SRC_ROOT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                names.add(node.module.split(".")[0])
        roots[path.relative_to(_SRC_ROOT).as_posix()] = names
    return roots


def test_the_keyring_library_is_imported_only_under_infrastructure() -> None:
    roots = _import_roots()

    offenders = [
        path
        for path, names in roots.items()
        if "keyring" in names and not path.startswith("infrastructure/")
    ]

    assert offenders == []
    # Non-vacuity: the adapter is the importer, so this guard scans something real.
    assert "keyring" in roots["infrastructure/credentials/vault.py"]
