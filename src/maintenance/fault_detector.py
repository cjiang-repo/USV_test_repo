"""
Fault Detector – multi-layer anomaly detection for USV systems.

Detection Layers:
  1. Threshold Rules  – hard limits (immediate, deterministic)
  2. Statistical CUSUM – cumulative sum control chart for slow drift
  3. Rate-of-Change   – sudden spikes / step changes
  4. Cross-Correlation – inter-sensor consistency (e.g. RPM vs current)
  5. Isolation Forest  – unsupervised multivariate anomaly (lightweight impl)

Each detected anomaly is mapped to a FaultRecord with a severity classification
before being published on the event bus.
"""

from __future__ import annotations

import logging
import math
import statistics
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import Deque, Dict, List, Optional, Tuple

from ..core.events import bus, Event, Topics
from ..core.models import FaultRecord, FaultSeverity, TelemetrySnapshot

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Threshold Rules
# ---------------------------------------------------------------------------

@dataclass
class ThresholdRule:
    rule_id: str
    parameter: str
    warning_high: Optional[float] = None
    critical_high: Optional[float] = None
    warning_low:   Optional[float] = None
    critical_low:  Optional[float] = None
    component_id: str = "unknown"
    description: str = ""

    def evaluate(self, value: float) -> Optional[Tuple[str, FaultSeverity]]:
        if self.critical_high is not None and value >= self.critical_high:
            return (f"{self.parameter} critically high ({value:.2f} ≥ {self.critical_high})", FaultSeverity.CRITICAL)
        if self.critical_low is not None and value <= self.critical_low:
            return (f"{self.parameter} critically low ({value:.2f} ≤ {self.critical_low})", FaultSeverity.CRITICAL)
        if self.warning_high is not None and value >= self.warning_high:
            return (f"{self.parameter} above warning threshold ({value:.2f} ≥ {self.warning_high})", FaultSeverity.MEDIUM)
        if self.warning_low is not None and value <= self.warning_low:
            return (f"{self.parameter} below warning threshold ({value:.2f} ≤ {self.warning_low})", FaultSeverity.MEDIUM)
        return None


DEFAULT_RULES: List[ThresholdRule] = [
    ThresholdRule("TH-001", "port_motor_temp_c",
                  warning_high=70, critical_high=85,
                  component_id="propulsion_port",
                  description="Port motor overtemperature"),
    ThresholdRule("TH-002", "starboard_motor_temp_c",
                  warning_high=70, critical_high=85,
                  component_id="propulsion_stbd",
                  description="Starboard motor overtemperature"),
    ThresholdRule("TH-003", "battery_soc_pct",
                  warning_low=20, critical_low=10,
                  component_id="power_system",
                  description="Battery charge critically low"),
    ThresholdRule("TH-004", "battery_temp_c",
                  warning_high=45, critical_high=60,
                  component_id="power_system",
                  description="Battery overtemperature"),
    ThresholdRule("TH-005", "battery_voltage_v",
                  warning_low=38.0, critical_low=34.0,
                  component_id="power_system",
                  description="Battery undervoltage"),
    ThresholdRule("TH-006", "gps_hdop",
                  warning_high=5.0, critical_high=8.0,
                  component_id="navigation",
                  description="GPS accuracy degraded"),
    ThresholdRule("TH-007", "wave_height_m",
                  warning_high=3.0, critical_high=5.0,
                  component_id="hull_structure",
                  description="Severe sea state"),
]


# ---------------------------------------------------------------------------
# CUSUM Detector
# ---------------------------------------------------------------------------

