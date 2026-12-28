
import sqlite3
import shutil
import secrets
from datetime import datetime
from pathlib import Path


# -------------------------------------
# DATABASE CONFIGURATION
# -------------------------------------

BASE_DIR = Path(__file__).resolve().parent.parent

DATABASE_PATH = BASE_DIR / "database" / "parkwise.db"


# -------------------------------------
# DATABASE CONNECTION
# -------------------------------------

def get_connection(database_path=None):

    path = Path(database_path or DATABASE_PATH)

    # A non-zero timeout and a busy timeout let a competing reservation wait
    # for the writer holding the booking lock instead of failing immediately.
    connection = sqlite3.connect(path, timeout=10)

    # Enable foreign key relationships
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 10000")

    return connection


# -------------------------------------
# DATABASE INITIALIZATION
# -------------------------------------

def _backup_database(database_path):

    """Create a timestamped, non-overwriting copy before an auth migration."""

    database_path = Path(database_path)
    backup_dir = database_path.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = backup_dir / (
        f"{database_path.stem}_pre_auth_{timestamp}{database_path.suffix}"
    )

    shutil.copy2(database_path, backup_path)

    return backup_path


def _backup_database_for_phase(database_path, phase):

    """Create a timestamped backup before an integrity schema migration."""

    database_path = Path(database_path)
    backup_dir = database_path.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = backup_dir / (
        f"{database_path.stem}_pre_{phase}_{timestamp}{database_path.suffix}"
    )
    shutil.copy2(database_path, backup_path)
    return backup_path


