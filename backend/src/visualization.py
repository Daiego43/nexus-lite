import argparse
import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import TypeVar

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .factory import Factory
from .models import Map, Mission, MissionStatus, Robot
from .persistence import FactoryPersistence, PersistenceError, persistence_from_env


FRONTEND = Path(__file__).resolve().parents[2] / "frontend"
logger = logging.getLogger(__name__)
Result = TypeVar("Result")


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

    @classmethod
    def from_factory(cls, factory: Factory) -> "FactorySnapshot":
        return cls(factory.second, factory.map, list(factory.robots.values()), list(factory.missions.values()))


class FactoryRuntime:
    def __init__(self, factory: Factory, persistence: FactoryPersistence | None) -> None:
        self.factory = factory
        self.persistence = persistence
        self.lock = asyncio.Lock()
        self.persistence_error: PersistenceError | None = None
        self.changed = asyncio.Event()

    def notify_change(self) -> None:
        previous = self.changed
        self.changed = asyncio.Event()
        previous.set()

    async def commit(self, candidate: Factory) -> None:
        assert self.persistence is not None
        try:
            await asyncio.to_thread(self.persistence.save, candidate)
        except PersistenceError as error:
            self.persistence_error = error
            self.notify_change()
            raise
        self.factory = candidate
        self.persistence_error = None
        self.notify_change()

    async def apply(self, operation: Callable[[Factory], Result]) -> Result:
        async with self.lock:
            if self.persistence is None:
                result = operation(self.factory)
                self.notify_change()
                return result
            candidate = deepcopy(self.factory)
            result = operation(candidate)
            write = asyncio.create_task(self.commit(candidate))
            try:
                await asyncio.shield(write)
            except asyncio.CancelledError:
                await write
                raise
            return result


async def simulate(runtime: FactoryRuntime, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=1)
        except TimeoutError:
            try:
                await runtime.apply(Factory.tick)
            except PersistenceError:
                logger.exception("Could not save simulation tick")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    persistence = persistence_from_env()
    try:
        factory = await asyncio.to_thread(persistence.load) if persistence else Factory()
        runtime = FactoryRuntime(factory, persistence)
        app.state.runtime = runtime
        stop = asyncio.Event()
        simulation = asyncio.create_task(simulate(runtime, stop))
        try:
            yield
        finally:
            stop.set()
            await simulation
    finally:
        if persistence is not None:
            await asyncio.to_thread(persistence.close)


app = FastAPI(title="Nexus Lite", lifespan=lifespan)


def read_factory(request: Request) -> Factory:
    runtime: FactoryRuntime = request.app.state.runtime
    if runtime.persistence_error is not None:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, detail=str(runtime.persistence_error))
    return runtime.factory


@app.get("/api/events", response_class=StreamingResponse)
async def stream_events(request: Request) -> StreamingResponse:
    runtime: FactoryRuntime = request.app.state.runtime

    async def events() -> AsyncIterator[str]:
        while True:
            changed = runtime.changed
            if runtime.persistence_error:
                yield "event: unavailable\ndata: {}\n\n"
            else:
                snapshot = FactorySnapshot.from_factory(runtime.factory)
                yield f"event: state\ndata: {json.dumps(jsonable_encoder(snapshot))}\n\n"
            while not changed.is_set():
                try:
                    await asyncio.wait_for(changed.wait(), timeout=15)
                except TimeoutError:
                    yield ": heartbeat\n\n"

    return StreamingResponse(
        events(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/missions")
async def list_missions(request: Request, status: MissionStatus | None = None) -> list[Mission]:
    factory = read_factory(request)
    return [
        mission for mission in factory.missions.values()
        if status is None or mission.status == status
    ]


@app.post("/api/missions", status_code=HTTPStatus.CREATED)
async def create_mission(request: Request, new_mission: CreateMission) -> Mission:
    runtime: FactoryRuntime = request.app.state.runtime
    try:
        return await runtime.apply(
            lambda factory: factory.create_mission(
                new_mission.origin, new_mission.destination, new_mission.priority,
            ),
        )
    except ValueError as error:
        raise HTTPException(HTTPStatus.BAD_REQUEST, detail=str(error)) from error
    except PersistenceError as error:
        logger.exception("Could not save new mission")
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, detail="Could not save mission") from error


@app.delete("/api/missions/{mission_id}")
async def cancel_mission(request: Request, mission_id: str) -> Mission:
    runtime: FactoryRuntime = request.app.state.runtime
    try:
        return await runtime.apply(lambda factory: factory.cancel_mission(mission_id))
    except KeyError as error:
        raise HTTPException(HTTPStatus.NOT_FOUND, detail="Unknown mission") from error
    except ValueError as error:
        raise HTTPException(HTTPStatus.CONFLICT, detail=str(error)) from error
    except PersistenceError as error:
        logger.exception("Could not save mission cancellation")
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, detail="Could not save cancellation") from error


@app.get("/api/robots")
async def list_robots(request: Request) -> list[Robot]:
    factory = read_factory(request)
    return list(factory.robots.values())


@app.get("/api/robots/{robot_id}")
async def get_robot(request: Request, robot_id: str) -> Robot:
    factory = read_factory(request)
    try:
        return factory.robots[robot_id]
    except KeyError as error:
        raise HTTPException(HTTPStatus.NOT_FOUND, detail="Unknown robot") from error


app.mount("/", StaticFiles(directory=FRONTEND, html=True), name="dashboard")


def main() -> None:
    parser = argparse.ArgumentParser(description="Local Nexus Lite visualization")
    parser.add_argument("--port", type=int, default=8000)
    options = parser.parse_args()
    uvicorn.run(app, host="127.0.0.1", port=options.port, timeout_graceful_shutdown=3)


if __name__ == "__main__":
    main()
