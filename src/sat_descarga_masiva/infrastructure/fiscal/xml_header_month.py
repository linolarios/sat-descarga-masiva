"""The fiscal month a CFDI states, read without the fiscal parser (§7, §8a).

A Process run has to decide *before* the fiscal stage parses a document whether the document
belongs to the requested month, so the date has to be readable from the bytes without going
through ``SatcfdiFiscalParser``. This adapter does exactly one thing: read the root element's
``Fecha`` attribute and hand it to :func:`fiscal.period.fiscal_month`.

Two rules it inherits from ``fiscal/period.py``, and one of its own:

- the **written** calendar date is used, never a UTC normalisation — a document's offset is
  its own emission offset, and shifting it could move it into another period;
- a REP's ``FechaPago`` is never consulted: §8a rule 4.5 dates the entry by the header;
- **any read failure is ``None``**, never an exception. Malformed XML is what the fiscal stage
  counts as ``failed``, and a reader that raised here would turn a bad document into a failed
  *run* — the parser is still the one that gets to judge whether these are CFDI bytes.
"""

from __future__ import annotations

from typing import Final

from lxml import etree  # type: ignore[import-untyped]  # no stubs installed

from sat_descarga_masiva.fiscal.period import fiscal_month, header_date

__all__ = ["XmlHeaderMonthReader"]

#: The attribute the header date lives in, on any comprobante root (CFDI 3.3/4.0, retenciones).
_FECHA: Final[str] = "Fecha"


class XmlHeaderMonthReader:
    """``EvidenceMonthReader`` over the root ``Fecha`` attribute."""

    def fiscal_month(self, data: bytes) -> str | None:
        """The month the document's own header states, or ``None`` when it states none."""
        value = self._fecha(data)
        if value is None:
            return None
        try:
            parsed = header_date(value)
        except (TypeError, ValueError):  # a non-string attribute is not a date
            return None
        return None if parsed is None else fiscal_month(parsed)

    def _fecha(self, data: bytes) -> str | None:
        """The root's ``Fecha`` attribute, or ``None`` for anything unreadable.

        ``recover=False`` and no DTD loading: this reads a header from bytes that are about to
        be parsed properly, so it must neither repair bad input nor resolve an entity, and it
        must never raise for input the fiscal stage is going to count as ``failed``.
        """
        parser = etree.XMLParser(resolve_entities=False, no_network=True, recover=False)
        try:
            root = etree.fromstring(data, parser=parser)
        except etree.XMLSyntaxError:
            return None
        except (ValueError, LookupError):  # e.g. an encoding declaration lxml cannot honour
            return None
        if not isinstance(root.tag, str):  # a comment or a processing instruction document
            return None
        value = root.get(_FECHA)
        return value if isinstance(value, str) else None
