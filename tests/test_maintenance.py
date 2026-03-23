"""
Tests for fault detection and predictive maintenance engine.
"""

import asyncio
import pytest
from datetime import datetime, timedelta

from src.core.models import (
    GeoPosition, FaultRecord, FaultSeverity,
    VesselHealth, ComponentHealth, ComponentStatus, MaintenanceType,
)
from src.maintenance.fault_detector import FaultDetector, ThresholdRule, CUSUMDetector, RoCDetector
from src.maintenance.predictor import PredictiveMaintenanceEngine, DegradationProfile
from src.maintenance.scheduler import MaintenanceScheduler


# ---------------------------------------------------------------------------
# Threshold rule tests
# ---------------------------------------------------------------------------

class TestThresholdRule:

    def test_critical_high_triggers(self):
        rule = ThresholdRule("TR-1", "port_motor_temp_c", critical_high=85.0, component_id="propulsion_port")
        result = rule.evaluate(90.0)
        assert result is not None
        assert result[1] == FaultSeverity.CRITICAL

    def test_warning_high_triggers(self):
        rule = ThresholdRule("TR-1", "port_motor_temp_c", warning_high=70.0, component_id="propulsion_port")
        result = rule.evaluate(75.0)
        assert result is not None
        assert result[1] == FaultSeverity.MEDIUM

    def test_critical_low_triggers(self):
        rule = ThresholdRule("TR-2", "battery_soc_pct", critical_low=10.0, component_id="power_system")
        result = rule.evaluate(5.0)
        assert result is not None
        assert result[1] == FaultSeverity.CRITICAL

    def test_normal_value_returns_none(self):
        rule = ThresholdRule("TR-1", "port_motor_temp_c", warning_high=70.0, critical_high=85.0)
        assert rule.evaluate(50.0) is None


# ---------------------------------------------------------------------------
# CUSUM detector tests
# ---------------------------------------------------------------------------

class TestCUSUMDetector:

    def test_stable_signal_no_alarm(self):
        cusum = CUSUMDetector(k=0.5, h=4.0)
        import random
        random.seed(42)
        alarms = 0
        for _ in range(100):
            v = random.gauss(50, 2)
            alarmed, _ = cusum.update(v)
            if alarmed:
                alarms += 1
        assert alarms <= 3  # very few false alarms

    def test_step_change_triggers_alarm(self):
        cusum = CUSUMDetector(k=0.5, h=4.0)
        # Stable period
        for _ in range(50):
            cusum.update(50.0)
        # Step up
        alarmed_any = False
        for _ in range(30):
            alarmed, _ = cusum.update(58.0)
            if alarmed:
                alarmed_any = True
        assert alarmed_any


# ---------------------------------------------------------------------------
# Rate-of-change detector tests
# ---------------------------------------------------------------------------

class TestRoCDetector:

    def test_stable_signal_no_alarm(self):
        roc = RoCDetector(threshold_sigma=4.0)
        for i in range(30):
            alarmed, _ = roc.update(50.0 + i * 0.01)
        assert not alarmed

    def test_spike_triggers_alarm(self):
        roc = RoCDetector(threshold_sigma=3.0)
        for _ in range(20):
            roc.update(50.0)
        alarmed, _ = roc.update(90.0)  # massive spike
        assert alarmed


# ---------------------------------------------------------------------------
# Degradation profile tests
# ---------------------------------------------------------------------------

class TestDegradationProfile:

    def test_rul_returns_none_when_stable(self):
        profile = DegradationProfile("USV-01", "propulsion_port")
        for _ in range(20):
            profile.update(0.95)  # stable high score
        rul = profile.estimate_rul()
        assert rul is None  # no degradation → None

    def test_rul_estimated_when_declining(self):
        profile = DegradationProfile("USV-01", "propulsion_port")
        for i in range(30):
            profile.update(1.0 - i * 0.02)  # steadily declining
        rul = profile.estimate_rul(failure_threshold=0.20)
        assert rul is not None
        assert rul > 0

    def test_degradation_rate_negative_when_declining(self):
        profile = DegradationProfile("USV-01", "propulsion_port")
        for i in range(20):
            profile.update(1.0 - i * 0.03)
        rate = profile.degradation_rate()
        assert rate < 0  # negative = declining


# ---------------------------------------------------------------------------
# Predictive maintenance engine tests
# ---------------------------------------------------------------------------

class TestPredictiveMaintenanceEngine:

    @pytest.mark.asyncio
    async def test_task_generated_for_critical_component(self):
        engine = PredictiveMaintenanceEngine()
        engine.register_subscriptions()

        # Build a VesselHealth with a critically degraded component
        comp = ComponentStatus(
            component_id="propulsion_port",
            component_name="Port Propulsion",
            health=ComponentHealth.CRITICAL,
            health_score=0.25,
            operating_hours=4000.0,
            last_maintenance_dt=None,
            predicted_rul_hours=30.0,
        )
        health = VesselHealth(
            vessel_id="USV-01",
            overall_health=ComponentHealth.CRITICAL,
            overall_score=0.25,
            components={"propulsion_port": comp},
        )

        from src.core.events import bus, Event, Topics
        await bus.publish(Event(
            topic=Topics.format(Topics.HEALTH_UPDATED, vessel_id="USV-01"),
            payload=health,
            source="test",
        ))
        await asyncio.sleep(0.1)

        tasks = engine.pending_tasks(vessel_id="USV-01")
        assert len(tasks) > 0
        assert any(t.component_id == "propulsion_port" for t in tasks)

    def test_rul_report(self):
        engine = PredictiveMaintenanceEngine()
        profile = engine._get_profile("USV-01", "propulsion_port")
        for i in range(20):
            profile.update(1.0 - i * 0.02)
        report = engine.rul_report()
        assert isinstance(report, list)
        if report:
            assert "vessel_id" in report[0]
            assert "estimated_rul_hours" in report[0]


# ---------------------------------------------------------------------------
# Maintenance scheduler tests
# ---------------------------------------------------------------------------

class TestMaintenanceScheduler:

    def test_schedule_sorts_by_priority(self):
        scheduler = MaintenanceScheduler()
        from src.core.models import MaintenanceTask
        for i in range(4, 0, -1):
            task = MaintenanceTask(
                vessel_id="USV-01",
                component_id="propulsion_port",
                priority=i,
                title=f"Task P{i}",
                estimated_duration_h=2.0,
                scheduled_at=datetime.utcnow() + timedelta(hours=i),
            )
            scheduler.add_task(task)
        scheduled = scheduler.schedule()
        priorities = [t.priority for t in scheduled]
        assert priorities == sorted(priorities)

    def test_gantt_text_returns_string(self):
        scheduler = MaintenanceScheduler()
        from src.core.models import MaintenanceTask
        task = MaintenanceTask(vessel_id="USV-01", component_id="power_system", title="Battery check", estimated_duration_h=3.0)
        scheduler.add_task(task)
        scheduler.schedule()
        text = scheduler.gantt_text()
        assert isinstance(text, str)
        assert "USV-01" in text
