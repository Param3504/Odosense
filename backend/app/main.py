from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware

from app.db import init_db
from app.services.action_refusals import validation_detail
from app.routers import conflicts, decisions, energy, fleet, flags, matches, prices, readings, rebuild, settings, sources, summary, trips, unknown_plates, uploads, vehicles, rejection_dismissals, time_meaning


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(title="OdoSense", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.exception_handler(RequestValidationError)
def validation_refused(_, exc: RequestValidationError):
    return JSONResponse(status_code=422, content={"detail": validation_detail(exc.errors())})


app.include_router(uploads.router)
app.include_router(sources.router)
app.include_router(vehicles.router)
app.include_router(matches.router)
app.include_router(prices.router)
app.include_router(readings.router)
app.include_router(trips.router)
app.include_router(rebuild.router)
app.include_router(energy.router)
app.include_router(flags.router)
app.include_router(settings.router)
app.include_router(fleet.router)
app.include_router(summary.router)
app.include_router(decisions.router)
app.include_router(conflicts.router)
app.include_router(unknown_plates.router)
app.include_router(rejection_dismissals.router)
app.include_router(time_meaning.router)


@app.get("/health")
def health():
    return {"status": "ok", "service": "odosense", "version": app.version}
