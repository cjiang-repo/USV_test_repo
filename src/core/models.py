"""
Core data models for the USV Cluster Intelligent Operations & Maintenance System.

Design Paradigm:
  - Each USV is modeled as a stateful agent with physical, operational, and health dimensions.
  - The cluster is treated as a collective entity with emergent coordination properties.
  - All state transitions are explicit, typed, and traceable through the event bus.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum, auto
from typing import Dict, List, Optional, Tuple


# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------

class VesselStatus(Enum):
    INITIALIZING = "initializing"
    STANDBY      = "standby"
    ACTIVE       = "active"
    MISSION      = "mission"
    RETURNING    = "returning"
    MAINTENANCE  = "maintenance"
    EMERGENCY    = "emergency"
    OFFLINE      = "offline"


class ComponentHealth(Enum):
    NOMINAL   = "nominal"    # 正常
    DEGRADED  = "degraded"   # 性能下降
    WARNING   = "warning"    # 需要关注
    CRITICAL  = "critical"   # 严重故障
    FAILED    = "failed"     # 完全失效


class FaultSeverity(Enum):
    INFO     = 1
    LOW      = 2
    MEDIUM   = 3
    HIGH     = 4
    CRITICAL = 5


class MissionType(Enum):
    PATROL        = "patrol"         # 巡逻
    SURVEY        = "survey"         # 调查
    ESCORT        = "escort"         # 护航
    SEARCH_RESCUE = "search_rescue"  # 搜救
    ENVIRONMENTAL = "environmental"  # 环境监测
    ANTI_SUBMARINE = "anti_submarine"# 反潜
    SUPPLY        = "supply"         # 补给
    FORMATION     = "formation"      # 编队演练


class MissionStatus(Enum):
    PLANNED   = "planned"
    QUEUED    = "queued"
    EXECUTING = "executing"
    PAUSED    = "paused"
    COMPLETED = "completed"
    ABORTED   = "aborted"
    FAILED    = "failed"


class MaintenanceType(Enum):
    PREVENTIVE  = "preventive"   # 预防性维护
    PREDICTIVE  = "predictive"   # 预测性维护
    CORRECTIVE  = "corrective"   # 修复性维护
    EMERGENCY   = "emergency"    # 紧急维护
    SCHEDULED   = "scheduled"    # 计划性维护


class AlertLevel(Enum):
    INFO     = "info"
    WARNING  = "warning"
    ALARM    = "alarm"
    CRITICAL = "critical"


# ---------------------------------------------------------------------------
# Value Objects (immutable)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class GeoPosition:
    """WGS-84 geographic coordinate."""
    latitude: float   # degrees, -90 to +90
    longitude: float  # degrees, -180 to +180
    altitude: float = 0.0  # meters above mean sea level

    def distance_to(self, other: "GeoPosition") -> float:
        """Haversine distance in meters."""
        import math
        R = 6_371_000.0
        lat1, lat2 = math.radians(self.latitude), math.radians(other.latitude)
        dlat = math.radians(other.latitude - self.latitude)
        dlon = math.radians(other.longitude - self.longitude)
        a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
        return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

    def __repr__(self) -> str:
        return f"GeoPos({self.latitude:.6f}°N, {self.longitude:.6f}°E)"


@dataclass(frozen=True)
class Velocity:
    """3-D velocity vector in m/s (body frame)."""
    surge: float  # forward (+) / backward (-)
    sway: float   # port (+) / starboard (-)
    heave: float = 0.0

    @property
    def speed(self) -> float:
        import math
        return math.sqrt(self.surge ** 2 + self.sway ** 2 + self.heave ** 2)


@dataclass(frozen=True)
class Attitude:
    """Euler angles in degrees."""
    roll: float   # rotation about X
    pitch: float  # rotation about Y
    heading: float  # rotation about Z (0=North, clockwise)


# ---------------------------------------------------------------------------
# Sensor Readings
# ---------------------------------------------------------------------------

@dataclass
class PropulsionReading:
    port_rpm: float
    starboard_rpm: float
    port_thrust_pct: float
    starboard_thrust_pct: float
    port_motor_temp_c: float
    starboard_motor_temp_c: float
    port_current_a: float
    starboard_current_a: float
    timestamp: datetime = field(default_factory=datetime.utcnow)


@dataclass
class PowerReading:
    battery_voltage_v: float
    battery_current_a: float
    battery_soc_pct: float       # State of Charge %
    battery_soh_pct: float       # State of Health %
    battery_temp_c: float
    solar_power_w: float = 0.0
    fuel_cell_power_w: float = 0.0
    total_power_w: float = 0.0
    timestamp: datetime = field(default_factory=datetime.utcnow)


@dataclass
class NavigationReading:
    position: GeoPosition
    velocity: Velocity
    attitude: Attitude
    gps_hdop: float = 1.0        # Horizontal Dilution of Precision
    gps_satellites: int = 8
    imu_status: bool = True
    timestamp: datetime = field(default_factory=datetime.utcnow)


@dataclass
class EnvironmentReading:
    wind_speed_ms: float
    wind_direction_deg: float
    wave_height_m: float
    wave_period_s: float
    sea_state: int               # Beaufort scale 0-12
    water_temp_c: float
    air_temp_c: float
    visibility_m: float
    timestamp: datetime = field(default_factory=datetime.utcnow)


@dataclass
class PayloadReading:
    """Generic payload sensor data (sonar, camera, EO/IR, etc.)"""
    payload_id: str
    payload_type: str
    status: bool
    data: Dict = field(default_factory=dict)
    timestamp: datetime = field(default_factory=datetime.utcnow)


@dataclass
class TelemetrySnapshot:
    """Aggregated telemetry bundle for one USV at one point in time."""
    vessel_id: str
    propulsion: PropulsionReading
    power: PowerReading
    navigation: NavigationReading
    environment: EnvironmentReading
    payloads: List[PayloadReading] = field(default_factory=list)
    sequence_no: int = 0
    timestamp: datetime = field(default_factory=datetime.utcnow)


# ---------------------------------------------------------------------------
# Health & Diagnostics Models
# ---------------------------------------------------------------------------

@dataclass
class ComponentStatus:
    component_id: str
    component_name: str
    health: ComponentHealth
    health_score: float          # 0.0 (failed) – 1.0 (perfect)
    operating_hours: float
    last_maintenance_dt: Optional[datetime]
    predicted_rul_hours: Optional[float]   # Remaining Useful Life
    fault_codes: List[str] = field(default_factory=list)
    notes: str = ""
    updated_at: datetime = field(default_factory=datetime.utcnow)


@dataclass
class VesselHealth:
    vessel_id: str
    overall_health: ComponentHealth
    overall_score: float         # weighted composite 0-1
    components: Dict[str, ComponentStatus] = field(default_factory=dict)
    active_faults: List["FaultRecord"] = field(default_factory=list)
    assessed_at: datetime = field(default_factory=datetime.utcnow)

    def is_mission_ready(self) -> bool:
        return (
            self.overall_health in (ComponentHealth.NOMINAL, ComponentHealth.DEGRADED)
            and self.overall_score >= 0.6
            and not any(f.severity == FaultSeverity.CRITICAL for f in self.active_faults)
        )


@dataclass
class FaultRecord:
    fault_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    vessel_id: str = ""
    component_id: str = ""
    fault_code: str = ""
    description: str = ""
    severity: FaultSeverity = FaultSeverity.LOW
    detected_at: datetime = field(default_factory=datetime.utcnow)
    resolved_at: Optional[datetime] = None
    resolution_notes: str = ""
    auto_recovered: bool = False

    @property
    def is_active(self) -> bool:
        return self.resolved_at is None


# ---------------------------------------------------------------------------
# Maintenance Models
# ---------------------------------------------------------------------------

@dataclass
class MaintenanceTask:
    task_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    vessel_id: str = ""
    component_id: str = ""
    maintenance_type: MaintenanceType = MaintenanceType.SCHEDULED
    priority: int = 3            # 1=urgent, 5=low
    title: str = ""
    description: str = ""
    estimated_duration_h: float = 2.0
    required_parts: List[str] = field(default_factory=list)
    required_skills: List[str] = field(default_factory=list)
    scheduled_at: Optional[datetime] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    technician_id: Optional[str] = None
    status: str = "pending"
    trigger_fault_id: Optional[str] = None
    created_at: datetime = field(default_factory=datetime.utcnow)


@dataclass
class MaintenanceWindow:
    """A time window during which maintenance can be performed."""
    window_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    vessel_id: str = ""
    start_dt: datetime = field(default_factory=datetime.utcnow)
    end_dt: datetime = field(default_factory=datetime.utcnow)
    location: Optional[GeoPosition] = None
    available_technicians: List[str] = field(default_factory=list)
    notes: str = ""


# ---------------------------------------------------------------------------
# Mission Models
# ---------------------------------------------------------------------------

@dataclass
class Waypoint:
    position: GeoPosition
    speed_ms: float = 5.0        # transit speed to this waypoint
    loiter_time_s: float = 0.0   # dwell time on arrival
    task: Optional[str] = None   # optional task at waypoint
    tolerance_m: float = 10.0    # arrival radius


@dataclass
class MissionPlan:
    mission_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    name: str = ""
    mission_type: MissionType = MissionType.PATROL
    assigned_vessels: List[str] = field(default_factory=list)
    waypoints: List[Waypoint] = field(default_factory=list)
    start_time: Optional[datetime] = None
    deadline: Optional[datetime] = None
    priority: int = 3
    status: MissionStatus = MissionStatus.PLANNED
    area_of_operation: Optional[List[GeoPosition]] = None   # polygon boundary
    rules_of_engagement: Dict = field(default_factory=dict)
    created_at: datetime = field(default_factory=datetime.utcnow)
    updated_at: datetime = field(default_factory=datetime.utcnow)


@dataclass
class MissionProgress:
    mission_id: str
    vessel_id: str
    current_waypoint_idx: int = 0
    waypoints_completed: int = 0
    distance_covered_m: float = 0.0
    elapsed_time_s: float = 0.0
    estimated_completion_s: float = 0.0
    percent_complete: float = 0.0
    last_updated: datetime = field(default_factory=datetime.utcnow)


# ---------------------------------------------------------------------------
# Fleet Models
# ---------------------------------------------------------------------------

@dataclass
class VesselSpec:
    """Static hardware specification of a USV hull."""
    vessel_id: str
    name: str
    hull_type: str               # e.g. "catamaran", "monohull", "SWATH"
    length_m: float
    beam_m: float
    displacement_kg: float
    max_speed_kts: float
    cruise_speed_kts: float
    endurance_h: float
    payload_capacity_kg: float
    propulsion_type: str         # e.g. "electric", "diesel-electric", "hybrid"
    commissioned_date: datetime = field(default_factory=datetime.utcnow)
    manufacturer: str = ""
    model: str = ""


@dataclass
class VesselState:
    """Dynamic runtime state of a USV."""
    vessel_id: str
    status: VesselStatus = VesselStatus.STANDBY
    position: Optional[GeoPosition] = None
    velocity: Optional[Velocity] = None
    attitude: Optional[Attitude] = None
    battery_soc_pct: float = 100.0
    mission_id: Optional[str] = None
    health: Optional[VesselHealth] = None
    last_contact_dt: datetime = field(default_factory=datetime.utcnow)
    uptime_h: float = 0.0
    total_distance_km: float = 0.0


@dataclass
class FleetState:
    """Collective state snapshot of the entire USV fleet."""
    fleet_id: str
    vessels: Dict[str, VesselState] = field(default_factory=dict)
    active_missions: Dict[str, MissionPlan] = field(default_factory=dict)
    active_faults: List[FaultRecord] = field(default_factory=list)
    pending_maintenance: List[MaintenanceTask] = field(default_factory=list)
    assessed_at: datetime = field(default_factory=datetime.utcnow)

    @property
    def operational_count(self) -> int:
        return sum(
            1 for v in self.vessels.values()
            if v.status not in (VesselStatus.MAINTENANCE, VesselStatus.OFFLINE, VesselStatus.EMERGENCY)
        )

    @property
    def fleet_readiness_pct(self) -> float:
        if not self.vessels:
            return 0.0
        return (self.operational_count / len(self.vessels)) * 100.0


# ---------------------------------------------------------------------------
# Digital Twin Models
# ---------------------------------------------------------------------------

@dataclass
class TwinState:
    """Virtual mirror of a physical USV, used for simulation and prediction."""
    vessel_id: str
    physical_state: VesselState
    simulated_state: VesselState
    divergence_score: float = 0.0   # 0=perfect match, 1=fully diverged
    last_sync_dt: datetime = field(default_factory=datetime.utcnow)
    prediction_horizon_h: float = 24.0
    predicted_faults: List[FaultRecord] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Alert Models
# ---------------------------------------------------------------------------

@dataclass
class Alert:
    alert_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    vessel_id: Optional[str] = None
    fleet_id: Optional[str] = None
    level: AlertLevel = AlertLevel.INFO
    category: str = ""
    title: str = ""
    message: str = ""
    data: Dict = field(default_factory=dict)
    acknowledged: bool = False
    acknowledged_by: Optional[str] = None
    acknowledged_at: Optional[datetime] = None
    created_at: datetime = field(default_factory=datetime.utcnow)
    expires_at: Optional[datetime] = None