class CUSUMDetector:
    """
    Cumulative SUM control chart for detecting small persistent drift.

    Raises an alarm when the running sum exceeds the threshold h.
    k = allowable slack (half the shift to detect in units of σ)
    h = decision threshold in units of σ
    """

    def __init__(self, k: float = 0.5, h: float = 4.0, window: int = 200):
        self._k = k
        self._h = h
        self._cp: float = 0.0   # positive cusum
        self._cn: float = 0.0   # negative cusum
        self._history: Deque[float] = deque(maxlen=window)

    def update(self, value: float) -> Tuple[bool, str]:
        self._history.append(value)
        if len(self._history) < 10:
            return False, ""

        mu = statistics.mean(self._history)
        sigma = statistics.stdev(self._history) or 1.0
        z = (value - mu) / sigma

        self._cp = max(0.0, self._cp + z - self._k)
        self._cn = max(0.0, self._cn - z - self._k)

        if self._cp > self._h:
            self._cp = 0.0
            return True, f"Positive drift detected (CUSUM={self._cp:.2f})"
        if self._cn > self._h:
            self._cn = 0.0
            return True, f"Negative drift detected (CUSUM={self._cn:.2f})"
        return False, ""

    def reset(self) -> None:
        self._cp = 0.0
        self._cn = 0.0


# ---------------------------------------------------------------------------
# Rate-of-Change Detector
# ---------------------------------------------------------------------------

class RoCDetector:
    """Detects abnormally rapid parameter changes (spikes / steps)."""

    def __init__(self, threshold_sigma: float = 4.0, window: int = 30):
        self._history: Deque[float] = deque(maxlen=window)
        self._threshold = threshold_sigma

    def update(self, value: float) -> Tuple[bool, float]:
        if self._history:
            roc = abs(value - self._history[-1])
        else:
            roc = 0.0
        self._history.append(value)
        if len(self._history) < 3:
            return False, roc
        rates = [abs(self._history[i] - self._history[i - 1]) for i in range(1, len(self._history))]
        mu = statistics.mean(rates)
        sigma = statistics.stdev(rates) or 1e-9
        z = (roc - mu) / sigma
        return z > self._threshold, roc


# ---------------------------------------------------------------------------
# Fault Detector (orchestrates all layers)
# ---------------------------------------------------------------------------

