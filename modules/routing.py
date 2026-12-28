
import heapq
import logging
import math
import numbers
from itertools import count

import requests


logger = logging.getLogger(__name__)

OSRM_BASE_URL = "https://router.project-osrm.org"


class CoordinateValidationError(ValueError):
    """Raised when geographic coordinates are missing, non-numeric, or out of bounds."""


def _validate_single_coordinate(value, label, min_val, max_val):
    """Validate that a single coordinate is a finite real number within bounds."""

    if value is None:
        raise CoordinateValidationError(f"{label} is required.")
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise CoordinateValidationError(f"{label} must be a valid number.")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise CoordinateValidationError(f"{label} must be a finite number.")
    if not (min_val <= numeric <= max_val):
        raise CoordinateValidationError(
            f"{label} must be between {min_val} and {max_val} degrees."
        )
    return numeric


def validate_coordinate_pair(latitude, longitude, reject_zero_zero=True):
    """Validate a (latitude, longitude) pair and optionally reject (0.0, 0.0)."""

    lat = _validate_single_coordinate(latitude, "Latitude", -90, 90)
    lon = _validate_single_coordinate(longitude, "Longitude", -180, 180)

    if reject_zero_zero and lat == 0.0 and lon == 0.0:
        raise CoordinateValidationError(
            "Coordinates (0.0, 0.0) are not allowed. Enter valid coordinates."
        )

    return lat, lon


def _log_osrm_failure(endpoint, reason, **details):
    """Log OSRM failures structurally without exposing sensitive coordinates."""

    logger.warning(
        "OSRM request failed: endpoint=%s reason=%s details=%s",
        endpoint,
        reason,
        details,
        extra={"osrm_endpoint": endpoint, "reason": reason, **details},
    )


def _fetch_osrm_json(endpoint, url, params, timeout):
    """Execute an OSRM GET request with structured failure logging."""

    try:
        response = requests.get(url, params=params, timeout=timeout)
        response.raise_for_status()
        data = response.json()
    except requests.Timeout:
        _log_osrm_failure(endpoint, "timeout", timeout_s=timeout)
        return None
    except requests.HTTPError as exc:
        status_code = exc.response.status_code if exc.response is not None else None
        _log_osrm_failure(endpoint, "http_error", status_code=status_code)
        return None
    except requests.RequestException as exc:
        _log_osrm_failure(endpoint, "request_error", error_type=type(exc).__name__)
        return None
    except (ValueError, TypeError) as exc:
        _log_osrm_failure(endpoint, "invalid_payload", error_type=type(exc).__name__)
        return None

    if not isinstance(data, dict) or data.get("code") != "Ok":
        _log_osrm_failure(
            endpoint,
            "non_ok_response",
            osrm_code=data.get("code") if isinstance(data, dict) else None,
        )
        return None

    return data


# ==========================================
# 1. HAVERSINE DISTANCE
# ==========================================

def haversine_distance(lat1, lon1, lat2, lon2):

    earth_radius = 6371.0

    lat1_deg, lon1_deg = validate_coordinate_pair(lat1, lon1, reject_zero_zero=False)
    lat2_deg, lon2_deg = validate_coordinate_pair(lat2, lon2, reject_zero_zero=False)

    lat1 = math.radians(lat1_deg)
    lon1 = math.radians(lon1_deg)
    lat2 = math.radians(lat2_deg)
    lon2 = math.radians(lon2_deg)

    dlat = lat2 - lat1
    dlon = lon2 - lon1

    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(lat1)
        * math.cos(lat2)
        * math.sin(dlon / 2) ** 2
    )

    a = max(0.0, min(1.0, a))

    return earth_radius * 2.0 * math.atan2(
        math.sqrt(a),
        math.sqrt(1.0 - a)
    )


# ==========================================
# 2. OSRM ROAD DISTANCE
# ==========================================

def get_road_distance(origin_lat, origin_lon, dest_lat, dest_lon):

    try:
        o_lat, o_lon = validate_coordinate_pair(origin_lat, origin_lon, reject_zero_zero=False)
        d_lat, d_lon = validate_coordinate_pair(dest_lat, dest_lon, reject_zero_zero=False)
    except CoordinateValidationError as exc:
        _log_osrm_failure("route_distance", "invalid_coordinates", error=str(exc))
        return None

    url = (
        f"{OSRM_BASE_URL}/route/v1/driving/"
        f"{o_lon},{o_lat};"
        f"{d_lon},{d_lat}"
    )

    data = _fetch_osrm_json("route_distance", url, {"overview": "false"}, timeout=15)
    if not data:
        return None

    try:
        routes = data.get("routes")
        if not routes:
            _log_osrm_failure("route_distance", "empty_routes")
            return None
        route = routes[0]
        return {
            "distance_km": route["distance"] / 1000,
            "duration_minutes": route["duration"] / 60,
        }
    except (KeyError, IndexError, ValueError, TypeError) as exc:
        _log_osrm_failure("route_distance", "invalid_payload", error_type=type(exc).__name__)
        return None


