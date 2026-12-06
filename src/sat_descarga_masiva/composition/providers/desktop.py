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
  answers. It is the *default* — what a demo and every offline test run — and a production
  launch replaces it by passing a ``client_factory`` that opens the live ``satcfdi`` session
  (``composition.downloader``). Nothing above the factory changes.
- the **sleeper** (``NoopSleeper``): the scripted flow must not wait in real time; the live
  one waits in ``ThreadSleeper``.
- the **credential source** (``ScriptedCredentialSource``): a signing identity without a
  keyring and without a FIEL file. A live launch reads the client's own FIEL and the
  password the OS keyring holds, and refuses with a named problem when either is missing.

Nothing here fakes a *use case*, a repository, or a result: a screen that showed an outcome
this module invented would be the one thing this milestone forbids.
"""

from __future__ import annotations

import calendar
import logging
import os
import shutil
import sqlite3
import tempfile
import threading
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final, Protocol

from sat_descarga_masiva.application.policies.backoff import ExponentialBackoff, PollingPolicy
from sat_descarga_masiva.application.policies.extraction import ExtractionPolicy
from sat_descarga_masiva.application.ports.accounting import AccountMapping, MappingProvider
from sat_descarga_masiva.application.ports.desktop_dialogs import (
    DirectoryChoice,
    DirectoryChooser,
    FileChoice,
    FileChooser,
    NoDirectoryChooser,
    NoFileChooser,
)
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
from sat_descarga_masiva.application.ports.gateways import SatGateway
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
    ProgressReporter,
    UnitProgress,
)
from sat_descarga_masiva.application.ports.services import Clock, CredentialVault
from sat_descarga_masiva.application.ports.transactions import UnitOfWork
from sat_descarga_masiva.application.setup import SetupError, SetupProblem
from sat_descarga_masiva.application.use_cases.execute_accounting import ExecuteAccountingUseCase
from sat_descarga_masiva.application.use_cases.execute_download import ExecuteDownloadUseCase
from sat_descarga_masiva.application.use_cases.export_period import ExecuteExportUseCase
from sat_descarga_masiva.application.use_cases.generate_diot import GenerateDiotUseCase
from sat_descarga_masiva.application.use_cases.ingest_downloaded_package import (
    IngestDownloadedPackageUseCase,
)
from sat_descarga_masiva.application.use_cases.install_credentials import (
    CredentialInstallation,
    InstallCredentialsUseCase,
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
from sat_descarga_masiva.composition.demo_mapping import DemoMappingProvider
from sat_descarga_masiva.composition.taxpayer_context import (
    NO_TAXPAYER,
    TaxpayerContext,
    Unavailable,
    resolve_taxpayer,
)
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
from sat_descarga_masiva.domain.model.source import ExtractedXml, sha256_hex
from sat_descarga_masiva.domain.model.token import AccessToken
from sat_descarga_masiva.domain.model.value_objects import DateRange, PackageId, RequestId, Rfc
from sat_descarga_masiva.export.workbook import workbook_file_name
from sat_descarga_masiva.facade.client import SatDownloadClient, VersionInfo
from sat_descarga_masiva.fiscal.onboarding import resolve_contributor_profile
from sat_descarga_masiva.fiscal.projection import project_document
from sat_descarga_masiva.infrastructure.client_layout import (
    choose_client,
    client_paths,
    known_clients,
    resolve_fiel_pair,
)
from sat_descarga_masiva.infrastructure.credentials.installation import (
    FilesystemCredentialStore,
    validate_pair,
)
from sat_descarga_masiva.infrastructure.credentials.vault import InMemoryCredentialVault
from sat_descarga_masiva.infrastructure.csf.pdf_parser import PdfCsfParser
from sat_descarga_masiva.infrastructure.export.xlsx_workbook import OpenpyxlWorkbookWriter
from sat_descarga_masiva.infrastructure.fiscal.satcfdi_fiscal_parser import SatcfdiFiscalParser
from sat_descarga_masiva.infrastructure.fiscal.satcfdi_signature_verifier import (
    SatcfdiSignatureVerifier,
)
from sat_descarga_masiva.infrastructure.fiscal.xml_header_month import XmlHeaderMonthReader
from sat_descarga_masiva.infrastructure.mapping.yaml_mapping import YamlMappingProvider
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
from sat_descarga_masiva.infrastructure.source.periods import evidence_months

__all__ = [
    "DEMO_RFC",
    "DesktopScreenProvider",
    "DownloadClientFactory",
    "InMemoryRequestRepository",
    "NoopSleeper",
    "OperationState",
    "ScriptedCredentialSource",
    "ScriptedSatGateway",
    "SettingsStore",
    "SourceWorkspace",
    "WORKSPACE_ROOT_ENV",
    "build_screen_provider",
]

_LOGGER = logging.getLogger(__name__)
"""Where an unexpected failure from a download run is *recorded* (§7b, Q-E).

