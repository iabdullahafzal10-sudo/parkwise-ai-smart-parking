
import streamlit as st
import pandas as pd

from database.db import get_connection
from modules.auth import require_roles
from modules.analytics import get_location_performance


# -------------------------------------
# REPORTS MODULE
# -------------------------------------

def show_reports(current_user):

    if not require_roles(current_user, "admin"):
        return

    st.title("Parking Reports & Analytics")
    st.caption(
        "Monitor parking utilization, reservations, "
        "location performance and revenue."
    )

    st.divider()

    connection = get_connection()

    try:

        # ---------------------------------
        # 1. PARKING OVERVIEW
        # ---------------------------------

        parking_data = pd.read_sql_query("""
            SELECT
                COUNT(*) AS total_slots,

                SUM(CASE
                    WHEN status = 'available' THEN 1
                    ELSE 0
                END) AS available_slots,

                SUM(CASE
                    WHEN status = 'occupied' THEN 1
                    ELSE 0
                END) AS occupied_slots,

                SUM(CASE
                    WHEN status = 'reserved' THEN 1
                    ELSE 0
                END) AS reserved_slots,

                SUM(CASE
                    WHEN status = 'maintenance' THEN 1
                    ELSE 0
                END) AS maintenance_slots

            FROM parking_slots
        """, connection)

        location_data = pd.read_sql_query("""
            SELECT
                COUNT(*) AS total_locations
            FROM parking_locations
        """, connection)

        overview = parking_data.iloc[0]

        total_slots = int(overview["total_slots"] or 0)
        available = int(overview["available_slots"] or 0)
        occupied = int(overview["occupied_slots"] or 0)
        reserved = int(overview["reserved_slots"] or 0)
        maintenance = int(overview["maintenance_slots"] or 0)

        total_locations = int(
            location_data.iloc[0]["total_locations"] or 0
        )

        used_slots = occupied + reserved

        occupancy_rate = (
            (used_slots / total_slots) * 100
            if total_slots > 0 else 0
        )

        st.subheader("Parking Overview")

        col1, col2, col3 = st.columns(3)

        col1.metric("Total Locations", total_locations)
        col2.metric("Total Parking Slots", total_slots)
        col3.metric("Occupancy Rate", f"{occupancy_rate:.1f}%")

        col4, col5, col6, col7 = st.columns(4)

        col4.metric("Available", available)
        col5.metric("Occupied", occupied)
        col6.metric("Reserved", reserved)
        col7.metric("Maintenance", maintenance)

        st.divider()

        # ---------------------------------
        # 2. SLOT DISTRIBUTION
        # ---------------------------------

        st.subheader("Parking Slot Distribution")

        slot_distribution = pd.DataFrame({
            "Status": [
                "Available",
                "Occupied",
                "Reserved",
                "Maintenance"
            ],
            "Slots": [
                available,
                occupied,
                reserved,
                maintenance
            ]
        })

        if total_slots > 0:

            chart_col, info_col = st.columns(2)

            with chart_col:

                st.bar_chart(
                    slot_distribution.set_index("Status")
                )

            with info_col:

                st.write("**Slot Distribution Details**")

                for _, row in slot_distribution.iterrows():

                    percentage = (
                        row["Slots"] / total_slots
                    ) * 100

                    st.write(
                        f'{row["Status"]}: '
                        f'{row["Slots"]} slots '
                        f'({percentage:.1f}%)'
                    )

                    st.progress(
                        min(percentage / 100, 1.0)
                    )

        else:

            st.info("No parking slots are available yet.")

        st.divider()

        # ---------------------------------
        # 3. RESERVATION ANALYTICS
        # ---------------------------------

        st.subheader("Reservation Analytics")

        reservation_data = pd.read_sql_query("""
            SELECT
                COUNT(*) AS total_reservations,

                SUM(CASE
                    WHEN status = 'pending' THEN 1
                    ELSE 0
                END) AS pending,

                SUM(CASE
                    WHEN status = 'confirmed' THEN 1
                    ELSE 0
                END) AS confirmed,

                SUM(CASE
                    WHEN status = 'active' THEN 1
                    ELSE 0
                END) AS active,

                SUM(CASE
                    WHEN status = 'completed' THEN 1
                    ELSE 0
                END) AS completed,

                SUM(CASE
                    WHEN status = 'cancelled' THEN 1
                    ELSE 0
                END) AS cancelled,

                COALESCE(SUM(total_amount), 0)
                    AS total_revenue,

                COALESCE(
                    SUM(
                        CASE
                            WHEN status = 'completed'
                            THEN total_amount
                            ELSE 0
                        END
                    ),
                    0
                ) AS completed_revenue,

                COALESCE(
                    AVG(
                        CASE
                            WHEN status = 'completed'
                            THEN total_amount
                        END
                    ),
                    0
                ) AS average_booking_amount

            FROM reservations
        """, connection)

        reservations = reservation_data.iloc[0]

        total_reservations = int(
            reservations["total_reservations"] or 0
        )

        pending = int(reservations["pending"] or 0)
        confirmed = int(reservations["confirmed"] or 0)
        active = int(reservations["active"] or 0)
        completed = int(reservations["completed"] or 0)
        cancelled = int(reservations["cancelled"] or 0)

        total_revenue = float(
            reservations["total_revenue"] or 0
        )

        completed_revenue = float(
            reservations["completed_revenue"] or 0
        )

        average_booking = float(
            reservations["average_booking_amount"] or 0
        )

        col1, col2, col3 = st.columns(3)

        col1.metric(
            "Total Reservations",
            total_reservations
        )

        col2.metric("Completed", completed)
        col3.metric("Cancelled", cancelled)

        col4, col5, col6 = st.columns(3)

        col4.metric("Pending", pending)
        col5.metric("Confirmed", confirmed)
        col6.metric("Active", active)

        reservation_distribution = pd.DataFrame({
            "Status": [
                "Pending",
                "Confirmed",
                "Active",
                "Completed",
                "Cancelled"
            ],
            "Reservations": [
                pending,
                confirmed,
                active,
                completed,
                cancelled
            ]
        })

        if total_reservations > 0:

            st.bar_chart(
                reservation_distribution.set_index("Status")
            )

        else:

            st.info("No reservations have been recorded yet.")

        st.divider()

        # ---------------------------------
        # 4. REVENUE ANALYTICS
        # ---------------------------------

        st.subheader("Revenue Analytics")

        col1, col2, col3 = st.columns(3)

        col1.metric(
            "Total Reservation Amount",
            f"Rs. {total_revenue:,.2f}"
        )

        col2.metric(
            "Completed Reservation Revenue",
            f"Rs. {completed_revenue:,.2f}"
        )

        col3.metric(
            "Average Completed Booking",
            f"Rs. {average_booking:,.2f}"
        )

        st.caption(
            "Total reservation amount includes all reservation "
            "statuses. Completed reservation revenue includes "
            "only completed bookings. These figures are based "
            "on reservation records, not verified payments."
        )

        st.divider()

        # ---------------------------------
        # 5. PARKING LOCATION PERFORMANCE
        # ---------------------------------

        st.subheader("Parking Location Performance")

        performance_data = get_location_performance()

        if not performance_data.empty:

            performance_data["occupancy_rate"] = (
                (
                    performance_data["occupied_slots"].fillna(0)
                    + performance_data["reserved_slots"].fillna(0)
                )
                /
                performance_data["total_slots"].replace(0, pd.NA)
            ) * 100

            performance_data["occupancy_rate"] = (
                performance_data["occupancy_rate"]
                .fillna(0)
                .round(2)
            )

            display_columns = [
                "location_name",
                "city",
                "location_status",
                "total_slots",
                "available_slots",
                "occupied_slots",
                "reserved_slots",
                "maintenance_slots",
                "occupancy_rate",
                "total_reservations",
                "completed_revenue"
            ]

            display_data = performance_data[
                display_columns
            ].copy()

            display_data.columns = [
                "Location",
                "City",
                "Status",
                "Total Slots",
                "Available",
                "Occupied",
                "Reserved",
                "Maintenance",
                "Occupancy %",
                "Reservations",
                "Completed Revenue"
            ]

            st.dataframe(
                display_data,
                width="stretch",
                hide_index=True
            )

        else:

            st.info("No parking locations are registered.")

        st.divider()

        # ---------------------------------
        # 6. PARKING HISTORY
        # ---------------------------------

        st.subheader("Parking History")

        history_data = pd.read_sql_query("""
            SELECT
                occupancy_status AS status,
                COUNT(*) AS total_records
            FROM parking_history
            GROUP BY occupancy_status
            ORDER BY total_records DESC
        """, connection)

        if not history_data.empty:

            st.bar_chart(
                history_data.set_index("status")
            )

        else:

            st.info(
                "No parking history records are available yet."
            )

        st.divider()

        # ---------------------------------
        # 7. CSV DOWNLOADS
        # ---------------------------------

        st.subheader("Download Reports")

        reservation_export = pd.read_sql_query("""
            SELECT
                r.id AS reservation_id,
                u.full_name AS driver_name,
                u.email AS driver_email,
                v.plate_number,
                pl.name AS parking_location,
                ps.slot_number,
                r.start_time,
                r.end_time,
                r.total_amount,
                r.status,
                r.created_at

            FROM reservations r

            JOIN users u
                ON r.driver_id = u.id

            JOIN vehicles v
                ON r.vehicle_id = v.id

            JOIN parking_slots ps
                ON r.slot_id = ps.id

            JOIN parking_locations pl
                ON ps.location_id = pl.id

            ORDER BY r.created_at DESC
        """, connection)

        location_export = pd.read_sql_query("""
            SELECT
                pl.id AS location_id,
                pl.name,
                pl.address,
                pl.city,
                pl.latitude,
                pl.longitude,
                pl.total_slots,
                pl.hourly_rate,
                pl.status,

                COUNT(ps.id) AS actual_slots

            FROM parking_locations pl

            LEFT JOIN parking_slots ps
                ON pl.id = ps.location_id

            GROUP BY pl.id

            ORDER BY pl.id DESC
        """, connection)

        col1, col2 = st.columns(2)

        with col1:

            st.download_button(
                label="Download Reservations CSV",
                data=reservation_export.to_csv(
                    index=False
                ).encode("utf-8"),
                file_name="parkwise_reservations_report.csv",
                mime="text/csv",
                width="stretch"
            )

        with col2:

            st.download_button(
                label="Download Parking Locations CSV",
                data=location_export.to_csv(
                    index=False
                ).encode("utf-8"),
                file_name="parkwise_locations_report.csv",
                mime="text/csv",
                width="stretch"
            )

    except Exception as error:

        st.error(
            f"Unable to generate reports: {error}"
        )

    finally:

        connection.close()
