"""Local setup/preflight failures — application-level, deliberately not domain (§7, §7a).

A client with no folder, a missing ``.cer``/``.key``, a password the vault does not
hold, or a certificate that expired is **local readiness**: the run never reached
the SAT, so nothing here is a SAT verdict and nothing here is a domain fact about a
taxpayer or a document. It sits beside the ports rather than inside ``domain`` for
that reason, and it is **not** a ``SatClientError``: an ``except SatClientError``
around a download must never swallow a configuration problem, and an
``except SetupError`` must never swallow a failed download.

Dependency direction: ``cli`` and ``infrastructure`` both depend inward on this
contract; it depends on nothing but the standard library. Keyring, cryptography,
filesystem layout and ``rich`` stay in the tiers that own them — this module
carries vocabulary and the failure itself, never an adapter.
"""

from __future__ import annotations

from enum import StrEnum


class SetupProblem(StrEnum):
    """Why a client is not ready to run — a local fact, never a SAT classification."""

    NO_CLIENTS = "no_clients"
    CLIENT_NOT_FOUND = "client_not_found"
    MISSING_CERTIFICATE = "missing_certificate"
    MISSING_PRIVATE_KEY = "missing_private_key"
    # The file is *there* and still useless — a PEM `.cer`, a truncated download, a
    # key from another client. A different fix from "copy the file you forgot", so
    # a different code.
    CERTIFICATE_UNREADABLE = "certificate_unreadable"
    PRIVATE_KEY_UNREADABLE = "private_key_unreadable"
    MISSING_PASSWORD = "missing_password"
    INVALID_PASSWORD = "invalid_password"
    VAULT_UNAVAILABLE = "vault_unavailable"
    CERTIFICATE_EXPIRED = "certificate_expired"
    CERTIFICATE_NOT_YET_VALID = "certificate_not_yet_valid"
    RFC_MISMATCH = "rfc_mismatch"
    #: The password opened the key, but that key is not the certificate's own. Distinct from
    #: ``INVALID_PASSWORD`` because the fix is different: fetch the *other* file, not the
    #: other password.
    PRIVATE_KEY_MISMATCH = "private_key_mismatch"
    AMBIGUOUS_IDENTITY = "ambiguous_identity"
    #: A taxpayer typed into the credentials form is not an RFC at all (a typo, an empty
    #: field, a name). Refused before any file is read, so nothing is copied for a name that
    #: cannot be a folder.
    INVALID_RFC = "invalid_rfc"
    #: A *different* pair is already installed and the caller did not confirm replacing it
    #: (§7: a person's identity is never overwritten by a second click).
    CREDENTIALS_CONFIRMATION_REQUIRED = "credentials_confirmation_required"
    #: The swap could not be completed and the pair that was there has been restored. Nothing
    #: is half-installed; the fix is a filesystem one.
    CREDENTIALS_NOT_INSTALLED = "credentials_not_installed"
    #: The database file predates the composite document key (schema v7). The rows are intact
    #: and the *build* cannot read them: every read filters on `contributor_rfc`, which the old
    #: table does not have. Nothing repairs it in place — the file is disposable development
    #: data — so the fix is a reset, stated as such instead of surfacing later as
    #: "no such column".
    STALE_DATABASE = "stale_database"
    #: An installation was interrupted and its record on disk cannot be read, so it cannot be
    #: settled. Refused rather than ignored: "nothing was interrupted" is exactly the wrong
    #: conclusion, and it is the one that restores the wrong files.
    CREDENTIALS_RECOVERY_UNAVAILABLE = "credentials_recovery_unavailable"


class SetupError(Exception):
    """A local readiness failure, resolved by the user — not by retrying.

    ``detail`` is **presentation-safe data only**. Our code writes it from a fact
    it derived itself — a filename, the expected RFC, a date — so it may be shown
    in a panel or written to a run log. It must never be ``str(exc)``/``repr(exc)``
    of ``cryptography``/``keyring``/``satcfdi``: a backend message can echo key
    material and is not part of this contract. It is also deliberately absent from
    ``str``/``repr`` so a traceback or a log line printing the exception cannot
    surface it (§2 #6).
    """

    def __init__(self, message: str, *, problem: SetupProblem, detail: str = "") -> None:
        super().__init__(message)
        self.problem = problem
        self.detail = detail

    def __repr__(self) -> str:
        return f"SetupError(problem={self.problem.value!r}, message={self.args[0]!r})"
