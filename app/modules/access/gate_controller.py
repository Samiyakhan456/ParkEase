"""Automated gates are future work (spec 2.2, 8.8): this interface is the plug-in point for a
barrier controller, and the only implementation does nothing. A guard opens the barrier
after the scanner page shows ACCESS GRANTED."""

import uuid
from typing import Literal, Protocol

GateStatus = Literal["unknown", "open", "closed"]


class GateController(Protocol):
    def open(self, gate_id: uuid.UUID) -> None:
        """Open the barrier at `gate_id`. Called after a granted scan has committed; a
        controller that fails must not undo the access decision."""
        ...

    def status(self, gate_id: uuid.UUID) -> GateStatus: ...


class NoopGateController:
    """No hardware: does nothing and reports `unknown`."""

    def open(self, gate_id: uuid.UUID) -> None:
        return None

    def status(self, gate_id: uuid.UUID) -> GateStatus:
        return "unknown"
