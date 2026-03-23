"""
Asynchronous event bus for the USV Cluster O&M System.

Architecture:
  - Publish/Subscribe pattern with typed topics.
  - Supports both sync and async subscribers.
  - Wildcard topic matching (e.g., "vessel.*.fault").
  - Event replay buffer for late-joining subscribers.

All inter-module communication flows through this bus, ensuring loose coupling
between fleet management, monitoring, maintenance, and mission subsystems.
"""

from __future__ import annotations

import asyncio
import fnmatch
import logging
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Coroutine, Dict, List, Optional, Tuple, Union

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Event definition
# ---------------------------------------------------------------------------

@dataclass
class Event:
    """A typed, immutable message published on the event bus."""
    topic: str           # dot-separated hierarchy, e.g. "vessel.USV-01.fault"
    payload: Any
    source: str = "system"
    event_id: str = field(default_factory=lambda: f"evt-{int(time.time_ns())}")
    timestamp: datetime = field(default_factory=datetime.utcnow)
    priority: int = 5    # 1=highest, 10=lowest

    def __repr__(self) -> str:
        return f"Event(topic={self.topic!r}, source={self.source!r}, ts={self.timestamp.isoformat()})"


# Topic constants – centralised to avoid magic strings scattered in the codebase
class Topics:
    # Vessel lifecycle
    VESSEL_REGISTERED   = "vessel.registered"
    VESSEL_STATUS       = "vessel.{vessel_id}.status"
    VESSEL_TELEMETRY    = "vessel.{vessel_id}.telemetry"
    VESSEL_LOST_CONTACT = "vessel.{vessel_id}.lost_contact"

    # Health & faults
    FAULT_DETECTED      = "fault.detected.{vessel_id}"
    FAULT_RESOLVED      = "fault.resolved.{vessel_id}"
    HEALTH_UPDATED      = "health.updated.{vessel_id}"
    COMPONENT_DEGRADED  = "health.component.degraded.{vessel_id}"

    # Maintenance
    MAINTENANCE_NEEDED  = "maintenance.needed.{vessel_id}"
    MAINTENANCE_STARTED = "maintenance.started.{vessel_id}"
    MAINTENANCE_DONE    = "maintenance.done.{vessel_id}"
    RUL_THRESHOLD       = "maintenance.rul.threshold.{vessel_id}"

    # Mission
    MISSION_CREATED    = "mission.created"
    MISSION_STARTED    = "mission.started.{mission_id}"
    MISSION_PROGRESS   = "mission.progress.{mission_id}"
    MISSION_COMPLETED  = "mission.completed.{mission_id}"
    MISSION_ABORTED    = "mission.aborted.{mission_id}"
    WAYPOINT_REACHED   = "mission.waypoint.{mission_id}"

    # Fleet
    FLEET_STATUS       = "fleet.status"
    FLEET_ALERT        = "fleet.alert"
    FORMATION_CHANGED  = "fleet.formation.changed"

    # Communication
    COMM_LINK_DEGRADED = "comm.link.degraded.{vessel_id}"
    COMM_LINK_RESTORED = "comm.link.restored.{vessel_id}"
    MESH_TOPOLOGY      = "comm.mesh.topology"

    # Digital Twin
    TWIN_SYNC          = "twin.sync.{vessel_id}"
    TWIN_PREDICTION    = "twin.prediction.{vessel_id}"
    TWIN_DIVERGENCE    = "twin.divergence.{vessel_id}"

    @staticmethod
    def format(template: str, **kwargs) -> str:
        return template.format(**kwargs)


# ---------------------------------------------------------------------------
# Subscriber type
# ---------------------------------------------------------------------------

Handler = Union[
    Callable[[Event], None],
    Callable[[Event], Coroutine],
]


@dataclass
class Subscription:
    sub_id: str
    topic_pattern: str      # may contain '*' wildcards
    handler: Handler
    priority_filter: Optional[int] = None   # only receive events of this priority or higher
    is_async: bool = False


# ---------------------------------------------------------------------------
# Event Bus
# ---------------------------------------------------------------------------

