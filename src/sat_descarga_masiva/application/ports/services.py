"""Ports for cross-cutting collaborators."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Protocol

from sat_descarga_masiva.domain.model.credentials import SigningIdentity
from sat_descarga_masiva.domain.model.value_objects import Rfc


class Clock(Protocol):
    def now(self) -> datetime: ...


class BackoffStrategy(Protocol):
    def delay(self, attempt: int) -> timedelta: ...


class Sleeper(Protocol):
    """Abstracts the wait so the application never calls time.sleep (AGENT.md §3)."""

    def sleep(self, duration: timedelta) -> None: ...


class HttpResponse(Protocol):
    @property
    def status(self) -> int: ...
    @property
    def body(self) -> bytes: ...


class HttpClient(Protocol):
    def post(self, url: str, headers: dict[str, str], body: bytes) -> HttpResponse: ...


class FielLoader(Protocol):
    def load(self, cer: bytes, key: bytes, password: str) -> SigningIdentity: ...


class ClientFielResolver(Protocol):
    """A client **name** → its usable signing identity, or a ``SetupError`` (§7).

    The application asks by name and never learns the ``identidad/`` layout, so no
    filesystem type crosses the boundary. ``SetupError`` is raised (rather than a
    sentinel returned) because every refusal has a different fix and the copy that
    names it belongs to the presentation layer.
    """

    def resolve(self, client: str) -> SigningIdentity: ...


class CredentialVault(Protocol):
    """Resolves the FIEL password for a client (§6/§7a). Never leaks in repr/logs.

    ``None`` means the vault answered and holds no password for that RFC. A vault
    that cannot be *queried* raises ``SetupError`` instead: absence and
    unavailability are different facts with different fixes, and conflating them
    would re-prompt for a password that is already stored.
    """

    def get(self, client_rfc: Rfc) -> str | None: ...
    def save(self, client_rfc: Rfc, password: str) -> None: ...
