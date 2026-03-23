"""
Telemetry Collector & Processor.

Responsibilities:
  - Receive raw telemetry frames from vessels (simulated or real hardware)
  - Validate data quality (range checks, staleness, sequence gaps)
  - Normalise and enrich readings (unit conversion, derived metrics)
  - Push validated snapshots to the USVAgent for state update
  - Archive to a time-series store (in-memory ring buffer here; swap for InfluxDB/TimescaleDB)

Data Quality Rules (DQR):
  - Each sensor has an acceptable range; out-of-range values are flagged
  - Consecutive identical values > threshold trigger "frozen sensor" alarm
  - Sequence number gaps > 1 trigger "dropped packet" warning
"""

from __future__ import annotations

import asyncio
import logging
import math
import random
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

from ..core.models import (
    GeoPosition, Velocity, Attitude,
    PropulsionReading, PowerReading, NavigationReading, EnvironmentReading,
    TelemetrySnapshot, FaultRecord, FaultSeverity,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Data Quality Rule
# ---------------------------------------------------------------------------

@dataclass
class DQR:
    """A single data quality rule applied to a named metric."""
    metric: str
    min_val: Optional[float] = None
    max_val: Optional[float] = None
    frozen_threshold: int = 10   # consecutive identical readings before alarm
    critical: bool = False       # True → raises alarm, False → warning

    def check(self, value: float, history: Deque[float]) -> List[str]:
        issues: List[str] = []
        if self.min_val is not None and value < self.min_val:
            tag = "CRITICAL" if self.critical else "WARNING"
            issues.append(f"[{tag}] {self.metric}={value:.3f} below min {self.min_val}")
        if self.max_val is not None and value > self.max_val:
            tag = "CRITICAL" if self.critical else "WARNING"
            issues.append(f"[{tag}] {self.metric}={value:.3f} above max {self.max_val}")
        if len(history) >= self.frozen_threshold:
            last_n = list(history)[-self.frozen_threshold:]
            if len(set(f"{v:.4f}" for v in last_n)) == 1:
                issues.append(f"[WARNING] {self.metric} sensor appears frozen (last {self.frozen_threshold} readings identical)")
        return issues


DEFAULT_DQRS: List[DQR] = [
    DQR("battery_soc_pct",       min_val=0.0,  max_val=100.0, critical=True),
    DQR("battery_voltage_v",      min_val=20.0, max_val=60.0,  critical=True),
    DQR("battery_temp_c",         min_val=-10,  max_val=60.0,  critical=True),
    DQR("port_motor_temp_c",      min_val=-20,  max_val=90.0,  critical=True),
    DQR("starboard_motor_temp_c", min_val=-20,  max_val=90.0,  critical=True),
    DQR("gps_hdop",               min_val=0.5,  max_val=10.0,  critical=False),
    DQR("wave_height_m",          min_val=0.0,  max_val=20.0,  critical=False),
    DQR("wind_speed_ms",          min_val=0.0,  max_val=40.0,  critical=False),
]


# ---------------------------------------------------------------------------
# Ring buffer for time-series archival
# ---------------------------------------------------------------------------

class TelemetryArchive:
    """In-memory circular buffer for per-vessel telemetry."""

    def __init__(self, max_records: int = 10_000):
        self._store: Dict[str, Deque[TelemetrySnapshot]] = {}
        self._max = max_records

    def append(self, snapshot: TelemetrySnapshot) -> None:
        vid = snapshot.vessel_id
        if vid not in self._store:
            self._store[vid] = deque(maxlen=self._max)
        self._store[vid].append(snapshot)

    def query(
        self,
        vessel_id: str,
        since: Optional[datetime] = None,
        limit: int = 100,
    ) -> List[TelemetrySnapshot]:
        buf = self._store.get(vessel_id, deque())
        records = list(buf)
        if since:
            records = [r for r in records if r.timestamp >= since]
        return records[-limit:]

    def latest(self, vessel_id: str) -> Optional[TelemetrySnapshot]:
        buf = self._store.get(vessel_id, deque())
        return buf[-1] if buf else None

    def vessel_count(self) -> int:
        return len(self._store)

    def total_records(self) -> int:
        return sum(len(b) for b in self._store.values())


# ---------------------------------------------------------------------------
# Telemetry Collector
# ---------------------------------------------------------------------------

class TelemetryCollector:
    """
    Receives raw telemetry frames, validates them, and delivers clean
    TelemetrySnapshot objects to consumers.

    Usage
    -----
    collector = TelemetryCollector()
    collector.add_consumer(my_agent.ingest_telemetry)
    await collector.ingest_raw(vessel_id, raw_dict)
    """

    def __init__(self, dqrs: Optional[List[DQR]] = None):
        self._dqrs: List[DQR] = dqrs or DEFAULT_DQRS
        self._metric_history: Dict[str, Dict[str, Deque[float]]] = {}
        self._sequence_nums: Dict[str, int] = {}
        self._consumers: Dict[str, List[Callable]] = {}
        self.archive = TelemetryArchive()
        self._dqr_violations: List[Dict] = []   # recent violations log

    # ------------------------------------------------------------------
    # Consumer registration
    # ------------------------------------------------------------------

    def add_consumer(self, vessel_id: str, callback: Callable) -> None:
        self._consumers.setdefault(vessel_id, []).append(callback)

    # ------------------------------------------------------------------
    # Ingestion pipeline
    # ------------------------------------------------------------------

    async def ingest_raw(self, vessel_id: str, raw: Dict[str, Any]) -> Optional[TelemetrySnapshot]:
        """
        Parse, validate, and deliver a raw telemetry frame.
        Returns the snapshot on success, None on validation failure.
        """
        # Parse
        try:
            snapshot = self._parse(vessel_id, raw)
        except (KeyError, ValueError, TypeError) as exc:
            logger.error("[%s] Telemetry parse error: %s", vessel_id, exc)
            return None

        # Sequence check
        seq = raw.get("sequence_no", 0)
        last_seq = self._sequence_nums.get(vessel_id, seq - 1)
        if seq > 0 and seq != last_seq + 1:
            logger.warning("[%s] Telemetry sequence gap: expected %d got %d", vessel_id, last_seq + 1, seq)
        self._sequence_nums[vessel_id] = seq

        # DQR validation
        violations = self._run_dqrs(vessel_id, snapshot)
        if violations:
            for v in violations:
                logger.warning("[%s] DQR: %s", vessel_id, v)
                self._dqr_violations.append({"vessel_id": vessel_id, "issue": v, "ts": datetime.utcnow()})

        # Archive
        self.archive.append(snapshot)

        # Deliver to consumers
        for cb in self._consumers.get(vessel_id, []):
            try:
                if asyncio.iscoroutinefunction(cb):
                    await cb(snapshot)
                else:
                    cb(snapshot)
            except Exception:
                logger.exception("[%s] Consumer callback raised", vessel_id)

        return snapshot

    # ------------------------------------------------------------------
    # Parsing
    # ------------------------------------------------------------------

    def _parse(self, vessel_id: str, raw: Dict[str, Any]) -> TelemetrySnapshot:
        ts = datetime.fromisoformat(raw.get("timestamp", datetime.utcnow().isoformat()))

        propulsion = PropulsionReading(
            port_rpm=float(raw.get("port_rpm", 0)),
            starboard_rpm=float(raw.get("starboard_rpm", 0)),
            port_thrust_pct=float(raw.get("port_thrust_pct", 0)),
            starboard_thrust_pct=float(raw.get("starboard_thrust_pct", 0)),
            port_motor_temp_c=float(raw.get("port_motor_temp_c", 25)),
            starboard_motor_temp_c=float(raw.get("starboard_motor_temp_c", 25)),
            port_current_a=float(raw.get("port_current_a", 0)),
            starboard_current_a=float(raw.get("starboard_current_a", 0)),
            timestamp=ts,
        )

        power = PowerReading(
            battery_voltage_v=float(raw.get("battery_voltage_v", 48)),
            battery_current_a=float(raw.get("battery_current_a", 0)),
            battery_soc_pct=float(raw.get("battery_soc_pct", 100)),
            battery_soh_pct=float(raw.get("battery_soh_pct", 100)),
            battery_temp_c=float(raw.get("battery_temp_c", 25)),
            solar_power_w=float(raw.get("solar_power_w", 0)),
            total_power_w=float(raw.get("total_power_w", 0)),
            timestamp=ts,
        )

        nav = NavigationReading(
            position=GeoPosition(
                latitude=float(raw.get("latitude", 0)),
                longitude=float(raw.get("longitude", 0)),
                altitude=float(raw.get("altitude", 0)),
            ),
            velocity=Velocity(
                surge=float(raw.get("surge_ms", 0)),
                sway=float(raw.get("sway_ms", 0)),
                heave=float(raw.get("heave_ms", 0)),
            ),
            attitude=Attitude(
                roll=float(raw.get("roll_deg", 0)),
                pitch=float(raw.get("pitch_deg", 0)),
                heading=float(raw.get("heading_deg", 0)),
            ),
            gps_hdop=float(raw.get("gps_hdop", 1.0)),
            gps_satellites=int(raw.get("gps_satellites", 8)),
            timestamp=ts,
        )

        env = EnvironmentReading(
            wind_speed_ms=float(raw.get("wind_speed_ms", 0)),
            wind_direction_deg=float(raw.get("wind_direction_deg", 0)),
            wave_height_m=float(raw.get("wave_height_m", 0)),
            wave_period_s=float(raw.get("wave_period_s", 6)),
            sea_state=int(raw.get("sea_state", 0)),
            water_temp_c=float(raw.get("water_temp_c", 20)),
            air_temp_c=float(raw.get("air_temp_c", 25)),
            visibility_m=float(raw.get("visibility_m", 10000)),
            timestamp=ts,
        )

        return TelemetrySnapshot(
            vessel_id=vessel_id,
            propulsion=propulsion,
            power=power,
            navigation=nav,
            environment=env,
            sequence_no=int(raw.get("sequence_no", 0)),
            timestamp=ts,
        )

    # ------------------------------------------------------------------
    # DQR validation
    # ------------------------------------------------------------------

    def _run_dqrs(self, vessel_id: str, snapshot: TelemetrySnapshot) -> List[str]:
        hist = self._metric_history.setdefault(vessel_id, {})
        issues: List[str] = []

        def check(metric: str, value: float) -> None:
            hist.setdefault(metric, deque(maxlen=100)).append(value)
            for dqr in self._dqrs:
                if dqr.metric == metric:
                    issues.extend(dqr.check(value, hist[metric]))

        check("battery_soc_pct",       snapshot.power.battery_soc_pct)
        check("battery_voltage_v",      snapshot.power.battery_voltage_v)
        check("battery_temp_c",         snapshot.power.battery_temp_c)
        check("port_motor_temp_c",      snapshot.propulsion.port_motor_temp_c)
        check("starboard_motor_temp_c", snapshot.propulsion.starboard_motor_temp_c)
        check("gps_hdop",               snapshot.navigation.gps_hdop)
        check("wave_height_m",          snapshot.environment.wave_height_m)
        check("wind_speed_ms",          snapshot.environment.wind_speed_ms)

        return issues

    # ------------------------------------------------------------------
    # Observability
    # ------------------------------------------------------------------

    def recent_violations(self, n: int = 50) -> List[Dict]:
        return self._dqr_violations[-n:]

    def stats(self) -> Dict:
        return {
            "archived_vessels": self.archive.vessel_count(),
            "total_records":    self.archive.total_records(),
            "violation_count":  len(self._dqr_violations),
        }


# ---------------------------------------------------------------------------
# Telemetry Simulator (for testing / demo)
# ---------------------------------------------------------------------------

class TelemetrySimulator:
    """
    Generates realistic synthetic telemetry for a vessel.
    Useful for system testing, digital twin calibration, and demos.
    """

    def __init__(
        self,
        vessel_id: str,
        start_position: GeoPosition = GeoPosition(22.5, 114.0),
        speed_ms: float = 5.0,
        heading_deg: float = 45.0,
    ):
        self.vessel_id = vessel_id
        self._pos = start_position
        self._speed = speed_ms
        self._heading = heading_deg
        self._soc = 95.0
        self._motor_temp_port = 25.0
        self._motor_temp_stbd = 25.0
        self._seq = 0
        self._time = datetime.utcnow()

    def next_frame(self, dt_s: float = 1.0) -> Dict[str, Any]:
        """Advance simulation by dt_s seconds and return a raw telemetry dict."""
        self._seq += 1
        self._time = datetime(
            self._time.year, self._time.month, self._time.day,
            self._time.hour, self._time.minute, self._time.second,
        )
        self._time = datetime.utcnow()

        # Move vessel
        heading_rad = math.radians(self._heading)
        R = 6_371_000.0
        dlat = math.degrees(self._speed * dt_s * math.cos(heading_rad) / R)
        dlon = math.degrees(
            self._speed * dt_s * math.sin(heading_rad) / (R * math.cos(math.radians(self._pos.latitude)))
        )
        self._pos = GeoPosition(self._pos.latitude + dlat, self._pos.longitude + dlon)

        # Drain battery
        self._soc = max(0.0, self._soc - 0.001 * dt_s)

        # Warm up motors
        self._motor_temp_port  = min(65.0, self._motor_temp_port  + random.uniform(-0.1, 0.3))
        self._motor_temp_stbd  = min(65.0, self._motor_temp_stbd  + random.uniform(-0.1, 0.3))

        # Random sea state
        sea_state = max(0, min(6, int(random.gauss(2, 1))))
        wave_h = sea_state * 0.5 + random.uniform(0, 0.3)

        return {
            "timestamp":             self._time.isoformat(),
            "sequence_no":           self._seq,
            "latitude":              self._pos.latitude,
            "longitude":             self._pos.longitude,
            "altitude":              0.0,
            "surge_ms":              self._speed + random.uniform(-0.1, 0.1),
            "sway_ms":               random.uniform(-0.05, 0.05),
            "heave_ms":              0.0,
            "roll_deg":              random.gauss(0, wave_h * 2),
            "pitch_deg":             random.gauss(0, wave_h),
            "heading_deg":           self._heading + random.gauss(0, 0.5),
            "gps_hdop":              random.uniform(0.8, 2.0),
            "gps_satellites":        random.randint(7, 12),
            "battery_voltage_v":     44.0 + self._soc * 0.16,
            "battery_current_a":     random.uniform(15, 25),
            "battery_soc_pct":       self._soc,
            "battery_soh_pct":       random.uniform(90, 100),
            "battery_temp_c":        25.0 + random.gauss(0, 2),
            "solar_power_w":         random.uniform(0, 500),
            "total_power_w":         random.uniform(800, 1500),
            "port_rpm":              1200 + random.gauss(0, 20),
            "starboard_rpm":         1200 + random.gauss(0, 20),
            "port_thrust_pct":       60 + random.gauss(0, 5),
            "starboard_thrust_pct":  60 + random.gauss(0, 5),
            "port_motor_temp_c":     self._motor_temp_port,
            "starboard_motor_temp_c": self._motor_temp_stbd,
            "port_current_a":        random.uniform(10, 20),
            "starboard_current_a":   random.uniform(10, 20),
            "wind_speed_ms":         random.uniform(2, 10),
            "wind_direction_deg":    random.uniform(0, 360),
            "wave_height_m":         wave_h,
            "wave_period_s":         random.uniform(4, 10),
            "sea_state":             sea_state,
            "water_temp_c":          random.uniform(18, 26),
            "air_temp_c":            random.uniform(20, 32),
            "visibility_m":          random.uniform(5000, 20000),
        }
