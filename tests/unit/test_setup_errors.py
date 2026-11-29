"""CLI-4A: the setup/preflight failure contract (§7, §7a, §2 #6).

A client with no folder, a missing ``.cer``/``.key``, a password the vault does
not hold, or a certificate that expired is **local readiness**, not a SAT
execution failure. It therefore lives in ``application/setup.py`` and is
deliberately **not** part of the ``SatClientError`` hierarchy: a broad
``except SatClientError`` must never swallow a configuration problem, and a
``except SetupError`` must never swallow a failed download.

``detail`` is presentation-safe **by construction**: our code writes it from a
fact it derived (a filename, an expected RFC, a date), never from ``str(exc)``
of ``cryptography``/``keyring``/``satcfdi``, so a backend message can never
reach a panel or a log.
"""

import ast
import re
import sys
from pathlib import Path

import pytest

from sat_descarga_masiva.application import setup
from sat_descarga_masiva.application.setup import SetupError, SetupProblem
from sat_descarga_masiva.domain import errors as domain_errors

_SRC = Path(setup.__file__).resolve().parent.parent
"""The package root, so the raise-site guard scans real code rather than a word."""


def _setup_raise_sites() -> list[ast.Call]:
    """Every ``raise SetupError(...)`` call in the package."""
    calls: list[ast.Call] = []
    for path in sorted(_SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Raise) or not isinstance(node.exc, ast.Call):
                continue
            func = node.exc.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name == "SetupError":
                calls.append(node.exc)
    return calls


def test_setup_error_is_not_a_sat_client_error() -> None:
    # Two disjoint hierarchies: each `except` clause can only catch its own kind.
    assert not issubclass(SetupError, domain_errors.SatClientError)
    assert issubclass(SetupError, Exception)


def test_problem_is_required_and_keyword_only() -> None:
    with pytest.raises(TypeError):
        SetupError("boom")  # type: ignore[call-arg]


def test_detail_defaults_to_empty() -> None:
    assert SetupError("boom", problem=SetupProblem.NO_CLIENTS).detail == ""


def test_the_error_carries_the_problem_and_the_safe_detail() -> None:
    error = SetupError(
        "la contraseña no abre la llave",
        problem=SetupProblem.INVALID_PASSWORD,
        detail="RFC esperado: AAA010101AAA",
    )

    assert error.problem is SetupProblem.INVALID_PASSWORD
    assert error.detail == "RFC esperado: AAA010101AAA"
    assert str(error) == "la contraseña no abre la llave"


def test_detail_never_reaches_str_or_repr() -> None:
    # `detail` is rendered by the presentation layer, not baked into the exception
    # text, so an accidental secret in it cannot surface through logging or a
    # traceback that prints the exception.
    error = SetupError(
        "la contraseña no abre la llave",
        problem=SetupProblem.INVALID_PASSWORD,
        detail="secreto-centinela",
    )

    assert "secreto-centinela" not in str(error)
    assert "secreto-centinela" not in repr(error)
    assert "invalid_password" in repr(error)


def test_the_problem_vocabulary_is_lowercase_words() -> None:
    # `cli/labels.py` keys its copy on the member, so the value is the stable name.
    for problem in SetupProblem:
        assert problem.value == problem.value.lower()
        assert " " not in problem.value
        assert "_" in problem.value or problem.value.isalpha()


def test_no_raise_site_builds_detail_from_an_exception() -> None:
    # The invariant, not a convention: `detail` never interpolates backend text.
    calls = _setup_raise_sites()
    assert calls, "the guard found no raise site, so it would prove nothing"

    offenders: list[str] = []
    for call in calls:
        for keyword in call.keywords:
            if keyword.arg != "detail":
                continue
            expression = ast.unparse(keyword.value)
            if re.search(r"\b(exc|err|error)\w*\b", expression):
                offenders.append(expression)
            if re.search(r"\b(str|repr|format)\(", expression):
                offenders.append(expression)
    assert offenders == []


def test_the_setup_contract_imports_only_the_standard_library() -> None:
    # Application layer, not infrastructure: no keyring/cryptography/filesystem work.
    source = Path(setup.__file__).read_text(encoding="utf-8")
    external = [
        module
        for node in ast.walk(ast.parse(source, filename="application/setup.py"))
        for module in _imported_roots(node)
        if module not in sys.stdlib_module_names and module != "__future__"
    ]
    assert external == []


def _imported_roots(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Import):
        return [alias.name.split(".")[0] for alias in node.names]
    if isinstance(node, ast.ImportFrom) and node.module:
        return [node.module.split(".")[0]]
    return []