A window has no terminal to scroll back through, so the one line a person can act on goes
to the report and the traceback goes here. Nothing secret may reach this logger: the typed
SAT errors carry their own safe copy, and an unexpected exception is recorded by type and
traceback, never by ``repr`` of its arguments.
"""

#: The synthetic RFC the demo runs under. A real RFC is public data (it is printed on every
#: invoice), never a secret. There is deliberately **no** demo *client name* here: ``cliente``
#: is a folder this installation holds, so a name filled in for a fresh install would be a
#: choice no folder answers to — the form would print ``SIN SELECCIONAR`` while the header,
#: resolving the only folder, already named the taxpayer.
DEMO_RFC: Final[str] = "AAA010101AAA"

#: The periods the **demo** offers: the month of the pinned design instant and the two before
#: it, fixed so a demo does not drift with the calendar.
#:
#: It was the provider's *default* too, which is how a launch with no taxpayer at all showed
#: three months and could download for a client nobody had configured. A production launch now
#: derives its periods per taxpayer (``DesktopScreenProvider._download_periods`` /
#: ``_process_periods``), and only ``build_screen_provider(demo=True)`` passes this tuple.
DEMO_PERIODS: Final[tuple[Period, ...]] = (Period(2026, 11), Period(2026, 10), Period(2026, 9))

#: "Resolve the demo's assets" — distinct from ``None``, which a caller passes to mean
#: "this installation has none" (the honest answer ``[P]`` and ``[V]`` must be able to give).
_RESOLVE_ASSETS: Final[object] = object()

#: The configuration screen carries two forms, and this is the field that names the second one.
#: They share a panel and a submit; ``group`` is what keeps a credential value from becoming a
#: setting (and a settings save from installing a FIEL).
CONFIGURATION_GROUP: Final[str] = "configuracion"
CREDENTIALS_GROUP: Final[str] = "credenciales"

CREDENTIAL_RFC_FIELD: Final[str] = "credencial_rfc"
CREDENTIAL_CERTIFICATE_FIELD: Final[str] = "credencial_cer"
CREDENTIAL_KEY_FIELD: Final[str] = "credencial_llave"
CREDENTIAL_PASSWORD_FIELD: Final[str] = "credencial_password"

#: Every field the credentials form owns, in the order the form draws them.
CREDENTIAL_FIELDS: Final[tuple[str, ...]] = (
    CREDENTIAL_RFC_FIELD,
    CREDENTIAL_CERTIFICATE_FIELD,
    CREDENTIAL_KEY_FIELD,
    CREDENTIAL_PASSWORD_FIELD,
)

#: The one field a credentials refusal is reported under when it is about the pair as a whole
#: (nothing installable, an unreachable keyring) rather than about one input.
CREDENTIALS_FORM_FIELD: Final[str] = "credenciales"


@dataclass(frozen=True)
class _PairNames:
    """The file *names* of the pair already installed — never the paths (B5)."""

    certificate: str = ""
    private_key: str = ""


#: The two files a person picks, by the name the page sends back, and the extension each dialog
#: filters on. Small on purpose: anything not here is not a credential file.
_CREDENTIAL_KINDS: Final[Mapping[str, str]] = {"certificate": ".cer", "private_key": ".key"}

#: Which form field each pick fills, so a missing pick is reported on the row that is empty.
_CREDENTIAL_FIELDS_BY_KIND: Final[tuple[tuple[str, str], ...]] = (
    ("certificate", CREDENTIAL_CERTIFICATE_FIELD),
    ("private_key", CREDENTIAL_KEY_FIELD),
)

#: Which field a §7 refusal is reported under. Only the problems a *person* fixes on a specific
#: input are listed; everything else (an unreachable keyring, an unreadable certificate) belongs
#: to the pair as a whole and is drawn above the section.
_CREDENTIAL_FIELD_FOR: Final[Mapping[SetupProblem, str]] = {
    SetupProblem.MISSING_CERTIFICATE: CREDENTIAL_CERTIFICATE_FIELD,
    SetupProblem.CERTIFICATE_UNREADABLE: CREDENTIAL_CERTIFICATE_FIELD,
    SetupProblem.MISSING_PRIVATE_KEY: CREDENTIAL_KEY_FIELD,
    SetupProblem.PRIVATE_KEY_UNREADABLE: CREDENTIAL_KEY_FIELD,
    SetupProblem.INVALID_PASSWORD: CREDENTIAL_PASSWORD_FIELD,
    SetupProblem.MISSING_PASSWORD: CREDENTIAL_PASSWORD_FIELD,
    SetupProblem.PRIVATE_KEY_MISMATCH: CREDENTIAL_KEY_FIELD,
    SetupProblem.INVALID_RFC: CREDENTIAL_RFC_FIELD,
    SetupProblem.RFC_MISMATCH: CREDENTIAL_RFC_FIELD,
    SetupProblem.CERTIFICATE_EXPIRED: CREDENTIAL_CERTIFICATE_FIELD,
    SetupProblem.CERTIFICATE_NOT_YET_VALID: CREDENTIAL_CERTIFICATE_FIELD,
}


# --- the external boundaries, doubled ---------------------------------------


class DownloadClientFactory(Protocol):
    """Builds the one SAT client a desktop **run** uses: one FIEL read, one session (§7).

    A protocol rather than a concrete builder because this module may not name ``satcfdi``:
    a live session is composition's business (``composition.downloader``), and the only
    thing a screen needs from it is a facade it can ask for a download. ``root`` is passed
    per call because a folder chosen in ``[C]`` is the one the next operation must use.
    """

    def __call__(
        self, *, context: TaxpayerContext, root: Path, progress: ProgressReporter
    ) -> SatDownloadClient: ...


class CredentialsProbe(Protocol):
    """Answers "is this client's FIEL present, theirs, and in force?" — without a secret.

    Injected for the same reason the client is: whether a certificate exists and is valid is
    a fact about an installation, and only composition knows where that installation keeps
    its identity folders. A probe that is absent falls back to the scripted source's own
    answer, which is what a test or a demo wants.
    """

    def __call__(self, root: Path, client: str) -> bool: ...


class ScriptedCredentialSource:
    """A signing identity with no keyring and no file: the credential boundary.

    ``resolve`` is the whole surface the application needs from a credential source, so
    a test identity satisfies the same ``SigningIdentity`` protocol a FIEL does. Nothing
    secret is stored here — ``cer_base64`` is a placeholder and ``sign`` returns a
    constant — which is what makes B5 easy to hold on the screens that read this.

    The identity it answers with names **the taxpayer it was asked about**, not the client
    this launch happens to be built for: a scripted source that always returned one RFC would
    sign B's request with A's identity, and every downstream fact (the request's
    ``rfc_solicitante``, the run's ``client_rfc``) would then disagree with the signature.
    """

    def __init__(self, rfc: str = DEMO_RFC) -> None:
        self._rfc = rfc
        self.resolved = 0

    def resolve(self, client: str) -> SigningIdentity:
        self.resolved += 1
        return _Identity(client.strip() or self._rfc)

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
        """One downloaded package: this build's synthetic, extractable ZIP (§6's evidence).

        Synthetic, and *real bytes*: the scripted gateway stands in for the SAT network, so it
        has to answer with something the raw store and the extractor can actually judge —
        a placeholder string would make every scripted download retain nothing, and ``[D]``
        followed by ``[P]`` is precisely the workflow these screens exist to support.
        """
        self.downloaded.append(package_id)
        return Package(package_id, demo_assets.package_bytes())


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
        """A directory this launch owns: the desktop entry point's case.

        It is created under :data:`WORKSPACE_ROOT_ENV` when that is set and under the system
        temp directory otherwise. The override exists for the same reason
        ``SAT_DESCARGA_INSTALL_DIR`` does: a caller that owns a scratch area (a test, an
        operator, a staged environment) can put a launch's directory inside it, so a launch
        never writes into a shared location it does not control.
        """
        return cls(Path(tempfile.mkdtemp(prefix=prefix, dir=_workspace_root())), owned=True)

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


#: The base a launch's owned workspace is created under. Unset means the system temp directory;
#: anything else names a directory the caller owns, and it is created if it is not there yet.
WORKSPACE_ROOT_ENV: Final[str] = "SAT_DESCARGA_LAUNCH_DIR"


def _workspace_root() -> str | None:
    """The base for an owned workspace, or ``None`` for the system temp directory."""
    named = os.environ.get(WORKSPACE_ROOT_ENV)
    if not named:
        return None
    root = Path(named).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    return str(root)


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

    **The store never lives inside the data root it names.** ``carpeta_datos`` is where the
    taxpayer folders, the database and the reports go; the file that *records* that choice
    must be findable before the choice is known, so composition hands this store the
    installation's own file (``composition/desktop.py``'s ``installation_directory``) and
    the data root is a *value* here, never a location. A store placed under the root it
    names could never be read by a launch that did not already know the root.

    Four properties the screen's honesty depends on:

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

    Two fields are **read-only**, and each for its own reason: ``carpeta_datos`` because a
    folder is chosen with the window's picker (a typed path would be a host path on the
    wire, which B5 forbids and a typo could point at the wrong ledger), and ``regimen``
    because it is a fact the constancia states (§7a), not a preference. Both are still
    persisted and reported — a read-only field is *stored*, just not *submitted*.
    """

    #: Every value the store keeps, in the order the screen shows them.
    FIELDS: Final[tuple[str, ...]] = ("carpeta_datos", "cliente", "carpeta_descargas", "regimen")

    #: The field that *is* the data root: an absolute directory, chosen with the picker.
    ROOT_FIELD: Final[str] = "carpeta_datos"

    #: The field that *is* the taxpayer selection: its value is one of this installation's
    #: client folders, so it is the one field whose value is checked against the disk.
    CLIENT_FIELD: Final[str] = "cliente"

    #: Fields whose value the application *reports*: never submitted, never typed (§B5).
    READ_ONLY: Final[tuple[str, ...]] = (ROOT_FIELD, "regimen")

    #: Fields a save may not leave empty.
    REQUIRED: Final[tuple[str, ...]] = (CLIENT_FIELD, "carpeta_descargas")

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
            self.ROOT_FIELD: "",
            # No selection is the honest default for a fresh installation: the choice is a
            # folder, and until somebody picks one there is no folder to name. What the
            # application can act for is the resolver's answer (``complete``), not a value
            # invented here.
            self.CLIENT_FIELD: "",
            self.PATH_FIELD: "descargas",
            "regimen": "",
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
        Defaults are the floor, so a missing field never reaches the screen as *no value at
        all*: ``carpeta_descargas`` keeps its ``descargas`` and the client keeps the empty
        selection, which is a value the form draws as ``SIN SELECCIONAR``.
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
        """Is there a taxpayer this installation can act for, and a download folder to use?

        The readiness check, not a copy check: ``[V]`` asking "is every box non-empty" would
        call a fresh installation incomplete when it holds exactly one client — the app works
        for that client without anybody saving a selection — and would call an installation
        with *two* clients complete while every screen refuses with ``ambiguous_taxpayer``.

        So ``cliente`` is resolved the way the rest of the launch resolves it
        (``client_layout.choose_client``): the saved name when it is a folder, the only folder
        when there is one, nobody otherwise. A store with **no folder source at all** has
        nothing to judge a value against, so it answers for what it holds — the same rule
        ``_client_refusals`` applies.
        """
        with self._lock:
            values = dict(self._values)
        if not values.get(self.PATH_FIELD, "").strip():
            return False
        client = values.get(self.CLIENT_FIELD, "").strip()
        if self._clients is None:
            return bool(client)
        return choose_client(self._known(), client) is not None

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
        one dropdown and three boxes without being told which is which by name.

        A ``cliente`` no folder answers to is drawn as *nothing chosen*, not as a value: the
        dropdown's first entry is the empty one, and a selection whose folder has since been
        deleted must not sit in the form looking like a choice a person can act on.
        ``values`` keeps saying what the file says; the form says what this installation can
        actually do.

        ``carpeta_datos`` is drawn as the folder's **name** (B5: a page may say *which*
        folder, never *where*), and ``regimen`` is drawn empty here — it is a fiscal fact the
        constancia states, so the provider fills it from the onboarded profile.
        """
        with self._lock:
            values = dict(self._values)
        choices = self._known()
        return ConfigurationView(
            fields=tuple(
                ConfigurationField(
                    field=name,
                    value=self._display(name, values[name], choices),
                    options=choices if name == self.CLIENT_FIELD else (),
                    read_only=name in self.READ_ONLY,
                )
                for name in self.FIELDS
            )
        )

    def _display(self, name: str, value: str, choices: tuple[str, ...]) -> str:
        """One value as the page may see it: a folder named, everything else verbatim."""
        if name == self.ROOT_FIELD:
            return Path(value).name if value.strip() else ""
        if name == self.CLIENT_FIELD and choices and value not in choices:
            return ""
        return value

    def root(self) -> Path | None:
        """The data root this installation was told to use, or ``None`` when nobody chose one."""
        with self._lock:
            stored = self._values.get(self.ROOT_FIELD, "").strip()
        return Path(stored) if stored else None

    def save(self, submitted: Mapping[str, str]) -> tuple[FieldError, ...]:
        """Validate every field, then store — never partially.

        Returns the refusals (empty when it saved). An invalid submission changes
        nothing, which is the property the screen's "guardado" message depends on.

        A read-only field that arrives in a submission is **refused**, not ignored: it can
        only arrive from a page that kept drawing it as an input, and dropping it silently
        would hide that the page and the provider disagree about what is editable.
        """
        errors: list[FieldError] = []
        cleaned: dict[str, str] = {}
        for name, text in submitted.items():
            if name not in self._values:
                errors.append(FieldError(field=name, reason="unknown_field"))
                continue
            if name in self.READ_ONLY:
                errors.append(FieldError(field=name, reason="read_only"))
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
        return self._persist(values, cleaned)

    def choose_root(self, path: Path) -> tuple[FieldError, ...]:
        """Record the folder the window's picker returned — the only way a root is set.

        The path is validated here, once, and stored absolute: it is the one host path this
        application keeps, it never travels to the page, and every later reader (the taxpayer
        resolver, the database, the reports) derives from it.
        """
        reason = root_refusal(path)
        if reason is not None:
            return (FieldError(field=self.ROOT_FIELD, reason=reason),)
        resolved = str(path.resolve())
        with self._lock:
            values = dict(self._values)
        values[self.ROOT_FIELD] = resolved
        return self._persist(values, {self.ROOT_FIELD: resolved})

    def _persist(
        self, values: Mapping[str, str], cleaned: Mapping[str, str]
    ) -> tuple[FieldError, ...]:
        """Write every field, then adopt ``cleaned`` — a file that cannot be written refuses."""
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
        if name == self.ROOT_FIELD:
            # Never submitted (see ``READ_ONLY``). A stored value is validated when it is
            # *used*, so a hand-edited file degrades to "this root is not usable" on the
            # screens instead of making the configuration screen unopenable.
            return []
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
        With **nothing known at all** (no root chosen yet, a session launch) there is no list
        to judge a value against, so the field keeps the free-text behaviour it had before an
        installation existed — the root resolver is what refuses to act for a client that is
        not a folder, and it says so on every screen.
        """
        known = self._known()
        if not known:
            if len(value) > self.MAX_LENGTH:
                return [FieldError(field=self.CLIENT_FIELD, reason="too_long")]
            return []
        if not value:
            return [FieldError(field=self.CLIENT_FIELD, reason="required")]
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


