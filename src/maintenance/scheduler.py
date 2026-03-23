"""
Maintenance Scheduler – optimises the sequencing of maintenance tasks.

Optimisation Objectives:
  1. Minimise fleet downtime (priority weighting)
  2. Respect technician availability windows
  3. Batch tasks for the same vessel / port to minimise movements
  4. Defer lower-priority tasks when operational tempo is high

Algorithm: greedy priority queue with constraint checking.
Production variant: MILP or CP-SAT (OR-Tools) for large fleets.
"""

from __future__ import annotations

import heapq
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

from ..core.models import MaintenanceTask, MaintenanceWindow

logger = logging.getLogger(__name__)


@dataclass(order=True)
class _PrioritisedTask:
    priority: int
    scheduled_at: datetime
    task: MaintenanceTask = field(compare=False)


class MaintenanceScheduler:
    """
    Accepts incoming MaintenanceTask objects and produces an optimised
    maintenance schedule, respecting windows and technician capacity.
    """

    def __init__(self, max_concurrent_vessels: int = 3):
        self._max_concurrent = max_concurrent_vessels
        self._queue: List[_PrioritisedTask] = []
        self._schedule: List[MaintenanceTask] = []
        self._windows: List[MaintenanceWindow] = []
        self._technician_load: Dict[str, int] = {}  # technician_id → active task count

    def add_task(self, task: MaintenanceTask) -> None:
        scheduled_at = task.scheduled_at or datetime.utcnow() + timedelta(hours=1)
        heapq.heappush(self._queue, _PrioritisedTask(
            priority=task.priority,
            scheduled_at=scheduled_at,
            task=task,
        ))
        logger.debug("Queued task: %s (priority=%d)", task.task_id, task.priority)

    def add_window(self, window: MaintenanceWindow) -> None:
        self._windows.append(window)

    def schedule(self) -> List[MaintenanceTask]:
        """
        Process the queue and return a sorted maintenance plan.
        Tasks are greedily assigned to the earliest available window.
        """
        self._schedule = []
        in_progress_vessels: Dict[str, datetime] = {}  # vessel_id → estimated end

        tasks_copy = list(self._queue)
        heapq.heapify(tasks_copy)

        while tasks_copy:
            pt = heapq.heappop(tasks_copy)
            task = pt.task

            # Check concurrent limit per vessel
            vessel_end = in_progress_vessels.get(task.vessel_id, datetime.utcnow())
            if len([t for t in self._schedule if t.status != "completed" and t.vessel_id == task.vessel_id]) >= 2:
                # Defer – too many tasks already scheduled for this vessel
                task.scheduled_at = vessel_end + timedelta(hours=1)
                task.status = "deferred"
                self._schedule.append(task)
                continue

            # Find a suitable window
            window = self._find_window(task)
            if window:
                task.scheduled_at = window.start_dt
                # Assign first available technician
                for tech in window.available_technicians:
                    if self._technician_load.get(tech, 0) < 2:
                        task.technician_id = tech
                        self._technician_load[tech] = self._technician_load.get(tech, 0) + 1
                        break

            if task.scheduled_at:
                end_dt = task.scheduled_at + timedelta(hours=task.estimated_duration_h)
                in_progress_vessels[task.vessel_id] = end_dt

            task.status = "scheduled"
            self._schedule.append(task)

        self._schedule.sort(key=lambda t: (t.priority, t.scheduled_at or datetime.max))
        logger.info("Maintenance schedule produced: %d tasks", len(self._schedule))
        return self._schedule

    def _find_window(self, task: MaintenanceTask) -> Optional[MaintenanceWindow]:
        """Return the earliest window that covers the task's vessel and required skills."""
        now = datetime.utcnow()
        suitable = [
            w for w in self._windows
            if (w.vessel_id == task.vessel_id or not w.vessel_id)
            and w.end_dt > now
            and any(s in task.required_skills for s in w.available_technicians) or not task.required_skills
        ]
        if not suitable:
            return None
        return min(suitable, key=lambda w: w.start_dt)

    def gantt_text(self) -> str:
        """Simple ASCII Gantt chart for quick inspection."""
        lines = ["Maintenance Schedule", "=" * 60]
        for task in self._schedule:
            dt = task.scheduled_at.strftime("%m-%d %H:%M") if task.scheduled_at else "TBD"
            lines.append(
                f"{task.vessel_id:10s} | {task.component_id:20s} | {task.maintenance_type.value:12s} "
                f"| P{task.priority} | {dt} | {task.estimated_duration_h:.1f}h"
            )
        return "\n".join(lines)

    def summary(self) -> Dict:
        by_type: Dict[str, int] = {}
        by_vessel: Dict[str, int] = {}
        for t in self._schedule:
            by_type[t.maintenance_type.value] = by_type.get(t.maintenance_type.value, 0) + 1
            by_vessel[t.vessel_id] = by_vessel.get(t.vessel_id, 0) + 1
        return {
            "total_tasks":    len(self._schedule),
            "by_type":        by_type,
            "by_vessel":      by_vessel,
            "queue_remaining": len(self._queue),
        }
