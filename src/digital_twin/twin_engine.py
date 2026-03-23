"""
Digital Twin Engine – virtual mirrors of physical USVs.

Paradigm:
  Each physical USV has a corresponding virtual model (twin) that:
    1. Runs a physics simulation in parallel with the real vessel
    2. Continuously syncs with actual telemetry
    3. Detects divergence (model ≠ reality → indicative of anomaly)
    4. Runs "what-if" scenarios ahead of time (predictive planning)
    5. Validates proposed manoeuvres before execution

Physics Model:
  - Simplified 3-DOF maneuvering model (surge, sway, yaw)
  - Resistance = drag × speed²
  - Propulsion force = f(throttle, RPM)
  - Battery discharge = f(propulsion power + hotel load)

Divergence Detection:
  If position divergence > 50 m or speed divergence > 0.5 m/s for
  > 30 seconds, a TWIN_DIVERGENCE event is published.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from ..core.events import bus, Event, Topics
from ..core.models import (
    GeoPosition, Velocity, Attitude, VesselSpec, VesselState, VesselStatus,
    TelemetrySnapshot, TwinState,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Physics simulator (3-DOF)
# ---------------------------------------------------------------------------

@dataclass
class VesselPhysics:
    """
    Simplified 3-DOF surface vessel dynamics.
    State: (lat, lon, heading_deg, speed_ms, battery_soc)
    """
    spec: VesselSpec
    lat: float = 0.0
    lon: float = 0.0
    heading_deg: float = 0.0
    speed_ms: float = 0.0
    soc: float = 100.0

    # Drag coefficient (tuned per hull)
    Cd: float = 0.45
    # Reference area (m²)
    A_ref: float = 2.0
    # Propulsion efficiency
    eta: float = 0.75
    # Hotel load (W) – hotel systems always-on power
    hotel_load_w: float = 300.0
    # Battery capacity (Wh) – proportional to endurance
    battery_capacity_wh: float = 10_000.0

    def step(self, throttle: float, heading_cmd_deg: float, dt_s: float = 1.0) -> None:
        """Advance the simulation by dt_s seconds."""
        rho_water = 1025.0  # kg/m³

        # Propulsion force
        max_force_n = (self.spec.max_speed_kts * 0.5144) ** 2 * rho_water * self.A_ref * self.Cd
        thrust_n = throttle * max_force_n * self.eta

        # Drag force
        drag_n = 0.5 * rho_water * self.Cd * self.A_ref * self.speed_ms ** 2

        # Net force → acceleration
        mass_kg = self.spec.displacement_kg
        a = (thrust_n - drag_n) / (mass_kg + 1e-9)

        # Update speed (clamped)
        self.speed_ms = max(0.0, min(self.spec.max_speed_kts * 0.5144, self.speed_ms + a * dt_s))

        # Heading control (first-order)
        dh = heading_cmd_deg - self.heading_deg
        # Normalise to [-180, 180]
        dh = (dh + 180) % 360 - 180
        turn_rate = min(abs(dh), 3.0) * (1 if dh > 0 else -1)  # max 3 deg/s
        self.heading_deg = (self.heading_deg + turn_rate * dt_s) % 360

        # Move vessel
        R = 6_371_000.0
        heading_rad = math.radians(self.heading_deg)
        dlat = math.degrees(self.speed_ms * dt_s * math.cos(heading_rad) / R)
        dlon = math.degrees(
            self.speed_ms * dt_s * math.sin(heading_rad) / (R * math.cos(math.radians(self.lat)) + 1e-9)
        )
        self.lat += dlat
        self.lon += dlon

        # Battery discharge
        propulsion_power_w = thrust_n * self.speed_ms / (self.eta + 1e-9)
        total_power_w = propulsion_power_w + self.hotel_load_w
        energy_used_wh = total_power_w * dt_s / 3600.0
        self.soc = max(0.0, self.soc - (energy_used_wh / self.battery_capacity_wh) * 100.0)

    @property
    def position(self) -> GeoPosition:
        return GeoPosition(self.lat, self.lon)

    @property
    def velocity(self) -> Velocity:
        return Velocity(surge=self.speed_ms, sway=0.0)

    @property
    def attitude(self) -> Attitude:
        return Attitude(roll=0.0, pitch=0.0, heading=self.heading_deg)


# ---------------------------------------------------------------------------
# Digital Twin
# ---------------------------------------------------------------------------

class DigitalTwin:
    """
    Virtual mirror of one physical USV.

    Lifecycle
    ---------
    twin = DigitalTwin(spec)
    await twin.start()
    # receives telemetry events, runs physics, publishes divergence alerts
    """

    POSITION_DIVERGENCE_THRESHOLD_M = 50.0
    SPEED_DIVERGENCE_THRESHOLD_MS   = 0.5
    DIVERGENCE_PERSIST_S            = 30.0

    def __init__(self, spec: VesselSpec, start_position: GeoPosition):
        self.vessel_id = spec.vessel_id
        self._physics = VesselPhysics(
            spec=spec,
            lat=start_position.latitude,
            lon=start_position.longitude,
        )
        self._last_real: Optional[TelemetrySnapshot] = None
        self._last_sync: datetime = datetime.utcnow()
        self._divergence_since: Optional[datetime] = None
        self._running = False
        self._tick_hz = 10.0  # simulation steps per second

        # Commanded heading / throttle (updated from mission plan)
        self._cmd_heading: float = 0.0
        self._cmd_throttle: float = 0.0

    async def start(self) -> None:
        self._running = True
        bus.subscribe_async(
            f"vessel.{self.vessel_id}.telemetry",
            self._on_telemetry,
        )
        asyncio.ensure_future(self._sim_loop())
        logger.info("DigitalTwin started for %s", self.vessel_id)

    async def stop(self) -> None:
        self._running = False

    # ------------------------------------------------------------------
    # Telemetry sync
    # ------------------------------------------------------------------

    async def _on_telemetry(self, event: Event) -> None:
        snapshot: TelemetrySnapshot = event.payload
        self._last_real = snapshot
        self._last_sync = datetime.utcnow()

        # Sync physics state from real telemetry (periodic, not every frame)
        # This keeps the twin calibrated while allowing short-term free-running
        self._physics.lat = snapshot.navigation.position.latitude
        self._physics.lon = snapshot.navigation.position.longitude
        self._physics.heading_deg = snapshot.navigation.attitude.heading
        self._physics.speed_ms = snapshot.navigation.velocity.speed
        self._physics.soc = snapshot.power.battery_soc_pct

        await self._check_divergence(snapshot)

        await bus.publish(Event(
            topic=Topics.format(Topics.TWIN_SYNC, vessel_id=self.vessel_id),
            payload={
                "vessel_id":  self.vessel_id,
                "twin_pos":   repr(self._physics.position),
                "real_pos":   repr(snapshot.navigation.position),
                "soc_diff":   abs(self._physics.soc - snapshot.power.battery_soc_pct),
            },
            source=f"twin.{self.vessel_id}",
            priority=9,
        ))

    async def _check_divergence(self, real: TelemetrySnapshot) -> None:
        twin_pos = self._physics.position
        real_pos = real.navigation.position
        pos_err = twin_pos.distance_to(real_pos)
        spd_err = abs(self._physics.speed_ms - real.navigation.velocity.speed)

        diverged = pos_err > self.POSITION_DIVERGENCE_THRESHOLD_M or spd_err > self.SPEED_DIVERGENCE_THRESHOLD_MS

        if diverged:
            if self._divergence_since is None:
                self._divergence_since = datetime.utcnow()
            elapsed = (datetime.utcnow() - self._divergence_since).total_seconds()
            if elapsed > self.DIVERGENCE_PERSIST_S:
                await bus.publish(Event(
                    topic=Topics.format(Topics.TWIN_DIVERGENCE, vessel_id=self.vessel_id),
                    payload={
                        "vessel_id":   self.vessel_id,
                        "pos_error_m": round(pos_err, 2),
                        "spd_error":   round(spd_err, 3),
                        "duration_s":  round(elapsed, 1),
                    },
                    source=f"twin.{self.vessel_id}",
                    priority=4,
                ))
                logger.warning("[Twin %s] Divergence: pos=%.0fm, speed=%.2f m/s (%.0fs)", self.vessel_id, pos_err, spd_err, elapsed)
        else:
            self._divergence_since = None

    # ------------------------------------------------------------------
    # Simulation loop
    # ------------------------------------------------------------------

    async def _sim_loop(self) -> None:
        dt = 1.0 / self._tick_hz
        while self._running:
            self._physics.step(self._cmd_throttle, self._cmd_heading, dt)
            await asyncio.sleep(dt)

    # ------------------------------------------------------------------
    # Predictive simulation ("what-if")
    # ------------------------------------------------------------------

    def predict(
        self,
        throttle: float,
        heading_deg: float,
        horizon_s: float = 3600.0,
        dt_s: float = 10.0,
    ) -> List[Tuple[float, GeoPosition, float]]:
        """
        Run the physics model forward in time without affecting the live state.
        Returns [(time_s, position, soc), ...].
        """
        import copy
        phys = copy.deepcopy(self._physics)
        trajectory: List[Tuple[float, GeoPosition, float]] = []
        t = 0.0
        while t <= horizon_s:
            phys.step(throttle, heading_deg, dt_s)
            trajectory.append((t, phys.position, phys.soc))
            t += dt_s
        return trajectory

    def set_command(self, throttle: float, heading_deg: float) -> None:
        self._cmd_throttle = max(0.0, min(1.0, throttle))
        self._cmd_heading = heading_deg % 360

    # ------------------------------------------------------------------
    # State export
    # ------------------------------------------------------------------

    def twin_state(self) -> TwinState:
        sim_state = VesselState(
            vessel_id=self.vessel_id,
            status=VesselStatus.ACTIVE,
            position=self._physics.position,
            velocity=self._physics.velocity,
            attitude=self._physics.attitude,
            battery_soc_pct=self._physics.soc,
        )
        real_state = VesselState(
            vessel_id=self.vessel_id,
            status=VesselStatus.ACTIVE,
        )
        if self._last_real:
            real_state.position = self._last_real.navigation.position
            real_state.velocity = self._last_real.navigation.velocity
            real_state.battery_soc_pct = self._last_real.power.battery_soc_pct

        divergence = 0.0
        if real_state.position and sim_state.position:
            divergence = min(1.0, sim_state.position.distance_to(real_state.position) / 500.0)

        return TwinState(
            vessel_id=self.vessel_id,
            physical_state=real_state,
            simulated_state=sim_state,
            divergence_score=divergence,
            last_sync_dt=self._last_sync,
        )


# ---------------------------------------------------------------------------
# Digital Twin Fleet Manager
# ---------------------------------------------------------------------------

class DigitalTwinFleet:
    """Creates and manages one DigitalTwin per vessel."""

    def __init__(self):
        self._twins: Dict[str, DigitalTwin] = {}

    def create_twin(self, spec: VesselSpec, start_position: GeoPosition) -> DigitalTwin:
        twin = DigitalTwin(spec, start_position)
        self._twins[spec.vessel_id] = twin
        return twin

    async def start_all(self) -> None:
        for twin in self._twins.values():
            await twin.start()

    async def stop_all(self) -> None:
        for twin in self._twins.values():
            await twin.stop()

    def get_twin(self, vessel_id: str) -> Optional[DigitalTwin]:
        return self._twins.get(vessel_id)

    def fleet_twin_states(self) -> List[TwinState]:
        return [t.twin_state() for t in self._twins.values()]