def root_refusal(path: Path) -> str | None:
    """Why ``path`` cannot be this installation's data root, or ``None`` when it can.

    The four refusals are the four ways a picked folder makes the application dishonest:
    the filesystem root would make every path relative to everything, the application's own
    directory would mix a checkout with a client's books, a file is not a folder, and a
    folder nothing can be written into cannot hold a database or a report. An ancestor of
    the *home* directory is refused for the same reason as the filesystem root: it would
    make ``<root>/<RFC>`` collide with whatever else lives there.
    """
    try:
        resolved = path.expanduser().resolve()
    except OSError:
        return "not_a_directory"
    if not resolved.is_dir():
        return "not_a_directory"
    if resolved == Path(resolved.anchor) or resolved == Path.home().resolve():
        return "too_broad"
    cwd = Path.cwd().resolve()
    if resolved == cwd or resolved in cwd.parents:
        return "too_broad"
    if not os.access(resolved, os.W_OK):
        return "not_writable"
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


def _with_month(periods: tuple[Period, ...], now: datetime) -> tuple[Period, ...]:
    """``periods`` plus the month ``now`` falls in, newest first.

    A download may be *requested* for the month in progress — that needs no evidence yet — so
    the list ``[D]`` offers starts from what the installation holds and adds that month. A
    process run does not get this: it reads evidence, and there is none for a month nobody has
    downloaded.
    """
    current = _period_of(f"{now.year:04d}-{now.month:02d}")
    if current is None:  # a clock outside MIN_YEAR..MAX_YEAR names no month to offer
        return periods
    distinct = {(period.year, period.month): period for period in (*periods, current)}
    return tuple(distinct[key] for key in sorted(distinct, reverse=True))


#: The chart of accounts folder under a data root: ``<root>/mappings/<RFC>.yaml`` (§8a).
MAPPINGS_DIR_NAME: Final[str] = "mappings"

#: The provenance a scripted run records: this build cannot claim an installed version for a
#: boundary it never opened, and ``"desconocida"`` is the CLI's own word for exactly that. A
#: production launch passes the real :class:`VersionInfo` (``composition.downloader``) instead,
#: so a stored manifest always names what actually produced it (§6).
UNKNOWN_VERSION: Final[str] = "desconocida"


def csf_path(context: TaxpayerContext) -> Path:
    """The taxpayer's constancia: the one file §7a's onboarding reads.

    Under its own ``identidad/`` folder, named exactly as ``client_layout`` documents, so a
    run for A can only ever read A's constancia — the profile it produces is what authorises
    the run, and reading somebody else's would authorise the wrong contributor.
    """
    return context.paths.identity / "constancia_situacion_fiscal.pdf"


def _extracted_artifacts(source: Path) -> tuple[ExtractedXml, ...]:
    """The XMLs already extracted under one client's ``source/extracted/<tipo>/``.

    Each artifact's ``sha256`` is computed from the file on disk, so the fiscal stage's
    reader re-verifies exactly the bytes it is handed (``FilesystemExtractedXmlReader``) and
    an artifact that changed since extraction is refused rather than parsed. An empty or
    missing ``extracted/`` folder is ``()`` — "no evidence", which is a state, not an error.
    """
    root = source / "extracted"
    if not root.is_dir():
        return ()
    found: list[ExtractedXml] = []
    for folder in sorted(root.iterdir()):
        if not folder.is_dir() or folder.name.startswith("."):
            continue
        for xml in sorted(folder.glob("*.xml")):
            try:
                data = xml.read_bytes()
            except OSError:
                continue
            found.append(ExtractedXml(uuid=xml.stem, tipo=folder.name, sha256=sha256_hex(data)))
    return tuple(found)


def _raw_packages(source: Path) -> tuple[Path, ...]:
    """The raw packages one client holds: ``source/raw/<sha256>.zip`` (§6's evidence)."""
    raw = source / "raw"
    if not raw.is_dir():
        return ()
    return tuple(sorted(path for path in raw.glob("*.zip") if path.is_file()))


@dataclass
class Storage:
    """One data root's durable stores — or a session's in-memory ones.

    One object because the stores are one decision: a database connection, the five stores
    that write through it, the unit of work that owns its transactions, the chart this
    installation resolves, and the folder the reports go to. ``[H]``, the header and every
    operation read *this* object, so switching roots is swapping one reference rather than
    rebuilding a dozen attributes in the right order.
    """

    root: Path | None
    documents: DocumentRepository
    journal: JournalEntryStore
    runs: PipelineRunRepository
    flags: ReviewFlagStore
    csf_artifacts: CsfArtifactRepository
    transactions: UnitOfWork
    ledger: LedgerQuery
    profiles: ContributorProfileRepository
    mapping: MappingProvider
    output_dir: Path | None
    connection: sqlite3.Connection | None = None
    lock: threading.RLock | None = None

    def close(self) -> None:
        """Close this root's connection, once, under the lock its unit of work shares."""
        connection = self.connection
        if connection is None:
            return
        with self.lock if self.lock is not None else nullcontext():
            connection.close()
            self.connection = None


#: The one database file name an installation's data root holds.
DB_FILE_NAME: Final[str] = "sat-descarga.sqlite3"

#: The one report directory, directly under the data root (§11 M4/M5).
OUTPUT_DIR_NAME: Final[str] = "output"


class _StorageBuilder:
    """Builds a :class:`Storage` for a data root — the recipe a root switch replays.

    It holds the *inputs* a root does not determine (an explicit database path, an output
    override, a chart or profile store injected by a test) and nothing that changes per
    request, so ``build(root)`` is a function of (inputs, root) and a switch is just another
    call. A root of ``None`` is the session case: the in-memory stores the demo has always
    used, rooted at the launch's own workspace so a run still has somewhere to read from.
    """

    def __init__(  # noqa: PLR0913 (each argument is one injected boundary or override)
        self,
        *,
        session_root: Path,
        db_path: Path | None = None,
        output_dir: Path | None = None,
        profiles: ContributorProfileRepository | None = None,
        mapping: MappingProvider | None = None,
    ) -> None:
        self._session_root = session_root
        self._db_path = db_path
        self._output_dir = output_dir
        self._profiles = profiles
        self._mapping = mapping

    def build(self, root: Path | None) -> Storage:
        """Open the stores for ``root``.

        A file this build cannot open raises, and the caller keeps the stores that already
        work — which is why ``[C]`` opens the candidate root *before* it saves the setting.
        """
        reports = self._output_dir or (None if root is None else root / OUTPUT_DIR_NAME)
        mapping = self._mapping or (
            YamlMappingProvider(root / MAPPINGS_DIR_NAME)
            if root is not None
            else DemoMappingProvider()
        )
        database = self._database_for(root)
        if database is None:
            memory_documents = InMemoryDocumentRepository()
            memory_journal = InMemoryJournalEntryStore()
            return Storage(
                root=root,
                documents=memory_documents,
                journal=memory_journal,
                runs=InMemoryPipelineRunRepository(),
                flags=InMemoryReviewFlagStore(),
                csf_artifacts=InMemoryCsfArtifactRepository(),
                transactions=InMemoryUnitOfWork(),
                ledger=InMemoryLedgerQuery(memory_journal, memory_documents),
                profiles=self._profiles or InMemoryContributorProfileRepository(),
                mapping=mapping,
                output_dir=reports or self._session_root / OUTPUT_DIR_NAME,
            )
        connection = open_database(database)
        lock = threading.RLock()
        return Storage(
            root=root,
            documents=SqliteDocumentRepository(connection, commit=False),
            journal=SqliteJournalEntryStore(connection, commit=False),
            runs=SqlitePipelineRunRepository(connection),
            flags=SqliteReviewFlagStore(connection, commit=False),
            csf_artifacts=SqliteCsfArtifactRepository(connection),
            transactions=SqliteUnitOfWork(connection, lock=lock),
            ledger=SqliteLedgerQuery(connection),
            profiles=self._profiles or SqliteContributorProfileRepository(connection),
            mapping=mapping,
            output_dir=reports,
            connection=connection,
            lock=lock,
        )

    def _database_for(self, root: Path | None) -> Path | None:
        """The database file for ``root``: an explicit override wins, then the root's own."""
        if self._db_path is not None:
            return self._db_path
        return None if root is None else root / DB_FILE_NAME


