"""Read-only aggregate queries used by the dashboard and reports."""

import pandas as pd

from database.db import get_connection


DASHBOARD_SLOT_COUNTS_SQL = """
    SELECT
        COUNT(*) AS total_slots,
        COALESCE(SUM(CASE WHEN status = 'available' THEN 1 ELSE 0 END), 0)
            AS available_slots,
        COALESCE(SUM(CASE WHEN status = 'occupied' THEN 1 ELSE 0 END), 0)
            AS occupied_slots,
        COALESCE(SUM(CASE WHEN status = 'reserved' THEN 1 ELSE 0 END), 0)
            AS reserved_slots,
        COALESCE(SUM(CASE WHEN status = 'maintenance' THEN 1 ELSE 0 END), 0)
            AS maintenance_slots
    FROM parking_slots
"""


# Slot-state aggregation and reservation aggregation deliberately run in
# separate CTEs.  A slot with multiple historical reservations contributes one
# row to slot_counts, while each reservation contributes once to reservation_metrics.
LOCATION_PERFORMANCE_SQL = """
    WITH slot_counts AS (
        SELECT
            location_id,
            COUNT(*) AS total_slots,
            COALESCE(SUM(CASE WHEN status = 'available' THEN 1 ELSE 0 END), 0)
                AS available_slots,
            COALESCE(SUM(CASE WHEN status = 'occupied' THEN 1 ELSE 0 END), 0)
                AS occupied_slots,
            COALESCE(SUM(CASE WHEN status = 'reserved' THEN 1 ELSE 0 END), 0)
                AS reserved_slots,
            COALESCE(SUM(CASE WHEN status = 'maintenance' THEN 1 ELSE 0 END), 0)
                AS maintenance_slots
        FROM parking_slots
        GROUP BY location_id
    ),
    reservation_metrics AS (
        SELECT
            ps.location_id,
            COUNT(r.id) AS total_reservations,
            COALESCE(SUM(CASE
                WHEN r.status = 'completed' THEN r.total_amount ELSE 0
            END), 0) AS completed_revenue
        FROM parking_slots ps
        LEFT JOIN reservations r ON r.slot_id = ps.id
        GROUP BY ps.location_id
    )
    SELECT
        pl.id AS location_id,
        pl.name AS location_name,
        pl.address,
        pl.city,
        pl.hourly_rate,
        pl.status AS location_status,
        COALESCE(sc.total_slots, 0) AS total_slots,
        COALESCE(sc.available_slots, 0) AS available_slots,
        COALESCE(sc.occupied_slots, 0) AS occupied_slots,
        COALESCE(sc.reserved_slots, 0) AS reserved_slots,
        COALESCE(sc.maintenance_slots, 0) AS maintenance_slots,
        COALESCE(rm.total_reservations, 0) AS total_reservations,
        COALESCE(rm.completed_revenue, 0) AS completed_revenue
    FROM parking_locations pl
    LEFT JOIN slot_counts sc ON sc.location_id = pl.id
    LEFT JOIN reservation_metrics rm ON rm.location_id = pl.id
    ORDER BY completed_revenue DESC, pl.id
"""


class AnalyticsDataIntegrityError(ValueError):
    """Raised when slot records contain a status outside the supported set."""


def get_dashboard_slot_counts(database_path=None):
    """Return independently counted dashboard slot statuses from live records."""

    connection = get_connection(database_path)
    try:
        row = connection.execute(DASHBOARD_SLOT_COUNTS_SQL).fetchone()
    finally:
        connection.close()

    counts = dict(zip((
        "total_slots",
        "available_slots",
        "occupied_slots",
        "reserved_slots",
        "maintenance_slots",
    ), row))
    counts = {key: int(value or 0) for key, value in counts.items()}
    known_total = sum(
        counts[key] for key in (
            "available_slots", "occupied_slots", "reserved_slots", "maintenance_slots",
        )
    )
    if counts["total_slots"] != known_total:
        raise AnalyticsDataIntegrityError(
            "Parking slots contain a missing or unsupported status; "
            "dashboard totals cannot be calculated safely."
        )
    return counts


def get_location_performance(database_path=None):
    """Return one accurate performance row per parking location."""

    connection = get_connection(database_path)
    try:
        return pd.read_sql_query(LOCATION_PERFORMANCE_SQL, connection)
    finally:
        connection.close()
