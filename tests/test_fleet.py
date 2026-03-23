"""
Tests for fleet management: vessel registration, state machine, mission assignment.
"""

import asyncio
import pytest
from datetime import datetime

from src.core.models import (
    GeoPosition, VesselSpec, VesselStatus, MissionPlan, MissionType, MissionStatus,
    FaultRecord, FaultSeverity,
)
from src.core.exceptions import VesselNotFoundError, FleetCapacityError
from src.fleet.manager import FleetManager
from src.fleet.vessel import USVAgent, StateMachineViolation
from src.fleet.formation import Formation, FormationType


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def make_spec(vessel_id: str = "USV-01") -> VesselSpec:
    return VesselSpec(
        vessel_id=vessel_id,
        name=f"Test Vessel {vessel_id}",
        hull_type="catamaran",
        length_m=6.5,
        beam_m=3.0,
        displacement_kg=450,
        max_speed_kts=25.0,
        cruise_speed_kts=12.0,
        endurance_h=10.0,
        payload_capacity_kg=80.0,
        propulsion_type="electric",
    )


HOME_BASE = GeoPosition(22.27, 114.17)


# ---------------------------------------------------------------------------
# Fleet Manager tests
# ---------------------------------------------------------------------------

class TestFleetManager:

    def setup_method(self):
        self.fleet = FleetManager(fleet_id="TEST-FLEET", max_vessels=5, home_base=HOME_BASE)

    def test_register_vessel(self):
        agent = self.fleet.register_vessel(make_spec("USV-01"), HOME_BASE)
        assert isinstance(agent, USVAgent)
        assert "USV-01" in [a.vessel_id for a in self.fleet.all_vessels()]

    def test_register_duplicate_returns_existing(self):
        a1 = self.fleet.register_vessel(make_spec("USV-01"), HOME_BASE)
        a2 = self.fleet.register_vessel(make_spec("USV-01"), HOME_BASE)
        assert a1 is a2

    def test_capacity_limit(self):
        for i in range(5):
            self.fleet.register_vessel(make_spec(f"USV-{i:02d}"), HOME_BASE)
        with pytest.raises(FleetCapacityError):
            self.fleet.register_vessel(make_spec("USV-99"), HOME_BASE)

    def test_get_vessel_not_found(self):
        with pytest.raises(VesselNotFoundError):
            self.fleet.get_vessel("DOES-NOT-EXIST")

    def test_readiness_report(self):
        self.fleet.register_vessel(make_spec("USV-01"), HOME_BASE)
        self.fleet.register_vessel(make_spec("USV-02"), HOME_BASE)
        report = self.fleet.readiness_report()
        assert "fleet_id" in report
        assert "total_vessels" in report
        assert report["total_vessels"] == 2

    @pytest.mark.asyncio
    async def test_assign_mission(self):
        await self.fleet.start()
        agent = self.fleet.register_vessel(make_spec("USV-01"), HOME_BASE)
        await agent.start()

        plan = MissionPlan(
            name="Test Patrol",
            mission_type=MissionType.PATROL,
            assigned_vessels=["USV-01"],
        )
        ok = await self.fleet.assign_mission(plan)
        assert ok
        assert plan.status == MissionStatus.QUEUED

        await self.fleet.stop()

    @pytest.mark.asyncio
    async def test_assign_mission_vessel_not_ready(self):
        await self.fleet.start()
        agent = self.fleet.register_vessel(make_spec("USV-01"), HOME_BASE)
        await agent.start()
        # Drain battery
        agent.state.battery_soc_pct = 5.0

        plan = MissionPlan(
            name="Test Patrol",
            mission_type=MissionType.PATROL,
            assigned_vessels=["USV-01"],
        )
        ok = await self.fleet.assign_mission(plan)
        assert not ok  # battery too low

        await self.fleet.stop()


# ---------------------------------------------------------------------------
# USV Agent / State machine tests
# ---------------------------------------------------------------------------

class TestUSVAgent:

    def setup_method(self):
        self.agent = USVAgent(spec=make_spec("USV-01"), home_base=HOME_BASE)

    @pytest.mark.asyncio
    async def test_start_transitions_to_standby(self):
        await self.agent.start()
        assert self.agent.state.status == VesselStatus.STANDBY
        await self.agent.stop()

    @pytest.mark.asyncio
    async def test_invalid_transition_raises(self):
        await self.agent.start()
        # Cannot go from STANDBY → MISSION directly (must be ACTIVE first)
        with pytest.raises(StateMachineViolation):
            await self.agent.transition_to(VesselStatus.MISSION)
        await self.agent.stop()

    @pytest.mark.asyncio
    async def test_valid_transition_chain(self):
        await self.agent.start()
        await self.agent.transition_to(VesselStatus.ACTIVE)
        await self.agent.transition_to(VesselStatus.MISSION)
        await self.agent.transition_to(VesselStatus.RETURNING)
        await self.agent.transition_to(VesselStatus.STANDBY)
        assert self.agent.state.status == VesselStatus.STANDBY
        await self.agent.stop()

    def test_can_accept_mission_low_battery(self):
        self.agent.state.status = VesselStatus.STANDBY
        self.agent.state.battery_soc_pct = 10.0
        ok, reason = self.agent.can_accept_mission()
        assert not ok
        assert "battery" in reason.lower()

    def test_can_accept_mission_wrong_status(self):
        self.agent.state.status = VesselStatus.MAINTENANCE
        ok, reason = self.agent.can_accept_mission()
        assert not ok

    @pytest.mark.asyncio
    async def test_critical_fault_triggers_emergency_stop(self):
        await self.agent.start()
        await self.agent.transition_to(VesselStatus.ACTIVE)

        fault = FaultRecord(
            vessel_id="USV-01",
            fault_code="TEST-CRIT",
            description="Test critical fault",
            severity=FaultSeverity.CRITICAL,
        )
        await self.agent.report_fault(fault)
        # Give the command loop a moment to process
        await asyncio.sleep(0.1)
        assert self.agent.state.status == VesselStatus.EMERGENCY
        await self.agent.stop()


# ---------------------------------------------------------------------------
# Formation tests
# ---------------------------------------------------------------------------

class TestFormation:

    def test_line_formation(self):
        f = Formation.line(n=4, spacing_m=100.0)
        assert len(f.slots) == 4
        assert f.slots[0].offset.ahead_m == 0.0
        assert f.slots[1].offset.ahead_m == -100.0

    def test_wedge_formation(self):
        f = Formation.wedge(n=5, spacing_m=80.0)
        assert len(f.slots) == 5
        assert f.slots[0].offset.right_m == 0.0  # leader at apex

    def test_circle_formation(self):
        f = Formation.circle(n=6, radius_m=200.0)
        assert len(f.slots) == 6

    def test_compute_target_positions(self):
        f = Formation.line(n=3, spacing_m=100.0)
        vessel_ids = ["USV-01", "USV-02", "USV-03"]
        f.assign(vessel_ids)
        leader = GeoPosition(22.27, 114.17)
        positions = f.compute_target_positions(leader, leader_heading_deg=0.0)
        assert len(positions) == 3
        # Leader should be at the leader position
        assert abs(positions["USV-01"].latitude - leader.latitude) < 0.001

    def test_diamond_4_vessels(self):
        f = Formation.diamond(n=4)
        assert len(f.slots) == 4
