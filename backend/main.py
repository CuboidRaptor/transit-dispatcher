import csv
import hashlib
import heapq
import hmac
import io
import json
import secrets
import logging
import math
import os
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import networkx as nx
import requests
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from storage import Database, Transaction, database_url

logger = logging.getLogger("uvicorn.error")
# On serverless hosts (Vercel) instances freeze between requests and only /tmp is writable, so
# background threads are unreliable and caches load on demand.
SERVERLESS = bool(os.getenv("VERCEL"))
_WRITABLE_DIR = Path("/tmp/better-intersections") if SERVERLESS else Path(__file__).parent


@asynccontextmanager
async def _lifespan(_: FastAPI):
    if not SERVERLESS:
        threading.Thread(target=_city_cache_worker, name="city-cache", daemon=True).start()
    yield


app = FastAPI(title="Allons API", version="1.0.0", lifespan=_lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv(
        "CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
    ).split(","),
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["*"],
)

contact_email = os.getenv("OSM_CONTACT_EMAIL")
HEADERS = {
    "User-Agent": (
        f"BetterIntersections/1.0 (local Oakville route planner; contact: {contact_email})"
        if contact_email
        else "BetterIntersections/1.0 (local Oakville route planner)"
    ),
    "Accept": "application/json",
}
OSM_HIGHWAYS = (
    "footway|path|cycleway|pedestrian|residential|living_street|service|"
    "tertiary|tertiary_link|secondary|secondary_link|primary|primary_link|"
    "unclassified|track|steps"
)
BLOCKED = {"motorway", "motorway_link", "trunk", "trunk_link", "construction"}
CITY_LAYERS = {
    "Oakville trails": (
        "https://maps.oakville.ca/oakgis/rest/services/ArcGISOnline/AGO_Accessibility/MapServer/6",
        "ASSET_TYPE,SURFACE_TYPE,WINTERMAINTENANCE",
    ),
    "Oakville sidewalks": (
        "https://maps.oakville.ca/oakgis/rest/services/ArcGISOnline/AGO_OpenData/MapServer/23",
        "ASSET_TYPE,SURFACE_TYPE,WINTERMAINTENANCE",
    ),
    "Oakville cycling facilities": (
        "https://maps.oakville.ca/oakgis/rest/services/SBS/Transport_Cycling_Facilities/FeatureServer/2",
        "type_bk",
    ),
    "Oakville road network": (
        "https://maps.oakville.ca/oakgis/rest/services/SBS/Road_Segments/FeatureServer/21",
        "STREET_NAME,SPEED_LIMIT,ONEWAY",
    ),
    # Point layers: where crossings are controlled. Used to discount crossing risk, not as routes.
    "Oakville traffic signals": (
        "https://maps.oakville.ca/oakgis/rest/services/SBS/Traffic_Assets/MapServer/2",
        "INTERSECTION,OWNERSHIP",
    ),
    "Oakville pedestrian crossovers": (
        "https://maps.oakville.ca/oakgis/rest/services/SBS/Traffic_Assets/MapServer/10",
        "Status,Control,PXO_Type,Location",
    ),
}
GRAPH_CACHE: dict[tuple[Any, ...], tuple[float, nx.DiGraph, dict[str, Any]]] = {}
# Public Overpass servers often hang or fail; fail fast and stop retrying them for a while.
OVERPASS_TIMEOUT_S = float(os.getenv("OVERPASS_TIMEOUT", "6"))
OVERPASS_COOLDOWN_S = float(os.getenv("OVERPASS_COOLDOWN", "300"))
_overpass_skip_until = 0.0
# Town-wide copies of the Oakville layers, so route requests clip locally instead of downloading.
CITY_CACHE_DIR = Path(os.getenv("CITY_CACHE_DIR", str(_WRITABLE_DIR / ".cache")))
CITY_CACHE_MAX_AGE_S = float(os.getenv("CITY_CACHE_MAX_AGE_HOURS", "24")) * 3600
CITY_CACHE: dict[str, list[tuple[tuple[float, float, float, float], dict[str, Any]]]] = {}
CITY_CACHE_SAVED_AT: dict[str, float] = {}
FREEWAY_SPEED_KMH = 90
DEAD_END_SNAP_M = 12.0
ISLAND_BRIDGE_M = 20.0
# Exact safer-route search limits. Long town-wide walks need up to ~320k labels (~110 MB, a few
# seconds); past either limit a fast weighted search takes over so the request still succeeds.
MAX_SAFETY_SEARCH_LABELS = 500_000
MAX_SAFETY_SEARCH_SECONDS = float(os.getenv("MAX_SAFETY_SEARCH_SECONDS", "6"))
NodeId = int | str | tuple[float, float]
SegmentIndex = dict[
    tuple[int, int],
    list[tuple[int, tuple[float, float], tuple[float, float], dict[str, Any]]],
]


