"""Transactional reservation and slot-state operations for ParkWise Phase 2."""

import sqlite3
from datetime import datetime

from database.db import get_connection


LIVE_STATUSES = {"pending", "confirmed", "active"}
TERMINAL_STATUSES = {"completed", "cancelled"}
SLOT_STATUSES = {"available", "occupied", "reserved", "maintenance"}
VALID_TRANSITIONS = {
    "pending": {"confirmed", "cancelled"},
    "confirmed": {"active", "cancelled"},
    "active": {"completed", "cancelled"},
    "completed": set(),
    "cancelled": set(),
}


class ReservationError(Exception):
    """Base error for safe, user-displayable reservation failures."""


class ReservationAuthorizationError(ReservationError):
    pass


class ReservationValidationError(ReservationError):
    pass


class BookingConflictError(ReservationError):
    pass


class InvalidStatusTransitionError(ReservationError):
    pass


def _actor_id(actor):
    if not isinstance(actor, dict) or not actor.get("id") or not actor.get("role"):
        raise ReservationAuthorizationError("A signed-in user is required.")
    return actor["id"]


def _format_time(value):
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    return str(value)


def _record_audit(cursor, reservation_id, slot_id, action, previous, new, details, actor_id):
    cursor.execute("""
        INSERT INTO reservation_integrity_audit (
            reservation_id, slot_id, action, previous_value, new_value,
            details, performed_by
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (reservation_id, slot_id, action, previous, new, details, actor_id))


def create_reservation(actor, driver_id, vehicle_id, slot_id, start_time, end_time,
                       database_path=None):
    """Create a confirmed reservation and atomically reserve its slot.

    A BEGIN IMMEDIATE transaction serializes competing writers.  The slot and
    overlap checks are repeated while that lock is held; database triggers
    enforce the same invariants for callers outside this service.
    """

    actor_id = _actor_id(actor)
    if actor["role"] == "driver" and actor_id != driver_id:
        raise ReservationAuthorizationError(
            "Drivers can only create reservations for their own account."
        )
    if actor["role"] not in {"driver", "admin"}:
        raise ReservationAuthorizationError(
            "Only drivers and Super Admin can create reservations."
        )

    start_text = _format_time(start_time)
    end_text = _format_time(end_time)
    if end_text <= start_text:
        raise ReservationValidationError("End time must be later than start time.")

    connection = get_connection(database_path)
    try:
        cursor = connection.cursor()
        cursor.execute("BEGIN IMMEDIATE")

        vehicle = cursor.execute("""
            SELECT id FROM vehicles WHERE id = ? AND user_id = ?
        """, (vehicle_id, driver_id)).fetchone()
        if not vehicle:
            raise ReservationValidationError(
                "Selected vehicle does not belong to this driver."
            )

        slot = cursor.execute("""
            SELECT ps.status, pl.hourly_rate, pl.status
            FROM parking_slots ps
            JOIN parking_locations pl ON pl.id = ps.location_id
            WHERE ps.id = ?
        """, (slot_id,)).fetchone()
        if not slot:
            raise ReservationValidationError("Parking slot does not exist.")
        if slot[2] != "active":
            raise ReservationValidationError("Parking location is not active.")
        overlap = cursor.execute("""
            SELECT id FROM reservations
            WHERE slot_id = ?
              AND status IN ('pending', 'confirmed', 'active')
              AND ? < end_time AND ? > start_time
        """, (slot_id, start_text, end_text)).fetchone()
        if overlap:
            raise BookingConflictError("This booking overlaps an existing reservation.")
        if slot[0] != "available":
            raise BookingConflictError("This parking slot is not available.")

        try:
            duration_seconds = (
                datetime.fromisoformat(end_text) - datetime.fromisoformat(start_text)
            ).total_seconds()
        except ValueError as exc:
            raise ReservationValidationError("Reservation times must be ISO timestamps.") from exc
        if duration_seconds <= 0:
            raise ReservationValidationError("End time must be later than start time.")
        charged_hours = int(-(-duration_seconds // 3600))
        total_amount = charged_hours * float(slot[1])

        cursor.execute("""
            INSERT INTO reservations (
                driver_id, vehicle_id, slot_id, start_time, end_time,
                total_amount, status
            ) VALUES (?, ?, ?, ?, ?, ?, 'confirmed')
        """, (driver_id, vehicle_id, slot_id, start_text, end_text, total_amount))
        reservation_id = cursor.lastrowid
        cursor.execute("""
            INSERT INTO reservation_status_history (
                reservation_id, previous_status, new_status, changed_by,
                change_reason
            ) VALUES (?, NULL, 'confirmed', ?, 'Reservation created')
        """, (reservation_id, actor_id))
        _record_audit(
            cursor, reservation_id, slot_id, "reservation created", None,
            "confirmed", "Slot reserved atomically with reservation creation.", actor_id,
        )
        connection.commit()
        return {
            "id": reservation_id,
            "status": "confirmed",
            "total_amount": total_amount,
            "charged_hours": charged_hours,
        }
    except sqlite3.OperationalError as exc:
        connection.rollback()
        if "locked" in str(exc).lower():
            raise BookingConflictError("Another booking is being processed; try again.") from exc
        raise
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def transition_reservation(actor, reservation_id, new_status, database_path=None):
    """Apply an authorized lifecycle transition and synchronize its slot."""

    actor_id = _actor_id(actor)
    if actor["role"] != "admin":
        raise ReservationAuthorizationError(
            "Only Super Admin can update reservation statuses."
        )
    new_status = (new_status or "").lower()
    if new_status not in VALID_TRANSITIONS:
        raise ReservationValidationError("Unsupported reservation status.")

    connection = get_connection(database_path)
    try:
        cursor = connection.cursor()
        cursor.execute("BEGIN IMMEDIATE")
        reservation = cursor.execute("""
            SELECT slot_id, status FROM reservations WHERE id = ?
        """, (reservation_id,)).fetchone()
        if not reservation:
            raise ReservationValidationError("Reservation not found.")
        slot_id, previous_status = reservation
        if new_status not in VALID_TRANSITIONS[previous_status]:
            raise InvalidStatusTransitionError(
                f"Cannot change {previous_status} reservation to {new_status}."
            )

        cursor.execute(
            "UPDATE reservations SET status = ? WHERE id = ?",
            (new_status, reservation_id),
        )
        cursor.execute("""
            INSERT INTO reservation_status_history (
                reservation_id, previous_status, new_status, changed_by,
                change_reason
            ) VALUES (?, ?, ?, ?, 'Admin lifecycle transition')
        """, (reservation_id, previous_status, new_status, actor_id))
        _record_audit(
            cursor, reservation_id, slot_id, "reservation status transition",
            previous_status, new_status, "Authorized Super Admin transition.", actor_id,
        )
        connection.commit()
        return new_status
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def update_slot_status(actor, slot_id, new_status, database_path=None):
    """Allow an owner/admin to manually update only unallocated slots."""

    actor_id = _actor_id(actor)
    if actor["role"] not in {"owner", "admin"}:
        raise ReservationAuthorizationError(
            "Only a parking owner or Super Admin can update slot status."
        )
    new_status = (new_status or "").lower()
    if new_status not in SLOT_STATUSES:
        raise ReservationValidationError("Unsupported parking slot status.")

    connection = get_connection(database_path)
    try:
        cursor = connection.cursor()
        cursor.execute("BEGIN IMMEDIATE")
        slot = cursor.execute("""
            SELECT ps.status, ps.location_id, pl.owner_id
            FROM parking_slots ps
            JOIN parking_locations pl ON pl.id = ps.location_id
            WHERE ps.id = ?
        """, (slot_id,)).fetchone()
        if not slot:
            raise ReservationValidationError("Parking slot not found.")
        old_status, location_id, owner_id = slot
        if actor["role"] == "owner" and actor_id != owner_id:
            raise ReservationAuthorizationError(
                "You are not authorized to update this parking slot."
            )
        live = cursor.execute("""
            SELECT id FROM reservations
            WHERE slot_id = ? AND status IN ('pending', 'confirmed', 'active')
        """, (slot_id,)).fetchone()
        if live:
            raise BookingConflictError(
                "Slot status is controlled by its live reservation."
            )
        if old_status == new_status:
            raise ReservationValidationError("Slot status is already set.")

        cursor.execute(
            "UPDATE parking_slots SET status = ? WHERE id = ?",
            (new_status, slot_id),
        )
        if new_status != "maintenance":
            cursor.execute("""
                INSERT INTO parking_history (slot_id, occupancy_status)
                VALUES (?, ?)
            """, (slot_id, new_status))
        _record_audit(
            cursor, None, slot_id, "manual slot status transition", old_status,
            new_status, f"Authorized manual update at location {location_id}.", actor_id,
        )
        connection.commit()
        return new_status
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
