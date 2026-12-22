"""SAT EstadoSolicitud as a stable protocol-state enum."""

from __future__ import annotations

from enum import IntEnum


class RequestState(IntEnum):
    UNKNOWN = 0  # SAT sent no usable state; it does so alongside an error code (5004, 305...)
    ACCEPTED = 1
    PROCESSING = 2
    COMPLETED = 3
    ERROR = 4
    REJECTED = 5
    EXPIRED = 6  # state 6; not a fixed 72h business constant

    @classmethod
    def from_sat(cls, value: int) -> RequestState:
        """A state this client has never seen must not crash it: it reads as UNKNOWN.

        Explicit rather than ``_missing_``: that hook makes ``anything in RequestState``
        true on Python 3.12+, which breaks membership checks against the enum.
        """
        try:
            return cls(value)
        except ValueError:
            return cls.UNKNOWN
