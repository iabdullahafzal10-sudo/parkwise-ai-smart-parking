import logging
import math
from pathlib import Path

import joblib
import pandas as pd
import streamlit as st

from modules.auth import require_roles


logger = logging.getLogger(__name__)

# Resolve model path relative to the project root with exact case.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
MODEL_PATH = PROJECT_ROOT / "models" / "parkwise_model.pkl"

DAY_OF_WEEK_OPTIONS = {
    "Monday": 0,
    "Tuesday": 1,
    "Wednesday": 2,
    "Thursday": 3,
    "Friday": 4,
    "Saturday": 5,
    "Sunday": 6,
}


class AIPredictionError(Exception):
    """Safe, user-displayable AI prediction error."""


class ModelLoadError(AIPredictionError):
    """Raised when the trained prediction model cannot be loaded."""


def resolve_model_path(model_path=None):
    """Return an absolute Path to the model artifact."""

    return Path(model_path).resolve() if model_path is not None else MODEL_PATH


@st.cache_resource(max_entries=2, show_spinner=False)
def _load_cached_model(resolved_path_str):
    """Load and cache the serialized scikit-learn pipeline once per model path."""

    return joblib.load(resolved_path_str)


def load_prediction_model(model_path=None):
    """Safely load the cached AI prediction model without crashing the app."""

    resolved_path = resolve_model_path(model_path)

    if not resolved_path.is_file():
        logger.error("AI prediction model file not found: %s", resolved_path)
        raise ModelLoadError(
            f"AI prediction model file was not found at '{resolved_path.name}'."
        )

    try:
        model = _load_cached_model(str(resolved_path))
    except Exception as exc:
        logger.exception("Failed to load AI prediction model from %s", resolved_path)
        raise ModelLoadError(
            "Unable to load the AI prediction model. Check the model artifact and environment."
        ) from exc

    if not hasattr(model, "predict"):
        logger.error("Loaded artifact at %s does not expose predict()", resolved_path)
        raise ModelLoadError("Loaded AI prediction artifact is invalid.")

    return model


def _validate_finite_number(value, label):
    """Ensure value is a finite real number (excluding booleans)."""

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AIPredictionError(f"{label} must be a valid number.")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise AIPredictionError(f"{label} must be a finite number.")
    return numeric


def resolve_day_of_week(day):
    """Map weekday name or integer (Monday=0 .. Sunday=6) to an integer index."""

    if isinstance(day, str):
        normalized = day.strip().title()
        if normalized in DAY_OF_WEEK_OPTIONS:
            return DAY_OF_WEEK_OPTIONS[normalized]
        raise AIPredictionError(
            "Day of Week must be a valid weekday from Monday to Sunday."
        )

    if isinstance(day, bool) or not isinstance(day, int):
        raise AIPredictionError("Day of Week must be an integer from 0 (Monday) to 6 (Sunday).")

    if not (0 <= day <= 6):
        raise AIPredictionError("Day of Week must be between 0 (Monday) and 6 (Sunday).")

    return day


def validate_and_build_features(
    location,
    capacity,
    occupancy,
    previous,
    time_difference,
    hour,
    day,
    month,
):
    """Validate prediction inputs and construct the 11-column feature DataFrame."""

    if not isinstance(location, str) or not location.strip():
        raise AIPredictionError("Parking Location Code is required.")
    clean_location = location.strip()

    cap_val = _validate_finite_number(capacity, "Total Capacity")
    occ_val = _validate_finite_number(occupancy, "Current Occupancy")
    prev_val = _validate_finite_number(previous, "Previous Occupancy")
    td_val = _validate_finite_number(time_difference, "Time Difference (Minutes)")

    if cap_val < 1:
        raise AIPredictionError("Total Capacity must be at least 1.")
    if occ_val < 0 or prev_val < 0:
        raise AIPredictionError("Occupancy values cannot be negative.")
    if occ_val > cap_val or prev_val > cap_val:
        raise AIPredictionError("Occupancy cannot exceed parking capacity.")
    if td_val < 1:
        raise AIPredictionError("Time Difference (Minutes) must be at least 1.")

    if isinstance(hour, bool) or not isinstance(hour, int) or not (0 <= hour <= 23):
        raise AIPredictionError("Hour must be an integer between 0 and 23.")

    day_index = resolve_day_of_week(day)

    if isinstance(month, bool) or not isinstance(month, int) or not (1 <= month <= 12):
        raise AIPredictionError("Month must be an integer between 1 and 12.")

    return pd.DataFrame([{
        "SystemCodeNumber": clean_location,
        "Capacity": capacity if isinstance(capacity, int) else cap_val,
        "Occupancy": occupancy if isinstance(occupancy, int) else occ_val,
        "Hour": hour,
        "DayOfWeek": day_index,
        "Month": month,
        "IsWeekend": int(day_index >= 5),
        "OccupancyRate": occ_val / cap_val,
        "PreviousOccupancy": previous if isinstance(previous, int) else prev_val,
        "OccupancyChange": occ_val - prev_val,
        "TimeDifferenceMinutes": time_difference if isinstance(time_difference, int) else td_val,
    }])


