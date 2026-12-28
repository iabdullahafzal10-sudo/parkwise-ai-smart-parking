
from datetime import datetime, timedelta

import pandas as pd
import pydeck as pdk
import streamlit as st

from database.db import get_connection
from modules.auth import require_roles
from modules.reservation_service import (
    BookingConflictError,
    ReservationError,
    ReservationValidationError,
    create_reservation,
)
from modules.routing import (
    CoordinateValidationError,
    astar,
    build_graph,
    get_road_distance_and_duration_table,
    get_road_route,
    haversine_distance,
    validate_coordinate_pair,
)


OSRM_CACHE_TTL_SECONDS = 300

PREFERENCE_WEIGHTS = {
    "Balanced": (0.40, 0.30, 0.30),
    "Near Destination": (0.60, 0.20, 0.20),
    "Cheapest": (0.20, 0.60, 0.20),
}


class _OSRMUnavailableError(RuntimeError):
    """Internal sentinel so transient OSRM failures are not cached."""


def resolve_origin_and_destination(
    destination_lat,
    destination_lon,
    origin_lat=None,
    origin_lon=None,
):
    """Validate destination and optional starting origin coordinates."""

    try:
        dest_lat, dest_lon = validate_coordinate_pair(
            destination_lat, destination_lon, reject_zero_zero=True
        )
    except CoordinateValidationError as exc:
        raise CoordinateValidationError(f"Requested Destination: {exc}") from exc

    if origin_lat is None and origin_lon is None:
        return {
            "origin_lat": dest_lat,
            "origin_lon": dest_lon,
            "destination_lat": dest_lat,
            "destination_lon": dest_lon,
            "has_distinct_origin": False,
        }

    if origin_lat is None or origin_lon is None:
        raise CoordinateValidationError(
            "Starting Origin: provide both latitude and longitude, or leave both blank."
        )

    try:
        o_lat, o_lon = validate_coordinate_pair(
            origin_lat, origin_lon, reject_zero_zero=True
        )
    except CoordinateValidationError as exc:
        raise CoordinateValidationError(f"Starting Origin: {exc}") from exc

    return {
        "origin_lat": o_lat,
        "origin_lon": o_lon,
        "destination_lat": dest_lat,
        "destination_lon": dest_lon,
        "has_distinct_origin": (o_lat != dest_lat or o_lon != dest_lon),
    }


def fetch_active_parking_candidates(database_path=None):
    """Fetch active parking locations that have at least one available slot."""

    conn = get_connection(database_path)
    query = """
        SELECT
            pl.id,
            pl.name,
            pl.address,
            pl.city,
            pl.latitude,
            pl.longitude,
            pl.hourly_rate,
            pl.total_slots,

            SUM(
                CASE
                    WHEN ps.status = 'available' THEN 1
                    ELSE 0
                END
            ) AS available_slots

        FROM parking_locations pl

        LEFT JOIN parking_slots ps
            ON pl.id = ps.location_id

        WHERE pl.status = 'active'

        GROUP BY
            pl.id,
            pl.name,
            pl.address,
            pl.city,
            pl.latitude,
            pl.longitude,
            pl.hourly_rate,
            pl.total_slots

        HAVING SUM(
            CASE
                WHEN ps.status = 'available' THEN 1
                ELSE 0
            END
        ) > 0
    """
    try:
        return pd.read_sql_query(query, conn)
    finally:
        conn.close()


@st.cache_data(ttl=OSRM_CACHE_TTL_SECONDS, max_entries=64, show_spinner=False)
def _cached_osrm_table_query(ref_lat_key, ref_lon_key, dest_coords_key):
    """Cache consolidated OSRM table responses by rounded coordinate keys."""

    destinations = [
        {"latitude": lat, "longitude": lon}
        for lat, lon in dest_coords_key
    ]
    result = get_road_distance_and_duration_table(
        ref_lat_key, ref_lon_key, destinations
    )
    if result is None:
        raise _OSRMUnavailableError("OSRM table lookup unavailable")
    return result


@st.cache_data(ttl=OSRM_CACHE_TTL_SECONDS, max_entries=64, show_spinner=False)
def _cached_osrm_route_query(start_lat_key, start_lon_key, dest_lat_key, dest_lon_key):
    """Cache detailed OSRM route geometry for a selected recommendation."""

    result = get_road_route(
        start_lat_key, start_lon_key, dest_lat_key, dest_lon_key
    )
    if result is None:
        raise _OSRMUnavailableError("OSRM route lookup unavailable")
    return result


def get_cached_osrm_table(ref_lat, ref_lon, destinations):
    """Return cached OSRM table results using stable rounded coordinate keys."""

    if not destinations:
        return []
    ref_lat_key = round(float(ref_lat), 6)
    ref_lon_key = round(float(ref_lon), 6)
    dest_coords_key = tuple(
        (round(float(d["latitude"]), 6), round(float(d["longitude"]), 6))
        for d in destinations
    )
    try:
        return _cached_osrm_table_query(ref_lat_key, ref_lon_key, dest_coords_key)
    except _OSRMUnavailableError:
        return None


def get_cached_osrm_route(start_lat, start_lon, dest_lat, dest_lon):
    """Return cached OSRM detailed route geometry for the selected parking lot."""

    try:
        return _cached_osrm_route_query(
            round(float(start_lat), 6),
            round(float(start_lon), 6),
            round(float(dest_lat), 6),
            round(float(dest_lon), 6),
        )
    except _OSRMUnavailableError:
        return None


def evaluate_candidates(candidates_df, ref_lat, ref_lon):
    """Validate candidate coordinates and compute consolidated OSRM or Haversine distances."""

    valid_rows = []
    skipped_locations = []

    for _, row in candidates_df.iterrows():
        location_name = row.get("name") or f"Location #{row.get('id')}"
        try:
            loc_lat, loc_lon = validate_coordinate_pair(
                row.get("latitude"), row.get("longitude"), reject_zero_zero=True
            )
        except CoordinateValidationError as exc:
            skipped_locations.append({
                "id": row.get("id"),
                "name": location_name,
                "reason": str(exc),
            })
            continue

        parking = row.to_dict()
        parking["latitude"] = loc_lat
        parking["longitude"] = loc_lon
        valid_rows.append(parking)

    if not valid_rows:
        return pd.DataFrame(), skipped_locations

    table_results = get_cached_osrm_table(ref_lat, ref_lon, valid_rows)

    results = []
    for idx, parking in enumerate(valid_rows):
        entry = (
            table_results[idx]
            if table_results is not None and idx < len(table_results)
            else None
        )
        if entry is not None:
            distance = entry["distance_km"]
            duration = entry["duration_minutes"]
            distance_source = "osrm"
        else:
            distance = haversine_distance(
                ref_lat, ref_lon, parking["latitude"], parking["longitude"]
            )
            duration = distance / 30.0 * 60.0
            distance_source = "haversine_fallback"

        parking["distance_km"] = float(distance)
        parking["duration_minutes"] = float(duration)
        parking["distance_source"] = distance_source
        results.append(parking)

    return pd.DataFrame(results), skipped_locations


def get_live_location_available_slots(location_id, database_path=None):
    """Recheck live location status and available slots immediately before booking."""

    connection = get_connection(database_path)
    try:
        loc_row = connection.execute(
            "SELECT status FROM parking_locations WHERE id = ?",
            (int(location_id),),
        ).fetchone()
        if not loc_row or loc_row[0] != "active":
            return {"location_active": False, "available_slots": []}

        slots = connection.execute("""
            SELECT id, slot_number, vehicle_type
            FROM parking_slots
            WHERE location_id = ? AND status = 'available'
            ORDER BY slot_number
        """, (int(location_id),)).fetchall()
        return {"location_active": True, "available_slots": slots}
    finally:
        connection.close()


def get_driver_vehicles_for_handoff(driver_id, database_path=None):
    """Fetch registered vehicles for the active driver."""

    connection = get_connection(database_path)
    try:
        return connection.execute("""
            SELECT id, plate_number, vehicle_type
            FROM vehicles
            WHERE user_id = ?
            ORDER BY plate_number
        """, (int(driver_id),)).fetchall()
    finally:
        connection.close()


def book_recommended_parking(
    actor,
    driver_id,
    vehicle_id,
    location_id,
    start_time,
    end_time,
    slot_id=None,
    database_path=None,
):
    """Recheck live slot availability and create a reservation via reservation_service."""

    live_state = get_live_location_available_slots(
        location_id, database_path=database_path
    )
    if not live_state["location_active"]:
        raise ReservationValidationError("This parking location is no longer active.")

    available_slots = live_state["available_slots"]
    if not available_slots:
        raise BookingConflictError(
            "No available parking slots remain at this location."
        )

    available_ids = [row[0] for row in available_slots]
    if slot_id is not None:
        if slot_id not in available_ids:
            raise BookingConflictError(
                "The selected parking slot is no longer available."
            )
        target_slot_id = slot_id
    else:
        target_slot_id = available_ids[0]

    return create_reservation(
        actor=actor,
        driver_id=driver_id,
        vehicle_id=vehicle_id,
        slot_id=target_slot_id,
        start_time=start_time,
        end_time=end_time,
        database_path=database_path,
    )


def build_route_map_layers(
    start_lat,
    start_lon,
    dest_lat,
    dest_lon,
    has_distinct_origin,
    best_parking,
    route_data,
):
    """Build PyDeck layers with markers always present and route geometry only when valid."""

    layers = []

    if route_data and route_data.get("coordinates"):
        layers.append(
            pdk.Layer(
                "PathLayer",
                data=[
                    {
                        "path": route_data["coordinates"],
                        "name": "Driving Route (Origin to Recommended Parking)",
                    }
                ],
                get_path="path",
                get_color=[0, 120, 255],
                get_width=5,
                width_min_pixels=4,
                pickable=True,
            )
        )

    marker_data = [
        {
            "position": [float(start_lon), float(start_lat)],
            "name": (
                "Starting Origin"
                if has_distinct_origin
                else "Starting Origin / Requested Destination"
            ),
            "color": [40, 180, 99],
        },
        {
            "position": [
                float(best_parking["longitude"]),
                float(best_parking["latitude"]),
            ],
            "name": f"Recommended Parking: {best_parking['name']}",
            "color": [220, 50, 50],
        },
    ]

    if has_distinct_origin:
        marker_data.append({
            "position": [float(dest_lon), float(dest_lat)],
            "name": "Requested Destination",
            "color": [245, 166, 35],
        })

    layers.append(
        pdk.Layer(
            "ScatterplotLayer",
            data=marker_data,
            get_position="position",
            get_radius=100,
            get_fill_color="color",
            radius_min_pixels=7,
            pickable=True,
        )
    )

    return layers


def _min_max_score(series, higher_is_better=False):
    """Normalize a numeric Series to [0.0, 1.0], returning 1.0 when all values tie."""

    min_val = series.min()
    max_val = series.max()
    span = max_val - min_val

    if span <= 0:
        return pd.Series(1.0, index=series.index, dtype=float)

    if higher_is_better:
        return (series - min_val) / span
    return (max_val - series) / span


def rank_parking_candidates(df, preference="Balanced"):
    """Score and deterministically rank valid parking candidates."""

    if df.empty:
        return df.copy()

    ranked = df.copy()
    distance_weight, price_weight, availability_weight = PREFERENCE_WEIGHTS.get(
        preference, PREFERENCE_WEIGHTS["Balanced"]
    )

    ranked["distance_score"] = _min_max_score(
        ranked["distance_km"], higher_is_better=False
    )
    ranked["price_score"] = _min_max_score(
        ranked["hourly_rate"], higher_is_better=False
    )
    ranked["availability_score"] = _min_max_score(
        ranked["available_slots"], higher_is_better=True
    )

    ranked["recommendation_score"] = (
        ranked["distance_score"] * distance_weight
        + ranked["price_score"] * price_weight
        + ranked["availability_score"] * availability_weight
    ) * 100.0

    return ranked.sort_values(
        by=[
            "recommendation_score",
            "distance_km",
            "hourly_rate",
            "available_slots",
            "id",
        ],
        ascending=[False, True, True, False, True],
    ).reset_index(drop=True)


# ==========================================
# 2. SMART RECOMMENDATIONS
# ==========================================

def show_smart_recommendations(current_user):

    if not require_roles(current_user, "driver", "owner", "admin"):
        return

    st.subheader("Smart Parking Recommendations")

    st.write(
        "Find the best parking location using distance to your requested "
        "destination, slot availability, price and intelligent pathfinding."
    )

    # --------------------------------------
    # REQUESTED DESTINATION & STARTING ORIGIN
    # --------------------------------------

    st.markdown("**Requested Destination** (where you want to park near)")
    col1, col2 = st.columns(2)

    with col1:

        destination_lat = st.number_input(
            "Destination Latitude",
            min_value=-90.0,
            max_value=90.0,
            value=31.5204,
            step=0.0001,
            format="%.6f",
        )

    with col2:

        destination_lon = st.number_input(
            "Destination Longitude",
            min_value=-180.0,
            max_value=180.0,
            value=74.3587,
            step=0.0001,
            format="%.6f",
        )

    st.markdown(
        "**Starting Origin** (optional — leave blank to route from the destination area)"
    )
    origin_col1, origin_col2 = st.columns(2)

    with origin_col1:

        origin_lat = st.number_input(
            "Origin Latitude (Optional)",
            min_value=-90.0,
            max_value=90.0,
            value=None,
            step=0.0001,
            format="%.6f",
            placeholder="Leave blank to use destination",
        )

    with origin_col2:

        origin_lon = st.number_input(
            "Origin Longitude (Optional)",
            min_value=-180.0,
            max_value=180.0,
            value=None,
            step=0.0001,
            format="%.6f",
            placeholder="Leave blank to use destination",
        )

    # --------------------------------------
    # USER PREFERENCE
    # --------------------------------------

    preference = st.selectbox(
        "Choose Your Preference",
        [
            "Balanced",
            "Near Destination",
            "Cheapest"
        ]
    )

    try:
        points = resolve_origin_and_destination(
            destination_lat=destination_lat,
            destination_lon=destination_lon,
            origin_lat=origin_lat,
            origin_lon=origin_lon,
        )
    except CoordinateValidationError as error:
        st.error(str(error))
        return

    dest_lat = points["destination_lat"]
    dest_lon = points["destination_lon"]
    start_lat = points["origin_lat"]
    start_lon = points["origin_lon"]
    has_distinct_origin = points["has_distinct_origin"]

    # ======================================
    # 3. FETCH PARKING LOCATIONS
    # ======================================

    df = fetch_active_parking_candidates()

    if df.empty:

        st.warning("No available parking locations found.")
        return

    # ======================================
    # 4. VALIDATE & CALCULATE DISTANCES
    # ======================================

    df, skipped_locations = evaluate_candidates(df, dest_lat, dest_lon)

    if skipped_locations:
        skipped_names = ", ".join(item["name"] for item in skipped_locations)
        st.warning(
            "Skipped parking location(s) with missing or invalid coordinates: "
            f"{skipped_names}."
        )

    if df.empty:

        st.warning(
            "No available parking locations with valid coordinates were found."
        )
        return

    # ======================================
    # 5-8. NORMALIZE & RANK RECOMMENDATIONS
    # ======================================

    df = rank_parking_candidates(df, preference)

    # ======================================
    # 9. DISPLAY RECOMMENDATIONS
    # ======================================

    st.divider()

    st.subheader("Recommended Parking Locations")

    if (df["distance_source"] == "haversine_fallback").any():
        st.info(
            "OSRM road routing was unavailable for one or more locations. "
            "Showing estimated straight-line (Haversine) distances, not road-driving routes."
        )

    for index, row in df.iterrows():

        with st.container(border=True):

            st.markdown(
                f"### {index + 1}. {row['name']}"
            )

            is_osrm = row["distance_source"] == "osrm"

            col1, col2, col3 = st.columns(3)

            col1.metric(
                "Road Distance to Destination" if is_osrm else "Est. Straight-Line Distance",
                f"{row['distance_km']:.2f} km"
            )

            col2.metric(
                "Available Slots",
                int(row["available_slots"])
            )

            col3.metric(
                "Hourly Price",
                f"Rs. {row['hourly_rate']}"
            )

            if is_osrm:
                st.write(
                    f"**Estimated Driving Time (OSRM):** "
                    f"{row['duration_minutes']:.1f} minutes"
                )
            else:
                st.write(
                    f"**Estimated Straight-Line Travel Time (30 km/h fallback):** "
                    f"{row['duration_minutes']:.1f} minutes"
                )
                st.caption(
                    "Estimated straight-line distance (Haversine fallback), not an actual road route."
                )

            st.progress(
                min(
                    max(
                        int(round(row["recommendation_score"])),
                        0
                    ),
                    100
                )
            )

            st.write(
                f"**Recommendation Score:** "
                f"{row['recommendation_score']:.2f}%"
            )

            st.write(
                f"**Address:** {row['address']}, {row['city']}"
            )

    # ======================================
    # 10. A* PATHFINDING
    # ======================================

    st.divider()

    st.subheader("A* Smart Route Finder")

    # --------------------------------------
    # PREPARE GRAPH NODES
    # --------------------------------------

    locations = [
        {
            "id": "START",
            "latitude": start_lat,
            "longitude": start_lon
        }
    ]

    for _, row in df.iterrows():

        locations.append({
            "id": str(row["id"]),
            "latitude": float(row["latitude"]),
            "longitude": float(row["longitude"])
        })

    # --------------------------------------
    # BUILD GRAPH
    # --------------------------------------

    graph = build_graph(
        locations,
        nearest_neighbors=3
    )

    # --------------------------------------
    # SELECT BEST PARKING
    # --------------------------------------

    best_parking = df.iloc[0]

    start_node = "START"

    goal_node = str(best_parking["id"])

    # --------------------------------------
    # RUN A* ALGORITHM
    # --------------------------------------

    path, path_distance = astar(
        graph,
        start_node,
        goal_node
    )

    start_label = (
        "Starting Origin"
        if has_distinct_origin
        else "Starting Origin (Requested Destination)"
    )

    if path:

        st.success("A* Parking-Network Path Found")

        st.markdown(
            f"### Recommended Parking: {best_parking['name']}"
        )

        st.metric(
            "A* Parking-Network Graph Distance",
            f"{path_distance:.2f} km"
        )

        st.write("**Calculated Parking-Network Path:**")

        for index, node in enumerate(path):

            if node == "START":

                st.write(
                    f"{index + 1}. {start_label}"
                )

            else:

                parking = df[
                    df["id"].astype(str) == node
                ].iloc[0]

                suffix = " (Recommended Parking)" if node == goal_node else ""
                st.write(
                    f"{index + 1}. {parking['name']}{suffix}"
                )

        if len(path) > 2:
            st.caption(
                "Note: Intermediate stops represent hops in the synthetic parking-location "
                "network graph, not road driving waypoints."
            )

        st.info(
            "A* evaluates the shortest path across the synthetic parking-network graph. "
            "The map below displays the actual direct OSRM driving route from your "
            "starting origin to the recommended parking location."
        )

    else:

        st.warning(
            "No A* path could be found across the parking-location graph; "
            "displaying the direct route map below."
        )

    # ==================================
    # 11. ACTUAL ROAD ROUTE MAP (INDEPENDENT OF A*)
    # ==================================

    st.divider()

    st.subheader("Actual Driving Route Map")

    route_data = get_cached_osrm_route(
        start_lat,
        start_lon,
        float(best_parking["latitude"]),
        float(best_parking["longitude"]),
    )

    layers = build_route_map_layers(
        start_lat=start_lat,
        start_lon=start_lon,
        dest_lat=dest_lat,
        dest_lon=dest_lon,
        has_distinct_origin=has_distinct_origin,
        best_parking=best_parking,
        route_data=route_data,
    )

    center_lat = (
        start_lat
        + float(best_parking["latitude"])
    ) / 2

    center_lon = (
        start_lon
        + float(best_parking["longitude"])
    ) / 2

    view_state = pdk.ViewState(
        latitude=center_lat,
        longitude=center_lon,
        zoom=11,
        pitch=0
    )

    deck = pdk.Deck(
        layers=layers,
        initial_view_state=view_state,
        tooltip={
            "text": "{name}"
        }
    )

    st.pydeck_chart(
        deck,
        width="stretch",
        alt="Map showing origin, requested destination, and recommended parking location",
    )

    if route_data:

        col1, col2 = st.columns(2)

        col1.metric(
            "Actual Road Distance (Origin to Parking)",
            f"{route_data['distance_km']:.2f} km"
        )

        col2.metric(
            "Estimated Driving Time (OSRM)",
            f"{route_data['duration_minutes']:.1f} minutes"
        )

    else:

        fallback_route_distance = haversine_distance(
            start_lat,
            start_lon,
            float(best_parking["latitude"]),
            float(best_parking["longitude"]),
        )
        st.warning(
            "OSRM road route is currently unavailable. "
            "Map shows location markers without a road route. "
            f"Estimated straight-line distance from {start_label.lower()} to "
            f"{best_parking['name']}: {fallback_route_distance:.2f} km "
            "(not a road-driving route)."
        )

    # ==================================
    # 12. AVAILABILITY RECHECK & BOOKING HANDOFF
    # ==================================

    st.divider()

    st.subheader(f"Book Recommended Parking: {best_parking['name']}")

    live_state = get_live_location_available_slots(int(best_parking["id"]))

    if not live_state["location_active"] or not live_state["available_slots"]:
        st.warning(
            "Live availability check: no available slots currently remain at "
            f"{best_parking['name']}. Please refresh recommendations or choose another location."
        )
        return

    st.caption(
        f"Live availability rechecked: {len(live_state['available_slots'])} "
        "available slot(s) currently open."
    )

    user_role = current_user.get("role")
    if user_role not in {"driver", "admin"}:
        st.info(
            "Only Driver or Super Admin accounts can create reservations. "
            "Use the Reservations workflow with an authorized account."
        )
        return

    if user_role == "admin":
        st.info(
            "To complete a booking on behalf of a driver, open **Reservations** "
            "from the sidebar to select the driver and vehicle."
        )
        return

    vehicles = get_driver_vehicles_for_handoff(current_user["id"])
    if not vehicles:
        st.info(
            "No registered vehicle was found for your account. "
            "Please add a vehicle or complete booking in the **Reservations** page."
        )
        return

    vehicle_options = {
        f"{plate} - {vtype}": vid
        for vid, plate, vtype in vehicles
    }
    slot_options = {
        f"{slot_number} ({vtype})": slot_id
        for slot_id, slot_number, vtype in live_state["available_slots"]
    }

    default_start = datetime.now().replace(
        minute=0, second=0, microsecond=0
    ) + timedelta(hours=1)
    default_end = default_start + timedelta(hours=1)

    with st.form("quick_book_recommended_form"):
        selected_vehicle = st.selectbox(
            "Select Vehicle",
            options=list(vehicle_options.keys()),
        )
        selected_slot = st.selectbox(
            "Select Available Slot",
            options=list(slot_options.keys()),
        )
        booking_date = st.date_input(
            "Booking Date",
            value=default_start.date(),
        )
        t_col1, t_col2 = st.columns(2)
        with t_col1:
            start_time_input = st.time_input(
                "Start Time",
                value=default_start.time(),
            )
        with t_col2:
            end_time_input = st.time_input(
                "End Time",
                value=default_end.time(),
            )
        book_submitted = st.form_submit_button(
            "Confirm Reservation at Recommended Parking",
            width="stretch",
        )

    if book_submitted:
        start_dt = datetime.combine(booking_date, start_time_input)
        end_dt = datetime.combine(booking_date, end_time_input)
        if start_dt <= datetime.now():
            st.error("Booking start time must be in the future.")
            return
        if end_dt <= start_dt:
            st.error("End time must be later than start time.")
            return

        try:
            reservation = book_recommended_parking(
                actor=current_user,
                driver_id=current_user["id"],
                vehicle_id=vehicle_options[selected_vehicle],
                location_id=int(best_parking["id"]),
                start_time=start_dt,
                end_time=end_dt,
                slot_id=slot_options[selected_slot],
            )
            st.success(
                f"Reservation #{reservation['id']} confirmed at {best_parking['name']}! "
                f"Charged Hours: {reservation['charged_hours']} | "
                f"Total Amount: PKR {reservation['total_amount']:,.2f}."
            )
        except ReservationError as error:
            st.error(f"Booking could not be completed: {error}")
