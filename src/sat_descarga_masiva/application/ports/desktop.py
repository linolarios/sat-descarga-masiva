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
    "ClientSummary",
    "CommandResult",
    "CredentialReadiness",
    "CredentialSummary",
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


class CredentialReadiness(StrEnum):
    """Whether a usable signing credential exists for the selected client.

    Three honest answers, because "we have not looked yet" is not "there is none":
    a surface that cannot tell ``UNKNOWN`` from ``NOT_READY`` would either hide a
    fixable configuration or claim a readiness it never checked.
    """

    READY = "ready"
    NOT_READY = "not_ready"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class ClientSummary:
    """The selected client, described by application facts only.

    ``rfc`` is ``None`` when the client is configured without one; ``None`` and
    ``""`` are different facts and the surface must not have to guess which it got.
    """

    name: str
    rfc: str | None = None


@dataclass(frozen=True)
class CredentialSummary:
    """The signing credential's readiness, with an optional reason.

    ``detail`` is presentation-safe: it explains a refusal without naming a file
    layout, a password, or a transport code.
    """

    readiness: CredentialReadiness
    detail: str | None = None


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


@dataclass(frozen=True)
class CommandResult:
    """The application's answer to one command: accepted, or refused with a reason.

    ``accepted`` is not "completed": P1 has no workflow behind the command, and a
    surface that showed "done" here would be inventing an outcome.
    """

    accepted: bool
    detail: str | None = None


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
