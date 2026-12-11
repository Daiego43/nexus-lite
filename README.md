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
If a database fails during a save, the simulation pauses at the last
confirmed state. REST requests that depend on persistence return HTTP 503
and the dashboard shows a disconnected state.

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
    Browser["Warehouse dashboard"] <-->|"REST mission actions and queries"| Server["FastAPI and Uvicorn"]
    Server -->|"SSE state snapshots"| Browser
    Server -->|"Tick every second"| Factory["Factory simulator"]
    Server --> Storage["Checkpoint persistence"]
    Storage --> Mongo["MongoDB: mission checkpoint"]
    Storage --> Influx["InfluxDB: robot state history"]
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

### Live updates

The dashboard opens a single SSE connection to `GET /api/events`.
The server sends the current map, robots, and missions on connection
and publishes another snapshot after each confirmed tick or mission change.
If the connection drops, the browser reconnects and receives a fresh
snapshot. The REST endpoints still handle mission creation, cancellation,
and filtered queries.

```sh
curl -N http://127.0.0.1:8000/api/events
```

## Persistence and restart

The MongoDB collection `missions` holds one checkpoint document containing
all mission records and the UTC timestamp of the matching robot batch.
Mission creation, status changes, and cancellation are saved with the
mission's UTC creation and update timestamps. Cancellation keeps a
`CANCELLED` record available for filtering.

The InfluxDB bucket `robot-telemetry` holds the `robot_state` measurement.
Each point is tagged by robot ID. Position, battery, state, mission ID,
remaining handling time, reserved charging position and simulation tick
are fields.
All five points in a batch use the same absolute UTC timestamp as `_time`.

The backend writes the robot batch first, then atomically replaces the
mission checkpoint in MongoDB. If the process stops between writes, startup
uses the batch referenced by MongoDB and skips the unreferenced batch.
On restart, the simulator resumes the saved tick with the same robot
assignments and handling timers. Time spent offline is treated as a pause.
The map and starting positions from `backend/config/factory.json` are used
when no checkpoint exists.

To try it, create a mission, wait until a robot is loading or unloading,
and stop the backend. Start it again with the same database settings. The
mission keeps its ID and continues from its saved state. To restart only
the application while keeping both databases running:

```sh
docker compose restart backend
```

To clear the local mission checkpoint and robot telemetry, stop the
application and leave the database containers running:

```sh
docker compose stop backend
scripts/flush-persistence.sh --yes
docker compose start backend
```

The script targets the local Compose databases and keeps their volumes and buckets.

## Simulation decisions

- **Assignment.** The highest-priority pending mission is assigned first,
  with the oldest mission winning ties. The closest idle robot with at
  least 30% battery is selected by Manhattan distance, with robot ID
  breaking equal-distance ties.
- **Movement.** Robots take one cell per tick, moving along X before Y
  during missions. A robot waits when its next cell is occupied. An idle
  robot can step aside for traffic, and a head-on encounter can be resolved
  with one lateral step. These local rules keep robot positions distinct
  without a route search.
- **Handling.** Loading and unloading each take three ticks. A mission
  becomes `DONE` when unloading finishes.
- **Charging.** Robots spend 0.5 percentage points per cell and recharge
  at 2 percentage points per second up to 100%. An idle robot below 20%
  reserves a slot before going to C1. Its two slots occupy distinct
  adjacent cells defined in the map configuration. A robot can approach
  its bay from the side when the other bay is occupied. When both slots
  are reserved, the remaining robots wait. The lowest batteries are
  served first.
- **Cancellation and faults.** Missions can be cancelled in `PENDING` or
  `ASSIGNED`. A robot that depletes its battery before arriving at C1
  enters `ERROR`. If it runs out during mission travel, the mission
  becomes `FAILED`. A robot reaching C1 at exactly 0% enters `CHARGING`.

## Functional requirements

### Backend

| Requirement | Status | Current behavior |
| --- | --- | --- |
| B-01. REST API | Met | Create, list, filter and cancel missions. Query the fleet or an individual robot. |
| B-02. Automatic assignment | Met | Select the highest-priority mission, then the oldest on a tie. Assign it to the closest idle robot with at least 30% battery. |
| B-03. Charging | Met | Idle robots below 20% go to C1 when one of its two slots is available. Other candidates wait. |
| B-04. Live updates | Met | SSE sends robot and mission state to the dashboard. |
| B-05. Persistence | Met | MongoDB stores missions. InfluxDB stores robot position and battery history. |
| B-06. Restart recovery | Met | The backend restores saved missions and robot state, including in-progress handling timers. |
| B-07. Robustness | Met | The API validates inputs and returns appropriate HTTP status codes for errors. |

### Frontend

For this delivery, a frontend requirement is marked as met once its
behavior is available in Svelte. The current JavaScript dashboard is a
prototype for those behaviors.

| Requirement | Status | Available in the prototype |
| --- | --- | --- |
| F-01. 2D map | Pending Svelte implementation | SVG map with stations and robots colored by state. |
| F-02. Live mission list and controls | Pending Svelte implementation | Live mission list, creation form, and cancellation controls. |
| F-03. Robot details | Pending Svelte implementation | Status, battery level, and current mission. |
| F-04. Connection status | Pending Svelte implementation | Connection indicator and automatic SSE reconnection. |

## Verification

- The delivery branch passes 15 simulator and API tests, including
  collision-free motion and simultaneous charging in separate cells.
- A Docker smoke test verified live SSE ticks, then restarted the backend
  and confirmed that a fresh connection received the saved missions.
- A restart test interrupted the simulator during unloading and verified
  that it restored the remaining handling time and completed the mission.

## Future improvements

- Review whether an `IN_PROGRESS` mission should be cancellable, where its
  cargo would go, and when it would become `CANCELLED`.
- Review when a robot enters `ERROR`, when a mission becomes `FAILED`,
  and when reassignment is appropriate.
- Before a real deployment, test routing around congestion and reserve
  enough battery for the full route and the return to a charger. The
  `enhancement/fleet-routing-and-battery` branch explores both changes.

## Development notes

- **AI assistance.** Codex helped design and implement the Python models and
  simulator, build the local dashboard, and write and run simulation checks.
- **Time spent.** 4 hours total as of December 11, 2026. 1 hour on
  December 10 and 3 hours on December 11.