class DesktopScreenProvider:
    """The five screens: dispatch to a real use case, then render what it answered.

    The menu is *presentation and dispatch*. ``[D]`` starts the download operation and
    reports its status; it never walks the SAT workflow itself, and it could not if it
    tried — that work belongs to ``ExecuteDownloadUseCase``, which this object only
    starts and observes.

    Two resolutions happen per request and both come from one place:

    - **who** — ``_context`` delegates to ``composition.taxpayer_context.resolve_taxpayer``,
      the same resolver the header uses, so a save in ``[C]`` changes who the next operation
      acts for without a restart and the two surfaces cannot disagree.
    - **where** — ``_store`` resolves the data root the settings name and keeps one
      :class:`Storage` open for it. A root the person changed is a *different* ledger, so the
      old stores are closed and the new ones opened; a root that cannot be opened keeps the
      one that already works and reports ``storage_unavailable`` rather than half-serving.
    """

    def __init__(  # noqa: PLR0913 (each collaborator is a real boundary)
        self,
        *,
        builder: _StorageBuilder,
        storage: Storage,
        settings: SettingsStore,
        state: OperationState,
        repository: InMemoryRequestRepository,
        sat: SatGateway,
        credentials: ScriptedCredentialSource,
        clock: Clock,
        policy: PollingPolicy,
        periods: tuple[Period, ...] | None = None,
        rfc: str = DEMO_RFC,
        session: bool = False,
        root: Callable[[], Path | None] | None = None,
        dialog: DirectoryChooser | None = None,
        workspace: SourceWorkspace | None = None,
        executor: ExecuteDownloadUseCase | None = None,
        process: ExecuteProcessUseCase | None = None,
        client_factory: DownloadClientFactory | None = None,
        versions: VersionInfo | None = None,
        credentials_probe: CredentialsProbe | None = None,
        file_dialog: FileChooser | None = None,
        vault: CredentialVault | None = None,
    ) -> None:
        self._builder = builder
        self._current = storage
        self._settings = settings
        self._state = state
        self._repository = repository
        self._sat = sat
        self._credentials = credentials
        self._clock = clock
        self._policy = policy
        #: ``None`` means "derive them per taxpayer": a fixed list is a *demo's* answer, and a
        #: launch that offered one to everybody is exactly the defect this replaced.
        self._fixed_periods = None if periods is None else tuple(periods)
        self._rfc = rfc
        self._session = session
        self._root = root or (lambda: None)
        self._dialog = dialog or NoDirectoryChooser()
        self._workspace = workspace
        self._executor_override = executor
        self._process_override = process
        self._client_factory = client_factory
        #: What a §6 manifest states about *this* installation. A scripted run cannot claim an
        #: installed version for a boundary it never opened, so it stamps the honest word for
        #: "not read" and production replaces it with the real pair (§6, DIV-12).
        self._versions = versions or VersionInfo(
            satcfdi_version=UNKNOWN_VERSION, application_version=UNKNOWN_VERSION
        )
        self._credentials_probe = credentials_probe
        self._file_dialog = file_dialog or NoFileChooser()
        #: The vault this section *writes* through. Composition hands the OS keyring in; a
        #: scripted launch gets the in-memory one, which is the same boundary its scripted
        #: credential source already stands on. There is deliberately no third option: a
        #: password is never stored anywhere but the vault the caller chose.
        self._vault: CredentialVault = vault or InMemoryCredentialVault()
        #: The files a person picked and has not installed yet: ``kind`` → absolute path. Kept
        #: in the provider, never in the view — the page sees a name and the path stays here.
        self._credential_picks: dict[str, Path] = {}
        #: The RFC typed into the credentials form, remembered across the pick round trips so a
        #: dialog does not erase what the person already filled in.
        self._credential_rfc = ""
        self._lock = threading.Lock()
        self._storage_detail: str | None = None
        self._workers: list[threading.Thread] = []

    def _root_path(self) -> Path | None:
        """The data root in force right now: the store's own choice first, then the seed.

        The store is asked first because a folder chosen *in this window* is already there —
        including a session launch with no settings file, where the seed never changes. The
        callable is the composition root's answer for a launch that has not chosen anything
        yet (a saved file, or ``SAT_DESCARGA_DATA_ROOT``), which is why both exist.
        """
        chosen = self._settings.root()
        return chosen if chosen is not None else self._root()

    # --- the active taxpayer -------------------------------------------------

    def _context(self) -> TaxpayerContext | Unavailable:
        """Who this launch acts for, resolved on *every* call — never cached.

        One resolver for the window and for the menu, so the header cannot name one
        taxpayer while a screen writes another's books. Resolved per request rather than
        per launch: a selection saved in ``[C]`` takes effect immediately, and a folder that
        was moved is noticed the next time somebody asks.

        **A session launch is asked for, never fallen back to.** This used to return the
        build's own client whenever there was no data root, so a production window with no
        folder chosen acted for ``AAA010101AAA`` — the client the *demo* is built around — and
        a download really did run for a taxpayer nobody had configured. ``--demo`` now asks for
        that behaviour explicitly (``session=True``), and a launch that never asked answers
        ``no_root_chosen`` instead of borrowing an identity.
        """
        if self._session:
            where = self._workspace.path if self._workspace is not None else Path(".")
            return TaxpayerContext(
                rfc=Rfc(self._rfc),
                paths=client_paths(where, self._rfc),
                profile=None,
                selection_reason="session",
            )
        return resolve_taxpayer(
            self._root_path(),
            self._settings.values().get(SettingsStore.CLIENT_FIELD),
            profiles=self._current.profiles,
        )

    def _active(self) -> str | None:
        """The active taxpayer's RFC, or ``None`` when nobody is selected."""
        context = self._context()
        return None if isinstance(context, Unavailable) else context.rfc.value

    def _context_detail(self) -> str | None:
        """Why there is no taxpayer, as the code the surface turns into words."""
        context = self._context()
        return context.reason if isinstance(context, Unavailable) else None

    # --- the storage of the chosen root --------------------------------------

    def _store(self) -> Storage:
        """The stores for the root the settings name *now*, opened on first use.

        Switching roots is a real switch: the previous connection is closed after the new
        one opens, so a run never writes into a closed handle and a failed open leaves the
        working stores exactly as they were (``[C]`` additionally opens the candidate root
        before it saves, so a picker answer that cannot work is refused rather than stored).
        """
        root = self._root_path()
        current = self._current
        if current.root == root:
            return current
        try:
            fresh = self._builder.build(root)
        except Exception:  # a root that cannot be opened is a state, not a crash
            self._storage_detail = "storage_unavailable"
            return current
        with self._lock:
            self._current = fresh
            self._storage_detail = None
        current.close()
        return fresh

    @property
    def progress(self) -> OperationState:
        """The channel the bridge polls. Read-only by protocol: no verb steers work."""
        return self._state

    @property
    def documents(self) -> DocumentRepository:
        """The projection store the fiscal stage wrote, read through its own port."""
        return self._store().documents

    @property
    def journal(self) -> JournalEntryStore:
        """The journal store the accounting stage wrote, read through its own port."""
        return self._store().journal

    @property
    def runs(self) -> PipelineRunRepository:
        """The run rows the orchestrator wrote — what ``[H]`` lists, read from its source."""
        return self._store().runs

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
        return self._store().profiles

    @property
    def settings(self) -> SettingsStore:
        """The configuration store, whose ``cliente`` is the selected contributor."""
        return self._settings

    @property
    def root(self) -> Path | None:
        """The data root this launch is acting on *now* — the one the picker saved."""
        return self._store().root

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
        self._current.close()
        return True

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
        return self._configuration_view()

    def perform(  # noqa: PLR0911 (one return per screen/action pair: clearer than a chain)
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
        if screen is ScreenName.CONFIGURE and action is ScreenAction.CHOOSE:
            return self._choose_root()
        if screen is ScreenName.CONFIGURE and action is ScreenAction.PICK:
            return self._pick_credential_file(values)
        if screen is ScreenName.CONFIGURE and action is ScreenAction.INSTALL:
            return self._install_credentials(values)
        if screen is ScreenName.VERIFY and action is ScreenAction.RUN:
            return ScreenOutcome(accepted=True, view=self._verify_view())
        if screen is ScreenName.PROCESS and action is ScreenAction.RUN:
            return self._start_process(period)
        raise ScreenRequestError(f"{screen.value} does not run {action.value}")

    # --- views ---------------------------------------------------------------

    def _download_view(self) -> DownloadView:
        """Available when there is a taxpayer to download for and the slot is free.

        Two facts, no more. A launch with no active taxpayer has nobody to ask the SAT
        about, so the screen says so — with the resolver's own reason, which distinguishes
        "no folder chosen yet" from "several taxpayers and none selected" — **and offers no
        periods**, because a month list is a claim about whose calendar it is.
        """
        detail = self._context_detail()
        if detail is not None:
            return DownloadView(periods=(), available=False, detail=detail)
        available = not self._state.running
        return DownloadView(
            periods=self._download_periods(),
            available=available,
            detail=None if available else "operation_running",
        )

    def _process_view(self) -> ProcessView:
        """Available for a taxpayer with a chart, a constancia and evidence on disk.

        Four facts, and each is a *different* answer, because each has a different fix:

        - no taxpayer ⇒ the resolver's reason (``no_root_chosen``, ``no_taxpayer``, …);
        - no chart of accounts for this RFC ⇒ ``mapping_unavailable`` (write the YAML file);
        - no constancia in ``identidad/`` ⇒ ``csf_unavailable`` (copy the PDF);
        - no extracted evidence in ``source/`` ⇒ ``no_evidence`` (download, or seed it).

        A contributor with no *profile* is not one of them: onboarding is part of the run,
        so the first operation is the one that creates it.
        """
        context = self._context()
        if isinstance(context, Unavailable):
            return ProcessView(periods=(), available=False, detail=context.reason)
        periods = self._process_periods(context)
        if self._state.running:
            return ProcessView(periods=periods, available=False, detail="operation_running")
        detail = self._process_blocker(context)
        if detail is not None:
            return ProcessView(periods=periods, available=False, detail=detail)
        return ProcessView(periods=periods, available=True)

    # --- the periods a taxpayer actually has ---------------------------------

    def _download_periods(self) -> tuple[Period, ...]:
        """The months ``[D]`` may request for the active taxpayer.

        What the installation holds for this taxpayer (the months its retained packages were
        requested for, and the months it has runs for) plus the month in progress: a request
        for the current month is a request, not evidence somebody must already own.
        """
        context = self._context()
        if isinstance(context, Unavailable):
            return ()
        return self._fixed_periods or _with_month(self._periods_for(context), self._clock.now())

    def _process_periods(self, context: TaxpayerContext | None = None) -> tuple[Period, ...]:
        """The months ``[P]`` may process: exactly the ones this taxpayer has evidence for.

        Offering anything else would offer an operation that must fail — a run for a month
        with no evidence is a per-client error (§7), not an empty success.
        """
        resolved = context if context is not None else self._context()
        if isinstance(resolved, Unavailable):
            return ()
        return self._fixed_periods or self._periods_for(resolved)

    def _periods_for(self, context: TaxpayerContext) -> tuple[Period, ...]:
        """The months this taxpayer's own rows and evidence name, newest first.

        Two sources, both the taxpayer's: the ``period`` of its Process runs and the range its
        §6 manifests recorded for the packages it retained. Nothing here reads another
        taxpayer's folder, and a month nothing names is not offered.
        """
        months = {
            run.period for run in self._session_runs(context.rfc.value) if run.period is not None
        }
        months.update(evidence_months(context.paths.source))
        periods = [_period_of(month) for month in months]
        known = [period for period in periods if period is not None]
        return tuple(sorted(known, key=lambda period: (period.year, period.month), reverse=True))

    def _require_period(self, period: Period | None, *, offered: tuple[Period, ...]) -> Period:
        """The period the caller named, if *this taxpayer* is offered it.

        The list is passed in rather than read here because the two screens offer different
        ones — and because a screen that offered a month it would refuse to run is the same
        defect in a smaller size.
        """
        if period is None:
            raise ScreenRequestError("this screen needs a period")
        if period not in offered:
            raise ScreenRequestError(f"period {period.year}-{period.month:02d} is not offered")
        return period

    def _process_blocker(self, context: TaxpayerContext) -> str | None:
        """Why this taxpayer cannot be processed right now, or ``None`` when it can.

        Asked by the view *and* by ``_start_process`` before the slot is claimed: a screen
        that offers an operation the run would refuse is the bug this method exists to
        prevent, and asking it once means the two cannot disagree.
        """
        try:
            self._store().mapping.mapping_for(context.rfc)
        except Exception:  # no chart, or a chart this build cannot read
            return "mapping_unavailable"
        if not csf_path(context).is_file():
            return "csf_unavailable"
        if not _extracted_artifacts(context.paths.source):
            return "no_evidence"
        return None

    def _configuration_view(self) -> ConfigurationView:
        """The settings form *and* the credentials form, with derived values filled by their owners.

        ``carpeta_datos`` the store already names (it holds the path; the page gets the
        name). ``regimen`` comes from the active taxpayer's persisted profile — the
        constancia is the only honest source of a régimen (§7a) — so a form with nobody
        selected shows it empty rather than defaulting to a word nobody stated.

        The credentials section is not a setting and is not stored with them: it is the FIEL
        this machine can prove it holds. It shows the file **names** the picker returned (or
        the ones already installed), and it never shows a password — ``credencial_password``
        is a write-only field whose value is always empty, which is why the page must draw it
        as a masked input rather than reading something back.
        """
        view = self._settings.view()
        regimen = ""
        context = self._context()
        if isinstance(context, TaxpayerContext) and context.profile is not None:
            regimen = context.profile.profile.regimen_fiscal.code
        fields = tuple(
            replace(field, value=regimen)
            if field.field == "regimen"
            else replace(field, action="folder")
            if field.field == SettingsStore.ROOT_FIELD
            else field
            for field in view.fields
        )
        return ConfigurationView(fields=(*fields, *self._credential_fields(context)))

    # --- the credentials section --------------------------------------------

    def _credential_fields(
        self, context: TaxpayerContext | Unavailable
    ) -> tuple[ConfigurationField, ...]:
        """The four values the credentials form draws, in the order a person fills them in.

        ``credencial_rfc`` is typed and defaults to the taxpayer the window is acting for, so
        the common case is "the one already selected". ``credencial_cer``/``credencial_llave``
        are read-only: the picker fills them, and what they carry is a file *name* —
        a host path would be B5's defect. The password is masked and always empty.
        """
        installed = self._installed_names(context)
        selected = "" if isinstance(context, Unavailable) else context.rfc.value
        return (
            ConfigurationField(
                field=CREDENTIAL_RFC_FIELD,
                value=self._credential_rfc or selected,
                group=CREDENTIALS_GROUP,
            ),
            ConfigurationField(
                field=CREDENTIAL_CERTIFICATE_FIELD,
                value=self._picked_name("certificate") or installed.certificate,
                read_only=True,
                action="certificate",
                group=CREDENTIALS_GROUP,
            ),
            ConfigurationField(
                field=CREDENTIAL_KEY_FIELD,
                value=self._picked_name("private_key") or installed.private_key,
                read_only=True,
                action="private_key",
                group=CREDENTIALS_GROUP,
            ),
            ConfigurationField(
                field=CREDENTIAL_PASSWORD_FIELD,
                value="",
                secret=True,
                group=CREDENTIALS_GROUP,
            ),
        )

    def _picked_name(self, kind: str) -> str:
        """The name of the file the picker returned for ``kind``, or empty."""
        path = self._credential_picks.get(kind)
        return "" if path is None else Path(path).name

    def _installed_names(self, context: TaxpayerContext | Unavailable) -> _PairNames:
        """The names of the pair already installed for the active taxpayer, or two empties.

        Read from the disk on every view so the form tells the truth after an installation
        (and after somebody deletes a file behind the application's back). A resolver that
        refuses — no folder, an ambiguous pair — is drawn as *nothing installed* here: the
        refusal belongs to the run, and a form that could not open would hide the field a
        person needs to fix it.
        """
        if isinstance(context, Unavailable):
            return _PairNames()
        root = self._root_path()
        if root is None:
            # Nothing chosen yet: there is no folder to look in, and an empty pair is the truth.
            return _PairNames()
        try:
            paths = client_paths(root, context.rfc.value)
            cer_path, key_path = resolve_fiel_pair(paths)
        except (SetupError, OSError):
            return _PairNames()
        return _PairNames(certificate=cer_path.name, private_key=key_path.name)

    def _history_view(self, record: str | None) -> HistoryView:
        """The recorded Process runs, read from the repository that wrote them.

        Process history, not download history: a ``PipelineRun`` is §7's own record of one
        flow execution, so the list is the application's rows rather than a list the screen
        kept for itself. It reads through the same lock the unit of work holds, because a
        run in flight writes to the same connection: the alternative is a read that lands
        inside a document's transaction and reports half of it.
        """
        storage = self._store()
        lock = storage.lock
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
                # *of*, and saying "no runs" would blame the month for it. The reason is the
                # resolver's own, so "no folder chosen", "nobody selected among several" and
                # "nothing configured" stay distinguishable here too.
                return HistoryView(records=(), detail=self._context_detail() or NO_TAXPAYER)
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

        The read takes the store's lock even when the caller already holds it (it is an
        ``RLock``): ``pipeline_runs`` is read from the History screen, from the period lists and
        from a worker's writes on one shared connection, and a read that skipped the lock would
        be reading that connection mid-transaction.
        """
        if client is None:
            return ()
        storage = self._store()
        lock = storage.lock
        with lock if lock is not None else nullcontext():
            mine = [
                run
                for run in storage.runs.for_client(Rfc(client))
                if run.flow is PipelineFlow.PROCESS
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
        output_dir = self._store().output_dir
        for kind, name in names.items():
            present = output_dir is not None and (output_dir / name).is_file()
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
        """Six local probes: what this installation can do, without a secret or a socket.

        Every check is a real one, and every one is *local*: B5 forbids reading a key, and
        a readiness screen that called the SAT would be reporting someone else's uptime. The
        credential check asks the *source* whether it could resolve an identity for this
        client — never what the key says — and the fiscal check parses a CFDI with the
        production parser, which is the only way to know the parser still works.

        The probes answer for the *active* taxpayer and for nobody else (§7): ``settings``
        asks whether the configuration is complete for them, ``storage`` whether the chosen
        folder can be written into, ``evidence`` whether this taxpayer's own packages are on
        disk, and ``mapping`` whether *their* chart resolves every role a rule can name.

        A missing FIEL is **not** a failing check: the scripted credential boundary supplies
        the identity for offline accounting, so ``identity`` reports what the boundary can do.
        What the installation cannot claim is a live SAT session, which this screen never
        claimed in the first place.

        A *live* launch answers the same check from the installation itself: composition
        injects a probe that reads the certificate, the key file beside it and the certificate's
        validity window — public data — and never the password or the key's contents. What the
        row therefore states is **identity readiness**: the FIEL is present, it is this client's
        and it is in force. It does **not** state that the password is available or that
        authentication would succeed; whether that key opens is decided where the password is
        (``[C]``'s installation and every run's resolve), whose refusal names the reason
        (``missing_password``, ``invalid_password``, ``private_key_mismatch``). The row's label
        says so too — ``IDENTIDAD FIEL``, not "credential verified".
        """
        active = self._active()
        storage = self._store()
        checks = (
            self._probe("identity", lambda: self._identity_ready(active)),
            self._probe("settings", self._settings.complete),
            self._probe("storage", lambda: storage.root is not None and self._settings.writable()),
            self._probe("evidence", lambda: active is not None and self._evidence_present(active)),
            self._probe("mapping", lambda: active is not None and self._mapping_resolves(active)),
            self._probe("fiscal", self._fiscal_parses),
        )
        failed = [check for check in checks if not check.ok]
        if not failed:
            level, detail = VerificationLevel.READY, None
        elif not checks[0].ok:
            level, detail = VerificationLevel.FAILED, "identity_unavailable"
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

    def _identity_ready(self, client: str | None) -> bool:
        """Is this client's FIEL *identity* present, theirs, and in force? (§7)

        **Identity, not credentials**: a live launch answers from the installation (composition's
        ``certificate_ready`` probe — certificate, the key file beside it, the RFC it declares,
        its validity window), a scripted one from the source that supplies its identities. Both
        are *real* answers about their own boundary, which is what makes the check worth drawing.

        Neither answer is about the password. A row that said "credentials" would imply this
        established that a run can authenticate; it establishes that the identity is there and
        current, and the password is proven where it is used.
        """
        if client is None:
            return False
        probe = self._credentials_probe
        if probe is None:
            return self._credentials.can_resolve(client)
        root = self._root_path()
        return root is not None and probe(root, client)

    def _evidence_present(self, client: str) -> bool:
        """This taxpayer holds at least one raw package and one extracted artifact (§6).

        Both halves, because §6 says the raw ZIP is the authoritative evidence and the
        extracted XML is what a run reads: a folder with only one of them is half an
        installation, and reporting "evidence" for it would promise a run that cannot start.
        """
        source = client_paths(self._root_path() or Path("."), client).source
        return bool(_raw_packages(source)) and bool(_extracted_artifacts(source))

    def _mapping_resolves(self, client: str) -> bool:
        """The chart this client books with resolves every role a rule can name.

        Asked for the *active* taxpayer and for nobody else: a chart is a client's own
        versioned artifact, so with no taxpayer selected there is no chart to report on.
        """
        try:
            mapping: AccountMapping = self._store().mapping.mapping_for(Rfc(client))
        except Exception:
            return False
        return mapping.unresolved(AccountRole) == ()

    def _fiscal_parses(self) -> bool:
        """The production parser still reads a committed CFDI into the document it names.

        A parser smoke test, not a claim about anybody's evidence: the bytes are this build's
        own synthetic fixture, so a passing check says "the parser works", and the
        ``evidence`` probe is the one that speaks about the taxpayer's own files.
        """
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

        The taxpayer is resolved before the claim and handed to the worker, so one download
        names one client from its first request to its last: a selection changed while the
        operation runs cannot make its report describe two taxpayers. No active taxpayer
        means no request at all — the refusal comes before the slot, before any write and
        before anything leaves this machine.

        The refusal comes before the period check too, because "there is nobody to download
        for" is the fact a person can act on; "that month is not offered" would be a
        complaint about a list this screen is not offering either.

        The SAT client is built here — **once per run** (Q-D) — and not in the worker,
        because that construction is where §7's readiness lives: the client folder, the FIEL
        pair, the certificate's own RFC and window, and a password the keyring actually
        holds. Building it first turns "no FIEL" into a named refusal a person can fix,
        instead of a slot claimed for a run that could never issue a request.
        """
        context = self._context()
        if isinstance(context, Unavailable):
            return ScreenOutcome(accepted=False, detail=context.reason, view=self._download_view())
        chosen = self._require_period(period, offered=self._download_periods())
        if self._state.running:
            # Asked before the client is built: a session costs a keyring read and a key
            # unwrap, and an operation already in flight would discard it unused.
            return ScreenOutcome(
                accepted=False, detail="operation_running", view=self._download_view()
            )
        try:
            client = self._client_for(context)
        except SetupError as error:
            return ScreenOutcome(
                accepted=False, detail=error.problem.value, view=self._download_view()
            )
        if not self._state.begin(ScreenName.DOWNLOAD.value):
            return ScreenOutcome(
                accepted=False, detail="operation_running", view=self._download_view()
            )
        self._start_worker(
            lambda: self._run_download(chosen, context, client), name="sat-desktop-download"
        )
        return ScreenOutcome(accepted=True, view=self._download_view())

    def _run_download(
        self, period: Period, context: TaxpayerContext, client: SatDownloadClient
    ) -> None:
        """Run the SAT round-trip through the facade, then report what it retained (§6, §7).

        The query is built **once** and handed to the one thing that owns the rest of the
        chain: ``SatDownloadClient.download_and_ingest_run`` downloads, stamps each package's
        §6 manifest from the request that actually produced it, stores the raw artifact and
        extracts it. Rebuilding either the query or the manifest here is what the CLI never
        does, and it is how the two surfaces drifted apart.

        Failures are three different facts and stay separate:

        - a **typed SAT refusal** is a verdict about the run, and each has its own code;
        - a **classified non-clean answer** is *data*, not an exception: it arrives in the
          outcome and is reported as such (5004 included, which is why "no CFDI" is not an
          error here);
        - an **unexpected exception** is a defect: it is recorded with its traceback and
          reported as ``internal_error``, never folded into a SAT verdict (Q-E).
        """
        query = self._query_for(period, context.rfc.value)
        try:
            run = client.download_and_ingest_run(query)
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
        except Exception as error:  # a defect, recorded rather than classified
            _LOGGER.exception(
                "unexpected failure downloading %s for %s: %s",
                query.date_range,
                context.rfc.value,
                type(error).__name__,
            )
            self._state.finish(self._report(False, detail="internal_error"))
            return
        self._state.finish(self._report(True, outcome=run.outcome, retained=len(run.artifacts)))

    def _report(
        self,
        accepted: bool,
        *,
        outcome: DownloadOutcome | None = None,
        detail: str | None = None,
        retained: int = 0,
    ) -> OperationReport:
        """Turn the use case's own outcome into a report.

        Every field here comes from the ``DownloadOutcome`` — package count and the
        classification the use case decided. Nothing is estimated.

        A download is *not* history: a ``HistoryRecord`` is a persisted §7 run, and the
        Download flow does not write one, so a row invented here would be a run the
        application never recorded. Its result belongs to its report.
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
            documents=retained,
            detail=code,
        )

    # --- the process operation -----------------------------------------------

    def _start_process(self, period: Period | None) -> ScreenOutcome:
        """Claim the one operation slot and run the Process flow on its own thread.

        The refusals come **before** the slot is claimed, because none of them is a failure
        of a run: nobody selected, no chart of accounts for this taxpayer, no constancia, no
        evidence. Each has its own code, so the screen can say which file is missing instead
        of "one check failed". The period check comes last, for the same reason it does in
        ``_start_download``: a reason a person can act on outranks a complaint about a list.
        """
        context = self._context()
        if isinstance(context, Unavailable):
            return ScreenOutcome(accepted=False, detail=context.reason, view=self._process_view())
        blocker = self._process_blocker(context)
        if blocker is not None:
            return ScreenOutcome(accepted=False, detail=blocker, view=self._process_view())
        chosen = self._require_period(period, offered=self._process_periods(context))
        if not self._state.begin(ScreenName.PROCESS.value):
            return ScreenOutcome(
                accepted=False, detail="operation_running", view=self._process_view()
            )
        self._start_worker(lambda: self._run_process(chosen, context), name="sat-desktop-process")
        return ScreenOutcome(accepted=True, view=self._process_view())

    def _run_process(self, period: Period, context: TaxpayerContext) -> None:
        """Run the one Process use case over *this taxpayer's* evidence and report its run.

        Everything the flow reads is resolved from the context, once: the artifacts from
        ``<client>/source/extracted``, the constancia from ``<client>/identidad``, the chart
        from ``<root>/mappings/<RFC>.yaml``. The orchestrator still owns the sequence and the
        failure rules, so the only thing left here is the slot; an exception means no run came
        back, and the report says exactly that rather than classifying the fault itself.
        """
        month = f"{period.year:04d}-{period.month:02d}"
        artifacts = _extracted_artifacts(context.paths.source)
        try:
            csf = csf_path(context).read_bytes()
        except OSError:
            self._state.finish(self._report_process_failure("csf_unavailable"))
            return
        try:
            run = self._process_for(context).run(
                artifacts,
                client_rfc=context.rfc,
                period=month,
                run_id=process_run_id(context.rfc, month),
                csf=csf,
                # No FIEL is read in a scripted installation (B5, and Increment F owns live
                # authentication), so §7a's three-way check runs two-way: the configured
                # taxpayer and the constancia must agree, and the certificate leg returns the
                # day a real credential source is wired.
                cert_rfc=context.rfc,
            )
        except Exception:  # one generic answer: the run explains every expected failure
            self._state.finish(self._report_process_failure("operation_failed"))
            return
        self._state.finish(self._process_report(run))

    def _report_process_failure(self, detail: str) -> OperationReport:
        return OperationReport(
            operation=ScreenName.PROCESS.value,
            accepted=False,
            finished=True,
            detail=detail,
        )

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
        output_dir = self._store().output_dir
        if output_dir is None or not output_dir.is_dir():
            return ()
        return tuple(sorted(path.name for path in output_dir.iterdir() if path.is_file()))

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

    def _save(self, values: Mapping[str, str] | None) -> ScreenOutcome:
        """Store the settings form — and only the settings form.

        The configuration panel carries two groups over one submit, and this is one of the two
        places that keeps them apart: a ``credencial_*`` value that arrives here is dropped
        rather than handed to the store, because the store's own answer would be
        ``unknown_field`` and that would blame the page for a field it drew correctly. The
        other half of the pair is ``_install_credentials``, which reads only its own group.
        """
        submitted = {
            name: text for name, text in (values or {}).items() if name not in CREDENTIAL_FIELDS
        }
        errors = self._settings.save(submitted)
        view = self._configuration_view()
        if errors:
            return ScreenOutcome(
                accepted=False, detail="invalid_configuration", errors=errors, view=view
            )
        # "saved" only when there is a file behind it: the store is the one that knows
        # whether this value survives the window, so the screen asks it instead of assuming.
        detail = "saved" if self._settings.durable else "saved_for_session"
        return ScreenOutcome(accepted=True, detail=detail, view=view)

    def _choose_root(self) -> ScreenOutcome:
        """Ask the window for a folder, prove it works, then record it.

        The order is what makes a failed switch harmless: the candidate root is opened
        *before* the setting is written, so a folder that cannot hold a database is refused
        with the working stores — and the previous setting — untouched. Only a root that
        already opened becomes the configuration, which is why there is no half-switched
        state to recover from.
        """
        pick = self._dialog.choose(purpose="data_root")
        if pick.state is DirectoryChoice.UNAVAILABLE:
            return ScreenOutcome(
                accepted=False, detail="directory_unavailable", view=self._configuration_view()
            )
        if pick.state is DirectoryChoice.CANCELLED or pick.path is None:
            return ScreenOutcome(
                accepted=False, detail="directory_cancelled", view=self._configuration_view()
            )
        candidate = Path(pick.path)
        reason = root_refusal(candidate)
        if reason is not None:
            return ScreenOutcome(
                accepted=False,
                detail="invalid_configuration",
                errors=(FieldError(field=SettingsStore.ROOT_FIELD, reason=reason),),
                view=self._configuration_view(),
            )
        try:
            fresh = self._builder.build(candidate)
        except Exception:
            return ScreenOutcome(
                accepted=False, detail="storage_unavailable", view=self._configuration_view()
            )
        errors = self._settings.choose_root(candidate)
        if errors:
            fresh.close()
            return ScreenOutcome(
                accepted=False,
                detail="invalid_configuration",
                errors=errors,
                view=self._configuration_view(),
            )
        with self._lock:
            previous, self._current = self._current, fresh
        previous.close()
        detail = "directory_chosen" if self._settings.durable else "directory_chosen_for_session"
        return ScreenOutcome(accepted=True, detail=detail, view=self._configuration_view())

    # --- the credentials section --------------------------------------------

    def _pick_credential_file(self, values: Mapping[str, str] | None) -> ScreenOutcome:
        """Ask the window for one of the two FIEL files, and remember where it is.

        The answer never becomes a value on the wire: the provider keeps the absolute path and
        the form draws the file's *name*, which is the same rule the data folder follows (B5).
        A pick that is cancelled or unavailable changes nothing and says which it was — a
        dialog is a question, not a requirement.
        """
        kind = (values or {}).get("file", "").strip()
        if kind not in _CREDENTIAL_KINDS:
            return ScreenOutcome(
                accepted=False, detail="invalid_configuration", view=self._configuration_view()
            )
        self._remember_typed_rfc(values)
        pick = self._file_dialog.choose_file(
            purpose=f"credential_{kind}", extensions=(_CREDENTIAL_KINDS[kind],)
        )
        if pick.state is FileChoice.UNAVAILABLE:
            return ScreenOutcome(
                accepted=False, detail="file_unavailable", view=self._configuration_view()
            )
        if pick.state is FileChoice.CANCELLED or pick.path is None:
            return ScreenOutcome(
                accepted=False, detail="file_cancelled", view=self._configuration_view()
            )
        self._credential_picks[kind] = Path(pick.path)
        return ScreenOutcome(accepted=True, detail="file_chosen", view=self._configuration_view())

    def _install_credentials(self, values: Mapping[str, str] | None) -> ScreenOutcome:
        """Run the one credential installation this window offers (§7, §7a).

        The refusals come back as *field* reasons wherever one input is to blame, so the form
        can point at it: the certificate field for a missing file, the password field for a key
        that will not open, the RFC field for a certificate of another taxpayer. A refusal about
        the pair as a whole — no data folder, an unreachable keyring — is reported under
        ``credenciales``.

        ``confirm`` is the person's answer to "there are different credentials installed; replace
        them?". Without it the use case refuses, and this method turns that refusal into the
        ``credentials_confirm_replace`` detail the page draws a confirmation button for. The
        password is passed straight through and is never stored, echoed or logged here.
        """
        submitted = values or {}
        self._remember_typed_rfc(submitted)
        root = self._root_path()
        if root is None:
            return ScreenOutcome(
                accepted=False, detail="no_root_chosen", view=self._configuration_view()
            )
        missing = tuple(
            FieldError(field=name, reason="required")
            for kind, name in _CREDENTIAL_FIELDS_BY_KIND
            if kind not in self._credential_picks
        )
        if missing:
            return ScreenOutcome(
                accepted=False,
                detail="invalid_configuration",
                errors=missing,
                view=self._configuration_view(),
            )
        try:
            installed = self._credentials_installation().install(
                data_root=root,
                client_rfc=submitted.get(CREDENTIAL_RFC_FIELD, ""),
                certificate=self._credential_picks["certificate"],
                private_key=self._credential_picks["private_key"],
                password=submitted.get(CREDENTIAL_PASSWORD_FIELD, ""),
                confirm_replace=submitted.get("confirm", "") not in {"", "0"},
            )
        except SetupError as error:
            return self._credentials_refused(error)
        return self._credentials_installed(installed)

    def _credentials_refused(self, error: SetupError) -> ScreenOutcome:
        """A ``SetupError`` as the form's own answer: which field, and which reason."""
        if error.problem is SetupProblem.CREDENTIALS_CONFIRMATION_REQUIRED:
            # Not an error on a field: the person has to decide something, and the page draws
            # the button that says what.
            return ScreenOutcome(
                accepted=False,
                detail="credentials_confirm_replace",
                view=self._configuration_view(),
            )
        field = _CREDENTIAL_FIELD_FOR.get(error.problem, CREDENTIALS_FORM_FIELD)
        return ScreenOutcome(
            accepted=False,
            detail="invalid_configuration",
            errors=(FieldError(field=field, reason=error.problem.value),),
            view=self._configuration_view(),
        )

    def _credentials_installed(self, installed: CredentialInstallation) -> ScreenOutcome:
        """A successful installation: forget the picks, remember the RFC, say what happened."""
        self._credential_picks.clear()
        self._credential_rfc = installed.client_rfc.value
        if not installed.cleaned:
            # The credential is installed and correct; only the cleanup did not finish. A window
            # has no console, so the diagnostic goes to the log — it names the taxpayer and
            # nothing else, and the next launch retries the cleanup through the journal.
            _LOGGER.warning(
                "credenciales instaladas con limpieza pendiente para %s",
                installed.client_rfc.value,
            )
        if installed.replaced:
            detail = "credentials_replaced"
        elif installed.unchanged:
            detail = "credentials_unchanged"
        else:
            detail = "credentials_installed"
        return ScreenOutcome(accepted=True, detail=detail, view=self._configuration_view())

    def _remember_typed_rfc(self, values: Mapping[str, str] | None) -> None:
        """Keep what the person typed in ``credencial_rfc`` across a pick round trip.

        A dialog answer returns the whole view, and a field the page had not submitted yet would
        otherwise be redrawn empty — losing the taxpayer the person just typed. Only this value
        is kept: nothing else in the credentials form is a draft, and the password especially is
        not one.
        """
        typed = (values or {}).get(CREDENTIAL_RFC_FIELD)
        if typed is not None:
            self._credential_rfc = typed.strip().upper()

    def _credentials_installation(self) -> InstallCredentialsUseCase:
        """The installer, wired to this launch's vault and clock — the real use case (§7).

        Built per call rather than held: the vault and the clock are the provider's, and the
        store resolves the data root per call because ``[C]`` can change it.
        """
        return InstallCredentialsUseCase(
            store=FilesystemCredentialStore(),
            validate=validate_pair,
            vault=self._vault,
            clock=self._clock,
        )

    # --- the collaborators one operation is built from -----------------------

    def _client_for(self, context: TaxpayerContext) -> SatDownloadClient:
        """The one download client this **run** uses — live when composition says so (§7).

        One client per run, and the run is one operation: the FIEL is read and proven once,
        one SAT session is opened, and every unit the operation requests goes through it
        (Q-D). Building one per unit would re-read a secret and re-authenticate for work that
        is already authorised.

        Three shapes, in priority order, and each is a *composition* decision rather than a
        screen's:

        - a ``client_factory`` — production, which owns the ``satcfdi`` session;
        - an injected ``executor`` — a test driving a screen against a stand-in;
        - nothing — the scripted gateway, which is what a demo and every offline test use.

        The two scripted shapes still leave through the *same* facade as production, so the
        manifest, the retention and the counts a test asserts are the ones a live run
        produces.
        """
        if self._client_factory is not None:
            root = self._root_path()
            if root is None:  # a factory needs an installation to read an identity from
                raise SetupError(
                    "no hay carpeta de datos para resolver la FIEL",
                    problem=SetupProblem.CLIENT_NOT_FOUND,
                )
            return self._client_factory(context=context, root=root, progress=self._state)
        executor = (
            self._executor_override
            if self._executor_override is not None
            else self._scripted_executor_for(context)
        )
        return SatDownloadClient(
            executor=executor,
            ingester=self._ingestion_for(context),
            clock=self._clock,
            versions=self._versions,
            policy_version=1,
        )

    def _scripted_executor_for(self, context: TaxpayerContext) -> ExecuteDownloadUseCase:
        """The download use case over the *scripted* boundary, for a demo or a test.

        The identity is resolved here, from the context, instead of once at composition time:
        a scripted source that answered the same RFC for every taxpayer would sign B's
        request with A's identity, which is the defect this method exists to close.
        """
        if self._executor_override is not None:
            return self._executor_override
        policy = self._policy
        return ExecuteDownloadUseCase(
            identity=self._credentials.resolve(context.rfc.value),
            auth=self._sat,
            requests_gw=self._sat,
            verifier=self._sat,
            downloader=self._sat,
            repository=self._repository,
            clock=self._clock,
            backoff=ExponentialBackoff(policy),
            polling=policy,
            sleeper=NoopSleeper(),
            progress=self._state,
        )

    def _ingestion_for(self, context: TaxpayerContext) -> IngestDownloadedPackageUseCase:
        """The §6 ingestion for this taxpayer's own ``source/`` — raw store, then extractor.

        Both are the production adapters, rooted at the client's folder: the raw store's
        name-is-its-hash rule and the extractor's bounds are what decide whether the bytes
        are evidence, and a taxpayer's packages can only land under that taxpayer's source.
        It is handed to the facade rather than called here, so the window stores a package on
        exactly the path the standalone downloader does (§6, DIV-11).
        """
        return IngestDownloadedPackageUseCase(
            sink=FilesystemSourceArtifactSink(context.paths.source),
            extractor=SafeZipExtractor(
                context.paths.source,
                ExtractionPolicy(max_total_bytes=64 * 1024 * 1024, max_entries=1_000),
            ),
        )

    def _process_for(self, context: TaxpayerContext) -> ExecuteProcessUseCase:
        """The Process flow for this taxpayer, wired per operation from the context.

        Every path here is the client's own: ``source/extracted`` is what the fiscal stage
        reads, ``identidad`` is where the constancia is retained, and ``<root>/output`` is
        where the reports land. The *stores* are shared with the provider (they are the
        isolation-critical objects), so ``[H]`` and the header read the rows this run wrote.
        """
        if self._process_override is not None:
            return self._process_override
        storage = self._store()
        return _process_use_case(
            source=context.paths.source,
            identity=context.paths.identity,
            clock=self._clock,
            documents=storage.documents,
            journal=storage.journal,
            runs=storage.runs,
            mapping=storage.mapping,
            profiles=storage.profiles,
            flags=storage.flags,
            csf_artifacts=storage.csf_artifacts,
            transactions=storage.transactions,
            ledger=storage.ledger,
            output_dir=storage.output_dir,
        )


