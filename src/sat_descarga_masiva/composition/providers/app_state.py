"""The production read model: what this installation actually holds, never a stand-in.

``DemoAppStateProvider`` answers with the P0 mock's facts — a name a designer drew and a
``LISTA`` nobody checked. This provider answers with the contributor the *application*
has and the credential the *installation* holds, and where it cannot answer it says so.

Four sources, all of them existing infrastructure:

- **the installation's client folders** (``client_layout``, §7): the RFC-named
  directories under the data root are the taxpayers this machine can act for. Nothing
  else is enumerated, and a folder whose name is not an RFC is not a contributor.
- **the persisted ``ContributorProfile``** (``ContributorProfileRepository``, §7a): the
  registered fiscal name. It is the *only* source of a name — a certificate names an
  RFC, not a razón social, and guessing one is how a header starts lying.
- **the certificate itself** (``FielStatusProbe``): whether the pair exists, whether the
  certificate is readable, whose it is, and when it lapses. No password is read.
- **the SAT boundary** (``AuthenticationObserver``): only a real authentication can make
  the credential ``READY``. This build wires ``NOT_ATTEMPTED``, because nothing here has
  authenticated against SAT yet, and the header says exactly that.

The selection is the existing one, not a new one: the ``cliente`` field the
Configuración screen already persists, falling back to the only client folder when the
installation holds exactly one. No account-management subsystem, no second config file.

A failure to read any of it is an answer too: ``state_unavailable``, an explicitly
unknown credential, and no client — never the last good state, and never demo data.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from sat_descarga_masiva.application.ports.desktop import (
    AppCommand,
    AppState,
    AuthenticationObserver,
    ClientSource,
    ClientSummary,
    CommandResult,
    CredentialState,
    CredentialSummary,
    PersistenceScope,
    SatAuthentication,
)
from sat_descarga_masiva.application.ports.persistence import ContributorProfileRepository
from sat_descarga_masiva.application.ports.services import Clock
from sat_descarga_masiva.domain.model.value_objects import Rfc
from sat_descarga_masiva.infrastructure.client_layout import discover_clients
from sat_descarga_masiva.infrastructure.credentials.fiel_status import FielStatusProbe

__all__ = ["NEVER_AUTHENTICATED", "RealAppStateProvider"]

#: What a surface may print as a *reason* it has no contributor (§7b owns the words).
NO_TAXPAYER: str = "no_taxpayer"
AMBIGUOUS_TAXPAYER: str = "ambiguous_taxpayer"
STATE_UNAVAILABLE: str = "state_unavailable"


class _NeverAuthenticated:
    """The honest default: this launch has not asked SAT for a session, so nothing is claimed."""

    def sat_authentication(self) -> SatAuthentication:
        return SatAuthentication.NOT_ATTEMPTED


#: One shared instance — the answer is a constant, so an instance per read would be noise.
NEVER_AUTHENTICATED: AuthenticationObserver = _NeverAuthenticated()


class RealAppStateProvider:
    """The application's own facts, read on every call and never cached into a lie.

    Immutable inputs only: the collaborators are read on each ``app_state``, so a
    profile that arrives (onboarding), a client the Configuración screen selects, or a
    certificate that expires are all reflected the next time the header asks. Nothing
    here polls; the surface decides when to ask.
    """

    def __init__(  # noqa: PLR0913 (each argument is one boundary or one input)
        self,
        *,
        profiles: ContributorProfileRepository,
        clock: Clock,
        data_root: Path | None = None,
        selected: Callable[[], str | None] | None = None,
        persistence: PersistenceScope = PersistenceScope.SESSION,
        authentication: AuthenticationObserver = NEVER_AUTHENTICATED,
        commands: tuple[AppCommand, ...] = tuple(AppCommand),
    ) -> None:
        self._profiles = profiles
        self._clock = clock
        self._data_root = data_root
        self._selected = selected
        self._persistence = persistence
        self._authentication = authentication
        self._commands = commands

    # --- the read model -------------------------------------------------------

    def app_state(self) -> AppState:
        """One honest snapshot. A read that fails is a state, never an exception."""
        try:
            client, credentials, detail = self._read()
        except Exception:  # a surface is not a stack trace (§7b), and never a stale truth
            return self._unavailable()
        return AppState(
            ready=True,
            detail=detail,
            client=client,
            credentials=credentials,
            available_commands=self._commands,
            persistence=self._persistence,
        )

    def execute(self, command: AppCommand) -> CommandResult:
        """The menu's answer: handed over, or not offered. Never an outcome (§9b)."""
        if command not in self._commands:
            # Spanish, because this line is read by a person on the status line: the
            # catalogue's codes stay in the catalogue (§7b keeps the words in the surface,
            # and this one is the provider's own refusal, not a diagnostic).
            return CommandResult(accepted=False, detail="COMANDO NO DISPONIBLE")
        return CommandResult(accepted=True)

    # --- resolution -----------------------------------------------------------

    def _read(self) -> tuple[ClientSummary | None, CredentialSummary, str | None]:
        """Three facts from three sources: who, which credential, and why not."""
        folders = self._taxpayers()
        chosen = self._choose(folders)
        if chosen is None:
            # No contributor selected: the credential of nobody is not configured, and the
            # reason travels as a code because the words belong to the surface.
            detail = AMBIGUOUS_TAXPAYER if len(folders) > 1 else NO_TAXPAYER
            return None, CredentialSummary(state=CredentialState.NOT_CONFIGURED), detail
        return self._client(chosen), self._credentials(chosen), None

    def _taxpayers(self) -> tuple[str, ...]:
        """The RFC-named client folders this installation holds, if it holds any."""
        if self._data_root is None:
            return ()
        return tuple(name for name in discover_clients(self._data_root) if _is_rfc(name))

    def _choose(self, folders: tuple[str, ...]) -> str | None:
        """The selected client, or the only one there is — never a guess among many."""
        wanted = self._selected() if self._selected is not None else None
        if wanted is not None and wanted in folders:
            return wanted
        if len(folders) == 1:
            return folders[0]
        return None

    def _client(self, folder: str) -> ClientSummary:
        """The folder names the RFC; only a stored profile names the contributor."""
        rfc = Rfc(folder)
        record = self._profiles.latest(rfc)
        if record is None:
            return ClientSummary(name="", rfc=rfc.value, source=ClientSource.CERTIFICATE)
        return ClientSummary(name=record.profile.nombre, rfc=rfc.value, source=ClientSource.PROFILE)

    def _credentials(self, folder: str) -> CredentialSummary:
        """The certificate's facts plus what SAT has actually said, if anything."""
        if self._data_root is None:
            return CredentialSummary(state=CredentialState.NOT_CONFIGURED)
        status = FielStatusProbe(data_root=self._data_root, clock=self._clock).status(folder)
        return CredentialSummary(
            state=status.state,
            authentication=self._authentication.sat_authentication(),
            expires_on=status.expires_on,
        )

    def _unavailable(self) -> AppState:
        """The read failed. Say so, and claim nothing about anyone's credentials."""
        return AppState(
            ready=False,
            detail=STATE_UNAVAILABLE,
            client=None,
            credentials=CredentialSummary(state=CredentialState.UNKNOWN),
            available_commands=self._commands,
            persistence=self._persistence,
        )


def _is_rfc(name: str) -> bool:
    """A client folder is a contributor only when its name is a well-formed RFC."""
    try:
        Rfc(name)
    except ValueError:
        return False
    return True
