"""What the installation's FIEL material *is* — read without ever touching the key.

The header has to say something true about the signing credential, and the one thing
it must never do is ask for a password to draw a status line (B5, §7). So this probe
walks the same §7 preflight that ``ClientFielResolver`` walks, in the same order, and
**stops before the vault**: the pair, the certificate's own RFC, its validity window.
The private key is never opened, never decrypted and never returned; a caller cannot
obtain a secret from here because there is no path in this module that produces one.

Three deliberate omissions:

- **No ``SigningIdentity``.** An identity means the key opened, which means a
  password was read — a rendering concern does not get to spend that.
- **No "authenticated".** Certificates in force are not SAT sessions; that fact comes
  from the boundary that actually logs in (``AuthenticationObserver``), never here.
- **No copy in Spanish.** The state names the fact; the surface owns the words.

``read_certificate`` and the layout helpers are reused rather than re-derived, so this
module cannot disagree with the resolver about what "expired" or "not DER" means.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sat_descarga_masiva.application.ports.desktop import CredentialState
from sat_descarga_masiva.application.ports.services import Clock
from sat_descarga_masiva.application.setup import SetupError, SetupProblem
from sat_descarga_masiva.domain.model.value_objects import Rfc
from sat_descarga_masiva.infrastructure.client_layout import resolve_client, resolve_fiel_pair
from sat_descarga_masiva.infrastructure.credentials.fiel import read_certificate

__all__ = ["FielStatus", "FielStatusProbe"]


@dataclass(frozen=True)
class FielStatus:
    """One credential answer: what it is, whose it is, and when it lapses.

    ``expires_on`` is the certificate's own ``not_valid_after`` — the only date this
    probe will ever publish — and is ``None`` whenever the certificate could not be
    read. ``holder_rfc`` is the certificate's subject RFC, which is *not* published to
    any surface; it exists so a mismatch can be reported as a mismatch.
    """

    state: CredentialState
    holder_rfc: str | None = None
    expires_on: str | None = None


#: ``SetupProblem`` → the state a header can render, one entry per fact §7 distinguishes.
_STATES: dict[SetupProblem, CredentialState] = {
    SetupProblem.CLIENT_NOT_FOUND: CredentialState.NOT_CONFIGURED,
    SetupProblem.NO_CLIENTS: CredentialState.NOT_CONFIGURED,
    SetupProblem.MISSING_CERTIFICATE: CredentialState.NOT_CONFIGURED,
    SetupProblem.MISSING_PRIVATE_KEY: CredentialState.NOT_CONFIGURED,
    SetupProblem.CERTIFICATE_UNREADABLE: CredentialState.CERTIFICATE_UNAVAILABLE,
    SetupProblem.PRIVATE_KEY_UNREADABLE: CredentialState.CERTIFICATE_UNAVAILABLE,
    SetupProblem.CERTIFICATE_EXPIRED: CredentialState.CERTIFICATE_EXPIRED,
    SetupProblem.CERTIFICATE_NOT_YET_VALID: CredentialState.CERTIFICATE_NOT_YET_VALID,
    SetupProblem.RFC_MISMATCH: CredentialState.CERTIFICATE_MISMATCH,
}


class FielStatusProbe:
    """Reads one client's certificate facts. No vault, no key, no identity."""

    def __init__(self, *, data_root: Path, clock: Clock) -> None:
        self._data_root = data_root
        self._clock = clock

    def status(self, client: str) -> FielStatus:
        """The credential's state for ``client`` (a folder name under the data root).

        Every ``SetupError`` the layout and the certificate parser can raise becomes a
        state, so an installation that is merely misconfigured is reported as that and
        never as a broken surface. An ``OSError`` that escapes them is the filesystem
        refusing to answer — a different fix from every state above.
        """
        try:
            paths = resolve_client(self._data_root, client)
            cer_path, _key_path = resolve_fiel_pair(paths)
            cer = cer_path.read_bytes()
            facts = read_certificate(cer)
            state = self._window_state(facts.not_valid_before, facts.not_valid_after)
            self._ensure_holder(paths.root.name, facts.rfc)
            return FielStatus(
                state=state,
                holder_rfc=facts.rfc.value,
                expires_on=facts.not_valid_after.date().isoformat(),
            )
        except SetupError as error:
            return FielStatus(state=_STATES.get(error.problem, CredentialState.UNKNOWN))
        except OSError:
            return FielStatus(state=CredentialState.ACCESS_ERROR)

    def _window_state(self, not_before: datetime, not_after: datetime) -> CredentialState:
        """In force, still to come, or over — inclusive bounds, as RFC 5280 has them."""
        now = self._clock.now()
        now = now if now.tzinfo is not None else now.replace(tzinfo=UTC)
        if now < not_before:
            return CredentialState.CERTIFICATE_NOT_YET_VALID
        if now > not_after:
            return CredentialState.CERTIFICATE_EXPIRED
        return CredentialState.CONFIGURED

    def _ensure_holder(self, folder_name: str, certificate_rfc: Rfc) -> None:
        """The folder is named by an RFC and the certificate must agree (§7).

        Raised rather than returned so the caller's single ``except`` reports it like
        every other §7 refusal, and so a foreign certificate can never be presented as
        this contributor's.
        """
        try:
            expected = Rfc(folder_name)
        except ValueError as error:
            raise SetupError(
                "la carpeta del cliente no se llama como su RFC",
                problem=SetupProblem.RFC_MISMATCH,
            ) from error
        if certificate_rfc != expected:
            raise SetupError(
                "el RFC del certificado no corresponde a la carpeta del cliente",
                problem=SetupProblem.RFC_MISMATCH,
            )