class Point(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    label: str = Field(min_length=1, max_length=200)


class RouteRequest(BaseModel):
    origin: Point
    destination: Point
    mode: str = Field(pattern="^(walking|biking)$")
    budget_minutes: int = Field(ge=5, le=120)
    after_dark: bool = False
    bad_weather: bool = False


class NearMissReport(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


# Crowdsourced near misses. Each report adds risk to routes passing through its intersection;
# three fresh reports roughly match a large arterial intersection (0.30-0.45).
NEAR_MISS_DB = Path(os.getenv("NEAR_MISS_DB", str(_WRITABLE_DIR / ".data" / "near_misses.sqlite3")))
NEAR_MISS_RISK = 0.12
NEAR_MISS_MAX_RISK = 0.6
NEAR_MISS_HALF_LIFE_DAYS = 180
NEAR_MISS_SNAP_M = 60.0  # Farthest an intersection may be from the reported spot.
NEAR_MISS_MERGE_M = 15.0  # Reports this close to an existing one count for the same intersection.
NEAR_MISS_ZONE_M = 25.0  # Route nodes this close to a reported intersection pass through it.
NEAR_MISS_UNDO_S = 600
NEAR_MISS_DAILY_LIMIT = 20


class NearMissLimit(Exception):
    pass


class _NearMissIndex:
    """Immutable snapshot of reported intersections with their current risk, for one request."""

    cell = 0.0005

    def __init__(self, zones: dict[tuple[float, float], tuple[float, int]]) -> None:
        self.grid: dict[
            tuple[int, int], list[tuple[tuple[float, float], float, int]]
        ] = defaultdict(list)
        for center, (risk, reports) in zones.items():
            self.grid[(math.floor(center[0] / self.cell), math.floor(center[1] / self.cell))].append(
                (center, risk, reports)
            )

    def zone_at(
        self, point: tuple[float, float]
    ) -> tuple[tuple[float, float], float, int] | None:
        if not self.grid:
            return None
        row, col = math.floor(point[0] / self.cell), math.floor(point[1] / self.cell)
        best = None
        best_distance = NEAR_MISS_ZONE_M
        for d_row in (-1, 0, 1):
            for d_col in (-1, 0, 1):
                for center, risk, reports in self.grid.get((row + d_row, col + d_col), ()):
                    distance = _distance_m(center, point)
                    if distance <= best_distance:
                        best, best_distance = (center, risk, reports), distance
        return best


class NearMissStore:
    """SQLite-backed near-miss reports, keyed by the intersection they were snapped to."""

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS near_misses (id {serial}, lat DOUBLE PRECISION NOT NULL, "
        "lon DOUBLE PRECISION NOT NULL, created_at DOUBLE PRECISION NOT NULL, client TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    )

    def __init__(self, path: Path, url: str | None = None) -> None:
        self.database = Database(path, url)
        self.lock = threading.Lock()
        self._salt: bytes | None = None
        self._index: tuple[float, _NearMissIndex] | None = None

    def _transaction(self):
        return self.database.transaction(self.SCHEMA)

    def client_key(self, address: str) -> str:
        """Salted hash of the client address, so raw IPs are never stored."""
        if self._salt is None:
            configured = os.getenv("NEAR_MISS_SALT")
            if configured:
                self._salt = configured.encode()
            else:
                with self.lock, self._transaction() as connection:
                    rows = connection.query("SELECT value FROM meta WHERE key = 'salt'")
                    row = rows[0] if rows else (secrets.token_hex(32),)
                    if not rows:
                        connection.execute("INSERT INTO meta (key, value) VALUES ('salt', ?)", row)
                self._salt = row[0].encode()
        return hmac.new(self._salt, address.encode(), hashlib.sha256).hexdigest()

    def _rows(self, connection: Transaction) -> list[tuple[int, float, float, float, str]]:
        return connection.query("SELECT id, lat, lon, created_at, client FROM near_misses")

    @staticmethod
    def _weight(created_at: float, now: float) -> float:
        age_days = max(0.0, now - created_at) / 86_400
        return 0.5 ** (age_days / NEAR_MISS_HALF_LIFE_DAYS)

    def zones(self, now: float | None = None) -> dict[tuple[float, float], dict[str, float]]:
        now = time.time() if now is None else now
        with self.lock, self._transaction() as connection:
            rows = self._rows(connection)
        zones: dict[tuple[float, float], dict[str, float]] = {}
        for _, lat, lon, created_at, _ in rows:
            zone = zones.setdefault((lat, lon), {"count": 0, "risk": 0.0})
            zone["count"] += 1
            zone["risk"] += NEAR_MISS_RISK * self._weight(created_at, now)
        for zone in zones.values():
            zone["risk"] = min(NEAR_MISS_MAX_RISK, zone["risk"])
        return zones

    def planning_hotspots(
        self, now: float | None = None, window_days: int = 365
    ) -> list[dict[str, Any]]:
        now = time.time() if now is None else now
        cutoff = now - window_days * 86_400
        with self.lock, self._transaction() as connection:
            rows = connection.query(
                "SELECT lat, lon FROM near_misses WHERE created_at >= ? AND created_at <= ?",
                (cutoff, now),
            )
        counts: dict[tuple[float, float], int] = defaultdict(int)
        for lat, lon in rows:
            counts[(lat, lon)] += 1
        return [
            {"lat": lat, "lon": lon, "reports": count}
            for (lat, lon), count in sorted(
                counts.items(), key=lambda item: (-item[1], item[0][0], item[0][1])
            )
        ]

    def zone_index(self) -> _NearMissIndex:
        # Rebuilt at most once a minute so decay stays current without a query per request.
        cached = self._index
        if cached and time.monotonic() - cached[0] < 60:
            return cached[1]
        index = _NearMissIndex({
            center: (zone["risk"], int(zone["count"]))
            for center, zone in self.zones().items()
        })
        self._index = (time.monotonic(), index)
        return index

    def add(self, lat: float, lon: float, client: str, now: float | None = None) -> dict[str, Any]:
        now = time.time() if now is None else now
        with self.lock, self._transaction() as connection:
            rows = self._rows(connection)
            center = (lat, lon)
            nearby = [(_distance_m((r_lat, r_lon), center), (r_lat, r_lon)) for _, r_lat, r_lon, _, _ in rows]
            close = [item for item in nearby if item[0] <= NEAR_MISS_MERGE_M]
            if close:
                center = min(close)[1]
            recent = [row for row in rows if row[4] == client and now - row[3] < 86_400]
            if any((row[1], row[2]) == center for row in recent):
                raise NearMissLimit("You already reported this intersection today.")
            if len(recent) >= NEAR_MISS_DAILY_LIMIT:
                raise NearMissLimit("Daily report limit reached. Try again tomorrow.")
            report_id = connection.insert(
                "INSERT INTO near_misses (lat, lon, created_at, client) VALUES (?, ?, ?, ?)",
                (center[0], center[1], now, client),
            )
            count = sum(1 for row in rows if (row[1], row[2]) == center) + 1
        self._index = None
        return {
            "id": report_id,
            "lat": center[0],
            "lon": center[1],
            "reports": count,
            "undo_until": now + NEAR_MISS_UNDO_S,
        }

    def remove(self, report_id: int, client: str, now: float | None = None) -> bool:
        """Undo a report; only its reporter, and only within the undo window."""
        now = time.time() if now is None else now
        with self.lock, self._transaction() as connection:
            deleted = connection.execute(
                "DELETE FROM near_misses WHERE id = ? AND client = ? AND created_at >= ?",
                (report_id, client, now - NEAR_MISS_UNDO_S),
            )
        self._index = None
        return bool(deleted)


NEAR_MISSES = NearMissStore(NEAR_MISS_DB, database_url())
if SERVERLESS and not database_url():
    logger.warning("[NearMiss] no DATABASE_URL set; reports are kept in /tmp and will be lost")


def _distance_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1 = map(math.radians, a)
    lat2, lon2 = map(math.radians, b)
    dlat, dlon = lat2 - lat1, lon2 - lon1
    hav = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 6_371_000 * 2 * math.atan2(math.sqrt(hav), math.sqrt(1 - hav))


def _bbox(origin: Point, destination: Point) -> tuple[float, float, float, float]:
    direct_m = _distance_m((origin.lat, origin.lon), (destination.lat, destination.lon))
    if direct_m > 12_000:
        raise HTTPException(422, "For this demo, choose places within 12 km of each other.")
    margin = max(0.008, min(0.04, direct_m / 111_000 * 0.65))
    lat_delta = margin
    lon_delta = margin / max(0.3, math.cos(math.radians((origin.lat + destination.lat) / 2)))
    south = min(origin.lat, destination.lat) - lat_delta
    west = min(origin.lon, destination.lon) - lon_delta
    north = max(origin.lat, destination.lat) + lat_delta
    east = max(origin.lon, destination.lon) + lon_delta
    return south, west, north, east


def _fetch_city_features(
    layer_url: str,
    out_fields: str,
    bounds: tuple[float, float, float, float] | None,
) -> list[dict[str, Any]]:
    """Query an Oakville layer inside bounds, or the whole layer when bounds is None."""
    params: dict[str, Any] = {
        "where": "1=1",
        "outFields": out_fields,
        "outSR": 4326,
        "returnGeometry": "true",
        "f": "geojson",
    }
    if bounds is not None:
        south, west, north, east = bounds
        envelope = {
            "xmin": west,
            "ymin": south,
            "xmax": east,
            "ymax": north,
            "spatialReference": {"wkid": 4326},
        }
        params.update({
            "geometry": json.dumps(envelope, separators=(",", ":")),
            "geometryType": "esriGeometryEnvelope",
            "inSR": 4326,
            "spatialRel": "esriSpatialRelIntersects",
        })
    features: list[dict[str, Any]] = []
    offset = 0
    page_size = 1000
    while True:
        try:
            response = requests.get(
                f"{layer_url}/query",
                params={**params, "resultOffset": offset, "resultRecordCount": page_size},
                headers=HEADERS,
                timeout=25,
            )
            response.raise_for_status()
            payload = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise RuntimeError(f"Oakville GIS layer request failed: {layer_url}") from exc
        if payload.get("error"):
            raise RuntimeError(f"Oakville GIS rejected a query for: {layer_url}")
        page = payload.get("features", [])
        if not isinstance(page, list):
            raise RuntimeError(f"Oakville GIS returned invalid features for: {layer_url}")
        features.extend(page)
        if not payload.get("exceededTransferLimit") or not page:
            return features
        offset += len(page)


def _feature_lines(feature: dict[str, Any]) -> list[list[list[float]]]:
    geometry = feature.get("geometry") or {}
    if geometry.get("type") == "LineString":
        return [geometry.get("coordinates", [])]
    if geometry.get("type") == "MultiLineString":
        return geometry.get("coordinates", [])
    return []


def _feature_bounds(feature: dict[str, Any]) -> tuple[float, float, float, float] | None:
    """(min_lon, min_lat, max_lon, max_lat) of a line feature, or None without coordinates."""
    xs: list[float] = []
    ys: list[float] = []
    for line in _feature_lines(feature):
        for coordinate in line:
            if len(coordinate) >= 2:
                xs.append(float(coordinate[0]))
                ys.append(float(coordinate[1]))
    geometry = feature.get("geometry") or {}
    if geometry.get("type") == "Point" and len(geometry.get("coordinates") or []) >= 2:
        xs.append(float(geometry["coordinates"][0]))
        ys.append(float(geometry["coordinates"][1]))
    if not xs:
        return None
    return min(xs), min(ys), max(xs), max(ys)


def _city_cache_file(name: str) -> Path:
    return CITY_CACHE_DIR / f"{name.lower().replace(' ', '_')}.json"


def _load_city_layer_from_disk(name: str) -> tuple[list[dict[str, Any]], float] | None:
    path = _city_cache_file(name)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    saved_at = payload.get("saved_at", 0)
    if payload.get("url") != CITY_LAYERS[name][0] or time.time() - saved_at > CITY_CACHE_MAX_AGE_S:
        return None
    return payload.get("features", []), saved_at


def _save_city_layer_to_disk(name: str, features: list[dict[str, Any]], saved_at: float) -> None:
    path = _city_cache_file(name)
    try:
        CITY_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps({"url": CITY_LAYERS[name][0], "saved_at": saved_at, "features": features}),
            encoding="utf-8",
        )
        temporary.replace(path)
    except OSError as exc:
        logger.warning("[CityCache] could not save %s to %s: %s", name, path, exc)


def _refresh_city_layer(name: str) -> None:
    from_disk = _load_city_layer_from_disk(name)
    if from_disk is not None:
        features, saved_at = from_disk
        source = "disk"
    else:
        url, out_fields = CITY_LAYERS[name]
        started = time.monotonic()
        try:
            features = _fetch_city_features(url, out_fields, None)
        except RuntimeError as exc:
            # Keep any older copy in memory; requests fall back to live per-area queries otherwise.
            logger.warning("[CityCache] download failed for %s: %s", name, exc)
            return
        saved_at = time.time()
        _save_city_layer_to_disk(name, features, saved_at)
        source = f"download in {time.monotonic() - started:.1f}s"
    indexed = [(bounds, feature) for feature in features if (bounds := _feature_bounds(feature))]
    CITY_CACHE[name] = indexed
    CITY_CACHE_SAVED_AT[name] = saved_at
    logger.info("[CityCache] %s ready: %d features (%s)", name, len(indexed), source)


def _city_cache_worker() -> None:
    while True:
        stale = [
            name for name in CITY_LAYERS
            if time.time() - CITY_CACHE_SAVED_AT.get(name, 0) > CITY_CACHE_MAX_AGE_S
        ]
        if stale:
            with ThreadPoolExecutor(max_workers=len(stale)) as pool:
                list(pool.map(_refresh_city_layer, stale))
        missing = any(name not in CITY_CACHE for name in CITY_LAYERS)
        time.sleep(120 if missing else min(3600, CITY_CACHE_MAX_AGE_S))


_city_cache_lock = threading.Lock()


def _ensure_city_cache() -> None:
    """Serverless: load missing or stale layers during the request, since no worker thread runs."""
    if not SERVERLESS:
        return
    with _city_cache_lock:
        stale = [
            name for name in CITY_LAYERS
            if time.time() - CITY_CACHE_SAVED_AT.get(name, 0) > CITY_CACHE_MAX_AGE_S
        ]
        if stale:
            with ThreadPoolExecutor(max_workers=len(stale)) as pool:
                list(pool.map(_refresh_city_layer, stale))


def _cached_city_features(
    name: str, bounds: tuple[float, float, float, float]
) -> list[dict[str, Any]] | None:
    """Features of a cached layer whose extent touches bounds; None when the layer isn't cached."""
    indexed = CITY_CACHE.get(name)
    if indexed is None:
        return None
    south, west, north, east = bounds
    return [
        feature
        for (min_lon, min_lat, max_lon, max_lat), feature in indexed
        if min_lon <= east and max_lon >= west and min_lat <= north and max_lat >= south
    ]


def _segment_index(
    features: list[dict[str, Any]], cell_size: float = 0.002
) -> SegmentIndex:
    index: SegmentIndex = defaultdict(list)
    segment_id = 0
    for feature in features:
        properties = feature.get("properties") or {}
        for line in _feature_lines(feature):
            for first, second in zip(line, line[1:]):
                if len(first) < 2 or len(second) < 2:
                    continue
                a = (float(first[0]), float(first[1]))
                b = (float(second[0]), float(second[1]))
                min_x, max_x = sorted((a[0], b[0]))
                min_y, max_y = sorted((a[1], b[1]))
                for x_cell in range(math.floor(min_x / cell_size), math.floor(max_x / cell_size) + 1):
                    for y_cell in range(math.floor(min_y / cell_size), math.floor(max_y / cell_size) + 1):
                        index[(x_cell, y_cell)].append((segment_id, a, b, properties))
                segment_id += 1
    return index


def _distance_to_segment_m(
    point: tuple[float, float], a: tuple[float, float], b: tuple[float, float]
) -> float:
    latitude = math.radians(point[1])
    x_scale = 111_320 * math.cos(latitude)
    px, py = 0.0, 0.0
    ax, ay = (a[0] - point[0]) * x_scale, (a[1] - point[1]) * 111_320
    bx, by = (b[0] - point[0]) * x_scale, (b[1] - point[1]) * 111_320
    dx, dy = bx - ax, by - ay
    length_squared = dx * dx + dy * dy
    if length_squared == 0:
        return math.hypot(ax, ay)
    fraction = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length_squared))
    return math.hypot(ax + fraction * dx, ay + fraction * dy)


def _nearest_feature(
    index: SegmentIndex,
    point: tuple[float, float],
    max_distance_m: float,
    cell_size: float = 0.002,
) -> dict[str, Any] | None:
    x_cell, y_cell = math.floor(point[0] / cell_size), math.floor(point[1] / cell_size)
    seen: set[int] = set()
    nearest: dict[str, Any] | None = None
    best_distance = max_distance_m
    for x in range(x_cell - 1, x_cell + 2):
        for y in range(y_cell - 1, y_cell + 2):
            for segment_id, a, b, properties in index.get((x, y), []):
                if segment_id in seen:
                    continue
                seen.add(segment_id)
                distance = _distance_to_segment_m(point, a, b)
                if distance < best_distance:
                    best_distance = distance
                    nearest = properties
    return nearest


