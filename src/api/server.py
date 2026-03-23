"""
REST API Server – exposes the USV Cluster O&M system over HTTP.

Framework: FastAPI (async, OpenAPI docs auto-generated at /docs)

Endpoints:
  GET  /fleet                         – fleet readiness report
  GET  /fleet/vessels                 – list all vessels
  GET  /fleet/vessels/{vessel_id}     – vessel detail
  POST /fleet/vessels/{vessel_id}/command – send command to vessel
  GET  /fleet/alerts                  – active alerts
  GET  /health/{vessel_id}            – vessel health detail
  GET  /missions                      – list missions
  POST /missions/patrol               – create patrol mission
  POST /missions/survey               – create survey mission
  POST /missions/sar                  – create SAR mission
  GET  /missions/{mission_id}         – mission detail
  DELETE /missions/{mission_id}       – abort mission
  GET  /maintenance/tasks             – pending maintenance tasks
  GET  /maintenance/rul               – RUL report
  GET  /analytics/kpi                 – fleet KPI report
  GET  /analytics/fault-trend         – fault trend (last 30 days)
  GET  /comms/topology                – mesh network topology
  GET  /twins                         – digital twin states
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# FastAPI is optional at import time so the rest of the system works without it.
try:
    from fastapi import FastAPI, HTTPException, BackgroundTasks
    from fastapi.responses import JSONResponse
    from pydantic import BaseModel
    _FASTAPI_AVAILABLE = True
except ImportError:
    _FASTAPI_AVAILABLE = False
    logger.warning("FastAPI not installed – REST API server disabled. Install with: pip install fastapi uvicorn")

from ..core.models import GeoPosition, MissionType, MissionStatus
from ..fleet.manager import FleetManager
from ..monitoring.health_monitor import HealthMonitor
from ..maintenance.predictor import PredictiveMaintenanceEngine
from ..mission.planner import MissionPlanner
from ..mission.executor import MissionExecutor
from ..communication.mesh_network import MeshNetworkManager
from ..digital_twin.twin_engine import DigitalTwinFleet
from ..analytics.performance import PerformanceAnalytics


# ---------------------------------------------------------------------------
# Request / Response models (Pydantic)
# ---------------------------------------------------------------------------

if _FASTAPI_AVAILABLE:
    class PatrolMissionRequest(BaseModel):
        name: str
        vessel_ids: List[str]
        waypoints: List[Dict[str, float]]  # [{"lat": .., "lon": ..}, ...]
        speed_ms: float = 5.0
        optimise: bool = True

    class SurveyMissionRequest(BaseModel):
        name: str
        vessel_ids: List[str]
        sw_lat: float
        sw_lon: float
        ne_lat: float
        ne_lon: float
        strip_width_m: float = 100.0
        speed_ms: float = 4.0

    class SARMissionRequest(BaseModel):
        name: str
        vessel_ids: List[str]
        datum_lat: float
        datum_lon: float
        leg_spacing_m: float = 200.0
        max_legs: int = 16

    class VesselCommandRequest(BaseModel):
        command: str   # "return_to_base", "emergency_stop"
        params: Dict[str, Any] = {}


# ---------------------------------------------------------------------------
# API factory
# ---------------------------------------------------------------------------

def create_app(
    fleet: FleetManager,
    health_monitor: HealthMonitor,
    predictor: PredictiveMaintenanceEngine,
    planner: MissionPlanner,
    executor: MissionExecutor,
    mesh: MeshNetworkManager,
    twin_fleet: DigitalTwinFleet,
    analytics: PerformanceAnalytics,
) -> Any:
    """Build and return the FastAPI application."""

    if not _FASTAPI_AVAILABLE:
        raise ImportError("FastAPI is required. Install with: pip install fastapi uvicorn")

    app = FastAPI(
        title="USV Cluster Intelligent O&M API",
        description="海上无人艇集群智能运维系统 REST API",
        version="1.0.0",
        docs_url="/docs",
        redoc_url="/redoc",
    )

    # ------------------------------------------------------------------
    # Fleet endpoints
    # ------------------------------------------------------------------

    @app.get("/fleet", tags=["Fleet"])
    async def fleet_status() -> Dict:
        return fleet.readiness_report()

    @app.get("/fleet/vessels", tags=["Fleet"])
    async def list_vessels() -> List[Dict]:
        return [a.summary() for a in fleet.all_vessels()]

    @app.get("/fleet/vessels/{vessel_id}", tags=["Fleet"])
    async def vessel_detail(vessel_id: str) -> Dict:
        try:
            agent = fleet.get_vessel(vessel_id)
        except Exception:
            raise HTTPException(404, f"Vessel '{vessel_id}' not found")
        return agent.summary()

    @app.post("/fleet/vessels/{vessel_id}/command", tags=["Fleet"])
    async def vessel_command(vessel_id: str, req: VesselCommandRequest) -> Dict:
        try:
            agent = fleet.get_vessel(vessel_id)
        except Exception:
            raise HTTPException(404, f"Vessel '{vessel_id}' not found")

        from ..fleet.vessel import ReturnToBaseCommand, EmergencyStopCommand
        if req.command == "return_to_base":
            await agent.enqueue_command(ReturnToBaseCommand(agent.home_base))
        elif req.command == "emergency_stop":
            await agent.enqueue_command(EmergencyStopCommand())
        else:
            raise HTTPException(400, f"Unknown command: {req.command}")
        return {"status": "queued", "command": req.command}

    @app.get("/fleet/alerts", tags=["Fleet"])
    async def active_alerts() -> List[Dict]:
        return [
            {
                "alert_id":   a.alert_id,
                "level":      a.level.value,
                "title":      a.title,
                "vessel_id":  a.vessel_id,
                "created_at": a.created_at.isoformat(),
            }
            for a in fleet._alerts[-50:]
            if not a.acknowledged
        ]

    # ------------------------------------------------------------------
    # Health endpoints
    # ------------------------------------------------------------------

    @app.get("/health", tags=["Health"])
    async def fleet_health() -> List[Dict]:
        return health_monitor.fleet_health_summary()

    @app.get("/health/{vessel_id}", tags=["Health"])
    async def vessel_health(vessel_id: str) -> Dict:
        h = health_monitor.get_health(vessel_id)
        if not h:
            raise HTTPException(404, f"No health data for '{vessel_id}'")
        return {
            "vessel_id":      h.vessel_id,
            "overall_health": h.overall_health.value,
            "overall_score":  round(h.overall_score, 3),
            "mission_ready":  h.is_mission_ready(),
            "assessed_at":    h.assessed_at.isoformat(),
            "components": {
                cid: {
                    "health":   cs.health.value,
                    "score":    round(cs.health_score, 3),
                    "rul_h":    round(cs.predicted_rul_hours or 0, 1),
                    "op_hours": round(cs.operating_hours, 1),
                }
                for cid, cs in h.components.items()
            },
        }

    # ------------------------------------------------------------------
    # Mission endpoints
    # ------------------------------------------------------------------

    @app.get("/missions", tags=["Missions"])
    async def list_missions() -> List[Dict]:
        return [
            {
                "mission_id":      m.mission_id,
                "name":            m.name,
                "type":            m.mission_type.value,
                "status":          m.status.value,
                "vessels":         m.assigned_vessels,
                "waypoints_count": len(m.waypoints),
                "priority":        m.priority,
                "created_at":      m.created_at.isoformat(),
            }
            for m in executor.active_missions()
        ]

    @app.post("/missions/patrol", tags=["Missions"])
    async def create_patrol(req: PatrolMissionRequest) -> Dict:
        waypoints = [GeoPosition(w["lat"], w["lon"]) for w in req.waypoints]
        try:
            plan = planner.plan_patrol(
                name=req.name,
                waypoints=waypoints,
                vessel_ids=req.vessel_ids,
                speed_ms=req.speed_ms,
                optimise=req.optimise,
            )
        except Exception as e:
            raise HTTPException(400, str(e))
        ok = await fleet.assign_mission(plan)
        if not ok:
            raise HTTPException(409, "Mission could not be assigned – vessel availability check failed")
        return {"mission_id": plan.mission_id, "status": plan.status.value}

    @app.post("/missions/survey", tags=["Missions"])
    async def create_survey(req: SurveyMissionRequest) -> Dict:
        try:
            plan = planner.plan_survey(
                name=req.name,
                sw_corner=GeoPosition(req.sw_lat, req.sw_lon),
                ne_corner=GeoPosition(req.ne_lat, req.ne_lon),
                vessel_ids=req.vessel_ids,
                strip_width_m=req.strip_width_m,
                speed_ms=req.speed_ms,
            )
        except Exception as e:
            raise HTTPException(400, str(e))
        ok = await fleet.assign_mission(plan)
        if not ok:
            raise HTTPException(409, "Mission assignment failed")
        return {"mission_id": plan.mission_id, "status": plan.status.value}

    @app.post("/missions/sar", tags=["Missions"])
    async def create_sar(req: SARMissionRequest) -> Dict:
        try:
            plan = planner.plan_search_rescue(
                name=req.name,
                datum=GeoPosition(req.datum_lat, req.datum_lon),
                vessel_ids=req.vessel_ids,
                leg_spacing_m=req.leg_spacing_m,
                max_legs=req.max_legs,
            )
        except Exception as e:
            raise HTTPException(400, str(e))
        ok = await fleet.assign_mission(plan)
        if not ok:
            raise HTTPException(409, "Mission assignment failed")
        return {"mission_id": plan.mission_id, "status": plan.status.value}

    @app.delete("/missions/{mission_id}", tags=["Missions"])
    async def abort_mission(mission_id: str) -> Dict:
        try:
            await fleet.abort_mission(mission_id, reason="Operator abort via API")
        except Exception as e:
            raise HTTPException(404, str(e))
        return {"status": "aborted", "mission_id": mission_id}

    @app.get("/missions/{mission_id}/progress", tags=["Missions"])
    async def mission_progress(mission_id: str) -> Dict:
        prog = executor.get_progress(mission_id)
        if prog is None:
            raise HTTPException(404, f"No progress data for mission '{mission_id}'")
        return {vid: {"waypoint": p.current_waypoint_idx, "pct": round(p.percent_complete, 1)}
                for vid, p in prog.items()}

    # ------------------------------------------------------------------
    # Maintenance endpoints
    # ------------------------------------------------------------------

    @app.get("/maintenance/tasks", tags=["Maintenance"])
    async def pending_tasks(vessel_id: Optional[str] = None) -> List[Dict]:
        tasks = predictor.pending_tasks(vessel_id=vessel_id)
        return [
            {
                "task_id":        t.task_id,
                "vessel_id":      t.vessel_id,
                "component_id":   t.component_id,
                "type":           t.maintenance_type.value,
                "priority":       t.priority,
                "title":          t.title,
                "scheduled_at":   t.scheduled_at.isoformat() if t.scheduled_at else None,
                "duration_h":     t.estimated_duration_h,
            }
            for t in tasks
        ]

    @app.get("/maintenance/rul", tags=["Maintenance"])
    async def rul_report() -> List[Dict]:
        return predictor.rul_report()

    # ------------------------------------------------------------------
    # Analytics endpoints
    # ------------------------------------------------------------------

    @app.get("/analytics/kpi", tags=["Analytics"])
    async def kpi_report() -> Dict:
        return analytics.compute()

    @app.get("/analytics/fault-trend", tags=["Analytics"])
    async def fault_trend(days: int = 30) -> List[Dict]:
        return analytics.fault_trend(days)

    # ------------------------------------------------------------------
    # Communication endpoints
    # ------------------------------------------------------------------

    @app.get("/comms/topology", tags=["Communications"])
    async def network_topology() -> Dict:
        mesh.refresh_links()
        return {
            "connectivity": mesh.connectivity_report(),
        }

    # ------------------------------------------------------------------
    # Digital twin endpoints
    # ------------------------------------------------------------------

    @app.get("/twins", tags=["Digital Twin"])
    async def twin_states() -> List[Dict]:
        states = twin_fleet.fleet_twin_states()
        return [
            {
                "vessel_id":       s.vessel_id,
                "divergence_score": round(s.divergence_score, 3),
                "last_sync_dt":    s.last_sync_dt.isoformat(),
                "simulated_pos":   repr(s.simulated_state.position),
                "real_pos":        repr(s.physical_state.position) if s.physical_state.position else None,
            }
            for s in states
        ]

    @app.get("/twins/{vessel_id}/predict", tags=["Digital Twin"])
    async def predict_trajectory(
        vessel_id: str,
        throttle: float = 0.7,
        heading_deg: float = 0.0,
        horizon_h: float = 1.0,
    ) -> List[Dict]:
        twin = twin_fleet.get_twin(vessel_id)
        if not twin:
            raise HTTPException(404, f"No twin for vessel '{vessel_id}'")
        trajectory = twin.predict(throttle, heading_deg, horizon_s=horizon_h * 3600, dt_s=60.0)
        return [
            {"time_s": round(t, 0), "position": repr(pos), "soc_pct": round(soc, 2)}
            for t, pos, soc in trajectory[:60]  # cap at 60 points
        ]

    return app