def migrate_reservation_integrity_schema(database_path=None):

    """Install Phase 2 reservation invariants without altering reservations.

    SQLite cannot express time-range exclusion constraints declaratively, so
    triggers protect direct SQL callers while the service layer performs the
    same validation inside a BEGIN IMMEDIATE transaction.  Existing data is
    not reclassified.  The one known slot mismatch is corrected only when it
    exactly matches the documented PW-003 record and is audit logged.
    """

    path = Path(database_path or DATABASE_PATH)
    if not path.exists():
        return None

    connection = get_connection(path)
    try:
        installed = connection.execute("""
            SELECT 1 FROM sqlite_master
            WHERE type = 'table' AND name = 'reservation_integrity_audit'
        """).fetchone()
    finally:
        connection.close()

    if installed:
        return None

    backup_path = _backup_database_for_phase(path, "reservation_integrity")
    connection = get_connection(path)

    try:
        cursor = connection.cursor()
        cursor.execute("BEGIN IMMEDIATE")
        cursor.execute("""
            CREATE TABLE reservation_status_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                reservation_id INTEGER NOT NULL,
                previous_status TEXT,
                new_status TEXT NOT NULL,
                changed_by INTEGER,
                change_reason TEXT,
                changed_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(reservation_id) REFERENCES reservations(id),
                FOREIGN KEY(changed_by) REFERENCES users(id)
            )
        """)
        cursor.execute("""
            CREATE TABLE reservation_integrity_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                reservation_id INTEGER,
                slot_id INTEGER,
                action TEXT NOT NULL,
                previous_value TEXT,
                new_value TEXT,
                details TEXT NOT NULL,
                performed_by INTEGER,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(reservation_id) REFERENCES reservations(id),
                FOREIGN KEY(slot_id) REFERENCES parking_slots(id),
                FOREIGN KEY(performed_by) REFERENCES users(id)
            )
        """)
        cursor.execute("""
            CREATE INDEX idx_reservations_slot_status_time
            ON reservations(slot_id, status, start_time, end_time)
        """)
        cursor.execute("""
            CREATE INDEX idx_reservation_history_reservation
            ON reservation_status_history(reservation_id)
        """)

        # New bookings must begin in a pre-arrival state, use the driver's
        # own vehicle, use an active location and an available slot, and not
        # overlap any slot hold that has not been released.
        cursor.execute("""
            CREATE TRIGGER reservation_validate_insert
            BEFORE INSERT ON reservations
            BEGIN
                SELECT CASE WHEN NEW.status NOT IN ('pending', 'confirmed')
                    THEN RAISE(ABORT, 'Reservations must start pending or confirmed') END;
                SELECT CASE WHEN NOT EXISTS (
                    SELECT 1 FROM vehicles
                    WHERE id = NEW.vehicle_id AND user_id = NEW.driver_id
                ) THEN RAISE(ABORT, 'Reservation vehicle does not belong to driver') END;
                SELECT CASE WHEN EXISTS (
                    SELECT 1 FROM reservations r
                    WHERE r.slot_id = NEW.slot_id
                    AND r.status IN ('pending', 'confirmed', 'active')
                    AND NEW.start_time < r.end_time
                    AND NEW.end_time > r.start_time
                ) THEN RAISE(ABORT, 'Reservation overlaps an existing slot hold') END;
                SELECT CASE WHEN NOT EXISTS (
                    SELECT 1 FROM parking_slots ps
                    JOIN parking_locations pl ON pl.id = ps.location_id
                    WHERE ps.id = NEW.slot_id
                    AND ps.status = 'available'
                    AND pl.status = 'active'
                ) THEN RAISE(ABORT, 'Parking slot is not available at an active location') END;
            END
        """)
        cursor.execute("""
            CREATE TRIGGER reservation_validate_transition
            BEFORE UPDATE OF status ON reservations
            BEGIN
                SELECT CASE WHEN OLD.status = NEW.status
                    THEN RAISE(ABORT, 'Reservation status is already set') END;
                SELECT CASE WHEN NOT (
                    (OLD.status = 'pending' AND NEW.status IN ('confirmed', 'cancelled')) OR
                    (OLD.status = 'confirmed' AND NEW.status IN ('active', 'cancelled')) OR
                    (OLD.status = 'active' AND NEW.status IN ('completed', 'cancelled'))
                ) THEN RAISE(ABORT, 'Invalid reservation status transition') END;
            END
        """)

        # Slot status is derived from its live reservation.  This is also a
        # guard against direct manual SQL making an allocated slot available,
        # in maintenance, or otherwise inconsistent.
        cursor.execute("""
            CREATE TRIGGER parking_slot_reject_conflicting_manual_status
            BEFORE UPDATE OF status ON parking_slots
            WHEN NEW.status <> OLD.status
             AND EXISTS (
                SELECT 1 FROM reservations r
                WHERE r.slot_id = NEW.id
                AND r.status IN ('pending', 'confirmed', 'active')
             )
             AND NEW.status <> CASE
                WHEN EXISTS (
                    SELECT 1 FROM reservations r
                    WHERE r.slot_id = NEW.id AND r.status = 'active'
                ) THEN 'occupied'
                ELSE 'reserved'
             END
            BEGIN
                SELECT RAISE(ABORT, 'Slot status conflicts with a live reservation');
            END
        """)
        cursor.execute("""
            CREATE TRIGGER reservation_sync_slot_after_insert
            AFTER INSERT ON reservations
            BEGIN
                UPDATE parking_slots
                SET status = CASE
                    WHEN NEW.status = 'active' THEN 'occupied'
                    ELSE 'reserved'
                END
                WHERE id = NEW.slot_id;
                INSERT INTO parking_history (slot_id, occupancy_status)
                VALUES (NEW.slot_id, CASE
                    WHEN NEW.status = 'active' THEN 'occupied'
                    ELSE 'reserved'
                END);
            END
        """)
        cursor.execute("""
            CREATE TRIGGER reservation_sync_slot_after_transition
            AFTER UPDATE OF status ON reservations
            BEGIN
                UPDATE parking_slots
                SET status = CASE
                    WHEN EXISTS (
                        SELECT 1 FROM reservations r
                        WHERE r.slot_id = NEW.slot_id AND r.status = 'active'
                    ) THEN 'occupied'
                    WHEN EXISTS (
                        SELECT 1 FROM reservations r
                        WHERE r.slot_id = NEW.slot_id
                        AND r.status IN ('pending', 'confirmed')
                    ) THEN 'reserved'
                    ELSE 'available'
                END
                WHERE id = NEW.slot_id;
                INSERT INTO parking_history (slot_id, occupancy_status)
                SELECT NEW.slot_id, status
                FROM parking_slots WHERE id = NEW.slot_id;
            END
        """)

        # Correct only the specifically audited mismatch.  Reservation #2 is
        # retained as pending; its pending hold requires slot #3 to be reserved.
        mismatch = cursor.execute("""
            SELECT r.id, r.slot_id, ps.status
            FROM reservations r
            JOIN parking_slots ps ON ps.id = r.slot_id
            WHERE r.id = 2 AND r.status = 'pending' AND r.slot_id = 3
              AND ps.status = 'occupied'
              AND NOT EXISTS (
                  SELECT 1 FROM reservations other
                  WHERE other.slot_id = r.slot_id
                    AND other.id <> r.id
                    AND other.status IN ('pending', 'confirmed', 'active')
              )
        """).fetchone()
        if mismatch:
            cursor.execute(
                "UPDATE parking_slots SET status = 'reserved' WHERE id = ?",
                (mismatch[1],),
            )
            cursor.execute("""
                INSERT INTO parking_history (slot_id, occupancy_status)
                VALUES (?, 'reserved')
            """, (mismatch[1],))
            cursor.execute("""
                INSERT INTO reservation_integrity_audit (
                    reservation_id, slot_id, action, previous_value,
                    new_value, details
                ) VALUES (?, ?, 'PW-003 consistency correction', ?, 'reserved', ?)
            """, (
                mismatch[0], mismatch[1], mismatch[2],
                'Reservation #2 remains pending; pending reservations hold their slot.',
            ))

        connection.commit()
        return backup_path
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def migrate_auth_schema(database_path=None):

    """Safely add authentication migration fields to an existing database.

    Legacy hashes are never accepted as passwords. They are marked for reset.
    A backup is made immediately before the only ALTER TABLE operation.
    """

    path = Path(database_path or DATABASE_PATH)

    if not path.exists():
        return None

    connection = get_connection(path)

    try:
        columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(users)")
        }
    finally:
        connection.close()

    backup_path = None

    if "must_reset_password" not in columns:
        backup_path = _backup_database(path)
        connection = get_connection(path)

        try:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("""
                ALTER TABLE users
                ADD COLUMN must_reset_password INTEGER NOT NULL DEFAULT 0
                CHECK(must_reset_password IN (0, 1))
            """)
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    # This also covers legacy demo records added by an older seed script after
    # the schema already existed. The old value is replaced by an opaque reset
    # marker so a plaintext placeholder is never retained as a password value.
    # The account is visibly flagged and cannot authenticate until an admin
    # provisions a fresh PBKDF2 password.
    connection = get_connection(path)

    try:
        legacy_users = connection.execute("""
            SELECT id
            FROM users
            WHERE password_hash NOT LIKE 'pbkdf2_sha256$%'
            AND password_hash NOT LIKE 'legacy_reset_required$%'
        """).fetchall()

        for (user_id,) in legacy_users:
            reset_marker = (
                "legacy_reset_required$"
                + secrets.token_urlsafe(32)
            )
            connection.execute("""
                UPDATE users
                SET password_hash = ?, must_reset_password = 1
                WHERE id = ?
            """, (reset_marker, user_id))

        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()

    return backup_path


