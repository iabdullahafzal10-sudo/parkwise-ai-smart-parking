"""Phase 5 Step 3 tests for parking location coordinate validation (temp SQLite DBs)."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from database.db import get_connection, initialize_db
from modules.parking_management import (
    LocationValidationError,
    create_parking_location,
    update_parking_location,
    validate_coordinates,
)


def _render_parking_management_page(user):
    import sys
    from pathlib import Path

    repo_root = str(Path(r"D:\5th_Semester\AI\Lab\Project\ParkWise"))
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)

    from modules.parking_management import show_parking_management

    show_parking_management(user)


class ParkingLocationCoordinateValidationTests(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "parking_mgmt_test.db"
        initialize_db(self.database_path)

        connection = get_connection(self.database_path)
        try:
            self.owner_id = connection.execute("""
                INSERT INTO users (full_name, email, password_hash, role, account_status)
                VALUES ('Owner One', 'owner@coord.test', 'pbkdf2_sha256$1$a$b', 'owner', 'active')
            """).lastrowid
            self.admin_id = connection.execute("""
                INSERT INTO users (full_name, email, password_hash, role, account_status)
                VALUES ('Super Admin', 'admin@coord.test', 'pbkdf2_sha256$1$a$b', 'admin', 'active')
            """).lastrowid
            connection.commit()
        finally:
            connection.close()

        self.owner = {
            "id": self.owner_id,
            "full_name": "Owner One",
            "email": "owner@coord.test",
            "role": "owner",
        }
        self.admin = {
            "id": self.admin_id,
            "full_name": "Super Admin",
            "email": "admin@coord.test",
            "role": "admin",
        }

    def tearDown(self):
        self.temp_dir.cleanup()

    def _location_count(self):
        connection = get_connection(self.database_path)
        try:
            return connection.execute("SELECT COUNT(*) FROM parking_locations").fetchone()[0]
        finally:
            connection.close()

    def _get_location(self, location_id):
        connection = get_connection(self.database_path)
        try:
            return connection.execute("""
                SELECT name, address, city, latitude, longitude, total_slots, hourly_rate, status
                FROM parking_locations WHERE id = ?
            """, (location_id,)).fetchone()
        finally:
            connection.close()

    def test_valid_positive_negative_and_boundary_coordinates(self):
        valid_pairs = [
            (31.5204, 74.3587),
            (-33.8688, 151.2093),
            (-23.5505, -46.6333),
            (90.0, 180.0),
            (-90.0, -180.0),
            (0.0, 74.3587),
            (31.5204, 0.0),
        ]
        for lat, lon in valid_pairs:
            with self.subTest(lat=lat, lon=lon):
                self.assertEqual(validate_coordinates(lat, lon), (float(lat), float(lon)))

        loc_id = create_parking_location(
            actor=self.owner,
            owner_id=self.owner_id,
            name="Sydney Lot",
            address="George St",
            city="Sydney",
            latitude=-33.8688,
            longitude=151.2093,
            total_slots=4,
            hourly_rate=150.0,
            database_path=self.database_path,
        )
        row = self._get_location(loc_id)
        self.assertEqual((row[3], row[4]), (-33.8688, 151.2093))

    def test_out_of_range_latitudes_and_longitudes_are_rejected(self):
        invalid_pairs = [
            (-90.0001, 74.3587),
            (90.0001, 74.3587),
            (-91.0, 0.0),
            (91.0, 0.0),
            (31.5204, -180.0001),
            (31.5204, 180.0001),
            (0.0, -181.0),
            (0.0, 181.0),
        ]
        for lat, lon in invalid_pairs:
            with self.subTest(lat=lat, lon=lon):
                with self.assertRaises(LocationValidationError):
                    create_parking_location(
                        self.owner, self.owner_id, "Bad", "Addr", "Lahore",
                        lat, lon, 2, 100.0, self.database_path,
                    )
        self.assertEqual(self._location_count(), 0)

    def test_null_non_numeric_nan_infinity_and_default_zero_zero_are_rejected(self):
        invalid_pairs = [
            (None, 74.3587),
            (31.5204, None),
            (None, None),
            ("31.5204", 74.3587),
            (31.5204, "abc"),
            (True, 74.3587),
            (31.5204, False),
            (float("nan"), 74.3587),
            (31.5204, float("nan")),
            (float("inf"), 74.3587),
            (31.5204, float("-inf")),
            (0.0, 0.0),
            (0, 0),
        ]
        for lat, lon in invalid_pairs:
            with self.subTest(lat=lat, lon=lon):
                with self.assertRaises(LocationValidationError):
                    create_parking_location(
                        self.owner, self.owner_id, "Bad", "Addr", "Lahore",
                        lat, lon, 2, 100.0, self.database_path,
                    )
        self.assertEqual(self._location_count(), 0)

    def test_creating_location_without_coordinates_fails_in_service_and_ui(self):
        with self.assertRaisesRegex(LocationValidationError, "required"):
            create_parking_location(
                self.owner, self.owner_id, "No Coords", "Addr", "Lahore",
                None, None, 3, 100.0, self.database_path,
            )
        self.assertEqual(self._location_count(), 0)

        with patch("modules.parking_management.get_connection", side_effect=lambda db=None: get_connection(db or self.database_path)), \
             patch("modules.auth.get_connection", side_effect=lambda db=None: get_connection(db or self.database_path)):
            at = AppTest.from_function(_render_parking_management_page, args=(self.owner,)).run(timeout=10)
            add_form = at.form("add_location_form")
            # Default latitude/longitude inputs in Add Location must be empty (None), not 0.0.
            self.assertIsNone(add_form.number_input[0].value)
            self.assertIsNone(add_form.number_input[2].value)
            add_form.text_input[0].set_value("Liberty Lot")
            add_form.text_input[1].set_value("Liberty Market")
            add_form.form_submit_button[0].click().run(timeout=10)

        self.assertFalse(at.exception)
        self.assertTrue(at.error)
        self.assertIn("required", at.error[0].value.lower())
        self.assertEqual(self._location_count(), 0)

    def test_editing_location_preserves_existing_coordinates_and_allows_updates(self):
        loc_id = create_parking_location(
            self.owner, self.owner_id, "Gulberg Lot", "Main Blvd", "Lahore",
            31.5100, 74.3500, 5, 100.0, self.database_path,
        )

        # Edit other fields in UI without touching coordinate inputs -> coordinates preserved.
        with patch("modules.parking_management.get_connection", side_effect=lambda db=None: get_connection(db or self.database_path)), \
             patch("modules.auth.get_connection", side_effect=lambda db=None: get_connection(db or self.database_path)):
            at = AppTest.from_function(_render_parking_management_page, args=(self.owner,)).run(timeout=10)
            edit_form = at.form("edit_location_form")
            self.assertAlmostEqual(edit_form.number_input(key=f"edit_latitude_{loc_id}").value, 31.5100, places=6)
            self.assertAlmostEqual(edit_form.number_input(key=f"edit_longitude_{loc_id}").value, 74.3500, places=6)
            edit_form.text_input[0].set_value("Gulberg Updated")
            edit_form.form_submit_button[0].click().run(timeout=10)

        self.assertFalse(at.exception)
        self.assertFalse(at.error)
        row = self._get_location(loc_id)
        self.assertEqual(row[0], "Gulberg Updated")
        self.assertAlmostEqual(row[3], 31.5100, places=6)
        self.assertAlmostEqual(row[4], 74.3500, places=6)

        # Update coordinates through UI and verify persistence.
        with patch("modules.parking_management.get_connection", side_effect=lambda db=None: get_connection(db or self.database_path)), \
             patch("modules.auth.get_connection", side_effect=lambda db=None: get_connection(db or self.database_path)):
            at = AppTest.from_function(_render_parking_management_page, args=(self.owner,)).run(timeout=10)
            edit_form = at.form("edit_location_form")
            edit_form.number_input(key=f"edit_latitude_{loc_id}").set_value(31.5250)
            edit_form.number_input(key=f"edit_longitude_{loc_id}").set_value(74.3650)
            edit_form.form_submit_button[0].click().run(timeout=10)

        self.assertFalse(at.exception)
        row = self._get_location(loc_id)
        self.assertAlmostEqual(row[3], 31.5250, places=6)
        self.assertAlmostEqual(row[4], 74.3650, places=6)

    def test_invalid_coordinates_never_overwrite_existing_location_on_update(self):
        loc_id = create_parking_location(
            self.owner, self.owner_id, "DHA Lot", "Commercial Area", "Lahore",
            31.4700, 74.3900, 4, 120.0, self.database_path,
        )

        for bad_lat, bad_lon in ((95.0, 74.39), (31.47, -185.0), (0.0, 0.0), (None, 74.39), (float("nan"), 74.39)):
            with self.subTest(bad_lat=bad_lat, bad_lon=bad_lon):
                with self.assertRaises(LocationValidationError):
                    update_parking_location(
                        self.owner, loc_id, "Should Not Save", "Commercial Area", "Lahore",
                        200.0, "inactive", bad_lat, bad_lon, self.database_path,
                    )
                row = self._get_location(loc_id)
                self.assertEqual(row[0], "DHA Lot")
                self.assertAlmostEqual(row[3], 31.4700, places=6)
                self.assertAlmostEqual(row[4], 74.3900, places=6)
                self.assertEqual(row[7], "active")

    def test_legacy_null_coordinate_location_loads_edit_ui_safely(self):
        connection = get_connection(self.database_path)
        try:
            loc_id = connection.execute("""
                INSERT INTO parking_locations (
                    owner_id, name, address, city, latitude, longitude, total_slots, hourly_rate, status
                ) VALUES (?, 'Legacy Null Lot', 'Old Addr', 'Lahore', NULL, NULL, 2, 50, 'active')
            """, (self.owner_id,)).lastrowid
            connection.commit()
        finally:
            connection.close()

        with patch("modules.parking_management.get_connection", side_effect=lambda db=None: get_connection(db or self.database_path)), \
             patch("modules.auth.get_connection", side_effect=lambda db=None: get_connection(db or self.database_path)):
            at = AppTest.from_function(_render_parking_management_page, args=(self.owner,)).run(timeout=10)
            self.assertFalse(at.exception)
            self.assertTrue(at.warning)
            edit_form = at.form("edit_location_form")
            edit_form.number_input(key=f"edit_latitude_{loc_id}").set_value(31.5000)
            edit_form.number_input(key=f"edit_longitude_{loc_id}").set_value(74.3400)
            edit_form.form_submit_button[0].click().run(timeout=10)

        self.assertFalse(at.exception)
        row = self._get_location(loc_id)
        self.assertAlmostEqual(row[3], 31.5000, places=6)
        self.assertAlmostEqual(row[4], 74.3400, places=6)


if __name__ == "__main__":
    unittest.main(verbosity=2)
