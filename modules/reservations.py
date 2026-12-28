
import streamlit as st
import pandas as pd

from datetime import datetime, date, time, timedelta

from database.db import get_connection
from modules.auth import has_role, require_roles
from modules.reservation_service import (
    ReservationError,
    create_reservation,
    transition_reservation,
)


# ==========================================
# 1. GET DRIVERS
# ==========================================

def get_drivers(current_user):

    connection = get_connection()

    if has_role(current_user, "driver"):
        drivers = connection.execute("""
            SELECT id, full_name, email
            FROM users
            WHERE id = ? AND role = 'driver'
            AND account_status = 'active'
        """, (current_user["id"],)).fetchall()
    elif has_role(current_user, "admin"):
        drivers = connection.execute("""
            SELECT id, full_name, email
            FROM users
            WHERE role = 'driver'
            AND account_status = 'active'
            ORDER BY full_name
        """).fetchall()
    else:
        drivers = []

    connection.close()

    return drivers


# ==========================================
# 2. GET DRIVER VEHICLES
# ==========================================

def get_driver_vehicles(driver_id):

    connection = get_connection()

    vehicles = connection.execute("""
        SELECT id, plate_number, vehicle_type, model
        FROM vehicles
        WHERE user_id = ?
        ORDER BY plate_number
    """, (driver_id,)).fetchall()

    connection.close()

    return vehicles


# ==========================================
# 3. GET AVAILABLE PARKING SLOTS
# ==========================================

def get_available_slots():

    connection = get_connection()

    slots = connection.execute("""
        SELECT
            ps.id,
            ps.slot_number,
            pl.name,
            pl.city,
            pl.hourly_rate

        FROM parking_slots ps

        JOIN parking_locations pl
            ON ps.location_id = pl.id

        WHERE ps.status = 'available'
        AND pl.status = 'active'

        ORDER BY pl.name, ps.slot_number
    """).fetchall()

    connection.close()

    return slots


# ==========================================
# 4. SHOW RESERVATIONS
# ==========================================

