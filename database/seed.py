import sqlite3
from getpass import getpass

from database.db import get_connection
from modules.auth import hash_password


def insert_sample_data(demo_password, database_path=None):
    """Populate initial demo data in a single transaction respecting Phase 2 triggers.

    A direct transactional sequence is used instead of reservation_service.create_reservation()
    because sample Reservation #2 must retain its 'pending' status (the service only creates
    'confirmed' bookings) and the entire seed must remain atomic.
    """

    if not demo_password or len(demo_password) < 8:
        raise ValueError(
            "Provide a demo password with at least 8 characters."
        )

    connection = get_connection(database_path)
    cursor = connection.cursor()

    try:

        cursor.execute("BEGIN IMMEDIATE")

        # Avoid inserting duplicate sample data
        cursor.execute("SELECT COUNT(*) FROM users")

        if cursor.fetchone()[0] > 0:
            connection.rollback()
            print("Sample data already exists.")
            return

        # --------------------------------
        # 1. USERS
        # --------------------------------

        users = [
            (
                "Admin User", "admin@parkwise.com",
                hash_password(demo_password), "admin", "active"
            ),
            (
                "Parking Owner", "owner@parkwise.com",
                hash_password(demo_password), "owner", "active"
            ),
            (
                "Abdullah Driver", "driver@parkwise.com",
                hash_password(demo_password), "driver", "active"
            ),
            (
                "Ali Driver", "ali@parkwise.com",
                hash_password(demo_password), "driver", "active"
            )
        ]

        cursor.executemany("""
            INSERT INTO users
            (full_name, email, password_hash, role, account_status)
            VALUES (?, ?, ?, ?, ?)
        """, users)

        user_ids = {
            email: user_id
            for user_id, email in cursor.execute(
                "SELECT id, email FROM users"
            ).fetchall()
        }

        owner_id = user_ids["owner@parkwise.com"]
        driver_id = user_ids["driver@parkwise.com"]
        ali_id = user_ids["ali@parkwise.com"]

        # --------------------------------
        # 2. PARKING LOCATIONS
        # --------------------------------

        locations = [
            (owner_id, "ParkWise Demo - Gulberg", "Main Boulevard, Gulberg", "Lahore", 31.5100, 74.3500, 10, 100),
            (owner_id, "ParkWise Demo - DHA", "Commercial Area, DHA", "Lahore", 31.4700, 74.3900, 8, 120),
            (owner_id, "ParkWise Demo - Johar Town", "College Road, Johar Town", "Lahore", 31.4700, 74.2700, 12, 80)
        ]

        cursor.executemany("""
            INSERT INTO parking_locations
            (owner_id, name, address, city, latitude, longitude,
             total_slots, hourly_rate)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, locations)

        location_ids = {
            name: loc_id
            for loc_id, name in cursor.execute(
                "SELECT id, name FROM parking_locations"
            ).fetchall()
        }

        gulberg_id = location_ids["ParkWise Demo - Gulberg"]
        dha_id = location_ids["ParkWise Demo - DHA"]
        johar_id = location_ids["ParkWise Demo - Johar Town"]

        # --------------------------------
        # 3. PARKING SLOTS
        # --------------------------------
        # Slots targeted by sample reservations (Gulberg S-03 and S-04) must start
        # as 'available' so Phase 2's reservation_validate_insert trigger passes
        # and reservation_sync_slot_after_insert derives their 'reserved' status.

        slots = []

        location_statuses = {
            gulberg_id: [
                "occupied", "occupied", "available", "available",
                "available", "available", "available", "available",
                "occupied", "available"
            ],

            dha_id: [
                "occupied", "occupied", "reserved", "available",
                "available", "available", "occupied", "available"
            ],

            johar_id: [
                "occupied", "occupied", "occupied", "occupied",
                "reserved", "available", "available", "available",
                "available", "available", "available", "available"
            ]
        }

        for location_id, statuses in location_statuses.items():

            for number, status in enumerate(statuses, start=1):

                slots.append((
                    location_id,
                    f"S-{number:02}",
                    "car",
                    status
                ))

        cursor.executemany("""
            INSERT INTO parking_slots
            (location_id, slot_number, vehicle_type, status)
            VALUES (?, ?, ?, ?)
        """, slots)

        slot_ids = {
            (loc_id, slot_number): slot_id
            for slot_id, loc_id, slot_number in cursor.execute(
                "SELECT id, location_id, slot_number FROM parking_slots"
            ).fetchall()
        }

        # --------------------------------
        # 4. VEHICLES
        # --------------------------------

        vehicles = [
            (driver_id, "LEA-2026", "car", "Toyota Corolla"),
            (ali_id, "LEB-2026", "car", "Honda Civic")
        ]

        cursor.executemany("""
            INSERT INTO vehicles
            (user_id, plate_number, vehicle_type, model)
            VALUES (?, ?, ?, ?)
        """, vehicles)

        vehicle_ids = {
            plate: vid
            for vid, plate in cursor.execute(
                "SELECT id, plate_number FROM vehicles"
            ).fetchall()
        }

        # --------------------------------
        # 5. RESERVATIONS
        # --------------------------------

        reservations = [
            (driver_id, vehicle_ids["LEA-2026"], slot_ids[(gulberg_id, "S-04")],
             "2026-12-09 10:00:00", "2026-12-09 12:00:00", 200, "confirmed"),

            (ali_id, vehicle_ids["LEB-2026"], slot_ids[(gulberg_id, "S-03")],
             "2026-12-09 14:00:00", "2026-12-09 16:00:00", 240, "pending")
        ]

        cursor.executemany("""
            INSERT INTO reservations
            (driver_id, vehicle_id, slot_id, start_time,
             end_time, total_amount, status)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, reservations)

        # --------------------------------
        # 6. PARKING HISTORY
        # --------------------------------
        # Exclude slots that already received an entry from reservation_sync_slot_after_insert.

        history = cursor.execute("""
            SELECT ps.id, ps.status
            FROM parking_slots ps
            WHERE NOT EXISTS (
                SELECT 1
                FROM parking_history ph
                WHERE ph.slot_id = ps.id
            )
        """).fetchall()

        if history:
            cursor.executemany("""
                INSERT INTO parking_history
                (slot_id, occupancy_status)
                VALUES (?, ?)
            """, history)

        connection.commit()

        print("Sample parking data inserted successfully!")

    except Exception:

        connection.rollback()
        raise

    finally:

        connection.close()


if __name__ == "__main__":
    insert_sample_data(
        getpass("Demo account password (minimum 8 characters): ")
    )
