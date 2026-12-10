# Nexus Lite

Nexus Lite simulates five mobile robots carrying cargo across a 20 × 12
warehouse. It includes a Python simulator and a browser dashboard for creating
missions and watching the fleet operate.

## Run locally

Use Python 3.10 or later and a current browser. The simulator and local web
server use the Python standard library.

```sh
python3 -m backend.src.visualization
```

Open [the warehouse dashboard](http://127.0.0.1:8000), choose a pickup and a
drop-off station, and create a mission. The simulation advances once per
second. Robot positions and missions live in memory for the lifetime of the
server process.

Run the simulator tests from the project root.

```sh
python3 -m unittest discover -s backend/tests -v
```

## Architecture

```mermaid
flowchart LR
    Browser["Warehouse dashboard"] <-->|"HTTP status and mission actions"| Server["Local Python HTTP server"]
    Server -->|"Tick every second"| Factory["Factory simulator"]
    Factory --> State["In-memory map, robots, and missions"]
```

- `backend/src/models.py` defines the map, stations, robots, missions, and their states.
- `backend/src/factory.py` advances the simulation, assigns missions, plans movement, and manages charging.
- `backend/src/visualization.py` runs the simulation clock, serves the dashboard, and exposes the HTTP endpoints.
- `frontend/` contains the dashboard in HTML, CSS, and JavaScript.

## API

| Method and path | Request | Response |
| --- | --- | --- |
| `GET /api/state` | None | `200 OK` with the simulation second, map, robots, and missions. |
| `POST /api/missions` | JSON with `origin` (P1–P4), `destination` (D1–D2), and integer `priority` (1–3). | `201 Created` with the mission ID, or `400 Bad Request` for invalid input. |
| `DELETE /api/missions/{id}` | Mission ID in the path. | `200 OK` for a cancellation, `404 Not Found` for an unknown ID, or `409 Conflict` once the mission can no longer be cancelled. |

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
| B-01 and B-07. REST API and input validation | Mission creation and cancellation, robot and mission snapshots, and basic HTTP errors are implemented. Mission filtering by status is pending. |
| B-02 and B-03. Automatic assignment and charging | Implemented and covered by simulator tests. |
| B-04 and F-04. Live updates and reconnection | The dashboard polls and retries after a connection loss. The required SSE or WebSocket transport is pending. |
| B-05 and B-06. Persistence and restart recovery | Pending. Store missions in MongoDB, write position and battery samples to InfluxDB, and define recovery for interrupted missions. |
| F-01 to F-03. Map, mission controls, and robot details | Available in the plain JavaScript dashboard. Svelte migration is pending. |
| Docker Compose and tests | Simulator tests are available. One-command Docker Compose startup and an automated HTTP API test are pending. |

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
