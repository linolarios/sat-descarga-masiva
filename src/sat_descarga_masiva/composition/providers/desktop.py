"""The desktop menu's real provider: real use cases, doubles only at the edges.

This module is `composition`'s, and that is the point: it is the one layer allowed to
name a use case, a gateway and a policy (B1 keeps ``desktop/`` port-only), and it hands
back nothing but the ``ScreenProvider`` abstraction. The menu above it cannot tell
whether the SAT gateway behind it is scripted or live — it never asks.

What is real here:

- ``[D]`` runs ``ExecuteDownloadUseCase`` — the same orchestration the CLI runs, with the
  same partitioning, polling, error mapping and progress reporting.
- ``[P]`` runs ``ExecuteProcessUseCase`` over the committed demo package: onboarding (§7a),
  package ingestion (§6), the fiscal stage (§7) and accounting (§8), in that order, and reports
  the ``PipelineRun`` it persisted. The provider dispatches that one call and copies what came
  back; it sequences no stage and classifies no exception.
- ``[H]`` reads the ``RequestRepository`` the run itself wrote.
- ``[V]`` probes the credential source and the local settings, and loads no key.
- ``[C]`` reads and writes the settings store, refusing anything it cannot validate.
- **every screen acts for the taxpayer ``[C]`` selects.** The active RFC is resolved on
  each request from the settings and the client folders (``_active``), so the header and the
  five screens cannot name different taxpayers, and a switch needs no restart. A launch
  with no installation to read (``--demo``, a test) keeps the session client it was built
  with.

The Process flow's inputs are the demo's own committed assets (``composition.demo_assets``) and
its chart of accounts is the demo's own versioned mapping (``composition.demo_mapping``). Both
are synthetic and both are real inputs: the constancia goes through pypdf, the package through
the zip extractor, the CFDI through satcfdi and the document through the posting gate — no stage
is stubbed, and the accounts it books are ``demo-1``'s.

What is a double, and only at a true external boundary:

- the **SAT gateway** (``ScriptedSatGateway``): no socket, no live network, deterministic
  answers. P2 swaps this single argument for the ``satcfdi`` gateway and nothing above
  it changes.
- the **sleeper** (``NoopSleeper``): the flow must not wait in real time.
- the **credential source** (``ScriptedCredentialSource``): a signing identity without a
  keyring and without a FIEL file.

Nothing here fakes a *use case*, a repository, or a result: a screen that showed an outcome
this module invented would be the one thing this milestone forbids.
"""

from __future__ import annotations

import calendar
import os
import shutil
import sqlite3
import tempfile
import threading
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final, cast

from sat_descarga_masiva.application.policies.backoff import ExponentialBackoff, PollingPolicy
from sat_descarga_masiva.application.policies.extraction import ExtractionPolicy
from sat_descarga_masiva.application.ports.desktop_progress import (
    OperationReport,
    ProgressSnapshot,
    StageCount,
)
from sat_descarga_masiva.application.ports.desktop_screens import (
    ConfigurationField,
    ConfigurationView,
    DownloadView,
    ExportRecord,
    FieldError,
    HistoryRecord,
    HistoryView,
    OperationStatus,
    Period,
    ProcessView,
    ScreenAction,
    ScreenName,
    ScreenOutcome,
    ScreenProvider,
    ScreenRequestError,
    ScreenView,
    VerificationCheck,
    VerificationLevel,
    VerificationView,
)
from sat_descarga_masiva.application.ports.ledger_query import LedgerQuery
from sat_descarga_masiva.application.ports.persistence import (
    ContributorProfileRepository,
    CsfArtifactRepository,
    DocumentRepository,
    JournalEntryStore,
    PipelineRunRepository,
    ReviewFlagStore,
)
from sat_descarga_masiva.application.ports.progress import (
    Activity,
    UnitProgress,
)
from sat_descarga_masiva.application.ports.services import Clock
from sat_descarga_masiva.application.ports.transactions import UnitOfWork
from sat_descarga_masiva.application.use_cases.execute_accounting import ExecuteAccountingUseCase
from sat_descarga_masiva.application.use_cases.execute_download import ExecuteDownloadUseCase
from sat_descarga_masiva.application.use_cases.export_period import ExecuteExportUseCase
from sat_descarga_masiva.application.use_cases.generate_diot import GenerateDiotUseCase
from sat_descarga_masiva.application.use_cases.ingest_downloaded_package import (
    IngestDownloadedPackageUseCase,
)
from sat_descarga_masiva.application.use_cases.onboard_contributor import OnboardContributorUseCase
from sat_descarga_masiva.application.use_cases.process_client import (
    DIOT_STAGE,
    EXPORT_STAGE,
    INGESTION_STAGE,
    PARSED_COUNT,
    ExecuteProcessUseCase,
)
from sat_descarga_masiva.application.use_cases.process_documents import (
    STAGE as FISCAL_STAGE,
)
from sat_descarga_masiva.application.use_cases.process_documents import ProcessDocumentsUseCase
from sat_descarga_masiva.composition import demo_assets
from sat_descarga_masiva.composition.demo_assets import DemoAssets
from sat_descarga_masiva.composition.demo_mapping import DemoMappingProvider
from sat_descarga_masiva.composition.providers.app_state import NO_TAXPAYER
from sat_descarga_masiva.contabilidad.roles import AccountRole
from sat_descarga_masiva.contabilidad.rules.posting import SUPPORTED_RULES
from sat_descarga_masiva.contabilidad.validator import PostingEligibilityValidator
from sat_descarga_masiva.diot.obligation import DiotObligation, diot_obligation
from sat_descarga_masiva.diot.profiles.diot_2025 import DIOT_2025
from sat_descarga_masiva.diot.projection import diot_file_name
from sat_descarga_masiva.domain.enums.catalog import (
    Direction,
    DocumentStatus,
    RequestType,
    ServiceType,
)
from sat_descarga_masiva.domain.enums.request_state import RequestState
from sat_descarga_masiva.domain.enums.sat_status import SatStatusCode
from sat_descarga_masiva.domain.errors import (
    AuthenticationError,
    SatRequestFailedError,
    SatTimeoutError,
    UnexpectedSatResponseError,
)
from sat_descarga_masiva.domain.model.credentials import SigningIdentity
from sat_descarga_masiva.domain.model.ledger import JobStatus
from sat_descarga_masiva.domain.model.pipeline_run import PipelineFlow, PipelineRun, process_run_id
from sat_descarga_masiva.domain.model.query import DownloadQuery
from sat_descarga_masiva.domain.model.results import (
    DownloadOutcome,
    Package,
    SubmitResult,
    VerificationResult,
)
from sat_descarga_masiva.domain.model.source import sha256_hex
from sat_descarga_masiva.domain.model.token import AccessToken
from sat_descarga_masiva.domain.model.value_objects import DateRange, PackageId, RequestId, Rfc
from sat_descarga_masiva.export.workbook import workbook_file_name
from sat_descarga_masiva.fiscal.onboarding import resolve_contributor_profile
from sat_descarga_masiva.fiscal.projection import project_document
from sat_descarga_masiva.infrastructure.client_layout import known_clients, select_client
from sat_descarga_masiva.infrastructure.csf.pdf_parser import PdfCsfParser
from sat_descarga_masiva.infrastructure.export.xlsx_workbook import OpenpyxlWorkbookWriter
from sat_descarga_masiva.infrastructure.fiscal.satcfdi_fiscal_parser import SatcfdiFiscalParser
from sat_descarga_masiva.infrastructure.fiscal.satcfdi_signature_verifier import (
    SatcfdiSignatureVerifier,
)
from sat_descarga_masiva.infrastructure.output.filesystem_output import FilesystemOutputSink
from sat_descarga_masiva.infrastructure.persistence.memory import (
    InMemoryContributorProfileRepository,
    InMemoryCsfArtifactRepository,
    InMemoryDocumentRepository,
    InMemoryJournalEntryStore,
    InMemoryLedgerQuery,
    InMemoryPipelineRunRepository,
    InMemoryReviewFlagStore,
    InMemoryUnitOfWork,
)
from sat_descarga_masiva.infrastructure.persistence.sqlite import (
    SqliteContributorProfileRepository,
    SqliteCsfArtifactRepository,
    SqliteDocumentRepository,
    SqliteJournalEntryStore,
    SqliteLedgerQuery,
    SqlitePipelineRunRepository,
    SqliteReviewFlagStore,
    open_database,
)
from sat_descarga_masiva.infrastructure.persistence.transactions import SqliteUnitOfWork
from sat_descarga_masiva.infrastructure.sat.extract.extractor import SafeZipExtractor
from sat_descarga_masiva.infrastructure.source.csf_sink import FilesystemCsfArtifactSink
from sat_descarga_masiva.infrastructure.source.extracted_reader import (
    FilesystemExtractedXmlReader,
)
from sat_descarga_masiva.infrastructure.source.filesystem_sink import FilesystemSourceArtifactSink

