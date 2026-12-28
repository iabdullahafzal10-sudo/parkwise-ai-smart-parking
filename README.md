# ParkWise 2.0 — AI-Based Smart Parking Platform

ParkWise is an academic smart-parking application built with Streamlit, SQLite, and a scikit-learn occupancy prediction model. It brings parking availability, reservations, location management, analytics, and route-aware recommendations into one web interface.

> **Model limitation:** The bundled occupancy model uses a Birmingham parking benchmark dataset. The project explicitly describes its predictions as a simulator and does not claim that they are calibrated or validated for Lahore parking locations.

## Project overview

The application supports three account roles—driver, parking owner, and Super Admin—and persists parking, vehicle, and reservation records in a local SQLite database. Its prediction and recommendation tools complement the reservation and parking-management workflows.

## Problem statement

Drivers need a practical way to find available parking and understand likely occupancy, while parking operators need tools to manage locations, spaces, and bookings. ParkWise explores how a single application can support those workflows and provide model-based occupancy estimates.

## Objectives

- Provide a dashboard for parking capacity, slot status, reservations, and location activity.
- Support role-based access, parking-location management, and vehicle registration.
- Create and manage reservations while preserving slot and reservation consistency.
- Demonstrate occupancy prediction with a pre-trained machine-learning pipeline.
- Rank parking options and display route-oriented recommendations.

## Key features

- Role-aware sign-in and public driver/owner registration.
- Parking dashboard with slot, location, and reservation summaries.
- Parking-location and slot management for owners and administrators.
- Reservation creation, status transitions, and reservation-integrity auditing.
- Occupancy predictions from the bundled model, with input validation and capacity-bounded display values.
- Parking recommendations with Balanced, Near Destination, and Cheapest preferences.
- Road-distance and route requests through the public OSRM service, with geographic-distance helpers in the routing module.
- Analytics and administrator reports.

## Technologies

- Python 3.12 (the setup below uses Python 3.12)
- Streamlit
- SQLite
- pandas and NumPy
- scikit-learn and joblib
- Matplotlib and Seaborn
- Folium, streamlit-folium, and PyDeck
- Requests and the public OSRM routing service

Install the exact dependency ranges from [`requirements.txt`](requirements.txt).

## AI and machine-learning model

The application loads `models/parkwise_model.pkl` as a serialized scikit-learn prediction pipeline. The UI identifies it as a Random Forest occupancy simulator. Its input features include a benchmark location code, capacity, current and previous occupancy, occupancy rate and change, time interval, hour, weekday, month, and weekend indicator.

The model smoke test exercises both a known Birmingham benchmark code and an unseen-category example. Unseen categories are accepted by the example pipeline, but this behavior is not evidence of local accuracy. The displayed occupancy is bounded to the entered capacity; predictions should be treated as decision-support estimates, not locally validated forecasts.

The model artifact is approximately 299.5 MB and is stored with Git LFS. Clone with Git LFS installed and enabled to fetch the actual model file.

## System architecture

```text
Browser
  └── Streamlit UI (app.py)
        ├── Modules: authentication, dashboards, parking, reservations,
        │            analytics, reports, predictions, recommendations
        ├── SQLite database (database/db.py)
        │     └── schema initialization, migrations, constraints and triggers
        ├── Serialized scikit-learn model (models/parkwise_model.pkl)
        └── OSRM public API (road-distance and route requests)
```

## Project structure

```text
ParkWise/
├── app.py
├── requirements.txt
├── test_model.py
├── database/
│   ├── db.py
│   ├── create_super_admin.py
│   └── seed.py
├── models/
│   └── parkwise_model.pkl
├── modules/
│   ├── ai_predictions.py
│   ├── analytics.py
│   ├── auth.py
│   ├── dashboard.py
│   ├── parking_management.py
│   ├── reports.py
│   ├── reservation_service.py
│   ├── reservations.py
│   ├── routing.py
│   └── smart_recommendations.py
└── tests/
    ├── test_ai_predictions.py
    ├── test_analytics.py
    ├── test_auth.py
    ├── test_parking_management.py
    ├── test_reservations.py
    └── test_routing_and_recommendations.py
```

## Installation and setup (Windows)

1. Install Python 3.12 and Git. Install and initialize [Git LFS](https://git-lfs.com/) before cloning so the model artifact is downloaded.
2. Clone the repository and enter the project directory:

   ```powershell
   git lfs install
   git clone https://github.com/iabdullahafzal10-sudo/parkwise-ai-smart-parking.git
   cd parkwise-ai-smart-parking
   ```

3. Create and activate a virtual environment, then install dependencies:

   ```powershell
   py -3.12 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   python -m pip install --upgrade pip
   python -m pip install -r requirements.txt
   ```

4. Initialize a local database:

   ```powershell
   python -c "from database.db import initialize_db; initialize_db()"
   ```

   The database is created locally and is intentionally not tracked by Git.

5. Optional: populate sample accounts and parking data:

   ```powershell
   python -m database.seed
   ```

   The seed command prompts for a password (minimum 8 characters) and uses it for the sample accounts. It only inserts sample data into an empty users table. Sample account emails defined by the seed script are `admin@parkwise.com`, `owner@parkwise.com`, `driver@parkwise.com`, and `ali@parkwise.com`. No default password is committed.

   To create only a Super Admin account instead, run `python -m database.create_super_admin` and follow its prompts. Do not use both provisioning paths on the same database unless that is intentional; the sample seed skips databases that already contain users.

## Run the application

From the project directory with the virtual environment activated:

```powershell
streamlit run app.py
```

Streamlit prints the local URL to open in a browser. Create a Driver or Parking Owner account in the sign-up screen, or use one of the local setup paths above for administrative access.

## Tests and model smoke test

Run the unit tests:

```powershell
python -m unittest discover -s tests -v
```

Load the bundled model and exercise the known/unseen benchmark examples:

```powershell
python test_model.py
```

The model smoke test checks that inference runs; it does not measure accuracy or local performance.

## Screenshots

No screenshots are currently included in the repository. Add verified application screenshots here when available.

## Future enhancements

Potential future work (not currently claimed as implemented):

- Integrate live parking sensors or another verified real-time occupancy source.
- Collect representative local data and evaluate or retrain the prediction model for Lahore.
- Add deployment guidance for production hosting, database backups, and operational monitoring.
- Add documented screenshots and a repeatable demonstration dataset.

## Academic project and credits

- Project: ParkWise 2.0 — AI-Based Smart Parking Platform
- Academic affiliation shown in the application: Lahore Garrison University
- The existing project source does not identify project authors or team members; no individual credits have been inferred.
