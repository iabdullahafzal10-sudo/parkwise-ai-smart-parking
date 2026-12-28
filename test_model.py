import joblib
import pandas as pd
from pathlib import Path


MODEL_PATH = Path(__file__).resolve().parent / "models" / "parkwise_model.pkl"
model = joblib.load(MODEL_PATH)

# Known training category example (from the Birmingham benchmark dataset used to train the model).
# This is a model smoke test only; it does not claim local validation/accuracy for Lahore locations.
known_category_data = pd.DataFrame([{
    "SystemCodeNumber": "BHMBCCMKT01",
    "Capacity": 500,
    "Occupancy": 250,
    "OccupancyRate": 0.50,
    "Hour": 10,
    "DayOfWeek": 1,   # Monday=0 ... Sunday=6
    "Month": 12,
    "IsWeekend": 0,
    "PreviousOccupancy": 245,
    "OccupancyChange": 5,
    "TimeDifferenceMinutes": 10
}])

# Unseen category example: the model's OneHotEncoder uses handle_unknown='ignore',
# so this runs but is treated as an unseen benchmark category (generic fallback behavior).
unseen_category_data = known_category_data.copy()
unseen_category_data["SystemCodeNumber"] = "LAHORE_DEMO_UNKNOWN"

known_prediction = model.predict(known_category_data)
unseen_prediction = model.predict(unseen_category_data)

print("Model smoke test (no accuracy claim; Birmingham benchmark-trained model)")
print("Known training category: BHMBCCMKT01")
print("Current Occupancy:", 250)
print("Predicted Next Occupancy (known category):", round(float(known_prediction[0]), 2))
print("Unseen category example: LAHORE_DEMO_UNKNOWN")
print("Predicted Next Occupancy (unseen category fallback):", round(float(unseen_prediction[0]), 2))