def _attach_city_attributes(
    graph: nx.DiGraph,
    datasets: dict[str, list[dict[str, Any]]],
) -> dict[str, int]:
    indexes = {
        name: _segment_index(features)
        for name, features in datasets.items()
        if name != "Oakville trails" or features
    }
    matched = {name: 0 for name in indexes}
    for start, end, edge in graph.edges(data=True):
        a = graph.nodes[start]["point"]
        b = graph.nodes[end]["point"]
        midpoint = ((a[1] + b[1]) / 2, (a[0] + b[0]) / 2)
        tags = edge["tags"]
        for name, max_distance in (
            ("Oakville trails", 10),
            ("Oakville sidewalks", 14),
            ("Oakville cycling facilities", 10),
            ("Oakville road network", 18),
        ):
            feature = _nearest_feature(indexes.get(name, {}), midpoint, max_distance)
            if feature is None:
                continue
            matched[name] += 1
            if name == "Oakville trails":
                tags["oakville:trail_asset_type"] = str(feature.get("ASSET_TYPE") or "")
                tags["oakville:trail_surface"] = str(feature.get("SURFACE_TYPE") or "")
                tags["oakville:winter_maintenance"] = str(
                    feature.get("WINTERMAINTENANCE") or ""
                )
                tags["oakville:trail_status"] = str(feature.get("STATUS") or "")
            elif name == "Oakville sidewalks":
                tags["oakville:sidewalk"] = str(feature.get("ASSET_TYPE") or "yes")
                tags["oakville:sidewalk_surface"] = str(feature.get("SURFACE_TYPE") or "")
                tags["oakville:sidewalk_winter_maintenance"] = str(
                    feature.get("WINTERMAINTENANCE") or ""
                )
            elif name == "Oakville cycling facilities":
                tags["oakville:cycle_facility"] = str(feature.get("type_bk") or "")
            elif name == "Oakville road network":
                speed_limit = feature.get("SPEED_LIMIT")
                if isinstance(speed_limit, (int, float)):
                    tags["oakville:speed_limit"] = int(speed_limit)
                tags["oakville:street_name"] = str(feature.get("STREET_NAME") or "")
    return matched


def _add_city_edge(
    graph: nx.DiGraph,
    start: tuple[float, float],
    end: tuple[float, float],
    length: float,
    tags: dict[str, Any],
) -> None:
    if graph.has_edge(start, end):
        edge = graph[start][end]
        edge["length"] = min(edge["length"], length)
        edge["tags"].update({key: value for key, value in tags.items() if value not in (None, "")})
    else:
        graph.add_edge(start, end, length=length, tags=dict(tags))


def _city_feature_tags(source: str, properties: dict[str, Any]) -> dict[str, Any]:
    if source == "Oakville trails":
        return {
            "highway": "path",
            "oakville:trail_asset_type": properties.get("ASSET_TYPE", ""),
            "oakville:trail_surface": properties.get("SURFACE_TYPE", ""),
            "oakville:winter_maintenance": properties.get("WINTERMAINTENANCE", ""),
        }
    if source == "Oakville sidewalks":
        return {
            "highway": "footway",
            "oakville:sidewalk": properties.get("ASSET_TYPE") or "Sidewalk",
            "oakville:sidewalk_surface": properties.get("SURFACE_TYPE", ""),
            "oakville:sidewalk_winter_maintenance": properties.get("WINTERMAINTENANCE", ""),
        }
    if source == "Oakville cycling facilities":
        return {
            "highway": "cycleway",
            "oakville:cycle_facility": properties.get("type_bk", ""),
        }
    speed_limit = properties.get("SPEED_LIMIT")
    return {
        "highway": "primary" if isinstance(speed_limit, (int, float)) and speed_limit >= 60 else "residential",
        "oakville:speed_limit": speed_limit,
        "oakville:street_name": properties.get("STREET_NAME", ""),
    }


def _build_city_graph(
    datasets: dict[str, list[dict[str, Any]]], mode: str
) -> tuple[nx.DiGraph, dict[str, int]]:
    graph = nx.DiGraph()
    endpoint_sources: dict[tuple[float, float], set[str]] = defaultdict(set)
    edge_counts = {name: 0 for name in datasets}

    for source, features in datasets.items():
        for feature in features:
            properties = feature.get("properties") or {}
            asset_type = properties.get("ASSET_TYPE")
            facility_type = properties.get("type_bk")
            if source == "Oakville sidewalks" and mode == "biking":
                continue
            if source == "Oakville cycling facilities" and mode != "biking":
                continue
            if source == "Oakville trails" and (
                asset_type in {"Service Access", "On Road"}
                or mode == "biking" and asset_type not in {"Multi-use", "Crosstown or Corridor"}
            ):
                continue
            if source == "Oakville cycling facilities" and facility_type not in {
                "Bike Lane", "Buffered Bike Lane", "Paved Shoulder", "Sharrow", "Signed Route",
            }:
                continue
            speed_limit = properties.get("SPEED_LIMIT")
            if (
                source == "Oakville road network"
                and isinstance(speed_limit, (int, float))
                and speed_limit >= FREEWAY_SPEED_KMH
            ):
                continue  # QEW, 403, 407: no walking or cycling allowed.

            tags = _city_feature_tags(source, properties)
            for line in _feature_lines(feature):
                points = [
                    (round(float(coordinate[0]), 6), round(float(coordinate[1]), 6))
                    for coordinate in line
                    if len(coordinate) >= 2
                ]
                if len(points) < 2:
                    continue
                for lon, lat in points:
                    graph.add_node((lon, lat), point=(lat, lon), tags={})
                endpoint_sources[points[0]].add(source)
                endpoint_sources[points[-1]].add(source)
                oneway = str(properties.get("ONEWAY") or "").upper()
                for start, end in zip(points, points[1:]):
                    length = _distance_m((start[1], start[0]), (end[1], end[0]))
                    if not length:
                        continue
                    _add_city_edge(graph, start, end, length, tags)
                    edge_counts[source] += 1
                    if mode == "walking" or source != "Oakville road network" or oneway != "FT":
                        _add_city_edge(graph, end, start, length, tags)
                    if mode == "biking" and source == "Oakville road network" and oneway == "FT":
                        continue

    cell_size = 0.0001
    endpoint_buckets: dict[tuple[int, int], list[tuple[float, float]]] = defaultdict(list)
    for endpoint in endpoint_sources:
        cell = (math.floor(endpoint[0] / cell_size), math.floor(endpoint[1] / cell_size))
        endpoint_buckets[cell].append(endpoint)

    connected: set[tuple[tuple[float, float], tuple[float, float]]] = set()
    for start in endpoint_sources:
        x_cell, y_cell = math.floor(start[0] / cell_size), math.floor(start[1] / cell_size)
        for x in range(x_cell - 1, x_cell + 2):
            for y in range(y_cell - 1, y_cell + 2):
                for end in endpoint_buckets.get((x, y), []):
                    pair = tuple(sorted((start, end)))
                    if start == end or pair in connected:
                        continue
                    connected.add(pair)
                    distance = _distance_m((start[1], start[0]), (end[1], end[0]))
                    if distance <= 8:
                        connector_tags = {"highway": "residential", "oakville:network_connector": True}
                        _add_city_edge(graph, start, end, distance, connector_tags)
                        _add_city_edge(graph, end, start, distance, connector_tags)

    _join_dead_ends(graph)
    _tag_road_crossings(graph)
    return graph, edge_counts


def _segments_cross(p1: NodeId, p2: NodeId, q1: NodeId, q2: NodeId) -> bool:
    def turn(a: NodeId, b: NodeId, c: NodeId) -> float:
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    return turn(p1, p2, q1) * turn(p1, p2, q2) < 0 and turn(q1, q2, p1) * turn(q1, q2, p2) < 0


def _cells_under(a: NodeId, b: NodeId, cell: float) -> list[tuple[int, int]]:
    rows = sorted((math.floor(a[0] / cell), math.floor(b[0] / cell)))
    cols = sorted((math.floor(a[1] / cell), math.floor(b[1] / cell)))
    return [(row, col) for row in range(rows[0], rows[1] + 1) for col in range(cols[0], cols[1] + 1)]


def _tag_road_crossings(graph: nx.DiGraph) -> int:
    """Tag sidewalk lines and connectors that cross a collector or arterial without a shared node.

    The town's sidewalk lines run straight across roads at crosswalks, so routing would otherwise
    see those crossings as free. Trails and streets are left out: where they pass a big road without
    a shared vertex it is usually a bridge or underpass, and the data has no bridge flags.
    """
    cell = 0.001
    roads: dict[tuple[int, int], list[tuple[NodeId, NodeId, float]]] = defaultdict(list)
    for start, end, data in graph.edges(data=True):
        tags = data["tags"]
        if start > end or tags.get("oakville:network_connector"):
            continue
        rank = ROAD_CLASS_RANK[_road_class(tags)]
        if rank < 2:
            continue
        risk = CROSSING_RISK[rank]
        if (_speed_limit(tags) or 0) >= 60 or _many_lanes(tags):
            risk *= FAST_WIDE_CROSSING_FACTOR
        for key in _cells_under(start, end, cell):
            roads[key].append((start, end, risk))

    tagged = 0
    for start, end, data in graph.edges(data=True):
        tags = data["tags"]
        sidewalk_line = tags.get("highway") == "footway" and not tags.get("oakville:trail_asset_type")
        if not (sidewalk_line or tags.get("oakville:network_connector")):
            continue
        worst = 0.0
        for key in _cells_under(start, end, cell):
            for a, b, risk in roads.get(key, ()):
                if risk > worst and {a, b}.isdisjoint((start, end)) and _segments_cross(start, end, a, b):
                    worst = risk
        if worst:
            # Copy so tags shared with other edges of the same line are not changed.
            data["tags"] = {**tags, "oakville:crossing_risk": worst}
            tagged += 1
    logger.info("[Crossings] tagged %d sidewalk crossings of big roads", tagged)
    return tagged


def _project_onto_segment(
    point: tuple[float, float], a: tuple[float, float], b: tuple[float, float]
) -> tuple[float, float]:
    """(distance in metres, fraction along a→b) of the closest point; coordinates are (lon, lat)."""
    x_scale = 111_320 * math.cos(math.radians(point[1]))
    ax, ay = (a[0] - point[0]) * x_scale, (a[1] - point[1]) * 111_320
    bx, by = (b[0] - point[0]) * x_scale, (b[1] - point[1]) * 111_320
    dx, dy = bx - ax, by - ay
    length_squared = dx * dx + dy * dy
    if length_squared == 0:
        return math.hypot(ax, ay), 0.0
    fraction = max(0.0, min(1.0, -(ax * dx + ay * dy) / length_squared))
    return math.hypot(ax + fraction * dx, ay + fraction * dy), fraction


def _is_connector(graph: nx.DiGraph, start: NodeId, end: NodeId) -> bool:
    data = graph.get_edge_data(start, end) or graph.get_edge_data(end, start)
    return bool(data["tags"].get("oakville:network_connector"))


def _line_ends(graph: nx.DiGraph) -> list[NodeId]:
    """Nodes at the end of a street or path line (one real neighbour, connectors ignored)."""
    ends = []
    for node in graph.nodes:
        neighbors = set(graph.succ[node]) | set(graph.pred[node])
        real = [other for other in neighbors if not _is_connector(graph, node, other)]
        if len(real) == 1:
            ends.append(node)
    return ends


def _join_dead_ends(graph: nx.DiGraph) -> int:
    """Connect line ends to a nearby road or path they stop against (T-junctions).

    Oakville trails and bike lanes usually end part-way along a road segment rather than at
    one of its vertices, so endpoint-to-endpoint joining leaves them as unreachable islands.
    A second pass links ends still stranded off the main network to its nearest line.
    Crossing lines are deliberately not joined: creek trails pass under road bridges.
    """
    unjoined = [
        node for node in _line_ends(graph)
        if len(set(graph.succ[node]) | set(graph.pred[node])) == 1
    ]
    joined = _attach_to_segments(graph, unjoined, DEAD_END_SNAP_M)
    if not graph.number_of_nodes():
        return joined
    main = max(nx.strongly_connected_components(graph), key=len)
    stranded = [node for node in _line_ends(graph) if node not in main]
    return joined + _attach_to_segments(graph, stranded, ISLAND_BRIDGE_M, only_within=main)


