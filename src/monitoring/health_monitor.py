"""
Health Monitor – continuously assesses the physical health of each USV.

Architecture:
  - Subscribes to telemetry events from all vessels.
  - Applies rule-based and statistical health scoring per component.
  - Produces a VesselHealth record every assessment cycle.
  - Publishes HEALTH_UPDATED events for downstream consumers (maintenance, fleet manager).

Health Scoring Model:
  Each component is scored 0.0–1.0 using a combination of:
    1. Operating parameter deviation (z-score from baseline)
    2. Operating hours vs. designed lifecycle
    3. Fault code accumulation decay
    4. Trend analysis (slope of parameter over last N readings)

Overall vessel health = weighted average of component scores.
"""

from __future__ import annotations

import logging
import math
import statistics
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Deque, Dict, List, Optional, Tuple

from ..core.events import bus, Event, Topics
from ..core.models import (
    ComponentHealth, ComponentStatus, VesselHealth,
    TelemetrySnapshot, FaultRecord, FaultSeverity,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Component definitions
# ---------------------------------------------------------------------------

@dataclass
class ComponentDef:
    component_id: str
    name: str
    weight: float               # contribution to overall health score
    design_life_hours: float    # expected hours before replacement
    parameters: List[str]       # telemetry field names to track


STANDARD_COMPONENTS: List[ComponentDef] = [
    ComponentDef("propulsion_port",   "Port Propulsion",       weight=0.25, design_life_hours=5000,  parameters=["port_motor_temp_c", "port_rpm", "port_current_a"]),
    ComponentDef("propulsion_stbd",   "Starboard Propulsion",  weight=0.25, design_life_hours=5000,  parameters=["starboard_motor_temp_c", "starboard_rpm", "starboard_current_a"]),
    ComponentDef("power_system",      "Power System",          weight=0.20, design_life_hours=3000,  parameters=["battery_soc_pct", "battery_voltage_v", "battery_temp_c"]),
    ComponentDef("navigation",        "Navigation Suite",      weight=0.15, design_life_hours=8000,  parameters=["gps_hdop", "gps_satellites"]),
    ComponentDef("hull_structure",    "Hull & Structure",      weight=0.10, design_life_hours=15000, parameters=["roll_deg", "pitch_deg"]),
    ComponentDef("communication",     "Communication Systems", weight=0.05, design_life_hours=10000, parameters=[]),
]

# Normal (baseline) ranges for each parameter – used for deviation scoring
PARAMETER_BASELINES: Dict[str, Tuple[float, float]] = {
    # (mean, std_dev)
    "port_motor_temp_c":      (40.0, 10.0),
    "starboard_motor_temp_c": (40.0, 10.0),
    "port_rpm":               (1200.0, 100.0),
    "starboard_rpm":          (1200.0, 100.0),
    "port_current_a":         (15.0, 3.0),
    "starboard_current_a":    (15.0, 3.0),
    "battery_soc_pct":        (70.0, 20.0),
    "battery_voltage_v":      (48.0, 4.0),
    "battery_temp_c":         (28.0, 5.0),
    "gps_hdop":               (1.5, 0.5),
    "gps_satellites":         (9.0, 1.5),
    "roll_deg":               (0.0, 5.0),
    "pitch_deg":              (0.0, 3.0),
}


def extract_parameter(snapshot: TelemetrySnapshot, param: str) -> Optional[float]:
    """Extract a named parameter from a TelemetrySnapshot."""
    mapping: Dict[str, Callable] = {
        "port_motor_temp_c":      lambda s: s.propulsion.port_motor_temp_c,
        "starboard_motor_temp_c": lambda s: s.propulsion.starboard_motor_temp_c,
        "port_rpm":               lambda s: s.propulsion.port_rpm,
        "starboard_rpm":          lambda s: s.propulsion.starboard_rpm,
        "port_current_a":         lambda s: s.propulsion.port_current_a,
        "starboard_current_a":    lambda s: s.propulsion.starboard_current_a,
        "battery_soc_pct":        lambda s: s.power.battery_soc_pct,
        "battery_voltage_v":      lambda s: s.power.battery_voltage_v,
        "battery_temp_c":         lambda s: s.power.battery_temp_c,
        "gps_hdop":               lambda s: s.navigation.gps_hdop,
        "gps_satellites":         lambda s: float(s.navigation.gps_satellites),
        "roll_deg":               lambda s: abs(s.navigation.attitude.roll),
        "pitch_deg":              lambda s: abs(s.navigation.attitude.pitch),
    }
    extractor = mapping.get(param)
    if extractor is None:
        return None
    try:
        return extractor(snapshot)
    except AttributeError:
        return None


from typing import Callable


# ---------------------------------------------------------------------------
# Per-component health tracker
# ---------------------------------------------------------------------------

class ComponentTracker:
    """Maintains a rolling window of parameter readings for one component."""

    def __init__(self, defn: ComponentDef, window: int = 100):
        self.defn = defn
        self._history: Dict[str, Deque[float]] = {
            p: deque(maxlen=window) for p in defn.parameters
        }
        self._operating_hours: float = 0.0
        self._last_maintenance_dt: Optional[datetime] = None
        self._fault_codes: List[str] = []
        self._fault_penalty: float = 0.0   # decays over time

    def update(self, snapshot: TelemetrySnapshot, dt_h: float = 1 / 3600) -> None:
        for param in self.defn.parameters:
            val = extract_parameter(snapshot, param)
            if val is not None:
                self._history[param].append(val)
        self._operating_hours += dt_h
        # Decay fault penalty
        self._fault_penalty = max(0.0, self._fault_penalty - 0.001 * dt_h)

    def add_fault(self, code: str, severity: FaultSeverity) -> None:
        self._fault_codes.append(code)
        penalty_map = {
            FaultSeverity.INFO:     0.01,
            FaultSeverity.LOW:      0.05,
            FaultSeverity.MEDIUM:   0.15,
            FaultSeverity.HIGH:     0.30,
            FaultSeverity.CRITICAL: 0.60,
        }
        self._fault_penalty = min(1.0, self._fault_penalty + penalty_map.get(severity, 0.1))

    def score(self) -> float:
        """Compute health score in [0, 1]."""
        param_scores: List[float] = []
        for param, hist in self._history.items():
            if not hist:
                continue
            baseline = PARAMETER_BASELINES.get(param)
            if baseline is None:
                continue
            mean_ref, std_ref = baseline
            recent = list(hist)[-20:]   # last 20 readings
            avg = statistics.mean(recent) if recent else mean_ref
            z = abs(avg - mean_ref) / (std_ref + 1e-9)
            # Map z-score to 0-1 score (z=0 → 1.0, z=3 → 0.0)
            param_scores.append(max(0.0, 1.0 - z / 3.0))

        # Trend penalty: if recent slope is strongly positive for temperature params
        trend_penalty = self._compute_trend_penalty()

        # Life depletion
        life_ratio = min(1.0, self._operating_hours / (self.defn.design_life_hours + 1e-9))
        life_score = 1.0 - life_ratio * 0.5  # up to 50% degradation from age

        base = statistics.mean(param_scores) if param_scores else life_score
        score = base * life_score * (1.0 - self._fault_penalty) - trend_penalty
        return max(0.0, min(1.0, score))

    def _compute_trend_penalty(self) -> float:
        penalty = 0.0
        for param, hist in self._history.items():
            if len(hist) < 5 or "temp" not in param:
                continue
            data = list(hist)[-20:]
            if len(data) < 2:
                continue
            # Linear regression slope
            n = len(data)
            xs = list(range(n))
            x_mean = (n - 1) / 2.0
            y_mean = statistics.mean(data)
            num = sum((x - x_mean) * (y - y_mean) for x, y in zip(xs, data))
            den = sum((x - x_mean) ** 2 for x in xs) or 1.0
            slope = num / den
            if slope > 0.5:  # rising fast → penalty
                penalty += min(0.2, slope / 10.0)
        return penalty

    def health_level(self, score: float) -> ComponentHealth:
        if score >= 0.85:
            return ComponentHealth.NOMINAL
        elif score >= 0.70:
            return ComponentHealth.DEGRADED
        elif score >= 0.50:
            return ComponentHealth.WARNING
        elif score >= 0.20:
            return ComponentHealth.CRITICAL
        else:
            return ComponentHealth.FAILED

    def to_status(self) -> ComponentStatus:
        s = self.score()
        return ComponentStatus(
            component_id=self.defn.component_id,
            component_name=self.defn.name,
            health=self.health_level(s),
            health_score=s,
            operating_hours=self._operating_hours,
            last_maintenance_dt=self._last_maintenance_dt,
            predicted_rul_hours=self._predict_rul(s),
            fault_codes=self._fault_codes[-10:],
            updated_at=datetime.utcnow(),
        )

    def _predict_rul(self, score: float) -> float:
        """Simple linear extrapolation of remaining useful life in hours."""
        remaining_life = self.defn.design_life_hours - self._operating_hours
        return max(0.0, remaining_life * score)


# ---------------------------------------------------------------------------
# Health Monitor
# ---------------------------------------------------------------------------

class HealthMonitor:
    """
    Subscribes to vessel telemetry and continuously computes health scores.
    """

    def __init__(
        self,
        components: Optional[List[ComponentDef]] = None,
        assessment_interval_s: float = 60.0,
    ):
        self._component_defs = components or STANDARD_COMPONENTS
        self._trackers: Dict[str, Dict[str, ComponentTracker]] = {}  # vessel_id → {comp_id → tracker}
        self._vessel_health: Dict[str, VesselHealth] = {}
        self._assessment_interval = assessment_interval_s
        self._last_telemetry_time: Dict[str, datetime] = {}

    def _get_trackers(self, vessel_id: str) -> Dict[str, ComponentTracker]:
        if vessel_id not in self._trackers:
            self._trackers[vessel_id] = {
                c.component_id: ComponentTracker(c) for c in self._component_defs
            }
        return self._trackers[vessel_id]

    # ------------------------------------------------------------------
    # Telemetry ingestion
    # ------------------------------------------------------------------

    async def on_telemetry(self, event: Event) -> None:
        """Called by the event bus when new telemetry arrives."""
        snapshot: TelemetrySnapshot = event.payload
        vid = snapshot.vessel_id

        # Compute dt since last update
        last = self._last_telemetry_time.get(vid)
        now = datetime.utcnow()
        dt_h = ((now - last).total_seconds() / 3600.0) if last else 1 / 3600.0
        self._last_telemetry_time[vid] = now

        for tracker in self._get_trackers(vid).values():
            tracker.update(snapshot, dt_h)

        # Assess periodically (not every single frame to save CPU)
        if last is None or (now - last).total_seconds() >= self._assessment_interval:
            await self._assess(vid)

    async def _assess(self, vessel_id: str) -> None:
        trackers = self._get_trackers(vessel_id)
        component_statuses: Dict[str, ComponentStatus] = {}
        total_weight = 0.0
        weighted_score = 0.0

        for comp_id, tracker in trackers.items():
            status = tracker.to_status()
            component_statuses[comp_id] = status
            weight = tracker.defn.weight
            total_weight += weight
            weighted_score += status.health_score * weight

        overall_score = weighted_score / (total_weight or 1.0)
        overall_health = self._score_to_health(overall_score)

        health = VesselHealth(
            vessel_id=vessel_id,
            overall_health=overall_health,
            overall_score=overall_score,
            components=component_statuses,
            active_faults=self._vessel_health.get(vessel_id, VesselHealth(
                vessel_id=vessel_id, overall_health=ComponentHealth.NOMINAL, overall_score=1.0
            )).active_faults,
            assessed_at=datetime.utcnow(),
        )
        self._vessel_health[vessel_id] = health

        await bus.publish(Event(
            topic=Topics.format(Topics.HEALTH_UPDATED, vessel_id=vessel_id),
            payload=health,
            source="health_monitor",
            priority=7,
        ))

        # Check for critically degraded components
        for comp_id, status in component_statuses.items():
            if status.health in (ComponentHealth.CRITICAL, ComponentHealth.FAILED):
                await bus.publish(Event(
                    topic=Topics.format(Topics.COMPONENT_DEGRADED, vessel_id=vessel_id),
                    payload={"vessel_id": vessel_id, "component_id": comp_id, "score": status.health_score},
                    source="health_monitor",
                    priority=3,
                ))

    def _score_to_health(self, score: float) -> ComponentHealth:
        if score >= 0.85:   return ComponentHealth.NOMINAL
        elif score >= 0.70: return ComponentHealth.DEGRADED
        elif score >= 0.50: return ComponentHealth.WARNING
        elif score >= 0.20: return ComponentHealth.CRITICAL
        else:               return ComponentHealth.FAILED

    # ------------------------------------------------------------------
    # Query interface
    # ------------------------------------------------------------------

    def get_health(self, vessel_id: str) -> Optional[VesselHealth]:
        return self._vessel_health.get(vessel_id)

    def fleet_health_summary(self) -> List[Dict]:
        summary = []
        for vid, health in self._vessel_health.items():
            summary.append({
                "vessel_id":      vid,
                "overall_health": health.overall_health.value,
                "overall_score":  round(health.overall_score, 3),
                "mission_ready":  health.is_mission_ready(),
                "assessed_at":    health.assessed_at.isoformat(),
                "components": {
                    cid: {"health": cs.health.value, "score": round(cs.health_score, 3), "rul_h": round(cs.predicted_rul_hours or 0, 1)}
                    for cid, cs in health.components.items()
                },
            })
        return summary

    def register_subscriptions(self) -> None:
        bus.subscribe_async("vessel.*.telemetry", self.on_telemetry)
        logger.info("HealthMonitor subscribed to telemetry events")
