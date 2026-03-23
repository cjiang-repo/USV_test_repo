"""
Tests for telemetry collection, data quality rules, and health monitoring.
"""

import asyncio
import pytest
from datetime import datetime

from src.core.models import GeoPosition, ComponentHealth
from src.monitoring.telemetry import TelemetryCollector, TelemetrySimulator, DQR
from src.monitoring.health_monitor import HealthMonitor, ComponentTracker, ComponentDef


# ---------------------------------------------------------------------------
# Telemetry simulator tests
# ---------------------------------------------------------------------------

class TestTelemetrySimulator:

    def test_next_frame_returns_dict(self):
        sim = TelemetrySimulator("USV-01", GeoPosition(22.0, 114.0))
        frame = sim.next_frame(dt_s=1.0)
        assert isinstance(frame, dict)
        assert "latitude" in frame
        assert "battery_soc_pct" in frame

    def test_position_advances(self):
        sim = TelemetrySimulator("USV-01", GeoPosition(22.0, 114.0), speed_ms=10.0, heading_deg=0.0)
        f1 = sim.next_frame(dt_s=1.0)
        f2 = sim.next_frame(dt_s=1.0)
        # Moving north: latitude should increase
        assert f2["latitude"] >= f1["latitude"]

    def test_battery_drains(self):
        sim = TelemetrySimulator("USV-01", GeoPosition(22.0, 114.0))
        f1 = sim.next_frame(dt_s=1.0)
        for _ in range(100):
            sim.next_frame(dt_s=1.0)
        f2 = sim.next_frame(dt_s=1.0)
        assert f2["battery_soc_pct"] < f1["battery_soc_pct"]

    def test_sequence_increments(self):
        sim = TelemetrySimulator("USV-01", GeoPosition(22.0, 114.0))
        frames = [sim.next_frame() for _ in range(5)]
        seqs = [f["sequence_no"] for f in frames]
        assert seqs == list(range(1, 6))


# ---------------------------------------------------------------------------
# Telemetry collector tests
# ---------------------------------------------------------------------------

class TestTelemetryCollector:

    @pytest.mark.asyncio
    async def test_ingest_valid_frame(self):
        collector = TelemetryCollector()
        sim = TelemetrySimulator("USV-01", GeoPosition(22.0, 114.0))
        raw = sim.next_frame()
        snapshot = await collector.ingest_raw("USV-01", raw)
        assert snapshot is not None
        assert snapshot.vessel_id == "USV-01"
        assert 0 <= snapshot.power.battery_soc_pct <= 100

    @pytest.mark.asyncio
    async def test_consumer_callback_called(self):
        collector = TelemetryCollector()
        received = []
        collector.add_consumer("USV-01", lambda s: received.append(s))
        sim = TelemetrySimulator("USV-01", GeoPosition(22.0, 114.0))
        await collector.ingest_raw("USV-01", sim.next_frame())
        assert len(received) == 1

    @pytest.mark.asyncio
    async def test_archive_stores_record(self):
        collector = TelemetryCollector()
        sim = TelemetrySimulator("USV-01", GeoPosition(22.0, 114.0))
        for _ in range(5):
            await collector.ingest_raw("USV-01", sim.next_frame())
        records = collector.archive.query("USV-01", limit=10)
        assert len(records) == 5

    @pytest.mark.asyncio
    async def test_dqr_violation_detected(self):
        rules = [DQR("battery_soc_pct", min_val=0.0, max_val=100.0, critical=True)]
        collector = TelemetryCollector(dqrs=rules)
        sim = TelemetrySimulator("USV-01", GeoPosition(22.0, 114.0))
        raw = sim.next_frame()
        raw["battery_soc_pct"] = 120.0  # out of range
        await collector.ingest_raw("USV-01", raw)
        violations = collector.recent_violations()
        assert any("battery_soc_pct" in v["issue"] for v in violations)

    @pytest.mark.asyncio
    async def test_malformed_frame_returns_none(self):
        collector = TelemetryCollector()
        result = await collector.ingest_raw("USV-01", {"latitude": "not_a_number"})
        assert result is None


# ---------------------------------------------------------------------------
# Health monitor tests
# ---------------------------------------------------------------------------

class TestComponentTracker:

    def test_score_starts_high(self):
        defn = ComponentDef("propulsion_port", "Port Propulsion", weight=0.25, design_life_hours=5000, parameters=["port_motor_temp_c"])
        tracker = ComponentTracker(defn)
        score = tracker.score()
        # Without data, should not crash; returns something between 0 and 1
        assert 0.0 <= score <= 1.0

    def test_score_drops_with_fault(self):
        from src.core.models import FaultSeverity
        defn = ComponentDef("propulsion_port", "Port Propulsion", weight=0.25, design_life_hours=5000, parameters=["port_motor_temp_c"])
        tracker = ComponentTracker(defn)
        score_before = tracker.score()
        tracker.add_fault("TH-001", FaultSeverity.CRITICAL)
        score_after = tracker.score()
        assert score_after < score_before

    def test_health_level_mapping(self):
        defn = ComponentDef("navigation", "Nav", weight=0.15, design_life_hours=8000, parameters=[])
        tracker = ComponentTracker(defn)
        assert tracker.health_level(0.9) == ComponentHealth.NOMINAL
        assert tracker.health_level(0.75) == ComponentHealth.DEGRADED
        assert tracker.health_level(0.55) == ComponentHealth.WARNING
        assert tracker.health_level(0.30) == ComponentHealth.CRITICAL
        assert tracker.health_level(0.05) == ComponentHealth.FAILED


class TestHealthMonitor:

    @pytest.mark.asyncio
    async def test_health_assessed_after_telemetry(self):
        monitor = HealthMonitor(assessment_interval_s=0.0)  # assess every update
        monitor.register_subscriptions()

        from src.core.events import bus, Event, Topics
        from src.monitoring.telemetry import TelemetrySimulator

        sim = TelemetrySimulator("USV-01", GeoPosition(22.0, 114.0))
        collector_snapshot = None

        # Ingest several frames via event bus
        from src.monitoring.telemetry import TelemetryCollector
        collector = TelemetryCollector()
        for _ in range(5):
            raw = sim.next_frame()
            snapshot = await collector.ingest_raw("USV-01", raw)
            if snapshot:
                await bus.publish(Event(
                    topic=Topics.format(Topics.VESSEL_TELEMETRY, vessel_id="USV-01"),
                    payload=snapshot,
                    source="test",
                ))

        await asyncio.sleep(0.1)

        health = monitor.get_health("USV-01")
        assert health is not None
        assert health.vessel_id == "USV-01"
        assert 0.0 <= health.overall_score <= 1.0
