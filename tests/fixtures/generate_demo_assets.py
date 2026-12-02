"""Regenerate the desktop demo's committed assets (M6-DESKTOP-UI step 7).

Synthetic TEST data only: the RFC is one of the SAT's published generic test RFCs, the names
are placeholders and no key material exists anywhere. The assets are *regenerated*, never
edited by hand, because two of them are binary:

- the constancia PDF (reportlab stamps a creation instant, so only the committed file is
  byte-stable — this script is how you replace it);
- the demo package (its bytes are pinned by `demo_assets.build_package_bytes`, so this script
  writes exactly what that function builds; the unit suite then fails if they ever diverge).

Run:  python tests/fixtures/generate_demo_assets.py
"""

from __future__ import annotations

from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

from sat_descarga_masiva.composition import demo_assets

_ASSETS = Path(demo_assets.__file__).parent

_LINES = [
    "CONSTANCIA DE SITUACIÓN FISCAL",
    "",
    f"RFC: {demo_assets.DEMO_RFC}",
    "Denominación o Razón Social: ACME SA DE CV",
    "Persona: Persona Moral",
    "Régimen Fiscal: 601 - General de Ley Personas Morales",
    "Situación Fiscal: Activo",
    "Fecha Inicio de Operaciones: 2020-01-01",
]


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def build_constancia() -> None:
    """Write the constancia the real parser reads (§7a's onboarding input)."""
    styles = getSampleStyleSheet()
    out = _ASSETS / demo_assets.CONSTANCIA
    document = SimpleDocTemplate(str(out), pagesize=letter)
    story = []
    for line in _LINES:
        story.append(Paragraph(_escape(line), styles["Normal"]))
        story.append(Spacer(1, 4))
    document.build(story)
    print(f"wrote {out}")


def build_package() -> None:
    """Write the package exactly as `build_package_bytes` builds it."""
    out = _ASSETS / demo_assets.PACKAGE
    out.write_bytes(demo_assets.build_package_bytes())
    print(f"wrote {out}")


if __name__ == "__main__":
    build_constancia()
    build_package()
