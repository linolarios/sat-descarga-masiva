"""The desktop surface's application port: state and operations, nothing drawn.

A second presentation surface (the desktop window of M6-DESKTOP-P1) needs exactly
what the CLI needs from the engine — *what is true* and *what may be asked* — and
neither surface needs the other's vocabulary. This port therefore carries a read
model (``AppState``) and a command surface (``AppCommand``/``CommandResult``) and
nothing else: no header text, no menu layout, no labels, no key bindings, no window
lifecycle, no terminal copy. AGENT.md §4 #6 keeps an adapter thin and §7b keeps copy
and widgets in the presentation layer, so the Spanish labels and the ``[D]``/``[S]``
keys live in ``desktop/index.html`` and in the adapter that reads them.

Three deliberate omissions:

- **Exit is not a command.** Closing the window is desktop lifecycle, decided by
  the adapter. An application asked to "exit" would be modelling something that is
  not its business, and it would give a presentation concern an application name.
- **No domain types.** ``rfc`` is a ``str`` here rather than the domain's ``Rfc``,
  so the port's dependency set stays stdlib-only and no adapter gains a reason to
  import the domain in order to draw a value.
- **No error taxonomy.** ``CommandResult.accepted`` is a boolean and ``detail`` is
  a short presentation-safe explanation ("the credential is not loaded"), because
  the four transport error codes are the *wire* contract (``contract.py``), not
  something the engine should learn to speak.

The state is **four facts, never one verdict**. ``ClientSummary`` says which
contributor is selected and where that identity came from; ``CredentialSummary``
says what the signing material is (``CredentialState``), whether a real SAT
authentication has been observed (``SatAuthentication``), and when the certificate
expires; ``AppState.persistence`` says whether the answer outlives the process. A
surface that collapsed them could invent a happy path out of four unrelated truths —
"the files exist" is not "the certificate is valid", and neither is "SAT accepted
this signature" (§7). No credential *material* ever crosses this port: no key, no
password, no vault reference, no certificate bytes.

``available_commands`` is enablement, not layout: it says which operations the
application can currently perform, and the adapter decides what — if anything — to
do about a command that is missing. Order is not a presentation decision either.

The provider is a ``Protocol`` rather than a base class so an implementation is a
plain object: the demo provider, a recording test double and (P2) a facade-backed
adapter all conform without inheriting anything.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol, runtime_checkable

__all__ = [
    "AppCommand",
    "AppState",
    "AppStateProvider",
    "AuthenticationObserver",
    "ClientSource",
    "ClientSummary",
    "CommandResult",
    "CredentialReadiness",
    "CredentialState",
    "CredentialSummary",
    "PersistenceScope",
    "SatAuthentication",
]


class AppCommand(StrEnum):
    """An application operation a surface may request. Semantic, never key-bound.

    The values are the wire names (``contract.py`` forwards them verbatim to
    JavaScript); the *labels* a person reads are the surface's business.
    """

    DOWNLOAD = "download_from_sat"
    PROCESS_PERIOD = "process_period"
    HISTORY = "history_and_status"
    VERIFY_SYSTEM = "verify_system"
    CONFIGURE = "configure"
    ACCOUNTS = "accounts"


class CredentialReadiness(StrEnum):
    """Whether a usable signing credential exists for the selected client.

    Three honest answers, because "we have not looked yet" is not "there is none":
    a surface that cannot tell ``UNKNOWN`` from ``NOT_READY`` would either hide a
    fixable configuration or claim a readiness it never checked.
    """

    READY = "ready"
    NOT_READY = "not_ready"
    UNKNOWN = "unknown"


class CredentialState(StrEnum):
    """What the signing material *is*, walked in §7's own order.

    The order is the order of the checks, and each answer names the next fix:

    1. the pair of files exists at all (``NOT_CONFIGURED``);
    2. the certificate is readable and belongs to this contributor
       (``CERTIFICATE_UNAVAILABLE``, ``CERTIFICATE_MISMATCH``);
    3. it is inside its own validity window (``CERTIFICATE_EXPIRED``,
       ``CERTIFICATE_NOT_YET_VALID``);
    4. and only then is the material *configured* — never "ready", which would be a
       claim about SAT (§7).

    ``ACCESS_ERROR`` is the filesystem refusing to be read (permissions, an
    unreadable folder) and ``UNKNOWN`` is "the probe could not answer" — a different
    fact from any of the above, and one a surface must not dress up as a status.
    """

    NOT_CONFIGURED = "not_configured"
    CONFIGURED = "configured"
    CERTIFICATE_EXPIRED = "certificate_expired"
    CERTIFICATE_NOT_YET_VALID = "certificate_not_yet_valid"
    CERTIFICATE_UNAVAILABLE = "certificate_unavailable"
    CERTIFICATE_MISMATCH = "certificate_mismatch"
    ACCESS_ERROR = "access_error"
    UNKNOWN = "unknown"


class SatAuthentication(StrEnum):
    """Whether a **real** SAT authentication has been observed for this launch.

    ``NOT_ATTEMPTED`` is the default and an honest one: a certificate in force is not
    an authenticated session, and a surface that showed a check mark for the former
    would be claiming something SAT never said (§7).
    """

    NOT_ATTEMPTED = "not_attempted"
    VERIFIED = "verified"
    FAILED = "failed"


class ClientSource(StrEnum):
    """Where the active contributor's identity came from.

    ``PROFILE`` is a persisted/onboarded ``ContributorProfile`` (§7a) and is the only
    source that carries a registered name; ``CERTIFICATE`` is the installation's own
    client folder, which names the RFC but not the fiscal name — so a surface must be
    able to show one without inventing the other.
    """

    PROFILE = "profile"
    CERTIFICATE = "certificate"


class PersistenceScope(StrEnum):
    """Whether this state outlives the process — a property of the *store*, not a fact.

    An in-memory installation remembers a taxpayer for one session; a persisted one
    remembers it after a restart. Both are honest, and a surface that could not tell
    them apart would promise durability it does not have.
    """

    SESSION = "session"
    PERSISTED = "persisted"


@dataclass(frozen=True)
class ClientSummary:
    """The selected client, described by application facts only.

    ``rfc`` is ``None`` when the client is configured without one; ``None`` and
    ``""`` are different facts and the surface must not have to guess which it got.
    ``name`` may be empty when only the certificate named this contributor: a
    registered name comes from the CSF, and no adapter may guess it.
    """

    name: str
    rfc: str | None = None
    source: ClientSource = ClientSource.PROFILE


@dataclass(frozen=True)
class CredentialSummary:
    """The signing credential's state, its authentication, and a safe reason.

    ``expires_on`` is an ISO date (``YYYY-MM-DD``) — the certificate's own
    ``not_valid_after``, so a person can act before it lapses. ``detail`` is
    presentation-safe: it explains a refusal without naming a file layout, a
    password, or a transport code.
    """

    state: CredentialState = CredentialState.UNKNOWN
    authentication: SatAuthentication = SatAuthentication.NOT_ATTEMPTED
    expires_on: str | None = None
    detail: str | None = None

    @property
    def readiness(self) -> CredentialReadiness:
        """The legacy three-answer verdict, derived — never stored, never invented.

        Only an observed SAT authentication is ``READY``; a state that already names
        a fault is ``NOT_READY``; anything else (configured but never tried, or not
        looked at) stays ``UNKNOWN``.
        """
        if self.authentication is SatAuthentication.VERIFIED:
            return CredentialReadiness.READY
        if self.state in _UNUSABLE_STATES:
            return CredentialReadiness.NOT_READY
        return CredentialReadiness.UNKNOWN


#: The states in which no signing can happen, whatever else is true (§7).
_UNUSABLE_STATES: frozenset[CredentialState] = frozenset(
    {
        CredentialState.NOT_CONFIGURED,
        CredentialState.CERTIFICATE_EXPIRED,
        CredentialState.CERTIFICATE_NOT_YET_VALID,
        CredentialState.CERTIFICATE_UNAVAILABLE,
        CredentialState.CERTIFICATE_MISMATCH,
        CredentialState.ACCESS_ERROR,
    }
)


@dataclass(frozen=True)
class AppState:
    """Everything a surface needs to draw itself honestly, and nothing more.

    A tuple — not a list — for ``available_commands``: state that a caller could
    mutate in place is state no other caller can trust.
    """

    ready: bool
    detail: str | None
    client: ClientSummary | None
    credentials: CredentialSummary
    available_commands: tuple[AppCommand, ...]
    persistence: PersistenceScope = PersistenceScope.SESSION


@dataclass(frozen=True)
class CommandResult:
    """The application's answer to one command: accepted, or refused with a reason.

    ``accepted`` is not "completed": P1 has no workflow behind the command, and a
    surface that showed "done" here would be inventing an outcome.
    """

    accepted: bool
    detail: str | None = None


class AuthenticationObserver(Protocol):
    """What the SAT boundary has actually answered, as of now.

    A read-only seam over a real authentication result: the adapter that talks to SAT
    records the outcome and a surface may ask for it. Nothing here can *create* a
    ``VERIFIED`` — only an authentication operation can, which is why the default
    implementation answers ``NOT_ATTEMPTED`` forever.
    """

    def sat_authentication(self) -> SatAuthentication: ...


@runtime_checkable
class AppStateProvider(Protocol):
    """The application as a surface sees it: read the state, ask for an operation.

    ``runtime_checkable`` so a composition root can assert that whatever it built
    is a provider at all; it checks the two verb names, not their signatures —
    those are the adapter's and mypy's job.

    Neither method takes or returns a presentation type, and neither can ask for a
    window to close: that is why a surface can be added without the engine
    learning that surfaces exist.
    """

    def app_state(self) -> AppState: ...

    def execute(self, command: AppCommand) -> CommandResult: ...
