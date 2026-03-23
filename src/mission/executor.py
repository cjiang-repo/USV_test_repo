"""
Mission Executor – tracks and manages the runtime execution of mission plans.

Responsibilities:
  - Activate queued missions when vessels are ready
  - Track waypoint progression
  - Handle diversions (weather, faults) mid-mission
  - Detect mission completion / failure
  - Publish progress events
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Dict, List, Optional

from ..core.events import bus, Event, Topics
from ..core.models import (
    MissionPlan, MissionStatus, MissionProgress, VesselStatus,
    GeoPosition, Waypoint,
)
from ..core.exceptions import MissionNotFoundError

logger = logging.getLogger(__name__)


class MissionExecutor:
    """
    Drives active missions forward by monitoring vessel positions
    and advancing waypoint indices.
    """

    def __init__(self, tick_interval_s: float = 5.0):
        self._active: Dict[str, MissionPlan] = {}
        self._progress: Dict[str, Dict[str, MissionProgress]] = {}  # mission_id → {vessel_id → progress}
        self._tick_interval = tick_interval_s
        self._running = False

    async def start(self) -> None:
        self._running = True
        bus.subscribe_async(Topics.MISSION_CREATED, self._on_mission_created)
        bus.subscribe_async("vessel.*.telemetry", self._on_telemetry)
        asyncio.ensure_future(self._tick_loop())
        logger.info("MissionExecutor started")

    async def stop(self) -> None:
        self._running = False

    # ------------------------------------------------------------------
    # Mission activation
    # ------------------------------------------------------------------

    async def _on_mission_created(self, event: Event) -> None:
        plan: MissionPlan = event.payload
        if plan.status == MissionStatus.QUEUED:
            await self._activate(plan)

    async def _activate(self, plan: MissionPlan) -> None:
        plan.status = MissionStatus.EXECUTING
        plan.start_time = plan.start_time or datetime.utcnow()
        self._active[plan.mission_id] = plan
        self._progress[plan.mission_id] = {
            vid: MissionProgress(mission_id=plan.mission_id, vessel_id=vid)
            for vid in plan.assigned_vessels
        }
        await bus.publish(Event(
            topic=Topics.format(Topics.MISSION_STARTED, mission_id=plan.mission_id),
            payload=plan,
            source="mission_executor",
        ))
        logger.info("Mission %s ACTIVATED (%d vessels)", plan.mission_id, len(plan.assigned_vessels))

    # ------------------------------------------------------------------
    # Telemetry-driven waypoint advancement
    # ------------------------------------------------------------------

    async def _on_telemetry(self, event: Event) -> None:
        from ..core.models import TelemetrySnapshot
        snapshot: TelemetrySnapshot = event.payload
        vessel_id = snapshot.vessel_id

        for mission_id, plan in list(self._active.items()):
            if vessel_id not in plan.assigned_vessels:
                continue
            prog = self._progress[mission_id].get(vessel_id)
            if prog is None:
                continue

            if prog.current_waypoint_idx >= len(plan.waypoints):
                continue

            wp = plan.waypoints[prog.current_waypoint_idx]
            pos = snapshot.navigation.position
            dist = pos.distance_to(wp.position)

            if dist <= wp.tolerance_m:
                prog.waypoints_completed += 1
                prog.current_waypoint_idx += 1
                await bus.publish(Event(
                    topic=Topics.format(Topics.WAYPOINT_REACHED, mission_id=mission_id),
                    payload={
                        "vessel_id": vessel_id,
                        "mission_id": mission_id,
                        "waypoint_idx": prog.current_waypoint_idx - 1,
                        "remaining": len(plan.waypoints) - prog.current_waypoint_idx,
                    },
                    source="mission_executor",
                    priority=7,
                ))
                logger.info("[%s] Waypoint %d reached (mission %s)", vessel_id, prog.current_waypoint_idx - 1, mission_id)

            # Update progress stats
            prog.percent_complete = (prog.current_waypoint_idx / max(1, len(plan.waypoints))) * 100
            prog.last_updated = datetime.utcnow()

    # ------------------------------------------------------------------
    # Periodic tick: check completions, deadlines, re-route
    # ------------------------------------------------------------------

    async def _tick_loop(self) -> None:
        while self._running:
            await asyncio.sleep(self._tick_interval)
            now = datetime.utcnow()

            for mission_id, plan in list(self._active.items()):
                # Check if all vessels have completed all waypoints
                all_done = all(
                    p.current_waypoint_idx >= len(plan.waypoints)
                    for p in self._progress[mission_id].values()
                )
                if all_done:
                    await self._complete(plan)
                    continue

                # Check deadline breach
                if plan.deadline and now > plan.deadline:
                    logger.warning("Mission %s past deadline", mission_id)
                    await bus.publish(Event(
                        topic=Topics.format(Topics.MISSION_PROGRESS, mission_id=mission_id),
                        payload={
                            "mission_id": mission_id,
                            "status": "deadline_breached",
                            "progress": {vid: vars(p) for vid, p in self._progress[mission_id].items()},
                        },
                        source="mission_executor",
                    ))

                # Publish progress
                await bus.publish(Event(
                    topic=Topics.format(Topics.MISSION_PROGRESS, mission_id=mission_id),
                    payload={
                        "mission_id": mission_id,
                        "status": plan.status.value,
                        "vessel_progress": {
                            vid: {
                                "waypoint": p.current_waypoint_idx,
                                "total": len(plan.waypoints),
                                "pct": round(p.percent_complete, 1),
                            }
                            for vid, p in self._progress[mission_id].items()
                        },
                    },
                    source="mission_executor",
                    priority=9,
                ))

    async def _complete(self, plan: MissionPlan) -> None:
        plan.status = MissionStatus.COMPLETED
        del self._active[plan.mission_id]
        await bus.publish(Event(
            topic=Topics.format(Topics.MISSION_COMPLETED, mission_id=plan.mission_id),
            payload={"mission_id": plan.mission_id, "completed_at": datetime.utcnow().isoformat()},
            source="mission_executor",
        ))
        logger.info("Mission %s COMPLETED", plan.mission_id)

    # ------------------------------------------------------------------
    # External controls
    # ------------------------------------------------------------------

    async def pause(self, mission_id: str) -> None:
        plan = self._active.get(mission_id)
        if not plan:
            raise MissionNotFoundError(mission_id)
        plan.status = MissionStatus.PAUSED

    async def resume(self, mission_id: str) -> None:
        plan = self._active.get(mission_id)
        if not plan:
            raise MissionNotFoundError(mission_id)
        plan.status = MissionStatus.EXECUTING

    def get_progress(self, mission_id: str) -> Optional[Dict[str, MissionProgress]]:
        return self._progress.get(mission_id)

    def active_missions(self) -> List[MissionPlan]:
        return list(self._active.values())
