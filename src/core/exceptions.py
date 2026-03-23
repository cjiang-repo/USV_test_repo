"""Domain exceptions for the USV Cluster O&M System."""


class USVSystemError(Exception):
    """Base exception for all system errors."""


class VesselNotFoundError(USVSystemError):
    def __init__(self, vessel_id: str):
        super().__init__(f"Vessel '{vessel_id}' not found in fleet registry")
        self.vessel_id = vessel_id


class MissionNotFoundError(USVSystemError):
    def __init__(self, mission_id: str):
        super().__init__(f"Mission '{mission_id}' not found")
        self.mission_id = mission_id


class VesselNotReadyError(USVSystemError):
    def __init__(self, vessel_id: str, reason: str):
        super().__init__(f"Vessel '{vessel_id}' is not mission-ready: {reason}")
        self.vessel_id = vessel_id
        self.reason = reason


class MissionPlanningError(USVSystemError):
    """Raised when a mission plan cannot be generated."""


class MaintenanceSchedulingError(USVSystemError):
    """Raised when a maintenance task cannot be scheduled."""


class CommunicationError(USVSystemError):
    """Raised for inter-vessel or shore-link communication failures."""


class TelemetryError(USVSystemError):
    """Raised when telemetry data is missing, corrupt, or stale."""


class FaultDetectionError(USVSystemError):
    """Raised when the fault detector encounters an internal error."""


class DigitalTwinError(USVSystemError):
    """Raised when the digital twin diverges beyond acceptable bounds."""


class FleetCapacityError(USVSystemError):
    """Raised when the fleet cannot accommodate more vessels."""