def show_reservations(current_user):

    if not require_roles(current_user, "driver", "owner", "admin"):
        return

    is_driver = has_role(current_user, "driver")
    is_owner = has_role(current_user, "owner")
    is_admin = has_role(current_user, "admin")

    st.title("Parking Reservations")

    st.caption(
        "Create bookings, calculate parking fees "
        "and manage reservation records."
    )

    st.divider()

    tab1, tab2, tab3 = st.tabs([
        "Create Reservation",
        "View Reservations",
        "Manage Reservations"
    ])


    # ==========================================
    # TAB 1: CREATE RESERVATION
    # ==========================================

    with tab1:

        st.subheader("Create New Reservation")

        drivers = get_drivers(current_user)

        if not drivers:

            st.warning(
                "No active drivers found. "
                "Please add a driver account first."
            )

        else:

            driver_options = {
                f"{driver[1]} ({driver[2]})": driver[0]
                for driver in drivers
            }

            selected_driver = st.selectbox(
                "Select Driver",
                options=list(driver_options.keys())
            )

            driver_id = driver_options[selected_driver]

            vehicles = get_driver_vehicles(driver_id)

            if not vehicles:

                st.warning(
                    "This driver has no registered vehicle."
                )

            else:

                vehicle_options = {
                    f"{vehicle[1]} - {vehicle[2]}": vehicle[0]
                    for vehicle in vehicles
                }

                available_slots = get_available_slots()

                if not available_slots:

                    st.warning(
                        "No available parking slots found."
                    )

                else:

                    slot_options = {
                        (
                            f"{slot[2]} | {slot[1]} | "
                            f"{slot[3]} | PKR {slot[4]}/hour"
                        ): slot[0]
                        for slot in available_slots
                    }

                    st.markdown("### Booking Details")

                    # Default booking time: next full hour

                    default_start = (
                        datetime.now().replace(
                            minute=0,
                            second=0,
                            microsecond=0
                        ) + timedelta(hours=1)
                    )

                    default_end = default_start + timedelta(hours=1)

                    with st.form("create_reservation_form"):

                        selected_vehicle = st.selectbox(
                            "Select Vehicle",
                            options=list(vehicle_options.keys())
                        )

                        selected_slot = st.selectbox(
                            "Select Parking Slot",
                            options=list(slot_options.keys())
                        )

                        booking_date = st.date_input(
                            "Booking Date",
                            value=default_start.date()
                        )

                        col1, col2 = st.columns(2)

                        with col1:

                            start_time = st.time_input(
                                "Start Time",
                                value=default_start.time()
                            )

                        with col2:

                            end_time = st.time_input(
                                "End Time",
                                value=default_end.time()
                            )

                        submit_booking = st.form_submit_button(
                            "Confirm Reservation",
                            width="stretch"
                        )

                        if submit_booking:

                            start_datetime = datetime.combine(
                                booking_date,
                                start_time
                            )

                            end_datetime = datetime.combine(
                                booking_date,
                                end_time
                            )

                            current_time = datetime.now()

                            if start_datetime <= current_time:

                                st.error(
                                    "Booking start time must be in the future."
                                )

                            elif end_datetime <= start_datetime:

                                st.error(
                                    "End time must be later than start time."
                                )

                            else:

                                selected_vehicle_id = vehicle_options[
                                    selected_vehicle
                                ]

                                selected_slot_id = slot_options[
                                    selected_slot
                                ]

                                if (
                                    is_driver
                                    and driver_id != current_user["id"]
                                ):

                                    st.error(
                                        "Drivers can only create reservations "
                                        "for their own account."
                                    )
                                    return

                                try:
                                    reservation = create_reservation(
                                        current_user,
                                        driver_id,
                                        selected_vehicle_id,
                                        selected_slot_id,
                                        start_datetime,
                                        end_datetime,
                                    )
                                    duration_hours = (
                                        end_datetime - start_datetime
                                    ).total_seconds() / 3600
                                    st.success("Reservation created successfully!")
                                    st.write(
                                        f"**Booking Duration:** {duration_hours:.2f} hours"
                                    )
                                    st.write(
                                        f"**Charged Hours:** {reservation['charged_hours']}"
                                    )
                                    st.write(
                                        "**Total Amount:** "
                                        f"PKR {reservation['total_amount']:,.2f}"
                                    )
                                    st.write("**Reservation Status:** CONFIRMED")
                                except ReservationError as error:
                                    st.error(f"Reservation failed: {error}")


    # ==========================================
    # TAB 2: VIEW RESERVATIONS
    # ==========================================

    with tab2:

        st.subheader("All Reservations")

        connection = get_connection()

        reservation_query = """

            SELECT

                r.id AS 'Reservation ID',

                u.full_name AS 'Driver',

                v.plate_number AS 'Vehicle',

                pl.name AS 'Parking Location',

                ps.slot_number AS 'Parking Slot',

                r.start_time AS 'Start Time',

                r.end_time AS 'End Time',

                r.total_amount AS 'Amount (PKR)',

                r.status AS 'Status'

            FROM reservations r

            JOIN users u
                ON r.driver_id = u.id

            JOIN vehicles v
                ON r.vehicle_id = v.id

            JOIN parking_slots ps
                ON r.slot_id = ps.id

            JOIN parking_locations pl
                ON ps.location_id = pl.id

            {scope}

            ORDER BY r.id DESC

        """

        if is_driver:
            scope = "WHERE r.driver_id = ?"
            params = [current_user["id"]]
        elif is_owner:
            scope = "WHERE pl.owner_id = ?"
            params = [current_user["id"]]
        else:
            scope = ""
            params = []

        reservations_df = pd.read_sql_query(
            reservation_query.format(scope=scope), connection, params=params
        )

        connection.close()

        if not reservations_df.empty:

            st.dataframe(
                reservations_df,
                width="stretch",
                hide_index=True
            )

            st.caption(
                f"Total reservations: {len(reservations_df)}"
            )

        else:

            st.info("No reservations found.")


    # ==========================================
    # TAB 3: MANAGE RESERVATIONS
    # ==========================================

    with tab3:

        st.subheader("Update Reservation Status")

        if not is_admin:

            st.info("Only Super Admin can update reservation statuses.")
            return

        connection = get_connection()

        reservation_records = connection.execute("""

            SELECT
                r.id,
                u.full_name,
                ps.slot_number,
                pl.name,
                r.status

            FROM reservations r

            JOIN users u
                ON r.driver_id = u.id

            JOIN parking_slots ps
                ON r.slot_id = ps.id

            JOIN parking_locations pl
                ON ps.location_id = pl.id

            ORDER BY r.id DESC

        """).fetchall()

        connection.close()

        if not reservation_records:

            st.info("There are no reservations to manage.")

        else:

            reservation_options = {
                (
                    f"#{record[0]} | {record[1]} | "
                    f"{record[3]} | {record[2]} | {record[4]}"
                ): record[0]
                for record in reservation_records
            }

            selected_reservation = st.selectbox(
                "Select Reservation",
                options=list(reservation_options.keys())
            )

            reservation_id = reservation_options[
                selected_reservation
            ]

            new_status = st.selectbox(
                "New Reservation Status",
                [
                    "pending",
                    "confirmed",
                    "active",
                    "completed",
                    "cancelled"
                ]
            )

            if st.button(
                "Update Reservation",
                width="stretch"
            ):

                try:
                    transition_reservation(
                        current_user, reservation_id, new_status
                    )
                    st.success(
                        f"Reservation #{reservation_id} "
                        f"updated to {new_status.upper()}."
                    )
                except ReservationError as error:
                    st.error(f"Unable to update reservation: {error}")
