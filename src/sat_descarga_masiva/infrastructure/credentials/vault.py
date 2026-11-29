"""CredentialVault adapters: the OS keyring for real runs, memory for tests (§6/§7a/§10).

``SERVICE_NAME`` is the keyring namespace and the RFC is the key, so a rename
would orphan every password already saved — it is pinned by a test rather than
left to a convention.

``KeyringCredentialVault`` holds one distinction the port does not make explicit:
``None`` means *the vault answered and holds no password*; a keyring that cannot
be reached (no backend, a locked collection, a refused write) raises
``SetupError(problem=VAULT_UNAVAILABLE)``. Reporting that as ``None`` would send a
user into a re-prompt loop for a password that is already saved.

The backend is resolved on **first use**, not in ``__init__``, so importing or
constructing the vault never opens a keyring session on a machine that has none,
and a flow that needs no password keeps working there.

The backend error travels as ``__cause__``, so a traceback keeps its provenance.
``detail`` is authored here — the service name — and never the backend's own text,
which can quote what we handed it.
"""

from __future__ import annotations

from typing import Protocol

import keyring

from sat_descarga_masiva.application.setup import SetupError, SetupProblem
from sat_descarga_masiva.domain.model.value_objects import Rfc

SERVICE_NAME = "sat-descarga-masiva"
"""Stable keyring namespace: changing it orphans every stored password."""


class _KeyringBackend(Protocol):
    """The two keyring calls this adapter makes — nothing else is needed.

    Named ``service`` to match ``keyring.backend.KeyringBackend`` exactly, so a
    real backend satisfies this structurally and no ABC has to be impersonated.
    """

    def get_password(self, service: str, username: str) -> str | None: ...
    def set_password(self, service: str, username: str, password: str) -> None: ...


class InMemoryCredentialVault:
    """Implements application.ports.services.CredentialVault; keeps passwords out of repr."""

    def __init__(self) -> None:
        self._passwords: dict[str, str] = {}

    def save(self, client_rfc: Rfc, password: str) -> None:
        self._passwords[client_rfc.value] = password

    def get(self, client_rfc: Rfc) -> str | None:
        return self._passwords.get(client_rfc.value)

    def __repr__(self) -> str:
        return "InMemoryCredentialVault()"


class KeyringCredentialVault:
    """Implements application.ports.services.CredentialVault over the OS keyring."""

    def __init__(self, backend: _KeyringBackend | None = None) -> None:
        self._backend = backend

    def get(self, client_rfc: Rfc) -> str | None:
        try:
            return self._resolve().get_password(SERVICE_NAME, client_rfc.value)
        except keyring.errors.KeyringError as error:
            raise SetupError(
                "no se pudo leer la contraseña del llavero del sistema",
                problem=SetupProblem.VAULT_UNAVAILABLE,
                detail=f"llavero: {SERVICE_NAME}",
            ) from error

    def save(self, client_rfc: Rfc, password: str) -> None:
        try:
            self._resolve().set_password(SERVICE_NAME, client_rfc.value, password)
        except keyring.errors.KeyringError as error:
            raise SetupError(
                "no se pudo guardar la contraseña en el llavero del sistema",
                problem=SetupProblem.VAULT_UNAVAILABLE,
                detail=f"llavero: {SERVICE_NAME}",
            ) from error

    def _resolve(self) -> _KeyringBackend:
        if self._backend is None:
            self._backend = keyring.get_keyring()
        return self._backend

    def __repr__(self) -> str:  # never the backend's repr, never a password
        return f"KeyringCredentialVault(service={SERVICE_NAME!r})"
