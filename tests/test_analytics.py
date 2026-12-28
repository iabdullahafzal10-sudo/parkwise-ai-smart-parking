"""Phase 3 dashboard and reports accuracy tests using temporary SQLite DBs."""

import tempfile
import unittest
from pathlib import Path

from database.db import get_connection, initialize_db
from modules.analytics import (
    AnalyticsDataIntegrityError,
    get_dashboard_slot_counts,
    get_location_performance,
)
from modules.reservation_service import (
    create_reservation,
    transition_reservation,
    update_slot_status,
)


class AnalyticsAccuracyTests(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "analytics_test.db"
        initialize_db(self.database_path)

        connection = get_connection(self.database_path)
        self.owner_id = connection.execute("""
            INSERT INTO users (full_name, email, password_hash, role)
            VALUES ('Owner', 'owner@analytics.test', 'test-only', 'owner')
        """).lastrowid
        self.driver_id = connection.execute("""
            INSERT INTO users (full_name, email, password_hash, role)
            VALUES ('Driver', 'driver@analytics.test', 'test-only', 'driver')
        """).lastrowid
        self.admin_id = connection.execute("""
            INSERT INTO users (full_name, email, password_hash, role)
            VALUES ('Admin', 'admin@analytics.test', 'test-only', 'admin')
        """).lastrowid
        self.vehicle_id = connection.execute("""
            INSERT INTO vehicles (user_id, plate_number, vehicle_type)
            VALUES (?, 'ANL-100', 'car')
        """, (self.driver_id,)).lastrowid
        connection.commit()
        connection.close()
        self.owner = {"id": self.owner_id, "role": "owner"}
        self.driver = {"id": self.driver_id, "role": "driver"}
        self.admin = {"id": self.admin_id, "role": "admin"}

    def tearDown(self):
        self.temp_dir.cleanup()

    def add_location(self, name, slot_count):
        connection = get_connection(self.database_path)
        try:
            location_id = connection.execute("""
                INSERT INTO parking_locations (
                    owner_id, name, address, total_slots, hourly_rate
                ) VALUES (?, ?, 'Test address', ?, 100)
            """, (self.owner_id, name, slot_count)).lastrowid
            slots = []
            for number in range(slot_count):
                slots.append(connection.execute("""
                    INSERT INTO parking_slots (location_id, slot_number, status)
                    VALUES (?, ?, 'available')
                """, (location_id, f"{name}-{number + 1}")).lastrowid)
            connection.commit()
            return location_id, slots
        finally:
            connection.close()

    def direct_slot_counts(self):
        connection = get_connection(self.database_path)
        try:
            row = connection.execute("""
                SELECT
                    COUNT(*),
                    SUM(CASE WHEN status = 'available' THEN 1 ELSE 0 END),
                    SUM(CASE WHEN status = 'occupied' THEN 1 ELSE 0 END),
                    SUM(CASE WHEN status = 'reserved' THEN 1 ELSE 0 END),
                    SUM(CASE WHEN status = 'maintenance' THEN 1 ELSE 0 END)
                FROM parking_slots
            """).fetchone()
            return tuple(int(value or 0) for value in row)
        finally:
            connection.close()

    def test_empty_database_is_reported_as_zero(self):
        self.assertEqual(get_dashboard_slot_counts(self.database_path), {
            "total_slots": 0,
            "available_slots": 0,
            "occupied_slots": 0,
            "reserved_slots": 0,
            "maintenance_slots": 0,
        })
        self.assertTrue(get_location_performance(self.database_path).empty)

    def test_dashboard_counts_each_status_independently(self):
        _, slots = self.add_location("Mixed", 4)
        update_slot_status(self.owner, slots[1], "occupied", self.database_path)
        update_slot_status(self.owner, slots[2], "reserved", self.database_path)
        update_slot_status(self.owner, slots[3], "maintenance", self.database_path)

        counts = get_dashboard_slot_counts(self.database_path)
        self.assertEqual(counts, {
            "total_slots": 4,
            "available_slots": 1,
            "occupied_slots": 1,
            "reserved_slots": 1,
            "maintenance_slots": 1,
        })
        self.assertEqual(
            counts["total_slots"],
            counts["available_slots"] + counts["occupied_slots"]
            + counts["reserved_slots"] + counts["maintenance_slots"],
        )
        self.assertEqual(tuple(counts.values()), self.direct_slot_counts())

    def test_dashboard_rejects_missing_or_unexpected_slot_status(self):
        _, slots = self.add_location("Integrity", 1)
        connection = get_connection(self.database_path)
        try:
            connection.execute("UPDATE parking_slots SET status = NULL WHERE id = ?", (slots[0],))
            connection.commit()
        finally:
            connection.close()
        with self.assertRaises(AnalyticsDataIntegrityError):
            get_dashboard_slot_counts(self.database_path)

    def test_performance_counts_slots_once_with_multiple_historical_reservations(self):
        alpha_id, alpha_slots = self.add_location("Alpha", 5)
        beta_id, beta_slots = self.add_location("Beta", 2)
        update_slot_status(self.owner, alpha_slots[1], "occupied", self.database_path)
        update_slot_status(self.owner, alpha_slots[2], "reserved", self.database_path)
        update_slot_status(self.owner, alpha_slots[3], "maintenance", self.database_path)

        # Complete two reservations on the same physical slot.  The report
        # must show two reservations but still only five Alpha slots.
        for start, end in (
            ("2027-02-01 10:00:00", "2027-02-01 11:00:00"),
            ("2027-02-02 10:00:00", "2027-02-02 11:00:00"),
        ):
            reservation = create_reservation(
                self.driver, self.driver_id, self.vehicle_id, alpha_slots[0],
                start, end, self.database_path,
            )
            transition_reservation(self.admin, reservation["id"], "active", self.database_path)
            transition_reservation(self.admin, reservation["id"], "completed", self.database_path)

        performance = get_location_performance(self.database_path).set_index("location_id")
        alpha = performance.loc[alpha_id]
        beta = performance.loc[beta_id]
        self.assertEqual(int(alpha["total_slots"]), 5)
        self.assertEqual(int(alpha["available_slots"]), 2)
        self.assertEqual(int(alpha["occupied_slots"]), 1)
        self.assertEqual(int(alpha["reserved_slots"]), 1)
        self.assertEqual(int(alpha["maintenance_slots"]), 1)
        self.assertEqual(int(alpha["total_reservations"]), 2)
        self.assertEqual(int(alpha["completed_revenue"]), 200)
        self.assertEqual(int(beta["total_slots"]), len(beta_slots))
        self.assertEqual(int(beta["total_reservations"]), 0)

        connection = get_connection(self.database_path)
        try:
            direct_slots = connection.execute(
                "SELECT COUNT(*) FROM parking_slots WHERE location_id = ?", (alpha_id,)
            ).fetchone()[0]
            direct_reservations = connection.execute("""
                SELECT COUNT(*) FROM reservations r
                JOIN parking_slots ps ON ps.id = r.slot_id
                WHERE ps.location_id = ?
            """, (alpha_id,)).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(int(alpha["total_slots"]), direct_slots)
        self.assertEqual(int(alpha["total_reservations"]), direct_reservations)

    def test_location_with_no_slots_or_reservations_is_retained(self):
        location_id, _ = self.add_location("Empty Location", 0)
        performance = get_location_performance(self.database_path).set_index("location_id")
        row = performance.loc[location_id]
        self.assertEqual(int(row["total_slots"]), 0)
        self.assertEqual(int(row["total_reservations"]), 0)


if __name__ == "__main__":
    unittest.main()
