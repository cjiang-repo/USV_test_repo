"""
Tests for mission planning, execution, and route generation.
"""

import asyncio
import math
import pytest

from src.core.models import GeoPosition, MissionType, MissionStatus, Waypoint
from src.core.exceptions import MissionPlanningError
from src.mission.planner import (
    MissionPlanner, nearest_neighbour_tsp, boustrophedon, expanding_square, haversine,
)


# ---------------------------------------------------------------------------
# Geometry helpers tests
# ---------------------------------------------------------------------------

class TestGeometry:

    def test_haversine_zero(self):
        p = GeoPosition(22.0, 114.0)
        assert haversine(p, p) == pytest.approx(0.0, abs=1e-6)

    def test_haversine_100km(self):
        a = GeoPosition(22.0, 114.0)
        b = GeoPosition(22.9, 114.0)  # ~100 km north
        d = haversine(a, b)
        assert 90_000 < d < 110_000

    def test_nearest_neighbour_tsp_trivial(self):
        points = [GeoPosition(0, 0), GeoPosition(0, 1), GeoPosition(0, 2)]
        order = nearest_neighbour_tsp(points)
        assert len(order) == 3
        assert set(order) == {0, 1, 2}

    def test_nearest_neighbour_tsp_empty(self):
        assert nearest_neighbour_tsp([]) == []

    def test_boustrophedon_generates_waypoints(self):
        sw = GeoPosition(22.0, 114.0)
        ne = GeoPosition(22.05, 114.05)
        wps = boustrophedon(sw, ne, strip_width_m=500.0)
        assert len(wps) >= 2
        for wp in wps:
            assert sw.latitude <= wp.position.latitude <= ne.latitude + 0.01

    def test_expanding_square_generates_waypoints(self):
        datum = GeoPosition(22.0, 114.0)
        wps = expanding_square(datum, leg_spacing_m=100.0, max_legs=8)
        assert len(wps) == 16  # max_legs iterations × 2 legs each

    def test_point_in_polygon(self):
        polygon = [
            GeoPosition(0.0, 0.0),
            GeoPosition(0.0, 1.0),
            GeoPosition(1.0, 1.0),
            GeoPosition(1.0, 0.0),
        ]
        inside = GeoPosition(0.5, 0.5)
        outside = GeoPosition(2.0, 2.0)
        assert MissionPlanner._point_in_polygon(inside, polygon)
        assert not MissionPlanner._point_in_polygon(outside, polygon)


# ---------------------------------------------------------------------------
# Mission planner tests
# ---------------------------------------------------------------------------

class TestMissionPlanner:

    def setup_method(self):
        self.planner = MissionPlanner()

    def test_plan_patrol_basic(self):
        waypoints = [
            GeoPosition(22.0, 114.0),
            GeoPosition(22.1, 114.0),
            GeoPosition(22.1, 114.1),
        ]
        plan = self.planner.plan_patrol("Test Patrol", waypoints, ["USV-01"])
        assert plan.mission_type == MissionType.PATROL
        assert plan.status == MissionStatus.PLANNED
        assert len(plan.waypoints) >= 3
        assert "USV-01" in plan.assigned_vessels

    def test_plan_patrol_closes_loop(self):
        waypoints = [GeoPosition(22.0, 114.0), GeoPosition(22.1, 114.0)]
        plan = self.planner.plan_patrol("Patrol", waypoints, ["USV-01"])
        # First and last waypoints should be at the same position (closed loop)
        first = plan.waypoints[0].position
        last = plan.waypoints[-1].position
        assert abs(first.latitude - last.latitude) < 1e-6

    def test_plan_patrol_empty_waypoints_raises(self):
        with pytest.raises(MissionPlanningError):
            self.planner.plan_patrol("Patrol", [], ["USV-01"])

    def test_plan_patrol_no_vessels_raises(self):
        with pytest.raises(MissionPlanningError):
            self.planner.plan_patrol("Patrol", [GeoPosition(22.0, 114.0)], [])

    def test_plan_survey(self):
        plan = self.planner.plan_survey(
            "Survey Op",
            sw_corner=GeoPosition(22.0, 114.0),
            ne_corner=GeoPosition(22.05, 114.05),
            vessel_ids=["USV-01", "USV-02"],
            strip_width_m=500.0,
        )
        assert plan.mission_type == MissionType.SURVEY
        assert len(plan.waypoints) >= 2
        assert len(plan.assigned_vessels) == 2

    def test_plan_sar(self):
        plan = self.planner.plan_search_rescue(
            "SAR-001",
            datum=GeoPosition(22.0, 114.0),
            vessel_ids=["USV-01"],
            max_legs=8,
        )
        assert plan.mission_type == MissionType.SEARCH_RESCUE
        assert plan.priority == 1  # highest priority
        assert len(plan.waypoints) == 16  # max_legs × 2 legs each

    def test_plan_formation(self):
        plan = self.planner.plan_formation(
            "Formation Alpha",
            leader_waypoints=[GeoPosition(22.0, 114.0), GeoPosition(22.5, 114.5)],
            follower_ids=["USV-02", "USV-03"],
            leader_id="USV-01",
        )
        assert plan.mission_type == MissionType.FORMATION
        assert "USV-01" in plan.assigned_vessels
        assert plan.rules_of_engagement.get("leader_id") == "USV-01"

    def test_exclusion_zone_blocks_waypoint(self):
        exclusion = [[
            GeoPosition(21.9, 113.9),
            GeoPosition(21.9, 114.2),
            GeoPosition(22.2, 114.2),
            GeoPosition(22.2, 113.9),
        ]]
        planner = MissionPlanner(exclusion_zones=exclusion)
        # Waypoint inside exclusion zone
        with pytest.raises(MissionPlanningError):
            planner.plan_patrol(
                "Blocked Patrol",
                [GeoPosition(22.0, 114.0)],  # inside zone
                ["USV-01"],
                optimise=False,
            )

    def test_estimate_mission_duration(self):
        waypoints = [
            Waypoint(GeoPosition(22.0, 114.0), speed_ms=5.0),
            Waypoint(GeoPosition(22.1, 114.0), speed_ms=5.0),
        ]
        duration_h = MissionPlanner.estimate_mission_duration(waypoints, average_speed_ms=5.0)
        assert duration_h > 0
        # ~11 km at 5 m/s → ~37 minutes → ~0.6 hours
        assert 0.3 < duration_h < 2.0


# ---------------------------------------------------------------------------
# __init__.py marker
# ---------------------------------------------------------------------------

def test_package_importable():
    import src.mission
    assert hasattr(src.mission, "MissionPlanner")
    assert hasattr(src.mission, "MissionExecutor")