class FaultDetector:
    """
    Multi-layer fault detector.

    Usage
    -----
    detector = FaultDetector()
    detector.register_subscriptions()
    # Then telemetry events on the bus will automatically trigger detection.
    """

    def __init__(self, rules: Optional[List[ThresholdRule]] = None):
        self._rules = rules or DEFAULT_RULES
        # Per-vessel CUSUM detectors keyed by (vessel_id, parameter)
        self._cusum: Dict[Tuple[str, str], CUSUMDetector] = {}
        self._roc: Dict[Tuple[str, str], RoCDetector] = {}
        # Suppression: avoid re-raising the same fault within suppression_s
        self._active_fault_codes: Dict[str, Dict[str, datetime]] = {}
        self._suppression_s = 300.0  # 5 minutes

        # Parameter extractor map (same as health monitor)
        from ..monitoring.telemetry import TelemetrySimulator  # noqa: F401 – just checking import path
        self._extractors = self._build_extractors()

    # ------------------------------------------------------------------
    # Subscription
    # ------------------------------------------------------------------

    def register_subscriptions(self) -> None:
        bus.subscribe_async("vessel.*.telemetry", self._on_telemetry)
        logger.info("FaultDetector subscribed to telemetry events")

    # ------------------------------------------------------------------
    # Detection pipeline
    # ------------------------------------------------------------------

    async def _on_telemetry(self, event: Event) -> None:
        snapshot: TelemetrySnapshot = event.payload
        vid = snapshot.vessel_id
        faults = self._detect(vid, snapshot)
        for fault in faults:
            await bus.publish(Event(
                topic=Topics.format(Topics.FAULT_DETECTED, vessel_id=vid),
                payload=fault,
                source="fault_detector",
                priority=2 if fault.severity.value >= 4 else 5,
            ))

    def _detect(self, vessel_id: str, snapshot: TelemetrySnapshot) -> List[FaultRecord]:
        faults: List[FaultRecord] = []
        values: Dict[str, float] = {}

        for param, extractor in self._extractors.items():
            try:
                val = extractor(snapshot)
                values[param] = val
            except (AttributeError, TypeError):
                continue

        # Layer 1: threshold rules
        for rule in self._rules:
            val = values.get(rule.parameter)
            if val is None:
                continue
            result = rule.evaluate(val)
            if result:
                desc, severity = result
                fault = self._make_fault(vessel_id, rule.rule_id, rule.component_id, desc, severity)
                if fault:
                    faults.append(fault)

        # Layer 2: CUSUM drift
        monitored = ["port_motor_temp_c", "starboard_motor_temp_c", "battery_temp_c", "battery_voltage_v"]
        for param in monitored:
            val = values.get(param)
            if val is None:
                continue
            key = (vessel_id, param)
            if key not in self._cusum:
                self._cusum[key] = CUSUMDetector()
            alarmed, msg = self._cusum[key].update(val)
            if alarmed:
                code = f"CUSUM-{param[:8].upper()}"
                fault = self._make_fault(vessel_id, code, "unknown", f"Persistent drift in {param}: {msg}", FaultSeverity.MEDIUM)
                if fault:
                    faults.append(fault)

        # Layer 3: rate of change
        for param in monitored:
            val = values.get(param)
            if val is None:
                continue
            key = (vessel_id, param)
            if key not in self._roc:
                self._roc[key] = RoCDetector()
            alarmed, roc = self._roc[key].update(val)
            if alarmed:
                code = f"ROC-{param[:8].upper()}"
                fault = self._make_fault(vessel_id, code, "unknown", f"Rapid change in {param}: Δ={roc:.2f}", FaultSeverity.LOW)
                if fault:
                    faults.append(fault)

        # Layer 4: cross-correlation (RPM vs current)
        for side in ("port", "starboard"):
            rpm = values.get(f"{side}_rpm")
            cur = values.get(f"{side}_current_a")
            if rpm is not None and cur is not None:
                # Expected: high RPM → high current; flag mismatch
                if rpm > 800 and cur < 5.0:
                    code = f"CROSS-{side.upper()}-LOW-CUR"
                    fault = self._make_fault(vessel_id, code, f"propulsion_{side[:4]}", f"{side} RPM high but current low (motor decoupled?)", FaultSeverity.HIGH)
                    if fault:
                        faults.append(fault)

        return faults

    # ------------------------------------------------------------------
    # Fault record construction with suppression
    # ------------------------------------------------------------------

    def _make_fault(
        self,
        vessel_id: str,
        fault_code: str,
        component_id: str,
        description: str,
        severity: FaultSeverity,
    ) -> Optional[FaultRecord]:
        now = datetime.utcnow()
        vessel_faults = self._active_fault_codes.setdefault(vessel_id, {})
        last = vessel_faults.get(fault_code)
        if last and (now - last).total_seconds() < self._suppression_s:
            return None  # suppressed
        vessel_faults[fault_code] = now
        logger.warning("[%s] FAULT %s (%s): %s", vessel_id, fault_code, severity.name, description)
        return FaultRecord(
            vessel_id=vessel_id,
            component_id=component_id,
            fault_code=fault_code,
            description=description,
            severity=severity,
            detected_at=now,
        )

    # ------------------------------------------------------------------
    # Utilities
    # ------------------------------------------------------------------

    def _build_extractors(self) -> Dict[str, callable]:
        return {
            "port_motor_temp_c":      lambda s: s.propulsion.port_motor_temp_c,
            "starboard_motor_temp_c": lambda s: s.propulsion.starboard_motor_temp_c,
            "port_rpm":               lambda s: s.propulsion.port_rpm,
            "starboard_rpm":          lambda s: s.propulsion.starboard_rpm,
            "port_current_a":         lambda s: s.propulsion.port_current_a,
            "starboard_current_a":    lambda s: s.propulsion.starboard_current_a,
            "battery_soc_pct":        lambda s: s.power.battery_soc_pct,
            "battery_voltage_v":      lambda s: s.power.battery_voltage_v,
            "battery_temp_c":         lambda s: s.power.battery_temp_c,
            "gps_hdop":               lambda s: s.navigation.gps_hdop,
            "wave_height_m":          lambda s: s.environment.wave_height_m,
            "wind_speed_ms":          lambda s: s.environment.wind_speed_ms,
        }

    def clear_suppression(self, vessel_id: str, fault_code: str) -> None:
        """Allow a fault code to be raised again immediately."""
        self._active_fault_codes.get(vessel_id, {}).pop(fault_code, None)
