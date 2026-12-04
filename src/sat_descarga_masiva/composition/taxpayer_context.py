"""Who this launch acts for: one resolver, one answer, for the header and every screen (§7).

The header (``composition/providers/app_state.py``) and the five screens
(``composition/providers/desktop.py``) must name the *same* taxpayer, or a window can show one
contributor's name while writing another's books. They used to compose that answer separately —
each called ``client_layout`` with its own selection rule — so the agreement was a convention
rather than a fact. This module makes it a fact: :func:`resolve_taxpayer` is the only way a
composition-level collaborator learns who the taxpayer is.

What it answers with:

- :class:`TaxpayerContext` — the RFC, the client's own folders (§7's layout), and the persisted
  ``ContributorProfile`` when onboarding has run. It carries **values, not collaborators**: the
  providers keep their own stores, and this object cannot reach into them.
- :class:`Unavailable` — *why* nobody is selected, as a stable code the surface turns into words
  (§7b keeps the copy in the page). ``no_root_chosen`` and ``root_unavailable`` are the data-root
  answers; the rest are the selection answers the header already shipped.

Resolution is **per call**, never cached: a selection saved in ``[C]``, a folder created or moved
while the window is open, and a data root switched by the folder picker all take effect on the
next request without a restart. The callers asking "on every call" is deliberate (see
``DesktopScreenProvider._active``) — one resolver is only *one truth* if it is actually re-asked.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sat_descarga_masiva.application.ports.persistence import ContributorProfileRepository
from sat_descarga_masiva.application.setup import SetupError
from sat_descarga_masiva.domain.model.contributor import ContributorProfileRecord
from sat_descarga_masiva.domain.model.value_objects import Rfc
from sat_descarga_masiva.infrastructure.client_layout import (
    ClientPaths,
    choose_client,
    client_paths,
    known_clients,
)

__all__ = [
    "AMBIGUOUS_TAXPAYER",
    "NO_ROOT_CHOSEN",
    "NO_TAXPAYER",
    "ROOT_UNAVAILABLE",
    "STATE_UNAVAILABLE",
    "TaxpayerContext",
    "Unavailable",
    "resolve_taxpayer",
]

#: No contributor is selected and the installation does not have exactly one either.
NO_TAXPAYER: str = "no_taxpayer"
#: Several contributors exist and the saved selection names none of them.
AMBIGUOUS_TAXPAYER: str = "ambiguous_taxpayer"
#: Reading the installation raised — a fact about the disk, not about the taxpayer.
STATE_UNAVAILABLE: str = "state_unavailable"
#: No data root has been chosen yet: the first-run state of a fresh installation.
NO_ROOT_CHOSEN: str = "no_root_chosen"
#: A root is stored but is not a readable directory any more (moved, unmounted, renamed).
ROOT_UNAVAILABLE: str = "root_unavailable"


@dataclass(frozen=True)
class TaxpayerContext:
    """One taxpayer, resolved: their RFC, their folders, their profile if any.

    ``selection_reason`` records *how* they were chosen — an explicit selection or the only
    folder there is — because the two are different facts and a screen that had to guess would
    be re-deriving a decision this object already made.
    """

    rfc: Rfc
    paths: ClientPaths
    profile: ContributorProfileRecord | None
    selection_reason: str

    @property
    def name(self) -> str:
        """The contributor's registered name, or empty when no CSF has been onboarded.

        Never a guess: a certificate names an RFC, not a razón social (§7a), so a header with no
        profile shows the RFC alone instead of inventing a name for it.
        """
        return "" if self.profile is None else self.profile.profile.nombre


@dataclass(frozen=True)
class Unavailable:
    """Why there is no taxpayer: a stable code, never a sentence (§7b)."""

    reason: str


def resolve_taxpayer(
    data_root: object,
    selected: str | None = None,
    *,
    profiles: ContributorProfileRepository | None = None,
) -> TaxpayerContext | Unavailable:
    """The taxpayer this installation acts for, or the reason there is none.

    ``data_root`` is accepted as ``object`` so a caller cannot accidentally pass a string that
    is *not* a path: every real caller passes a ``Path`` or ``None`` (a launch with no
    installation chosen). Anything else is ``state_unavailable`` — the honest answer for "this
    installation could not be read", not an exception thrown at a surface.
    """
    root, problem = _root_state(data_root)
    if root is None:
        return Unavailable(reason=problem or STATE_UNAVAILABLE)
    try:
        folders = known_clients(root)
    except OSError:
        return Unavailable(reason=STATE_UNAVAILABLE)
    chosen = choose_client(folders, selected)
    if chosen is None:
        return Unavailable(reason=AMBIGUOUS_TAXPAYER if len(folders) > 1 else NO_TAXPAYER)
    rfc = Rfc(chosen)
    try:
        paths = client_paths(root, chosen)
    except SetupError:
        return Unavailable(reason=STATE_UNAVAILABLE)
    reason = "selected" if chosen == (selected or "").strip() else "only_one"
    return TaxpayerContext(
        rfc=rfc, paths=paths, profile=_profile(profiles, rfc), selection_reason=reason
    )


def _root_state(data_root: object) -> tuple[Path | None, str | None]:
    """The usable root, or ``None`` and the code that says why it is not one."""
    if data_root is None:
        return None, NO_ROOT_CHOSEN
    if not isinstance(data_root, Path):
        return None, STATE_UNAVAILABLE
    try:
        if not data_root.is_dir():
            return None, ROOT_UNAVAILABLE
    except OSError:
        return None, STATE_UNAVAILABLE
    return data_root, None


def _profile(
    profiles: ContributorProfileRepository | None, rfc: Rfc
) -> ContributorProfileRecord | None:
    """The persisted profile, when there is a store to ask; a store that fails answers none.

    Deliberately swallowing: a profile is what a header *names* the taxpayer with, and losing
    it must not lose the taxpayer — the RFC is the identity, the name is a convenience.
    """
    if profiles is None:
        return None
    try:
        return profiles.latest(rfc)
    except Exception:  # noqa: BLE001 (a store that cannot answer is not a lost taxpayer)
        return None