__all__ = [
    "DEMO_CLIENT",
    "DEMO_RFC",
    "DesktopScreenProvider",
    "InMemoryRequestRepository",
    "NoopSleeper",
    "OperationState",
    "ScriptedCredentialSource",
    "ScriptedSatGateway",
    "SettingsStore",
    "SourceWorkspace",
    "build_screen_provider",
]

#: The client the shell's read model already shows, and the synthetic RFC the demo runs
#: under. A real RFC is public data (it is printed on every invoice), never a secret.
DEMO_CLIENT: Final[str] = "ACME SA DE CV"
DEMO_RFC: Final[str] = "AAA010101AAA"

#: The periods the picker offers: the month of the pinned design instant and the two
#: before it. Fixed so a demo does not drift with the calendar.
DEMO_PERIODS: Final[tuple[Period, ...]] = (Period(2026, 11), Period(2026, 10), Period(2026, 9))

#: "Resolve the demo's assets" — distinct from ``None``, which a caller passes to mean
#: "this installation has none" (the honest answer ``[P]`` and ``[V]`` must be able to give).
_RESOLVE_ASSETS: Final[object] = object()


# --- the external boundaries, doubled ---------------------------------------


class ScriptedCredentialSource:
    """A signing identity with no keyring and no file: the credential boundary.

    ``resolve`` is the whole surface the application needs from a credential source, so
    a test identity satisfies the same ``SigningIdentity`` protocol a FIEL does. Nothing
    secret is stored here — ``cer_base64`` is a placeholder and ``sign`` returns a
    constant — which is what makes B5 easy to hold on the screens that read this.
    """

    def __init__(self, rfc: str = DEMO_RFC) -> None:
        self._rfc = rfc
        self.resolved = 0

    def resolve(self, client: str) -> SigningIdentity:
        self.resolved += 1
        return _Identity(self._rfc)

    def can_resolve(self, client: str) -> bool:
        """The readiness probe: can this source answer at all? No key is read."""
        return bool(client.strip())


@dataclass(frozen=True)
class _Identity:
    """The smallest honest ``SigningIdentity``: three members, no key material."""

    rfc: str

    @property
    def cer_base64(self) -> str:
        return "test-identity"

    def sign(self, data: bytes) -> bytes:
        return b"signature"


class NoopSleeper:
    """The sleeper boundary: the polling policy still decides, this just never waits."""

    def __init__(self) -> None:
        self.sleeps: list[timedelta] = []

    def sleep(self, duration: timedelta) -> None:
        self.sleeps.append(duration)


class FixedClock:
    """A clock that only moves when the test moves it, so a run is reproducible."""

    def __init__(self) -> None:
        self._now = datetime(2026, 11, 28, 10, 24)

    def now(self) -> datetime:
        return self._now

    def advance(self, delta: timedelta) -> None:
        self._now += delta


#: A fixed, well-formed request id: the scripted gateway must answer what a real SAT
#: response answers, and a request id is a UUID there.
SCRIPTED_REQUEST_ID: Final[str] = "4e80345d-917f-40bb-a98f-4a73939353c5"


class ScriptedSatGateway:
    """All four SAT ports, answered from a script: the network boundary.

    Answers are popped per verification call, so a partitioned range can be scripted
    step by step and the same scenario replayed byte for byte. ``requests_seen`` is the
    proof that the real use case reached this boundary — a screen that never ran the
    flow would leave it empty.
    """

    def __init__(
        self,
        *replies: tuple[RequestState, str, tuple[str, ...]],
        submit_code: str = "5000",
    ) -> None:
        self._replies = list(replies)
        self._submit_code = submit_code
        self.authentications = 0
        self.submissions = 0
        self.verifications = 0
        self.downloaded: list[PackageId] = []
        self.requests_seen: list[DownloadQuery] = []

    def authenticate(self, identity: SigningIdentity) -> AccessToken:
        self.authentications += 1
        issued = datetime(2026, 11, 28, 10, 24)
        return AccessToken("scripted-token", issued, issued + timedelta(minutes=5))

    def request(self, query: DownloadQuery, token: AccessToken) -> SubmitResult:
        self.submissions += 1
        self.requests_seen.append(query)
        return SubmitResult(RequestId(SCRIPTED_REQUEST_ID), SatStatusCode(self._submit_code), "ok")

    def verify(self, request_id: RequestId, rfc: Rfc, token: AccessToken) -> VerificationResult:
        self.verifications += 1
        if not self._replies:
            return VerificationResult(
                RequestState.COMPLETED, SatStatusCode("5004"), mensaje="sin documentos"
            )
        state, code, packages = self._replies.pop(0)
        return VerificationResult(
            state,
            SatStatusCode(code),
            ids_paquetes=tuple(PackageId(name) for name in packages),
        )

    def download(self, package_id: PackageId, rfc: Rfc, token: AccessToken) -> Package:
        self.downloaded.append(package_id)
        return Package(package_id, b"<cfdi:Comprobante/>")


class InMemoryRequestRepository:
    """The ``RequestRepository`` port over a list: the persistence boundary.

    It is the real port and the real contract — only the storage is in memory, which is
    what makes ``[H]`` show what the run actually saved rather than a scripted list.
    """

    def __init__(self) -> None:
        self._saved: list[RequestId] = []
        self._lock = threading.Lock()

    def save(self, request_id: RequestId) -> None:
        with self._lock:
            if request_id not in self._saved:
                self._saved.append(request_id)

    def get(self, request_id: RequestId) -> RequestId | None:
        with self._lock:
            return request_id if request_id in self._saved else None

    def all(self) -> tuple[RequestId, ...]:
        with self._lock:
            return tuple(self._saved)


