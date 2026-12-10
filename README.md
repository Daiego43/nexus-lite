# Nexus Lite

Nexus Lite simulates five mobile robots carrying cargo across a 20 × 12
warehouse. It includes a Python simulator and a browser dashboard for creating
missions and watching the fleet operate.

## Run locally

Use Python 3.11 or later and a current browser. From the project root, create
a virtual environment and install FastAPI and its dependencies.

```sh
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
python3 -m backend.src.visualization
```

Open [the warehouse dashboard](http://127.0.0.1:8000), choose a pickup and a
drop-off station, and create a mission. Its full ID appears in the
**Mission ID** column. The simulation advances once per second. Run one
server process so the dashboard and API share the same in-memory state.

Install the test dependencies and run the simulator and API tests.

```sh
python3 -m pip install -r requirements-dev.txt
python3 -m unittest discover -s backend/tests -v
```

## Architecture

```mermaid
flowchart LR
    Browser["Warehouse dashboard"] <-->|"HTTP status and mission actions"| Server["FastAPI and Uvicorn"]
    Server -->|"Tick every second"| Factory["Factory simulator"]
    Factory --> State["In-memory map, robots, and missions"]
```

- `backend/src/models.py` defines the map, stations, robots, missions, and their states.
- `backend/src/factory.py` advances the simulation, assigns missions, plans movement, and manages charging.
- `backend/src/visualization.py` exposes the FastAPI endpoints, serves the dashboard, and starts the simulation clock.
- `frontend/` contains the dashboard in HTML, CSS, and JavaScript.

## API

FastAPI generates [interactive documentation](http://127.0.0.1:8000/docs)
and the [OpenAPI schema](http://127.0.0.1:8000/openapi.json).

| Method and path | Request | Response |
| --- | --- | --- |
| `GET /api/state` | None | `200 OK` with the simulation second, map, robots, and missions. |
| `POST /api/missions` | JSON with `origin` (P1–P4), `destination` (D1–D2), and integer `priority` (1–3). | `201 Created` with the mission, `400 Bad Request` for an invalid station, or `422 Unprocessable Content` for an invalid payload. |
| `GET /api/missions` | Optional `status` query parameter such as `PENDING` or `IN_PROGRESS`. | `200 OK` with the matching missions, or `422 Unprocessable Content` for an unknown status. |
| `DELETE /api/missions/{mission_id}` | Mission ID in the path. | `200 OK` with the cancelled mission, `404 Not Found` for an unknown ID, or `409 Conflict` once the mission can no longer be cancelled. |
| `GET /api/robots` | None | `200 OK` with all robots, including position, status, battery, and current mission ID. |
| `GET /api/robots/{robot_id}` | Robot ID in the path. | `200 OK` with the robot, or `404 Not Found` for an unknown ID. |

### Try the API

With the server running, create a mission, list missions, and inspect the
robots from a second terminal.

```sh
curl -fsS http://127.0.0.1:8000/api/missions \
  -H 'Content-Type: application/json' \
  -d '{"origin":"P1","destination":"D2","priority":3}'
curl -fsS http://127.0.0.1:8000/api/missions
curl -fsS 'http://127.0.0.1:8000/api/missions?status=ASSIGNED'
curl -fsS http://127.0.0.1:8000/api/robots
```

The filter returns missions in the requested state at the time of the
request. Omit `status` to see every mission. Accepted values are
`PENDING`, `ASSIGNED`, `IN_PROGRESS`, `DONE`, `CANCELLED`, and `FAILED`.
To cancel a mission before pickup starts, use the `id` returned on creation
or copy it from the dashboard into the DELETE endpoint in the interactive
documentation.

## Simulation decisions

- **Assignment.** Pending missions are ordered by descending priority and
  then by creation time. For each mission, the closest idle robot with at
  least 30% battery is selected using Manhattan distance to the pickup.
  Robot ID breaks distance ties. The actual route may be longer.
- **Movement.** Robots take one orthogonal step per tick. Route planning uses
  current cell occupancy and prefers paths that avoid unrelated pickup
  stations. Robots wait when no route is open. C1 is the only cell that can
  hold two robots.
- **Drop-off.** A robot reserves its approach cell when it enters a drop-off.
  After three seconds of unloading, it uses that cell to leave the station
  and completes the mission. An idle robot can move aside when parked robots
  block every approach to a requested drop-off.
- **Charging.** Robots consume 0.5 percentage points per cell. C1 charges
  at 2 percentage points per second up to 100%. Robots reserve one of the
  two slots before travelling. Idle robots below 30% can charge, with the
  lowest batteries served first. This includes the robots below 20% and
  lets those between 20% and 30% become eligible for missions again.
- **Cancellation and faults.** Missions can be cancelled in `PENDING` or
  `ASSIGNED`. A robot that depletes its battery while travelling enters
  `ERROR`; its mission becomes `FAILED` if it can no longer complete it.

## Requirements and status

| Requirement | Current status |
| --- | --- |
| B-01 and B-07. REST API and input validation | Implemented with FastAPI. Create, list, filter and cancel missions, and query robot status. |
| B-02 and B-03. Automatic assignment and charging | Implemented and covered by simulator tests. |
| B-04 and F-04. Live updates and reconnection | The dashboard polls and retries after a connection loss. The required SSE or WebSocket transport is pending. |
| B-05 and B-06. Persistence and restart recovery | Pending. Store missions in MongoDB, write position and battery samples to InfluxDB, and define recovery for interrupted missions. |
| F-01 to F-03. Map, mission controls, and robot details | Available in the plain JavaScript dashboard. Svelte migration is pending. |
| Docker Compose and tests | Simulator and HTTP API tests are available. One-command Docker Compose startup is pending. |

## Next session

- Review whether an `IN_PROGRESS` mission should be cancellable, where its
  cargo would go, and when it would become `CANCELLED`.
- Review when a robot enters `ERROR`, when a mission becomes `FAILED`,
  and when reassignment is appropriate. Decide how to handle jobs interrupted
  by a backend restart.
- Walk through the existing dashboard before migrating it to Svelte. Start
  with the map and robot list, then move the mission form and connection state.

## Development notes

- **AI assistance.** Codex helped design and implement the Python models and
  simulator, build the local dashboard, and write and run simulation checks.
- **Time spent.** Record actual hours before submission.