def predict_occupancy(
    model,
    location,
    capacity,
    occupancy,
    previous,
    time_difference,
    hour,
    day,
    month,
):
    """Run safe model inference and return both raw and capacity-bounded results."""

    if model is None or not hasattr(model, "predict"):
        raise AIPredictionError("AI prediction model is not available.")

    features = validate_and_build_features(
        location=location,
        capacity=capacity,
        occupancy=occupancy,
        previous=previous,
        time_difference=time_difference,
        hour=hour,
        day=day,
        month=month,
    )

    try:
        predictions = model.predict(features)
    except Exception as exc:
        logger.exception("AI occupancy prediction failed")
        raise AIPredictionError(
            "Unable to generate a prediction for the supplied inputs."
        ) from exc

    if predictions is None or len(predictions) == 0:
        raise AIPredictionError("Model returned an empty prediction.")

    try:
        raw_prediction = float(predictions[0])
    except (TypeError, ValueError) as exc:
        raise AIPredictionError("Model returned a non-numeric prediction.") from exc

    if not math.isfinite(raw_prediction):
        raise AIPredictionError("Model produced an invalid non-finite prediction.")

    cap_val = float(capacity)
    bounded_prediction = max(0.0, min(cap_val, raw_prediction))
    available_spaces = max(0, int(round(cap_val)) - int(round(bounded_prediction)))

    return {
        "raw_prediction": raw_prediction,
        "predicted_occupancy": bounded_prediction,
        "was_clamped": raw_prediction != bounded_prediction,
        "available_spaces": available_spaces,
        "features": features,
    }


def show_ai_predictions(current_user):

    if not require_roles(current_user, "driver", "owner", "admin"):
        return

    st.title("AI Parking Predictions")
    st.caption(
        "Random Forest occupancy simulator using historical benchmark codes "
        "(e.g. BHMBCCMKT01); not calibrated for live Lahore parking lots."
    )
    st.info(
        "Historical benchmark-based simulator only: trained on Birmingham parking data, "
        "not calibrated or validated for Lahore parking locations. "
        "Predictions are decision-support estimates and must not be presented as "
        "locally validated forecasts."
    )

    st.divider()

    try:
        model = load_prediction_model()
    except ModelLoadError as error:
        st.error(str(error))
        return

    st.success("AI Model Loaded Successfully")

    st.subheader("Predict Next Parking Occupancy")

    with st.form("prediction_form"):

        col1, col2 = st.columns(2)

        with col1:
            location = st.text_input(
                "Parking Location Code",
                value="BHMBCCMST01"
            )

            capacity = st.number_input(
                "Total Capacity",
                min_value=1,
                value=500,
                step=1
            )

            occupancy = st.number_input(
                "Current Occupancy",
                min_value=0,
                value=250,
                step=1
            )

            previous = st.number_input(
                "Previous Occupancy",
                min_value=0,
                value=245,
                step=1
            )

            time_difference = st.number_input(
                "Time Difference (Minutes)",
                min_value=1,
                value=10,
                step=1
            )

        with col2:
            hour = st.slider("Hour", 0, 23, 10)
            day_name = st.selectbox(
                "Day of Week",
                options=list(DAY_OF_WEEK_OPTIONS.keys()),
                index=1,
                help="Monday = 0 through Sunday = 6."
            )
            month = st.slider("Month", 1, 12, 12)

        submitted = st.form_submit_button(
            "Predict Occupancy"
        )

    if submitted:

        try:
            result = predict_occupancy(
                model=model,
                location=location,
                capacity=capacity,
                occupancy=occupancy,
                previous=previous,
                time_difference=time_difference,
                hour=hour,
                day=day_name,
                month=month,
            )
        except AIPredictionError as error:
            st.error(str(error))
            return

        prediction = result["predicted_occupancy"]
        available = result["available_spaces"]

        st.divider()

        col1, col2 = st.columns(2)

        col1.metric(
            "Current Occupancy",
            f"{occupancy} Vehicles"
        )

        col2.metric(
            "Predicted Occupancy",
            f"{prediction:.0f} Vehicles"
        )

        st.metric(
            "Predicted Available Spaces",
            available
        )

        st.progress(
            min(1.0, prediction / capacity)
        )

        if result["was_clamped"]:
            st.caption(
                f"Diagnostic note: raw model output ({result['raw_prediction']:.2f}) "
                f"was bounded to valid capacity range [0, {capacity}]."
            )