class SourceWorkspace:
    """One launch's retained originals, and the single owner that removes them.

    The Process flow keeps what it read: the constancia, the raw package and the extracted
    XML. In the desktop demo all three are *derived* from the committed assets of this
    build, so a launch that ends may remove the directory that holds them — nothing in it
    is data a person created. What a person *did* create is the settings store, and this
    class never touches it: the store's path is supplied separately, and no code here ever
    removes anything but its own directory.

    That distinction is why there are two ways in:

    - ``create()`` makes a fresh directory and owns it: ``close()`` removes it.
    - ``at(path)`` borrows one (a test's ``tmp_path``, an operator's own directory):
      ``close()`` leaves it exactly as it found it, because a directory this object did
      not create is not this object's to delete.

    Lifecycle: built once per launch → written into while the surface runs → ``close()``
    after the surface's loop returns, on the normal path and on the exceptional one (the
    composition root closes it in a ``finally``). ``close()`` is idempotent and reports
    whether the directory is gone, so a caller can assert the cleanup instead of trusting
    it. It deliberately does *not* remove anything while a worker is alive; that ordering
    belongs to ``DesktopScreenProvider.close``, which drains the operation first.
    """

    def __init__(self, path: Path, *, owned: bool) -> None:
        self._path = path
        self._owned = owned
        self._lock = threading.Lock()
        self._closed = False

    @classmethod
    def create(cls, *, prefix: str = "sat-desktop-source-") -> SourceWorkspace:
        """A directory this launch owns: the desktop entry point's case."""
        return cls(Path(tempfile.mkdtemp(prefix=prefix)), owned=True)

    @classmethod
    def at(cls, path: Path) -> SourceWorkspace:
        """A directory the caller owns and keeps (a test, an operator)."""
        return cls(path, owned=False)

    @property
    def path(self) -> Path:
        return self._path

    @property
    def owned(self) -> bool:
        """Whether ``close()`` will remove this directory."""
        return self._owned

    def close(self) -> bool:
        """Remove the directory if this object created it. ``True`` when nothing remains."""
        if not self._owned:
            return True
        with self._lock:
            shutil.rmtree(self._path, ignore_errors=True)
            self._closed = not self._path.exists()
            return self._closed

    def __enter__(self) -> SourceWorkspace:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class OperationState:
    """The one operation in flight: a reporter the use case calls, a snapshot a page reads.

    Two protocols, one object, because they describe the same fact from two sides. The
    use case pushes (``waiting``/``units_completed``); the page pulls (``snapshot``).
    Everything is behind one lock so a poll can never see half an update, and
    ``sequence`` only ever increases so a late poller can tell stale from current.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._operation: str | None = None
        self._running = False
        self._activity: str | None = None
        self._completed: int | None = None
        self._total: int | None = None
        self._sequence = 0
        self._report: OperationReport | None = None

    # --- ProgressReporter (called by the real use case) ----------------------

    def waiting(self, activity: Activity) -> None:
        with self._lock:
            self._activity = activity.value
            self._completed = self._total = None
            self._sequence += 1

    def units_completed(self, progress: UnitProgress) -> None:
        with self._lock:
            self._activity = None
            self._completed = progress.completed
            self._total = progress.total
            self._sequence += 1

    # --- ProgressChannel (read by the surface) ------------------------------

    def snapshot(self) -> ProgressSnapshot:
        with self._lock:
            return ProgressSnapshot(
                operation=self._operation,
                running=self._running,
                activity=self._activity,
                completed=self._completed,
                total=self._total,
                sequence=self._sequence,
            )

    @property
    def report(self) -> OperationReport | None:
        with self._lock:
            return self._report

    @property
    def running(self) -> bool:
        with self._lock:
            return self._running

    # --- the operation's own lifecycle --------------------------------------

    def begin(self, operation: str) -> bool:
        """Claim the single slot. ``False`` means one is already running."""
        with self._lock:
            if self._running:
                return False
            self._operation = operation
            self._running = True
            self._activity = None
            self._completed = self._total = None
            self._report = None
            self._sequence += 1
            return True

    def finish(self, report: OperationReport) -> None:
        with self._lock:
            self._running = False
            self._activity = None
            self._completed = self._total = None
            self._report = report
            self._sequence += 1


class SettingsStore:
    """The configuration screen's store: validated values, kept in a file when it has one.

    It is a file so that a save is a *write* rather than a dict assignment — the screen
    must be able to say "saved" and mean it — and it lives in a caller-supplied
    directory so offline mode writes into a temporary one (the filesystem boundary) and
    nothing reaches a user's real configuration.

    Three properties the screen's honesty depends on:

    - **Durability is what the store has, not what the screen wishes.** A store built with
      a path reads that file at construction and says ``saved`` when it saves; a store with
      no path keeps the values in memory and says ``saved_for_session``. Composition gives
      the desktop launch the installation's own file, and only a launch with no
      installation at all falls back to memory.
    - **A refused submission changes nothing.** Validation runs first, then the write,
      then the in-memory update — so a store that cannot write refuses instead of
      diverging from its own file.
    - **A file it did not write is read tolerantly.** Unknown lines and values its own
      ``save`` would refuse are ignored, and the default holds that field: a hand-edited
      or truncated file degrades to defaults rather than to a broken screen.
    - **``cliente`` is a selection, not free text.** Given ``clients`` — the taxpayer
      folders this installation holds — the field accepts only a name that is one of
      them, so a saved value always names a folder this application can act for, and a
      stale one is refused with ``unknown_client`` instead of being kept as a hope.
    """

    #: The fields a person may edit, in the order the screen shows them.
    FIELDS: Final[tuple[str, ...]] = ("cliente", "carpeta_descargas", "ejercicio", "regimen")

    #: The field that *is* the taxpayer selection: its value is one of this installation's
    #: client folders, so it is the one field whose value is checked against the disk.
    CLIENT_FIELD: Final[str] = "cliente"

    #: Fields a save may not leave empty.
    REQUIRED: Final[tuple[str, ...]] = ("cliente", "carpeta_descargas")

    #: Longer than this is refused rather than truncated.
    MAX_LENGTH: Final[int] = 40

    #: The one field that is a folder *name* rather than free text (B5): a save may name a
    #: relative folder, never a host path, a home directory or a traversal.
    PATH_FIELD: Final[str] = "carpeta_descargas"

    #: The field a refusal about the submission itself is reported under, so a page can
    #: render it above the form instead of guessing which input is to blame.
    FORM_FIELD: Final[str] = "configuracion"

    def __init__(
        self, path: Path | None = None, *, clients: Callable[[], tuple[str, ...]] | None = None
    ) -> None:
        self._lock = threading.Lock()
        self._path = path
        #: The taxpayer folders, *asked* on every read rather than remembered: a folder
        #: created while the window is open becomes a choice the next read offers, and a
        #: saved selection is judged against the disk as it is now.
        self._clients = clients
        self._values: dict[str, str] = {
            "cliente": DEMO_CLIENT,
            "carpeta_descargas": "descargas",
            "ejercicio": "2026",
            "regimen": "GENERAL",
        }
        self._load()

    @property
    def durable(self) -> bool:
        """Whether a save outlives this process — a fact about the store, not a promise.

        The screen's confirmation is built from this, so a store with no file says
        ``saved_for_session`` and means it: there is no way to print "guardado" for a
        value that will be forgotten when the window closes.
        """
        return self._path is not None

    def _load(self) -> None:
        """The values a previous launch saved, over the defaults, field by field.

        Tolerant on purpose: a person may have edited this file, and a line this build
        does not recognise is not a reason to refuse to start. The same applies to a value
        its own ``save`` would have refused — a corrupted ``cliente=../..`` falls back to
        the default instead of putting the store in a state it could never have written.
        Defaults are the floor, so a missing field is never an empty field.
        """
        if self._path is None:
            return
        try:
            text = self._path.read_text(encoding="utf-8")
        except OSError:
            return
        for line in text.splitlines():
            name, separator, value = line.partition("=")
            field = name.strip()
            if not separator or field not in self._values:
                continue
            candidate = value.strip()
            if self._refusals(field, candidate):
                continue
            self._values[field] = candidate

    def values(self) -> dict[str, str]:
        with self._lock:
            return dict(self._values)

    def complete(self) -> bool:
        """Every required field holds something — the readiness check, not a copy check."""
        with self._lock:
            return all(self._values.get(name, "").strip() for name in self.REQUIRED)

    def writable(self) -> bool:
        """Can a save land? Answered by *looking*, never by creating anything.

        The probe is a question, and a question that left a directory behind would make
        ``[V]`` a write. So it walks up to the nearest existing ancestor and asks whether
        that is writable; a store with no path answers for its own memory.
        """
        if self._path is None:
            return True
        parent = self._path.parent
        while not parent.exists():
            if parent == parent.parent:
                return False
            parent = parent.parent
        return parent.is_dir() and os.access(parent, os.W_OK)

    def view(self) -> ConfigurationView:
        """The current values, and the choices a value may be picked from.

        ``options`` is filled for ``cliente`` and empty everywhere else, so the page draws
        one dropdown and three text boxes without being told which is which by name.

        A ``cliente`` no folder answers to is drawn as *nothing chosen*, not as a value: the
        dropdown's first entry is the empty one, and a selection whose folder has since been
        deleted must not sit in the form looking like a choice a person can act on.
        ``values`` keeps saying what the file says; the form says what this installation can
        actually do.
        """
        with self._lock:
            values = dict(self._values)
        choices = self._known()
        if self.CLIENT_FIELD in values and choices and values[self.CLIENT_FIELD] not in choices:
            values[self.CLIENT_FIELD] = ""
        return ConfigurationView(
            fields=tuple(
                ConfigurationField(
                    field=name,
                    value=values[name],
                    options=choices if name == self.CLIENT_FIELD else (),
                )
                for name in self.FIELDS
            )
        )

    def save(self, submitted: Mapping[str, str]) -> tuple[FieldError, ...]:
        """Validate every field, then store — never partially.

        Returns the refusals (empty when it saved). An invalid submission changes
        nothing, which is the property the screen's "guardado" message depends on.
        """
        errors: list[FieldError] = []
        cleaned: dict[str, str] = {}
        for name, text in submitted.items():
            if name not in self._values:
                errors.append(FieldError(field=name, reason="unknown_field"))
                continue
            errors.extend(self._refusals(name, text))
            stripped = text.strip()
            if len(stripped) <= self.MAX_LENGTH:
                cleaned[name] = stripped
        if not submitted:
            # An empty form is not a save: accepting it would let the page print
            # "guardado" for a form nobody filled in.
            errors.append(FieldError(field=self.FORM_FIELD, reason="no_values"))
        if errors:
            return tuple(errors)
        with self._lock:
            values = dict(self._values)
        values.update(cleaned)
        if self._path is not None:
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                body = "\n".join(f"{name}={values[name]}" for name in self.FIELDS)
                self._path.write_text(body + "\n", encoding="utf-8")
            except OSError:
                return (FieldError(field=self.FORM_FIELD, reason="storage_unavailable"),)
        with self._lock:
            self._values.update(cleaned)
        return ()

    def _refusals(self, name: str, text: str) -> list[FieldError]:
        """The reasons one submitted value cannot be stored, in a fixed order."""
        stripped = text.strip()
        if name == self.CLIENT_FIELD and self._clients is not None:
            return self._client_refusals(stripped)
        if not stripped and name in self.REQUIRED:
            return [FieldError(field=name, reason="required")]
        if len(stripped) > self.MAX_LENGTH:
            return [FieldError(field=name, reason="too_long")]
        if name == self.PATH_FIELD:
            reason = self._path_refusal(stripped)
            return [] if reason is None else [FieldError(field=name, reason=reason)]
        return []

    def _known(self) -> tuple[str, ...]:
        """The taxpayers this installation holds, or none when no source was supplied.

        A source that cannot answer is a form with no options, not a form that fails to
        open: discovery walks a directory a person owns, and a permission problem there is
        a state the screen has to be able to draw.
        """
        source = self._clients
        if source is None:
            return ()
        try:
            return tuple(source())
        except Exception:
            return ()

    def _client_refusals(self, value: str) -> list[FieldError]:
        """Why ``cliente`` cannot be this installation's selection.

        The value names a folder (§7), so the only storable values are folders that exist:
        an RFC nobody holds would be a configuration claiming a contributor this machine
        cannot act for, and ``unknown_client`` says so instead of keeping it as a hope.

        An *empty* value is refused only when there is something to choose: a fresh
        installation has no client folder yet, and a form that could not be saved until one
        existed would block the very settings that describe where the application writes.
        """
        known = self._known()
        if not value:
            if known:
                return [FieldError(field=self.CLIENT_FIELD, reason="required")]
            return []
        if len(value) > self.MAX_LENGTH:
            return [FieldError(field=self.CLIENT_FIELD, reason="too_long")]
        if value not in known:
            return [FieldError(field=self.CLIENT_FIELD, reason="unknown_client")]
        return []

    @staticmethod
    def _path_refusal(value: str) -> str | None:
        """Why a folder name is not a folder name (B5: never a host path).

        The semantic is "a folder beside the application", so a save may say
        ``descargas`` or ``CFDI 2026`` and may not say where on this machine it lives.
        One field gets one reason, most fundamental first, because a form shows one
        message per input: a path that is absolute is not also interesting for its
        separators.
        """
        if value.startswith(("/", "~")) or (len(value) > 1 and value[1] == ":"):
            return "absolute_path"
        if ".." in value.replace("\\", "/").split("/"):
            return "traversal"
        if "\\" in value or "/" in value:
            return "separator"
        return None


# --- the provider -----------------------------------------------------------


#: The run lifecycle as the history screen lists it. §7's ``JobStatus`` has three values
#: and ``OperationStatus`` has the same three plus the screen-only ``EMPTY``, which a run
#: never is: a run that did nothing still ran.
_RUN_STATUS: Final[Mapping[JobStatus, OperationStatus]] = {
    JobStatus.RUNNING: OperationStatus.RUNNING,
    JobStatus.COMPLETED: OperationStatus.COMPLETED,
    JobStatus.FAILED: OperationStatus.FAILED,
}


def _operation_status(status: JobStatus) -> OperationStatus:
    """The screen's word for a run's own status; a value this build cannot read is a failure."""
    return _RUN_STATUS.get(status, OperationStatus.FAILED)


def _period_of(period: str | None) -> Period | None:
    """§7's ``YYYY-MM`` as a ``Period``, or ``None`` when it does not name a real month."""
    if not period:
        return None
    year, separator, month = period.partition("-")
    if not separator or not year.isdigit() or not month.isdigit():
        return None
    try:
        return Period(year=int(year), month=int(month))
    except ValueError:
        return None


