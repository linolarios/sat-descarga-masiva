"""`Finding` — one thing a projection noticed about the facts it read (§8/§9).

A finding is evidence a report owes its reader, not a control-flow signal: it names the
check (`code`), the fact it is about (`subject`: an entry key, a UUID, a vendor RFC or a
period) and the detail a human needs to act on. The Excel workbook prints findings in
`Reconciliacion`/`Requiere_Revision`; the DIOT gate refuses to emit a file while a blocking
condition is unresolved (§9).

Deliberately code-first: a page, a workbook and a log can all render a code, while only one
of them can render a Spanish sentence.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["Finding"]


@dataclass(frozen=True)
class Finding:
    """One detected condition: a stable `code`, the `subject` it is about, and why."""

    code: str
    subject: str
    detail: str

    def __post_init__(self) -> None:
        if not self.code.strip():
            raise ValueError("a finding is identified by its code, so an empty code is not one")
        if not self.subject.strip():
            raise ValueError(f"{self.code}: a finding says what it is about")
