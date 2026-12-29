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

Two capabilities this surface **does not claim**, stated so nobody infers them from a
progress bar:

- **No user cancellation.** A download run walks every selected month/direction to its
  terminal answer; the operation channel is read-only and offers no way to stop it.
- **No interrupted-run resumption.** The request repository is in memory for the length
  of the process. A window closed mid-run keeps its retained §6 evidence on disk, but it
  does not resume the request that was in flight when it closed, and there is no durable
  request store to resume *from*.
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Final, Protocol

from sat_descarga_masiva.application.chart_draft import (
    SEED_VERSION,
    ChartDraft,
    InvalidChartDraft,
    build_draft,
    generate_skeleton,
    highest_integer_version,
)
from sat_descarga_masiva.application.policies.backoff import ExponentialBackoff, PollingPolicy
from sat_descarga_masiva.application.policies.download import query_for_month
from sat_descarga_masiva.application.policies.extraction import ExtractionPolicy
from sat_descarga_masiva.application.policies.periods import Month, WindowError, download_window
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
    DownloadUnitOutcome,
    OperationReport,
    ProgressSnapshot,
    StageCount,
    UnitStatus,
)
from sat_descarga_masiva.application.ports.desktop_screens import (
    AccountRow,
    AccountsView,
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
    ReadinessItem,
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
    MetadataSnapshotStore,
    PipelineRunRepository,
    ReviewFlagStore,
)
from sat_descarga_masiva.application.ports.progress import (
    Activity,
    ProgressReporter,
    UnitProgress,
)
from sat_descarga_masiva.application.ports.services import Clock, CredentialVault, Sleeper
from sat_descarga_masiva.application.ports.source import DownloadedQueries
from sat_descarga_masiva.application.ports.status import StatusVerificationPolicy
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
from sat_descarga_masiva.application.use_cases.resolve_status import ResolveStatusUseCase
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
from sat_descarga_masiva.domain.enums.catalog import Direction
from sat_descarga_masiva.domain.enums.request_state import RequestState
from sat_descarga_masiva.domain.enums.sat_status import ErrorClassification, SatStatusCode
from sat_descarga_masiva.domain.errors import (
    AuthenticationError,
    CsfParseError,
    ExtractionError,
    InvalidMapping,
    OperationCancelledError,
    SatClientError,
    SatRequestFailedError,
    SatTimeoutError,
    SourceIntegrityError,
    UnexpectedSatResponseError,
)
from sat_descarga_masiva.domain.model.contributor import ObligacionFiscal
from sat_descarga_masiva.domain.model.credentials import SigningIdentity
from sat_descarga_masiva.domain.model.ledger import JobStatus
from sat_descarga_masiva.domain.model.metadata_snapshot import MetadataSnapshot
from sat_descarga_masiva.domain.model.pipeline_run import PipelineFlow, PipelineRun, process_run_id
from sat_descarga_masiva.domain.model.query import DownloadQuery
from sat_descarga_masiva.domain.model.results import (
    Package,
    SubmitResult,
    VerificationResult,
)
from sat_descarga_masiva.domain.model.source import ExtractedXml, sha256_hex
from sat_descarga_masiva.domain.model.token import AccessToken
from sat_descarga_masiva.domain.model.value_objects import PackageId, RequestId, Rfc, Uuid
from sat_descarga_masiva.export.workbook import workbook_file_name
from sat_descarga_masiva.facade.client import IngestRun, SatDownloadClient, VersionInfo
from sat_descarga_masiva.fiscal.onboarding import resolve_contributor_profile
from sat_descarga_masiva.fiscal.projection import project_document
from sat_descarga_masiva.infrastructure.client_layout import (
    choose_client,
    client_paths,
    known_clients,
    resolve_fiel_pair,
)
from sat_descarga_masiva.infrastructure.credentials.fiel import read_certificate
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
from sat_descarga_masiva.infrastructure.mapping.yaml_chart_store import (
    YamlChartDraftStore,
    read_draft,
)
from sat_descarga_masiva.infrastructure.mapping.yaml_mapping import YamlMappingProvider
from sat_descarga_masiva.infrastructure.output.filesystem_output import FilesystemOutputSink
from sat_descarga_masiva.infrastructure.persistence.memory import (
    InMemoryContributorProfileRepository,
    InMemoryCsfArtifactRepository,
    InMemoryDocumentRepository,
    InMemoryJournalEntryStore,
    InMemoryLedgerQuery,
    InMemoryMetadataSnapshotStore,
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
    SqliteMetadataSnapshotStore,
    SqlitePipelineRunRepository,
    SqliteReviewFlagStore,
    open_database,
)
from sat_descarga_masiva.infrastructure.persistence.transactions import SqliteUnitOfWork
from sat_descarga_masiva.infrastructure.sat.extract.extractor import SafeZipExtractor
from sat_descarga_masiva.infrastructure.source.csf_sink import FilesystemCsfArtifactSink
from sat_descarga_masiva.infrastructure.source.downloaded_index import DownloadedQueryIndex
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

#: Both sides of the ledger, in the CLI's fixed order so a rerun issues the same queries
#: and a report's units read the same way every time.
_DIRECTIONS: Final[tuple[Direction, ...]] = (Direction.EMITIDOS, Direction.RECIBIDOS)

#: SAT answers a repeated identical request at submission, with no request id: 5005 when the
#: request is already registered, 5002 when the lifetime allowance for these parameters is
#: spent. The count lives at SAT, so neither is a fault of this client; each maps to the reason
#: the page words.
_SAT_REPEAT_LIMITS: Final[dict[str, str]] = {
    "5005": "sat_duplicate_request",
    "5002": "sat_lifetime_limit",
}

#: "Resolve the demo's assets" — distinct from ``None``, which a caller passes to mean
#: "this installation has none" (the honest answer ``[P]`` and ``[V]`` must be able to give).
_RESOLVE_ASSETS: Final[object] = object()

#: The configuration screen carries two forms, and this is the field that names the second one.
#: They share a panel and a submit; ``group`` is what keeps a credential value from becoming a
#: setting (and a settings save from installing a FIEL).
CONFIGURATION_GROUP: Final[str] = "configuracion"
CREDENTIALS_GROUP: Final[str] = "credenciales"
#: The constancia and the chart are two *content* artifacts a person imports, not settings
#: and not credentials. One group, because they answer one question: who is this taxpayer
#: and which accounts do their books use. `[C]` draws them after the FIEL, in that order.
TAXPAYER_GROUP: Final[str] = "contribuyente"

CSF_FIELD: Final[str] = "csf_archivo"
CSF_STATE_FIELD: Final[str] = "csf_estado"
#: The `PICK` kind that names the constancia: the one pick that *validates* (§1).
CSF_KIND: Final[str] = "csf"

RAZON_FIELD: Final[str] = "contribuyente_razon_social"
PERSONA_FIELD: Final[str] = "contribuyente_persona_tipo"
OBLIGACIONES_FIELD: Final[str] = "contribuyente_obligaciones"

#: The five prerequisites `[C]` answers, in the order a person satisfies them. Codes only:
#: the sentences and the ✓/✗ glyphs belong to the page (§4 #6).
READINESS_ITEMS: Final[tuple[str, ...]] = (
    "contribuyente",
    "fiel",
    "csf",
    "regimen",
    "catalogo",
)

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


#: The files a person picks, by the name the page sends back, and the extension each dialog
#: filters on. Small on purpose: anything not here is not a file this screen imports. ``csf``
#: is the constancia that *creates* the taxpayer profile (§2) — picked, then imported.
_CREDENTIAL_KINDS: Final[Mapping[str, str]] = {
    "certificate": ".cer",
    "private_key": ".key",
    "csf": ".pdf",
    "catalogo": ".yaml",
}