def _attach_to_segments(
    graph: nx.DiGraph,
    nodes: list[NodeId],
    max_distance_m: float,
    only_within: set[NodeId] | None = None,
) -> int:
    """Link each node to the closest line within max_distance_m, splitting that line if needed."""
    segments: set[tuple[Any, Any]] = set()
    for start, end in graph.edges():
        if _is_connector(graph, start, end):
            continue
        if only_within is not None and (start not in only_within or end not in only_within):
            continue
        segments.add((start, end) if start <= end else (end, start))
    cell = 0.0003
    grid: dict[tuple[int, int], list[tuple[Any, Any]]] = defaultdict(list)
    for a, b in segments:
        for x in range(math.floor(min(a[0], b[0]) / cell), math.floor(max(a[0], b[0]) / cell) + 1):
            for y in range(math.floor(min(a[1], b[1]) / cell), math.floor(max(a[1], b[1]) / cell) + 1):
                grid[(x, y)].append((a, b))

    splits: dict[tuple[Any, Any], list[tuple[float, tuple[float, float]]]] = defaultdict(list)
    joins: list[tuple[Any, Any, float]] = []
    for node in nodes:
        x, y = math.floor(node[0] / cell), math.floor(node[1] / cell)
        best: tuple[float, float, tuple[Any, Any]] | None = None
        seen: set[tuple[Any, Any]] = set()
        for gx in range(x - 1, x + 2):
            for gy in range(y - 1, y + 2):
                for segment in grid.get((gx, gy), ()):
                    if segment in seen or node in segment:
                        continue
                    seen.add(segment)
                    distance, fraction = _project_onto_segment(node, *segment)
                    if distance <= max_distance_m and (best is None or distance < best[0]):
                        best = (distance, fraction, segment)
        if best is None:
            continue
        distance, fraction, (a, b) = best
        segment_m = _distance_m((a[1], a[0]), (b[1], b[0]))
        if fraction * segment_m <= 1.5:
            joins.append((node, a, distance))
        elif (1 - fraction) * segment_m <= 1.5:
            joins.append((node, b, distance))
        else:
            target = (
                round(a[0] + (b[0] - a[0]) * fraction, 6),
                round(a[1] + (b[1] - a[1]) * fraction, 6),
            )
            splits[(a, b)].append((fraction, target))
            joins.append((node, target, distance))

    for (a, b), points in splits.items():
        forward = graph.get_edge_data(a, b)
        backward = graph.get_edge_data(b, a)
        chain = [a] + [p for _, p in sorted(set(points)) if p not in (a, b)] + [b]
        if forward:
            graph.remove_edge(a, b)
        if backward:
            graph.remove_edge(b, a)
        for start, end in zip(chain, chain[1:]):
            if start == end:
                continue
            for node in (start, end):
                if node not in graph:
                    graph.add_node(node, point=(node[1], node[0]), tags={})
            length = _distance_m((start[1], start[0]), (end[1], end[0])) or 0.01
            if forward:
                graph.add_edge(start, end, length=length, tags=dict(forward["tags"]))
            if backward:
                graph.add_edge(end, start, length=length, tags=dict(backward["tags"]))

    connector_tags = {"highway": "residential", "oakville:network_connector": True}
    for node, target, distance in joins:
        if node == target:
            continue
        _add_city_edge(graph, node, target, max(distance, 0.01), connector_tags)
        _add_city_edge(graph, target, node, max(distance, 0.01), connector_tags)
    return len(joins)


def _fetch_graph(origin: Point, destination: Point, mode: str) -> tuple[nx.DiGraph, dict[str, Any]]:
    south, west, north, east = _bbox(origin, destination)
    cache_key = (mode, round(south, 5), round(west, 5), round(north, 5), round(east, 5))
    cached = GRAPH_CACHE.get(cache_key)
    if cached and cached[0] > time.monotonic():
        return cached[1], cached[2]

    query = (
        f'[out:json][timeout:25];way["highway"~"^({OSM_HIGHWAYS})"]'
        f'({south},{west},{north},{east});out body;>;out body qt;'
    )
    endpoints = [
        os.getenv("OVERPASS_URL", "https://overpass-api.de/api/interpreter"),
        "https://overpass.kumi.systems/api/interpreter",
    ]
    global _overpass_skip_until
    elements = None
    last_error: Exception | None = None
    if time.monotonic() < _overpass_skip_until:
        last_error = RuntimeError("OpenStreetMap skipped after a recent failure.")
        logger.info("[Overpass] skipped; cooling down after a recent failure")
    else:
        for endpoint in dict.fromkeys(endpoints):
            try:
                response = requests.post(
                    endpoint, data={"data": query}, headers=HEADERS, timeout=OVERPASS_TIMEOUT_S
                )
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload.get("elements"), list):
                    raise ValueError("OpenStreetMap returned no element list")
                elements = payload["elements"]
                if elements:
                    break
            except (requests.RequestException, ValueError) as exc:
                last_error = exc
        if not elements:
            _overpass_skip_until = time.monotonic() + OVERPASS_COOLDOWN_S
            logger.warning(
                "[Overpass] no usable data (%s); skipping for %.0fs", last_error, OVERPASS_COOLDOWN_S
            )

    nodes: dict[int, tuple[float, float]] = {}
    node_tags: dict[int, dict[str, str]] = {}
    ways: list[dict[str, Any]] = []
    for element in elements or []:
        if element.get("type") == "node":
            nodes[element["id"]] = (element["lat"], element["lon"])
            node_tags[element["id"]] = element.get("tags", {})
        elif element.get("type") == "way":
            ways.append(element)

    graph = nx.DiGraph()
    for way in ways:
        tags = way.get("tags", {})
        road = tags.get("highway", "")
        if road in BLOCKED or tags.get("access") in {"no", "private"}:
            continue
        if mode == "walking" and tags.get("foot") == "no":
            continue
        if mode == "biking" and tags.get("bicycle") == "no":
            continue
        ids = way.get("nodes", [])
        for start, end in zip(ids, ids[1:]):
            if start not in nodes or end not in nodes:
                continue
            length = _distance_m(nodes[start], nodes[end])
            if not length:
                continue
            graph.add_node(start, point=nodes[start], tags=node_tags.get(start, {}))
            graph.add_node(end, point=nodes[end], tags=node_tags.get(end, {}))
            graph.add_edge(start, end, length=length, tags=dict(tags))
            cycleway_types = {
                tags.get("cycleway"),
                tags.get("cycleway:left"),
                tags.get("cycleway:right"),
                tags.get("cycleway:both"),
            }
            opposite_cycleway = bool(
                cycleway_types.intersection({"opposite", "opposite_lane", "opposite_track"})
            )
            bicycle_oneway = tags.get("oneway:bicycle")
            if bicycle_oneway is None:
                bicycle_oneway = "no" if opposite_cycleway else tags.get("oneway", "no")
            if mode == "walking" or bicycle_oneway in {"no", "0", "false", ""}:
                graph.add_edge(end, start, length=length, tags=dict(tags))
            elif bicycle_oneway in {"-1", "reverse"}:
                graph.add_edge(end, start, length=length, tags=dict(tags))
                graph.remove_edge(start, end)

    datasets: dict[str, list[dict[str, Any]]] = {}
    sources: list[dict[str, Any]] = []
    source_errors: list[str] = []
    _ensure_city_cache()
    for name, (url, out_fields) in CITY_LAYERS.items():
        try:
            features = _cached_city_features(name, (south, west, north, east))
            if features is None:
                features = _fetch_city_features(url, out_fields, (south, west, north, east))
            datasets[name] = features
            sources.append(
                {
                    "name": name,
                    "url": url,
                    "features": len(features),
                    "matched_route_segments": 0,
                    "status": "available",
                }
            )
        except RuntimeError as exc:
            source_errors.append(str(exc))
            sources.append(
                {
                    "name": name,
                    "url": url,
                    "features": 0,
                    "matched_route_segments": 0,
                    "status": "unavailable",
                }
            )
    if graph:
        matched = _attach_city_attributes(graph, datasets)
        routing_network = "OpenStreetMap with Oakville GIS overlays"
        osm_start = _nearest_node(graph, (origin.lat, origin.lon))
        osm_end = _nearest_node(graph, (destination.lat, destination.lon))
        if not nx.has_path(graph, osm_start, osm_end):
            city_graph, city_matched = _build_city_graph(datasets, mode)
            if city_graph:
                city_start = _nearest_node(city_graph, (origin.lat, origin.lon))
                city_end = _nearest_node(city_graph, (destination.lat, destination.lon))
                if nx.has_path(city_graph, city_start, city_end):
                    graph, matched = city_graph, city_matched
                    routing_network = "Oakville GIS network (OpenStreetMap disconnected)"
                    source_errors.append(
                        "OpenStreetMap routing graph was disconnected; using Oakville GIS features."
                    )
    else:
        if last_error is None:
            last_error = RuntimeError("OpenStreetMap returned no routable ways.")
        source_errors.append("OpenStreetMap routing data unavailable; using Oakville GIS features.")
        graph, matched = _build_city_graph(datasets, mode)
        routing_network = "Oakville GIS network (OpenStreetMap unavailable)"
    if not graph:
        raise HTTPException(
            503,
            "No route network could be loaded from OpenStreetMap or the Town of Oakville GIS services.",
        ) from last_error
    _apply_crossing_controls(graph, datasets)
    for source in sources:
        source["matched_route_segments"] = matched.get(source["name"], 0)
    now = time.monotonic()
    metadata = {
        "sources": sources,
        "source_errors": source_errors,
        "routing_network": routing_network,
        "attribution": "Contains information licensed under the Open Government Licence — Town of Oakville.",
        "collision_data_available": False,
    }
    GRAPH_CACHE[cache_key] = (now + 600, graph, metadata)
    for key, (expires_at, _, _) in list(GRAPH_CACHE.items()):
        if expires_at <= now:
            del GRAPH_CACHE[key]
    return graph, metadata


NODE_GRID_CELL = 0.002


def _node_grid(
    graph: nx.Graph,
) -> tuple[dict[tuple[int, int], list[NodeId]], tuple[int, int, int, int]]:
    # Cached on the graph itself so the 10-minute GRAPH_CACHE entry reuses it across requests.
    cached = graph.graph.get("_node_grid")
    if cached and cached[0] == graph.number_of_nodes():
        return cached[1], cached[2]
    grid: dict[tuple[int, int], list[NodeId]] = defaultdict(list)
    for node, data in graph.nodes(data=True):
        lat, lon = data["point"]
        grid[(math.floor(lat / NODE_GRID_CELL), math.floor(lon / NODE_GRID_CELL))].append(node)
    rows = [cell[0] for cell in grid]
    cols = [cell[1] for cell in grid]
    extent = (min(rows), max(rows), min(cols), max(cols))
    graph.graph["_node_grid"] = (graph.number_of_nodes(), grid, extent)
    return grid, extent


def _main_component(graph: nx.Graph) -> set[NodeId]:
    """Largest set of mutually reachable nodes; cached on the graph like the node grid."""
    cached = graph.graph.get("_main_component")
    if cached and cached[0] == graph.number_of_nodes():
        return cached[1]
    components = (
        nx.strongly_connected_components(graph) if graph.is_directed() else nx.connected_components(graph)
    )
    largest = max(components, key=len)
    graph.graph["_main_component"] = (graph.number_of_nodes(), largest)
    return largest