class DesktopScreenProvider:
    """The five screens: dispatch to a real use case, then render what it answered.

    The menu is *presentation and dispatch*. ``[D]`` starts the download operation and
    reports its status; it never walks the SAT workflow itself, and it could not if it
    tried — that work belongs to ``ExecuteDownloadUseCase``, which this object only
    starts and observes.
    """

    def __init__(  # noqa: PLR0913 (each collaborator is a real boundary)
        self,
        *,
        executor: ExecuteDownloadUseCase,
        process: ExecuteProcessUseCase,
        assets: DemoAssets | None,
        documents: DocumentRepository,
        journal: JournalEntryStore,
        runs: PipelineRunRepository,
        mapping: DemoMappingProvider,
        profiles: ContributorProfileRepository,
        state: OperationState,
        repository: InMemoryRequestRepository,
        settings: SettingsStore,
        credentials: ScriptedCredentialSource,
        periods: tuple[Period, ...] = DEMO_PERIODS,
        rfc: str = DEMO_RFC,
        data_root: Path | None = None,
        clock: Clock | None = None,
        workspace: SourceWorkspace | None = None,
        output_dir: Path | None = None,
        database_lock: threading.RLock | None = None,
        connection: sqlite3.Connection | None = None,
    ) -> None:
        self._executor = executor
        self._process = process
        self._assets = assets
        self._documents = documents
        self._journal = journal
        self._runs = runs
        self._mapping = mapping
        self._profiles = profiles
        self._state = state
        self._repository = repository
        self._settings = settings
        self._credentials = credentials
        self._periods = tuple(periods)
        self._rfc = rfc
        self._data_root = data_root
        self._clock = clock or FixedClock()
        self._lock = threading.Lock()
        self._workspace = workspace
        self._output_dir = output_dir
        # The database's two facts, when this launch has one: the one lock the unit of work
        # and the History read share, and the connection this object owns the lifecycle of.
        # Both are ``None`` for a session-only launch, where the stores are per-process
        # dicts and there is nothing to serialize or to close.
        self._database_lock = database_lock
        self._connection = connection
        self._workers: list[threading.Thread] = []

    # --- the active taxpayer -------------------------------------------------

    def _active(self) -> str | None:
        """The taxpayer this launch acts for, resolved on *every* call — never cached.

        The window already names the selected client on its header, so the screens
        resolve that same selection against the folders that exist *now*
        (``select_client``): a save in ``[C]`` takes effect on the next request instead of
        the next launch, and a saved name whose folder has gone selects nobody rather
        than quietly acting for a different taxpayer.

        A launch with no installation to read (``--demo``, a test, a session with no
        ``SAT_DESCARGA_DATA_ROOT``) has no folders to resolve against and keeps the
        client it was built with — the session behaviour this correction must not
        change.
        """
        if self._data_root is None:
            return self._rfc
        selection = self._settings.values().get(SettingsStore.CLIENT_FIELD)
        return select_client(self._data_root, selection)

    # --- the port ------------------------------------------------------------

    @property
    def progress(self) -> OperationState:
        """The channel the bridge polls. Read-only by protocol: no verb steers work."""
        return self._state

    @property
    def documents(self) -> DocumentRepository:
        """The projection store the fiscal stage wrote, read through its own port."""
        return self._documents

    @property
    def journal(self) -> JournalEntryStore:
        """The journal store the accounting stage wrote, read through its own port."""
        return self._journal

    @property
    def runs(self) -> PipelineRunRepository:
        """The run rows the orchestrator wrote — what ``[H]`` lists, read from its source."""
        return self._runs

    @property
    def workspace(self) -> SourceWorkspace | None:
        """The directory this launch writes its retained originals into, and its owner."""
        return self._workspace

    @property
    def profiles(self) -> ContributorProfileRepository:
        """The contributor profiles onboarding wrote — what the header reads (§7a).

        Exposed so composition can hand the *same* repository to the application-state
        provider: a header reading a copy would name a taxpayer the run never onboarded.
        """
        return self._profiles

    @property
    def settings(self) -> SettingsStore:
        """The configuration store, whose ``cliente`` is the selected contributor."""
        return self._settings

    def close(self, *, timeout: float = 30.0) -> bool:
        """End the launch: wait for the operation, then give up the workspace.

        The order is the whole point. A run in flight is *reading* the raw package and the
        extracted artifacts, so the wait comes first: cleanup that deleted a file under a
        live reader would turn a finished demo into a truncated read. A worker that outlives
        ``timeout`` means the files stay and this returns ``False`` — a directory left behind
        is a smaller problem than a run reading from a hole, and the next launch gets its own.

        Idempotent, because a window can be closed by a signal after a normal return.
        """
        with self._lock:
            workers = tuple(self._workers)
        for worker in workers:
            worker.join(timeout)
        alive = tuple(worker for worker in workers if worker.is_alive())
        with self._lock:
            self._workers = list(alive)
        if alive:
            return False
        if self._workspace is not None and not self._workspace.close():
            return False
        self._close_database()
        return True

    def _close_database(self) -> None:
        """Close the installation database, once, under the lock the unit of work shares.

        Closing after the worker join (``close``'s order) is what makes this safe without a
        second lifecycle: nothing is writing by the time the connection goes. Under the
        lock so a History read that is still in flight finishes before the handle does.
        """
        connection = self._connection
        if connection is None:
            return
        lock = self._database_lock
        with lock if lock is not None else nullcontext():
            connection.close()
            self._connection = None

    def _start_worker(self, target: Callable[[], None], *, name: str) -> None:
        """Start an operation thread and keep its handle, because ``close`` has to wait."""
        worker = threading.Thread(target=target, name=name, daemon=True)
        with self._lock:
            self._workers = [live for live in self._workers if live.is_alive()]
            self._workers.append(worker)
        worker.start()

    def query(
        self,
        screen: ScreenName,
        *,
        period: Period | None = None,
        record: str | None = None,
    ) -> ScreenView:
        if screen is ScreenName.DOWNLOAD:
            return self._download_view()
        if screen is ScreenName.PROCESS:
            return self._process_view()
        if screen is ScreenName.HISTORY:
            return self._history_view(record)
        if screen is ScreenName.VERIFY:
            return self._verify_view()
        return self._settings.view()

    def perform(
        self,
        screen: ScreenName,
        action: ScreenAction,
        *,
        period: Period | None = None,
        values: Mapping[str, str] | None = None,
    ) -> ScreenOutcome:
        if screen is ScreenName.DOWNLOAD and action is ScreenAction.RUN:
            return self._start_download(period)
        if screen is ScreenName.CONFIGURE and action is ScreenAction.SAVE:
            return self._save(values)
        if screen is ScreenName.VERIFY and action is ScreenAction.RUN:
            return ScreenOutcome(accepted=True, view=self._verify_view())
        if screen is ScreenName.PROCESS and action is ScreenAction.RUN:
            return self._start_process(period)
        raise ScreenRequestError(f"{screen.value} does not run {action.value}")

    # --- views ---------------------------------------------------------------

    def _download_view(self) -> DownloadView:
        """Available when there is a taxpayer to download for and the slot is free.

        Two facts, no more. A launch with no active taxpayer has nobody to ask the SAT
        about, so the screen says so instead of offering an operation whose every request
        would name a client this installation does not hold.
        """
        if self._active() is None:
            return DownloadView(periods=self._periods, available=False, detail=NO_TAXPAYER)
        available = not self._state.running
        return DownloadView(
            periods=self._periods,
            available=available,
            detail=None if available else "operation_running",
        )

    def _process_view(self) -> ProcessView:
        """Available for the committed package's taxpayer, with no operation holding the slot.

        Three facts, no more. A launch with no active taxpayer has nobody to process for; a
        build without its committed assets cannot run the flow; and one operation at a time
        is the menu's rule (the same slot download uses). The committed package belongs to
        ``assets.client_rfc``, so this screen is offered only for *that* taxpayer: it refuses
        to pretend the demo package is somebody else's month, which is the honest shape of
        "Process supports this build's evidence and no more". A contributor with no profile
        is *not* a reason to disable the screen — onboarding is part of the run, so the first
        operation is the one that creates the profile.
        """
        active = self._active()
        if active is None:
            return ProcessView(periods=self._periods, available=False, detail=NO_TAXPAYER)
        if self._assets is None or active != self._assets.client_rfc.value:
            return ProcessView(periods=self._periods, available=False, detail="assets_unavailable")
        if self._state.running:
            return ProcessView(periods=self._periods, available=False, detail="operation_running")
        return ProcessView(periods=self._periods, available=True)

    def _history_view(self, record: str | None) -> HistoryView:
        """The recorded Process runs, read from the repository that wrote them.

        Process history, not download history: a ``PipelineRun`` is §7's own record of one
        flow execution, so the list is the application's rows rather than a list the screen
        kept for itself. It reads through the same lock the unit of work holds, because a
        run in flight writes to the same connection: the alternative is a read that lands
        inside a document's transaction and reports half of it.
        """
        lock = self._database_lock
        with lock if lock is not None else nullcontext():
            return self._read_history(record)

    def _read_history(self, record: str | None) -> HistoryView:
        """The read itself, inside the caller's lock."""
        active = self._active()
        runs = self._session_runs(active)
        records: list[HistoryRecord] = []
        for run in runs:
            row = self._history_record(run)
            if row is not None:
                records.append(row)
        if record is None:
            if active is None:
                # No taxpayer is not an empty history: the list has nobody to be the history
                # *of*, and saying "no runs" would blame the month for it.
                return HistoryView(records=(), detail=NO_TAXPAYER)
            return HistoryView(records=tuple(records), detail=None if records else "no_runs")
        for known in records:
            if known.run_id == record:
                return HistoryView(records=tuple(records), record=known)
        raise ScreenRequestError(f"no run {record!r} in this session")

    def _session_runs(self, client: str | None) -> tuple[PipelineRun, ...]:
        """This taxpayer's Process runs, newest first — the order the screen lists them in.

        ``for_client`` is the taxpayer filter, so the list is the active client's runs
        whether or not another taxpayer's rows live in the same database (they do not
        collide: a run's id names its client). No active taxpayer means no list at all: a
        History screen that fell back to somebody else's rows would be the exact
        cross-taxpayer leak this filter exists to prevent.
        """
        if client is None:
            return ()
        mine = [
            run for run in self._runs.for_client(Rfc(client)) if run.flow is PipelineFlow.PROCESS
        ]
        return tuple(sorted(mine, key=lambda run: (run.started_at, run.run_id), reverse=True))

    def _history_record(self, run: PipelineRun) -> HistoryRecord | None:
        """One persisted run as the screen lists it; ``None`` when it names no real month.

        The period a run carries is §7's ``YYYY-MM`` string. A row that cannot be parsed is
        skipped rather than guessed at: the list has no room for a month the run did not name.
        """
        period = _period_of(run.period)
        if period is None:
            return None
        counts = {report.stage: dict(report.counts) for report in run.per_stage}
        return HistoryRecord(
            run_id=run.run_id,
            period=period,
            outcome=_operation_status(run.status),
            documents=counts.get(FISCAL_STAGE, {}).get(PARSED_COUNT, 0),
            packages=counts.get(INGESTION_STAGE, {}).get("packages", 0),
            detail=run.failed_stage,
            client_rfc=run.client_rfc.value,
            started_at=run.started_at,
            finished_at=run.finished_at,
            exports=self._exports(run, period, counts),
        )

    def _exports(
        self, run: PipelineRun, period: Period, counts: Mapping[str, dict[str, int]]
    ) -> tuple[ExportRecord, ...]:
        """The period's reports: what *this* run wrote, and what an earlier attempt left.

        Three facts, three sources, one answer. The name is M4/M5's own convention and needs
        nothing stored; the run's stage counters say whether this attempt wrote that kind
        (``files=1`` is the stage's own report, and a DIOT that was refused wrote nothing);
        the directory says whether the file is still there. So a report this run wrote and
        an earlier attempt's file are both listed, and they are told apart — a run never
        claims an artifact it did not generate, and an artifact does not vanish from the
        record because a later attempt failed before the export stage.

        Run identity is one row per taxpayer *and* period (``process-{RFC}-{YYYY-MM}``), so a
        month two clients both processed is two rows, and "the earlier attempt" is only ever
        the same taxpayer's own earlier attempt on that month: its file is on disk with
        ``generated_by_this_run=False``. That is the honest form of "the previous owner keeps
        it while the file exists" for an identity that replaces itself — and a file another
        taxpayer wrote is never claimed, because the name it is looked for under is this
        client's own.
        """
        month = f"{period.year:04d}-{period.month:02d}"
        written = {
            "xlsx": counts.get(EXPORT_STAGE, {}).get("files", 0) >= 1,
            "diot": counts.get(DIOT_STAGE, {}).get("files", 0) >= 1,
        }
        names = {
            "xlsx": workbook_file_name(run.client_rfc.value, month),
            "diot": diot_file_name(run.client_rfc.value, month),
        }
        listed: list[ExportRecord] = []
        for kind, name in names.items():
            present = self._output_dir is not None and (self._output_dir / name).is_file()
            if present or written[kind]:
                listed.append(
                    ExportRecord(
                        kind=kind,
                        file_name=name,
                        present=present,
                        generated_by_this_run=written[kind],
                    )
                )
        return tuple(listed)

    def _verify_view(self) -> VerificationView:
        """Seven local probes: what this installation can do, without a secret or a socket.

        Every check is a real one, and every one is *local*: B5 forbids reading a key, and
        a readiness screen that called the SAT would be reporting someone else's uptime. The
        credential check asks the *source* whether it could resolve an identity for this
        client — never what the key says — and the fiscal check parses the committed CFDI
        with the production parser, which is the only way to know the parser still works.

        The level is not a score: the credential gates the level outright, because an
        installation that cannot sign cannot do anything, whatever else passes.
        """
        active = self._active()
        checks = (
            self._probe(
                "credentials",
                lambda: active is not None and self._credentials.can_resolve(active),
            ),
            self._probe("settings", self._settings.complete),
            self._probe("storage", self._settings.writable),
            self._probe("assets", self._assets_present),
            self._probe("package", self._package_intact),
            self._probe("mapping", self._mapping_resolves),
            self._probe("fiscal", self._fiscal_parses),
        )
        failed = [check for check in checks if not check.ok]
        if not failed:
            level, detail = VerificationLevel.READY, None
        elif not checks[0].ok:
            level, detail = VerificationLevel.FAILED, "credentials_unavailable"
        else:
            level, detail = VerificationLevel.DEGRADED, "one_check_failed"
        return VerificationView(level=level, checks=checks, detail=detail)

    @staticmethod
    def _probe(name: str, probe: Callable[[], bool]) -> VerificationCheck:
        """One probe, run once. A probe that raises is a probe that failed, not a crash."""
        try:
            ok = bool(probe())
        except Exception:
            ok = False
        return VerificationCheck(check=name, ok=ok, detail=None if ok else f"{name}_unavailable")

    # --- what the probes ask -------------------------------------------------

    def _assets_present(self) -> bool:
        return self._assets is not None

    def _package_intact(self) -> bool:
        """The committed package still hashes to what its manifest claims (§6a.2)."""
        assets = self._assets
        if assets is None:
            return False
        return sha256_hex(assets.package.content) == assets.manifest.sha256

    def _mapping_resolves(self) -> bool:
        """The chart this installation books with resolves every role a rule can name.

        Asked for the *active* taxpayer and for nobody else: the chart this build ships is the
        demo's and refuses any other client, so with no taxpayer selected there is no chart to
        report on — and a readiness screen must not answer for the demo RFC nobody chose.
        """
        active = self._active()
        if active is None:
            return False
        mapping = self._mapping.mapping_for(Rfc(active))
        return mapping.unresolved(AccountRole) == ()

    def _fiscal_parses(self) -> bool:
        """The production parser still reads the committed CFDI into the document it names."""
        data = demo_assets.read(demo_assets.CFDI_4_0)
        raw = SatcfdiFiscalParser().parse(data, sha256_hex(data))
        return (
            raw.tipo == "I"
            and raw.version == "4.0"
            and raw.receptor_rfc == DEMO_RFC
            and bool(raw.conceptos)
        )

    # --- the operations ------------------------------------------------------

    def _start_download(self, period: Period | None) -> ScreenOutcome:
        """Claim the slot and run the flow for the active taxpayer, resolved once here.

        The RFC is resolved before the claim and handed to the worker, so one download names
        one client from its first request to its last: a selection changed while the
        operation runs cannot make its report describe two taxpayers. No active taxpayer
        means no request at all — the refusal comes before the slot, before any write and
        before anything leaves this machine.
        """
        chosen = self._require_period(period)
        client = self._active()
        if client is None:
            return ScreenOutcome(accepted=False, detail=NO_TAXPAYER, view=self._download_view())
        if not self._state.begin(ScreenName.DOWNLOAD.value):
            return ScreenOutcome(
                accepted=False, detail="operation_running", view=self._download_view()
            )
        self._start_worker(lambda: self._run_download(chosen, client), name="sat-desktop-download")
        return ScreenOutcome(accepted=True, view=self._download_view())

    def _run_download(self, period: Period, client: str) -> None:
        """Run the real use case with the operation state as its reporter."""
        try:
            outcome = self._executor.execute(self._query_for(period, client))
        except AuthenticationError:
            self._state.finish(self._report(False, detail="credentials_rejected"))
            return
        except SatTimeoutError:
            self._state.finish(self._report(False, detail="sat_timeout"))
            return
        except SatRequestFailedError:
            self._state.finish(self._report(False, detail="sat_request_failed"))
            return
        except UnexpectedSatResponseError:
            self._state.finish(self._report(False, detail="unexpected_sat_response"))
            return
        except Exception:
            self._state.finish(self._report(False, detail="operation_failed"))
            return
        self._state.finish(self._report(True, outcome=outcome))

    def _report(
        self,
        accepted: bool,
        *,
        outcome: DownloadOutcome | None = None,
        detail: str | None = None,
    ) -> OperationReport:
        """Turn the use case's own outcome into a report.

        Every field here comes from the ``DownloadOutcome`` — package count and the
        classification the use case decided. Nothing is estimated.

        A download is *not* history: a ``HistoryRecord`` is a persisted §7 run, and the
        Download flow does not write one in the desktop demo, so a row invented here would
        be a run the application never recorded. Its result belongs to its report.
        """
        packages = len(outcome.packages) if outcome is not None else 0
        if detail is not None:
            code = detail
        else:
            code = outcome.classification.value if outcome is not None else "operation_failed"
        return OperationReport(
            operation=ScreenName.DOWNLOAD.value,
            accepted=accepted,
            finished=True,
            packages=packages,
            detail=code,
        )

    # --- the process operation -----------------------------------------------

    def _start_process(self, period: Period | None) -> ScreenOutcome:
        """Claim the one operation slot and run the Process flow on its own thread.

        Two refusals before the slot is claimed, because neither is a failure of a run: an
        installation with no active taxpayer has nobody to process for (``no_taxpayer``), and
        the committed package is *one* taxpayer's evidence, so processing it under any other
        RFC would write that taxpayer's History, documents and journal from somebody else's
        month (``assets_unavailable``, the existing answer for "this build cannot run this").
        Process does not pretend to support arbitrary taxpayers yet.
        """
        chosen = self._require_period(period)
        client = self._active()
        if client is None:
            return ScreenOutcome(accepted=False, detail=NO_TAXPAYER, view=self._process_view())
        assets = self._assets
        if assets is None or client != assets.client_rfc.value:
            return ScreenOutcome(
                accepted=False, detail="assets_unavailable", view=self._process_view()
            )
        if not self._state.begin(ScreenName.PROCESS.value):
            return ScreenOutcome(
                accepted=False, detail="operation_running", view=self._process_view()
            )
        self._start_worker(lambda: self._run_process(chosen, assets), name="sat-desktop-process")
        return ScreenOutcome(accepted=True, view=self._process_view())

    def _run_process(self, period: Period, assets: DemoAssets) -> None:
        """Run the one Process use case, then report what it returned.

        The orchestrator owns the sequence and the failure rules, so the only thing left here is
        the slot. An exception means no run came back: the report says exactly that, and nothing
        about which stage failed or why — a screen that classified the fault would be a second
        owner of the sequence, which is the one thing this milestone forbids.
        """
        try:
            run = self._process.run(
                client_rfc=assets.client_rfc,
                period=f"{period.year:04d}-{period.month:02d}",
                run_id=process_run_id(assets.client_rfc, f"{period.year:04d}-{period.month:02d}"),
                csf=assets.csf,
                cert_rfc=assets.cert_rfc,
                package=assets.package,
                manifest=assets.manifest,
            )
        except Exception:  # one generic answer: the run explains every expected failure
            self._state.finish(
                OperationReport(
                    operation=ScreenName.PROCESS.value,
                    accepted=False,
                    finished=True,
                    detail="operation_failed",
                )
            )
            return
        self._state.finish(self._process_report(run))

    def _process_report(self, run: PipelineRun) -> OperationReport:
        """The run's own facts, copied: its status, the stage it failed at, its counters.

        ``documents`` is the fiscal stage's own ``parsed`` counter, read from the report the
        stage wrote — not counted again here, which is what keeps the screen and the run from
        ever disagreeing about how many documents one run produced.
        """
        counts = {report.stage: dict(report.counts) for report in run.per_stage}
        return OperationReport(
            operation=ScreenName.PROCESS.value,
            accepted=True,
            finished=True,
            documents=counts.get(FISCAL_STAGE, {}).get(PARSED_COUNT, 0),
            detail=run.failed_stage,
            status=run.status.value,
            failed_stage=run.failed_stage,
            stages=tuple(
                StageCount(stage=report.stage, counts=report.counts, message=report.message)
                for report in run.per_stage
            ),
            outputs=self._outputs(),
        )

    def _outputs(self) -> tuple[str, ...]:
        """The report files this launch's export/DIOT writes, by name.

        Read from the directory the launch writes into — the fact, not a list this screen
        kept — and named rather than pathed (B5): a page may say *which* file, never *where*.
        Sorted so the report is reproducible.
        """
        if self._output_dir is None or not self._output_dir.is_dir():
            return ()
        return tuple(sorted(path.name for path in self._output_dir.iterdir() if path.is_file()))

    def _query_for(self, period: Period, client: str) -> DownloadQuery:
        """A calendar month for one taxpayer, from its first instant to its last.

        ``client`` is passed rather than read from ``self``: the query belongs to the
        operation that asked for it, so the request names the taxpayer that was active when
        the operation started, not whichever one is active when the request is built.
        """
        last_day = calendar.monthrange(period.year, period.month)[1]
        return DownloadQuery(
            service=ServiceType.CFDI,
            direction=Direction.RECIBIDOS,
            request_type=RequestType.CFDI,
            date_range=DateRange(
                datetime(period.year, period.month, 1),
                datetime(period.year, period.month, last_day, 23, 59, 59),
            ),
            rfc_solicitante=Rfc(client),
            document_status=DocumentStatus.VIGENTE,
        )

    def _require_period(self, period: Period | None) -> Period:
        if period is None:
            raise ScreenRequestError("this screen needs a period")
        if period not in self._periods:
            raise ScreenRequestError(f"period {period.year}-{period.month:02d} is not offered")
        return period

    def _save(self, values: Mapping[str, str] | None) -> ScreenOutcome:
        errors = self._settings.save(dict(values or {}))
        view = self._settings.view()
        if errors:
            return ScreenOutcome(
                accepted=False, detail="invalid_configuration", errors=errors, view=view
            )
        # "saved" only when there is a file behind it: the store is the one that knows
        # whether this value survives the window, so the screen asks it instead of assuming.
        detail = "saved" if self._settings.durable else "saved_for_session"
        return ScreenOutcome(accepted=True, detail=detail, view=view)