def build_screen_provider(  # noqa: PLR0913 (each argument selects one boundary or input)
    *,
    gateway: SatGateway | None = None,
    settings_path: Path | None = None,
    periods: tuple[Period, ...] | None = None,
    rfc: str = DEMO_RFC,
    session: bool = False,
    workdir: Path | None = None,
    output_dir: Path | None = None,
    process: ExecuteProcessUseCase | None = None,
    executor: ExecuteDownloadUseCase | None = None,
    credentials: ScriptedCredentialSource | None = None,
    profiles: ContributorProfileRepository | None = None,
    mapping: MappingProvider | None = None,
    dialog: DirectoryChooser | None = None,
    file_dialog: FileChooser | None = None,
    vault: CredentialVault | None = None,
    db_path: Path | None = None,
    data_root: Path | None = None,
    root_provider: Callable[[], Path | None] | None = None,
    client_factory: DownloadClientFactory | None = None,
    versions: VersionInfo | None = None,
    credentials_probe: CredentialsProbe | None = None,
) -> ScreenProvider:
    """Wire the real provider. This function is the one place concretes are named.

    ``periods`` is ``None`` for a production launch, and then the screens derive them from the
    active taxpayer's own evidence and runs. ``--demo`` passes ``DEMO_PERIODS`` **and**
    ``session=True``: a drawing of the screen needs months to draw and a client to draw them
    for, and both used to arrive by accident (a module constant, and a fallback inside
    ``_context``) which is how a real launch with nothing configured acted for the demo's
    client. Here they are one explicit request.

    Offline (and in every test) the SAT boundary is ``ScriptedSatGateway``; a production launch
    passes ``client_factory`` and then the SAT boundary is the live ``satcfdi`` session that
    ``composition.downloader`` builds, with ``SystemClock`` and ``ThreadSleeper`` behind it.
    Every use case, store and policy is the real one either way — only the external boundaries
    and the storage are demo-scoped.

    ``versions`` and ``credentials_probe`` belong to the same decision: they are what the
    installation can *state* about itself (§6 manifest provenance) and what it can *prove*
    without a secret (§7 readiness). A launch that supplies neither is a scripted one, and
    says so by stamping ``"desconocida"`` rather than a version it never read.

    ``workdir`` is where a session launch keeps its retained originals: a caller supplies a
    directory to keep a test hermetic, and then that directory is the caller's — ``close()``
    will not remove it. A launch that supplies nothing gets a workspace this provider *owns*,
    and ``close()`` removes it once no operation is still reading from it. ``process`` and
    ``executor`` let a test drive a screen against a stand-in; production never passes them.
    ``mapping``, ``profiles``, ``dialog`` and ``file_dialog`` are injected the same way — a test
    supplies a chart, a store or a picker double instead of the real ones this function would
    build. ``vault`` is the store the credentials section writes a password to: composition
    passes the OS keyring, and a scripted launch gets the in-memory one, because a scripted
    launch has no keyring to reach and no password to keep.

    ``db_path`` overrides the database *file*; by default it is
    ``<root>/sat-descarga.sqlite3``, so the database follows the folder the person chose.
    The three stores that participate in a unit of work — documents, review flags and the
    journal — are built with ``commit=False``, because ``SqliteUnitOfWork`` is the
    transaction boundary and their own COMMIT would end the unit early. The connection, and
    the one lock it shares with the History read, live in the :class:`Storage` the provider
    closes in ``close()``.

    ``data_root`` is the installation the screens act *for* — the seed this launch resolves
    until a saved ``carpeta_datos`` replaces it (see ``root_provider``). Given ``None`` and no
    saved root (a demo launch, a test, a session with no installation chosen) there are no
    folders to resolve against and the provider keeps ``rfc``, the session client.

    ``root_provider`` is how a *live* root reaches the provider: composition passes a callable
    that reads the settings and the environment on every request, so a folder chosen in ``[C]``
    is the one the next operation uses, with no restart.
    """
    sat = gateway or ScriptedSatGateway(
        (RequestState.COMPLETED, "5000", ("P1", "P2", "P3")),
    )
    state = OperationState()
    repository = InMemoryRequestRepository()
    settings = _settings_store(settings_path, data_root)
    credentials = credentials or ScriptedCredentialSource(rfc)
    clock = FixedClock()
    policy = PollingPolicy(
        initial_delay=timedelta(seconds=1),
        max_delay=timedelta(seconds=4),
        timeout=timedelta(hours=1),
    )
    workspace = SourceWorkspace.at(workdir) if workdir is not None else SourceWorkspace.create()
    session_root = workspace.path
    session_root.mkdir(parents=True, exist_ok=True)
    root_provider = root_provider or (lambda: data_root)
    builder = _StorageBuilder(
        session_root=session_root,
        db_path=db_path,
        output_dir=output_dir,
        profiles=profiles,
        mapping=mapping,
    )
    return DesktopScreenProvider(
        builder=builder,
        storage=builder.build(root_provider()),
        settings=settings,
        state=state,
        repository=repository,
        sat=sat,
        credentials=credentials,
        clock=clock,
        policy=policy,
        periods=periods,
        rfc=rfc,
        session=session,
        root=root_provider,
        dialog=dialog,
        file_dialog=file_dialog,
        vault=vault,
        workspace=workspace,
        executor=executor,
        process=process,
        client_factory=client_factory,
        versions=versions,
        credentials_probe=credentials_probe,
    )


