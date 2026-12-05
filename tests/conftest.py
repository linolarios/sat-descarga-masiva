"""Shared fixtures. Generates a self-signed FIEL de PRUEBAS in-memory (never a real e.firma)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from sat_descarga_masiva.composition.providers.desktop import WORKSPACE_ROOT_ENV
from sat_descarga_masiva.infrastructure.credentials.fiel import CryptographyFielLoader, FielIdentity
from support import launches

TEST_RFC = "AAA010101AAA"
TEST_PASSWORD = "test-password"


@pytest.fixture(scope="session")
def fiel_bytes() -> tuple[bytes, bytes, str, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, "FIEL DE PRUEBAS"),
            x509.NameAttribute(x509.ObjectIdentifier("2.5.4.45"), f"{TEST_RFC} / TEST"),
        ]
    )
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=365))
        .sign(key, hashes.SHA256())
    )
    cer_der = cert.public_bytes(serialization.Encoding.DER)
    key_der = key.private_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.BestAvailableEncryption(TEST_PASSWORD.encode()),
    )
    return cer_der, key_der, TEST_PASSWORD, TEST_RFC


@pytest.fixture()
def fiel(fiel_bytes: tuple[bytes, bytes, str, str]) -> FielIdentity:
    cer, key, pwd, _ = fiel_bytes
    return CryptographyFielLoader().load(cer, key, pwd)


def launch_directories() -> set[Path]:
    """The launch workspaces that exist right now, under this test's own root."""
    return launches.launch_directories()


@pytest.fixture(autouse=True)
def installation_directory_is_hermetic(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """No test may write into the real user's configuration directory.

    ``configuracion.conf`` lives in the *installation* directory (``composition.desktop``),
    which defaults to ``~/.config/sat-descarga``. A launch built in a test would therefore
    read — and, on a save, write — the developer's own configuration, which is both a side
    effect and a source of flakiness. Every test gets its own, set before any listener runs.
    """
    monkeypatch.setenv(
        "SAT_DESCARGA_INSTALL_DIR", str(tmp_path_factory.mktemp("instalacion-config"))
    )


@pytest.fixture(autouse=True)
def launch_workspace_is_hermetic(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[None]:
    """Every launch a test builds keeps its workspace inside a directory only that test owns.

    ``SourceWorkspace.create()`` calls ``mkdtemp``, which lands in the *system* temp directory
    unless told otherwise — a location every test, every other suite and every leftover process
    shares. So one test's un-closed provider could be seen by another test that looked there,
    and a check of "nothing was left behind" would answer for the machine, not for the test.

    Pointing the base at a per-test directory fixes both halves at once: a test physically
    cannot observe another's launch directories, and the guard below can assert on *its own*.
    """
    root = tmp_path_factory.mktemp("lanzamientos")
    monkeypatch.setenv(WORKSPACE_ROOT_ENV, str(root))
    yield


@pytest.fixture(autouse=True)
def no_launch_directory_survives_a_test() -> Iterator[None]:
    """A launch's workspace is the owner's to remove, and a test is a launch.

    ``SourceWorkspace`` removes what ``build_screen_provider()`` created, and the lifecycle
    suite proves it for the window, the dev server and the exception path. This guard covers
    the case none of those can: a test that builds a provider, never closes it and lets
    ``mkdtemp`` drop a directory behind.

    It scans **this test's** launch root (``launch_workspace_is_hermetic``), never the shared
    system temp directory: a global scan would make one test's leftovers fail another's, in an
    order that depends on collection — exactly the flake this replaced.
    """
    before = launch_directories()
    yield
    leaked = sorted(launch_directories() - before)
    assert leaked == [], f"a test left a launch directory behind: {leaked}"
