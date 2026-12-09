# OdoSense

Fleet mileage intelligence for cab owners. OdoSense lines up each vehicle's odometer against its GPS trips and fuel fills, flags the gap that trips cannot explain, and says why in plain language.

## The problem

Cab owners keep two records that never meet: the odometer on the vehicle and the GPS trips the driver app logged. When the odometer climbs faster than GPS says it should, the gap is private trips, a faulty device, or fuel claimed for distance that was never driven.

## Stack

Python, FastAPI, SQLAlchemy, SQLite, XGBoost, React, TypeScript, Vite.

## Status

Day 1 of a 10-day build. The backend starts, the schema exists and the tests pass. Detection, the dashboard and the GenAI layer are still to come.

## Run it

```
cd backend
pip install -r requirements.txt
python -m pytest
uvicorn app.main:app --reload
```

```
cd frontend
npm install
npm run dev
```

The frontend runs on http://localhost:5173 and proxies to the backend on port 8000.