def _settings_store(settings_path: Path | None, data_root: Path | None) -> SettingsStore:
    """The configuration store, with the taxpayer list read live.

    ``clients`` is a closure rather than a snapshot: the folders under the data root change
    while the window is open (a taxpayer is added, a folder is moved), and a dropdown built
    from a list read at launch would offer choices that no longer exist. The root itself is
    read through the store, so a root chosen in ``[C]`` immediately becomes the folder the
    choices come from.
    """
    store: SettingsStore
    store = SettingsStore(
        settings_path,
        clients=lambda: _known_clients(store.root() or data_root),
    )
    return store


def _known_clients(root: Path | None) -> tuple[str, ...]:
    """The RFC-named folders under ``root``; none when there is no root to read."""
    if root is None:
        return ()
    try:
        return known_clients(root)
    except Exception:  # an unreadable root offers nothing instead of raising
        return ()


def _process_use_case(  # noqa: PLR0913 (each argument is one store the provider shares)
    *,
    source: Path,
    identity: Path,
    clock: Clock,
    documents: DocumentRepository,
    journal: JournalEntryStore,
    runs: PipelineRunRepository,
    mapping: MappingProvider,
    profiles: ContributorProfileRepository,
    flags: ReviewFlagStore | None = None,
    csf_artifacts: CsfArtifactRepository | None = None,
    transactions: UnitOfWork | None = None,
    ledger: LedgerQuery,
    output_dir: Path | None = None,
) -> ExecuteProcessUseCase:
    """The Process flow's one owner, wired for **one taxpayer's own folders**.

    Every capability the orchestrator sequences is a production adapter: pypdf for the
    constancia, the zip extractor and the filesystem reader for the package, satcfdi for the
    fiscal parse and the signature verdict, §6's projection, and §8's rules behind the real
    `PostingEligibilityValidator`.

    Every *path* is the client's: ``source`` holds the raw packages and the extracted XMLs the
    fiscal stage reads, ``identity`` holds the constancia the onboarding stage retains, and
    ``output_dir`` is where the period's reports land. That is what makes one taxpayer's run
    unable to read another's evidence: there is no path here that is not derived from the
    context, and no shared folder to fall back to.

    The stores are *shared with the provider*: ``documents``, ``journal``, ``runs``,
    ``flags``, ``csf_artifacts``, ``transactions`` and ``ledger`` are handed in rather than
    built here, so ``[H]`` reads the rows this orchestrator wrote instead of a copy the screen
    kept. The unit of work in particular has to be the caller's: with a database it is the one
    holding the lock *and* the connection the journal writes through, so a second one built
    here would serialize nothing and commit nothing.
    """
    unit = transactions if transactions is not None else InMemoryUnitOfWork()
    sink = None if output_dir is None else FilesystemOutputSink(output_dir)
    return ExecuteProcessUseCase(
        profiles=profiles,
        runs=runs,
        stage=ProcessDocumentsUseCase(
            reader=FilesystemExtractedXmlReader(source),
            parser=SatcfdiFiscalParser(),
            verifier=SatcfdiSignatureVerifier(),
            projector=project_document,
            documents=documents,
            flags=flags if flags is not None else InMemoryReviewFlagStore(),
            transactions=unit,
            clock=clock,
            # The run's period decides which artifacts the stage books (§7): the month comes
            # from each document's own header ``Fecha`` (§8a), read before the parser runs.
            months=XmlHeaderMonthReader(),
        ),
        clock=clock,
        onboarding=OnboardContributorUseCase(
            sink=FilesystemCsfArtifactSink(identity, clock.now),
            parser=PdfCsfParser(),
            resolver=resolve_contributor_profile,
            artifacts=(
                csf_artifacts if csf_artifacts is not None else InMemoryCsfArtifactRepository()
            ),
            profiles=profiles,
            clock=clock,
        ),
        ingestion=IngestDownloadedPackageUseCase(
            sink=FilesystemSourceArtifactSink(source),
            extractor=SafeZipExtractor(
                source, ExtractionPolicy(max_total_bytes=64 * 1024 * 1024, max_entries=1_000)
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
            obligation=_profile_obligation(profiles),
        ),
        transactions=unit,
    )


def _profile_obligation(
    profiles: ContributorProfileRepository,
) -> Callable[[Rfc], DiotObligation]:
    """§9's obligation, read from the persisted profile the onboarding stage wrote.

    Never from the layout profile: whether this client files a DIOT is a fiscal fact about the
    contributor (§7a), and every taxpayer answers it from their own CSF-derived record.
    """

    def resolve(client_rfc: Rfc) -> DiotObligation:
        return diot_obligation(profiles.latest(client_rfc))

    return resolve
