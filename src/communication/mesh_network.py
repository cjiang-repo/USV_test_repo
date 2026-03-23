"""
Mesh Network Manager – models the inter-vessel and shore communication topology.

Architecture:
  - Each vessel node maintains a link table with estimated link quality to all peers.
  - The mesh automatically selects the best relay path for shore-to-vessel routing.
  - Link quality is modelled as a function of distance, sea state, and interference.
  - Topology changes are published on the event bus.

In a physical deployment this layer interfaces with:
  - UHF/VHF radio (short range, high bandwidth)
  - Iridium/Inmarsat satellite (long range, low bandwidth, high latency)
  - LoRa mesh (long range, very low bandwidth, resilient)
  - AIS transponders (navigational awareness)
"""

from __future__ import annotations

import asyncio
import logging
import math
import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Set, Tuple

from ..core.events import bus, Event, Topics
from ..core.models import GeoPosition

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Link quality model
# ---------------------------------------------------------------------------

@dataclass
class LinkQuality:
    rssi_dbm: float        # received signal strength indicator
    snr_db: float          # signal-to-noise ratio
    packet_loss_pct: float # 0–100
    latency_ms: float      # round-trip time
    link_type: str         # "uhf", "satellite", "lora", "direct"
    last_updated: datetime = field(default_factory=datetime.utcnow)

    @property
    def is_usable(self) -> bool:
        return self.packet_loss_pct < 30.0 and self.latency_ms < 5000.0

    @property
    def quality_score(self) -> float:
        """Composite quality 0 (unusable) – 1 (perfect)."""
        rssi_score = max(0.0, (self.rssi_dbm + 100) / 60.0)  # -100 to -40 dBm
        snr_score  = max(0.0, min(1.0, self.snr_db / 30.0))
        loss_score = 1.0 - self.packet_loss_pct / 100.0
        lat_score  = max(0.0, 1.0 - self.latency_ms / 5000.0)
        return (rssi_score * 0.3 + snr_score * 0.2 + loss_score * 0.3 + lat_score * 0.2)


def simulate_link(
    pos_a: GeoPosition,
    pos_b: GeoPosition,
    sea_state: int = 2,
    link_type: str = "uhf",
) -> LinkQuality:
    """
    Physics-inspired link simulation.
    Free-space path loss + sea-state fading + random noise.
    """
    d = max(1.0, pos_a.distance_to(pos_b))

    # Free-space path loss (dB) for 400 MHz UHF
    freq_mhz = {"uhf": 400, "lora": 915, "satellite": 1.5e3}.get(link_type, 400)
    fspl_db = 20 * math.log10(d) + 20 * math.log10(freq_mhz) - 27.55

    tx_power_dbm = 30.0  # 1 W transmitter
    rx_sensitivity = -110.0
    rssi = tx_power_dbm - fspl_db - sea_state * 1.5 + random.gauss(0, 3)

    snr = rssi - rx_sensitivity - sea_state * 2 + random.gauss(0, 2)
    loss = max(0.0, min(100.0, (sea_state * 3 + random.gauss(0, 5)) if rssi < -90 else random.gauss(1, 2)))
    latency = d / 3e8 * 1000 + random.gauss(20, 5) + sea_state * 10

    return LinkQuality(
        rssi_dbm=rssi,
        snr_db=max(0.0, snr),
        packet_loss_pct=max(0.0, loss),
        latency_ms=max(1.0, latency),
        link_type=link_type,
    )


# ---------------------------------------------------------------------------
# Network node (one per vessel + shore station)
# ---------------------------------------------------------------------------

@dataclass
class NetworkNode:
    node_id: str
    is_shore: bool = False
    position: Optional[GeoPosition] = None
    links: Dict[str, LinkQuality] = field(default_factory=dict)  # peer_id → quality
    routing_table: Dict[str, str] = field(default_factory=dict)  # dest_id → next_hop_id
    seq_num: int = 0


# ---------------------------------------------------------------------------
# Mesh Network Manager
# ---------------------------------------------------------------------------

