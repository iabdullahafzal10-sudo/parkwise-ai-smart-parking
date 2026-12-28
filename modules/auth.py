"""Local authentication and authorization helpers for ParkWise."""

import base64
import hashlib
import hmac
import re
import secrets

import streamlit as st

from database.db import get_connection


PBKDF2_ALGORITHM = "sha256"
PBKDF2_ITERATIONS = 600_000
PASSWORD_SCHEME = "pbkdf2_sha256"
PUBLIC_ROLES = {"driver", "owner"}
ALL_ROLES = {"driver", "owner", "admin"}
EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


def _encode(value):

    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _decode(value):

    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def hash_password(password):

    if not isinstance(password, str) or len(password) < 8:
        raise ValueError("Password must contain at least 8 characters.")

    salt = secrets.token_bytes(16)
    derived_key = hashlib.pbkdf2_hmac(
        PBKDF2_ALGORITHM,
        password.encode("utf-8"),
        salt,
        PBKDF2_ITERATIONS,
    )

    return "$".join((
        PASSWORD_SCHEME,
        str(PBKDF2_ITERATIONS),
        _encode(salt),
        _encode(derived_key),
    ))


def is_secure_password_hash(password_hash):

    return isinstance(password_hash, str) and password_hash.startswith(
        f"{PASSWORD_SCHEME}$"
    )


def verify_password(password, password_hash):

    if not isinstance(password, str) or not is_secure_password_hash(password_hash):
        return False

    try:
        scheme, iterations, salt_text, expected_text = password_hash.split("$")

        if scheme != PASSWORD_SCHEME:
            return False

        salt = _decode(salt_text)
        expected = _decode(expected_text)
        derived_key = hashlib.pbkdf2_hmac(
            PBKDF2_ALGORITHM,
            password.encode("utf-8"),
            salt,
            int(iterations),
        )
    except (TypeError, ValueError):
        return False

    return hmac.compare_digest(derived_key, expected)


def validate_signup(full_name, email, password, confirm_password, role):

    if not full_name or not full_name.strip():
        return "Full name is required."
    if not EMAIL_PATTERN.match((email or "").strip()):
        return "Enter a valid email address."
    if role not in PUBLIC_ROLES:
        return "Only Driver and Parking Owner accounts can be created publicly."
    if len(password or "") < 8:
        return "Password must contain at least 8 characters."
    if password != confirm_password:
        return "Passwords do not match."
    return None


def register_user(full_name, email, password, role, database_path=None):

    """Register a public Driver or Parking Owner account only."""

    if role not in PUBLIC_ROLES:
        raise ValueError("Public registration cannot create Super Admin accounts.")

    email = email.strip().lower()
    password_hash = hash_password(password)
    connection = get_connection(database_path)

    try:
        existing = connection.execute(
            "SELECT id FROM users WHERE lower(email) = lower(?)", (email,)
        ).fetchone()

        if existing:
            raise ValueError("An account with this email already exists.")

        cursor = connection.execute("""
            INSERT INTO users (
                full_name, email, password_hash, role,
                account_status, must_reset_password
            )
            VALUES (?, ?, ?, ?, 'active', 0)
        """, (full_name.strip(), email, password_hash, role))
        connection.commit()

        return cursor.lastrowid
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def provision_super_admin(full_name, email, password, database_path=None):

    """Provision a Super Admin for controlled local administration only."""

    email = email.strip().lower()
    password_hash = hash_password(password)
    connection = get_connection(database_path)

    try:
        existing = connection.execute(
            "SELECT id FROM users WHERE lower(email) = lower(?)", (email,)
        ).fetchone()

        if existing:
            connection.execute("""
                UPDATE users
                SET full_name = ?, password_hash = ?, role = 'admin',
                    account_status = 'active', must_reset_password = 0
                WHERE id = ?
            """, (full_name.strip(), password_hash, existing[0]))
            user_id = existing[0]
        else:
            cursor = connection.execute("""
                INSERT INTO users (
                    full_name, email, password_hash, role,
                    account_status, must_reset_password
                )
                VALUES (?, ?, ?, 'admin', 'active', 0)
            """, (full_name.strip(), email, password_hash))
            user_id = cursor.lastrowid

        connection.commit()
        return user_id
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def authenticate_user(email, password, database_path=None):

    connection = get_connection(database_path)

    try:
        user = connection.execute("""
            SELECT id, full_name, email, password_hash, role,
                   account_status, must_reset_password
            FROM users
            WHERE lower(email) = lower(?)
        """, ((email or "").strip(),)).fetchone()
    finally:
        connection.close()

    if not user:
        return None, "Invalid email or password."

    user_data = dict(zip((
        "id",
        "full_name",
        "email",
        "password_hash",
        "role",
        "account_status",
        "must_reset_password",
    ), user))

    if user_data["account_status"] != "active":
        return None, "This account is not active."
    if user_data["must_reset_password"] or not is_secure_password_hash(
        user_data["password_hash"]
    ):
        return None, (
            "This legacy account requires an administrator password reset "
            "before it can be used."
        )
    if not verify_password(password, user_data["password_hash"]):
        return None, "Invalid email or password."

    return {
        key: user_data[key]
        for key in ("id", "full_name", "email", "role")
    }, None


def login_session(user, state=None):

    target = st.session_state if state is None else state
    target["auth_user"] = dict(user)


def logout_session(state=None):

    target = st.session_state if state is None else state
    target.pop("auth_user", None)


def current_user(state=None):

    target = st.session_state if state is None else state
    return target.get("auth_user")


def has_role(user, *roles):

    return bool(user and user.get("role") in roles)


def require_roles(user, *roles):

    if has_role(user, *roles):
        return True

    st.error("You are not authorized to access this operation.")
    return False


def can_manage_location(user, location_id, database_path=None):

    if has_role(user, "admin"):
        return True
    if not has_role(user, "owner"):
        return False

    connection = get_connection(database_path)

    try:
        row = connection.execute("""
            SELECT 1
            FROM parking_locations
            WHERE id = ? AND owner_id = ?
        """, (location_id, user["id"])).fetchone()
        return row is not None
    finally:
        connection.close()


def show_authentication_page():

    st.title("ParkWise Access")
    st.caption("Sign in to access the smart parking platform.")

    login_tab, signup_tab = st.tabs(["Log in", "Create account"])

    with login_tab:
        with st.form("login_form"):
            email = st.text_input("Email", key="login_email")
            password = st.text_input("Password", type="password", key="login_password")
            submitted = st.form_submit_button("Log in", width="stretch")

        if submitted:
            user, error = authenticate_user(email, password)
            if error:
                st.error(error)
            else:
                login_session(user)
                st.rerun()

    with signup_tab:
        with st.form("signup_form"):
            full_name = st.text_input("Full name", key="signup_name")
            email = st.text_input("Email", key="signup_email")
            role_label = st.selectbox(
                "Account type",
                ["Driver", "Parking Owner"],
                key="signup_role",
            )
            password = st.text_input("Password", type="password", key="signup_password")
            confirm_password = st.text_input(
                "Confirm password", type="password", key="signup_password_confirm"
            )
            submitted = st.form_submit_button("Create account", width="stretch")

        if submitted:
            role = "driver" if role_label == "Driver" else "owner"
            error = validate_signup(full_name, email, password, confirm_password, role)

            if error:
                st.error(error)
            else:
                try:
                    register_user(full_name, email, password, role)
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    st.success("Account created. You can now log in.")
