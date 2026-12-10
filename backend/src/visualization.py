import argparse
import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .factory import Factory
from .models import Map, Mission, MissionStatus, Robot


FRONTEND = Path(__file__).resolve().parents[2] / "frontend"


class CreateMission(BaseModel):
    origin: str
    destination: str
    priority: int = Field(strict=True, ge=1, le=3)


@dataclass
class FactorySnapshot:
    second: int
    map: Map
    robots: list[Robot]
    missions: list[Mission]


async def simulate(factory: Factory) -> None:
    while True:
        await asyncio.sleep(1)
        factory.tick()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    factory = Factory()
    app.state.factory = factory
    # Ticks and request handlers run on the same event loop.
    simulation = asyncio.create_task(simulate(factory))
    try:
        yield
    finally:
        simulation.cancel()
        with suppress(asyncio.CancelledError):
            await simulation


app = FastAPI(title="Nexus Lite", lifespan=lifespan)


@app.get("/api/state")
async def get_state(request: Request, response: Response) -> FactorySnapshot:
    factory: Factory = request.app.state.factory
    response.headers["Cache-Control"] = "no-store"
    return FactorySnapshot(
        second=factory.second,
        map=factory.map,
        robots=list(factory.robots.values()),
        missions=list(factory.missions.values()),
    )


@app.get("/api/missions")
async def list_missions(request: Request, status: MissionStatus | None = None) -> list[Mission]:
    factory: Factory = request.app.state.factory
    return [
        mission for mission in factory.missions.values()
        if status is None or mission.status == status
    ]


@app.post("/api/missions", status_code=HTTPStatus.CREATED)
async def create_mission(request: Request, new_mission: CreateMission) -> Mission:
    factory: Factory = request.app.state.factory
    try:
        return factory.create_mission(new_mission.origin, new_mission.destination, new_mission.priority)
    except ValueError as error:
        raise HTTPException(HTTPStatus.BAD_REQUEST, detail=str(error)) from error


@app.delete("/api/missions/{mission_id}")
async def cancel_mission(request: Request, mission_id: str) -> Mission:
    factory: Factory = request.app.state.factory
    try:
        return factory.cancel_mission(mission_id)
    except KeyError as error:
        raise HTTPException(HTTPStatus.NOT_FOUND, detail="Unknown mission") from error
    except ValueError as error:
        raise HTTPException(HTTPStatus.CONFLICT, detail=str(error)) from error


@app.get("/api/robots")
async def list_robots(request: Request) -> list[Robot]:
    factory: Factory = request.app.state.factory
    return list(factory.robots.values())


@app.get("/api/robots/{robot_id}")
async def get_robot(request: Request, robot_id: str) -> Robot:
    factory: Factory = request.app.state.factory
    try:
        return factory.robots[robot_id]
    except KeyError as error:
        raise HTTPException(HTTPStatus.NOT_FOUND, detail="Unknown robot") from error


app.mount("/", StaticFiles(directory=FRONTEND, html=True), name="dashboard")


def main() -> None:
    parser = argparse.ArgumentParser(description="Local Nexus Lite visualization")
    parser.add_argument("--port", type=int, default=8000)
    options = parser.parse_args()
    uvicorn.run(app, host="127.0.0.1", port=options.port)


if __name__ == "__main__":
    main()