def _snap_to_network(graph: nx.Graph, point: tuple[float, float]) -> NodeId:
    """Nearest node from which the rest of the network is reachable, never a stranded fragment."""
    return _nearest_node(graph, point, _main_component(graph))


def _nearest_node(
    graph: nx.Graph, point: tuple[float, float], allowed: set[NodeId] | None = None
) -> NodeId:
    if not graph.number_of_nodes():
        raise ValueError("Cannot snap to an empty graph.")
    candidates = graph.nodes if allowed is None else allowed
    grid, (min_row, max_row, min_col, max_col) = _node_grid(graph)
    row, col = math.floor(point[0] / NODE_GRID_CELL), math.floor(point[1] / NODE_GRID_CELL)
    max_ring = max(abs(row - min_row), abs(row - max_row), abs(col - min_col), abs(col - max_col))
    # Lower bound on metres per degree for any node near this point (1° latitude safety margin).
    metres_per_degree = 110_000 * math.cos(math.radians(min(89.0, abs(point[0]) + 1)))
    best: NodeId | None = None
    best_distance = math.inf
    for ring in range(max_ring + 1):
        if best is not None and (ring - 1) * NODE_GRID_CELL * metres_per_degree > best_distance:
            break
        if (2 * ring + 1) ** 2 > 4 * len(grid) + 64:
            # Point is far from every node; a full scan is now cheaper than more rings.
            return min(candidates, key=lambda node: _distance_m(graph.nodes[node]["point"], point))
        for d_row in range(-ring, ring + 1):
            step = 1 if abs(d_row) == ring else 2 * ring
            for d_col in range(-ring, ring + 1, max(step, 1)):
                for node in grid.get((row + d_row, col + d_col), ()):
                    if allowed is not None and node not in allowed:
                        continue
                    distance = _distance_m(graph.nodes[node]["point"], point)
                    if distance < best_distance:
                        best, best_distance = node, distance
    return best  # type: ignore[return-value]


class _RoutingView:
    """Read-only routing view over a cached graph plus per-request virtual nodes and edges.

    Avoids copying the cached graph on every request and memoizes edge metrics. Degrees include
    overlay edges so node risk matches what a copied graph with the extra edges would report.
    """

    def __init__(
        self,
        graph: nx.Graph,
        mode: str,
        after_dark: bool,
        bad_weather: bool,
        extra_nodes: dict[NodeId, dict[str, Any]] | None = None,
        extra_edges: list[tuple[NodeId, NodeId, dict[str, Any]]] | None = None,
    ) -> None:
        self.graph = graph
        self.mode = mode
        self.after_dark = after_dark
        self.bad_weather = bad_weather
        self.directed = graph.is_directed()
        self.extra_nodes = extra_nodes or {}
        self.extra_succ: dict[NodeId, dict[NodeId, dict[str, Any]]] = defaultdict(dict)
        self.extra_pred: dict[NodeId, dict[NodeId, dict[str, Any]]] = defaultdict(dict)
        for start, end, data in extra_edges or []:
            self.extra_succ[start][end] = data
            self.extra_pred[end][start] = data
            if not self.directed:
                self.extra_succ[end][start] = data
                self.extra_pred[start][end] = data
        cost_caches = graph.graph.setdefault("_edge_cost_cache", {})
        self._cost_cache: dict[tuple[NodeId, NodeId], tuple[float, float]] = cost_caches.setdefault(
            (mode, after_dark, bad_weather), {}
        )
        self._node_risk_cache: dict[NodeId, float] = graph.graph.setdefault("_node_risk_cache", {})
        self._big_road_cache: dict[NodeId, tuple[int, float]] = graph.graph.setdefault("_big_road_cache", {})
        # Reports can change between requests, so near-miss zones are resolved per request.
        self._near_miss_index = NEAR_MISSES.zone_index()
        self._zones: dict[NodeId, tuple[tuple[float, float], float, int] | None] = {}
        self._metrics: dict[tuple[NodeId, NodeId], tuple[float, float]] = {}

    def __contains__(self, node: NodeId) -> bool:
        return node in self.extra_nodes or node in self.graph

    def node_data(self, node: NodeId) -> dict[str, Any]:
        return self.extra_nodes[node] if node in self.extra_nodes else self.graph.nodes[node]

    def zone(self, node: NodeId) -> tuple[tuple[float, float], float, int] | None:
        if node not in self._zones:
            self._zones[node] = self._near_miss_index.zone_at(self.node_data(node)["point"])
        return self._zones[node]

    def near_miss_risk(self, start: NodeId, end: NodeId) -> float:
        """Charge a reported intersection's penalty once, on the edge that enters its zone."""
        entered = self.zone(end)
        if entered is None:
            return 0.0
        left = self.zone(start)
        return 0.0 if left is not None and left[0] == entered[0] else entered[1]

    def node_risk(self, node: NodeId) -> float:
        # Overlay nodes and connectors are ignored by _node_risk, so the base value is reusable.
        cached = self._node_risk_cache.get(node)
        if cached is None:
            cached = _node_risk(self.graph, node)
            self._node_risk_cache[node] = cached
        return cached

    def crossing_risk(self, data: dict[str, Any], end: NodeId) -> float:
        """Penalty for stepping onto a bigger road from a smaller way: crossing or joining it."""
        cached = self._big_road_cache.get(end)
        if cached is None:
            cached = _big_road_at(self.graph, end)
            self._big_road_cache[end] = cached
        rank, risk = cached
        if not risk:
            return 0.0
        own = 0 if data["tags"].get("oakville:network_connector") else ROAD_CLASS_RANK[_road_class(data["tags"])]
        return risk if own < rank else 0.0

    def neighbors(self, node: NodeId) -> list[NodeId]:
        base = list(self.graph.adj[node]) if node in self.graph else []
        return base + list(self.extra_succ.get(node, ()))

    def predecessors(self, node: NodeId) -> list[NodeId]:
        if node in self.graph:
            base = list(self.graph.pred[node] if self.directed else self.graph.adj[node])
        else:
            base = []
        return base + list(self.extra_pred.get(node, ()))

    def edge(self, start: NodeId, end: NodeId) -> dict[str, Any]:
        overlay = self.extra_succ.get(start)
        if overlay and end in overlay:
            return overlay[end]
        return self.graph[start][end]

    def metrics(self, start: NodeId, end: NodeId) -> tuple[float, float]:
        key = (start, end)
        cached = self._metrics.get(key)
        if cached is not None:
            return cached
        data = self.edge(start, end)
        overlay = self.extra_succ.get(start)
        if overlay and end in overlay:
            cost = _edge_cost(data, self.mode, self.after_dark, self.bad_weather)
        else:
            cost = self._cost_cache.get(key)
            if cost is None:
                cost = _edge_cost(data, self.mode, self.after_dark, self.bad_weather)
                self._cost_cache[key] = cost
        risk_factor, speed_kmh = cost
        distance = data["length"]
        risk = distance / 1000 * risk_factor + self.node_risk(end) + self.near_miss_risk(start, end)
        if not (overlay and end in overlay):
            risk += self.crossing_risk(data, end) + data["tags"].get("oakville:crossing_risk", 0.0)
        minutes = distance / (speed_kmh * 1000 / 60)
        result = (minutes, risk)
        self._metrics[key] = result
        return result


def _as_view(graph: Any, mode: str, after_dark: bool, bad_weather: bool) -> _RoutingView:
    if isinstance(graph, _RoutingView):
        return graph
    return _RoutingView(graph, mode, after_dark, bad_weather)


def _dijkstra(
    view: _RoutingView,
    source: NodeId,
    metric: int | tuple[float, float],
    reverse: bool = False,
    cutoff: float | None = None,
    allowed: set[NodeId] | None = None,
    target: NodeId | None = None,
) -> tuple[dict[NodeId, float], dict[NodeId, NodeId | None]]:
    """Dijkstra on minutes (metric=0), risk (metric=1) or a (minutes, risk) weighted sum of both;
    returns finalized distances only."""
    best: dict[NodeId, float] = {source: 0.0}
    parent: dict[NodeId, NodeId | None] = {source: None}
    done: dict[NodeId, float] = {}
    heap: list[tuple[float, int, NodeId]] = [(0.0, 0, source)]
    sequence = 1
    while heap:
        distance, _, node = heapq.heappop(heap)
        if node in done:
            continue
        done[node] = distance
        if node == target:
            break
        for other in view.predecessors(node) if reverse else view.neighbors(node):
            if other in done or (allowed is not None and other not in allowed):
                continue
            edge = view.metrics(other, node) if reverse else view.metrics(node, other)
            weight = edge[metric] if isinstance(metric, int) else metric[0] * edge[0] + metric[1] * edge[1]
            candidate = distance + weight
            if cutoff is not None and candidate > cutoff:
                continue
            if candidate < best.get(other, math.inf):
                best[other] = candidate
                parent[other] = node
                heapq.heappush(heap, (candidate, sequence, other))
                sequence += 1
    return done, parent


ARTERIAL_ROADS = {"primary", "primary_link", "secondary", "secondary_link", "trunk", "trunk_link"}
COLLECTOR_ROADS = {"tertiary", "tertiary_link"}
PATH_ROADS = {"path", "footway", "pedestrian", "track", "cycleway", "steps"}
CITY_TRAIL_TYPES = {"Multi-use", "Park Walkway", "Woodland Trail", "Crosstown or Corridor", "Accessway"}
CITY_BIKE_TRAIL_TYPES = {"Multi-use", "Crosstown or Corridor"}
ON_ROAD_BIKE_FACILITIES = {"Bike Lane", "Buffered Bike Lane", "Paved Shoulder", "Sharrow", "Signed Route"}
# Risk per km by road class: trails < sidewalks < residential < collector < arterial.
ROAD_CLASS_RISK = {"local": 0.6, "collector": 1.0, "arterial": 1.6}
# Bike facilities scale the road's risk, so a lane on an arterial still ranks below a trail.
BIKE_FACILITY_FACTOR = {
    "Buffered Bike Lane": 0.45,
    "Bike Lane": 0.6,
    "Paved Shoulder": 0.8,
    "Sharrow": 0.9,
    "Signed Route": 0.9,
}
# Intersection risk by the largest road class meeting there (path, local, collector, arterial).
INTERSECTION_RISK = (0.005, 0.04, 0.10, 0.30)
# Crossing or joining a big road from a smaller way (side street, trail, sidewalk), by that road's
# class. An unsignalled arterial crossing costs as much as ~400 m riding on the arterial or ~6 km of
# trail. Town data has no signal locations, so every crossing is treated as unsignalled.
CROSSING_RISK = (0.0, 0.0, 0.15, 0.6)
FAST_WIDE_CROSSING_FACTOR = 1.5  # 60+ km/h or 4+ lanes: more to cross, less time to judge gaps.


def _speed_limit(tags: dict[str, Any]) -> int | None:
    local = tags.get("oakville:speed_limit")
    value = local if local is not None else str(tags.get("maxspeed", "")).rstrip(" km/h")
    return int(value) if str(value).isdigit() else None


def _many_lanes(tags: dict[str, Any]) -> bool:
    lanes = str(tags.get("lanes", ""))
    return lanes.isdigit() and int(lanes) >= 4


