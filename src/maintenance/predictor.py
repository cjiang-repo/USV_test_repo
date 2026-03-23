"""
Predictive Maintenance Engine.

Paradigm: "Fix it before it breaks, not after."

Approach:
  - Remaining Useful Life (RUL) estimation via degradation modelling
  - Exponential Weighted Moving Average (EWMA) health trend extrapolation
  - Prognostic thresholds: generate a maintenance task when predicted RUL
    drops below a configurable horizon (default 72 h)
  - Maintenance scheduling optimisation: cluster tasks by vessel availability
    and port proximity to minimise downtime

Key design decision:
  This module is deliberately lightweight (no heavy ML frameworks required).
  Production deployment can swap the `_estimate_rul` implementation for an
  LSTM or Transformer model trained on historical failure data.
"""

from __future__ import annotations

import logging
import math
import statistics
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Deque, Dict, List, Optional, Tuple

from ..core.events import bus, Event, Topics
from ..core.models import (
    ComponentStatus, VesselHealth, ComponentHealth,
    MaintenanceTask, MaintenanceType, FaultRecord, FaultSeverity,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# RUL Degradation Model
# ---------------------------------------------------------------------------

@dataclass
class DegradationProfile:
    """Tracks the health trajectory of one component on one vessel."""
    vessel_id: str
    component_id: str
    _scores: Deque[Tuple[datetime, float]] = None  # type: ignore[assignment]
    _ewma: float = 1.0
    alpha: float = 0.1   # EWMA smoothing factor

    def __post_init__(self) -> None:
        if self._scores is None:
            self._scores = deque(maxlen=500)

    def update(self, score: float) -> None:
        self._scores.append((datetime.utcnow(), score))
        self._ewma = self.alpha * score + (1 - self.alpha) * self._ewma

    @property
    def smoothed_score(self) -> float:
        return self._ewma

    def degradation_rate(self) -> float:
        """
        Estimate how fast the health score is declining per hour.
        Uses linear regression on the EWMA smoothed scores.
        Returns a negative value (degradation) or 0 if stable.
        """
        if len(self._scores) < 5:
            return 0.0
        window = list(self._scores)[-50:]
        t0 = window[0][0]
        xs = [(t - t0).total_seconds() / 3600.0 for t, _ in window]
        ys = [s for _, s in window]
        n = len(xs)
        x_mean = statistics.mean(xs)
        y_mean = statistics.mean(ys)
        num = sum((x - x_mean) * (y - y_mean) for x, y in zip(xs, ys))
        den = sum((x - x_mean) ** 2 for x in xs) or 1e-9
        return num / den   # slope: score / hour (negative = declining)

    def estimate_rul(self, failure_threshold: float = 0.20) -> Optional[float]:
        """
        Estimate Remaining Useful Life in hours.
        Returns None if the degradation rate is positive (improving) or flat.
        """
        rate = self.degradation_rate()
        if rate >= 0:
            return None  # not degrading
        remaining = self._ewma - failure_threshold
        if remaining <= 0:
            return 0.0
        return remaining / abs(rate)


# ---------------------------------------------------------------------------
# Maintenance Task Generator
# ---------------------------------------------------------------------------

@dataclass
class MaintenanceTrigger:
    component_id: str
    rul_horizon_h: float = 72.0   # generate task when predicted RUL < this
    maintenance_type: MaintenanceType = MaintenanceType.PREDICTIVE
    priority: int = 2
    estimated_duration_h: float = 4.0
    required_parts: List[str] = None  # type: ignore[assignment]
    required_skills: List[str] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.required_parts is None:
            self.required_parts = []
        if self.required_skills is None:
            self.required_skills = []


DEFAULT_TRIGGERS: List[MaintenanceTrigger] = [
    MaintenanceTrigger("propulsion_port",  rul_horizon_h=72,  priority=2, estimated_duration_h=6, required_parts=["impeller", "seal_kit"], required_skills=["marine_mechanic"]),
    MaintenanceTrigger("propulsion_stbd",  rul_horizon_h=72,  priority=2, estimated_duration_h=6, required_parts=["impeller", "seal_kit"], required_skills=["marine_mechanic"]),
    MaintenanceTrigger("power_system",     rul_horizon_h=48,  priority=1, estimated_duration_h=3, required_parts=["battery_cell"], required_skills=["electrical_engineer"]),
    MaintenanceTrigger("navigation",       rul_horizon_h=168, priority=3, estimated_duration_h=2, required_parts=["gps_antenna"], required_skills=["navigation_tech"]),
    MaintenanceTrigger("hull_structure",   rul_horizon_h=336, priority=4, estimated_duration_h=8, required_parts=["epoxy", "paint"], required_skills=["hull_inspector"]),
    MaintenanceTrigger("communication",    rul_horizon_h=168, priority=3, estimated_duration_h=2, required_parts=["antenna"], required_skills=["rf_engineer"]),
]


# ---------------------------------------------------------------------------
# Predictive Maintenance Engine
# ---------------------------------------------------------------------------

class PredictiveMaintenanceEngine:
    """
    Listens to health updates, models degradation trajectories, and
    generates proactive maintenance tasks.
    """

    def __init__(
        self,
        triggers: Optional[List[MaintenanceTrigger]] = None,
        check_interval_s: float = 300.0,  # 5 minutes
    ):
        self._triggers = {t.component_id: t for t in (triggers or DEFAULT_TRIGGERS)}
        self._profiles: Dict[Tuple[str, str], DegradationProfile] = {}
        self._pending_tasks: List[MaintenanceTask] = []
        self._generated_task_keys: set = set()  # prevent duplicate tasks
        self._check_interval = check_interval_s

    # ------------------------------------------------------------------
    # Subscription
    # ------------------------------------------------------------------

    def register_subscriptions(self) -> None:
        bus.subscribe_async("health.updated.*", self._on_health_update)
        bus.subscribe_async("fault.detected.*", self._on_fault_detected)
        logger.info("PredictiveMaintenanceEngine subscribed to health events")

    # ------------------------------------------------------------------
    # Health update handler
    # ------------------------------------------------------------------

    async def _on_health_update(self, event: Event) -> None:
        health: VesselHealth = event.payload
        vid = health.vessel_id

        generated: List[MaintenanceTask] = []

        for comp_id, comp_status in health.components.items():
            profile = self._get_profile(vid, comp_id)
            profile.update(comp_status.health_score)

            trigger = self._triggers.get(comp_id)
            if trigger is None:
                continue

            rul = profile.estimate_rul()

            # Also use RUL from health model if available
            model_rul = comp_status.predicted_rul_hours
            if model_rul is not None and rul is not None:
                rul = min(rul, model_rul)
            elif model_rul is not None:
                rul = model_rul

            if rul is not None and rul < trigger.rul_horizon_h:
                task = self._generate_task(vid, comp_id, comp_status, rul, trigger, MaintenanceType.PREDICTIVE)
                if task:
                    generated.append(task)

            # Immediate corrective maintenance for critical/failed components
            if comp_status.health in (ComponentHealth.CRITICAL, ComponentHealth.FAILED):
                task = self._generate_task(vid, comp_id, comp_status, 0.0, trigger, MaintenanceType.CORRECTIVE)
                if task:
                    generated.append(task)

        for task in generated:
            self._pending_tasks.append(task)
            await bus.publish(Event(
                topic=Topics.format(Topics.MAINTENANCE_NEEDED, vessel_id=vid),
                payload=task,
                source="predictive_maintenance",
                priority=task.priority,
            ))
            logger.info(
                "[%s] Maintenance task generated: %s / %s (RUL estimate used in scheduling)",
                vid, task.component_id, task.maintenance_type.value,
            )

    # ------------------------------------------------------------------
    # Fault-triggered maintenance
    # ------------------------------------------------------------------

    async def _on_fault_detected(self, event: Event) -> None:
        fault: FaultRecord = event.payload
        if fault.severity in (FaultSeverity.HIGH, FaultSeverity.CRITICAL):
            trigger = self._triggers.get(fault.component_id, MaintenanceTrigger(fault.component_id))
            task = MaintenanceTask(
                vessel_id=fault.vessel_id,
                component_id=fault.component_id,
                maintenance_type=MaintenanceType.CORRECTIVE if fault.severity == FaultSeverity.HIGH else MaintenanceType.EMERGENCY,
                priority=1 if fault.severity == FaultSeverity.CRITICAL else 2,
                title=f"Fault-triggered maintenance: {fault.fault_code}",
                description=fault.description,
                estimated_duration_h=trigger.estimated_duration_h,
                required_parts=trigger.required_parts,
                required_skills=trigger.required_skills,
                trigger_fault_id=fault.fault_id,
            )
            self._pending_tasks.append(task)
            await bus.publish(Event(
                topic=Topics.format(Topics.MAINTENANCE_NEEDED, vessel_id=fault.vessel_id),
                payload=task,
                source="predictive_maintenance",
                priority=1,
            ))

    # ------------------------------------------------------------------
    # Task generation
    # ------------------------------------------------------------------

    def _generate_task(
        self,
        vessel_id: str,
        comp_id: str,
        comp_status: ComponentStatus,
        rul: float,
        trigger: MaintenanceTrigger,
        mtype: MaintenanceType,
    ) -> Optional[MaintenanceTask]:
        key = (vessel_id, comp_id, mtype)
        if key in self._generated_task_keys:
            return None
        self._generated_task_keys.add(key)

        scheduled_at = datetime.utcnow() + timedelta(hours=max(1.0, rul * 0.5))

        return MaintenanceTask(
            vessel_id=vessel_id,
            component_id=comp_id,
            maintenance_type=mtype,
            priority=trigger.priority,
            title=f"{mtype.value.title()} maintenance: {comp_status.component_name}",
            description=(
                f"Component health score: {comp_status.health_score:.2f}. "
                f"Estimated RUL: {rul:.0f}h. "
                f"Trigger horizon: {trigger.rul_horizon_h}h."
            ),
            estimated_duration_h=trigger.estimated_duration_h,
            required_parts=list(trigger.required_parts),
            required_skills=list(trigger.required_skills),
            scheduled_at=scheduled_at,
        )

    # ------------------------------------------------------------------
    # Query
    # ------------------------------------------------------------------

    def pending_tasks(
        self,
        vessel_id: Optional[str] = None,
        priority_max: int = 5,
    ) -> List[MaintenanceTask]:
        tasks = [t for t in self._pending_tasks if t.status == "pending"]
        if vessel_id:
            tasks = [t for t in tasks if t.vessel_id == vessel_id]
        tasks = [t for t in tasks if t.priority <= priority_max]
        return sorted(tasks, key=lambda t: t.priority)

    def rul_report(self) -> List[Dict]:
        report = []
        for (vid, comp_id), profile in self._profiles.items():
            rul = profile.estimate_rul()
            report.append({
                "vessel_id":    vid,
                "component_id": comp_id,
                "health_score": round(profile.smoothed_score, 3),
                "degradation_rate_per_hour": round(profile.degradation_rate(), 5),
                "estimated_rul_hours": round(rul, 1) if rul is not None else "stable",
            })
        return sorted(report, key=lambda r: r.get("estimated_rul_hours") or 99999)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _get_profile(self, vessel_id: str, component_id: str) -> DegradationProfile:
        key = (vessel_id, component_id)
        if key not in self._profiles:
            self._profiles[key] = DegradationProfile(vessel_id=vessel_id, component_id=component_id)
        return self._profiles[key]