# ==========================================
# 3. OSRM ROAD DISTANCE MATRIX
# ==========================================

def get_road_distance_matrix(locations):

    if not locations:
        return None

    try:
        coords = []
        for loc in locations:
            lat, lon = validate_coordinate_pair(
                loc["latitude"], loc["longitude"], reject_zero_zero=False
            )
            coords.append(f"{lon},{lat}")
    except (KeyError, TypeError, CoordinateValidationError) as exc:
        _log_osrm_failure("distance_matrix", "invalid_coordinates", error=str(exc))
        return None

    url = (
        f"{OSRM_BASE_URL}/table/v1/driving/"
        + ";".join(coords)
    )

    data = _fetch_osrm_json(
        "distance_matrix", url, {"annotations": "distance"}, timeout=30
    )
    if not data:
        return None

    try:
        distances = data.get("distances")
        if not distances:
            _log_osrm_failure("distance_matrix", "empty_distances")
            return None
        return [
            [
                distance / 1000 if distance is not None else None
                for distance in row
            ]
            for row in distances
        ]
    except (ValueError, TypeError) as exc:
        _log_osrm_failure("distance_matrix", "invalid_payload", error_type=type(exc).__name__)
        return None


def get_road_distance_and_duration_table(origin_lat, origin_lon, destinations):
    """Fetch driving distance (km) and duration (min) from origin to all destinations."""

    if not destinations:
        return []

    try:
        o_lat, o_lon = validate_coordinate_pair(origin_lat, origin_lon, reject_zero_zero=False)
        coords = [f"{o_lon},{o_lat}"]
        for dest in destinations:
            d_lat, d_lon = validate_coordinate_pair(
                dest["latitude"], dest["longitude"], reject_zero_zero=False
            )
            coords.append(f"{d_lon},{d_lat}")
    except (KeyError, TypeError, CoordinateValidationError) as exc:
        _log_osrm_failure("distance_duration_table", "invalid_coordinates", error=str(exc))
        return None

    url = (
        f"{OSRM_BASE_URL}/table/v1/driving/"
        + ";".join(coords)
    )

    data = _fetch_osrm_json(
        "distance_duration_table",
        url,
        {"sources": "0", "annotations": "distance,duration"},
        timeout=30,
    )
    if not data:
        return None

    try:
        distances_rows = data.get("distances")
        durations_rows = data.get("durations")
        if not distances_rows or not durations_rows:
            _log_osrm_failure("distance_duration_table", "empty_table")
            return None

        dist_row = distances_rows[0]
        dur_row = durations_rows[0]
        if len(dist_row) < len(destinations) + 1 or len(dur_row) < len(destinations) + 1:
            _log_osrm_failure("distance_duration_table", "incomplete_table")
            return None

        results = []
        for idx in range(1, len(destinations) + 1):
            raw_dist = dist_row[idx]
            raw_dur = dur_row[idx]
            if raw_dist is None or raw_dur is None:
                results.append(None)
            else:
                results.append({
                    "distance_km": float(raw_dist) / 1000.0,
                    "duration_minutes": float(raw_dur) / 60.0,
                })
        return results
    except (IndexError, ValueError, TypeError) as exc:
        _log_osrm_failure("distance_duration_table", "invalid_payload", error_type=type(exc).__name__)
        return None


# ==========================================
# 4. PARKING GRAPH CLASS
# ==========================================

class ParkingGraph(dict):

    def __init__(self):

        super().__init__()

        self.coordinates = {}


# ==========================================
# 5. BUILD PARKING LOCATION GRAPH
# ==========================================

