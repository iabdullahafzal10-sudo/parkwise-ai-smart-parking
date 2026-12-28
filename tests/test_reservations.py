"""Phase 2 reservation integrity tests using a disposable SQLite database."""

import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from database.db import get_connection, initialize_db
from modules.reservation_service import (
    BookingConflictError,
    InvalidStatusTransitionError,
    ReservationAuthorizationError,
    ReservationValidationError,
    create_reservation,
    transition_reservation,
    update_slot_status,
)


START = "2027-01-10 10:00:00"
END = "2027-01-10 12:00:00"


class ReservationIntegrityTests(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "reservation_test.db"
        initialize_db(self.database_path)

        connection = get_connection(self.database_path)
        for name, email, role in (
            ("Admin", "admin@test.local", "admin"),
            ("Owner", "owner@test.local", "owner"),
            ("Other Owner", "other-owner@test.local", "owner"),
            ("Driver", "driver@test.local", "driver"),
            ("Other Driver", "other-driver@test.local", "driver"),
        ):
            connection.execute("""
                INSERT INTO users (full_name, email, password_hash, role)
                VALUES (?, ?, 'test-only-hash', ?)
            """, (name, email, role))
        ids = {
            email: user_id
            for user_id, email in connection.execute("SELECT id, email FROM users")
        }
        self.admin = {"id": ids["admin@test.local"], "role": "admin"}
        self.owner = {"id": ids["owner@test.local"], "role": "owner"}
        self.other_owner = {"id": ids["other-owner@test.local"], "role": "owner"}
        self.driver = {"id": ids["driver@test.local"], "role": "driver"}
        self.other_driver = {"id": ids["other-driver@test.local"], "role": "driver"}
        self.driver_id = self.driver["id"]

        cursor = connection.execute("""
            INSERT INTO parking_locations (
                owner_id, name, address, total_slots, hourly_rate, status
            ) VALUES (?, 'Test Location', 'Test Address', 3, 100, 'active')
        """, (self.owner["id"],))
        self.location_id = cursor.lastrowid
        self.slot_ids = []
        for slot_number in ("A-01", "A-02", "A-03"):
            cursor = connection.execute("""
                INSERT INTO parking_slots (location_id, slot_number, status)
                VALUES (?, ?, 'available')
            """, (self.location_id, slot_number))
            self.slot_ids.append(cursor.lastrowid)
        cursor = connection.execute("""
            INSERT INTO vehicles (user_id, plate_number, vehicle_type)
            VALUES (?, 'TEST-100', 'car')
        """, (self.driver_id,))
        self.vehicle_id = cursor.lastrowid
        cursor = connection.execute("""
            INSERT INTO vehicles (user_id, plate_number, vehicle_type)
            VALUES (?, 'TEST-200', 'car')
        """, (self.other_driver["id"],))
        self.other_vehicle_id = cursor.lastrowid
        connection.commit()
        connection.close()

    def tearDown(self):
        self.temp_dir.cleanup()

    def create(self, slot_id=None, start=START, end=END):
        return create_reservation(
            self.driver, self.driver_id, self.vehicle_id,
            slot_id or self.slot_ids[0], start, end, self.database_path,
        )

    def slot_status(self, slot_id):
        connection = get_connection(self.database_path)
        try:
            return connection.execute(
                "SELECT status FROM parking_slots WHERE id = ?", (slot_id,)
            ).fetchone()[0]
        finally:
            connection.close()

    def assert_database_consistent(self):
        connection = get_connection(self.database_path)
        try:
            slots = connection.execute("SELECT id, status FROM parking_slots").fetchall()
            for slot_id, slot_status in slots:
                live_statuses = [row[0] for row in connection.execute("""
                    SELECT status FROM reservations
                    WHERE slot_id = ? AND status IN ('pending', 'confirmed', 'active')
                """, (slot_id,))]
                if "active" in live_statuses:
                    self.assertEqual(slot_status, "occupied")
                elif live_statuses:
                    self.assertEqual(slot_status, "reserved")
        finally:
            connection.close()

    def insert_pending(self, slot_id):
        connection = get_connection(self.database_path)
        try:
            cursor = connection.execute("""
                INSERT INTO reservations (
                    driver_id, vehicle_id, slot_id, start_time, end_time, status
                ) VALUES (?, ?, ?, ?, ?, 'pending')
            """, (self.driver_id, self.vehicle_id, slot_id, START, END))
            connection.commit()
            return cursor.lastrowid
        finally:
            connection.close()

    def test_valid_reservation_creation_reserves_slot(self):
        reservation = self.create()
        self.assertEqual(reservation["status"], "confirmed")
        self.assertEqual(reservation["charged_hours"], 2)
        self.assertEqual(self.slot_status(self.slot_ids[0]), "reserved")
        self.assert_database_consistent()

    def test_booking_an_unavailable_slot_is_rejected(self):
        update_slot_status(self.owner, self.slot_ids[0], "maintenance", self.database_path)
        with self.assertRaises(BookingConflictError):
            self.create()
        self.assert_database_consistent()

    def test_double_booking_is_prevented(self):
        self.create()
        with self.assertRaises(BookingConflictError):
            self.create()
        self.assert_database_consistent()

    def test_overlapping_reservation_is_prevented(self):
        self.create(start=START, end=END)
        with self.assertRaisesRegex(BookingConflictError, "overlaps"):
            self.create(start="2027-01-10 11:00:00", end="2027-01-10 13:00:00")
        self.assert_database_consistent()

    def test_valid_pending_confirmation(self):
        reservation_id = self.insert_pending(self.slot_ids[0])
        self.assertEqual(self.slot_status(self.slot_ids[0]), "reserved")
        self.assertEqual(
            transition_reservation(self.admin, reservation_id, "confirmed", self.database_path),
            "confirmed",
        )
        self.assert_database_consistent()

    def test_valid_activation_marks_slot_occupied(self):
        reservation = self.create()
        transition_reservation(self.admin, reservation["id"], "active", self.database_path)
        self.assertEqual(self.slot_status(self.slot_ids[0]), "occupied")
        self.assert_database_consistent()

    def test_cancellation_releases_slot_and_cannot_repeat(self):
        reservation = self.create()
        transition_reservation(self.admin, reservation["id"], "cancelled", self.database_path)
        self.assertEqual(self.slot_status(self.slot_ids[0]), "available")
        with self.assertRaises(InvalidStatusTransitionError):
            transition_reservation(self.admin, reservation["id"], "cancelled", self.database_path)
        self.assert_database_consistent()

    def test_completion_releases_slot_and_cannot_repeat(self):
        reservation = self.create()
        transition_reservation(self.admin, reservation["id"], "active", self.database_path)
        transition_reservation(self.admin, reservation["id"], "completed", self.database_path)
        self.assertEqual(self.slot_status(self.slot_ids[0]), "available")
        with self.assertRaises(InvalidStatusTransitionError):
            transition_reservation(self.admin, reservation["id"], "completed", self.database_path)
        self.assert_database_consistent()

    def test_invalid_transitions_and_raw_direct_change_are_rejected(self):
        reservation = self.create()
        with self.assertRaises(InvalidStatusTransitionError):
            transition_reservation(self.admin, reservation["id"], "completed", self.database_path)
        connection = get_connection(self.database_path)
        try:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "Invalid reservation"):
                connection.execute(
                    "UPDATE reservations SET status = 'completed' WHERE id = ?",
                    (reservation["id"],),
                )
        finally:
            connection.rollback()
            connection.close()
        self.assert_database_consistent()

    def test_manual_slot_update_conflicting_with_live_reservation_is_rejected(self):
        self.create()
        with self.assertRaises(BookingConflictError):
            update_slot_status(self.owner, self.slot_ids[0], "maintenance", self.database_path)
        self.assertEqual(self.slot_status(self.slot_ids[0]), "reserved")
        self.assert_database_consistent()

    def test_concurrent_booking_attempts_produce_one_reservation(self):
        barrier = threading.Barrier(2)

        def attempt():
            barrier.wait()
            try:
                return self.create(), None
            except Exception as error:  # Expected for one contender.
                return None, error

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: attempt(), range(2)))
        successes = [result for result, error in results if result]
        failures = [error for result, error in results if error]
        self.assertEqual(len(successes), 1)
        self.assertEqual(len(failures), 1)
        self.assertIsInstance(failures[0], BookingConflictError)
        self.assert_database_consistent()

    def test_driver_authorization_is_enforced(self):
        with self.assertRaises(ReservationAuthorizationError):
            create_reservation(
                self.driver, self.other_driver["id"], self.other_vehicle_id,
                self.slot_ids[0], START, END, self.database_path,
            )
        with self.assertRaises(ReservationAuthorizationError):
            update_slot_status(self.driver, self.slot_ids[0], "maintenance", self.database_path)
        self.assert_database_consistent()

    def test_owner_authorization_is_enforced(self):
        self.assertEqual(
            update_slot_status(self.owner, self.slot_ids[0], "maintenance", self.database_path),
            "maintenance",
        )
        with self.assertRaises(ReservationAuthorizationError):
            update_slot_status(self.other_owner, self.slot_ids[1], "maintenance", self.database_path)
        with self.assertRaises(ReservationAuthorizationError):
            transition_reservation(self.owner, 999, "confirmed", self.database_path)
        self.assert_database_consistent()

    def test_super_admin_authorization_is_enforced(self):
        reservation = self.create()
        self.assertEqual(
            transition_reservation(self.admin, reservation["id"], "active", self.database_path),
            "active",
        )
        self.assert_database_consistent()

    def test_database_trigger_rejects_manual_conflict(self):
        self.create()
        connection = get_connection(self.database_path)
        try:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "conflicts with a live"):
                connection.execute(
                    "UPDATE parking_slots SET status = 'available' WHERE id = ?",
                    (self.slot_ids[0],),
                )
        finally:
            connection.rollback()
            connection.close()
        self.assert_database_consistent()


if __name__ == "__main__":
    unittest.main()