#: The kind that names the chart of accounts in ``IMPORT``/``PICK`` (§10a), as ``csf`` names the
#: constancia: one action, several artifacts, no new transport verb.
CHART_KIND: Final[str] = "catalogo"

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

    def __init__(self, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._lock = threading.Lock()
        self._monotonic = monotonic
        self._unit_started: float | None = None
        self._operation: str | None = None
        self._running = False
        self._activity: str | None = None
        self._completed: int | None = None
        self._total: int | None = None
        self._sequence = 0
        self._report: OperationReport | None = None
        self._period: str | None = None
        self._direction: str | None = None
        self._phase: str | None = None

    # --- ProgressReporter (called by the real use case) ----------------------

    def waiting(self, activity: Activity) -> None:
        with self._lock:
            self._activity = activity.value
            # The phase *is* the use case's own activity: a real event, not a timer.
            self._phase = activity.value
            self._completed = self._total = None
            self._sequence += 1

    def units_completed(self, progress: UnitProgress) -> None:
        with self._lock:
            self._activity = None
            self._completed = progress.completed
            self._total = progress.total
            self._sequence += 1

    def begin_unit(self, period: str, direction: str) -> None:
        """Mark which month/direction the loop is about to execute.

        Called by the desktop *orchestration* between units, not by the use case: the
        month and direction are the loop's facts. It resets the phase so the next
        ``waiting``/``units_completed`` starts the unit cleanly.
        """
        with self._lock:
            self._period = period
            self._direction = direction
            self._unit_started = self._monotonic()
            self._activity = None
            self._phase = None
            self._completed = self._total = None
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
                period=self._period,
                direction=self._direction,
                phase=self._phase,
                waited_seconds=(
                    None
                    if self._unit_started is None
                    else max(0, int(self._monotonic() - self._unit_started))
                ),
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
            self._period = self._direction = self._phase = None
            self._unit_started = None
            self._report = None
            self._sequence += 1
            return True

    def finish(self, report: OperationReport) -> None:
        with self._lock:
            self._running = False
            self._activity = None
            self._completed = self._total = None
            self._period = self._direction = self._phase = None
            self._unit_started = None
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
        call an installation with a saved name that is no longer a folder complete while every
        screen refuses with ``no_taxpayer``.

        So ``cliente`` is resolved the way the rest of the launch resolves it
        (``client_layout.choose_client``): the saved name when it is a folder, nobody
        otherwise. A lone folder is offered, never chosen: the person selects it. A store with
        **no folder source at all** has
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
        if (
            name == self.CLIENT_FIELD
            and (choices or self._clients is not None)
            and (value not in choices)
        ):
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
            # The neutral `SELECCIONAR CARPETA` entry: nobody is selected, which is a state a
            # person must be able to return to — it clears the taxpayer, it is not an error.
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


def _installed_program_directory() -> Path | None:
    """The directory the installer owns, or ``None`` when this is not the frozen build.

    The Windows installer removes the previous version's program directory (``{app}``) before it
    copies the new one, so anything the user keeps inside it is deleted by an upgrade. The
    frozen executable lives directly in that directory, so its parent is the one answer that
    holds wherever the user told the installer to put the program. ``os.access`` cannot guard
    this: on Windows it only reads the read-only attribute, which an administrator's launch
    passes for a folder under Program Files.
    """
    if not getattr(sys, "frozen", False):
        return None
    try:
        return Path(sys.executable).resolve().parent
    except OSError:
        return None


def root_refusal(path: Path) -> str | None:
    """Why ``path`` cannot be this installation's data root, or ``None`` when it can.

    The five refusals are the five ways a picked folder makes the application dishonest:
    the filesystem root would make every path relative to everything, the application's own
    directory would mix a checkout with a client's books, a file is not a folder, a folder
    nothing can be written into cannot hold a database or a report, and a folder inside the
    installed program (frozen build) would lose the books on the next upgrade or uninstall.
    An ancestor of the *home* directory is refused for the same reason as the filesystem
    root: it would make ``<root>/<RFC>`` collide with whatever else lives there.
    """
    try:
        resolved = path.expanduser().resolve()
    except OSError:
        return "not_a_directory"
    if not resolved.is_dir():
        return "not_a_directory"
    location = _location_refusal(resolved)
    if location is not None:
        return location
    if not os.access(resolved, os.W_OK):
        return "not_writable"
    return None


def _location_refusal(resolved: Path) -> str | None:
    """Why where a folder sits makes it a bad data root: too broad, or inside the program."""
    if resolved == Path(resolved.anchor) or resolved == Path.home().resolve():
        return "too_broad"
    program = _installed_program_directory()
    if program is not None and (resolved == program or program in resolved.parents):
        return "inside_installation"
    cwd = Path.cwd().resolve()
    if resolved == cwd or resolved in cwd.parents:
        return "too_broad"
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


#: The constancia's names, in the order a lookup prefers them: the canonical one this
#: application writes, then the name the SAT portal itself uses (``carta_situacion_fiscal``).
#: Real installations hold one or the other, and requiring a rename would be the application
#: refusing to read a document it can already parse.
CSF_FILE_NAMES: Final[tuple[str, ...]] = (
    "constancia_situacion_fiscal.pdf",
    "carta_situacion_fiscal.pdf",
)

#: What a PDF's *name* must contain to be taken for a constancia when it matches neither
#: canonical name (``CSF_ACME.pdf``, ``Constancia 2026.pdf``). Name-based, never content-based:
#: guessing by content would mean parsing every PDF in the folder on each screen read.
_CSF_HINTS: Final[tuple[str, ...]] = ("situacion_fiscal", "situación_fiscal", "constancia", "carta")


def csf_path(context: TaxpayerContext) -> Path:
    """The taxpayer's constancia: the file that is **already there**, or the canonical name.

    §7a's onboarding reads one document per taxpayer, and this is the one place that decides
    which file that is. It used to return a hardcoded name, so an installation holding
    ``identidad/carta_situacion_fiscal.pdf`` — the name the SAT portal gives the download —
    was reported as having no constancia at all, and the accountant was told to load a file
    that was already in place.

    Discovery is by *name*, in a fixed order (see :data:`CSF_FILE_NAMES`), then by a hint in
    the name, and only inside the client's own ``identidad/`` folder: a constancia for A can
    never be read for B. When nothing matches, the canonical path is returned — so an import
    creates the file this application documents, and ``[P]``'s "missing" answer stays true.
    """
    identity = context.paths.identity
    for name in CSF_FILE_NAMES:
        candidate = identity / name
        if candidate.is_file():
            return candidate
    try:
        found = sorted(
            path
            for path in identity.glob("*.pdf")
            if path.is_file() and any(hint in path.name.casefold() for hint in _CSF_HINTS)
        )
    except OSError:
        found = []
    return found[0] if found else identity / CSF_FILE_NAMES[0]


def _write_atomic(target: Path, content: bytes) -> None:
    """Write ``content`` to ``target`` so a torn write cannot leave half a constancia.

    `[C]` writes the validated PDF to the fixed name ``[P]`` reads. A plain write that died
    midway would leave a file whose hash is not the one the profile recorded — readiness
    would say so, but the person would see a "valid" PDF turn into a mismatch. Same
    directory, ``os.replace``: the reader sees the old file or the whole new one.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=target.parent, prefix=".csf-", suffix=".tmp", delete=False
    ) as handle:
        temporary = Path(handle.name)
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, target)


def _obligations_text(obligations: tuple[ObligacionFiscal, ...]) -> str:
    """The constancia's obligations as one reported line: ``code description · code …``.

    Carried verbatim (§7a: the domain does not interpret them); a constancia with none is
    the empty string, which the page draws as the em dash rather than as "none".
    """
    return " · ".join(
        f"{obligation.code} {obligation.description}".strip() for obligation in obligations
    )


def _present_names(root: Path, client: str) -> _PairNames:
    """The FIEL files actually in ``identidad/``, by **name**, even when the pair is partial.

    ``resolve_fiel_pair`` refuses a half pair on purpose (a run must not proceed on one), but
    Configuration has to *show* it: "certificate present, key missing" is the sentence that
    tells a person what to copy. Names only — a path never reaches the page (B5).
    """
    try:
        identity = client_paths(root, client).identity
        certificates = sorted(path.name for path in identity.glob("*.cer") if path.is_file())
        keys = sorted(path.name for path in identity.glob("*.key") if path.is_file())
    except OSError:
        return _PairNames()
    return _PairNames(
        certificate=certificates[0] if certificates else "",
        private_key=keys[0] if keys else "",
    )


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
    snapshots: MetadataSnapshotStore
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


class _LockedSnapshots:
    """The snapshot store, serialised on the storage lock the connection is shared under.

    The status stage appends outside the accounting unit of work, while ``[H]`` and the header
    read the same connection; one lock is what keeps those from interleaving.
    """

    def __init__(self, inner: MetadataSnapshotStore, lock: threading.RLock) -> None:
        self._inner = inner
        self._lock = lock

    def append(self, snapshot: MetadataSnapshot) -> None:
        with self._lock:
            self._inner.append(snapshot)

    def latest_for(self, contributor_rfc: Rfc, uuid: Uuid) -> MetadataSnapshot | None:
        with self._lock:
            return self._inner.latest_for(contributor_rfc, uuid)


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
                snapshots=InMemoryMetadataSnapshotStore(),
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
            snapshots=_LockedSnapshots(SqliteMetadataSnapshotStore(connection), lock),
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
        status_policy: StatusVerificationPolicy | None = None,
        status_sleeper: Sleeper | None = None,
    ) -> None:
        self._builder = builder
        #: §6a's live status check. ``None`` (the demo and every scripted launch) wires no status
        #: stage at all, so those never call the SAT and documents stay ``UNKNOWN`` as before.
        self._status_policy = status_policy
        self._status_sleeper: Sleeper = status_sleeper or NoopSleeper()
        self._current = storage
        #: The last automatic CSF attempt: ``valid`` or the coded reason it failed. Read by
        #: ``_taxpayer_fields`` so the screen shows the *actual* outcome, never a bare "pending".
        self._csf_auto_state: str | None = None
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
        storage = self._current
        # The profile read shares the unit of work's connection, so it takes the same lock:
        # unguarded, a concurrent History read could fault it, and ``resolve_taxpayer``
        # turns a faulted read into "no profile" (a false ``profile_missing``).
        with storage.lock if storage.lock is not None else nullcontext():
            return resolve_taxpayer(
                self._root_path(),
                self._settings.values().get(SettingsStore.CLIENT_FIELD),
                profiles=storage.profiles,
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
        if screen is ScreenName.ACCOUNTS:
            return self._accounts_view()
        return self._configuration_view()

    def perform(  # noqa: PLR0911, PLR0913 (one return per screen/action pair; each arg a boundary)
        self,
        screen: ScreenName,
        action: ScreenAction,
        *,
        period: Period | None = None,
        values: Mapping[str, str] | None = None,
        desde: date | None = None,
        hasta: date | None = None,
    ) -> ScreenOutcome:
        if screen is ScreenName.DOWNLOAD and action is ScreenAction.RUN:
            return self._start_download(desde, hasta)
        if screen is ScreenName.CONFIGURE and action is ScreenAction.SAVE:
            return self._save(values)
        if screen is ScreenName.CONFIGURE and action is ScreenAction.CHOOSE:
            return self._choose_root()
        if screen is ScreenName.CONFIGURE and action is ScreenAction.PICK:
            return self._pick_credential_file(values)
        if screen is ScreenName.CONFIGURE and action is ScreenAction.INSTALL:
            return self._install_credentials(values)
        if screen is ScreenName.CONFIGURE and action is ScreenAction.IMPORT:
            return self._import(values)
        if screen is ScreenName.ACCOUNTS:
            return self._accounts_perform(action, values)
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
        # A partial chart does not block (§10a/completeness): the run goes on and the page says
        # how many roles are still unassigned, with a pointer to ``[A]``.
        unassigned = self._unassigned_roles(context.rfc.value) or ()
        blockers = self._process_blockers(context)
        if blockers:
            return ProcessView(
                periods=periods,
                available=False,
                detail=blockers[0],
                blockers=blockers,
                unassigned_roles=unassigned,
            )
        return ProcessView(periods=periods, available=True, unassigned_roles=unassigned)

    # --- the chart of accounts, [A] (§10a) -----------------------------------

    def _chart_store(self) -> YamlChartDraftStore | None:
        """The chart store for the data root in force, or ``None`` while no folder is chosen."""
        root = self._root_path()
        return None if root is None else YamlChartDraftStore(root / MAPPINGS_DIR_NAME)

    def _unassigned_roles(self, client: str) -> tuple[str, ...] | None:
        """The roles this client's chart leaves unassigned; ``None`` if it cannot be loaded.

        ``None`` and ``()`` are different answers on purpose: no readable chart is
        ``mapping_unavailable`` (it blocks), a readable chart with gaps is a draft (it does not).
        """
        try:
            mapping = self._store().mapping.mapping_for(Rfc(client))
            return tuple(role.value for role in mapping.unresolved(AccountRole))
        except Exception as error:  # a broken store is "no readable chart", never a refused screen
            _LOGGER.warning(
                "no se pudo leer el catálogo para contar cuentas sin asignar: %s",
                type(error).__name__,
            )
            return None

    def _journal_highest_version(self, client: Rfc) -> int:
        """The highest integer ``mapping_version`` this client was ever booked under (§10a/D4)."""
        storage = self._store()
        with storage.lock if storage.lock is not None else nullcontext():
            return highest_integer_version(storage.journal.mapping_versions(client))

    def _accounts_view(self) -> AccountsView:
        """The chart as saved: its state, its version, and one row per role."""
        context = self._context()
        if isinstance(context, Unavailable):
            return AccountsView(
                status="sin_catalogo", mapping_version=None, rows=(), detail=context.reason
            )
        store = self._chart_store()
        if store is None:
            return AccountsView(
                status="sin_catalogo", mapping_version=None, rows=(), detail="no_root_chosen"
            )
        try:
            draft = store.load(context.rfc)
        except (InvalidMapping, OSError):
            return AccountsView(
                status="sin_catalogo",
                mapping_version=None,
                rows=(),
                detail="mapping_unavailable",
            )
        if draft is None:
            return AccountsView(status="sin_catalogo", mapping_version=None, rows=())
        rows = tuple(
            AccountRow(role=role.value, account=draft.accounts.get(role, ""))
            for role in AccountRole
        )
        complete = all(row.assigned for row in rows)
        return AccountsView(
            status="completo" if complete else "borrador",
            mapping_version=draft.mapping_version,
            rows=rows,
        )

    def _accounts_outcome(
        self, accepted: bool, detail: str, errors: tuple[FieldError, ...] = ()
    ) -> ScreenOutcome:
        """One answer from ``[A]``, always carrying the screen re-read after the action."""
        return ScreenOutcome(
            accepted=accepted, detail=detail, errors=errors, view=self._accounts_view()
        )

    def _accounts_perform(
        self, action: ScreenAction, values: Mapping[str, str] | None
    ) -> ScreenOutcome:
        """``[A]``'s four actions: generate, save, pick a file, import it (§10a/placement)."""
        if action is ScreenAction.GENERATE:
            return self._generate_chart()
        if action is ScreenAction.SAVE:
            return self._save_chart(values)
        if action is ScreenAction.PICK:
            return self._pick_chart()
        if action is ScreenAction.IMPORT:
            return self._import_chart(self._accounts_view)
        raise ScreenRequestError(f"accounts does not run {action.value}")

    def _persist_chart(
        self, store: YamlChartDraftStore, client: Rfc, draft: ChartDraft
    ) -> tuple[FieldError, ...] | None:
        """Save ``draft`` through the store; ``None`` on success, else the refusal's errors.

        The store re-validates, versions (D4) and writes atomically; a failure leaves the
        previous file and version as they were (§10a/validation, §10a/versioning).
        """
        try:
            store.save(client, draft, journal_highest=self._journal_highest_version(client))
        except InvalidChartDraft as error:
            return tuple(FieldError(field=f.field, reason=f.reason) for f in error.faults)
        except (InvalidMapping, OSError):
            return (FieldError(field="catalogo", reason="chart_unwritable"),)
        return None

    def _generate_chart(self) -> ScreenOutcome:
        """Write the role-complete skeleton — never over a chart that already exists."""
        context = self._context()
        store = self._chart_store()
        if isinstance(context, Unavailable):
            return self._accounts_outcome(False, context.reason)
        if store is None:
            return self._accounts_outcome(False, "no_root_chosen")
        try:
            existing = store.load(context.rfc)
        except (InvalidMapping, OSError):
            # A file is there but unreadable: replacing it would destroy the only evidence.
            return self._accounts_outcome(False, "mapping_unavailable")
        if existing is not None:
            return self._accounts_outcome(False, "catalogo_exists")
        errors = self._persist_chart(store, context.rfc, generate_skeleton())
        if errors is not None:
            return self._accounts_outcome(False, "chart_unwritable", errors)
        return self._accounts_outcome(True, "chart_generated")

    def _save_chart(self, values: Mapping[str, str] | None) -> ScreenOutcome:
        """Validate the typed account numbers and write them; the saved file stays on refusal.

        Only the account table comes from the form: the classification already saved is kept
        as it is, so saving accounts never rewrites what a person classified.
        """
        context = self._context()
        store = self._chart_store()
        if isinstance(context, Unavailable):
            return self._accounts_outcome(False, context.reason)
        if store is None:
            return self._accounts_outcome(False, "no_root_chosen")
        try:
            saved = store.load(context.rfc)
        except (InvalidMapping, OSError):
            return self._accounts_outcome(False, "mapping_unavailable")
        try:
            draft = build_draft(
                mapping_version=saved.mapping_version if saved is not None else SEED_VERSION,
                accounts=dict(values or {}),
                classification={}
                if saved is None
                else {clave: category.value for clave, category in saved.classification.items()},
            )
        except InvalidChartDraft as error:
            faults = tuple(FieldError(field=f.field, reason=f.reason) for f in error.faults)
            return self._accounts_outcome(False, "invalid_chart", faults)
        refusal = self._persist_chart(store, context.rfc, draft)
        if refusal is not None:
            return self._accounts_outcome(False, "invalid_chart", refusal)
        return self._accounts_outcome(True, "saved")

    def _pick_chart(self) -> ScreenOutcome:
        """Ask the window for a ``.yaml`` chart; the path stays here, never on the wire (B5)."""
        pick = self._file_dialog.choose_file(purpose="chart_import", extensions=(".yaml", ".yml"))
        if pick.state is FileChoice.UNAVAILABLE:
            return self._accounts_outcome(False, "file_unavailable")
        if pick.state is FileChoice.CANCELLED or pick.path is None:
            return self._accounts_outcome(False, "file_cancelled")
        self._credential_picks[CHART_KIND] = Path(pick.path)
        return self._accounts_outcome(True, "file_chosen")

    def _import_chart(self, view_of: Callable[[], ScreenView]) -> ScreenOutcome:
        """Validate the picked chart *before* anything is written, then save it as a change.

        The file's own ``mapping_version`` is read but never kept: progression belongs to the
        persisted chart (§10a/versioning). An invalid file is refused whole, with the saved chart
        untouched. ``view_of`` is the screen the import was asked from (``[A]`` or ``[C]``).
        """

        def answer(
            accepted: bool, detail: str, errors: tuple[FieldError, ...] = ()
        ) -> ScreenOutcome:
            return ScreenOutcome(accepted=accepted, detail=detail, errors=errors, view=view_of())

        context = self._context()
        store = self._chart_store()
        picked = self._credential_picks.get(CHART_KIND)
        if isinstance(context, Unavailable):
            return answer(False, context.reason)
        if store is None:
            return answer(False, "no_root_chosen")
        if picked is None:
            return answer(False, "file_missing")
        try:
            draft = read_draft(picked)
        except (InvalidMapping, OSError):
            return answer(
                False, "invalid_chart", (FieldError(field="catalogo", reason="invalid_chart"),)
            )
        errors = self._persist_chart(store, context.rfc, draft)
        if errors is not None:
            return answer(False, "invalid_chart", errors)
        self._credential_picks.pop(CHART_KIND, None)
        return answer(True, "chart_imported")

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

    def _process_blockers(self, context: TaxpayerContext) -> tuple[str, ...]:
        """Every prerequisite this taxpayer is missing, in the order a person fixes them.

        Empty means "this taxpayer can be processed right now". Returning the whole list —
        not just the first — is what lets ``[P]`` show a checklist instead of revealing one
        missing file per attempt. ``_start_process`` refuses with the first entry.

        The profile is **read**, never created: onboarding belongs to ``[C]`` (§2). The
        mismatch entry is the guard against a falsely-ready installation: a stored profile
        whose ``csf_hash`` is not the constancia on disk describes a source this
        installation can no longer prove it retained.
        """
        missing: list[str] = []
        if context.profile is None:
            missing.append("profile_missing")
        path = csf_path(context)
        if not path.is_file():
            missing.append("csf_unavailable")
        elif context.profile is not None:
            try:
                digest = sha256_hex(path.read_bytes())
            except OSError:
                digest = None
            if digest is not None and context.profile.csf_hash != digest:
                missing.append("csf_profile_mismatch")
        try:
            self._store().mapping.mapping_for(context.rfc)
        except Exception:  # no chart, or a chart this build cannot read
            missing.append("mapping_unavailable")
        if not _extracted_artifacts(context.paths.source):
            missing.append("no_evidence")
        return tuple(missing)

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
        try:
            view = self._settings.view()
        except Exception:  # an unreadable installation directory is not a reason to hide `[C]`
            _LOGGER.exception("no se pudo leer la configuración")
            view = ConfigurationView(fields=())
        try:
            context: TaxpayerContext | Unavailable = self._context()
        except Exception:  # a broken data root must degrade the checklist, not the screen (P0)
            _LOGGER.exception("no se pudo resolver el contribuyente para la configuración")
            context = Unavailable("state_unavailable")
        if isinstance(context, TaxpayerContext):
            # §1: a detected constancia is parsed and validated **now**, not on a click, and
            # the context is re-resolved afterwards so the profile this read just persisted is
            # the one the sections display.
            self._auto_validate_csf(context)
            context = self._context()
        regimen = ""
        if isinstance(context, TaxpayerContext) and context.profile is not None:
            regimen = (
                context.profile.profile.regimen_fiscal.code
                or context.profile.profile.regimen_fiscal.description
            )
        # The taxpayer the screen is acting for is stated, not implied: a single folder is
        # resolved without a save, and a form that left the selection looking empty would
        # read as "choose one" every visit (P0 UX).
        resolved_client = context.rfc.value if isinstance(context, TaxpayerContext) else ""
        fields = tuple(
            replace(field, value=regimen)
            if field.field == "regimen"
            else replace(field, action="folder")
            if field.field == SettingsStore.ROOT_FIELD
            else replace(field, value=field.value or (resolved_client if self._session else ""))
            if field.field == SettingsStore.CLIENT_FIELD
            else field
            for field in view.fields
        )
        return ConfigurationView(
            fields=(
                *fields,
                *self._credential_fields(context),
                *self._taxpayer_fields(context),
            ),
            readiness=self._readiness(context),
            hints=self._configuration_hints(context),
        )

    def _configuration_hints(self, context: TaxpayerContext | Unavailable) -> tuple[str, ...]:
        """Facts a person needs that no field can carry — as codes, never secrets.

        The install button must be *disabled* until it could work, and only the provider knows
        whether a password is already available (the client's ``<RFC>.clave.txt`` or the OS
        keyring). Reporting *where* it comes from lets the page enable the action without ever
        receiving the password.
        """
        hints: list[str] = []
        if all(kind in self._credential_picks for kind, _ in _CREDENTIAL_FIELDS_BY_KIND):
            # Both files were picked and not installed yet: the one save has work to do.
            hints.append("credentials_pending")
        if isinstance(context, Unavailable):
            return tuple(hints)
        try:
            if self._vault.get(context.rfc) is not None:
                hints.append("password_source_keyring")
        except Exception:  # an unreachable keyring is "no password from here", not a crash
            pass
        try:
            from sat_descarga_masiva.infrastructure.credentials.client_fiel import (  # noqa: PLC0415
                _clue_file,
            )

            if _clue_file(context.paths.identity, context.rfc) is not None:
                hints.append("password_source_file")
        except Exception:  # a folder that cannot be read is "no password file here"
            pass
        return tuple(hints)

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
            # A *half* pair is still information a person needs: name the side that is there,
            # so the form says "certificate present, key missing" instead of two blank rows
            # and an unexplained refusal. Never a path — the folder is named, not shown (B5).
            return _present_names(root, context.rfc.value)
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

    def _start_download(  # noqa: PLR0911 (one return per refusal: clearer than a status var)
        self, desde: date | None, hasta: date | None
    ) -> ScreenOutcome:
        """Claim the slot and run every month/direction unit for the active taxpayer.

        The taxpayer is resolved before the claim and handed to the worker, so one download
        names one client from its first request to its last: a selection changed while the
        operation runs cannot make its report describe two taxpayers.

        The date range is validated **here**, against the injected clock, because it is the
        one validation that needs "now": a range whose last month is after the current month
        cannot be answered by SAT yet. The offered month list is a convenience only; it never
        authorises or restricts what history may be requested.

        The SAT client is built once per run (Q-D), not per unit: one FIEL read, one session.
        Building it first turns "no FIEL" into a named refusal a person can fix, instead of a
        slot claimed for a run that could never issue a request.
        """
        context = self._context()
        if isinstance(context, Unavailable):
            return ScreenOutcome(accepted=False, detail=context.reason, view=self._download_view())
        if desde is None or hasta is None:
            return ScreenOutcome(
                accepted=False, detail="missing_date_range", view=self._download_view()
            )
        try:
            months = download_window(desde=desde, hasta=hasta, today=self._clock.now().date())
        except WindowError as error:
            return ScreenOutcome(accepted=False, detail=error.code, view=self._download_view())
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
        # Built before the worker starts, for the same reason as the Process view.
        view = self._download_view()
        self._start_worker(
            lambda: self._run_download(months, context, client), name="sat-desktop-download"
        )
        return ScreenOutcome(accepted=True, view=view)

    def _run_download(
        self, months: tuple[Month, ...], context: TaxpayerContext, client: SatDownloadClient
    ) -> None:
        """Walk month × direction, one facade call per unit, and report every unit.

        The order is the CLI's: each month's ``EMITIDOS`` then its ``RECIBIDOS``, months
        ascending. The query for a unit is built **once**, here, and handed to the one chain
        that owns the rest — ``SatDownloadClient.download_and_ingest_run`` — so the manifest
        the facade stamps names the exact request that produced the package.

        A *classified* non-clean answer is data: it is recorded on its unit and the loop
        continues. An operational exception (a typed SAT failure, an ingestion failure, an
        unexpected defect) stops the run; units already completed stay in the report, the
        failing unit is named, and every unit not reached is marked ``not_attempted``.
        """
        plan = tuple((month, direction) for month in months for direction in _DIRECTIONS)
        units: list[DownloadUnitOutcome] = []
        stopped_at: int | None = None
        retained: DownloadedQueries = DownloadedQueryIndex(context.paths.source)
        for index, (month, direction) in enumerate(plan):
            self._state.begin_unit(month.value, direction.value)
            query = query_for_month(
                year=month.year, month=month.month, direction=direction, rfc=context.rfc.value
            )
            if retained.has(query):
                # SAT caps identical requests (5002/5005), and this period's package is
                # already retained: nothing is sent, and the unit is a clean result.
                units.append(
                    DownloadUnitOutcome(
                        period=month.value,
                        direction=direction.value,
                        status=UnitStatus.ALREADY_DOWNLOADED.value,
                    )
                )
                continue
            try:
                run = client.download_and_ingest_run(query)
            except Exception as error:  # a defect is recorded rather than classified (Q-E)
                unit, stops = self._unit_for_failure(month, direction, context.rfc.value, error)
                units.append(unit)
                if stops:
                    stopped_at = index
            else:
                unit = self._unit_from_run(month, direction, run)
                units.append(unit)
                if unit.status == UnitStatus.OK.value:
                    # A month SAT made the client split is stored as halves; this record is
                    # what lets the next run recognise the whole month as already downloaded.
                    retained.record(query, (manifest.sha256 for manifest in run.artifacts))
            if stopped_at is not None:
                break
        if stopped_at is not None:
            for month, direction in plan[stopped_at + 1 :]:
                units.append(
                    DownloadUnitOutcome(
                        period=month.value,
                        direction=direction.value,
                        status=UnitStatus.NOT_ATTEMPTED.value,
                    )
                )
        self._state.finish(self._download_report(units))

    def _unit_for_failure(
        self, month: Month, direction: Direction, rfc: str, error: Exception
    ) -> tuple[DownloadUnitOutcome, bool]:
        """Map an exception from one unit to its outcome and whether it stops the run.

        SAT's refusal to repeat an identical request (5002 / 5005) is an answer: the unit is
        failed with SAT's own code and the run goes on. Every other failure stops the run.
        """
        if isinstance(error, UnexpectedSatResponseError):
            return self._unit_for_unexpected_answer(month, direction, error)
        if isinstance(error, SatRequestFailedError):
            return self._sat_failed_unit(month, direction, error), True
        if isinstance(error, OperationCancelledError):
            # The window is closing: not a fault, so it is not logged as one.
            return self._failed_unit(month, direction, "internal_error", error), True
        detail: BaseException | None = None
        if isinstance(error, (SourceIntegrityError, ExtractionError)):
            kind, detail = "ingestion_error", error
        elif isinstance(error, AuthenticationError):
            kind = "credentials_rejected"
        elif isinstance(error, SatTimeoutError):
            kind = "sat_timeout"
        else:
            _LOGGER.error(
                "unexpected failure downloading %s %s for %s: %s",
                month.value,
                direction.value,
                rfc,
                type(error).__name__,
                exc_info=error,
            )
            kind, detail = "internal_error", error
        return self._failed_unit(month, direction, kind, detail), True

    def _unit_for_unexpected_answer(
        self, month: Month, direction: Direction, error: UnexpectedSatResponseError
    ) -> tuple[DownloadUnitOutcome, bool]:
        """5002 / 5005 let the run go on; any other unexpected answer stops it."""
        reason = _SAT_REPEAT_LIMITS.get(error.cod_estatus or "")
        if reason is not None:
            return self._sat_repeat_unit(month, direction, reason, error), False
        unit = DownloadUnitOutcome(
            period=month.value,
            direction=direction.value,
            status=UnitStatus.FAILED.value,
            code=error.cod_estatus or None,
            message=error.mensaje or None,
            error="unexpected_sat_response",
        )
        return unit, True

    def _failed_unit(
        self,
        month: Month,
        direction: Direction,
        error: str,
        detail: BaseException | None = None,
    ) -> DownloadUnitOutcome:
        """A unit that stopped the run. The reason code is the kind, never a sentence."""
        return DownloadUnitOutcome(
            period=month.value,
            direction=direction.value,
            status=UnitStatus.FAILED.value,
            error=error,
            detail=None if detail is None else type(detail).__name__,
        )

    def _sat_repeat_unit(
        self,
        month: Month,
        direction: Direction,
        reason: str,
        error: UnexpectedSatResponseError,
    ) -> DownloadUnitOutcome:
        """SAT would not take this request again (5002 / 5005): failed, but the run goes on.

        ``error`` stays ``None`` on purpose: that field names a failure that *stopped* the
        run, and this one did not. ``detail`` carries the reason the page words.
        """
        return DownloadUnitOutcome(
            period=month.value,
            direction=direction.value,
            status=UnitStatus.FAILED.value,
            code=error.cod_estatus or None,
            message=error.mensaje or None,
            detail=reason,
        )

    def _sat_failed_unit(
        self, month: Month, direction: Direction, error: SatRequestFailedError
    ) -> DownloadUnitOutcome:
        """A terminal SAT refusal, keeping everything SAT said (never a generic message)."""
        return DownloadUnitOutcome(
            period=month.value,
            direction=direction.value,
            status=UnitStatus.FAILED.value,
            request_state=None if error.estado_solicitud is None else str(error.estado_solicitud),
            code=error.cod_estatus or None,
            message=error.mensaje or None,
            error="sat_request_failed",
            detail=error.cod_estatus or None,
        )

    def _unit_from_run(
        self, month: Month, direction: Direction, run: IngestRun
    ) -> DownloadUnitOutcome:
        """One completed unit, its counts read from the facade's own result.

        ``NOT_FOUND`` (``5004`` with zero packages) is ``EMPTY``: a completed request with
        nothing in the period. Any other non-clean classification is ``FAILED`` *data* — it
        is recorded and the loop continues, exactly as the CLI reports it as incomplete
        without abandoning the run.
        """
        outcome = run.outcome
        status = UnitStatus.OK
        if outcome.classification is ErrorClassification.NOT_FOUND:
            status = UnitStatus.EMPTY
        elif outcome.classification is not ErrorClassification.OK:
            status = UnitStatus.FAILED
        return DownloadUnitOutcome(
            period=month.value,
            direction=direction.value,
            status=status.value,
            request_id=outcome.request_id.value,
            request_state=outcome.state.name,
            detail=(
                None
                if outcome.classification is ErrorClassification.OK
                else outcome.classification.value
            ),
            packages=len(run.artifacts),
            xmls=len(run.extracted),
        )

    def _download_report(self, units: list[DownloadUnitOutcome]) -> OperationReport:
        """The whole run's report: per-unit results, totals, and the overall verdict.

        The totals are sums of the units, never a re-count, so a later failure cannot erase
        what an earlier unit retained. ``accepted`` is about the run finishing: an
        operational stop is not accepted, an empty or classified answer is.
        """
        stopped = next((unit for unit in units if unit.error is not None), None)
        accepted = stopped is None
        if stopped is not None:
            detail = stopped.error
        elif all(unit.status == UnitStatus.EMPTY.value for unit in units):
            detail = ErrorClassification.NOT_FOUND.value
        elif any(unit.status == UnitStatus.FAILED.value for unit in units):
            detail = "incomplete"
        else:
            detail = ErrorClassification.OK.value
        return OperationReport(
            operation=ScreenName.DOWNLOAD.value,
            accepted=accepted,
            finished=True,
            packages=sum(unit.packages for unit in units),
            xmls=sum(unit.xmls for unit in units),
            detail=detail,
            units=tuple(units),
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
        blockers = self._process_blockers(context)
        if blockers:
            return ScreenOutcome(accepted=False, detail=blockers[0], view=self._process_view())
        chosen = self._require_period(period, offered=self._process_periods(context))
        if not self._state.begin(ScreenName.PROCESS.value):
            return ScreenOutcome(
                accepted=False, detail="operation_running", view=self._process_view()
            )
        # The view reads the shared sqlite connection, so it is built *before* the worker
        # starts: a read from this thread while the run writes on its own would interleave
        # two statements on one connection (misuse errors, half-read rows).
        view = self._process_view()
        self._start_worker(lambda: self._run_process(chosen, context), name="sat-desktop-process")
        return ScreenOutcome(accepted=True, view=view)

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
                # The constancia is passed for *verification* only: the orchestrator proves
                # the stored profile was built from these exact bytes. It never parses it,
                # never retains it and never creates a profile — onboarding is `[C]`'s job.
                csf=csf,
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
        previous = self._selected_client()
        errors = self._settings.save(submitted)
        if not errors and self._selected_client() != previous:
            # The FIEL picked in this window and the RFC typed beside it belong to the taxpayer
            # they were picked for. A switch is a *different* taxpayer: keeping them would show
            # one contributor's file names — and install one contributor's pair — while another
            # is selected (P0).
            self._forget_picks()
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
        # Reading the view is what validates a *constancia*: choosing the document is the
        # import (§1), so the answer has to report the parse's outcome rather than the plain
        # "a file was chosen" a .cer or a .key keeps.
        view = self._configuration_view()
        if kind != CSF_KIND:
            return ScreenOutcome(accepted=True, detail="file_chosen", view=view)
        return self._csf_pick_outcome(view)

    def _csf_pick_outcome(self, view: ConfigurationView) -> ScreenOutcome:
        """The answer to choosing a constancia, after validation already ran (§1).

        ``valid`` is the success the accountant sees as ``csf_imported``; a coded failure is
        refused on the constancia's own field, so the panel can print the real reason and offer
        the picker again. There is deliberately no second action and no validate button.
        """
        state = self._csf_auto_state
        if state == "valid":
            return ScreenOutcome(accepted=True, detail="csf_imported", view=view)
        if state is None:
            # Nothing was read and nothing was refused: this launch has no taxpayer to
            # validate against, which the view already reports as the unsatisfied item.
            return ScreenOutcome(accepted=True, detail="file_chosen", view=view)
        return ScreenOutcome(
            accepted=False,
            detail=state,
            errors=(FieldError(field=CSF_FIELD, reason=state),),
            view=view,
        )

    # --- the taxpayer section: identity, constancia, chart ---------------------

    def _import(self, values: Mapping[str, str] | None) -> ScreenOutcome:
        """Import one content artifact: the constancia (``csf``) or the chart (``catalogo``).

        One action, two kinds, dispatched on ``values["kind"]`` — the same shape ``PICK``
        uses for the FIEL files, so the page sends a kind instead of learning a second verb.
        """
        kind = (values or {}).get("kind", "").strip()
        if kind == CSF_KIND:
            return self._import_csf()
        if kind == CHART_KIND:
            return self._import_chart(self._configuration_view)
        return ScreenOutcome(
            accepted=False, detail="invalid_configuration", view=self._configuration_view()
        )

    def _auto_validate_csf(self, context: TaxpayerContext) -> None:
        """Detect -> parse -> validate -> persist, with no action from the accountant (§1).

        Two detections count, and they are different facts:

        - a constancia **picked** in this window (``ELEGIR CSF``) is an explicit act, so it is
          validated even over a profile that already exists — which is exactly what
          ``csf_profile_mismatch`` tells a person to do. On success it is written to the fixed
          name ``[P]`` reads, so the picked file does not have to live in the client folder.
        - a constancia **already on disk** is validated only while there is no profile yet. A
          document replaced behind the application's back is *not* silently re-validated: it
          has to surface as ``csf_profile_mismatch`` until somebody loads the replacement.

        Nothing is marked valid because a file exists — ``valid`` still requires the persisted
        profile whose hash is that file. A failure is recorded by *code* so the screen can
        print the real reason, and the picked file is kept so a refusal can be retried. Never
        raises: a broken PDF must not make ``[C]`` unopenable.
        """
        self._csf_auto_state = None
        picked = self._credential_picks.get(CSF_KIND)
        try:
            if picked is None:
                ready, _ = self._csf_readiness(context)
                if ready:
                    self._csf_auto_state = "valid"
                    return
                if context.profile is not None:
                    # A profile already exists: the document on disk is *not* silently
                    # re-validated, because a replaced PDF must surface as
                    # `csf_profile_mismatch` instead of being accepted on the strength of
                    # existing. Auto-validation is for the first configuration only.
                    return
                detected = csf_path(context)
                if not detected.is_file():
                    return
                source = detected
            else:
                source = Path(picked)
            try:
                content = source.read_bytes()
            except OSError:
                self._csf_auto_state = "csf_unreadable"
                return
            outcome = self._onboarder(context).onboard(
                content, client_rfc=context.rfc, cert_rfc=self._certificate_rfc(context)
            )
            if outcome.onboarded:
                # The file already holds these bytes in the detected case (it is the one we
                # just parsed), so the write is a no-op there; a *picked* one lives wherever
                # the accountant keeps it, and `[P]` reads the fixed name.
                target = source if picked is None else csf_path(context)
                with contextlib.suppress(OSError):
                    _write_atomic(target, content)
                self._credential_picks.pop(CSF_KIND, None)
                self._csf_auto_state = "valid"
            else:
                self._csf_auto_state = "csf_rfc_mismatch"
        except CsfParseError:
            self._csf_auto_state = "csf_not_a_constancia"
        except Exception as error:
            _LOGGER.exception(
                "no se pudo validar la constancia de %s: %s",
                context.rfc.value,
                type(error).__name__,
            )
            self._csf_auto_state = "csf_import_failed"

    def _import_csf(self) -> ScreenOutcome:  # noqa: PLR0911 (one return per refusal)
        """Parse the constancia, validate its identity, and **create the profile** (§2).

        This is the lifecycle boundary the product requires: the taxpayer exists once this
        method has run, never as a side effect of ``[P]``. The order matters for the
        falsely-ready guard — the use case retains the PDF and appends the versioned profile
        first, and only then is the constancia copied to the fixed name ``[P]`` reads. A
        failure at any step leaves readiness *not* satisfied, because ``csf`` requires a
        profile AND a file whose hash is the one the profile recorded.
        """
        context = self._context()
        if isinstance(context, Unavailable):
            return ScreenOutcome(
                accepted=False, detail=context.reason, view=self._configuration_view()
            )
        picked = self._credential_picks.get(CSF_KIND)
        if picked is None:
            return ScreenOutcome(
                accepted=False, detail="no_csf_chosen", view=self._configuration_view()
            )
        try:
            content = Path(picked).read_bytes()
        except OSError:
            return self._csf_refusal("csf_unreadable")
        try:
            outcome = self._onboarder(context).onboard(
                content,
                client_rfc=context.rfc,
                cert_rfc=self._certificate_rfc(context),
            )
        except (CsfParseError, SetupError):
            # The PDF is not a constancia this build can read. The parser runs after
            # retention, so the artifact may exist, but no profile does — which is exactly
            # what readiness reports.
            return self._csf_refusal("csf_not_a_constancia")
        except Exception as error:
            # Anything else — a storage that cannot be opened, a resolver defect — still has
            # to *finish* on screen: the page gets a coded refusal and the operator gets the
            # type. Leaving the action without an answer is what showed "LEYENDO LA
            # CONSTANCIA" forever.
            _LOGGER.exception(
                "no se pudo validar la constancia de %s: %s",
                context.rfc.value,
                type(error).__name__,
            )
            return self._csf_refusal("csf_import_failed")
        if not outcome.onboarded:
            return self._csf_refusal("csf_rfc_mismatch")
        target = csf_path(context)
        try:
            already_stored = target.is_file() and target.read_bytes() == content
        except OSError:
            already_stored = False
        if not already_stored:
            # A constancia discovered under the accountant's own name (`carta_…pdf`) is
            # written in place only when its bytes differ; the retained artifact under
            # `source/csf/<sha256>.pdf` is the immutable record either way.
            try:
                _write_atomic(target, content)
            except OSError:
                return self._csf_refusal("csf_unavailable")
        self._credential_picks.pop("csf", None)
        return ScreenOutcome(accepted=True, detail="csf_imported", view=self._configuration_view())

    def _csf_refusal(self, reason: str) -> ScreenOutcome:
        """A constancia import that did not create a profile, reported on its own field."""
        return ScreenOutcome(
            accepted=False,
            detail=reason,
            errors=(FieldError(field=CSF_FIELD, reason=reason),),
            view=self._configuration_view(),
        )

    def _onboarder(self, context: TaxpayerContext) -> OnboardContributorUseCase:
        """The one onboarding capability, built against **this taxpayer's** folders.

        The same use case, the same stores and the same version chain the process flow used
        to run — only the lifecycle boundary moved. The sink is rooted at ``identidad/``, so
        a constancia for A can never be retained under B, and the profile repository is the
        provider's own store: there is no second source of truth to keep in step.
        """
        store = self._store()
        return OnboardContributorUseCase(
            sink=FilesystemCsfArtifactSink(context.paths.identity, self._clock.now),
            parser=PdfCsfParser(),
            resolver=resolve_contributor_profile,
            artifacts=store.csf_artifacts,
            profiles=store.profiles,
            clock=self._clock,
        )

    def _certificate_rfc(self, context: TaxpayerContext) -> Rfc:
        """The RFC the installed certificate declares, or the configured one when absent.

        §2 asks Configuration to validate the taxpayer against the *certificate*, and a
        ``.cer`` carries its RFC without any password (§7a). When no pair is installed yet,
        the configured RFC stands in — never as a passing check, but so the constancia's own
        RFC can still be validated; readiness reports ``fiel`` separately as unsatisfied, so
        the installation cannot look complete while that leg is missing.
        """
        try:
            cer_path, _ = resolve_fiel_pair(context.paths)
            return read_certificate(cer_path.read_bytes()).rfc
        except (SetupError, OSError, ValueError):
            return context.rfc

    def _readiness(self, context: TaxpayerContext | Unavailable) -> tuple[ReadinessItem, ...]:
        """The five prerequisites, each answered from the installation as it is now.

        **A probe may fail; the screen may not.** ``[C]`` is the first screen of the product
        and has to open on a fresh, broken or half-installed machine, so each probe is
        isolated: an exception becomes *that item is not ready*, with a code, and the other
        four are still answered. Before this isolation, a storage that could not be opened
        made ``[C]`` raise, the bridge turn it into ``OPERATION_FAILED``, and the accountant
        see ``ERROR AL PROCESAR`` instead of a configuration screen (P0).
        """
        if isinstance(context, Unavailable):
            return tuple(
                ReadinessItem(item=name, ready=False, detail=context.reason)
                for name in READINESS_ITEMS
            )
        fiel, fiel_detail = self._readiness_probe(
            "fiel", lambda: self._identity_ready(context.rfc.value), "identity_unavailable"
        )
        csf, csf_detail = self._csf_readiness(context)
        regimen = context.profile is not None and bool(
            context.profile.profile.regimen_fiscal.code
            or context.profile.profile.regimen_fiscal.description
        )
        catalogo, catalogo_detail = self._readiness_probe(
            "catalogo",
            lambda: self._chart_resolves(context.rfc.value),
            "mapping_unavailable",
        )
        if not catalogo and self._unassigned_roles(context.rfc.value):
            # The file loads but leaves roles blank: a draft, not a missing chart (§10a).
            catalogo_detail = "mapping_incomplete"
        return (
            ReadinessItem(item="contribuyente", ready=True),
            ReadinessItem(item="fiel", ready=fiel, detail=fiel_detail),
            ReadinessItem(item="csf", ready=csf, detail=csf_detail),
            ReadinessItem(
                item="regimen", ready=regimen, detail=None if regimen else "profile_missing"
            ),
            ReadinessItem(item="catalogo", ready=catalogo, detail=catalogo_detail),
        )

    def _readiness_probe(
        self, name: str, answer: Callable[[], bool], detail: str
    ) -> tuple[bool, str | None]:
        """One prerequisite, answered without letting a fault reach the screen.

        An exception here is *this* prerequisite being unsatisfied, recorded by type (never
        by arguments, which could name a path) so a broken installation stays diagnosable
        without turning Configuration into a traceback viewer.
        """
        try:
            ready = bool(answer())
        except Exception as error:  # a broken store, an unreadable chart, a bad certificate
            _LOGGER.warning(
                "no se pudo comprobar %s para la configuración: %s",
                name,
                type(error).__name__,
            )
            return False, detail
        return ready, None if ready else detail

    def _csf_readiness(self, context: TaxpayerContext) -> tuple[bool, str | None]:
        """Is there a profile whose source is the constancia on disk, and why not."""
        if context.profile is None:
            return False, "profile_missing"
        path = csf_path(context)
        if not path.is_file():
            return False, "csf_unavailable"
        try:
            digest = sha256_hex(path.read_bytes())
        except OSError:
            return False, "csf_unavailable"
        if context.profile.csf_hash != digest:
            return False, "csf_profile_mismatch"
        return True, None

    def _chart_resolves(self, client: str) -> bool:
        """The chart exists, parses, and names an account for every role a rule can use."""
        try:
            mapping = self._store().mapping.mapping_for(Rfc(client))
            return mapping.unresolved(AccountRole) == ()
        except (SatClientError, OSError, ValueError):
            return False

    def _taxpayer_fields(
        self, context: TaxpayerContext | Unavailable
    ) -> tuple[ConfigurationField, ...]:
        """What the constancia said, drawn as *reported* values (never inputs).

        Read from the persisted profile, so the régimen and the razón social appear the
        moment the import succeeds and are still there after a restart.
        """
        facts = (
            None
            if isinstance(context, Unavailable) or context.profile is None
            else (context.profile.profile)
        )
        # Detection and validation are different facts (P0): a file that is present but not
        # yet onboarded is PENDING, never absent and never a validation failure. A document
        # *picked* in this window counts as detected even before it is copied: otherwise a
        # refused RFC would be drawn as "nothing here" instead of as the refusal it is.
        picked = self._picked_name(CSF_KIND)
        detected = not isinstance(context, Unavailable) and csf_path(context).is_file()
        if isinstance(context, Unavailable) or not (detected or picked):
            csf_state = "missing"
        elif facts is None:
            csf_state = self._csf_auto_state or "pending"
        else:
            ready, detail = self._csf_readiness(context)
            csf_state = "valid" if ready else (detail or "invalid")
        stored = self._stored_csf_name(context)
        return (
            ConfigurationField(
                field=RAZON_FIELD,
                value="" if facts is None else facts.nombre,
                read_only=True,
                group=TAXPAYER_GROUP,
            ),
            ConfigurationField(
                field=PERSONA_FIELD,
                value="" if facts is None else facts.persona_tipo.value,
                read_only=True,
                group=TAXPAYER_GROUP,
            ),
            ConfigurationField(
                field=OBLIGACIONES_FIELD,
                value="" if facts is None else _obligations_text(facts.obligaciones),
                read_only=True,
                group=TAXPAYER_GROUP,
            ),
            ConfigurationField(
                field=CSF_FIELD,
                value=picked or stored,
                read_only=True,
                action="csf",
                group=TAXPAYER_GROUP,
            ),
            ConfigurationField(
                field=CSF_STATE_FIELD,
                value=csf_state,
                read_only=True,
                group=TAXPAYER_GROUP,
            ),
        )

    def _stored_csf_name(self, context: TaxpayerContext | Unavailable) -> str:
        """The constancia already on disk, by name — never by path (B5)."""
        if isinstance(context, Unavailable):
            return ""
        path = csf_path(context)
        return path.name if path.is_file() else ""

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
        except OSError as error:
            # A permission or disk failure: recorded by type only (never the message, which can
            # name a path), and answered with its own reason instead of a generic fault.
            _LOGGER.warning("la instalación de credenciales falló: %s", type(error).__name__)
            return self._credentials_failed("filesystem_error")
        except Exception as error:
            _LOGGER.error("la instalación de credenciales falló: %s", type(error).__name__)
            return self._credentials_failed("internal_error")
        return self._credentials_installed(installed)

    def _credentials_failed(self, reason: str) -> ScreenOutcome:
        """A failure no ``SetupProblem`` names: still a terminal, coded answer."""
        return ScreenOutcome(
            accepted=False,
            detail="invalid_configuration",
            errors=(FieldError(field=CREDENTIALS_FORM_FIELD, reason=reason),),
            view=self._configuration_view(),
        )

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

    def _selected_client(self) -> str:
        """The taxpayer this launch acts for, by RFC, or empty when nobody is selected.

        The same resolver the screens and the header use, so "did the selection change?" is
        answered by the truth rather than by comparing two stored strings: a single folder is
        selected without a stored value, and saving a *different* client must still count as a
        switch.
        """
        try:
            context = self._context()
        except Exception:  # an unreadable installation selects nobody, and that is a change
            return ""
        return context.rfc.value if isinstance(context, TaxpayerContext) else ""

    def _forget_picks(self) -> None:
        """Drop the session's picks and the typed credential RFC: they belong to one taxpayer.

        A picked `.cer`, `.key` or constancia is a scratch value for *the* taxpayer the form was
        drawn for. Carrying them into another selection would show one contributor's file names
        under another's RFC — and let an installation submit a pair it never picked for them.
        """
        self._credential_picks.clear()
        self._credential_rfc = ""
        self._csf_auto_state = None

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
            snapshots=storage.snapshots,
            status=(
                None
                if self._status_policy is None
                else ResolveStatusUseCase(
                    policy=self._status_policy,
                    snapshots=storage.snapshots,
                    clock=self._clock,
                    sleeper=self._status_sleeper,
                    progress=self._state,
                )
            ),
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
    clock: Clock | None = None,
    selected_client: str | None = None,
    status_policy: StatusVerificationPolicy | None = None,
    status_sleeper: Sleeper | None = None,
) -> ScreenProvider:
    """Wire the real provider. This function is the one place concretes are named.

    ``selected_client`` is the taxpayer a caller selects *explicitly* before the first
    request, exactly as a person would with the dropdown. Nothing selects a taxpayer on its
    own — a folder that exists is a choice on offer, never a choice made — so a production
    launch never passes it; a test or a scripted launch that acts for one taxpayer does.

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
    if selected_client is not None:
        refusals = settings.save({SettingsStore.CLIENT_FIELD: selected_client})
        if refusals:
            reasons = ", ".join(refusal.reason for refusal in refusals)
            raise ValueError(f"the selected client was refused: {reasons}")
    credentials = credentials or ScriptedCredentialSource(rfc)
    #: A caller that owns "now" passes it: production composition injects ``SystemClock``
    #: so the future-month rule is judged against the real calendar. The fixed clock is
    #: the *demo's* and a test's, kept so a scripted screen does not drift with the date.
    engine_clock = clock or FixedClock()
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
        clock=engine_clock,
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
        status_policy=status_policy,
        status_sleeper=status_sleeper,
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
    snapshots: MetadataSnapshotStore | None = None,
    status: ResolveStatusUseCase | None = None,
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
            snapshots=snapshots,
        ),
        status=status,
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
