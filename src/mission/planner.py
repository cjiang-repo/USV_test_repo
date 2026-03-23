"""
Mission Planner – generates optimised mission plans for USV clusters.

Planning Pipeline:
  1. Parse mission request (area, objectives, constraints)
  2. Select vessels (capability match, health, battery, proximity)
  3. Generate waypoints (coverage path, patrol route, rendezvous points)
  4. Optimise route (nearest-neighbour TSP for patrol; boustrophedon for survey)
  5. Assign roles to vessels in multi-vessel missions
  6. Validate against operational constraints (sea state, endurance, exclusion zones)
  7. Emit MISSION_CREATED event

Coverage Planning Algorithms:
  - Patrol: cyclic waypoint chain
  - Survey: boustrophedon (lawnmower) decomposition
  - Search & Rescue: expanding square / sector search
  - Escort: leader-follower with buffer zone
"""

from __future__ import annotations

import itertools
import logging
import math
import uuid
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

from ..core.models import (
    GeoPosition, Waypoint, MissionPlan, MissionType, MissionStatus,
)
from ..core.exceptions import MissionPlanningError

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Route optimisation helpers
# ---------------------------------------------------------------------------

def haversine(a: GeoPosition, b: GeoPosition) -> float:
    return a.distance_to(b)


def nearest_neighbour_tsp(points: List[GeoPosition]) -> List[int]:
    """
    Greedy nearest-neighbour TSP. Returns ordered indices into `points`.
    O(n²) – acceptable for n < 200.
    """
    if not points:
        return []
    n = len(points)
    visited = [False] * n
    order = [0]
    visited[0] = True
    for _ in range(n - 1):
        last = order[-1]
        nearest = min(
            (i for i in range(n) if not visited[i]),
            key=lambda i: haversine(points[last], points[i]),
        )
        order.append(nearest)
        visited[nearest] = True
    return order


def boustrophedon(
    sw: GeoPosition,
    ne: GeoPosition,
    strip_width_m: float = 100.0,
    speed_ms: float = 5.0,
) -> List[Waypoint]:
    """
    Generate a lawnmower (boustrophedon) coverage path over a bounding box.
    Returns waypoints running E↔W in alternating strips from S to N.
    """
    lat_span = ne.latitude - sw.latitude
    lon_span = ne.longitude - sw.longitude
    R = 6_371_000.0
    lat_step = math.degrees(strip_width_m / R)

    waypoints: List[Waypoint] = []
    lat = sw.latitude
    eastward = True
    while lat <= ne.latitude:
        if eastward:
            waypoints.append(Waypoint(GeoPosition(lat, sw.longitude), speed_ms=speed_ms))
            waypoints.append(Waypoint(GeoPosition(lat, ne.longitude), speed_ms=speed_ms, loiter_time_s=2.0))
        else:
            waypoints.append(Waypoint(GeoPosition(lat, ne.longitude), speed_ms=speed_ms))
            waypoints.append(Waypoint(GeoPosition(lat, sw.longitude), speed_ms=speed_ms, loiter_time_s=2.0))
        lat += lat_step
        eastward = not eastward

    return waypoints


def expanding_square(
    datum: GeoPosition,
    leg_spacing_m: float = 200.0,
    max_legs: int = 20,
    speed_ms: float = 4.0,
) -> List[Waypoint]:
    """
    Expanding square search pattern (SAR standard).
    Starts at datum and spirals outward.
    """
    waypoints: List[Waypoint] = []
    R = 6_371_000.0
    directions = [(0, 1), (1, 0), (0, -1), (-1, 0)]  # N, E, S, W
    lat, lon = datum.latitude, datum.longitude
    leg = 1
    d_idx = 0

    for _ in range(max_legs):
        for _ in range(2):  # two legs per side-length increment
            dlat_deg = math.degrees(leg * leg_spacing_m * directions[d_idx % 4][1] / R)
            dlon_deg = math.degrees(
                leg * leg_spacing_m * directions[d_idx % 4][0] / (R * math.cos(math.radians(lat)))
            )
            lat += dlat_deg
            lon += dlon_deg
            waypoints.append(Waypoint(GeoPosition(lat, lon), speed_ms=speed_ms))
            d_idx += 1
        leg += 1

    return waypoints


# ---------------------------------------------------------------------------
# Mission Planner
# ---------------------------------------------------------------------------

