# Nexus Lite

Nexus Lite simulates five mobile robots carrying cargo across a 20 × 12
warehouse. It includes a Python simulator and a browser dashboard for creating
missions and watching the fleet operate.

## Run locally

Use Docker Compose and a current browser. From the project root, build and
start the dashboard, backend, and databases together.

```sh
docker compose up --build -d --wait
```

Open [the warehouse dashboard](http://127.0.0.1:8000), choose a pickup and a
drop-off station, and create a mission. Its full ID appears in the
**Mission ID** column. The simulation advances once per second. Run one
server process because it owns the simulation and publishes committed snapshots.
FastAPI serves the dashboard and the API from the same `backend` service.
Compose waits for MongoDB and InfluxDB to be healthy before starting it.
MongoDB and InfluxDB store their files in the Docker volumes `mongo_data`
and `influx_data`, respectively.
Set `NEXUS_PORT` when running Compose to change the published dashboard port.
If a database fails while the simulator is
running, the backend pauses the simulation and returns HTTP 503 when it
cannot serve current state or save a change.
To develop outside the application container, start only the databases with
`docker compose up -d --wait mongodb influxdb`. Use Python 3.11 or later,
install `requirements.txt`, and run `python3 -m backend.src.visualization`.
Stop the Compose `backend` service before running a separate backend.

To run the simulator and API tests locally, install the test dependencies.
The API tests explicitly use the in-memory mode (`NEXUS_IN_MEMORY=1`).

```sh
python3 -m pip install -r requirements-dev.txt
python3 -m unittest discover -s backend/tests -v
```

## Architecture

```mermaid
flowchart LR
    Browser["Warehouse dashboard"] <-->|"HTTP status and mission actions"| Server["FastAPI and Uvicorn"]
    Server -->|"Tick every second"| Factory["Factory simulator"]
    Factory --> Mongo["MongoDB: mission checkpoint"]
    Factory --> Influx["InfluxDB: robot state history"]
```

- `backend/src/models.py` defines the map, stations, robots, missions, and their states.
- `backend/src/factory.py` advances the simulation, assigns missions, plans movement, and manages charging.
- `backend/config/factory.json` defines the initial grid, stations and robot positions. A saved checkpoint takes precedence when the backend restarts.
- `backend/src/visualization.py` exposes the FastAPI endpoints, serves the dashboard, and starts the simulation clock.
- `backend/src/persistence.py` saves mission checkpoints and robot samples, and restores the factory on startup.
- `frontend/` contains the dashboard in HTML, CSS, and JavaScript.

## API

FastAPI generates [interactive documentation](http://127.0.0.1:8000/docs)
and the [OpenAPI schema](http://127.0.0.1:8000/openapi.json).

| Method and path | Request | Response |
| --- | --- | --- |
| `GET /api/events` | None | SSE stream with the simulation second, map, robots, and missions. |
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

## Persistence and restart

The MongoDB collection `missions` holds one checkpoint document containing
all mission records and the UTC timestamp of the matching robot batch.
Mission creation, status changes, and cancellation are saved with the
mission's UTC creation and update timestamps. Cancellation keeps a
`CANCELLED` record available for filtering.

The InfluxDB bucket `robot-telemetry` holds the `robot_state` measurement.
Each point is tagged by robot ID. Position, battery, state, mission ID,
remaining handling time, reserved exit and simulation tick are fields.
All five points in a batch use the same absolute UTC timestamp as `_time`.

The backend writes the robot batch first, then atomically replaces the
mission checkpoint in MongoDB. If the process stops between writes, startup
uses the batch referenced by MongoDB and skips the unreferenced batch.
On restart, the simulator resumes the saved tick with the same robot
assignments and handling timers. Time spent offline is treated as a pause.

To try it, create a mission, wait until a robot is loading or unloading,
and stop the backend. Start it again with the same database settings. The
mission keeps its ID and continues from its saved state.

To clear the local mission checkpoint and robot telemetry, stop the
application and leave the database containers running:

```sh
docker compose stop backend
scripts/flush-persistence.sh --yes
docker compose start backend
```

The script targets the local Compose databases and keeps their volumes and buckets.

## Simulation decisions

- **Assignment.** Pending missions are ordered by descending priority and
  then by creation time. For each mission, the closest idle robot with at
  least 30% battery and enough range to reach the pickup, deliver, clear
  the dock and reach C1 is selected using Manhattan distance to the pickup.
  Robot ID breaks distance ties. The battery budget uses planned routes,
  with station geometry for future legs and current occupancy for the next
  leg when the robot is about to move.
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
  two slots before travelling. Idle robots below 30% can charge, and a
  pending mission can also trigger a charge above that threshold if no idle
  robot has enough battery for the route. Among candidates that can reach
  C1, the lowest batteries are served first. Robots wait when a detour
  would exceed their remaining budget.
- **Cancellation and faults.** Missions can be cancelled in `PENDING` or
  `ASSIGNED`. A robot that depletes its battery while travelling enters
  `ERROR`; its mission becomes `FAILED` if it can no longer complete it.
  If an unexpected loss of battery leaves the robot with just enough to
  clear the drop-off after unloading, the mission becomes `DONE` and the
  robot enters `ERROR`. A robot that reaches C1 exactly at 0% enters
  `CHARGING`.

## Requirements and status

| Requirement | Current status |
| --- | --- |
| B-01 and B-07. REST API and input validation | Implemented with FastAPI. Create, list, filter and cancel missions, and query robot status. |
| B-02 and B-03. Automatic assignment and charging | Implemented and covered by simulator tests. |
| B-04 and F-04. Live updates and reconnection | SSE publishes the latest committed state. The browser reconnects automatically and receives a fresh snapshot. |
| B-05 and B-06. Persistence and restart recovery | Implemented with MongoDB mission checkpoints and InfluxDB robot samples. |
| F-01 to F-03. Map, mission controls, and robot details | Available in the plain JavaScript dashboard. Svelte migration is pending. |
| Docker Compose and tests | Compose starts the dashboard, backend, and both databases. Simulator and HTTP API tests are available. |

## Next session

- Review whether an `IN_PROGRESS` mission should be cancellable, where its
  cargo would go, and when it would become `CANCELLED`.
- Review when a robot enters `ERROR`, when a mission becomes `FAILED`,
  and when reassignment is appropriate.
- Walk through the existing dashboard before migrating it to Svelte. Start
  with the map and robot list, then move the mission form and connection state.

## Development notes

- **AI assistance.** Codex helped design and implement the Python models and
  simulator, build the local dashboard, and write and run simulation checks.
- **Time spent.** Record actual hours before submission.
