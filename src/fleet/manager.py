"""
Fleet Manager – orchestrates the entire USV cluster.

Responsibilities:
  - Vessel registry (add / remove / query vessels)
  - Fleet-wide health aggregation
  - Mission assignment and load balancing
  - Formation management
  - Global alerting and escalation
  - Periodic fleet status broadcast

Design:
  The Fleet Manager operates as an event-driven coordinator. It subscribes to
  key topics from all vessels and synthesizes a coherent, real-time FleetState.
  It never issues low-level commands to vessels directly; instead it enqueues
  high-level Commands on the relevant USVAgent.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

from ..core.events import bus, Event, Topics
from ..core.models import (
    FleetState, VesselState, VesselStatus, VesselSpec, VesselHealth,
    ComponentHealth, MissionPlan, MissionStatus, FaultRecord, FaultSeverity,
    MaintenanceTask, Alert, AlertLevel, GeoPosition,
)
from ..core.exceptions import (
    VesselNotFoundError, FleetCapacityError, VesselNotReadyError, MissionNotFoundError,
)
from .vessel import USVAgent, ReturnToBaseCommand

logger = logging.getLogger(__name__)


class FleetManager:
    """
    Central coordinator for the USV cluster.

    Lifecycle
    ---------
    manager = FleetManager(fleet_id="FLEET-ALPHA", max_vessels=20)
    await manager.start()
    manager.register_vessel(spec, home_base)
    ...
    await manager.stop()
    """

    def __init__(self, fleet_id: str, max_vessels: int = 50, home_base: Optional[GeoPosition] = None):
        self.fleet_id = fleet_id
        self.max_vessels = max_vessels
        self.default_home_base = home_base or GeoPosition(0.0, 0.0)

        self._agents: Dict[str, USVAgent] = {}
        self._missions: Dict[str, MissionPlan] = {}
        self._alerts: List[Alert] = []

        self._running = False
        self._status_interval_s = 10.0   # how often to broadcast fleet status
        self._contact_timeout_s = 30.0   # seconds before a vessel is considered lost

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        self._running = True
        self._register_subscriptions()
        asyncio.ensure_future(self._status_broadcast_loop())
        asyncio.ensure_future(self._watchdog_loop())
        logger.info("FleetManager [%s] started (capacity=%d)", self.fleet_id, self.max_vessels)

    async def stop(self) -> None:
        self._running = False
        for agent in list(self._agents.values()):
            await agent.stop()
        logger.info("FleetManager [%s] stopped", self.fleet_id)

    # ------------------------------------------------------------------
    # Vessel registry
    # ------------------------------------------------------------------

    def register_vessel(
        self,
        spec: VesselSpec,
        home_base: Optional[GeoPosition] = None,
    ) -> USVAgent:
        if len(self._agents) >= self.max_vessels:
            raise FleetCapacityError(
                f"Fleet '{self.fleet_id}' is at capacity ({self.max_vessels} vessels)"
            )
        if spec.vessel_id in self._agents:
            logger.warning("Vessel %s already registered; returning existing agent", spec.vessel_id)
            return self._agents[spec.vessel_id]

        agent = USVAgent(spec=spec, home_base=home_base or self.default_home_base)
        self._agents[spec.vessel_id] = agent

        bus.publish_sync(Event(
            topic=Topics.VESSEL_REGISTERED,
            payload={"vessel_id": spec.vessel_id, "name": spec.name, "fleet_id": self.fleet_id},
            source=self.fleet_id,
        ))
        logger.info("Registered vessel: %s (%s)", spec.vessel_id, spec.name)
        return agent

    def deregister_vessel(self, vessel_id: str) -> None:
        agent = self._require_vessel(vessel_id)
        del self._agents[vessel_id]
        logger.info("Deregistered vessel: %s", vessel_id)

    def get_vessel(self, vessel_id: str) -> USVAgent:
        return self._require_vessel(vessel_id)

    def all_vessels(self) -> List[USVAgent]:
        return list(self._agents.values())

    def operational_vessels(self) -> List[USVAgent]:
        return [
            a for a in self._agents.values()
            if a.state.status not in (
                VesselStatus.MAINTENANCE, VesselStatus.OFFLINE, VesselStatus.EMERGENCY
            )
        ]

    # ------------------------------------------------------------------
    # Mission management
    # ------------------------------------------------------------------

    async def assign_mission(self, plan: MissionPlan) -> bool:
        """
        Validate and assign a mission plan to the specified vessels.
        Returns True if all vessels accepted the mission.
        """
        if not plan.assigned_vessels:
            raise ValueError("Mission has no assigned vessels")

        problems: List[str] = []
        agents: List[USVAgent] = []
        for vid in plan.assigned_vessels:
            try:
                agent = self._require_vessel(vid)
            except VesselNotFoundError as e:
                problems.append(str(e))
                continue
            ok, reason = agent.can_accept_mission()
            if not ok:
                problems.append(f"{vid}: {reason}")
            else:
                agents.append(agent)

        if problems:
            logger.warning("Mission %s rejected: %s", plan.mission_id, "; ".join(problems))
            return False

        plan.status = MissionStatus.QUEUED
        self._missions[plan.mission_id] = plan
        for agent in agents:
            agent.state.mission_id = plan.mission_id

        await bus.publish(Event(
            topic=Topics.MISSION_CREATED,
            payload=plan,
            source=self.fleet_id,
        ))
        logger.info("Mission %s assigned to %s", plan.mission_id, plan.assigned_vessels)
        return True

    async def abort_mission(self, mission_id: str, reason: str = "") -> None:
        plan = self._missions.get(mission_id)
        if not plan:
            raise MissionNotFoundError(mission_id)

        plan.status = MissionStatus.ABORTED
        for vid in plan.assigned_vessels:
            agent = self._agents.get(vid)
            if agent:
                agent.state.mission_id = None
                await agent.enqueue_command(ReturnToBaseCommand(agent.home_base))

        await bus.publish(Event(
            topic=Topics.format(Topics.MISSION_ABORTED, mission_id=mission_id),
            payload={"mission_id": mission_id, "reason": reason},
            source=self.fleet_id,
        ))
        logger.info("Mission %s aborted: %s", mission_id, reason)

    # ------------------------------------------------------------------
    # Fleet state
    # ------------------------------------------------------------------

    def fleet_state(self) -> FleetState:
        active_faults: List[FaultRecord] = []
        pending_maintenance: List[MaintenanceTask] = []

        vessel_states: Dict[str, VesselState] = {}
        for vid, agent in self._agents.items():
            vessel_states[vid] = agent.state
            if agent.state.health:
                active_faults.extend(f for f in agent.state.health.active_faults if f.is_active)

        return FleetState(
            fleet_id=self.fleet_id,
            vessels=vessel_states,
            active_missions={
                mid: m for mid, m in self._missions.items()
                if m.status in (MissionStatus.QUEUED, MissionStatus.EXECUTING)
            },
            active_faults=active_faults,
            pending_maintenance=pending_maintenance,
            assessed_at=datetime.utcnow(),
        )

    def readiness_report(self) -> Dict:
        state = self.fleet_state()
        status_counts: Dict[str, int] = {}
        for v in state.vessels.values():
            status_counts[v.status.value] = status_counts.get(v.status.value, 0) + 1

        return {
            "fleet_id":          self.fleet_id,
            "total_vessels":     len(state.vessels),
            "operational":       state.operational_count,
            "readiness_pct":     round(state.fleet_readiness_pct, 1),
            "active_missions":   len(state.active_missions),
            "active_faults":     len(state.active_faults),
            "critical_faults":   sum(1 for f in state.active_faults if f.severity == FaultSeverity.CRITICAL),
            "status_breakdown":  status_counts,
            "assessed_at":       state.assessed_at.isoformat(),
        }

    # ------------------------------------------------------------------
    # Alerting
    # ------------------------------------------------------------------

    async def raise_alert(
        self,
        level: AlertLevel,
        title: str,
        message: str,
        vessel_id: Optional[str] = None,
        category: str = "general",
        data: Optional[dict] = None,
    ) -> Alert:
        alert = Alert(
            vessel_id=vessel_id,
            fleet_id=self.fleet_id,
            level=level,
            category=category,
            title=title,
            message=message,
            data=data or {},
        )
        self._alerts.append(alert)
        await bus.publish(Event(
            topic=Topics.FLEET_ALERT,
            payload=alert,
            source=self.fleet_id,
            priority=1 if level == AlertLevel.CRITICAL else 3,
        ))
        logger.log(
            logging.CRITICAL if level == AlertLevel.CRITICAL else
            logging.WARNING if level in (AlertLevel.ALARM, AlertLevel.WARNING) else
            logging.INFO,
            "[%s] ALERT %s: %s", self.fleet_id, level.value, title,
        )
        return alert

    # ------------------------------------------------------------------
    # Event subscriptions
    # ------------------------------------------------------------------

    def _register_subscriptions(self) -> None:
        bus.subscribe("fault.detected.*", self._on_fault_detected)
        bus.subscribe("vessel.*.status", self._on_vessel_status)
        bus.subscribe("vessel.*.lost_contact", self._on_lost_contact)
        bus.subscribe("health.updated.*", self._on_health_updated)
        logger.debug("[%s] Event subscriptions registered", self.fleet_id)

    def _on_fault_detected(self, event: Event) -> None:
        fault: FaultRecord = event.payload
        logger.info("Fleet received fault from %s: %s (%s)", fault.vessel_id, fault.fault_code, fault.severity.name)
        if fault.severity == FaultSeverity.CRITICAL:
            asyncio.ensure_future(self.raise_alert(
                level=AlertLevel.CRITICAL,
                title=f"Critical fault on {fault.vessel_id}",
                message=fault.description,
                vessel_id=fault.vessel_id,
                category="fault",
                data={"fault_id": fault.fault_id, "component": fault.component_id},
            ))

    def _on_vessel_status(self, event: Event) -> None:
        payload = event.payload
        logger.debug("Vessel status change: %s → %s", payload.get("old"), payload.get("new"))

    def _on_lost_contact(self, event: Event) -> None:
        vessel_id = event.payload.get("vessel_id", "unknown")
        logger.warning("Lost contact with vessel %s", vessel_id)
        asyncio.ensure_future(self.raise_alert(
            level=AlertLevel.ALARM,
            title=f"Lost contact: {vessel_id}",
            message=f"No telemetry received from {vessel_id} for {self._contact_timeout_s}s",
            vessel_id=vessel_id,
            category="communication",
        ))

    def _on_health_updated(self, event: Event) -> None:
        health: VesselHealth = event.payload
        if health.overall_health in (ComponentHealth.CRITICAL, ComponentHealth.FAILED):
            asyncio.ensure_future(self.raise_alert(
                level=AlertLevel.ALARM,
                title=f"Health degraded: {health.vessel_id}",
                message=f"Overall health score: {health.overall_score:.2f}",
                vessel_id=health.vessel_id,
                category="health",
            ))

    # ------------------------------------------------------------------
    # Background loops
    # ------------------------------------------------------------------

    async def _status_broadcast_loop(self) -> None:
        while self._running:
            await asyncio.sleep(self._status_interval_s)
            state = self.fleet_state()
            await bus.publish(Event(
                topic=Topics.FLEET_STATUS,
                payload=state,
                source=self.fleet_id,
                priority=9,
            ))

    async def _watchdog_loop(self) -> None:
        """Detect vessels that have gone silent."""
        while self._running:
            await asyncio.sleep(self._contact_timeout_s / 2)
            now = datetime.utcnow()
            for vid, agent in self._agents.items():
                if agent.state.status == VesselStatus.OFFLINE:
                    continue
                dt = (now - agent.state.last_contact_dt).total_seconds()
                if dt > self._contact_timeout_s:
                    await bus.publish(Event(
                        topic=Topics.format(Topics.VESSEL_LOST_CONTACT, vessel_id=vid),
                        payload={"vessel_id": vid, "last_contact_s": dt},
                        source=self.fleet_id,
                        priority=2,
                    ))

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _require_vessel(self, vessel_id: str) -> USVAgent:
        agent = self._agents.get(vessel_id)
        if not agent:
            raise VesselNotFoundError(vessel_id)
        return agent

    def select_best_vessel_for_mission(
        self,
        mission_type,
        count: int = 1,
    ) -> List[USVAgent]:
        """
        Simple heuristic: pick operationally ready vessels with the highest
        battery SoC and best health score.
        """
        candidates = self.operational_vessels()
        candidates = [a for a in candidates if a.can_accept_mission()[0]]
        candidates.sort(
            key=lambda a: (
                a.state.battery_soc_pct,
                a.state.health.overall_score if a.state.health else 0.5,
            ),
            reverse=True,
        )
        return candidates[:count]
