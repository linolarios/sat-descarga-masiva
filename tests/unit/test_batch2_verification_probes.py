"""The verification screen must keep *all* its probes across the Batch 2 rename.

The installed Windows smoke test began failing with "the verification screen opened
without its probes". It was not an empty screen: the Batch 2 rename changed the first
probe id from ``credentials`` (label ``CREDENCIALES``) to ``identity`` (label
``IDENTIDAD FIEL``), and the smoke still looked for the old *word*. These tests pin the
real behaviour the smoke must assert:

- production composition registers the six probes, in order, under their new ids;
- a probe that raises (an unavailable secure store, a certificate that cannot be read)
  fails its own row and leaves the other five intact — it never removes the collection;
- the readiness verdict is ``identity_unavailable`` when the identity row fails, and
  ``ready`` when it passes;
- the wire projection carries the complete collection unchanged;
- the Windows smoke's expected probe tuple cannot drift from the provider's ids.

Nothing here touches a socket or a real FINGER: the credential boundary is a callable.
"""

from __future__ import annotations

import ast
from pathlib import Path

from sat_descarga_masiva.application.ports.desktop_screens import ScreenName, VerificationView
from sat_descarga_masiva.composition.providers.desktop import build_screen_provider
from sat_descarga_masiva.desktop.screen_contract import screen_view_to_wire
from support.installation import build_installation

EXPECTED = ("identity", "settings", "storage", "evidence", "mapping", "fiscal")

SMOKE_TEST = Path(__file__).resolve().parents[2] / "packaging" / "windows" / "smoke_test.py"


def _view(tmp_path: Path, probe: object) -> VerificationView:
    """The ``[V]`` view over a complete installation, with an injected identity probe."""
    root = build_installation(tmp_path / "datos")
    provider = build_screen_provider(
        workdir=tmp_path / "source",
        data_root=root,
        selected_client="AAA010101AAA",
        credentials_probe=probe,  # type: ignore[arg-type]
    )
    try:
        view = provider.query(ScreenName.VERIFY)
    finally:
        provider.close()
    assert isinstance(view, VerificationView)
    return view


def test_production_provider_registers_every_probe_in_order(tmp_path: Path) -> None:
    """Six probes, in the order the panel draws them, under the renamed ids."""
    view = _view(tmp_path, lambda root, client: True)

    assert tuple(check.check for check in view.checks) == EXPECTED
    assert "credentials" not in {check.check for check in view.checks}
    assert view.level.value == "ready", "a complete installation with a valid FIEL is ready"


def test_an_unavailable_identity_probe_does_not_remove_the_other_probes(tmp_path: Path) -> None:
    """A store that cannot be reached fails its row; the screen still has six probes."""

    def broken(root: Path, client: str) -> bool:  # noqa: ARG001 - the boundary's signature
        raise RuntimeError("el llavero del sistema no responde")

    view = _view(tmp_path, broken)

    assert tuple(check.check for check in view.checks) == EXPECTED
    assert len(view.checks) == len(EXPECTED), "an unavailable store never empties the screen"
    by_id = {check.check: check for check in view.checks}
    assert by_id["identity"].ok is False
    assert by_id["identity"].detail == "identity_unavailable"
    assert all(by_id[name].ok for name in EXPECTED[1:]), "the other five probes still ran"


def test_a_failed_identity_probe_is_a_named_refusal_not_a_blank_panel(tmp_path: Path) -> None:
    """The readiness verdict says *what* failed; it is not a generic failure."""
    view = _view(tmp_path, lambda root, client: False)

    assert view.level.value == "failed"
    assert view.detail == "identity_unavailable"
    assert len(view.checks) == len(EXPECTED)


def test_the_wire_contract_preserves_the_complete_probe_collection(tmp_path: Path) -> None:
    """What the page receives is the whole collection, ids and results included."""
    view = _view(tmp_path, lambda root, client: True)

    wire = screen_view_to_wire(view)

    assert wire["screen"] == "verify"
    assert [check["check"] for check in wire["checks"]] == list(EXPECTED)
    assert all(check["ok"] is True for check in wire["checks"])


def _smoke_probes() -> tuple[str, ...]:
    """Read the probe tuple the Windows smoke pins, without importing the Windows module."""
    tree = ast.parse(SMOKE_TEST.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "VERIFICATION_PROBES"
            for target in node.targets
        ):
            value = ast.literal_eval(node.value)
            assert isinstance(value, tuple)
            return value
    raise AssertionError("smoke_test.py does not define VERIFICATION_PROBES")


def test_the_windows_smoke_expects_exactly_the_probes_the_provider_registers(
    tmp_path: Path,
) -> None:
    """The installer's assertion and the provider's ids cannot drift apart silently."""
    view = _view(tmp_path, lambda root, client: True)

    assert _smoke_probes() == tuple(check.check for check in view.checks)
