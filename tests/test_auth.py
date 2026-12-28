"""Non-destructive authentication tests using a temporary SQLite database."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from database.db import get_connection, initialize_db, migrate_auth_schema
from modules.auth import (
    authenticate_user,
    can_manage_location,
    current_user,
    hash_password,
    has_role,
    login_session,
    logout_session,
    provision_super_admin,
    register_user,
    require_roles,
    verify_password,
)


class AuthenticationTests(unittest.TestCase):

    def setUp(self):

        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "parkwise_test.db"
        initialize_db(self.database_path)

        self.driver_id = register_user(
            "Test Driver",
            "driver@example.test",
            "DriverPass123!",
            "driver",
            self.database_path,
        )
        self.owner_id = register_user(
            "Test Owner",
            "owner@example.test",
            "OwnerPass123!",
            "owner",
            self.database_path,
        )
        self.other_owner_id = register_user(
            "Other Owner",
            "other-owner@example.test",
            "OtherPass123!",
            "owner",
            self.database_path,
        )
        self.admin_id = provision_super_admin(
            "Test Admin",
            "admin@example.test",
            "AdminPass123!",
            self.database_path,
        )

        connection = get_connection(self.database_path)
        connection.execute("""
            INSERT INTO parking_locations (
                owner_id, name, address, total_slots, hourly_rate
            )
            VALUES (?, 'Owner One Location', 'Test Address', 0, 0)
        """, (self.owner_id,))
        self.location_id = connection.execute(
            "SELECT id FROM parking_locations"
        ).fetchone()[0]
        connection.commit()
        connection.close()

    def tearDown(self):

        self.temp_dir.cleanup()

    def test_password_hashing_uses_unique_salts_and_verifies(self):

        first = hash_password("SafePassword123!")
        second = hash_password("SafePassword123!")

        self.assertNotEqual(first, second)
        self.assertTrue(verify_password("SafePassword123!", first))
        self.assertFalse(verify_password("WrongPassword123!", first))
        self.assertFalse(verify_password("demo_hash", "demo_hash"))

    def test_valid_and_invalid_login(self):

        user, error = authenticate_user(
            "driver@example.test", "DriverPass123!", self.database_path
        )
        self.assertIsNone(error)
        self.assertEqual(user["role"], "driver")

        user, error = authenticate_user(
            "driver@example.test", "wrong-password", self.database_path
        )
        self.assertIsNone(user)
        self.assertEqual(error, "Invalid email or password.")

    def test_signup_and_duplicate_email_prevention(self):

        user_id = register_user(
            "New Driver",
            "new@example.test",
            "NewDriver123!",
            "driver",
            self.database_path,
        )
        self.assertIsInstance(user_id, int)

        with self.assertRaisesRegex(ValueError, "already exists"):
            register_user(
                "Duplicate",
                "NEW@example.test",
                "AnotherPass123!",
                "driver",
                self.database_path,
            )

        with self.assertRaisesRegex(ValueError, "cannot create Super Admin"):
            register_user(
                "Public Admin",
                "public-admin@example.test",
                "AdminPass123!",
                "admin",
                self.database_path,
            )

    def test_session_persistence_and_logout(self):

        state = {}
        user, error = authenticate_user(
            "driver@example.test", "DriverPass123!", self.database_path
        )
        self.assertIsNone(error)

        login_session(user, state)
        self.assertEqual(current_user(state)["id"], self.driver_id)
        self.assertEqual(current_user(state)["role"], "driver")

        logout_session(state)
        self.assertIsNone(current_user(state))

    def test_role_and_owner_authorization(self):

        driver = {"id": self.driver_id, "role": "driver"}
        owner = {"id": self.owner_id, "role": "owner"}
        other_owner = {"id": self.other_owner_id, "role": "owner"}
        admin = {"id": self.admin_id, "role": "admin"}

        self.assertFalse(has_role(driver, "owner", "admin"))
        self.assertTrue(has_role(admin, "admin"))
        self.assertFalse(can_manage_location(driver, self.location_id, self.database_path))
        self.assertTrue(can_manage_location(owner, self.location_id, self.database_path))
        self.assertFalse(
            can_manage_location(other_owner, self.location_id, self.database_path)
        )
        self.assertTrue(can_manage_location(admin, self.location_id, self.database_path))

    def test_unauthorized_access_is_rejected(self):

        driver = {"id": self.driver_id, "role": "driver"}

        with patch("modules.auth.st.error") as error:
            self.assertFalse(require_roles(driver, "owner", "admin"))
            error.assert_called_once()

    def test_legacy_demo_password_is_backed_up_and_disabled(self):

        legacy_path = Path(self.temp_dir.name) / "legacy.db"
        connection = get_connection(legacy_path)
        connection.execute("""
            CREATE TABLE users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                full_name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL,
                account_status TEXT DEFAULT 'active',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        connection.execute("""
            INSERT INTO users (full_name, email, password_hash, role)
            VALUES ('Legacy Demo', 'legacy@example.test', 'demo_hash', 'driver')
        """)
        connection.commit()
        connection.close()

        backup_path = migrate_auth_schema(legacy_path)
        self.assertTrue(backup_path.exists())

        connection = get_connection(legacy_path)
        password_hash, must_reset = connection.execute("""
            SELECT password_hash, must_reset_password
            FROM users WHERE email = 'legacy@example.test'
        """).fetchone()
        connection.close()

        self.assertTrue(password_hash.startswith("legacy_reset_required$"))
        self.assertEqual(must_reset, 1)

        user, error = authenticate_user(
            "legacy@example.test", "demo_hash", legacy_path
        )
        self.assertIsNone(user)
        self.assertIn("requires an administrator password reset", error)


if __name__ == "__main__":
    unittest.main()