class MeshNetworkManager:
    """
    Manages the communication topology for the USV cluster.

    Features:
      - Dynamic link quality estimation
      - Shortest-path routing (Bellman-Ford on quality scores)
      - Link failure detection and re-routing
      - Satellite fallback for out-of-range vessels
    """

    def __init__(self, shore_station_id: str = "SHORE-HQ"):
        self._nodes: Dict[str, NetworkNode] = {}
        self._shore_id = shore_station_id
        self._running = False
        self._topology_interval_s = 30.0

        # Register shore station
        self._nodes[shore_station_id] = NetworkNode(
            node_id=shore_station_id,
            is_shore=True,
            position=GeoPosition(22.27, 114.17),  # default: Hong Kong harbour
        )

    # ------------------------------------------------------------------
    # Node management
    # ------------------------------------------------------------------

    def add_node(self, node_id: str, position: GeoPosition) -> None:
        self._nodes[node_id] = NetworkNode(node_id=node_id, position=position)
        logger.info("Network node added: %s at %s", node_id, position)

    def update_position(self, node_id: str, position: GeoPosition) -> None:
        if node_id in self._nodes:
            self._nodes[node_id].position = position

    # ------------------------------------------------------------------
    # Link estimation
    # ------------------------------------------------------------------

    def refresh_links(self, sea_state: int = 2) -> None:
        """Recompute all pairwise link qualities."""
        node_ids = list(self._nodes.keys())
        for i, id_a in enumerate(node_ids):
            node_a = self._nodes[id_a]
            if not node_a.position:
                continue
            for id_b in node_ids[i + 1:]:
                node_b = self._nodes[id_b]
                if not node_b.position:
                    continue
                d = node_a.position.distance_to(node_b.position)
                # Choose link type based on distance
                if d < 20_000:
                    ltype = "uhf"
                elif d < 100_000:
                    ltype = "lora"
                else:
                    ltype = "satellite"

                lq = simulate_link(node_a.position, node_b.position, sea_state, ltype)
                node_a.links[id_b] = lq
                node_b.links[id_a] = lq

        self._update_routing_tables()

    def _update_routing_tables(self) -> None:
        """Bellman-Ford routing on composite quality (higher = better)."""
        node_ids = list(self._nodes.keys())
        for src_id in node_ids:
            dist: Dict[str, float] = {n: 0.0 if n == src_id else -1.0 for n in node_ids}
            prev: Dict[str, Optional[str]] = {n: None for n in node_ids}

            changed = True
            for _ in range(len(node_ids)):
                if not changed:
                    break
                changed = False
                for uid, node in self._nodes.items():
                    for peer_id, lq in node.links.items():
                        if not lq.is_usable:
                            continue
                        edge_w = lq.quality_score
                        if dist[uid] >= 0 and (dist[peer_id] < 0 or dist[uid] + edge_w > dist[peer_id]):
                            dist[peer_id] = dist[uid] + edge_w
                            prev[peer_id] = uid
                            changed = True

            # Build routing table for src_id
            rt: Dict[str, str] = {}
            for dest_id in node_ids:
                if dest_id == src_id or dist[dest_id] < 0:
                    continue
                hop = dest_id
                while prev.get(hop) and prev[hop] != src_id:
                    hop = prev[hop]
                rt[dest_id] = hop
            self._nodes[src_id].routing_table = rt

    # ------------------------------------------------------------------
    # Message routing
    # ------------------------------------------------------------------

    def route(self, src_id: str, dst_id: str) -> List[str]:
        """Return the list of hops from src to dst, or empty if unreachable."""
        if src_id == dst_id:
            return [src_id]
        node = self._nodes.get(src_id)
        if not node:
            return []
        path = [src_id]
        current = src_id
        visited: Set[str] = {src_id}
        for _ in range(len(self._nodes)):
            rt = self._nodes[current].routing_table
            next_hop = rt.get(dst_id)
            if next_hop is None:
                return []  # unreachable
            path.append(next_hop)
            if next_hop == dst_id:
                return path
            if next_hop in visited:
                return []  # loop
            visited.add(next_hop)
            current = next_hop
        return []

    def link_quality(self, id_a: str, id_b: str) -> Optional[LinkQuality]:
        node = self._nodes.get(id_a)
        return node.links.get(id_b) if node else None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        self._running = True
        bus.subscribe_async("vessel.*.telemetry", self._on_telemetry)
        asyncio.ensure_future(self._topology_loop())
        logger.info("MeshNetworkManager started")

    async def stop(self) -> None:
        self._running = False

    async def _on_telemetry(self, event: Event) -> None:
        from ..core.models import TelemetrySnapshot
        snapshot: TelemetrySnapshot = event.payload
        self.update_position(snapshot.vessel_id, snapshot.navigation.position)

    async def _topology_loop(self) -> None:
        while self._running:
            await asyncio.sleep(self._topology_interval_s)
            self.refresh_links()
            topology = self._topology_snapshot()
            await bus.publish(Event(
                topic=Topics.MESH_TOPOLOGY,
                payload=topology,
                source="mesh_network",
                priority=9,
            ))
            # Detect degraded links
            for vid, node in self._nodes.items():
                if node.is_shore:
                    continue
                shore_lq = node.links.get(self._shore_id)
                if shore_lq and not shore_lq.is_usable:
                    await bus.publish(Event(
                        topic=Topics.format(Topics.COMM_LINK_DEGRADED, vessel_id=vid),
                        payload={"vessel_id": vid, "quality": vars(shore_lq)},
                        source="mesh_network",
                        priority=3,
                    ))

    def _topology_snapshot(self) -> Dict:
        snapshot = {}
        for nid, node in self._nodes.items():
            snapshot[nid] = {
                "position":      repr(node.position),
                "links":         {pid: {"score": round(lq.quality_score, 3), "type": lq.link_type}
                                   for pid, lq in node.links.items()},
                "routing_table": node.routing_table,
                "reachable":     list(node.routing_table.keys()),
            }
        return snapshot

    # ------------------------------------------------------------------
    # Observability
    # ------------------------------------------------------------------

    def connectivity_report(self) -> Dict:
        reachable_to_shore = [
            nid for nid, node in self._nodes.items()
            if not node.is_shore and self._shore_id in node.routing_table
        ]
        return {
            "total_nodes":          len(self._nodes),
            "reachable_to_shore":   len(reachable_to_shore),
            "isolated_vessels":     len(self._nodes) - 1 - len(reachable_to_shore),
            "shore_id":             self._shore_id,
        }
