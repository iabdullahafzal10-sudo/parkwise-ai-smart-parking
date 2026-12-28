"""Phase 5 Step 4 tests for routing and smart recommendation reliability."""

import math
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd
import requests
from streamlit.testing.v1 import AppTest

from database.db import get_connection, initialize_db
from modules import routing, smart_recommendations
from modules.reservation_service import (
    BookingConflictError,
    ReservationValidationError,
    update_slot_status,
)
from modules.routing import (
    CoordinateValidationError,
    astar,
    build_graph,
    get_road_distance,
    get_road_distance_and_duration_table,
    get_road_distance_matrix,
    get_road_route,
    haversine_distance,
    validate_coordinate_pair,
)
from modules.smart_recommendations import (
    _cached_osrm_route_query,
    _cached_osrm_table_query,
    book_recommended_parking,
    build_route_map_layers,
    evaluate_candidates,
    fetch_active_parking_candidates,
    get_cached_osrm_route,
    get_cached_osrm_table,
    rank_parking_candidates,
    resolve_origin_and_destination,
)


def _render_smart_recommendations_page(user):
    import sys
    from pathlib import Path

    repo_root = str(Path(r"D:\5th_Semester\AI\Lab\Project\ParkWise"))
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)

    from modules.smart_recommendations import show_smart_recommendations

    show_smart_recommendations(user)