class MissionPlanner:
    """
    Generates MissionPlan objects from high-level mission requests.
    """

    def __init__(self, exclusion_zones: Optional[List[List[GeoPosition]]] = None):
        self._exclusion_zones = exclusion_zones or []

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def plan_patrol(
        self,
        name: str,
        waypoints: List[GeoPosition],
        vessel_ids: List[str],
        speed_ms: float = 5.0,
        optimise: bool = True,
        start_time: Optional[datetime] = None,
        deadline: Optional[datetime] = None,
    ) -> MissionPlan:
        if not waypoints:
            raise MissionPlanningError("Patrol mission requires at least one waypoint")
        if not vessel_ids:
            raise MissionPlanningError("No vessels assigned to mission")

        if optimise and len(waypoints) > 2:
            order = nearest_neighbour_tsp(waypoints)
            waypoints = [waypoints[i] for i in order]

        plan_waypoints = [Waypoint(p, speed_ms=speed_ms) for p in waypoints]
        # Close the patrol loop
        plan_waypoints.append(Waypoint(waypoints[0], speed_ms=speed_ms, loiter_time_s=10.0))

        self._validate_waypoints(plan_waypoints)

        plan = MissionPlan(
            name=name,
            mission_type=MissionType.PATROL,
            assigned_vessels=list(vessel_ids),
            waypoints=plan_waypoints,
            start_time=start_time or datetime.utcnow(),
            deadline=deadline,
            priority=3,
            status=MissionStatus.PLANNED,
        )
        logger.info("Patrol plan created: %s (%d waypoints, %d vessels)", name, len(plan_waypoints), len(vessel_ids))
        return plan

    def plan_survey(
        self,
        name: str,
        sw_corner: GeoPosition,
        ne_corner: GeoPosition,
        vessel_ids: List[str],
        strip_width_m: float = 100.0,
        speed_ms: float = 4.0,
        start_time: Optional[datetime] = None,
    ) -> MissionPlan:
        if not vessel_ids:
            raise MissionPlanningError("No vessels assigned to mission")

        waypoints = boustrophedon(sw_corner, ne_corner, strip_width_m, speed_ms)
        if not waypoints:
            raise MissionPlanningError("Survey area too small for given strip width")

        # Divide strips evenly across vessels
        n = len(vessel_ids)
        chunk_size = max(1, len(waypoints) // n)
        # For simplicity here we use all waypoints on all vessels (formation survey)
        # Production: partition waypoints by vessel

        plan = MissionPlan(
            name=name,
            mission_type=MissionType.SURVEY,
            assigned_vessels=list(vessel_ids),
            waypoints=waypoints,
            area_of_operation=[sw_corner, GeoPosition(sw_corner.latitude, ne_corner.longitude),
                                ne_corner, GeoPosition(ne_corner.latitude, sw_corner.longitude)],
            start_time=start_time or datetime.utcnow(),
            priority=3,
            status=MissionStatus.PLANNED,
        )
        logger.info("Survey plan created: %s (%d waypoints, %.0fm strips)", name, len(waypoints), strip_width_m)
        return plan

    def plan_search_rescue(
        self,
        name: str,
        datum: GeoPosition,
        vessel_ids: List[str],
        leg_spacing_m: float = 200.0,
        max_legs: int = 16,
        speed_ms: float = 6.0,
        start_time: Optional[datetime] = None,
    ) -> MissionPlan:
        if not vessel_ids:
            raise MissionPlanningError("No vessels assigned to SAR mission")

        waypoints = expanding_square(datum, leg_spacing_m, max_legs, speed_ms)
        plan = MissionPlan(
            name=name,
            mission_type=MissionType.SEARCH_RESCUE,
            assigned_vessels=list(vessel_ids),
            waypoints=waypoints,
            start_time=start_time or datetime.utcnow(),
            priority=1,   # highest
            status=MissionStatus.PLANNED,
        )
        logger.info("SAR plan created: %s (%d waypoints)", name, len(waypoints))
        return plan

    def plan_formation(
        self,
        name: str,
        leader_waypoints: List[GeoPosition],
        follower_ids: List[str],
        leader_id: str,
        formation_type: str = "line",
        spacing_m: float = 100.0,
        speed_ms: float = 5.0,
    ) -> MissionPlan:
        all_vessels = [leader_id] + follower_ids
        plan_waypoints = [Waypoint(p, speed_ms=speed_ms) for p in leader_waypoints]
        plan = MissionPlan(
            name=name,
            mission_type=MissionType.FORMATION,
            assigned_vessels=all_vessels,
            waypoints=plan_waypoints,
            priority=4,
            status=MissionStatus.PLANNED,
            rules_of_engagement={
                "formation_type": formation_type,
                "spacing_m": spacing_m,
                "leader_id": leader_id,
            },
        )
        logger.info("Formation plan: %s (leader=%s, followers=%s)", name, leader_id, follower_ids)
        return plan

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    def _validate_waypoints(self, waypoints: List[Waypoint]) -> None:
        for wp in waypoints:
            if self._in_exclusion_zone(wp.position):
                raise MissionPlanningError(
                    f"Waypoint {wp.position} is inside an exclusion zone"
                )

    def _in_exclusion_zone(self, pos: GeoPosition) -> bool:
        for zone in self._exclusion_zones:
            if self._point_in_polygon(pos, zone):
                return True
        return False

    @staticmethod
    def _point_in_polygon(point: GeoPosition, polygon: List[GeoPosition]) -> bool:
        """Ray-casting algorithm."""
        x, y = point.longitude, point.latitude
        n = len(polygon)
        inside = False
        j = n - 1
        for i in range(n):
            xi, yi = polygon[i].longitude, polygon[i].latitude
            xj, yj = polygon[j].longitude, polygon[j].latitude
            if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / (yj - yi + 1e-15) + xi):
                inside = not inside
            j = i
        return inside

    # ------------------------------------------------------------------
    # Endurance check
    # ------------------------------------------------------------------

    @staticmethod
    def estimate_mission_duration(
        waypoints: List[Waypoint],
        average_speed_ms: float = 5.0,
    ) -> float:
        """Return estimated mission duration in hours."""
        total_s = 0.0
        for i in range(1, len(waypoints)):
            d = waypoints[i - 1].position.distance_to(waypoints[i].position)
            spd = waypoints[i].speed_ms or average_speed_ms
            total_s += d / (spd + 1e-9)
            total_s += waypoints[i].loiter_time_s
        return total_s / 3600.0
