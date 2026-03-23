"""
Formation control for USV clusters.

Supported formations:
  - Line       (单列纵队)
  - Column     (横列队形)
  - Wedge      (楔形队形)
  - Diamond    (菱形队形)
  - Circle     (环形队形)
  - Custom     (自定义队形)

All formations are expressed as relative offsets from the formation leader.
Offsets are in the ENU (East-North-Up) body frame of the leader.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import Dict, List, Optional, Tuple

from ..core.models import GeoPosition


class FormationType(Enum):
    LINE    = "line"
    COLUMN  = "column"
    WEDGE   = "wedge"
    DIAMOND = "diamond"
    CIRCLE  = "circle"
    CUSTOM  = "custom"


@dataclass(frozen=True)
class RelativeOffset:
    """Offset from the leader in meters (ahead +, right +, up +)."""
    ahead_m: float   # positive = ahead of leader
    right_m: float   # positive = to leader's starboard
    up_m: float = 0.0


@dataclass
class FormationSlot:
    slot_id: int
    offset: RelativeOffset
    vessel_id: Optional[str] = None   # None = unassigned


class Formation:
    """Describes a fleet formation and computes absolute waypoints."""

    def __init__(self, formation_type: FormationType, spacing_m: float = 100.0):
        self.formation_type = formation_type
        self.spacing_m = spacing_m
        self.slots: List[FormationSlot] = []

    @classmethod
    def line(cls, n: int, spacing_m: float = 100.0) -> "Formation":
        """Ships in a single line astern of the leader."""
        f = cls(FormationType.LINE, spacing_m)
        for i in range(n):
            f.slots.append(FormationSlot(i, RelativeOffset(ahead_m=-i * spacing_m, right_m=0.0)))
        return f

    @classmethod
    def column(cls, n: int, spacing_m: float = 100.0) -> "Formation":
        """Ships in a line abreast of the leader."""
        f = cls(FormationType.COLUMN, spacing_m)
        half = (n - 1) / 2.0
        for i in range(n):
            f.slots.append(FormationSlot(i, RelativeOffset(ahead_m=0.0, right_m=(i - half) * spacing_m)))
        return f

    @classmethod
    def wedge(cls, n: int, spacing_m: float = 100.0) -> "Formation":
        """V-shape with leader at the apex."""
        f = cls(FormationType.WEDGE, spacing_m)
        f.slots.append(FormationSlot(0, RelativeOffset(0.0, 0.0)))  # leader slot
        for i in range(1, n):
            side = 1 if i % 2 == 1 else -1
            row = (i + 1) // 2
            f.slots.append(FormationSlot(i, RelativeOffset(ahead_m=-row * spacing_m, right_m=side * row * spacing_m)))
        return f

    @classmethod
    def diamond(cls, n: int = 4, spacing_m: float = 100.0) -> "Formation":
        """Classic 4-vessel diamond formation."""
        offsets = [
            RelativeOffset(0.0, 0.0),           # front
            RelativeOffset(-spacing_m, -spacing_m),  # left
            RelativeOffset(-spacing_m, spacing_m),   # right
            RelativeOffset(-2 * spacing_m, 0.0),     # rear
        ]
        f = cls(FormationType.DIAMOND, spacing_m)
        for i, o in enumerate(offsets[:n]):
            f.slots.append(FormationSlot(i, o))
        return f

    @classmethod
    def circle(cls, n: int, radius_m: float = 200.0) -> "Formation":
        """Vessels evenly spaced on a circle around the centre."""
        f = cls(FormationType.CIRCLE, radius_m)
        for i in range(n):
            angle = 2 * math.pi * i / n
            f.slots.append(FormationSlot(
                i,
                RelativeOffset(ahead_m=radius_m * math.cos(angle), right_m=radius_m * math.sin(angle)),
            ))
        return f

    # ------------------------------------------------------------------
    # Assignment
    # ------------------------------------------------------------------

    def assign(self, vessel_ids: List[str]) -> Dict[str, int]:
        """Assign vessels to slots. Returns {vessel_id: slot_id}."""
        assignments: Dict[str, int] = {}
        unassigned_slots = [s for s in self.slots if s.vessel_id is None]
        for vid, slot in zip(vessel_ids, unassigned_slots):
            slot.vessel_id = vid
            assignments[vid] = slot.slot_id
        return assignments

    def get_slot(self, vessel_id: str) -> Optional[FormationSlot]:
        for slot in self.slots:
            if slot.vessel_id == vessel_id:
                return slot
        return None

    # ------------------------------------------------------------------
    # Geometry: compute absolute positions
    # ------------------------------------------------------------------

    def compute_target_positions(
        self,
        leader_position: GeoPosition,
        leader_heading_deg: float,
    ) -> Dict[str, GeoPosition]:
        """
        Return the target GeoPosition for each assigned vessel given the
        leader's current position and heading.
        """
        results: Dict[str, GeoPosition] = {}
        heading_rad = math.radians(leader_heading_deg)

        # Unit vectors in geographic space (approx, valid for small offsets)
        R_earth = 6_371_000.0
        lat_rad = math.radians(leader_position.latitude)

        for slot in self.slots:
            if slot.vessel_id is None:
                continue
            o = slot.offset

            # Rotate offset from body frame to NE frame
            north_m =  o.ahead_m * math.cos(heading_rad) - o.right_m * math.sin(heading_rad)
            east_m  =  o.ahead_m * math.sin(heading_rad) + o.right_m * math.cos(heading_rad)

            dlat = math.degrees(north_m / R_earth)
            dlon = math.degrees(east_m / (R_earth * math.cos(lat_rad)))

            results[slot.vessel_id] = GeoPosition(
                latitude=leader_position.latitude + dlat,
                longitude=leader_position.longitude + dlon,
                altitude=leader_position.altitude + o.up_m,
            )

        return results

    def __repr__(self) -> str:
        return f"Formation({self.formation_type.value}, {len(self.slots)} slots, spacing={self.spacing_m}m)"