def initialize_db(database_path=None):

    path = Path(database_path or DATABASE_PATH)

    path.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    connection = get_connection(path)

    try:

        cursor = connection.cursor()

        # ---------------------------------
        # 1. USERS TABLE
        # ---------------------------------

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS users (

                id INTEGER PRIMARY KEY AUTOINCREMENT,

                full_name TEXT NOT NULL,

                email TEXT NOT NULL UNIQUE,

                password_hash TEXT NOT NULL,

                role TEXT NOT NULL
                    CHECK(role IN (
                        'driver',
                        'owner',
                        'admin'
                    )),

                account_status TEXT DEFAULT 'active'
                    CHECK(account_status IN (
                        'active',
                        'pending',
                        'blocked'
                    )),

                must_reset_password INTEGER NOT NULL DEFAULT 0
                    CHECK(must_reset_password IN (0, 1)),

                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # ---------------------------------
        # 2. PARKING LOCATIONS TABLE
        # ---------------------------------

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS parking_locations (

                id INTEGER PRIMARY KEY AUTOINCREMENT,

                owner_id INTEGER NOT NULL,

                name TEXT NOT NULL,

                address TEXT NOT NULL,

                city TEXT DEFAULT 'Lahore',

                latitude REAL,

                longitude REAL,

                total_slots INTEGER DEFAULT 0
                    CHECK(total_slots >= 0),

                hourly_rate REAL NOT NULL DEFAULT 0
                    CHECK(hourly_rate >= 0),

                status TEXT DEFAULT 'active'
                    CHECK(status IN (
                        'active',
                        'inactive'
                    )),

                created_at TEXT DEFAULT CURRENT_TIMESTAMP,

                FOREIGN KEY(owner_id)
                    REFERENCES users(id)
            )
        """)

        # ---------------------------------
        # 3. PARKING SLOTS TABLE
        # ---------------------------------

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS parking_slots (

                id INTEGER PRIMARY KEY AUTOINCREMENT,

                location_id INTEGER NOT NULL,

                slot_number TEXT NOT NULL,

                vehicle_type TEXT DEFAULT 'car'
                    CHECK(vehicle_type IN (
                        'car',
                        'motorcycle',
                        'any'
                    )),

                status TEXT DEFAULT 'available'
                    CHECK(status IN (
                        'available',
                        'occupied',
                        'reserved',
                        'maintenance'
                    )),

                FOREIGN KEY(location_id)
                    REFERENCES parking_locations(id),

                UNIQUE(location_id, slot_number)
            )
        """)

        # ---------------------------------
        # 4. VEHICLES TABLE
        # ---------------------------------

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS vehicles (

                id INTEGER PRIMARY KEY AUTOINCREMENT,

                user_id INTEGER NOT NULL,

                plate_number TEXT NOT NULL UNIQUE,

                vehicle_type TEXT DEFAULT 'car'
                    CHECK(vehicle_type IN (
                        'car',
                        'motorcycle',
                        'other'
                    )),

                model TEXT,

                created_at TEXT DEFAULT CURRENT_TIMESTAMP,

                FOREIGN KEY(user_id)
                    REFERENCES users(id)
            )
        """)

        # ---------------------------------
        # 5. RESERVATIONS TABLE
        # ---------------------------------

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS reservations (

                id INTEGER PRIMARY KEY AUTOINCREMENT,

                driver_id INTEGER NOT NULL,

                vehicle_id INTEGER NOT NULL,

                slot_id INTEGER NOT NULL,

                start_time TEXT NOT NULL,

                end_time TEXT NOT NULL,

                total_amount REAL DEFAULT 0
                    CHECK(total_amount >= 0),

                status TEXT DEFAULT 'pending'
                    CHECK(status IN (
                        'pending',
                        'confirmed',
                        'active',
                        'completed',
                        'cancelled'
                    )),

                created_at TEXT DEFAULT CURRENT_TIMESTAMP,

                CHECK(end_time > start_time),

                FOREIGN KEY(driver_id)
                    REFERENCES users(id),

                FOREIGN KEY(vehicle_id)
                    REFERENCES vehicles(id),

                FOREIGN KEY(slot_id)
                    REFERENCES parking_slots(id)
            )
        """)

        # ---------------------------------
        # 6. PARKING HISTORY TABLE
        # ---------------------------------

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS parking_history (

                id INTEGER PRIMARY KEY AUTOINCREMENT,

                slot_id INTEGER NOT NULL,

                occupancy_status TEXT NOT NULL
                    CHECK(occupancy_status IN (
                        'available',
                        'occupied',
                        'reserved'
                    )),

                recorded_at TEXT DEFAULT CURRENT_TIMESTAMP,

                FOREIGN KEY(slot_id)
                    REFERENCES parking_slots(id)
            )
        """)

        # ---------------------------------
        # DATABASE INDEXES
        # ---------------------------------

        cursor.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_parking_slots_location
            ON parking_slots(location_id)
        """)

        cursor.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_reservations_driver
            ON reservations(driver_id)
        """)

        cursor.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_parking_history_slot
            ON parking_history(slot_id)
        """)

        connection.commit()

        print("ParkWise database initialized successfully!")

    finally:

        connection.close()

    # Existing installations require a migration because CREATE TABLE IF NOT
    # EXISTS cannot add the new column to their already-created users table.
    migrate_auth_schema(path)
    migrate_reservation_integrity_schema(path)


# -------------------------------------
# RUN DATABASE INITIALIZATION
# -------------------------------------

if __name__ == "__main__":

    initialize_db()