class EventBus:
    """
    Central publish-subscribe event bus.

    Usage
    -----
    bus = EventBus(replay_buffer_size=200)

    # Subscribe
    bus.subscribe("vessel.*.fault.*", my_handler)
    bus.subscribe_async("fleet.alert", async_alert_handler)

    # Publish
    await bus.publish(Event(topic="fault.detected.USV-01", payload=fault_record))
    """

    def __init__(self, replay_buffer_size: int = 500):
        self._subscriptions: Dict[str, List[Subscription]] = defaultdict(list)
        self._replay_buffer: deque[Event] = deque(maxlen=replay_buffer_size)
        self._lock = asyncio.Lock()
        self._stats: Dict[str, int] = defaultdict(int)
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    # ------------------------------------------------------------------
    # Subscription management
    # ------------------------------------------------------------------

    def subscribe(
        self,
        topic_pattern: str,
        handler: Handler,
        sub_id: Optional[str] = None,
        priority_filter: Optional[int] = None,
    ) -> str:
        sub_id = sub_id or f"sub-{int(time.time_ns())}"
        sub = Subscription(
            sub_id=sub_id,
            topic_pattern=topic_pattern,
            handler=handler,
            priority_filter=priority_filter,
            is_async=asyncio.iscoroutinefunction(handler),
        )
        self._subscriptions[topic_pattern].append(sub)
        logger.debug("Subscribed %s → %s", sub_id, topic_pattern)
        return sub_id

    def subscribe_async(
        self,
        topic_pattern: str,
        handler: Callable[[Event], Coroutine],
        sub_id: Optional[str] = None,
        priority_filter: Optional[int] = None,
    ) -> str:
        return self.subscribe(topic_pattern, handler, sub_id, priority_filter)

    def unsubscribe(self, sub_id: str) -> bool:
        for pattern, subs in self._subscriptions.items():
            before = len(subs)
            self._subscriptions[pattern] = [s for s in subs if s.sub_id != sub_id]
            if len(self._subscriptions[pattern]) < before:
                logger.debug("Unsubscribed %s", sub_id)
                return True
        return False

    # ------------------------------------------------------------------
    # Publishing
    # ------------------------------------------------------------------

    async def publish(self, event: Event) -> int:
        """Publish an event; returns the number of handlers invoked."""
        self._replay_buffer.append(event)
        self._stats[event.topic] += 1
        matched = self._find_subscribers(event.topic)
        count = 0
        for sub in matched:
            if sub.priority_filter and event.priority > sub.priority_filter:
                continue
            try:
                if sub.is_async:
                    await sub.handler(event)
                else:
                    sub.handler(event)
                count += 1
            except Exception:
                logger.exception("Handler %s raised for event %s", sub.sub_id, event.topic)
        if count == 0 and matched:
            logger.debug("Event %s had %d matches but all were filtered", event.topic, len(matched))
        return count

    def publish_sync(self, event: Event) -> None:
        """Fire-and-forget publish from synchronous context."""
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                asyncio.ensure_future(self.publish(event))
            else:
                loop.run_until_complete(self.publish(event))
        except RuntimeError:
            loop = asyncio.new_event_loop()
            loop.run_until_complete(self.publish(event))

    # ------------------------------------------------------------------
    # Replay
    # ------------------------------------------------------------------

    async def replay(self, topic_pattern: str, handler: Handler) -> int:
        """Deliver buffered events matching a pattern to a new handler."""
        count = 0
        for event in list(self._replay_buffer):
            if fnmatch.fnmatch(event.topic, topic_pattern):
                try:
                    if asyncio.iscoroutinefunction(handler):
                        await handler(event)
                    else:
                        handler(event)
                    count += 1
                except Exception:
                    logger.exception("Replay handler raised for %s", event.topic)
        return count

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _find_subscribers(self, topic: str) -> List[Subscription]:
        result = []
        for pattern, subs in self._subscriptions.items():
            if fnmatch.fnmatch(topic, pattern):
                result.extend(subs)
        return result

    # ------------------------------------------------------------------
    # Observability
    # ------------------------------------------------------------------

    def stats(self) -> Dict[str, int]:
        return dict(self._stats)

    def subscriber_count(self) -> int:
        return sum(len(subs) for subs in self._subscriptions.values())

    def buffer_snapshot(self) -> List[Event]:
        return list(self._replay_buffer)


# ---------------------------------------------------------------------------
# Global bus singleton (modules import this)
# ---------------------------------------------------------------------------

bus = EventBus(replay_buffer_size=1000)
