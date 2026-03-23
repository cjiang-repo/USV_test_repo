"""
USV Cluster Intelligent Operations & Maintenance System – Main Entry Point.

海上无人艇集群智能运维系统

Usage:
    python -m src.main                     # run with demo fleet
    python -m src.main --vessels 5         # 5 vessels
    python -m src.main --api               # also start REST API server
    python -m src.main --api --port 8080   # REST API on port 8080

Architecture overview:
  ┌─────────────────────────────────────────────────────────┐
  │                    Shore Control Centre                  │
  │  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌────────┐ │
  │  │  Fleet   │  │ Mission  │  │ Maint.   │  │Digital │ │
  │  │ Manager  │  │ Planner  │  │ Engine   │  │ Twin   │ │
  │  └────┬─────┘  └────┬─────┘  └────┬─────┘  └───┬────┘ │
  │       │             │             │              │      │
  │       └─────────────┴──────┬──────┴──────────────┘      │
  │                            │ Event Bus                   │
  │       ┌────────────────────┼─────────────────────┐      │
  │  ┌────┴──────┐       ┌─────┴─────┐       ┌───────┴───┐ │
  │  │  Health   │       │  Telemetry│       │  Fault    │ │
  │  │  Monitor  │       │ Collector │       │  Detector │ │
  │  └───────────┘       └───────────┘       └───────────┘ │
  └──────────────────────────┬──────────────────────────────┘
                             │ Mesh Network (UHF/LoRa/Sat)
              ┌──────────────┼──────────────┐
         ┌────┴────┐    ┌────┴────┐    ┌────┴────┐
         │  USV-01 │    │  USV-02 │    │  USV-N  │
         │ Agent   │    │  Agent  │    │  Agent  │
         └─────────┘    └─────────┘    └─────────┘
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
from datetime import datetime
from typing import List

from .core.events import bus
from .core.models import GeoPosition, VesselSpec
from .fleet.manager import FleetManager
from .fleet.vessel import USVAgent
from .monitoring.telemetry import TelemetryCollector, TelemetrySimulator
from .monitoring.health_monitor import HealthMonitor
from .maintenance.fault_detector import FaultDetector
from .maintenance.predictor import PredictiveMaintenanceEngine
from .maintenance.scheduler import MaintenanceScheduler
from .mission.planner import MissionPlanner
from .mission.executor import MissionExecutor
from .communication.mesh_network import MeshNetworkManager
from .digital_twin.twin_engine import DigitalTwinFleet
from .analytics.performance import PerformanceAnalytics

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("usv.main")


# ---------------------------------------------------------------------------
# System bootstrap
# ---------------------------------------------------------------------------

async def bootstrap(n_vessels: int = 3, run_api: bool = False, api_port: int = 8000) -> None:
    """
    Initialise all subsystems, register vessels, and start the main loop.
    """
    logger.info("=" * 60)
    logger.info("  USV 集群智能运维系统 启动中 ...")
    logger.info("  Vessel count: %d", n_vessels)
    logger.info("=" * 60)

    home_base = GeoPosition(latitude=22.27, longitude=114.17)

    # --- Fleet Manager ---
    fleet = FleetManager(fleet_id="FLEET-ALPHA", max_vessels=50, home_base=home_base)

    # --- Monitoring subsystems ---
    collector = TelemetryCollector()
    health_monitor = HealthMonitor()
    health_monitor.register_subscriptions()

    # --- Maintenance subsystems ---
    fault_detector = FaultDetector()
    fault_detector.register_subscriptions()
    predictor = PredictiveMaintenanceEngine()
    predictor.register_subscriptions()
    scheduler = MaintenanceScheduler()

    # --- Mission subsystems ---
    planner = MissionPlanner()
    executor = MissionExecutor()

    # --- Communication ---
    mesh = MeshNetworkManager(shore_station_id="SHORE-HQ")

    # --- Digital twins ---
    twin_fleet = DigitalTwinFleet()

    # --- Analytics ---
    analytics = PerformanceAnalytics()

    # --- Register fault → analytics bridge ---
    async def _record_fault(event):
        analytics.record_fault(event.payload)
    bus.subscribe_async("fault.detected.*", _record_fault)

    # --- Start infrastructure services ---
    await fleet.start()
    await executor.start()
    await mesh.start()

    # --- Create vessel specs and register ---
    vessel_start_positions = [
        GeoPosition(22.27 + i * 0.01, 114.17 + i * 0.01)
        for i in range(n_vessels)
    ]

    simulators: List[TelemetrySimulator] = []
    for i in range(n_vessels):
        vessel_id = f"USV-{i + 1:02d}"
        spec = VesselSpec(
            vessel_id=vessel_id,
            name=f"Sea Hawk {i + 1}",
            hull_type="catamaran",
            length_m=6.5,
            beam_m=3.0,
            displacement_kg=450,
            max_speed_kts=25.0,
            cruise_speed_kts=12.0,
            endurance_h=10.0,
            payload_capacity_kg=80.0,
            propulsion_type="electric",
            manufacturer="MarineTech",
            model="ST-650",
        )
        agent = fleet.register_vessel(spec, vessel_start_positions[i])
        await agent.start()

        # Register telemetry consumer
        collector.add_consumer(vessel_id, agent.ingest_telemetry)

        # Mesh node
        mesh.add_node(vessel_id, vessel_start_positions[i])

        # Digital twin
        twin = twin_fleet.create_twin(spec, vessel_start_positions[i])
        await twin.start()

        # Simulator
        sim = TelemetrySimulator(
            vessel_id=vessel_id,
            start_position=vessel_start_positions[i],
            speed_ms=5.0 + i * 0.5,
            heading_deg=45.0 + i * 30,
        )
        simulators.append(sim)

    logger.info("Registered %d vessels. System ready.", n_vessels)

    # --- Optionally start REST API ---
    api_task = None
    if run_api:
        api_task = asyncio.ensure_future(
            _start_api(fleet, health_monitor, predictor, planner, executor, mesh, twin_fleet, analytics, api_port)
        )

    # --- Main simulation loop ---
    try:
        iteration = 0
        while True:
            await asyncio.sleep(1.0)
            iteration += 1

            # Feed telemetry from all simulators
            for sim in simulators:
                raw = sim.next_frame(dt_s=1.0)
                await collector.ingest_raw(sim.vessel_id, raw)

            # Periodic status report
            if iteration % 30 == 0:
                report = fleet.readiness_report()
                logger.info(
                    "Fleet status: %d/%d operational | %d active missions | %d active faults",
                    report["operational"], report["total_vessels"],
                    report["active_missions"], report["active_faults"],
                )

            # Refresh mesh topology every 60s
            if iteration % 60 == 0:
                mesh.refresh_links(sea_state=2)
                conn = mesh.connectivity_report()
                logger.info("Mesh: %d/%d vessels reachable to shore", conn["reachable_to_shore"], conn["total_nodes"] - 1)

    except asyncio.CancelledError:
        logger.info("Main loop cancelled")
    finally:
        logger.info("Shutting down...")
        await fleet.stop()
        await executor.stop()
        await mesh.stop()
        await twin_fleet.stop_all()
        if api_task:
            api_task.cancel()


async def _start_api(fleet, health_monitor, predictor, planner, executor, mesh, twin_fleet, analytics, port):
    try:
        import uvicorn
        from .api.server import create_app
        app = create_app(fleet, health_monitor, predictor, planner, executor, mesh, twin_fleet, analytics)
        config = uvicorn.Config(app, host="0.0.0.0", port=port, log_level="warning")
        server = uvicorn.Server(config)
        logger.info("REST API server starting on http://0.0.0.0:%d/docs", port)
        await server.serve()
    except ImportError:
        logger.warning("uvicorn not installed – API server not started. Install with: pip install uvicorn")
    except Exception:
        logger.exception("API server error")


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="USV Cluster Intelligent O&M System")
    parser.add_argument("--vessels", type=int, default=3, help="Number of USVs (default: 3)")
    parser.add_argument("--api", action="store_true", help="Start REST API server")
    parser.add_argument("--port", type=int, default=8000, help="API server port (default: 8000)")
    args = parser.parse_args()

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    def _handle_signal(sig, frame):
        logger.info("Received signal %s, shutting down...", sig)
        for task in asyncio.all_tasks(loop):
            task.cancel()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    try:
        loop.run_until_complete(bootstrap(n_vessels=args.vessels, run_api=args.api, api_port=args.port))
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        loop.close()
        logger.info("System halted.")


if __name__ == "__main__":
    main()