def _on_road_bike_facility(tags: dict[str, Any]) -> bool:
    # City cycling-facility edges carry highway=cycleway but are painted lanes on a road.
    return (
        tags.get("oakville:cycle_facility") in ON_ROAD_BIKE_FACILITIES
        and not tags.get("oakville:trail_asset_type")
    )


def _road_class(tags: dict[str, Any]) -> str:
    road = tags.get("highway", "")
    speed_limit = _speed_limit(tags)
    if tags.get("oakville:trail_asset_type") in CITY_TRAIL_TYPES:
        return "path"
    if road in PATH_ROADS and not _on_road_bike_facility(tags):
        return "path"
    if road in ARTERIAL_ROADS or (speed_limit or 0) >= 60 or _many_lanes(tags):
        return "arterial"
    if road in COLLECTOR_ROADS or _on_road_bike_facility(tags):
        return "collector"
    return "local"


def _edge_cost(
    data: dict[str, Any], mode: str, after_dark: bool, bad_weather: bool
) -> tuple[float, float]:
    tags = data["tags"]
    road = tags.get("highway", "")
    cycleway_types = {
        tags.get("cycleway"),
        tags.get("cycleway:left"),
        tags.get("cycleway:right"),
        tags.get("cycleway:both"),
    }
    protected = bool(cycleway_types.intersection({"track", "separate"})) or tags.get(
        "cycleway:buffer"
    ) == "yes"
    city_trail_type = tags.get("oakville:trail_asset_type", "")
    city_bike_trail = city_trail_type in CITY_BIKE_TRAIL_TYPES
    city_cycle_facility = tags.get("oakville:cycle_facility", "")
    city_protected_lane = city_cycle_facility == "Buffered Bike Lane"
    road_class = _road_class(tags)
    trail = road_class == "path"
    sidewalk = road == "footway" and not city_trail_type and (
        tags.get("footway") == "sidewalk" or bool(tags.get("oakville:sidewalk"))
    )
    if trail and mode == "biking" and city_trail_type and not city_bike_trail:
        risk = 0.30  # Walking-only trail: bikes are walked or share with pedestrians.
    elif trail and sidewalk:
        risk = 0.35
    elif trail:
        risk = 0.10 if city_bike_trail else 0.15
    else:
        risk = ROAD_CLASS_RISK[road_class]
        if mode == "walking" and (
            tags.get("sidewalk") not in {None, "no"} or tags.get("oakville:sidewalk")
        ):
            risk *= 0.6
        if mode == "biking":
            if protected:
                risk *= 0.45
            else:
                risk *= BIKE_FACILITY_FACTOR.get(city_cycle_facility, 1.0)
        if (_speed_limit(tags) or 0) >= 60:
            risk *= 1.5
        if _many_lanes(tags) and not protected:
            risk *= 1.3

    surface = tags.get("oakville:trail_surface") or tags.get("oakville:sidewalk_surface") or tags.get("surface", "")
    paved = surface.lower() in {
        "asphalt", "concrete", "paving_stones", "concrete:plates",
        "paving stone", "interlock",
    }
    lighting = tags.get("lit")
    if after_dark and trail and lighting == "no":
        risk *= 2.0
    elif after_dark and trail and lighting not in {"yes", "no"}:
        risk *= 1.25
    if bad_weather and not paved and surface:
        risk *= 1.65
    if bad_weather and trail and lighting == "no":
        risk *= 1.2
    if bad_weather:
        winter_maintenance = (
            tags.get("oakville:winter_maintenance")
            or tags.get("oakville:sidewalk_winter_maintenance")
            or ""
        )
        if winter_maintenance.lower() in {"works operations", "parks and open space"}:
            risk *= 0.85

    if mode == "walking":
        speed = 4.8 if road in {"footway", "pedestrian", "path"} else 4.5
    else:
        speed = 17.0 if city_protected_lane else 15.0 if protected or city_cycle_facility == "Bike Lane" or road in {"cycleway", "residential", "living_street"} else 13.0
        if road in {"steps", "footway"}:
            speed = 4.0
    if bad_weather and not paved:
        speed *= 0.8
    return risk, speed


ROAD_CLASS_RANK = {"path": 0, "local": 1, "collector": 2, "arterial": 3}


def _node_risk(graph: nx.Graph, node: NodeId) -> float:
    """Risk of passing through a node: only real intersections count, scaled by the biggest road there."""
    if node not in graph:
        return 0.0
    tags = graph.nodes[node].get("tags", {})
    if tags.get("bridge") == "yes" or tags.get("tunnel") == "yes":
        return 0.0
    neighbors = set(graph.adj[node])
    if graph.is_directed():
        neighbors |= set(graph.pred[node])
    ranks = []
    for other in neighbors:
        edge = graph[node][other] if graph.has_edge(node, other) else graph[other][node]
        if edge["tags"].get("oakville:network_connector"):
            continue  # Gap-closing links between features are not streets.
        ranks.append(ROAD_CLASS_RANK[_road_class(edge["tags"])])
    if len(ranks) <= 2:
        return 0.0  # Mid-block point or dead end, not an intersection.
    risk = INTERSECTION_RISK[max(ranks)]
    if len(ranks) >= 4:
        risk *= 1.5
    risk *= _control_factor(tags, intersection=True)
    return risk


# Share of a big-road crossing's risk left at a control. Tuned by detour length: a light saves
# 0.9 x (1 - 0.845) = 0.14 on a fast arterial, about 400 m of sidewalk (0.35/km), so routes walk
# up to ~400 m out of their way to cross at one; crossovers ~330 m.
SIGNAL_CROSSING_FACTOR = 0.845
CROSSOVER_CROSSING_FACTOR = 0.87
SIGNAL_INTERSECTION_FACTOR = 0.4  # Intersection risk itself at a signalised junction.
CROSSING_CONTROL_RADIUS_M = 30.0  # Town points sit at the intersection centre or crossing.


def _control_factor(tags: dict[str, Any], intersection: bool = False) -> float:
    """How much of an uncontrolled crossing's (or, with intersection=True, junction's) risk
    remains at a node with these tags."""
    if tags.get("highway") == "traffic_signals" or tags.get("crossing") in {"traffic_signals", "signals"}:
        return SIGNAL_INTERSECTION_FACTOR if intersection else SIGNAL_CROSSING_FACTOR
    if tags.get("oakville:crossing_control") == "crossover" and not intersection:
        return CROSSOVER_CROSSING_FACTOR
    return 1.0


def _crossing_controls(datasets: dict[str, list[dict[str, Any]]]) -> list[tuple[tuple[float, float], str]]:
    """((lat, lon), kind) of Town traffic signals and existing pedestrian crossovers."""
    controls = []
    for name, kind in (("Oakville traffic signals", "signals"), ("Oakville pedestrian crossovers", "crossover")):
        for feature in datasets.get(name, []):
            geometry = feature.get("geometry") or {}
            properties = feature.get("properties") or {}
            if kind == "crossover" and str(properties.get("Status") or "").strip() != "Existing":
                continue  # "Upcoming" crossovers are not built yet.
            coordinates = geometry.get("coordinates") or []
            if geometry.get("type") == "Point" and len(coordinates) >= 2:
                controls.append(((float(coordinates[1]), float(coordinates[0])), kind))
    return controls


def _apply_crossing_controls(graph: nx.DiGraph, datasets: dict[str, list[dict[str, Any]]]) -> int:
    """Tag intersections and sidewalk crossings near a Town signal or crossover as controlled."""
    controls = _crossing_controls(datasets)
    graph.graph["_crossing_controls"] = controls
    if not controls or not graph:
        return 0
    cell = NODE_GRID_CELL
    by_cell: dict[tuple[int, int], list[tuple[tuple[float, float], str]]] = defaultdict(list)
    for point, kind in controls:
        by_cell[(math.floor(point[0] / cell), math.floor(point[1] / cell))].append((point, kind))

    def nearest_kind(point: tuple[float, float]) -> str | None:
        row, col = math.floor(point[0] / cell), math.floor(point[1] / cell)
        kinds = {
            kind
            for d_row in (-1, 0, 1)
            for d_col in (-1, 0, 1)
            for control, kind in by_cell.get((row + d_row, col + d_col), ())
            if _distance_m(control, point) <= CROSSING_CONTROL_RADIUS_M
        }
        # A signal is the stronger control when both are close.
        return "signals" if "signals" in kinds else "crossover" if kinds else None

    tagged = 0
    for node, data in graph.nodes(data=True):
        kind = nearest_kind(data["point"])
        if kind is None:
            continue
        tags = dict(data.get("tags") or {})
        if kind == "signals":
            tags["highway"] = "traffic_signals"
        else:
            tags.setdefault("oakville:crossing_control", "crossover")
        data["tags"] = tags
        tagged += 1
    for start, end, data in graph.edges(data=True):
        risk = data["tags"].get("oakville:crossing_risk")
        if not risk:
            continue
        a, b = graph.nodes[start]["point"], graph.nodes[end]["point"]
        kind = nearest_kind(((a[0] + b[0]) / 2, (a[1] + b[1]) / 2))
        if kind is not None:
            factor = SIGNAL_CROSSING_FACTOR if kind == "signals" else CROSSOVER_CROSSING_FACTOR
            data["tags"] = {**data["tags"], "oakville:crossing_risk": risk * factor}
    for key in ("_node_risk_cache", "_big_road_cache", "_edge_cost_cache"):
        graph.graph.pop(key, None)
    logger.info("[Crossings] %d nodes near %d Town signals/crossovers", tagged, len(controls))
    return tagged


def _big_road_at(graph: nx.Graph, node: NodeId) -> tuple[int, float]:
    """Biggest road class touching a node and the penalty for crossing onto it there."""
    if node not in graph:
        return 0, 0.0
    tags = graph.nodes[node].get("tags", {})
    if tags.get("bridge") == "yes" or tags.get("tunnel") == "yes":
        return 0, 0.0
    neighbors = set(graph.adj[node])
    if graph.is_directed():
        neighbors |= set(graph.pred[node])
    rank, fast_or_wide = 0, False
    for other in neighbors:
        edge_tags = (graph[node][other] if graph.has_edge(node, other) else graph[other][node])["tags"]
        if edge_tags.get("oakville:network_connector"):
            continue
        edge_rank = ROAD_CLASS_RANK[_road_class(edge_tags)]
        if edge_rank > rank:
            rank, fast_or_wide = edge_rank, False
        if edge_rank == rank and ((_speed_limit(edge_tags) or 0) >= 60 or _many_lanes(edge_tags)):
            fast_or_wide = True
    risk = CROSSING_RISK[rank] * (FAST_WIDE_CROSSING_FACTOR if fast_or_wide else 1.0)
    risk *= _control_factor(tags)
    return rank, risk


def _edge_metrics(
    graph: Any, start: NodeId, end: NodeId, mode: str, after_dark: bool, bad_weather: bool
) -> tuple[float, float]:
    return _as_view(graph, mode, after_dark, bad_weather).metrics(start, end)


def _fastest_path(
    graph: Any, start: NodeId, end: NodeId, mode: str, after_dark: bool, bad_weather: bool
) -> list[NodeId]:
    view = _as_view(graph, mode, after_dark, bad_weather)
    no_route = HTTPException(422, "No walkable or bikeable route was found between those places.")
    if start not in view or end not in view:
        raise no_route
    done, parent = _dijkstra(view, start, metric=0, target=end)
    if end not in done:
        raise no_route
    path: list[NodeId] = [end]
    while parent[path[-1]] is not None:
        path.append(parent[path[-1]])  # type: ignore[arg-type]
    return list(reversed(path))


