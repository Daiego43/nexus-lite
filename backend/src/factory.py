from collections import deque

from .models import Map, Mission, MissionStatus, Position, Robot, RobotStatus, Station, StationType


class Factory:
    map = Map(
        width=20,
        height=12,
        stations=(
            Station("P1", StationType.PICKUP, Position(17, 0)),
            Station("P2", StationType.PICKUP, Position(12, 6)),
            Station("P3", StationType.PICKUP, Position(7, 0)),
            Station("P4", StationType.PICKUP, Position(6, 0)),
            Station("D1", StationType.DROPOFF, Position(2, 7)),
            Station("D2", StationType.DROPOFF, Position(19, 7)),
            Station("C1", StationType.CHARGER, Position(13, 8)),
        ),
    )
    charger_capacity = 2
    minimum_mission_battery = 30.0
    handling_seconds = 3

    def __init__(self) -> None:
        positions = ((14, 10), (19, 5), (11, 0), (16, 8), (0, 5))
        self.robots = {
            f"R{i}": Robot(f"R{i}", Position(x, y))
            for i, (x, y) in enumerate(positions, start=1)
        }
        self.missions: dict[str, Mission] = {}
        self.second = 0
        self._charger = self.map.station("C1").position
        self._pickups = {
            station.position for station in self.map.stations if station.type == StationType.PICKUP
        }
        self._dropoffs = {
            station.position for station in self.map.stations if station.type == StationType.DROPOFF
        }
        self._dropoff_exits: dict[str, Position] = {}

    def create_mission(self, origin: str, destination: str, priority: int) -> Mission:
        if self.map.station(origin).type != StationType.PICKUP:
            raise ValueError("Origin must be a pickup station")
        if self.map.station(destination).type != StationType.DROPOFF:
            raise ValueError("Destination must be a drop-off station")
        if type(priority) is not int or not 1 <= priority <= 3:
            raise ValueError("Priority must be an integer between 1 and 3")

        mission = Mission(origin, destination, priority)
        self.missions[mission.id] = mission
        return mission

    def cancel_mission(self, mission_id: str) -> Mission:
        mission = self.missions[mission_id]
        if mission.status not in (MissionStatus.PENDING, MissionStatus.ASSIGNED):
            raise ValueError("Missions can only be cancelled before pickup starts")
        if mission.robot_id is not None:
            self._release_robot(self.robots[mission.robot_id])
        mission.status = MissionStatus.CANCELLED
        return mission

    def tick(self) -> None:
        """Advance one simulated second without waiting for the clock."""
        self.second += 1
        for robot in self.robots.values():
            self._update_robot(robot)
        self._assign_missions()
        self._send_to_charge()

    def _assign_missions(self) -> None:
        pending = sorted(
            (mission for mission in self.missions.values() if mission.status == MissionStatus.PENDING),
            key=lambda mission: (-mission.priority, mission.created_at),
        )
        available = [
            robot for robot in self.robots.values()
            if robot.status == RobotStatus.IDLE and robot.battery >= self.minimum_mission_battery
        ]
        for mission in pending:
            if not available:
                break
            origin = self.map.station(mission.origin).position
            robot = min(
                available,
                key=lambda candidate: (candidate.position.distance_to(origin), candidate.id),
            )
            available.remove(robot)
            robot.mission_id = mission.id
            robot.status = RobotStatus.TO_PICKUP
            mission.robot_id = robot.id
            mission.status = MissionStatus.ASSIGNED
            if robot.position == origin:
                self._start_pickup(robot, mission)

    def _send_to_charge(self) -> None:
        reserved = sum(
            robot.status in (RobotStatus.TO_CHARGER, RobotStatus.CHARGING)
            for robot in self.robots.values()
        )
        candidates = sorted(
            (
                robot for robot in self.robots.values()
                if robot.status == RobotStatus.IDLE and robot.battery < self.minimum_mission_battery
            ),
            key=lambda robot: (robot.battery, robot.id),
        )
        for robot in candidates[: max(0, self.charger_capacity - reserved)]:
            robot.status = RobotStatus.CHARGING if robot.position == self._charger else RobotStatus.TO_CHARGER

    def _update_robot(self, robot: Robot) -> None:
        match robot.status:
            case RobotStatus.IDLE:
                self._clear_dropoff_access(robot)
            case RobotStatus.ERROR:
                return
            case RobotStatus.CHARGING:
                if robot.battery == 100.0:
                    self._leave_station(robot)
                else:
                    robot.battery = min(100.0, robot.battery + 2.0)
            case RobotStatus.TO_CHARGER:
                if self._move_toward(robot, self._charger):
                    robot.status = RobotStatus.CHARGING
                elif robot.battery == 0.0:
                    robot.status = RobotStatus.ERROR
            case _:
                self._update_mission(robot)

    def _update_mission(self, robot: Robot) -> None:
        assert robot.mission_id is not None
        mission = self.missions[robot.mission_id]
        if robot.status in (RobotStatus.TO_PICKUP, RobotStatus.TO_DROP):
            picking_up = robot.status == RobotStatus.TO_PICKUP
            station_id = mission.origin if picking_up else mission.destination
            goal = self.map.station(station_id).position
            previous = robot.position
            if not picking_up and previous.distance_to(goal) == 1 and robot.battery < 1.0:
                # Save enough battery for the step needed to clear the dock.
                self._fail_mission(robot, mission)
                return
            arrived = self._move_toward(robot, goal)
            if robot.battery == 0.0:
                self._fail_mission(robot, mission)
            elif arrived and not picking_up:
                # The approach cell stays clear so the robot can leave after unloading.
                self._dropoff_exits[robot.id] = previous
                robot.status = RobotStatus.UNLOADING
                robot.seconds_remaining = self.handling_seconds
            elif arrived:
                self._start_pickup(robot, mission)
            return

        if robot.seconds_remaining:
            robot.seconds_remaining -= 1
            if robot.seconds_remaining == 0 and robot.status == RobotStatus.LOADING:
                robot.status = RobotStatus.TO_DROP
            return
        if self._leave_station(robot):
            mission.status = MissionStatus.DONE

    def _fail_mission(self, robot: Robot, mission: Mission) -> None:
        mission.status = MissionStatus.FAILED
        self._release_robot(robot)
        robot.status = RobotStatus.ERROR

    def _clear_dropoff_access(self, robot: Robot) -> None:
        if robot.battery <= 0.5:
            return
        occupied = {other.position for other in self.robots.values()}
        for incoming in self.robots.values():
            if incoming.status != RobotStatus.TO_DROP or incoming.mission_id is None:
                continue
            goal = self.map.station(self.missions[incoming.mission_id].destination).position
            access = set(self.map.neighbors(goal))
            if goal in occupied or incoming.position in access or robot.position not in access:
                continue
            if not access.issubset(occupied):
                continue
            blocked = self._blocked_cells(robot) | access | self._pickups
            for cell in self.map.neighbors(robot.position):
                if cell not in blocked:
                    robot.move_to(cell)
                    return

    def _blocked_cells(self, robot: Robot, goal: Position | None = None) -> set[Position]:
        # Use the positions after any moves already made this tick. Two robots
        # can follow one another into vacated cells, but cannot swap occupied cells.
        blocked = {other.position for other in self.robots.values() if other.id != robot.id}
        if (
            goal == self._charger and robot.status == RobotStatus.TO_CHARGER
            and sum(other.position == self._charger for other in self.robots.values()) < self.charger_capacity
        ):
            blocked.discard(self._charger)
        blocked.update(cell for owner, cell in self._dropoff_exits.items() if owner != robot.id)
        blocked.update(station for station in self._dropoffs | {self._charger} if station != goal)
        return blocked

    def _move_toward(self, robot: Robot, goal: Position) -> bool:
        if robot.position == goal:
            return True
        if robot.battery == 0.0:
            return False

        blocked = self._blocked_cells(robot, goal)
        if goal in blocked:
            return False
        next_cell = self._find_step(robot.position, goal, blocked | (self._pickups - {goal}))
        if next_cell is None:
            next_cell = self._find_step(robot.position, goal, blocked)
        if next_cell is not None:
            robot.move_to(next_cell)
        return robot.position == goal

    def _find_step(self, start: Position, goal: Position, blocked: set[Position]) -> Position | None:
        first_neighbors = [cell for cell in self.map.neighbors(start) if cell not in blocked]
        queue = deque((cell, cell) for cell in first_neighbors)
        visited = {start, *first_neighbors}
        while queue:
            cell, first_step = queue.popleft()
            if cell == goal:
                return first_step
            for neighbor in self.map.neighbors(cell):
                if neighbor not in blocked and neighbor not in visited:
                    visited.add(neighbor)
                    queue.append((neighbor, first_step))
        return None

    def _leave_station(self, robot: Robot) -> bool:
        blocked = self._blocked_cells(robot)
        reserved = self._dropoff_exits.get(robot.id)
        neighbors = [cell for cell in self.map.neighbors(robot.position) if cell not in blocked]
        if not neighbors:
            return False
        if reserved is not None and reserved in neighbors:
            cell = reserved
        else:
            cell = min(neighbors, key=lambda cell: cell in self._pickups)
        robot.move_to(cell)
        self._dropoff_exits.pop(robot.id, None)
        self._release_robot(robot)
        if robot.battery == 0.0:
            robot.status = RobotStatus.ERROR
        return True

    def _start_pickup(self, robot: Robot, mission: Mission) -> None:
        robot.status = RobotStatus.LOADING
        robot.seconds_remaining = self.handling_seconds
        mission.status = MissionStatus.IN_PROGRESS

    def _release_robot(self, robot: Robot) -> None:
        robot.status = RobotStatus.IDLE
        robot.mission_id = None
        robot.seconds_remaining = 0