class RoutingAndRecommendationTests(unittest.TestCase):

    def setUp(self):
        _cached_osrm_table_query.clear()
        _cached_osrm_route_query.clear()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "rec_test.db"
        initialize_db(self.database_path)

        connection = get_connection(self.database_path)
        try:
            self.owner_id = connection.execute("""
                INSERT INTO users (full_name, email, password_hash, role, account_status)
                VALUES ('Owner', 'owner@rec.test', 'pbkdf2_sha256$1$a$b', 'owner', 'active')
            """).lastrowid
            self.driver_id = connection.execute("""
                INSERT INTO users (full_name, email, password_hash, role, account_status)
                VALUES ('Driver One', 'driver1@rec.test', 'pbkdf2_sha256$1$a$b', 'driver', 'active')
            """).lastrowid
            self.driver2_id = connection.execute("""
                INSERT INTO users (full_name, email, password_hash, role, account_status)
                VALUES ('Driver Two', 'driver2@rec.test', 'pbkdf2_sha256$1$a$b', 'driver', 'active')
            """).lastrowid
            self.admin_id = connection.execute("""
                INSERT INTO users (full_name, email, password_hash, role, account_status)
                VALUES ('Admin User', 'admin@rec.test', 'pbkdf2_sha256$1$a$b', 'admin', 'active')
            """).lastrowid
            self.vehicle_id = connection.execute("""
                INSERT INTO vehicles (user_id, plate_number, vehicle_type)
                VALUES (?, 'REC-101', 'car')
            """, (self.driver_id,)).lastrowid
            self.vehicle2_id = connection.execute("""
                INSERT INTO vehicles (user_id, plate_number, vehicle_type)
                VALUES (?, 'REC-202', 'car')
            """, (self.driver2_id,)).lastrowid
            connection.commit()
        finally:
            connection.close()

        self.driver = {"id": self.driver_id, "full_name": "Driver One", "role": "driver"}
        self.driver2 = {"id": self.driver2_id, "full_name": "Driver Two", "role": "driver"}
        self.owner = {"id": self.owner_id, "full_name": "Owner", "role": "owner"}
        self.admin = {"id": self.admin_id, "full_name": "Admin User", "role": "admin"}

    def tearDown(self):
        _cached_osrm_table_query.clear()
        _cached_osrm_route_query.clear()
        self.temp_dir.cleanup()

    def _add_location(self, name, lat, lon, hourly_rate=100.0, slots=2, status="active"):
        connection = get_connection(self.database_path)
        try:
            loc_id = connection.execute("""
                INSERT INTO parking_locations (
                    owner_id, name, address, city, latitude, longitude,
                    total_slots, hourly_rate, status
                ) VALUES (?, ?, 'Test Addr', 'Lahore', ?, ?, ?, ?, ?)
            """, (self.owner_id, name, lat, lon, slots, hourly_rate, status)).lastrowid
            for num in range(1, slots + 1):
                connection.execute("""
                    INSERT INTO parking_slots (location_id, slot_number, status)
                    VALUES (?, ?, 'available')
                """, (loc_id, f"S-{num:02d}"))
            connection.commit()
            return loc_id
        finally:
            connection.close()

    def test_invalid_destination_coordinates_rejected_in_service_and_ui(self):
        invalid_coords = [
            (-90.1, 74.35),
            (90.1, 74.35),
            (31.52, -180.1),
            (31.52, 180.1),
            (None, 74.35),
            (31.52, None),
            ("31.52", 74.35),
            (True, 74.35),
            (float("nan"), 74.35),
            (31.52, float("inf")),
            (0.0, 0.0),
        ]
        for lat, lon in invalid_coords:
            with self.subTest(lat=lat, lon=lon):
                with self.assertRaises(CoordinateValidationError):
                    resolve_origin_and_destination(lat, lon)

        # Partial origin rejected
        with self.assertRaisesRegex(CoordinateValidationError, "Starting Origin"):
            resolve_origin_and_destination(31.5204, 74.3587, origin_lat=31.50, origin_lon=None)

        # UI test: setting destination to (0.0, 0.0) renders st.error without crashing
        with patch("modules.smart_recommendations.get_connection", side_effect=lambda db=None: get_connection(db or self.database_path)):
            at = AppTest.from_function(_render_smart_recommendations_page, args=(self.driver,)).run(timeout=10)
            at.number_input[0].set_value(0.0)
            at.number_input[1].set_value(0.0).run(timeout=10)

        self.assertFalse(at.exception)
        self.assertTrue(at.error)
        self.assertIn("0.0, 0.0", at.error[0].value)

    def test_null_and_invalid_parking_location_coordinates_skipped_safely(self):
        self._add_location("Null Lot", None, None, hourly_rate=50.0, slots=3)
        self._add_location("OutOfRange Lot", 95.0, 74.35, hourly_rate=50.0, slots=3)
        self._add_location("DefaultZero Lot", 0.0, 0.0, hourly_rate=50.0, slots=3)
        valid_id = self._add_location("Valid Gulberg", 31.5100, 74.3500, hourly_rate=100.0, slots=2)

        candidates = fetch_active_parking_candidates(self.database_path)
        self.assertEqual(len(candidates), 4)

        with patch(
            "modules.smart_recommendations.get_road_distance_and_duration_table",
            return_value=[{"distance_km": 2.5, "duration_minutes": 4.0}],
        ):
            valid_df, skipped = evaluate_candidates(candidates, 31.5204, 74.3587)

        self.assertEqual(len(valid_df), 1)
        self.assertEqual(int(valid_df.iloc[0]["id"]), valid_id)
        self.assertEqual([item["name"] for item in skipped], ["Null Lot", "OutOfRange Lot", "DefaultZero Lot"])

        # AppTest end-to-end: skipped warning displayed, valid lot ranked, no crash
        with patch("modules.smart_recommendations.get_connection", side_effect=lambda db=None: get_connection(db or self.database_path)), \
             patch("modules.smart_recommendations.get_road_distance_and_duration_table", return_value=[{"distance_km": 2.5, "duration_minutes": 4.0}]), \
             patch("modules.routing.get_road_distance_matrix", return_value=None), \
             patch("modules.smart_recommendations.get_road_route", return_value=None):
            at = AppTest.from_function(_render_smart_recommendations_page, args=(self.driver,)).run(timeout=10)

        self.assertFalse(at.exception)
        self.assertFalse(at.error)
        warning_texts = " ".join(w.value for w in at.warning)
        self.assertIn("Null Lot", warning_texts)
        self.assertIn("OutOfRange Lot", warning_texts)
        self.assertIn("DefaultZero Lot", warning_texts)
        self.assertTrue(any("Valid Gulberg" in m.value for m in at.markdown))

    def test_all_invalid_locations_render_warning_without_crash(self):
        self._add_location("Broken Only", None, 74.35, hourly_rate=100.0, slots=2)
        with patch("modules.smart_recommendations.get_connection", side_effect=lambda db=None: get_connection(db or self.database_path)):
            at = AppTest.from_function(_render_smart_recommendations_page, args=(self.driver,)).run(timeout=10)

        self.assertFalse(at.exception)
        self.assertTrue(any("valid coordinates" in w.value.lower() for w in at.warning))

    def test_haversine_stability_clamping_and_duplicate_removal(self):
        self.assertFalse(hasattr(smart_recommendations, "calculate_distance"))
        self.assertEqual(haversine_distance(31.5204, 74.3587, 31.5204, 74.3587), 0.0)
        # Antipodal points (0, 0) to (0, 180) must clamp a in [0, 1] without math domain error.
        antipodal = haversine_distance(0.0, 0.0, 0.0, 180.0)
        self.assertAlmostEqual(antipodal, math.pi * 6371.0, places=4)
        with self.assertRaises(CoordinateValidationError):
            haversine_distance(91.0, 74.35, 31.51, 74.35)
        with self.assertRaises(CoordinateValidationError):
            validate_coordinate_pair(float("nan"), 74.35)

    def test_single_candidate_normalization_returns_100_percent(self):
        df = pd.DataFrame([{
            "id": 1,
            "name": "OnlyLot",
            "distance_km": 2.6,
            "hourly_rate": 100.0,
            "available_slots": 5,
        }])
        for pref in ("Balanced", "Near Destination", "Cheapest"):
            ranked = rank_parking_candidates(df, pref)
            self.assertAlmostEqual(float(ranked.iloc[0]["recommendation_score"]), 100.0, places=6)

    def test_multiple_candidate_ranking_for_close_distances_and_preferences(self):
        df = pd.DataFrame([
            {"id": 1, "name": "LotA_Close", "distance_km": 1.0, "hourly_rate": 100.0, "available_slots": 1},
            {"id": 2, "name": "LotB_SlightlyFarther_ManySlots", "distance_km": 1.1, "hourly_rate": 100.0, "available_slots": 10},
        ])
        ranked_near = rank_parking_candidates(df, "Near Destination")
        self.assertEqual(ranked_near.iloc[0]["name"], "LotA_Close")
        self.assertAlmostEqual(float(ranked_near.iloc[0]["recommendation_score"]), 80.0, places=6)
        self.assertAlmostEqual(float(ranked_near.iloc[1]["recommendation_score"]), 40.0, places=6)

        df_price = pd.DataFrame([
            {"id": 1, "name": "ExpensiveClose", "distance_km": 1.0, "hourly_rate": 300.0, "available_slots": 5},
            {"id": 2, "name": "CheapMedium", "distance_km": 3.0, "hourly_rate": 50.0, "available_slots": 5},
        ])
        ranked_cheap = rank_parking_candidates(df_price, "Cheapest")
        self.assertEqual(ranked_cheap.iloc[0]["name"], "CheapMedium")

    def test_deterministic_tie_breaking(self):
        rows = [
            {"id": 3, "name": "Lot 3", "distance_km": 2.0, "hourly_rate": 100.0, "available_slots": 4},
            {"id": 1, "name": "Lot 1", "distance_km": 2.0, "hourly_rate": 100.0, "available_slots": 4},
            {"id": 2, "name": "Lot 2", "distance_km": 2.0, "hourly_rate": 100.0, "available_slots": 4},
        ]
        first_order = list(rank_parking_candidates(pd.DataFrame(rows), "Balanced")["id"])
        reversed_order = list(rank_parking_candidates(pd.DataFrame(list(reversed(rows))), "Balanced")["id"])
        self.assertEqual(first_order, [1, 2, 3])
        self.assertEqual(reversed_order, [1, 2, 3])

    def test_osrm_success_and_failure_logging_plus_labeled_fallback(self):
        ok_resp = MagicMock()
        ok_resp.json.return_value = {
            "code": "Ok",
            "routes": [{"distance": 2605.2, "duration": 200.9, "geometry": {"coordinates": [[74.35, 31.52], [74.35, 31.51]]}}],
            "distances": [[0, 2605.2], [2195.8, 0]],
        }
        with patch("modules.routing.requests.get", return_value=ok_resp):
            dist = get_road_distance(31.5204, 74.3587, 31.5100, 74.3500)
            mat = get_road_distance_matrix([
                {"latitude": 31.5204, "longitude": 74.3587},
                {"latitude": 31.5100, "longitude": 74.3500},
            ])
            route = get_road_route(31.5204, 74.3587, 31.5100, 74.3500)

        self.assertAlmostEqual(dist["distance_km"], 2.6052, places=4)
        self.assertAlmostEqual(mat[0][1], 2.6052, places=4)
        self.assertEqual(len(route["coordinates"]), 2)

        # OSRM failure must log structured warning and return None
        with patch("modules.routing.requests.get", side_effect=requests.Timeout("timed out")), \
             self.assertLogs(routing.logger, level="WARNING") as cm:
            self.assertIsNone(get_road_distance(31.5204, 74.3587, 31.5100, 74.3500))
            self.assertIsNone(get_road_route(31.5204, 74.3587, 31.5100, 74.3500))
        self.assertTrue(any("reason=timeout" in msg for msg in cm.output))

        # UI fallback labels straight-line estimate explicitly when OSRM fails
        self._add_location("Gulberg Lot", 31.5100, 74.3500, hourly_rate=100.0, slots=2)
        with patch("modules.smart_recommendations.get_connection", side_effect=lambda db=None: get_connection(db or self.database_path)), \
             patch("modules.routing.requests.get", side_effect=requests.Timeout("timed out")):
            at = AppTest.from_function(_render_smart_recommendations_page, args=(self.driver,)).run(timeout=10)

        self.assertFalse(at.exception)
        self.assertEqual(at.metric[0].label, "Est. Straight-Line Distance")
        self.assertTrue(any("straight-line" in info.value.lower() for info in at.info))
        self.assertTrue(any("not a road-driving route" in w.value.lower() for w in at.warning))

    def test_distinct_origin_and_destination_semantics(self):
        # Parking A is near destination (31.5204, 74.3587); Parking B is near origin (31.4700, 74.2700)
        self._add_location("Near Destination Lot", 31.5210, 74.3590, hourly_rate=100.0, slots=3)
        self._add_location("Near Origin Lot", 31.4705, 74.2705, hourly_rate=100.0, slots=3)

        route_calls = []

        def fake_road_route(o_lat, o_lon, d_lat, d_lon):
            route_calls.append((o_lat, o_lon, d_lat, d_lon))
            return {
                "coordinates": [[o_lon, o_lat], [d_lon, d_lat]],
                "distance_km": 11.2,
                "duration_minutes": 18.5,
            }

        def fake_table(o_lat, o_lon, dests):
            return [
                {"distance_km": haversine_distance(o_lat, o_lon, d["latitude"], d["longitude"]), "duration_minutes": 5.0}
                for d in dests
            ]

        with patch("modules.smart_recommendations.get_connection", side_effect=lambda db=None: get_connection(db or self.database_path)), \
             patch("modules.smart_recommendations.get_road_distance_and_duration_table", side_effect=fake_table), \
             patch("modules.routing.get_road_distance_matrix", return_value=None), \
             patch("modules.smart_recommendations.get_road_route", side_effect=fake_road_route):
            at = AppTest.from_function(_render_smart_recommendations_page, args=(self.driver,)).run(timeout=10)
            # Set distinct Starting Origin (index 2 & 3)
            at.number_input[2].set_value(31.4700)
            at.number_input[3].set_value(74.2700).run(timeout=10)

        self.assertFalse(at.exception)
        # Initial run routes from destination (31.5204, 74.3587); updated run routes
        # from distinct Origin (31.4700, 74.2700) to the winner Near Destination Lot!
        self.assertEqual(len(route_calls), 2)
        self.assertAlmostEqual(route_calls[-1][0], 31.4700, places=4)
        self.assertAlmostEqual(route_calls[-1][1], 74.2700, places=4)
        self.assertAlmostEqual(route_calls[-1][2], 31.5210, places=4)
        self.assertAlmostEqual(route_calls[-1][3], 74.3590, places=4)

        deck_charts = at.get("deck_gl_json_chart")
        self.assertEqual(len(deck_charts), 1)

    # =========================================================================
    # PHASE 5 STEP 5 TESTS (RTE-01, RTE-02, REC-06, REC-07)
    # =========================================================================

    def test_graph_connectivity_for_clustered_nodes_and_isolated_unreachable_node(self):
        # 1. Empty graph and unknown nodes
        empty_graph = build_graph([])
        self.assertEqual(len(empty_graph), 0)
        self.assertEqual(astar(empty_graph, "START", "1"), (None, float("inf")))

        # 2. Clustered 5-node k=3 graph that previously disconnected START -> P4_CHEAPEST
        clustered_nodes = [
            {"id": "START", "latitude": 31.50, "longitude": 74.30},
            {"id": "P1", "latitude": 31.51, "longitude": 74.31},
            {"id": "P2", "latitude": 31.52, "longitude": 74.32},
            {"id": "P3", "latitude": 31.53, "longitude": 74.33},
            {"id": "P4_CHEAPEST", "latitude": 31.90, "longitude": 74.90},
        ]
        with patch("modules.routing.get_road_distance_matrix", return_value=None):
            g_clustered = build_graph(clustered_nodes, nearest_neighbors=3)
        path, dist = astar(g_clustered, "START", "P4_CHEAPEST")
        self.assertIsNotNone(path)
        self.assertEqual(path[0], "START")
        self.assertEqual(path[-1], "P4_CHEAPEST")
        self.assertTrue(math.isfinite(dist))

        # 3. Isolated node where OSRM explicitly marks all routes to/from node 2 as None
        matrix_with_island = [
            [0.0, 2.0, None],
            [2.0, 0.0, None],
            [None, None, 0.0],
        ]
        island_nodes = [
            {"id": "START", "latitude": 31.50, "longitude": 74.30},
            {"id": "1", "latitude": 31.51, "longitude": 74.31},
            {"id": "ISLAND", "latitude": 31.60, "longitude": 74.40},
        ]
        with patch("modules.routing.get_road_distance_matrix", return_value=matrix_with_island):
            g_island = build_graph(island_nodes, nearest_neighbors=2)
        self.assertEqual(astar(g_island, "START", "1")[0], ["START", "1"])
        self.assertEqual(astar(g_island, "START", "ISLAND"), (None, float("inf")))

    def test_map_renders_independently_when_astar_returns_no_path(self):
        self._add_location("Gulberg Lot", 31.5100, 74.3500, hourly_rate=100.0, slots=2)

        # Case A: A* fails, OSRM route succeeds -> map still renders with PathLayer + markers
        with patch("modules.smart_recommendations.get_connection", side_effect=lambda db=None: get_connection(db or self.database_path)), \
             patch("modules.smart_recommendations.get_road_distance_and_duration_table", return_value=[{"distance_km": 2.6, "duration_minutes": 4.0}]), \
             patch("modules.routing.get_road_distance_matrix", return_value=None), \
             patch("modules.smart_recommendations.astar", return_value=(None, float("inf"))), \
             patch("modules.smart_recommendations.get_road_route", return_value={"coordinates": [[74.3587, 31.5204], [74.3500, 31.5100]], "distance_km": 2.6, "duration_minutes": 4.0}):
            at = AppTest.from_function(_render_smart_recommendations_page, args=(self.driver,)).run(timeout=10)

        self.assertFalse(at.exception)
        self.assertEqual(len(at.get("deck_gl_json_chart")), 1)
        self.assertTrue(any("no a* path" in w.value.lower() for w in at.warning))
        self.assertTrue(any(m.label == "Actual Road Distance (Origin to Parking)" for m in at.metric))

        # Case B: A* fails AND OSRM route fails -> markers-only map renders without invented road route
        _cached_osrm_table_query.clear()
        _cached_osrm_route_query.clear()
        layers_no_route = build_route_map_layers(
            31.5204, 74.3587, 31.5204, 74.3587, False,
            {"name": "Gulberg Lot", "latitude": 31.51, "longitude": 74.35}, None,
        )
        self.assertEqual(len(layers_no_route), 1)
        self.assertEqual(layers_no_route[0].type, "ScatterplotLayer")

        with patch("modules.smart_recommendations.get_connection", side_effect=lambda db=None: get_connection(db or self.database_path)), \
             patch("modules.smart_recommendations.get_road_distance_and_duration_table", return_value=[{"distance_km": 2.6, "duration_minutes": 4.0}]), \
             patch("modules.routing.get_road_distance_matrix", return_value=None), \
             patch("modules.smart_recommendations.astar", return_value=(None, float("inf"))), \
             patch("modules.smart_recommendations.get_road_route", return_value=None):
            at_markers = AppTest.from_function(_render_smart_recommendations_page, args=(self.driver,)).run(timeout=10)

        self.assertFalse(at_markers.exception)
        self.assertEqual(len(at_markers.get("deck_gl_json_chart")), 1)
        self.assertTrue(any("markers without a road route" in w.value.lower() for w in at_markers.warning))

    def test_osrm_table_api_success_failure_missing_entries_and_caching(self):
        # 1. Table API success + missing entry handling
        ok_table_resp = MagicMock()
        ok_table_resp.json.return_value = {
            "code": "Ok",
            "distances": [[0, 2605.2, None]],
            "durations": [[0, 210.0, None]],
        }
        dests = [
            {"id": 1, "name": "Lot 1", "latitude": 31.51, "longitude": 74.35, "hourly_rate": 100.0, "available_slots": 2},
            {"id": 2, "name": "Lot 2", "latitude": 31.47, "longitude": 74.39, "hourly_rate": 120.0, "available_slots": 3},
        ]
        with patch("modules.routing.requests.get", return_value=ok_table_resp) as mock_get:
            table = get_road_distance_and_duration_table(31.5204, 74.3587, dests)
            self.assertEqual(len(table), 2)
            self.assertAlmostEqual(table[0]["distance_km"], 2.6052, places=4)
            self.assertAlmostEqual(table[0]["duration_minutes"], 3.5, places=4)
            self.assertIsNone(table[1])
            mock_get.assert_called_once()

        # 2. evaluate_candidates uses 1 consolidated cached table call & falls back per missing entry
        with patch("modules.smart_recommendations.get_road_distance_and_duration_table", return_value=table) as mock_table:
            evaluated, skipped = evaluate_candidates(pd.DataFrame(dests), 31.5204, 74.3587)
            # Second call with same coordinates reuses st.cache_data
            evaluated2, _ = evaluate_candidates(pd.DataFrame(dests), 31.5204, 74.3587)
            mock_table.assert_called_once()

        self.assertEqual(skipped, [])
        self.assertEqual(list(evaluated["distance_source"]), ["osrm", "haversine_fallback"])
        self.assertEqual(len(evaluated2), 2)

        # 3. Cache clear / expiration triggers fresh call, and transient None failures are not cached
        _cached_osrm_table_query.clear()
        with patch("modules.smart_recommendations.get_road_distance_and_duration_table", return_value=None) as mock_fail:
            self.assertIsNone(get_cached_osrm_table(31.5204, 74.3587, dests))
            self.assertIsNone(get_cached_osrm_table(31.5204, 74.3587, dests))
            self.assertEqual(mock_fail.call_count, 2)

        # 4. Route cache reuses detailed geometry for selected recommendation only
        route_payload = {"coordinates": [[74.35, 31.52], [74.35, 31.51]], "distance_km": 2.6, "duration_minutes": 4.0}
        with patch("modules.smart_recommendations.get_road_route", return_value=route_payload) as mock_route:
            r1 = get_cached_osrm_route(31.5204, 74.3587, 31.51, 74.35)
            r2 = get_cached_osrm_route(31.5204, 74.3587, 31.51, 74.35)
            mock_route.assert_called_once()
        self.assertEqual(r1, r2)

    def test_availability_recheck_booking_handoff_and_concurrency_protection(self):
        loc_id = self._add_location("Bookable Lot", 31.5100, 74.3500, hourly_rate=100.0, slots=1)
        conn = get_connection(self.database_path)
        slot_id = conn.execute("SELECT id FROM parking_slots WHERE location_id = ?", (loc_id,)).fetchone()[0]
        conn.close()

        # 1. Successful booking via AppTest -> reservation_service creates confirmed reservation & reserves slot
        with patch("modules.smart_recommendations.get_connection", side_effect=lambda db=None: get_connection(db or self.database_path)), \
             patch("modules.reservation_service.get_connection", side_effect=lambda db=None: get_connection(db or self.database_path)), \
             patch("modules.smart_recommendations.get_road_distance_and_duration_table", return_value=[{"distance_km": 2.6, "duration_minutes": 4.0}]), \
             patch("modules.routing.get_road_distance_matrix", return_value=None), \
             patch("modules.smart_recommendations.get_road_route", return_value=None):
            at = AppTest.from_function(_render_smart_recommendations_page, args=(self.driver,)).run(timeout=10)
            at.form("quick_book_recommended_form").form_submit_button[0].click().run(timeout=10)

        self.assertFalse(at.exception)
        self.assertTrue(any("confirmed" in s.value.lower() for s in at.success))

        conn = get_connection(self.database_path)
        slot_status = conn.execute("SELECT status FROM parking_slots WHERE id = ?", (slot_id,)).fetchone()[0]
        res_count = conn.execute("SELECT COUNT(*) FROM reservations WHERE slot_id = ? AND status = 'confirmed'", (slot_id,)).fetchone()[0]
        conn.close()
        self.assertEqual(slot_status, "reserved")
        self.assertEqual(res_count, 1)

        # 2. Recheck rejects booking when slot is no longer available
        with self.assertRaises(BookingConflictError):
            book_recommended_parking(
                self.driver2, self.driver2_id, self.vehicle2_id, loc_id,
                "2027-03-01 10:00:00", "2027-03-01 12:00:00",
                slot_id=slot_id, database_path=self.database_path,
            )

        # 3. Concurrent booking attempts on a fresh 1-slot location allow only 1 winner
        loc2_id = self._add_location("Contended Lot", 31.5150, 74.3550, hourly_rate=100.0, slots=1)
        barrier = threading.Barrier(2)

        def attempt(actor, d_id, v_id):
            barrier.wait()
            try:
                return book_recommended_parking(
                    actor, d_id, v_id, loc2_id,
                    "2027-03-02 10:00:00", "2027-03-02 12:00:00",
                    database_path=self.database_path,
                ), None
            except BookingConflictError as err:
                return None, err

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(attempt, self.driver, self.driver_id, self.vehicle_id)
            f2 = pool.submit(attempt, self.driver2, self.driver2_id, self.vehicle2_id)
            outcomes = [f1.result(), f2.result()]

        successes = [res for res, err in outcomes if res is not None]
        conflicts = [err for res, err in outcomes if err is not None]
        self.assertEqual(len(successes), 1)
        self.assertEqual(len(conflicts), 1)

        # 4. Inactive location rejected at recheck
        loc3_id = self._add_location("Closed Lot", 31.5160, 74.3560, hourly_rate=100.0, slots=1, status="inactive")
        with self.assertRaises(ReservationValidationError):
            book_recommended_parking(
                self.driver, self.driver_id, self.vehicle_id, loc3_id,
                "2027-03-03 10:00:00", "2027-03-03 12:00:00",
                database_path=self.database_path,
            )

    def test_missing_booking_details_direct_user_to_reservations(self):
        self._add_location("Gulberg Lot", 31.5100, 74.3500, hourly_rate=100.0, slots=2)

        # Driver without any vehicle -> directed to Reservations page, no quick booking form rendered
        conn = get_connection(self.database_path)
        no_veh_driver_id = conn.execute("""
            INSERT INTO users (full_name, email, password_hash, role, account_status)
            VALUES ('No Vehicle Driver', 'noveh@rec.test', 'pbkdf2_sha256$1$a$b', 'driver', 'active')
        """).lastrowid
        conn.commit()
        conn.close()
        no_veh_driver = {"id": no_veh_driver_id, "full_name": "No Vehicle Driver", "role": "driver"}

        with patch("modules.smart_recommendations.get_connection", side_effect=lambda db=None: get_connection(db or self.database_path)), \
             patch("modules.smart_recommendations.get_road_distance_and_duration_table", return_value=[{"distance_km": 2.6, "duration_minutes": 4.0}]), \
             patch("modules.routing.get_road_distance_matrix", return_value=None), \
             patch("modules.smart_recommendations.get_road_route", return_value=None):
            at_driver = AppTest.from_function(_render_smart_recommendations_page, args=(no_veh_driver,)).run(timeout=10)
            at_admin = AppTest.from_function(_render_smart_recommendations_page, args=(self.admin,)).run(timeout=10)
            at_owner = AppTest.from_function(_render_smart_recommendations_page, args=(self.owner,)).run(timeout=10)

        self.assertFalse(at_driver.exception)
        self.assertTrue(any("reservations" in i.value.lower() for i in at_driver.info))
        self.assertFalse(at_admin.exception)
        self.assertTrue(any("reservations" in i.value.lower() for i in at_admin.info))
        self.assertFalse(at_owner.exception)
        self.assertTrue(any("reservations" in i.value.lower() for i in at_owner.info))


if __name__ == "__main__":
    unittest.main(verbosity=2)
