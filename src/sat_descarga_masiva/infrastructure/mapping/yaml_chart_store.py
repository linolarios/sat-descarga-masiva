"""`YamlChartDraftStore` — reads and atomically writes a client's chart draft (§10a).

It owns the file side of the ``[A]`` screen: ``<root>/<RFC>.yaml``, the same file
`YamlMappingProvider` reads. Two properties matter more than the format:

- **Atomic.** The new text goes to a temporary file in the same directory, is flushed and
  ``fsync``-ed, then ``os.replace``-d over the target. A failure at any step removes the temporary
  file and leaves the previous chart (and its version) byte-for-byte intact.
- **Deterministic.** Roles come out in `AccountRole` order, claves sorted, strings always quoted,
  so equivalent drafts serialize to identical bytes (§10a/determinism).

The persisted file is authoritative for the version (§10a/versioning): `save` compares the
draft's content hash with the one on disk and only then decides what to write.

"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path

from sat_descarga_masiva.application.chart_draft import (
    ChartDraft,
    InvalidChartDraft,
    build_draft,
    content_hash,
    next_version,
)
from sat_descarga_masiva.contabilidad.roles import AccountRole
from sat_descarga_masiva.domain.errors import InvalidMapping
from sat_descarga_masiva.domain.model.value_objects import Rfc
from sat_descarga_masiva.infrastructure.mapping.yaml_mapping import read_unique_yaml

__all__ = ["YamlChartDraftStore", "read_draft", "serialize_draft"]

_SUFFIX = ".yaml"


def serialize_draft(draft: ChartDraft) -> str:
    """The draft as YAML text, byte-deterministic for equivalent drafts."""
    lines = [
        f"mapping_version: {json.dumps(draft.mapping_version, ensure_ascii=False)}",
        "accounts:",
    ]
    lines.extend(
        f"  {role.value}: {json.dumps(draft.accounts.get(role, '').strip(), ensure_ascii=False)}"
        for role in AccountRole
    )
    if draft.classification:
        lines.append("classification:")
        lines.extend(
            f'  "{clave}": {category.value}'
            for clave, category in sorted(draft.classification.items())
        )
    else:
        lines.append("classification: {}")
    return "\n".join(lines) + "\n"


class YamlChartDraftStore:
    """Implements `application.ports.accounting.ChartDraftStore` over a directory of YAML files."""

    def __init__(self, root: Path | str) -> None:
        self._root = Path(root)

    def path_for(self, client_rfc: Rfc) -> Path:
        """Where this client's chart lives."""
        return self._root / f"{client_rfc.value}{_SUFFIX}"

    def load(self, client_rfc: Rfc) -> ChartDraft | None:
        """The persisted draft, or ``None`` if no file exists (`InvalidMapping` if unreadable)."""
        path = self.path_for(client_rfc)
        if not path.is_file():
            return None
        return read_draft(path)

    def save(self, client_rfc: Rfc, draft: ChartDraft, *, journal_highest: int) -> ChartDraft:
        """Validate, version and atomically write ``draft``; return what is now persisted.

        The draft is re-validated from its own text, so an object built by hand cannot bypass
        §10a/validation. Its ``mapping_version`` is ignored: progression belongs to the file.
        """
        checked = build_draft(
            mapping_version=draft.mapping_version or "1",
            accounts={role.value: value for role, value in draft.accounts.items()},
            classification={
                clave: category.value for clave, category in draft.classification.items()
            },
        )
        path = self.path_for(client_rfc)
        saved = self.load(client_rfc)
        changed = saved is None or content_hash(saved) != content_hash(checked)
        version = next_version(
            saved_version=None if saved is None else saved.mapping_version,
            journal_highest=journal_highest,
            changed=changed,
        )
        result = ChartDraft(version, checked.accounts, checked.classification)
        if saved is not None and not changed:
            return saved
        _write_atomically(path, serialize_draft(result))
        return result


def read_draft(path: Path) -> ChartDraft:
    """Parse one chart file into a draft, or raise `InvalidMapping` naming the fault.

    Public so an *import* can validate a file that lives anywhere before the store copies its
    content in; the file's own ``mapping_version`` is read but the store never keeps it.
    """
    raw = read_unique_yaml(path)
    if not isinstance(raw, Mapping):
        raise InvalidMapping(
            f"{path.name}: expected a mapping with 'mapping_version' and 'accounts'"
        )
    version = raw.get("mapping_version")
    accounts = raw.get("accounts")
    classification = raw.get("classification") or {}
    if not isinstance(version, str) or not version.strip():
        raise InvalidMapping(f"{path.name}: 'mapping_version' is mandatory")
    if not isinstance(accounts, Mapping) or not isinstance(classification, Mapping):
        raise InvalidMapping(f"{path.name}: 'accounts' and 'classification' must be mappings")
    if not all(isinstance(key, str) for key in (*accounts, *classification)):
        raise InvalidMapping(f"{path.name}: every key must be text")
    if not all(isinstance(value, str) for value in classification.values()):
        raise InvalidMapping(f"{path.name}: every classification entry must name a category")
    try:
        return build_draft(
            mapping_version=version, accounts=accounts, classification=classification
        )
    except InvalidChartDraft as error:
        raise InvalidMapping(f"{path.name}: {error}") from error


def _write_atomically(path: Path, text: str) -> None:
    """Write ``text`` over ``path`` so a reader sees the old file or the new one, never half."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise
