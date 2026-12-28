
import streamlit as st
import pandas as pd

from database.db import initialize_db, get_connection
from modules.parking_management import show_parking_management
from modules.reservations import show_reservations
from modules.ai_predictions import show_ai_predictions
from modules.smart_recommendations import show_smart_recommendations
from modules.reports import show_reports
from modules.analytics import get_dashboard_slot_counts
from modules.auth import (
    current_user,
    has_role,
    logout_session,
    show_authentication_page,
)


# ==========================================
# 1. PAGE CONFIGURATION
# ==========================================

st.set_page_config(
    page_title="ParkWise | Smart Parking",
    page_icon="ðŸš—",
    layout="wide",
    initial_sidebar_state="expanded"
)


# ==========================================
# 2. DATABASE INITIALIZATION
# ==========================================

initialize_db()


# ==========================================
# 3. NETFLIX-INSPIRED DARK THEME
# ==========================================

st.markdown("""
<style>

.stApp {
    background-color: #141414;
    color: #F5F5F1;
}

.block-container {
    padding-top: 2rem;
    padding-bottom: 3rem;
}

h1, h2, h3, h4 {
    color: #FFFFFF !important;
}

p, label {
    color: #D1D1D1;
}

[data-testid="stSidebar"] {
    background-color: #080808;
    border-right: 1px solid #303030;
}

[data-testid="stSidebar"] h1 {
    color: #E50914 !important;
}

[data-testid="stSidebar"] p {
    color: #B3B3B3;
}

[data-testid="stSidebar"] [data-testid="stRadio"] label {
    color: #FFFFFF !important;
}

[data-testid="stMetric"] {
    background-color: #1F1F1F;
    padding: 22px;
    border-radius: 12px;
    border: 1px solid #333333;
}

[data-testid="stMetricLabel"] {
    color: #B3B3B3 !important;
}

[data-testid="stMetricValue"] {
    color: #FFFFFF !important;
}

.stButton > button {
    background-color: #E50914;
    color: #FFFFFF;
    border: none;
    border-radius: 7px;
    font-weight: 600;
    padding: 8px 20px;
}

.stButton > button:hover {
    background-color: #B20710;
    color: #FFFFFF;
}

.stTextInput input,
.stNumberInput input,
.stTextArea textarea {
    background-color: #1F1F1F;
    color: #FFFFFF;
    border: 1px solid #444444;
}

.stSelectbox div[data-baseweb="select"] {
    background-color: #1F1F1F;
}

[data-testid="stDataFrame"] {
    border: 1px solid #333333;
    border-radius: 10px;
}

hr {
    border-color: #333333;
}

[data-testid="stAlert"] {
    background-color: #222222;
    color: #FFFFFF;
    border-radius: 8px;
}

.stProgress > div > div > div {
    background-color: #E50914;
}

</style>
""", unsafe_allow_html=True)


# ==========================================
# 4. AUTHENTICATION GATE
# ==========================================

user = current_user()

if not user:
    show_authentication_page()
    st.stop()


# ==========================================
# 4. DASHBOARD DATA
# ==========================================

def get_dashboard_data():

    slot_counts = get_dashboard_slot_counts()
    connection = get_connection()

    try:

        cursor = connection.cursor()

        cursor.execute("""
            SELECT COUNT(*)
            FROM reservations
            WHERE status IN ('pending', 'confirmed', 'active')
        """)
        active_reservations = cursor.fetchone()[0]

        cursor.execute("""
            SELECT COUNT(*)
            FROM parking_locations
            WHERE status = 'active'
        """)
        total_locations = cursor.fetchone()[0]

        return (
            slot_counts["total_slots"],
            slot_counts["available_slots"],
            slot_counts["occupied_slots"],
            slot_counts["reserved_slots"],
            slot_counts["maintenance_slots"],
            active_reservations,
            total_locations
        )

    finally:

        connection.close()


# ==========================================
# 5. SIDEBAR NAVIGATION
# ==========================================

with st.sidebar:

    st.markdown("# ðŸš— PARKWISE")

    st.caption("AI-POWERED SMART PARKING")

    role_label = "Super Admin" if user["role"] == "admin" else user["role"].title()
    st.caption(f"Signed in as {user['full_name']} ({role_label})")

    if st.button("Log out", width="stretch"):
        logout_session()
        st.rerun()

    st.divider()

    st.markdown("### MAIN MENU")

    navigation_options = [
        "Dashboard",
        "AI Predictions",
        "Smart Recommendations",
    ]

    if has_role(user, "driver", "owner", "admin"):
        navigation_options.insert(1, "Reservations")

    if has_role(user, "owner", "admin"):
        navigation_options.insert(1, "Parking Management")

    if has_role(user, "admin"):
        navigation_options.append("Reports")

    page = st.radio(
        "Navigation",
        navigation_options,
        label_visibility="collapsed"
    )

    st.divider()

    st.caption("Version 1.0.0")
    st.caption("Lahore Garrison University")

    st.markdown(
        "<p style='color:#46A758;font-weight:bold;'>"
        "â— SYSTEM ONLINE"
        "</p>",
        unsafe_allow_html=True
    )


# ==========================================
# 6. DASHBOARD
# ==========================================

if page == "Dashboard":

    st.title("Smart Parking Dashboard")

    st.caption(
        "Monitor parking locations, availability "
        "and reservation activity."
    )

    st.divider()

    try:

        (
            total_slots,
            available_slots,
            occupied_slots,
            reserved_slots,
            maintenance_slots,
            active_reservations,
            total_locations
        ) = get_dashboard_data()

        col1, col2, col3, col4, col5, col6 = st.columns(6)

        col1.metric("Total Parking Slots", total_slots)
        col2.metric("Available Slots", available_slots)
        col3.metric("Occupied Slots", occupied_slots)
        col4.metric("Reserved Slots", reserved_slots)
        col5.metric("Maintenance Slots", maintenance_slots)
        col6.metric("Active Reservations", active_reservations)

        st.metric("Active Parking Locations", total_locations)

        st.divider()

        st.subheader("Parking Location Overview")

        connection = get_connection()

        try:

            locations_df = pd.read_sql_query("""
                SELECT
                    pl.name AS 'Parking Location',
                    pl.city AS 'City',
                    COUNT(ps.id) AS 'Total Slots',
                    SUM(CASE WHEN ps.status = 'available' THEN 1 ELSE 0 END)
                        AS 'Available',
                    SUM(CASE WHEN ps.status = 'occupied' THEN 1 ELSE 0 END)
                        AS 'Occupied',
                    SUM(CASE WHEN ps.status = 'reserved' THEN 1 ELSE 0 END)
                        AS 'Reserved',
                    SUM(CASE WHEN ps.status = 'maintenance' THEN 1 ELSE 0 END)
                        AS 'Maintenance',
                    pl.hourly_rate AS 'Hourly Rate (PKR)'
                FROM parking_locations pl
                LEFT JOIN parking_slots ps
                    ON pl.id = ps.location_id
                GROUP BY pl.id
            """, connection)

        finally:

            connection.close()

        if not locations_df.empty:

            st.dataframe(
                locations_df,
                width="stretch",
                hide_index=True
            )

        else:

            st.info("No parking locations registered yet.")

        st.divider()

        st.subheader("Parking Occupancy Analytics")

        if total_slots > 0:

            chart_data = pd.DataFrame({
                "Parking Status": [
                    "Available",
                    "Occupied",
                    "Reserved",
                    "Maintenance"
                ],
                "Number of Slots": [
                    available_slots,
                    occupied_slots,
                    reserved_slots,
                    maintenance_slots
                ]
            })

            st.bar_chart(
                chart_data.set_index("Parking Status"),
                color="#E50914"
            )

            occupancy_percentage = (
                occupied_slots / total_slots
            ) * 100

            st.write(
                f"Occupied Parking: {occupancy_percentage:.1f}%"
            )

        else:

            st.info("No parking data available.")

        st.divider()

        st.caption(
            "ParkWise 2.0 | AI-Based Smart Parking Allocation System"
        )

    except Exception as e:

        st.error(f"Dashboard Error: {e}")


# ==========================================
# 7. PARKING MANAGEMENT
# ==========================================

elif page == "Parking Management":

    show_parking_management(user)


# ==========================================
# 8. RESERVATIONS
# ==========================================

elif page == "Reservations":

    show_reservations(user)


# ==========================================
# 9. AI PREDICTIONS
# ==========================================

elif page == "AI Predictions":

    show_ai_predictions(user)


# ==========================================
# 10. SMART RECOMMENDATIONS
# ==========================================

elif page == "Smart Recommendations":

    show_smart_recommendations(user)


# ==========================================
# 11. REPORTS
# ==========================================
elif page == "Reports":
    show_reports(user)
