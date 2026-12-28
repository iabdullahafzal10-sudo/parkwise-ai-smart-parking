
import math
import numbers

import pandas as pd
import streamlit as st

from database.db import get_connection
from modules.auth import can_manage_location, has_role, require_roles
from modules.reservation_service import ReservationError, update_slot_status


class LocationValidationError(ValueError):
    """Raised when parking location inputs or coordinates are invalid."""


def _parse_coordinate(value, label):
    """Validate that a coordinate is a finite real number (excluding booleans)."""

    if value is None:
        raise LocationValidationError(f"{label} is required.")
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise LocationValidationError(f"{label} must be a valid number.")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise LocationValidationError(f"{label} must be a finite number.")
    return numeric


def validate_coordinates(latitude, longitude):
    """Validate geographic bounds and reject accidental (0.0, 0.0) defaults."""

    lat = _parse_coordinate(latitude, "Latitude")
    lon = _parse_coordinate(longitude, "Longitude")

    if not (-90.0 <= lat <= 90.0):
        raise LocationValidationError("Latitude must be between -90 and 90 degrees.")
    if not (-180.0 <= lon <= 180.0):
        raise LocationValidationError("Longitude must be between -180 and 180 degrees.")
    if lat == 0.0 and lon == 0.0:
        raise LocationValidationError(
            "Coordinates (0.0, 0.0) are not allowed. Enter the location's actual latitude and longitude."
        )

    return lat, lon


def _coerce_existing_coordinate(value, min_val, max_val):
    """Return a float for pre-populating edit inputs, or None if invalid/missing."""

    if value is None or isinstance(value, bool) or not isinstance(value, numbers.Real):
        return None
    numeric = float(value)
    if not math.isfinite(numeric) or not (min_val <= numeric <= max_val):
        return None
    return numeric


def create_parking_location(
    actor,
    owner_id,
    name,
    address,
    city,
    latitude,
    longitude,
    total_slots,
    hourly_rate,
    database_path=None,
):
    """Validate inputs and create a parking location with generated slots."""

    if not has_role(actor, "owner", "admin"):
        raise PermissionError("You are not authorized to create a parking location.")

    effective_owner_id = (
        owner_id if has_role(actor, "admin") else actor["id"]
    )
    if not has_role(actor, "admin") and effective_owner_id != actor["id"]:
        raise PermissionError("Owners can only create locations for their own account.")

    clean_name = (name or "").strip() if isinstance(name, str) else ""
    clean_address = (address or "").strip() if isinstance(address, str) else ""
    clean_city = (city or "").strip() if isinstance(city, str) else ""

    if not clean_name:
        raise LocationValidationError("Please enter the location name.")
    if not clean_address:
        raise LocationValidationError("Please enter the complete address.")

    lat, lon = validate_coordinates(latitude, longitude)

    if isinstance(total_slots, bool) or not isinstance(total_slots, numbers.Integral) or int(total_slots) < 1:
        raise LocationValidationError("Total parking slots must be at least 1.")
    slots_count = int(total_slots)

    if isinstance(hourly_rate, bool) or not isinstance(hourly_rate, numbers.Real) or not math.isfinite(float(hourly_rate)) or float(hourly_rate) < 0:
        raise LocationValidationError("Hourly rate must be a non-negative finite number.")
    rate = float(hourly_rate)

    connection = get_connection(database_path)
    try:
        cursor = connection.cursor()
        cursor.execute("""
            INSERT INTO parking_locations (
                owner_id,
                name,
                address,
                city,
                latitude,
                longitude,
                total_slots,
                hourly_rate,
                status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active')
        """, (
            effective_owner_id,
            clean_name,
            clean_address,
            clean_city,
            lat,
            lon,
            slots_count,
            rate,
        ))
        location_id = cursor.lastrowid

        for number in range(1, slots_count + 1):
            cursor.execute("""
                INSERT INTO parking_slots (
                    location_id,
                    slot_number,
                    vehicle_type,
                    status
                )
                VALUES (?, ?, 'car', 'available')
            """, (location_id, f"S-{number:02d}"))

        connection.commit()
        return location_id
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def update_parking_location(
    actor,
    location_id,
    name,
    address,
    city,
    hourly_rate,
    status,
    latitude,
    longitude,
    database_path=None,
):
    """Validate inputs and update an existing parking location including coordinates."""

    if not can_manage_location(actor, location_id, database_path=database_path):
        raise PermissionError("You are not authorized to update this location.")

    clean_name = (name or "").strip() if isinstance(name, str) else ""
    clean_address = (address or "").strip() if isinstance(address, str) else ""
    clean_city = (city or "").strip() if isinstance(city, str) else ""

    if not clean_name:
        raise LocationValidationError("Location name is required.")
    if not clean_address:
        raise LocationValidationError("Address is required.")

    if isinstance(hourly_rate, bool) or not isinstance(hourly_rate, numbers.Real) or not math.isfinite(float(hourly_rate)) or float(hourly_rate) < 0:
        raise LocationValidationError("Hourly rate must be a non-negative finite number.")
    rate = float(hourly_rate)

    if status not in {"active", "inactive"}:
        raise LocationValidationError("Location status must be 'active' or 'inactive'.")

    lat, lon = validate_coordinates(latitude, longitude)

    connection = get_connection(database_path)
    try:
        cursor = connection.execute("""
            UPDATE parking_locations
            SET
                name = ?,
                address = ?,
                city = ?,
                hourly_rate = ?,
                status = ?,
                latitude = ?,
                longitude = ?
            WHERE id = ?
        """, (
            clean_name,
            clean_address,
            clean_city,
            rate,
            status,
            lat,
            lon,
            location_id,
        ))

        if cursor.rowcount != 1:
            raise LocationValidationError("Parking location not found.")

        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


