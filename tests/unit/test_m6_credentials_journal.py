"""Batch 2 correction: a journal is only followed when it describes this taxpayer's pair exactly.

The record is the only thing that tells recovery which files to delete or to put back, so a
record that can be *parsed* is not the same as a record that can be *trusted*. Every case here is
valid JSON that names something the transaction could never legitimately name — another taxpayer,
another version, another phase, a token with a separator in it, a path, an absolute path, a file
that is not ``.cer``/``.key`` — and each one must be refused **before any filesystem operation**,
leaving the folder byte-for-byte as it was.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sat_descarga_masiva.application.setup import SetupError, SetupProblem
from sat_descarga_masiva.domain.model.value_objects import Rfc
from sat_descarga_masiva.infrastructure.credentials import journal
from sat_descarga_masiva.infrastructure.credentials.installation import (
    FilesystemCredentialStore,
)
from support.fiel import write_pair

RFC = "AAA010101AAA"
OTHER_RFC = "BBB020202BBB"
TOKEN = "0123456789abcdef0123456789abcdef"

_ROOT: list[Path] = []


@pytest.fixture(autouse=True)
def _installed(tmp_path: Path) -> None:
    """A real installed pair, so "nothing was modified" is a claim about real bytes."""
    _ROOT[:] = [tmp_path / "datos"]
    write_pair(_ROOT[0] / RFC / "identidad", rfc=RFC)


def _identity() -> Path:
    return _ROOT[0] / RFC / "identidad"


def _snapshot() -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in sorted(_identity().iterdir())}


def _payload(**overrides: object) -> dict[str, object]:
    """A record this build would write, before one field is made illegitimate."""
    base: dict[str, object] = {
        "version": journal.VERSION,
        "client_rfc": RFC,
        "token": TOKEN,
        "phase": journal.COMMITTED,
        "targets": [f"{RFC}.cer", f"{RFC}.key"],
        "existed": [f"{RFC}.cer"],
        "removed": [],
    }
    base.update(overrides)
    return base


def _record(payload: object) -> None:
    (_identity() / journal.JOURNAL_NAME).write_text(json.dumps(payload), encoding="utf-8")


def _resume() -> object:
    return FilesystemCredentialStore().resume(_ROOT[0], Rfc(RFC))


#: One illegitimate field per case: all of them are syntactically valid JSON.
_REFUSED = [
    ("another taxpayer", _payload(client_rfc=OTHER_RFC)),
    ("unknown version", _payload(version=2)),
    ("version of another type", _payload(version="1")),
    ("unknown phase", _payload(phase="halfway")),
    ("phase of another type", _payload(phase=1)),
    ("token that is not 32 hex", _payload(token="nope")),
    ("token in upper case", _payload(token=TOKEN.upper())),
    ("token with a traversal", _payload(token="../../x")),
    ("token of the wrong length", _payload(token=TOKEN + "0")),
    ("target with a traversal", _payload(targets=["../../etc/passwd", f"{RFC}.key"])),
    ("absolute target", _payload(targets=["/etc/passwd", f"{RFC}.key"])),
    ("target with a separator", _payload(targets=[f"otra/{RFC}.cer", f"{RFC}.key"])),
    ("unexpected target extension", _payload(targets=[f"{RFC}.txt", f"{RFC}.key"])),
    ("targets out of order", _payload(targets=[f"{RFC}.key", f"{RFC}.cer"])),
    ("targets with an extra file", _payload(targets=[f"{RFC}.cer", f"{RFC}.key", "x.cer"])),
    ("targets that are not a list", _payload(targets=f"{RFC}.cer")),
    ("previous file outside the pair", _payload(existed=["vieja.cer"])),
    ("previous file with a traversal", _payload(existed=["../x.cer"])),
    ("removal with a traversal", _payload(removed=["../vieja.cer"])),
    ("removal with a directory", _payload(removed=["sub/vieja.cer"])),
    ("removal that is absolute", _payload(removed=["/etc/passwd"])),
    ("removal with another extension", _payload(removed=["vieja.txt"])),
    ("removal that is a dot-file", _payload(removed=[".oculto.cer"])),
    ("removal that names the new file", _payload(removed=[f"{RFC}.cer"])),
    ("removal that names a backup", _payload(removed=[f"vieja.cer{journal.BACKUP_MARK}{TOKEN}"])),
    ("removal that is not a string", _payload(removed=[7])),
    ("removal that is not a list", _payload(removed="vieja.cer")),
]


@pytest.mark.parametrize(("reason", "payload"), _REFUSED, ids=[case[0] for case in _REFUSED])
def test_a_record_that_names_something_illegitimate_is_refused(
    reason: str, payload: object
) -> None:
    """Each case is valid JSON and an invalid record: refused, with nothing touched on disk."""
    _record(payload)
    before = _snapshot()

    with pytest.raises(SetupError) as raised:
        _resume()

    assert raised.value.problem is SetupProblem.CREDENTIALS_RECOVERY_UNAVAILABLE, reason
    assert _snapshot() == before, "a refused record performs no filesystem operation"


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param([], id="a list"),
        pytest.param("texto", id="a string"),
        pytest.param(7, id="a number"),
        pytest.param(None, id="null"),
        pytest.param({}, id="an empty object"),
        pytest.param({"version": journal.VERSION}, id="nothing but the version"),
    ],
)
def test_a_record_that_is_not_a_record_is_refused(payload: object) -> None:
    """Parsing is not validating: ``{}`` loads fine and describes nothing."""
    _record(payload)
    before = _snapshot()

    with pytest.raises(SetupError) as raised:
        _resume()

    assert raised.value.problem is SetupProblem.CREDENTIALS_RECOVERY_UNAVAILABLE
    assert _snapshot() == before


def test_a_record_this_build_would_write_is_accepted() -> None:
    """The positive control: the rules must not refuse what the installer actually writes."""
    _record(_payload())

    pending = _resume()

    assert pending is not None
    assert pending.committed is True
    assert pending.replaced is True


def test_a_record_without_a_journal_is_simply_absent() -> None:
    """Absent and refused are different answers, and only one means "nothing to do"."""
    assert _resume() is None