def _safest_path(
    graph: Any,
    start: NodeId,
    end: NodeId,
    mode: str,
    after_dark: bool,
    bad_weather: bool,
    budget: float,
) -> list[NodeId]:
    view = _as_view(graph, mode, after_dark, bad_weather)
    if start not in view or end not in view:
        raise HTTPException(422, "No walkable or bikeable route was found between those places.")
    slack = 1e-9
    # Exact minutes-to-destination for every node that can still finish within the budget.
    time_to_go, _ = _dijkstra(view, end, metric=0, reverse=True, cutoff=budget + slack)
    if start not in time_to_go:
        raise HTTPException(
            422,
            "No route fits that time budget. Increase the slider or choose closer places.",
        )
    # Minimum risk-to-destination ignoring time: admissible, consistent A* bound for the search.
    risk_to_go, _ = _dijkstra(view, end, metric=1, reverse=True, allowed=set(time_to_go))

    # Nondominated (minutes, risk) labels per node; a label is live while its id is in the dict.
    labels: dict[NodeId, dict[int, tuple[float, float]]] = defaultdict(dict)
    labels[start][0] = (0.0, 0.0)
    parent: dict[int, tuple[NodeId, int | None]] = {0: (start, None)}
    queue: list[tuple[float, float, int, NodeId, int]] = [(risk_to_go[start], 0.0, 0, start, 0)]
    next_id = 1
    sequence = 1
    deadline = time.monotonic() + MAX_SAFETY_SEARCH_SECONDS
    pops = 0
    while queue and next_id < MAX_SAFETY_SEARCH_LABELS:
        pops += 1
        if pops % 2048 == 0 and time.monotonic() > deadline:
            break
        _, minutes, _, node, label_id = heapq.heappop(queue)
        current = labels[node].get(label_id)
        if current is None:
            continue
        if node == end:
            path: list[NodeId] = []
            cursor: int | None = label_id
            while cursor is not None:
                path_node, cursor = parent[cursor]
                path.append(path_node)
            return list(reversed(path))
        risk = current[1]
        for neighbor in view.neighbors(node):
            remaining_risk = risk_to_go.get(neighbor)
            if remaining_risk is None:
                continue
            edge_minutes, edge_risk = view.metrics(node, neighbor)
            new_minutes, new_risk = minutes + edge_minutes, risk + edge_risk
            if new_minutes + time_to_go[neighbor] > budget + slack:
                continue
            existing = labels[neighbor]
            if any(t <= new_minutes and r <= new_risk for t, r in existing.values()):
                continue
            for dominated in [
                item_id for item_id, (t, r) in existing.items()
                if new_minutes <= t and new_risk <= r
            ]:
                del existing[dominated]
            new_id = next_id
            next_id += 1
            existing[new_id] = (new_minutes, new_risk)
            parent[new_id] = (neighbor, label_id)
            heapq.heappush(
                queue, (new_risk + remaining_risk, new_minutes, sequence, neighbor, new_id)
            )
            sequence += 1
    if queue:
        # Long trips can have too many time/risk trade-offs to search exactly; settle for the
        # Lagrangian approximation, which always fits the budget and is usually optimal or close.
        logger.info("[SaferRoute] exact search stopped at %d labels; using weighted search", next_id)
        return _weighted_safest_path(view, start, end, budget, set(time_to_go))
    raise HTTPException(500, "Safety optimization ended without finding a feasible route.")


def _weighted_safest_path(
    view: _RoutingView, start: NodeId, end: NodeId, budget: float, allowed: set[NodeId]
) -> list[NodeId]:
    """Safest route within the budget via LARAC: minimise risk + λ·minutes, searching for the λ
    where the route just fits. Each step is one Dijkstra, so it scales to long trips."""

    def route(weights: int | tuple[float, float]) -> tuple[list[NodeId], float, float]:
        _, parent = _dijkstra(view, start, metric=weights, allowed=allowed, target=end)
        if end not in parent:
            raise HTTPException(422, "No walkable or bikeable route was found between those places.")
        nodes = [end]
        while parent[nodes[-1]] is not None:
            nodes.append(parent[nodes[-1]])  # type: ignore[arg-type]
        nodes.reverse()
        minutes = risk = 0.0
        for a, b in zip(nodes, nodes[1:]):
            edge_minutes, edge_risk = view.metrics(a, b)
            minutes += edge_minutes
            risk += edge_risk
        return nodes, minutes, risk

    too_slow = route(1)  # Lowest risk, ignoring time.
    if too_slow[1] <= budget:
        return too_slow[0]
    fits = route(0)  # Fastest; fits, since the caller checked the budget.
    for _ in range(30):
        time_gap = fits[1] - too_slow[1]
        if time_gap >= 0:
            break
        weight = (too_slow[2] - fits[2]) / -time_gap
        candidate = route((weight, 1.0))
        candidate_cost = candidate[2] + weight * candidate[1]
        if candidate_cost >= too_slow[2] + weight * too_slow[1] - 1e-9:
            break  # No route beats the current pair at this weight: best fitting route found.
        if candidate[1] <= budget:
            fits = candidate
        else:
            too_slow = candidate
    return fits[0]


# Hairpins: overlapping trail/sidewalk lines in town data are often joined only where one ends, so a
# route can run to that end and double back along the other line. Cut such out-and-back spurs.
HAIRPIN_MAX_GAP_M = 8.0  # Legs this close are one corridor drawn twice; wider V shapes can be
# real junctions (e.g. two creek-side trails meeting at a footbridge), so they are kept.
HAIRPIN_MAX_LEG_M = 250.0  # How far back from the turn to look for the shortcut.
HAIRPIN_TURN_DEG = 135.0


def _turn_degrees(a: tuple[float, float], b: tuple[float, float], c: tuple[float, float]) -> float:
    scale = math.cos(math.radians(b[0]))
    first = math.atan2(b[0] - a[0], (b[1] - a[1]) * scale)
    second = math.atan2(c[0] - b[0], (c[1] - b[1]) * scale)
    return abs((math.degrees(second - first) + 180) % 360 - 180)


def _trim_hairpins(view: _RoutingView, path: list[NodeId]) -> list[NodeId]:
    """Replace out-and-back spurs with a short hop between the two legs (added to the view overlay)."""
    path = list(path)
    point = lambda node: view.node_data(node)["point"]  # noqa: E731
    i = 1
    while i < len(path) - 1:
        apex_turn = _turn_degrees(point(path[i - 1]), point(path[i]), point(path[i + 1]))
        if i + 2 < len(path):
            # A U-turn split over two nodes (e.g. via a short connector).
            apex_turn = max(apex_turn, _turn_degrees(point(path[i - 1]), point(path[i]), point(path[i + 2])))
        if apex_turn < HAIRPIN_TURN_DEG:
            i += 1
            continue
        best = None  # (saved metres, j, m, hop metres)
        outbound = 0.0
        j = i - 1
        while j >= 0 and outbound <= HAIRPIN_MAX_LEG_M:
            outbound += _distance_m(point(path[j]), point(path[j + 1]))
            back = 0.0
            m = i + 1
            while m < len(path) and back <= HAIRPIN_MAX_LEG_M:
                back += _distance_m(point(path[m - 1]), point(path[m]))
                hop = _distance_m(point(path[j]), point(path[m]))
                saved = outbound + back - hop
                if hop <= HAIRPIN_MAX_GAP_M and saved >= hop and (best is None or saved > best[0]):
                    best = (saved, j, m, hop)
                m += 1
            j -= 1
        if best is None:
            i += 1
            continue
        _, j, m, hop = best
        a, b = path[j], path[m]
        if not (b in view.neighbors(a)):
            tags = dict(view.edge(path[j], path[j + 1])["tags"])
            view.extra_succ[a][b] = {"length": hop, "tags": tags}
            view.extra_pred[b][a] = view.extra_succ[a][b]
        logger.info("[Hairpin] trimmed %.0f m spur with a %.0f m hop", best[0] + hop, hop)
        path = path[: j + 1] + path[m:]
        i = max(1, j)
    return path


def _route_controls(view: _RoutingView, path: list[NodeId]) -> list[dict[str, Any]]:
    """Town traffic lights and crossovers within reach of the route, for display."""
    controls = view.graph.graph.get("_crossing_controls") or []
    if not controls or len(path) < 2:
        return []
    cell = NODE_GRID_CELL
    by_cell: dict[tuple[int, int], list[int]] = defaultdict(list)
    for index, (point, _) in enumerate(controls):
        by_cell[(math.floor(point[0] / cell), math.floor(point[1] / cell))].append(index)
    found: set[int] = set()
    for node in path:
        lat, lon = view.node_data(node)["point"]
        row, col = math.floor(lat / cell), math.floor(lon / cell)
        for d_row in (-1, 0, 1):
            for d_col in (-1, 0, 1):
                for index in by_cell.get((row + d_row, col + d_col), ()):
                    if index not in found and _distance_m(controls[index][0], (lat, lon)) <= CROSSING_CONTROL_RADIUS_M:
                        found.add(index)
    return [
        {"lat": controls[i][0][0], "lon": controls[i][0][1], "kind": controls[i][1]}
        for i in sorted(found)
    ]


def _serialize_route(
    graph: Any,
    path: list[NodeId],
    mode: str,
    after_dark: bool,
    bad_weather: bool,
) -> dict[str, Any]:
    view = _as_view(graph, mode, after_dark, bad_weather)
    distance = risk = minutes = 0.0
    for a, b in zip(path, path[1:]):
        distance += view.edge(a, b)["length"]
        edge_minutes, edge_risk = view.metrics(a, b)
        minutes += edge_minutes
        risk += edge_risk
    average_risk_per_km = risk / max(distance, 1) * 1000
    score = max(1, min(99, round(100 - average_risk_per_km * 20)))
    coordinates = [
        [view.node_data(node)["point"][1], view.node_data(node)["point"][0]]
        for node in path
    ]
    near_miss_alerts = {}
    for node in path:
        zone = view.zone(node)
        if zone is not None:
            center, _, reports = zone
            near_miss_alerts[center] = reports
    return {
        "coordinates": coordinates,
        "controls": _route_controls(view, path),
        "distance_km": round(distance / 1000, 2),
        "minutes": math.ceil(minutes),
        "safety_score": score,
        "near_miss_alerts": [
            {"lat": lat, "lon": lon, "reports": reports}
            for (lat, lon), reports in sorted(near_miss_alerts.items())
        ],
    }


def _find_intersection(graph: nx.Graph, point: tuple[float, float], max_distance_m: float) -> NodeId | None:
    """Nearest node where 3+ streets meet and at least one is a road (not only paths)."""
    grid, _ = _node_grid(graph)
    row, col = math.floor(point[0] / NODE_GRID_CELL), math.floor(point[1] / NODE_GRID_CELL)
    best, best_distance = None, max_distance_m
    for d_row in (-1, 0, 1):
        for d_col in (-1, 0, 1):
            for node in grid.get((row + d_row, col + d_col), ()):
                distance = _distance_m(graph.nodes[node]["point"], point)
                if distance > best_distance:
                    continue
                neighbors = set(graph.adj[node])
                if graph.is_directed():
                    neighbors |= set(graph.pred[node])
                ranks = []
                for other in neighbors:
                    edge = graph[node][other] if graph.has_edge(node, other) else graph[other][node]
                    if not edge["tags"].get("oakville:network_connector"):
                        ranks.append(ROAD_CLASS_RANK[_road_class(edge["tags"])])
                if len(ranks) >= 3 and max(ranks) >= 1:
                    best, best_distance = node, distance
    return best


