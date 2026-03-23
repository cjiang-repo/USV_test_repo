"""
USV (Unmanned Surface Vessel) – individual vessel agent.

Each USV is modelled as a stateful autonomous agent with:
  - An explicit lifecycle state machine (Standby → Mission → Returning …)
  - Continuous telemetry ingestion
  - Local anomaly detection (last-resort, before shore-side systems process data)
  - Command execution queue
  - Self-reporting via the event bus
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..core.events import bus, Event, Topics
from ..core.models import (
    GeoPosition, Velocity, Attitude,
    VesselSpec, VesselState, VesselStatus,
    TelemetrySnapshot, VesselHealth, ComponentHealth,
    FaultRecord, FaultSeverity, Alert, AlertLevel,
)
from ..core.exceptions import VesselNotReadyError

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# State machine transitions
# ---------------------------------------------------------------------------

VALID_TRANSITIONS: Dict[VesselStatus, List[VesselStatus]] = {
    VesselStatus.INITIALIZING: [VesselStatus.STANDBY, VesselStatus.OFFLINE],
    VesselStatus.STANDBY:      [VesselStatus.ACTIVE, VesselStatus.MAINTENANCE, VesselStatus.OFFLINE],
    VesselStatus.ACTIVE:       [VesselStatus.MISSION, VesselStatus.STANDBY, VesselStatus.EMERGENCY, VesselStatus.MAINTENANCE],
    VesselStatus.MISSION:      [VesselStatus.RETURNING, VesselStatus.EMERGENCY, VesselStatus.ACTIVE],
    VesselStatus.RETURNING:    [VesselStatus.STANDBY, VesselStatus.EMERGENCY],
    VesselStatus.MAINTENANCE:  [VesselStatus.STANDBY, VesselStatus.OFFLINE],
    VesselStatus.EMERGENCY:    [VesselStatus.STANDBY, VesselStatus.OFFLINE, VesselStatus.MAINTENANCE],
    VesselStatus.OFFLINE:      [VesselStatus.INITIALIZING],
}


class StateMachineViolation(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Command abstraction
# ---------------------------------------------------------------------------

class Command:
    """Base class for all vessel commands."""
    name: str = "base_command"

    async def execute(self, vessel: "USVAgent") -> bool:
        raise NotImplementedError


class MoveToCommand(Command):
    name = "move_to"

    def __init__(self, target: GeoPosition, speed_ms: float = 5.0):
        self.target = target
        self.speed_ms = speed_ms

    async def execute(self, vessel: "USVAgent") -> bool:
        logger.info("[%s] Moving to %s at %.1f m/s", vessel.vessel_id, self.target, self.speed_ms)
        vessel.state.velocity = Velocity(surge=self.speed_ms, sway=0.0)
        return True


class EmergencyStopCommand(Command):
    name = "emergency_stop"

    async def execute(self, vessel: "USVAgent") -> bool:
        logger.warning("[%s] EMERGENCY STOP", vessel.vessel_id)
        vessel.state.velocity = Velocity(surge=0.0, sway=0.0)
        await vessel.transition_to(VesselStatus.EMERGENCY)
        return True


class ReturnToBaseCommand(Command):
    name = "return_to_base"

    def __init__(self, base: GeoPosition):
        self.base = base

    async def execute(self, vessel: "USVAgent") -> bool:
        logger.info("[%s] Returning to base at %s", vessel.vessel_id, self.base)
        await vessel.transition_to(VesselStatus.RETURNING)
        return True


# ---------------------------------------------------------------------------
# USV Agent
# ---------------------------------------------------------------------------

class USVAgent:
    """
    Digital representation of a physical USV, managing its lifecycle,
    telemetry ingestion, and command execution.
    """

    def __init__(self, spec: VesselSpec, home_base: GeoPosition):
        self.spec = spec
        self.vessel_id = spec.vessel_id
        self.home_base = home_base

        self.state = VesselState(
            vessel_id=self.vessel_id,
            status=VesselStatus.INITIALIZING,
            position=home_base,
            battery_soc_pct=100.0,
        )

        self._command_queue: asyncio.Queue[Command] = asyncio.Queue(maxsize=50)
        self._telemetry_history: List[TelemetrySnapshot] = []
        self._telemetry_max: int = 1000  # rolling window

        # Callbacks registered by higher layers
        self._telemetry_callbacks: List[Callable[[TelemetrySnapshot], None]] = []

        self._running = False
        self._start_time = time.monotonic()

        logger.info("USVAgent created: %s (%s)", self.vessel_id, spec.name)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        self._running = True
        await self.transition_to(VesselStatus.STANDBY)
        asyncio.ensure_future(self._command_loop())
        logger.info("[%s] Agent started", self.vessel_id)

    async def stop(self) -> None:
        self._running = False
        await self.transition_to(VesselStatus.OFFLINE)
        logger.info("[%s] Agent stopped", self.vessel_id)

    # ------------------------------------------------------------------
    # State machine
    # ------------------------------------------------------------------

    async def transition_to(self, new_status: VesselStatus) -> None:
        allowed = VALID_TRANSITIONS.get(self.state.status, [])
        if new_status not in allowed:
            raise StateMachineViolation(
                f"[{self.vessel_id}] Invalid transition {self.state.status} → {new_status}. "
                f"Allowed: {allowed}"
            )
        old = self.state.status
        self.state.status = new_status
        self.state.last_contact_dt = datetime.utcnow()
        logger.info("[%s] Status: %s → %s", self.vessel_id, old.value, new_status.value)

        await bus.publish(Event(
            topic=Topics.format(Topics.VESSEL_STATUS, vessel_id=self.vessel_id),
            payload={"vessel_id": self.vessel_id, "old": old.value, "new": new_status.value},
            source=self.vessel_id,
        ))

    def can_accept_mission(self) -> Tuple[bool, str]:
        if self.state.status not in (VesselStatus.STANDBY, VesselStatus.ACTIVE):
            return False, f"Status is {self.state.status.value}"
        if self.state.battery_soc_pct < 20.0:
            return False, f"Battery too low: {self.state.battery_soc_pct:.0f}%"
        if self.state.health and not self.state.health.is_mission_ready():
            return False, "Health check failed"
        return True, "OK"

    # ------------------------------------------------------------------
    # Telemetry ingestion
    # ------------------------------------------------------------------

    async def ingest_telemetry(self, snapshot: TelemetrySnapshot) -> None:
        """Called by the telemetry collector with a fresh data bundle."""
        # Update live state
        nav = snapshot.navigation
        self.state.position = nav.position
        self.state.velocity = nav.velocity
        self.state.attitude = nav.attitude
        self.state.battery_soc_pct = snapshot.power.battery_soc_pct
        self.state.last_contact_dt = snapshot.timestamp
        self.state.uptime_h = (time.monotonic() - self._start_time) / 3600.0

        # Store in rolling history
        self._telemetry_history.append(snapshot)
        if len(self._telemetry_history) > self._telemetry_max:
            self._telemetry_history.pop(0)

        # Publish to bus
        await bus.publish(Event(
            topic=Topics.format(Topics.VESSEL_TELEMETRY, vessel_id=self.vessel_id),
            payload=snapshot,
            source=self.vessel_id,
            priority=8,
        ))

        # Trigger registered callbacks
        for cb in self._telemetry_callbacks:
            try:
                cb(snapshot)
            except Exception:
                logger.exception("Telemetry callback raised")

        # Low battery guard
        if self.state.battery_soc_pct < 15.0 and self.state.status == VesselStatus.MISSION:
            logger.warning("[%s] Battery critical (%.0f%%), auto-returning", self.vessel_id, self.state.battery_soc_pct)
            await self.enqueue_command(ReturnToBaseCommand(self.home_base))

    def register_telemetry_callback(self, cb: Callable[[TelemetrySnapshot], None]) -> None:
        self._telemetry_callbacks.append(cb)

    def latest_telemetry(self) -> Optional[TelemetrySnapshot]:
        return self._telemetry_history[-1] if self._telemetry_history else None

    def telemetry_window(self, n: int = 60) -> List[TelemetrySnapshot]:
        return self._telemetry_history[-n:]

    # ------------------------------------------------------------------
    # Command queue
    # ------------------------------------------------------------------

    async def enqueue_command(self, cmd: Command, timeout_s: float = 5.0) -> bool:
        try:
            await asyncio.wait_for(self._command_queue.put(cmd), timeout=timeout_s)
            logger.debug("[%s] Queued command: %s", self.vessel_id, cmd.name)
            return True
        except asyncio.TimeoutError:
            logger.error("[%s] Command queue full, dropped: %s", self.vessel_id, cmd.name)
            return False

    async def _command_loop(self) -> None:
        while self._running:
            try:
                cmd = await asyncio.wait_for(self._command_queue.get(), timeout=1.0)
                logger.debug("[%s] Executing command: %s", self.vessel_id, cmd.name)
                success = await cmd.execute(self)
                if not success:
                    logger.warning("[%s] Command %s returned failure", self.vessel_id, cmd.name)
            except asyncio.TimeoutError:
                pass
            except Exception:
                logger.exception("[%s] Error in command loop", self.vessel_id)

    # ------------------------------------------------------------------
    # Fault reporting
    # ------------------------------------------------------------------

    async def report_fault(self, fault: FaultRecord) -> None:
        if self.state.health is None:
            from ..core.models import VesselHealth
            self.state.health = VesselHealth(
                vessel_id=self.vessel_id,
                overall_health=ComponentHealth.NOMINAL,
                overall_score=1.0,
            )
        self.state.health.active_faults.append(fault)

        await bus.publish(Event(
            topic=Topics.format(Topics.FAULT_DETECTED, vessel_id=self.vessel_id),
            payload=fault,
            source=self.vessel_id,
            priority=2 if fault.severity.value >= 4 else 5,
        ))

        if fault.severity == FaultSeverity.CRITICAL:
            await self.enqueue_command(EmergencyStopCommand())

    # ------------------------------------------------------------------
    # Observability
    # ------------------------------------------------------------------

    def summary(self) -> Dict[str, Any]:
        return {
            "vessel_id":    self.vessel_id,
            "name":         self.spec.name,
            "status":       self.state.status.value,
            "position":     repr(self.state.position),
            "battery_soc":  f"{self.state.battery_soc_pct:.1f}%",
            "mission_id":   self.state.mission_id,
            "uptime_h":     round(self.state.uptime_h, 2),
            "health":       self.state.health.overall_health.value if self.state.health else "unknown",
            "queue_depth":  self._command_queue.qsize(),
        }
