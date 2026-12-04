"""Shared fixtures. Generates a self-signed FIEL de PRUEBAS in-memory (never a real e.firma)."""

from __future__ import annotations

import datetime as dt
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from sat_descarga_masiva.infrastructure.credentials.fiel import CryptographyFielLoader, FielIdentity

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
    """The directories a desktop launch owns, as the operating system sees them."""
    return set(Path(tempfile.gettempdir()).glob("sat-desktop-source-*"))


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
def no_launch_directory_survives_a_test() -> Iterator[None]:
    """A launch's workspace is the owner's to remove, and a test is a launch.

    ``SourceWorkspace`` removes what ``build_screen_provider()`` created, and the lifecycle
    suite proves it for the window, the dev server and the exception path. This guard covers
    the case none of those can: a test that builds a provider, never closes it and lets
    ``mkdtemp`` drop a directory in the system temp dir for the life of the machine.
    """
    before = launch_directories()
    yield
    leaked = sorted(launch_directories() - before)
    assert leaked == [], f"a test left a launch directory behind: {leaked}"