# ==========================================
# HELPER: GET PARKING LOCATIONS
# ==========================================

def get_locations(current_user):

    connection = get_connection()

    if has_role(current_user, "admin"):
        locations = connection.execute("""
            SELECT id, name, city
            FROM parking_locations
            ORDER BY name
        """).fetchall()
    else:
        locations = connection.execute("""
            SELECT id, name, city
            FROM parking_locations
            WHERE owner_id = ?
            ORDER BY name
        """, (current_user["id"],)).fetchall()

    connection.close()

    return locations


# ==========================================
# HELPER: GET PARKING OWNERS
# ==========================================

def get_owners():

    connection = get_connection()

    owners = connection.execute("""
        SELECT id, full_name, email
        FROM users
        WHERE role = 'owner'
        AND account_status = 'active'
        ORDER BY full_name
    """).fetchall()

    connection.close()

    return owners


# ==========================================
# MAIN PARKING MANAGEMENT PAGE
# ==========================================

def show_parking_management(current_user):

    if not require_roles(current_user, "owner", "admin"):
        return

    is_admin = has_role(current_user, "admin")

    st.title("Parking Management")

    st.caption(
        "Add and manage parking locations, parking slots "
        "and their availability."
    )

    st.divider()

    # Create four tabs

    tab1, tab2, tab3, tab4 = st.tabs([
        "Add Location",
        "View Locations",
        "Edit / Delete",
        "Manage Slots"
    ])

    # ==========================================
    # TAB 1: ADD PARKING LOCATION
    # ==========================================

    with tab1:

        st.subheader("Add New Parking Location")

        owners = get_owners() if is_admin else [
            (current_user["id"], current_user["full_name"], current_user["email"])
        ]

        if not owners:

            st.warning(
                "No active parking owner found. "
                "Please add an owner account before creating a location."
            )

        else:

            owner_options = {
                f"{owner[1]} ({owner[2]})": owner[0]
                for owner in owners
            }

            with st.form("add_location_form"):

                owner_name = st.selectbox(
                    "Select Parking Owner",
                    options=list(owner_options.keys())
                )

                location_name = st.text_input(
                    "Parking Location Name",
                    placeholder="Example: Gulberg Parking Plaza"
                )

                address = st.text_input(
                    "Complete Address",
                    placeholder="Example: Main Boulevard Gulberg"
                )

                col1, col2 = st.columns(2)

                with col1:

                    city = st.text_input(
                        "City",
                        value="Lahore"
                    )

                    latitude = st.number_input(
                        "Latitude",
                        min_value=-90.0,
                        max_value=90.0,
                        value=None,
                        step=0.0001,
                        format="%.6f",
                        placeholder="e.g. 31.520400",
                    )

                with col2:

                    total_slots = st.number_input(
                        "Total Parking Slots",
                        min_value=1,
                        max_value=500,
                        value=10,
                        step=1
                    )

                    longitude = st.number_input(
                        "Longitude",
                        min_value=-180.0,
                        max_value=180.0,
                        value=None,
                        step=0.0001,
                        format="%.6f",
                        placeholder="e.g. 74.358700",
                    )

                hourly_rate = st.number_input(
                    "Hourly Rate (PKR)",
                    min_value=0.0,
                    value=100.0,
                    step=10.0
                )

                submit_location = st.form_submit_button(
                    "Add Parking Location",
                    width="stretch"
                )

                if submit_location:

                    owner_id = (
                        owner_options[owner_name]
                        if is_admin else current_user["id"]
                    )

                    try:
                        create_parking_location(
                            actor=current_user,
                            owner_id=owner_id,
                            name=location_name,
                            address=address,
                            city=city,
                            latitude=latitude,
                            longitude=longitude,
                            total_slots=total_slots,
                            hourly_rate=hourly_rate,
                        )

                        st.success(
                            f"{location_name.strip()} added successfully "
                            f"with {total_slots} parking slots."
                        )

                    except (LocationValidationError, PermissionError) as error:

                        st.error(str(error))

                    except Exception as error:

                        st.error(
                            f"Unable to add location: {error}"
                        )


    # ==========================================
    # TAB 2: VIEW PARKING LOCATIONS
    # ==========================================

    with tab2:

        st.subheader("All Parking Locations")

        connection = get_connection()

        locations_df = pd.read_sql_query("""

            SELECT

                pl.id AS 'ID',

                pl.name AS 'Location',

                pl.address AS 'Address',

                pl.city AS 'City',

                COUNT(ps.id) AS 'Total Slots',

                SUM(
                    CASE
                        WHEN ps.status = 'available'
                        THEN 1 ELSE 0
                    END
                ) AS 'Available',

                SUM(
                    CASE
                        WHEN ps.status = 'occupied'
                        THEN 1 ELSE 0
                    END
                ) AS 'Occupied',

                SUM(
                    CASE
                        WHEN ps.status = 'reserved'
                        THEN 1 ELSE 0
                    END
                ) AS 'Reserved',

                pl.hourly_rate AS 'Hourly Rate (PKR)',

                pl.status AS 'Status'

            FROM parking_locations pl

            LEFT JOIN parking_slots ps
            ON pl.id = ps.location_id

            GROUP BY pl.id

            ORDER BY pl.id DESC

        """, connection)

        connection.close()

        if not locations_df.empty:

            st.dataframe(
                locations_df,
                width="stretch",
                hide_index=True
            )

            st.caption(
                f"Total locations: {len(locations_df)}"
            )

        else:

            st.info("No parking locations found.")

    # ==========================================
    # TAB 3: EDIT OR DELETE LOCATION
    # ==========================================

    with tab3:

        st.subheader("Edit or Delete Parking Location")

        locations = get_locations(current_user)

        if not locations:

            st.info("No parking locations available.")

        else:

            location_options = {
                f"{location[1]} - {location[2]} (ID: {location[0]})":
                location[0]
                for location in locations
            }

            selected_location = st.selectbox(
                "Select Location",
                options=list(location_options.keys()),
                key="edit_location_select"
            )

            location_id = location_options[selected_location]

            connection = get_connection()

            location_data = connection.execute("""
                SELECT
                    name,
                    address,
                    city,
                    hourly_rate,
                    status,
                    latitude,
                    longitude
                FROM parking_locations
                WHERE id = ?
            """, (location_id,)).fetchone()

            connection.close()

            if location_data and can_manage_location(current_user, location_id):

                existing_lat = _coerce_existing_coordinate(
                    location_data[5], -90.0, 90.0
                )
                existing_lon = _coerce_existing_coordinate(
                    location_data[6], -180.0, 180.0
                )

                if (
                    existing_lat is None
                    or existing_lon is None
                    or (existing_lat == 0.0 and existing_lon == 0.0)
                ):
                    st.warning(
                        "This location currently has missing or invalid coordinates. "
                        "Enter valid latitude and longitude values before saving."
                    )

                with st.form("edit_location_form"):

                    st.markdown("### Update Location Details")

                    updated_name = st.text_input(
                        "Location Name",
                        value=location_data[0]
                    )

                    updated_address = st.text_input(
                        "Address",
                        value=location_data[1]
                    )

                    updated_city = st.text_input(
                        "City",
                        value=location_data[2]
                    )

                    coord_col1, coord_col2 = st.columns(2)

                    with coord_col1:

                        updated_latitude = st.number_input(
                            "Latitude",
                            min_value=-90.0,
                            max_value=90.0,
                            value=existing_lat,
                            step=0.0001,
                            format="%.6f",
                            placeholder="e.g. 31.520400",
                            key=f"edit_latitude_{location_id}",
                        )

                    with coord_col2:

                        updated_longitude = st.number_input(
                            "Longitude",
                            min_value=-180.0,
                            max_value=180.0,
                            value=existing_lon,
                            step=0.0001,
                            format="%.6f",
                            placeholder="e.g. 74.358700",
                            key=f"edit_longitude_{location_id}",
                        )

                    updated_rate = st.number_input(
                        "Hourly Rate (PKR)",
                        min_value=0.0,
                        value=float(location_data[3]),
                        step=10.0
                    )

                    updated_status = st.selectbox(
                        "Location Status",
                        ["active", "inactive"],
                        index=(
                            0 if location_data[4] == "active" else 1
                        )
                    )

                    update_location = st.form_submit_button(
                        "Save Changes",
                        width="stretch"
                    )

                    if update_location:

                        try:
                            update_parking_location(
                                actor=current_user,
                                location_id=location_id,
                                name=updated_name,
                                address=updated_address,
                                city=updated_city,
                                hourly_rate=updated_rate,
                                status=updated_status,
                                latitude=updated_latitude,
                                longitude=updated_longitude,
                            )

                            st.success(
                                "Parking location updated successfully."
                            )

                        except (LocationValidationError, PermissionError) as error:

                            st.error(str(error))

                        except Exception as error:

                            st.error(
                                f"Update failed: {error}"
                            )

                st.divider()

                st.markdown("### Delete Location")

                st.warning(
                    "Deleting a location also deletes its parking slots. "
                    "Locations with reservation or history records "
                    "cannot be deleted."
                )

                confirm_delete = st.checkbox(
                    "I confirm that I want to delete this location.",
                    key="confirm_location_delete"
                )

                if st.button(
                    "Delete Selected Location",
                    disabled=not confirm_delete,
                    width="stretch"
                ):

                    connection = get_connection()

                    try:

                        if not can_manage_location(current_user, location_id):
                            raise PermissionError(
                                "You are not authorized to delete this location."
                            )

                        cursor = connection.cursor()

                        cursor.execute("""
                            SELECT COUNT(*)
                            FROM parking_slots ps

                            JOIN reservations r
                            ON ps.id = r.slot_id

                            WHERE ps.location_id = ?
                        """, (location_id,))

                        reservation_count = cursor.fetchone()[0]

                        cursor.execute("""
                            SELECT COUNT(*)
                            FROM parking_slots ps

                            JOIN parking_history ph
                            ON ps.id = ph.slot_id

                            WHERE ps.location_id = ?
                        """, (location_id,))

                        history_count = cursor.fetchone()[0]

                        if reservation_count > 0 or history_count > 0:

                            st.error(
                                "This location has reservation or history "
                                "records. It cannot be deleted. "
                                "You can change its status to inactive."
                            )

                        else:

                            cursor.execute("""
                                DELETE FROM parking_slots
                                WHERE location_id = ?
                            """, (location_id,))

                            cursor.execute("""
                                DELETE FROM parking_locations
                                WHERE id = ?
                            """, (location_id,))

                            connection.commit()

                            st.success(
                                "Parking location deleted successfully."
                            )

                            st.rerun()

                    except Exception as error:

                        connection.rollback()

                        st.error(
                            f"Delete failed: {error}"
                        )

                    finally:

                        connection.close()


    # ==========================================
    # TAB 4: MANAGE PARKING SLOTS
    # ==========================================

    with tab4:

        st.subheader("Manage Individual Parking Slots")

        locations = get_locations(current_user)

        if not locations:

            st.info(
                "Add a parking location before managing its slots."
            )

        else:

            location_options = {
                f"{location[1]} - {location[2]} (ID: {location[0]})":
                location[0]
                for location in locations
            }

            selected_slot_location = st.selectbox(
                "Select Parking Location",
                options=list(location_options.keys()),
                key="slot_location_select"
            )

            selected_location_id = location_options[
                selected_slot_location
            ]

            if not can_manage_location(current_user, selected_location_id):
                st.error("You are not authorized to manage this location.")
                return

            connection = get_connection()

            slots = connection.execute("""
                SELECT id, slot_number, vehicle_type, status

                FROM parking_slots

                WHERE location_id = ?

                ORDER BY slot_number
            """, (selected_location_id,)).fetchall()

            connection.close()

            if not slots:

                st.info("No parking slots found.")

            else:

                # Display parking slots

                st.markdown("### Parking Slot Overview")

                slot_columns = st.columns(4)

                for index, slot in enumerate(slots):

                    slot_id = slot[0]
                    slot_number = slot[1]
                    slot_status = slot[3]

                    if slot_status == "available":

                        slot_color = "#46A758"

                    elif slot_status == "occupied":

                        slot_color = "#E50914"

                    elif slot_status == "reserved":

                        slot_color = "#E5A000"

                    else:

                        slot_color = "#777777"

                    with slot_columns[index % 4]:

                        st.markdown(
                            f"""
                            <div style="
                                background-color:#1F1F1F;
                                border:1px solid #444444;
                                border-left:5px solid {slot_color};
                                border-radius:9px;
                                padding:14px;
                                margin-bottom:12px;
                                text-align:center;
                            ">
                                <h4 style="color:#FFFFFF;">
                                    {slot_number}
                                </h4>
                                <p style="
                                    color:{slot_color};
                                    font-weight:bold;
                                ">
                                    {slot_status.upper()}
                                </p>
                            </div>
                            """,
                            unsafe_allow_html=True
                        )

                st.divider()

                st.markdown("### Update Slot Status")

                slot_options = {
                    f"{slot[1]} - {slot[3].upper()}": slot[0]
                    for slot in slots
                }

                selected_slot = st.selectbox(
                    "Select Parking Slot",
                    options=list(slot_options.keys())
                )

                new_status = st.selectbox(
                    "Select New Status",
                    [
                        "available",
                        "occupied",
                        "reserved",
                        "maintenance"
                    ]
                )

                if st.button(
                    "Update Slot Status",
                    width="stretch"
                ):

                    selected_slot_id = slot_options[selected_slot]

                    if not can_manage_location(current_user, selected_location_id):
                        st.error("You are not authorized to update this parking slot.")
                        return

                    try:
                        update_slot_status(
                            current_user, selected_slot_id, new_status
                        )

                        st.success(
                            f"Slot status changed to {new_status.upper()}."
                        )

                        st.rerun()

                    except ReservationError as error:
                        st.error(f"Unable to update slot: {error}")