def build_graph(locations, nearest_neighbors=3):

    graph = ParkingGraph()

    if not locations:
        return graph

    nodes = []
    used_ids = set()

    for index, location in enumerate(locations):

        latitude = float(location["latitude"])
        longitude = float(location["longitude"])

        if not (-90 <= latitude <= 90):
            raise ValueError("Invalid latitude coordinate.")

        if not (-180 <= longitude <= 180):
            raise ValueError("Invalid longitude coordinate.")

        node_id = str(
            location.get(
                "id",
                location.get(
                    "node_id",
                    location.get("parking_id", location.get("name", index))
                )
            )
        )

        if node_id in used_ids:
            raise ValueError(f"Duplicate graph node ID: {node_id}")

        used_ids.add(node_id)

        nodes.append({
            "id": node_id,
            "latitude": latitude,
            "longitude": longitude
        })

        graph[node_id] = {}

        graph.coordinates[node_id] = (
            latitude,
            longitude
        )

    if len(nodes) < 2:
        return graph

    nearest_neighbors = max(
        1,
        int(nearest_neighbors)
    )

    # Get actual road distances from OSRM.

    road_matrix = get_road_distance_matrix(nodes)

    # Build k-nearest-neighbor edges with symmetric reverse links and component
    # bridging so clustered parking networks stay connected unless OSRM marks
    # a node unreachable.

    parent = list(range(len(nodes)))

    def _find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a, b):
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[rb] = ra

    def _edge_distance(src_idx, dst_idx):
        if road_matrix is not None:
            return road_matrix[src_idx][dst_idx]
        src, dst = nodes[src_idx], nodes[dst_idx]
        return haversine_distance(
            src["latitude"], src["longitude"],
            dst["latitude"], dst["longitude"],
        )

    def _add_valid_edge(src_idx, dst_idx):
        dist = _edge_distance(src_idx, dst_idx)
        if dist is None:
            return False
        graph[nodes[src_idx]["id"]][nodes[dst_idx]["id"]] = dist
        return True

    pair_distances = []

    for i, current in enumerate(nodes):

        nearby_nodes = []

        for j, other in enumerate(nodes):

            if i == j:
                continue

            straight_distance = haversine_distance(
                current["latitude"],
                current["longitude"],
                other["latitude"],
                other["longitude"]
            )

            nearby_nodes.append((straight_distance, j))
            if i < j:
                pair_distances.append((straight_distance, i, j))

        nearby_nodes.sort(key=lambda x: x[0])

        for _, j in nearby_nodes[:nearest_neighbors]:
            forward_ok = _add_valid_edge(i, j)
            reverse_ok = _add_valid_edge(j, i)
            if forward_ok and reverse_ok:
                _union(i, j)

    # Bridge any remaining disconnected components via shortest routable pairs.
    pair_distances.sort(key=lambda x: x[0])
    for _, i, j in pair_distances:
        if _find(i) == _find(j):
            continue
        if _edge_distance(i, j) is not None and _edge_distance(j, i) is not None:
            _add_valid_edge(i, j)
            _add_valid_edge(j, i)
            _union(i, j)

    return graph


# ==========================================
# 6. A* HEURISTIC
# ==========================================

def heuristic(graph, current, goal):

    coordinates = getattr(
        graph,
        "coordinates",
        {}
    )

    if current not in coordinates or goal not in coordinates:
        return 0

    lat1, lon1 = coordinates[current]
    lat2, lon2 = coordinates[goal]

    return haversine_distance(
        lat1,
        lon1,
        lat2,
        lon2
    )


# ==========================================
# 7. A* SHORTEST PATH
# ==========================================

def astar(graph, start, goal):

    start = str(start)
    goal = str(goal)

    if start not in graph or goal not in graph:
        return None, float("inf")

    if start == goal:
        return [start], 0

    open_list = []

    sequence = count()

    g_score = {
        node: float("inf")
        for node in graph
    }

    g_score[start] = 0

    came_from = {}

    heapq.heappush(
        open_list,
        (
            heuristic(graph, start, goal),
            0,
            next(sequence),
            start
        )
    )

    while open_list:

        _, current_g, _, current = heapq.heappop(open_list)

        # Ignore outdated queue entries.

        if current_g > g_score[current]:
            continue

        # Destination reached.

        if current == goal:

            path = [current]

            while current in came_from:

                current = came_from[current]

                path.append(current)

            path.reverse()

            return path, g_score[goal]

        # Explore neighboring nodes.

        for neighbor, distance in graph[current].items():

            distance = float(distance)

            if not math.isfinite(distance) or distance < 0:
                continue

            tentative_g = (
                g_score[current] + distance
            )

            if tentative_g < g_score[neighbor]:

                came_from[neighbor] = current

                g_score[neighbor] = tentative_g

                f_score = (
                    tentative_g
                    + heuristic(graph, neighbor, goal)
                )

                heapq.heappush(
                    open_list,
                    (
                        f_score,
                        tentative_g,
                        next(sequence),
                        neighbor
                    )
                )

    return None, float("inf")


# ==========================================
# 8. GET ACTUAL OSRM ROAD ROUTE
# ==========================================

def get_road_route(origin_lat, origin_lon, dest_lat, dest_lon):

    try:
        o_lat, o_lon = validate_coordinate_pair(origin_lat, origin_lon, reject_zero_zero=False)
        d_lat, d_lon = validate_coordinate_pair(dest_lat, dest_lon, reject_zero_zero=False)
    except CoordinateValidationError as exc:
        _log_osrm_failure("road_route", "invalid_coordinates", error=str(exc))
        return None

    url = (
        f"{OSRM_BASE_URL}/route/v1/driving/"
        f"{o_lon},{o_lat};"
        f"{d_lon},{d_lat}"
    )

    data = _fetch_osrm_json(
        "road_route",
        url,
        {"overview": "full", "geometries": "geojson"},
        timeout=20,
    )
    if not data:
        return None

    try:
        routes = data.get("routes")
        if not routes:
            _log_osrm_failure("road_route", "empty_routes")
            return None
        route = routes[0]
        return {
            "coordinates": route["geometry"]["coordinates"],
            "distance_km": route["distance"] / 1000,
            "duration_minutes": route["duration"] / 60,
        }
    except (KeyError, IndexError, ValueError, TypeError) as exc:
        _log_osrm_failure("road_route", "invalid_payload", error_type=type(exc).__name__)
        return None
