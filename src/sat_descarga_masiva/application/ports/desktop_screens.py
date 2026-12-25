"""The desktop menu's screen port: what each screen may learn, and nothing drawn.

``desktop.py`` carries the *shell's* read model — is the application ready, which
client, which commands. That model answers the home screen and nothing else: it has
no notion of a period, a run, a verification or a configuration field, and teaching
it those would make every other surface carry the desktop menu's vocabulary.

This port is the second half: one screen at a time, in the menu's own terms.

- **Semantic, not presentational.** There is no Spanish label, no colour, no icon,
  no menu key and no widget in here. A ``Period`` is a year and a month; the page
  decides that it reads ``OCT 2026``. ``OperationProgress.stage`` is an identifier
  such as ``downloading``; the page decides what to write beside it. AGENT.md §4 #6
  keeps an adapter thin, and copy belongs to the presentation layer.
- **One generic pair of verbs.** ``query`` reads a screen, ``perform`` runs the one
  mock operation that screen offers. The wire surface stays two methods, so a new
  screen can never quietly widen the transport.
- **Results say they are simulated.** ``OperationResult.simulated`` is not a debug
  flag: with no SAT, credential or accounting wiring behind this surface, an
  outcome that did not say so would be a lie the page had no way to correct.

``ScreenView`` is a closed union of the five payloads. A surface that received an
open-ended mapping would start guessing at keys; a closed union makes the wrong
screen's data a type error rather than a blank panel.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable

__all__ = [
    "AccountRow",
    "AccountsView",
    "ConfigurationField",
    "ConfigurationView",
    "DownloadView",
    "ExportRecord",
    "FieldError",
    "HistoryRecord",
    "HistoryView",
    "MAX_YEAR",
    "MIN_YEAR",
    "OperationProgress",
    "OperationResult",
    "OperationStatus",
    "Period",
    "ProcessView",
    "ReadinessItem",
    "ScreenAction",
    "ScreenName",
    "ScreenOutcome",
    "ScreenProvider",
    "ScreenRequestError",
    "ScreenView",
    "VerificationCheck",
    "VerificationLevel",
    "VerificationView",
]


class ScreenName(StrEnum):
    """A menu screen, named for the activity it performs rather than for its key.

    The values are the wire names; ``[D]``/``[P]``/``[H]``/``[V]``/``[C]`` are the
    page's business and stay in ``desktop/index.html`` and ``desktop/screen_map.py``.
    """

    DOWNLOAD = "download"
    PROCESS = "process"
    HISTORY = "history"
    VERIFY = "verify"
    CONFIGURE = "configure"
    #: The chart-of-accounts authoring screen, ``[A]`` (§10a).
    ACCOUNTS = "accounts"


class ScreenAction(StrEnum):
    """The only things a screen may ask the application to do.

    ``RUN`` is one operation (a download, a processing pass, a check); ``SAVE`` is the
    configuration screen's write; ``CHOOSE`` is the configuration screen asking the *window* for
    a folder, and ``PICK`` the same screen asking it for a file; ``INSTALL`` is the credentials
    section's one write. Nothing else exists, because a screen that could ask for anything
    would be a transport with an opinion — and the two pickers are actions rather than new
    transport verbs so the WebView's public surface stays the seven methods it has always had.
    """

    RUN = "run"
    SAVE = "save"
    CHOOSE = "choose"
    PICK = "pick"
    INSTALL = "install"
    #: A *content* import that is neither settings nor credentials: the constancia and the
    #: chart of accounts. It validates before it writes, and the kind travels in ``values``
    #: exactly as ``PICK``'s does — one action, two artifacts, no new transport verb.
    IMPORT = "import"
    #: Write the role-complete, number-free chart skeleton (§10a/generate).
    GENERATE = "generate"


class OperationStatus(StrEnum):
    """Where one step of a simulated operation stands.

    ``EMPTY`` is a real outcome, not a degenerate success: a period with no work to
    do must be distinguishable from one that produced nothing by accident.
    """

    IDLE = "idle"
    RUNNING = "running"
    COMPLETED = "completed"
    EMPTY = "empty"
    FAILED = "failed"


class VerificationLevel(StrEnum):
    """The overall answer to "can this installation work right now?".

    ``DEGRADED`` exists so the surface can tell the truth without shouting: some
    checks passed and one did not, which is neither ready nor broken.
    """

    READY = "ready"
    DEGRADED = "degraded"
    FAILED = "failed"


class ScreenRequestError(ValueError):
    """The request names something this provider cannot answer.

    A missing record, a period outside the offered range: caller errors, not faults,
    so ``bridge.py`` maps them to ``INVALID_PARAMS`` instead of ``OPERATION_FAILED``.
    The message is for a developer; the wire carries only the code.
    """


#: The years a period may name. A wider range would let a typo look like data.
MIN_YEAR = 2000
MAX_YEAR = 2100

#: A year has twelve months; naming the number keeps the validator readable.
MONTHS_PER_YEAR = 12


@dataclass(frozen=True)
class Period:
    """One month of one year — the unit both download and processing work in.

    Validated on construction: a provider that handed out month ``13`` would push
    the mistake into the page, where it would read as a rendering bug.
    """

    year: int
    month: int

    def __post_init__(self) -> None:
        if not MIN_YEAR <= self.year <= MAX_YEAR:
            raise ValueError(f"period year {self.year} is outside {MIN_YEAR}..{MAX_YEAR}")
        if not 1 <= self.month <= MONTHS_PER_YEAR:
            raise ValueError(f"period month {self.month} is not a month")


@dataclass(frozen=True)
class OperationProgress:
    """One step of a simulated operation, in application terms.

    ``completed``/``total`` are both absent or both present: an indeterminate step
    (waiting on the SAT) has no honest ratio, and ``0/0`` would render as a full bar.
    """

    status: OperationStatus
    stage: str | None = None
    completed: int | None = None
    total: int | None = None

    def __post_init__(self) -> None:
        if (self.completed is None) != (self.total is None):
            raise ValueError("completed and total must be given together")
        if self.total is not None:
            if self.total < 1:
                raise ValueError(f"total {self.total} cannot be a count")
            if self.completed is None or not 0 <= self.completed <= self.total:
                raise ValueError(f"completed {self.completed} outside 0..{self.total}")


@dataclass(frozen=True)
class OperationResult:
    """What a simulated operation produced, and that it was a simulation.

    ``documents`` and ``packages`` are counts, not prose: the page composes the
    sentence. ``simulated`` is always ``True`` from the mock provider — the type
    allows ``False`` so a real provider can reuse it, and the surface shows the
    difference rather than assuming.
    """

    kind: str
    simulated: bool
    documents: int = 0
    packages: int = 0
    detail: str | None = None


@dataclass(frozen=True)
class DownloadView:
    """What the download screen may offer: periods to choose from, and whether it can run."""

    periods: tuple[Period, ...]
    available: bool
    detail: str | None = None


@dataclass(frozen=True)
class ProcessView:
    """What the processing screen may offer.

    ``blockers`` is the whole checklist, not just ``detail``'s first entry: a person fixes
    one prerequisite per visit, and a screen that revealed one missing file per attempt is
    the hidden-prerequisite defect this exists to remove. ``detail`` stays the first entry
    so every existing consumer keeps working.
    """

    periods: tuple[Period, ...]
    available: bool
    detail: str | None = None
    blockers: tuple[str, ...] = ()
    #: Roles the chart leaves unassigned (§10a/completeness): a partial chart does not block,
    #: but the page says how many and which, and points to ``[A]``.
    unassigned_roles: tuple[str, ...] = ()


@dataclass(frozen=True)
class AccountRow:
    """One role of the chart and the account a person typed for it (``""`` = unassigned)."""

    role: str
    account: str

    @property
    def assigned(self) -> bool:
        return bool(self.account.strip())


@dataclass(frozen=True)
class AccountsView:
    """The chart-of-accounts screen (§10a): its state, version and one row per role.

    ``status`` is a code — ``sin_catalogo`` (no file), ``borrador`` (some role unassigned) or
    ``completo`` — and the words belong to the page. ``mapping_version`` is ``None`` while
    there is no file. ``detail`` carries a code when the screen cannot be offered at all
    (no taxpayer) or the saved file cannot be read (``mapping_unavailable``).
    """

    status: str
    mapping_version: str | None
    rows: tuple[AccountRow, ...]
    detail: str | None = None

    @property
    def unassigned_roles(self) -> tuple[str, ...]:
        return tuple(row.role for row in self.rows if not row.assigned)

    @property
    def unassigned_count(self) -> int:
        return len(self.unassigned_roles)


@dataclass(frozen=True)
class ExportRecord:
    """One report a period's run produced, and whether its file is still there.

    Named, never pathed (B5): a page may say *which* file, never *where* on this machine.
    The name is M4/M5's own convention, which is deterministic per taxpayer and period —
    so the same taxpayer's second run of a month overwrites the first run's file. That is
    why ``generated_by_this_run`` exists and ``present`` is read from the directory: an
    artifact from an earlier attempt is listed (the file is there, and the user can still
    open it) but a run that did not write it never claims it.
    """

    kind: str
    file_name: str
    present: bool
    generated_by_this_run: bool = False


@dataclass(frozen=True)
class HistoryRecord:
    """One recorded run, as the history screen lists and opens it.

    ``outcome`` is an ``OperationStatus`` rather than free text so the list can be
    styled without parsing a sentence. ``client_rfc`` and the two instants are the run's
    own (§7): a list that named no taxpayer, or no time, would be a list of months
    rather than a record of what this application did.
    """

    run_id: str
    period: Period
    outcome: OperationStatus
    documents: int = 0
    packages: int = 0
    detail: str | None = None
    client_rfc: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    exports: tuple[ExportRecord, ...] = ()


@dataclass(frozen=True)
class HistoryView:
    """The run list, and optionally one record opened out of it."""

    records: tuple[HistoryRecord, ...]
    record: HistoryRecord | None = None
    detail: str | None = None


@dataclass(frozen=True)
class VerificationCheck:
    """One named check: an identifier, whether it passed, and a safe explanation."""

    check: str
    ok: bool
    detail: str | None = None


@dataclass(frozen=True)
class VerificationView:
    """The verification answers, one per check, with the overall level."""

    level: VerificationLevel
    checks: tuple[VerificationCheck, ...]
    detail: str | None = None


@dataclass(frozen=True)
class ConfigurationField:
    """One value, identified semantically; the page owns its label and input type.

    ``value`` is presentation-safe by construction: a folder is named, never pathed (B5), and
    no field ever carries a host path, a key, a password or a token.

    ``options`` is what makes a field a *choice* rather than free text, and it is empty
    for every field that is. The one field that carries it is ``cliente``: the RFC names
    a client folder, so the RFCs this installation holds are the only values that can be
    a selection, and a page that offered a text box instead would invite a name no
    folder answers to. The values stay semantic identifiers — the page decides how to
    draw a dropdown, and in which words.

    ``read_only`` says the value is *reported*, not offered: the data folder is chosen
    through the window's own picker and the régimen comes from the constancia, so a page
    that let a person type either would be inviting a value the application cannot honour.
    A read-only field is never submitted back.

    Three attributes exist for the credentials section, and each removes a guess the page would
    otherwise have to make:

    - ``secret`` marks a value the page must draw masked (a password). Its ``value`` is always
      empty — the application never reads a password back to a page — and the page owns the
      show/hide control, because that is a widget concern, not a policy one.
    - ``action`` names the picker a field is filled by (``folder``, ``certificate``,
      ``private_key``); the page draws one "choose…" button and sends the action back verbatim.
      Empty means "typed, not picked".
    - ``group`` names the *submission* a field belongs to. The configuration screen carries two
      forms over one panel: ``configuracion`` (stored settings) and ``credenciales`` (the FIEL
      installation). The page sends only the group the button it drew belongs to, and the
      provider refuses to treat one group's value as the other's.
    """

    field: str
    value: str
    options: tuple[str, ...] = ()
    read_only: bool = False
    secret: bool = False
    action: str = ""
    group: str = "configuracion"


@dataclass(frozen=True)
class ReadinessItem:
    """One prerequisite of the accountant's setup, as a code and whether it holds.

    Codes only — ``contribuyente``, ``fiel``, ``csf``, ``regimen``, ``catalogo`` — because
    the words belong to the page (§4 #6). ``detail`` explains a *failed* item in the same
    coded vocabulary the rest of the screen uses.
    """

    item: str
    ready: bool
    detail: str | None = None


@dataclass(frozen=True)
class ConfigurationView:
    """The configuration screen's current values, in presentation order.

    ``readiness`` is what makes ``[C]`` the first step rather than a form: five
    prerequisites, each answered from the installation's actual state, so the accountant
    can see what remains instead of discovering it by attempting an operation.
    """

    fields: tuple[ConfigurationField, ...]
    readiness: tuple[ReadinessItem, ...] = ()
    #: Codes a *field* cannot express and a person still needs, e.g. where the password will
    #: come from (``password_source_file`` / ``password_source_keyring``). Codes, never values:
    #: the secret itself never leaves the provider.
    hints: tuple[str, ...] = ()


@dataclass(frozen=True)
class FieldError:
    """Why one submitted value was refused. A reason code, not a sentence."""

    field: str
    reason: str


@dataclass(frozen=True)
class ScreenOutcome:
    """The answer to one action: what was accepted, what was refused, what follows.

    ``accepted`` is about the *request*, not about the world: a simulated run that
    ended in ``FAILED`` was still accepted and still returns the stages that led
    there, because a surface that showed nothing on failure would have nothing to
    explain.

    ``view`` is the screen re-read after the action, so a page needs one round trip
    to show the new state and cannot show a stale one by forgetting the second call.
    """

    accepted: bool
    detail: str | None = None
    stages: tuple[OperationProgress, ...] = ()
    result: OperationResult | None = None
    errors: tuple[FieldError, ...] = ()
    view: ScreenView | None = None

    def __post_init__(self) -> None:
        if self.errors and self.accepted:
            raise ValueError("a refused request cannot also be accepted")


#: The five payloads, closed: a screen's data always has exactly one shape.
ScreenView = (
    DownloadView | ProcessView | HistoryView | VerificationView | ConfigurationView | AccountsView
)


@runtime_checkable
class ScreenProvider(Protocol):
    """The application as one menu screen sees it: read this screen, act on this screen.

    ``runtime_checkable`` for the composition root's sake (it checks the two verb
    names, not their signatures — those are the adapter's and mypy's job).

    ``query`` takes an optional ``period`` (download/process) and an optional
    ``record`` (history detail); ``perform`` takes an optional ``period`` and the
    submitted ``values`` (configuration save). Every argument is optional because a
    screen that needs none must not have to invent one.
    """

    def query(
        self,
        screen: ScreenName,
        *,
        period: Period | None = None,
        record: str | None = None,
    ) -> ScreenView: ...

    def perform(  # noqa: PLR0913 (each optional argument is a distinct wire input)
        self,
        screen: ScreenName,
        action: ScreenAction,
        *,
        period: Period | None = None,
        values: Mapping[str, str] | None = None,
        desde: date | None = None,
        hasta: date | None = None,
    ) -> ScreenOutcome: ...