def build_screen_provider(  # noqa: PLR0913 (each argument selects one boundary or input)
    *,
    gateway: ScriptedSatGateway | None = None,
    settings_path: Path | None = None,
    periods: tuple[Period, ...] = DEMO_PERIODS,
    rfc: str = DEMO_RFC,
    workdir: Path | None = None,
    output_dir: Path | None = None,
    process: ExecuteProcessUseCase | None = None,
    assets: DemoAssets | None | object = _RESOLVE_ASSETS,
    credentials: ScriptedCredentialSource | None = None,
    profiles: ContributorProfileRepository | None = None,
    db_path: Path | None = None,
    data_root: Path | None = None,
) -> ScreenProvider:
    """Wire the real provider. This function is the one place concretes are named.

    Offline (and in every test) the SAT boundary is ``ScriptedSatGateway``; P2 passes the live
    ``satcfdi`` gateway and nothing above this line changes. Every use case, store and policy is
    the real one either way — only the external boundaries and the storage are demo-scoped.

    ``workdir`` is where the demo keeps its retained originals (the constancia, the raw package,
    the extracted artifacts): a caller supplies a directory to keep a test hermetic, and then
    that directory is the caller's — ``close()`` will not remove it. A launch that supplies
    nothing gets a workspace this provider *owns*, and ``close()`` removes it once no operation
    is still reading from it. ``process`` lets a test drive the screen against a stand-in
    orchestrator; production never passes it. ``assets`` defaults to the committed demo assets
    and exists so a test can ask what the screens do *without* them.

    ``db_path`` is the storage decision, and the only one: given a file, the stores are the
    SQLite adapters over a single connection and a launch's runs, documents, journal, flags,
    profiles and CSF artifacts outlive the window; given ``None`` they are the per-process
    dicts the demo has always used and nothing is written anywhere. The three stores that
    participate in a unit of work — documents, review flags and the journal — are built with
    ``commit=False``, because ``SqliteUnitOfWork`` is the transaction boundary and their own
    COMMIT would end the unit early. The connection, and the one lock it shares with the
    History read, belong to the provider, which closes them in ``close()``.

    ``data_root`` is the installation the screens act *for*: given one, ``cliente`` in the
    settings is a choice among the client folders found there, and every screen resolves its
    taxpayer from that selection on each request — so a save in ``[C]`` changes who the next
    operation acts for, with no restart. Given ``None`` (a demo launch, a test, a session with
    no installation named) there are no folders to resolve against and the provider keeps
    ``rfc``, the session client it has always used.
    """
    sat = gateway or ScriptedSatGateway(
        (RequestState.COMPLETED, "5000", ("P1", "P2", "P3")),
    )
    state = OperationState()
    repository = InMemoryRequestRepository()
    settings = SettingsStore(
        settings_path,
        clients=(lambda: known_clients(data_root)) if data_root is not None else None,
    )
    credentials = credentials or ScriptedCredentialSource(rfc)
    clock = FixedClock()
    policy = PollingPolicy(
        initial_delay=timedelta(seconds=1),
        max_delay=timedelta(seconds=4),
        timeout=timedelta(hours=1),
    )
    executor = ExecuteDownloadUseCase(
        identity=credentials.resolve(DEMO_CLIENT),
        auth=sat,
        requests_gw=sat,
        verifier=sat,
        downloader=sat,
        repository=repository,
        clock=clock,
        backoff=ExponentialBackoff(policy),
        polling=policy,
        sleeper=NoopSleeper(),
        progress=state,
    )
    workspace = SourceWorkspace.at(workdir) if workdir is not None else SourceWorkspace.create()
    root = workspace.path
    root.mkdir(parents=True, exist_ok=True)
    reports = output_dir if output_dir is not None else root / "output"
    mapping = DemoMappingProvider()
    connection: sqlite3.Connection | None = None
    database_lock: threading.RLock | None = None
    if db_path is None:
        memory_documents = InMemoryDocumentRepository()
        memory_journal = InMemoryJournalEntryStore()
        documents: DocumentRepository = memory_documents
        journal: JournalEntryStore = memory_journal
        runs: PipelineRunRepository = InMemoryPipelineRunRepository()
        flags: ReviewFlagStore = InMemoryReviewFlagStore()
        csf_artifacts: CsfArtifactRepository = InMemoryCsfArtifactRepository()
        transactions: UnitOfWork = InMemoryUnitOfWork()
        ledger: LedgerQuery = InMemoryLedgerQuery(memory_journal, memory_documents)
        profiles_store: ContributorProfileRepository = (
            profiles if profiles is not None else InMemoryContributorProfileRepository()
        )
    else:
        connection = open_database(db_path)
        database_lock = threading.RLock()
        documents = SqliteDocumentRepository(connection, commit=False)
        journal = SqliteJournalEntryStore(connection, commit=False)
        runs = SqlitePipelineRunRepository(connection)
        flags = SqliteReviewFlagStore(connection, commit=False)
        csf_artifacts = SqliteCsfArtifactRepository(connection)
        transactions = SqliteUnitOfWork(connection, lock=database_lock)
        ledger = SqliteLedgerQuery(connection)
        profiles_store = (
            profiles if profiles is not None else SqliteContributorProfileRepository(connection)
        )
    resolved = (
        demo_assets.resolve() if assets is _RESOLVE_ASSETS else cast(DemoAssets | None, assets)
    )
    return DesktopScreenProvider(
        executor=executor,
        process=process
        if process is not None
        else _process_use_case(
            root,
            clock,
            documents=documents,
            journal=journal,
            runs=runs,
            mapping=mapping,
            profiles=profiles_store,
            flags=flags,
            csf_artifacts=csf_artifacts,
            transactions=transactions,
            ledger=ledger,
            output_dir=reports,
        ),
        assets=resolved,
        documents=documents,
        journal=journal,
        runs=runs,
        mapping=mapping,
        profiles=profiles_store,
        state=state,
        repository=repository,
        settings=settings,
        credentials=credentials,
        periods=periods,
        rfc=rfc,
        data_root=data_root,
        clock=clock,
        workspace=workspace,
        output_dir=reports,
        database_lock=database_lock,
        connection=connection,
    )