def _client_address(request: Request) -> str:
    # Behind Vercel's proxy every request comes from the proxy; Vercel sets x-real-ip to the real
    # client. The header is only trusted there, since anyone can send it to a directly exposed server.
    if SERVERLESS and request.headers.get("x-real-ip"):
        return request.headers["x-real-ip"]
    return request.client.host if request.client else "unknown"


@app.post("/api/near-misses", status_code=201)
def report_near_miss(report: NearMissReport, request: Request) -> dict[str, Any]:
    """Record a near miss at the intersection closest to the given spot.

    responses: 201 report saved (id, snapped lat/lon, reports at that intersection, undo_until);
    422 no intersection within NEAR_MISS_SNAP_M; 429 duplicate or daily limit reached.
    """
    spot = Point(label="Near miss", lat=report.lat, lon=report.lon)
    # The bike network holds the road intersections without sidewalk corners.
    graph, _ = _fetch_graph(spot, spot, "biking")
    node = _find_intersection(graph, (report.lat, report.lon), NEAR_MISS_SNAP_M)
    if node is None:
        raise HTTPException(422, f"No intersection within {NEAR_MISS_SNAP_M:.0f} m of this spot.")
    lat, lon = graph.nodes[node]["point"]
    client = NEAR_MISSES.client_key(_client_address(request))
    try:
        return NEAR_MISSES.add(lat, lon, client)
    except NearMissLimit as exc:
        raise HTTPException(429, str(exc)) from exc


@app.delete("/api/near-misses/{report_id}", status_code=204)
def undo_near_miss(report_id: int, request: Request) -> Response:
    """Undo a report. responses: 204 removed; 404 not yours, unknown, or undo window passed."""
    client = NEAR_MISSES.client_key(_client_address(request))
    if not NEAR_MISSES.remove(report_id, client):
        raise HTTPException(404, "This report can no longer be undone.")
    return Response(status_code=204)


@app.get("/api/near-misses")
def list_near_misses(
    south: float = Query(ge=-90, le=90),
    west: float = Query(ge=-180, le=180),
    north: float = Query(ge=-90, le=90),
    east: float = Query(ge=-180, le=180),
) -> list[dict[str, Any]]:
    """Reported intersections inside the box. responses: 200 list of {lat, lon, reports, risk}."""
    return [
        {"lat": lat, "lon": lon, "reports": int(zone["count"]), "risk": round(zone["risk"], 3)}
        for (lat, lon), zone in NEAR_MISSES.zones().items()
        if south <= lat <= north and west <= lon <= east
    ][:500]


def _csv_safe_text(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).replace("\r", " ").replace("\n", " ").strip()
    if text.startswith(("=", "+", "-", "@", "\t")):
        return "'" + text
    return text


@app.get("/api/planning-report.csv")
def download_planning_report() -> Response:
    """Download recent community near-miss hotspots with nearby Town GIS context."""
    now = time.time()
    all_hotspots = NEAR_MISSES.planning_hotspots(now=now)
    layer_indexes: dict[str, SegmentIndex] = {}
    available_layers: list[str] = []
    for name in CITY_LAYERS:
        cached = CITY_CACHE.get(name)
        if cached is None:
            continue
        available_layers.append(name)
        layer_indexes[name] = _segment_index([feature for _, feature in cached])

    road_index = layer_indexes.get("Oakville road network")
    roads_by_hotspot: dict[tuple[float, float], dict[str, Any]] = {}
    if road_index is not None:
        for hotspot in all_hotspots:
            point = (hotspot["lon"], hotspot["lat"])
            road = _nearest_feature(road_index, point, 50)
            if road is not None:
                roads_by_hotspot[(hotspot["lat"], hotspot["lon"])] = road
    hotspots = [
        hotspot for hotspot in all_hotspots
        if (hotspot["lat"], hotspot["lon"]) in roads_by_hotspot
    ]
    total_reports = sum(hotspot["reports"] for hotspot in hotspots)

    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["Report", "Oakville community near-miss and infrastructure context"])
    writer.writerow(["Generated UTC", time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(now))])
    writer.writerow(["Observation window", "Previous 365 days"])
    writer.writerow(["Community-submitted reports", total_reports])
    writer.writerow(["Reported intersections", len(hotspots)])
    writer.writerow([
        "Spatial scope",
        "Only intersections within 50 m of a mapped Town road are included; unavailable road data yields no hotspots.",
    ])
    writer.writerow([
        "Caveat",
        "Reports are unverified and self-selected, not collision statistics or a representative survey.",
    ])
    writer.writerow([
        "GIS context",
        "Nearest mapped feature within 50 m; proximity does not establish cause or prove infrastructure is absent.",
    ])
    writer.writerow([])
    writer.writerow(["Town of Oakville GIS source", "URL", "Cache status"])
    for name, (url, _) in CITY_LAYERS.items():
        writer.writerow([name, url, "available" if name in layer_indexes else "unavailable"])
    writer.writerow([])
    writer.writerow([
        "intersection_latitude",
        "intersection_longitude",
        "reports_last_365_days",
        "nearby_road_within_50m",
        "road_speed_limit_kmh",
        "nearby_trail_asset_within_50m",
        "trail_surface",
        "nearby_sidewalk_asset_within_50m",
        "sidewalk_surface",
        "nearby_cycling_facility_within_50m",
        "available_town_gis_layers",
    ])
    for hotspot in hotspots:
        point = (hotspot["lon"], hotspot["lat"])
        road = roads_by_hotspot[(hotspot["lat"], hotspot["lon"])]
        trail = _nearest_feature(layer_indexes.get("Oakville trails", {}), point, 50)
        sidewalk = _nearest_feature(layer_indexes.get("Oakville sidewalks", {}), point, 50)
        cycling = _nearest_feature(layer_indexes.get("Oakville cycling facilities", {}), point, 50)
        speed_limit = road.get("SPEED_LIMIT", "")
        if not isinstance(speed_limit, (int, float)):
            speed_limit = _csv_safe_text(speed_limit)
        writer.writerow([
            round(hotspot["lat"], 5),
            round(hotspot["lon"], 5),
            hotspot["reports"],
            _csv_safe_text(road.get("STREET_NAME")) if road else "",
            speed_limit,
            _csv_safe_text(trail.get("ASSET_TYPE")) if trail else "",
            _csv_safe_text(trail.get("SURFACE_TYPE")) if trail else "",
            _csv_safe_text(sidewalk.get("ASSET_TYPE")) if sidewalk else "",
            _csv_safe_text(sidewalk.get("SURFACE_TYPE")) if sidewalk else "",
            _csv_safe_text(cycling.get("type_bk")) if cycling else "",
            "; ".join(available_layers),
        ])
    return Response(
        content=output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="oakville-community-safety-report.csv"',
            "Cache-Control": "no-store",
        },
    )


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/search")
def search_places(q: str = Query(min_length=2, max_length=200)) -> list[dict[str, Any]]:
    try:
        response = requests.get(
            "https://nominatim.openstreetmap.org/search",
            params={"q": q, "format": "jsonv2", "limit": 5, "addressdetails": 1},
            headers=HEADERS,
            timeout=10,
        )
        response.raise_for_status()
        results = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise HTTPException(503, "Place search is temporarily unavailable.") from exc
    return [
        {"label": item["display_name"], "lat": float(item["lat"]), "lon": float(item["lon"])}
        for item in results
    ]


@app.post("/api/route")
def calculate_route(request: RouteRequest) -> dict[str, Any]:
    source_graph, source_metadata = _fetch_graph(
        request.origin, request.destination, request.mode
    )
    if not source_graph:
        raise HTTPException(422, "OpenStreetMap has no suitable paths in this area.")
    start = _snap_to_network(source_graph, (request.origin.lat, request.origin.lon))
    end = _snap_to_network(source_graph, (request.destination.lat, request.destination.lon))
    origin_node = "__route_origin__"
    destination_node = "__route_destination__"
    connector_tags = {"highway": "residential", "oakville:network_connector": True}
    origin_distance = _distance_m(
        (request.origin.lat, request.origin.lon),
        source_graph.nodes[start]["point"],
    )
    destination_distance = _distance_m(
        source_graph.nodes[end]["point"],
        (request.destination.lat, request.destination.lon),
    )
    origin_edge = {"length": origin_distance, "tags": connector_tags}
    destination_edge = {"length": destination_distance, "tags": connector_tags}
    # Virtual endpoints live in a per-request overlay so the cached graph is never copied or mutated.
    graph = _RoutingView(
        source_graph,
        request.mode,
        request.after_dark,
        request.bad_weather,
        extra_nodes={
            origin_node: {"point": (request.origin.lat, request.origin.lon), "tags": {}},
            destination_node: {
                "point": (request.destination.lat, request.destination.lon),
                "tags": {},
            },
        },
        extra_edges=[
            (origin_node, start, origin_edge),
            (start, origin_node, origin_edge),
            (end, destination_node, destination_edge),
            (destination_node, end, destination_edge),
        ],
    )
    start, end = origin_node, destination_node
    fastest_nodes = _trim_hairpins(graph, _fastest_path(
        graph, start, end, request.mode, request.after_dark, request.bad_weather
    ))
    fastest = _serialize_route(
        graph, fastest_nodes, request.mode, request.after_dark, request.bad_weather,
    )
    budget = request.budget_minutes
    if fastest["minutes"] > budget:
        raise HTTPException(
            422,
            f"The fastest route takes about {fastest['minutes']} minutes, which exceeds your {budget}-minute budget.",
        )
    safest_nodes = _trim_hairpins(graph, _safest_path(
        graph, start, end, request.mode, request.after_dark, request.bad_weather, budget
    ))
    safest = _serialize_route(
        graph, safest_nodes, request.mode, request.after_dark, request.bad_weather,
    )
    # Lowest-risk route ignoring the time limit, so the client can say whether more time helps.
    done, parent = _dijkstra(graph, start, metric=1, target=end)
    unlimited_nodes: list[NodeId] = [end]
    while parent[unlimited_nodes[-1]] is not None:
        unlimited_nodes.append(parent[unlimited_nodes[-1]])  # type: ignore[arg-type]
    unlimited = _serialize_route(
        graph, _trim_hairpins(graph, list(reversed(unlimited_nodes))), request.mode, request.after_dark, request.bad_weather,
    )
    direct_km = _distance_m(
        (request.origin.lat, request.origin.lon),
        (request.destination.lat, request.destination.lon),
    ) / 1000
    return {
        "fastest": fastest,
        "safest": safest,
        "safest_without_limit": {
            "minutes": unlimited["minutes"],
            "distance_km": unlimited["distance_km"],
            "safety_score": unlimited["safety_score"],
        },
        "sustainability": {
            "co2_saved_kg": round(direct_km * 0.17, 2),
            "calories_burned": round(safest["distance_km"] * (42 if request.mode == "walking" else 32)),
        },
        "data_sources": source_metadata,
        "data_note": (
            "Heuristic safety estimate, not a collision-risk model. No public Oakville collision or municipal "
            "lighting layer was found in the sources checked; winter tags are not live plowing conditions. "
            "Intersections with near misses reported by users count as riskier; reports are unverified."
        ),
    }
