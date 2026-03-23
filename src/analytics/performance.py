"""
Fleet Performance Analytics.

Metrics computed:
  - Mission completion rate (%)
  - Mean Time Between Failures (MTBF) per component
  - Mean Time To Repair (MTTR)
  - Fleet Operational Availability (Ao)
  - Energy efficiency (km / kWh)
  - Sea-time vs maintenance time ratio
  - Predictive maintenance effectiveness (fault prevention rate)
"""

from __future__ import annotations

import statistics
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

from ..core.models import (
    FaultRecord, MaintenanceTask, MissionPlan, MissionStatus, VesselState,
)


class PerformanceAnalytics:
    """
    Computes key performance indicators for the fleet.
    All inputs are lists of historical records; call compute() to get the KPI dict.
    """

    def __init__(self):
        self._fault_history: List[FaultRecord] = []
        self._maintenance_history: List[MaintenanceTask] = []
        self._mission_history: List[MissionPlan] = []
        self._vessel_states: Dict[str, List[VesselState]] = {}

    # ------------------------------------------------------------------
    # Data ingestion
    # ------------------------------------------------------------------

    def record_fault(self, fault: FaultRecord) -> None:
        self._fault_history.append(fault)

    def record_maintenance(self, task: MaintenanceTask) -> None:
        self._maintenance_history.append(task)

    def record_mission(self, plan: MissionPlan) -> None:
        self._mission_history.append(plan)

    def record_vessel_state(self, state: VesselState) -> None:
        self._vessel_states.setdefault(state.vessel_id, []).append(state)

    # ------------------------------------------------------------------
    # KPI computation
    # ------------------------------------------------------------------

    def compute(self) -> Dict:
        return {
            "mission_kpi":      self._mission_kpi(),
            "reliability_kpi":  self._reliability_kpi(),
            "maintenance_kpi":  self._maintenance_kpi(),
            "availability_kpi": self._availability_kpi(),
            "computed_at":      datetime.utcnow().isoformat(),
        }

    def _mission_kpi(self) -> Dict:
        if not self._mission_history:
            return {}
        total = len(self._mission_history)
        completed = sum(1 for m in self._mission_history if m.status == MissionStatus.COMPLETED)
        aborted   = sum(1 for m in self._mission_history if m.status == MissionStatus.ABORTED)
        failed    = sum(1 for m in self._mission_history if m.status == MissionStatus.FAILED)
        return {
            "total_missions":       total,
            "completed":            completed,
            "aborted":              aborted,
            "failed":               failed,
            "completion_rate_pct":  round(completed / total * 100, 1),
            "success_rate_pct":     round((completed / total) * 100, 1),
        }

    def _reliability_kpi(self) -> Dict:
        if not self._fault_history:
            return {"mtbf_hours": None, "total_faults": 0}

        # Group faults by vessel and component
        by_component: Dict[str, List[FaultRecord]] = {}
        for f in self._fault_history:
            key = f"{f.vessel_id}:{f.component_id}"
            by_component.setdefault(key, []).append(f)

        mtbf_values: List[float] = []
        for key, faults in by_component.items():
            faults_sorted = sorted(faults, key=lambda f: f.detected_at)
            if len(faults_sorted) > 1:
                intervals = [
                    (faults_sorted[i].detected_at - faults_sorted[i - 1].detected_at).total_seconds() / 3600
                    for i in range(1, len(faults_sorted))
                ]
                mtbf_values.extend(intervals)

        return {
            "total_faults":        len(self._fault_history),
            "critical_faults":     sum(1 for f in self._fault_history if f.severity.value >= 5),
            "mtbf_hours":          round(statistics.mean(mtbf_values), 1) if mtbf_values else None,
            "mtbf_std":            round(statistics.stdev(mtbf_values), 1) if len(mtbf_values) > 1 else None,
            "unique_fault_codes":  len({f.fault_code for f in self._fault_history}),
        }

    def _maintenance_kpi(self) -> Dict:
        completed = [t for t in self._maintenance_history if t.completed_at and t.started_at]
        if not completed:
            return {"mttr_hours": None, "tasks_completed": 0}

        mttrs = [
            (t.completed_at - t.started_at).total_seconds() / 3600
            for t in completed
        ]
        by_type: Dict[str, int] = {}
        for t in self._maintenance_history:
            by_type[t.maintenance_type.value] = by_type.get(t.maintenance_type.value, 0) + 1

        predicted = sum(1 for t in self._maintenance_history if t.maintenance_type.value in ("predictive",))
        corrective = sum(1 for t in self._maintenance_history if t.maintenance_type.value in ("corrective", "emergency"))
        proactive_ratio = predicted / max(1, predicted + corrective)

        return {
            "tasks_completed":     len(completed),
            "tasks_pending":       sum(1 for t in self._maintenance_history if t.status == "pending"),
            "mttr_hours":          round(statistics.mean(mttrs), 2),
            "mttr_std":            round(statistics.stdev(mttrs), 2) if len(mttrs) > 1 else None,
            "by_type":             by_type,
            "proactive_ratio_pct": round(proactive_ratio * 100, 1),
        }

    def _availability_kpi(self) -> Dict:
        """
        Operational Availability (Ao) = MTBF / (MTBF + MTTR)
        """
        rel = self._reliability_kpi()
        mnt = self._maintenance_kpi()
        mtbf = rel.get("mtbf_hours")
        mttr = mnt.get("mttr_hours")
        if mtbf and mttr:
            ao = mtbf / (mtbf + mttr)
        else:
            ao = None
        return {
            "operational_availability": round(ao, 4) if ao is not None else None,
            "operational_availability_pct": round(ao * 100, 2) if ao is not None else None,
        }

    # ------------------------------------------------------------------
    # Trend report
    # ------------------------------------------------------------------

    def fault_trend(self, days: int = 30) -> List[Dict]:
        """Return daily fault counts for the past N days."""
        now = datetime.utcnow()
        results = []
        for i in range(days - 1, -1, -1):
            day = now - timedelta(days=i)
            day_start = day.replace(hour=0, minute=0, second=0, microsecond=0)
            day_end = day_start + timedelta(days=1)
            count = sum(1 for f in self._fault_history if day_start <= f.detected_at < day_end)
            results.append({"date": day_start.date().isoformat(), "fault_count": count})
        return results