def _process_use_case(  # noqa: PLR0913 (each argument is one store the provider shares)
    root: Path,
    clock: Clock,
    *,
    documents: DocumentRepository,
    journal: JournalEntryStore,
    runs: PipelineRunRepository,
    mapping: DemoMappingProvider,
    profiles: ContributorProfileRepository,
    flags: ReviewFlagStore | None = None,
    csf_artifacts: CsfArtifactRepository | None = None,
    transactions: UnitOfWork | None = None,
    ledger: LedgerQuery,
    output_dir: Path | None = None,
) -> ExecuteProcessUseCase:
    """The Process flow's one owner, wired with the demo's assets, chart and shared stores.

    Every capability the orchestrator sequences is a production adapter: pypdf for the
    constancia, the zip extractor and the filesystem reader for the package, satcfdi for the
    fiscal parse and the signature verdict, §6's projection, and §8's rules behind the real
    `PostingEligibilityValidator`. The manifest, the constancia and the package are the
    committed ones; only the stores vary, and they vary with ``build_screen_provider``'s one
    storage decision — in memory for a session, SQLite for an installation.

    The stores are *shared with the provider*: `documents`, `journal` and `runs` are handed in
    rather than built here, so `[H]` reads the rows this orchestrator wrote instead of a copy
    the screen kept. The chart is passed in for the same reason — `[V]` asks the same chart
    the run books against whether it can resolve every role. `profiles` is shared for a third:
    the contributor onboarding writes into it is the same record the header reads, so the
    taxpayer the window names is the taxpayer the run onboarded (§7a).

    `flags`, `csf_artifacts`, `transactions` and `ledger` follow the same rule. The unit of
    work in particular has to be the caller's: with a database it is the one holding the lock
    *and* the connection the journal writes through, so a second one built here would
    serialize nothing and commit nothing. The ledger read model follows the storage too — the
    SQLite query reads the tables the stores write, and the in-memory one composes the two
    stores — because a report that read a different copy would not be reporting the ledger.
    """
    unit = transactions if transactions is not None else InMemoryUnitOfWork()
    sink = None if output_dir is None else FilesystemOutputSink(output_dir)
    return ExecuteProcessUseCase(
        profiles=profiles,
        runs=runs,
        stage=ProcessDocumentsUseCase(
            reader=FilesystemExtractedXmlReader(root),
            parser=SatcfdiFiscalParser(),
            verifier=SatcfdiSignatureVerifier(),
            projector=project_document,
            documents=documents,
            flags=flags if flags is not None else InMemoryReviewFlagStore(),
            transactions=unit,
            clock=clock,
        ),
        clock=clock,
        onboarding=OnboardContributorUseCase(
            sink=FilesystemCsfArtifactSink(root, clock.now),
            parser=PdfCsfParser(),
            resolver=resolve_contributor_profile,
            artifacts=(
                csf_artifacts if csf_artifacts is not None else InMemoryCsfArtifactRepository()
            ),
            profiles=profiles,
            clock=clock,
        ),
        ingestion=IngestDownloadedPackageUseCase(
            sink=FilesystemSourceArtifactSink(root),
            extractor=SafeZipExtractor(
                root, ExtractionPolicy(max_total_bytes=64 * 1024 * 1024, max_entries=1_000)
            ),
        ),
        accounting=ExecuteAccountingUseCase(
            mapping=mapping,
            validator=PostingEligibilityValidator(mapping, supported_rules=SUPPORTED_RULES),
            store=journal,
            clock=clock,
        ),
        export=ExecuteExportUseCase(
            ledger=ledger,
            mapping=mapping,
            writer=OpenpyxlWorkbookWriter(),
            sink=sink,
        ),
        diot=GenerateDiotUseCase(
            ledger=ledger,
            profile=DIOT_2025,
            sink=sink,
            obligation=_demo_obligation(profiles),
        ),
        transactions=unit,
    )


def _demo_obligation(
    profiles: ContributorProfileRepository,
) -> Callable[[Rfc], DiotObligation]:
    """§9's obligation, read from the persisted profile the onboarding stage wrote.

    Never from the layout profile: whether this client files a DIOT is a fiscal fact about the
    contributor (§7a), and the demo answers it from the same CSF-derived record a real
    installation would.
    """

    def resolve(client_rfc: Rfc) -> DiotObligation:
        return diot_obligation(profiles.latest(client_rfc))

    return resolve
