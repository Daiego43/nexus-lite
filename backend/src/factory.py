from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from pydantic import TypeAdapter

from .models import MOVE_BATTERY_COST, Map, Mission, MissionStatus, Position, Robot, RobotStatus, StationType


@dataclass(frozen=True)
class FactoryConfig:
    map: Map
    robots: dict[str, Position]


CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "factory.json"
FACTORY_CONFIG = TypeAdapter(FactoryConfig)


class Factory:
    charger_capacity = 2
    minimum_mission_battery = 30.0
    handling_seconds = 3

    def __init__(self, layout: Map | None = None) -> None:
        config = FACTORY_CONFIG.validate_json(CONFIG_PATH.read_bytes())
        self.map = layout if layout is not None else config.map
        self.robots = {
            robot_id: Robot(robot_id, position) for robot_id, position in config.robots.items()
        }
        self.missions: dict[str, Mission] = {}
        self.second = 0
        self.dropoff_exits: dict[str, Position] = {}

        self._charger = self.map.station("C1").position
        self._pickups = {
            station.position for station in self.map.stations if station.type == StationType.PICKUP
        }
        self._dropoffs = {
            station.position for station in self.map.stations if station.type == StationType.DROPOFF
        }

    def create_mission(self, origin: str, destination: str, priority: int) -> Mission:
        if self.map.station(origin).type != StationType.PICKUP:
            raise ValueError("Origin must be a pickup station")
        if self.map.station(destination).type != StationType.DROPOFF:
            raise ValueError("Destination must be a drop-off station")
        if type(priority) is not int or not 1 <= priority <= 3:
            raise ValueError("Priority must be an integer between 1 and 3")

        mission = Mission(origin, destination, priority)
        mission.updated_at = mission.created_at
        self.missions[mission.id] = mission
        return mission

    def cancel_mission(self, mission_id: str) -> Mission:
        mission = self.missions[mission_id]
        if mission.status not in (MissionStatus.PENDING, MissionStatus.ASSIGNED):
            raise ValueError("Missions can only be cancelled before pickup starts")
        if mission.robot_id is not None:
            robot = self.robots[mission.robot_id]
            self._release_robot(robot)
            robot.timestamp = datetime.now(timezone.utc)
        mission.transition_to(MissionStatus.CANCELLED)
        return mission

    def tick(self) -> None:
        """Advance one simulated second without waiting for the clock."""
        self.second += 1
        for robot in self.robots.values():
            self._update_robot(robot)
        self._send_to_charge(self._assign_missions())
        timestamp = datetime.now(timezone.utc)
        for robot in self.robots.values():
            robot.timestamp = timestamp

    def _assign_missions(self) -> set[str]:
        pending = sorted(
            (mission for mission in self.missions.values() if mission.status == MissionStatus.PENDING),
            key=lambda mission: (-mission.priority, mission.created_at),
        )
        available = [robot for robot in self.robots.values() if robot.status == RobotStatus.IDLE]
        needs_charge: set[str] = set()
        for mission in pending:
            if not available:
                break
            origin = self.map.station(mission.origin).position
            destination = self.map.station(mission.destination).position
            delivery = self._route(origin, destination, self._station_blocks(destination))
            if delivery is None:
                continue
            after_pickup = self._delivery_steps(origin, delivery)
            if after_pickup is None:
                continue
            rejected: set[str] = set()
            for robot in sorted(
                available,
                key=lambda candidate: (candidate.position.distance_to(origin), candidate.id),
            ):
                pickup = self._route(robot.position, origin, self._blocked_cells(robot, origin))
                if pickup is None:
                    continue
                required = max(self.minimum_mission_battery, (len(pickup) + after_pickup) * MOVE_BATTERY_COST)
                if robot.battery < required:
                    if robot.battery < 100.0:
                        rejected.add(robot.id)
                    continue
                available.remove(robot)
                robot.mission_id = mission.id
                robot.status = RobotStatus.TO_PICKUP
                mission.robot_id = robot.id
                mission.transition_to(MissionStatus.ASSIGNED)
                if robot.position == origin:
                    self._start_pickup(robot, mission)
                break
            else:
                needs_charge.update(rejected)
        return needs_charge

    def _send_to_charge(self, needs_charge: set[str]) -> None:
        reserved = sum(
            robot.status in (RobotStatus.TO_CHARGER, RobotStatus.CHARGING)
            for robot in self.robots.values()
        )
        candidates = sorted(
            (
                robot for robot in self.robots.values()
                if robot.status == RobotStatus.IDLE
                and (robot.battery < self.minimum_mission_battery or robot.id in needs_charge)
            ),
            key=lambda robot: (robot.battery, robot.id),
        )
        for robot in candidates:
            if reserved >= self.charger_capacity:
                break
            route = self._route(robot.position, self._charger, self._blocked_cells(robot, self._charger))
            if route is None or len(route) * MOVE_BATTERY_COST > robot.battery:
                continue
            robot.status = RobotStatus.CHARGING if robot.position == self._charger else RobotStatus.TO_CHARGER
            reserved += 1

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
                route = self._route(robot.position, self._charger, self._blocked_cells(robot, self._charger))
                if route is not None and len(route) * MOVE_BATTERY_COST <= robot.battery:
                    if route:
                        robot.move_to(route[0])
                if robot.position == self._charger:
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
            if robot.battery == 0.0:
                self._fail_mission(robot, mission)
                return
            route = self._route(previous, goal, self._blocked_cells(robot, goal))
            if route is None:
                return
            if picking_up:
                destination = self.map.station(mission.destination).position
                delivery = self._route(goal, destination, self._station_blocks(destination))
                remaining = self._delivery_steps(goal, delivery) if delivery else None
                remaining = len(route) + remaining if remaining is not None else None
            else:
                remaining = self._delivery_steps(previous, route)
            if remaining is None or remaining * MOVE_BATTERY_COST > robot.battery:
                return
            if route:
                robot.move_to(route[0])
            if robot.position == goal and not picking_up:
                # The approach cell stays clear so the robot can leave after unloading.
                self.dropoff_exits[robot.id] = previous
                robot.status = RobotStatus.UNLOADING
                robot.seconds_remaining = self.handling_seconds
            elif robot.position == goal:
                self._start_pickup(robot, mission)
            return

        if robot.seconds_remaining:
            robot.seconds_remaining -= 1
            if robot.seconds_remaining == 0 and robot.status == RobotStatus.LOADING:
                robot.status = RobotStatus.TO_DROP
            return
        if self._leave_station(robot):
            mission.transition_to(MissionStatus.DONE)

    def _fail_mission(self, robot: Robot, mission: Mission) -> None:
        mission.transition_to(MissionStatus.FAILED)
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
                if cell in blocked:
                    continue
                charge_route = self._route(cell, self._charger, self._station_blocks(self._charger))
                if charge_route is not None and (
                    (1 + len(charge_route)) * MOVE_BATTERY_COST <= robot.battery
                ):
                    robot.move_to(cell)
                    return

    def _blocked_cells(self, robot: Robot, goal: Position | None = None) -> set[Position]:
        # Use the positions after any moves already made this tick. Two robots
        # can follow one another into vacated cells, but cannot swap occupied cells.
        blocked = {other.position for other in self.robots.values() if other.id != robot.id}
        if (
            goal == self._charger
            and sum(other.position == self._charger for other in self.robots.values()) < self.charger_capacity
        ):
            blocked.discard(self._charger)
        blocked.update(cell for owner, cell in self.dropoff_exits.items() if owner != robot.id)
        blocked.update(self._station_blocks(goal))
        return blocked

    def _station_blocks(self, goal: Position | None) -> set[Position]:
        return (self._dropoffs | {self._charger}) - {goal}

    def _delivery_steps(self, start: Position, route: list[Position]) -> int | None:
        if not route:
            return None
        exit_cell = route[-2] if len(route) > 1 else start
        charge_route = self._route(exit_cell, self._charger, self._station_blocks(self._charger))
        if charge_route is None:
            return None
        return len(route) + 1 + len(charge_route)

    def _route(self, start: Position, goal: Position, blocked: set[Position]) -> list[Position] | None:
        if start == goal:
            return []
        if goal in blocked:
            return None
        return self._find_route(start, goal, blocked | (self._pickups - {goal})) or self._find_route(
            start, goal, blocked,
        )

    def _find_route(self, start: Position, goal: Position, blocked: set[Position]) -> list[Position] | None:
        queue = deque([start])
        previous = {start: start}
        while queue:
            cell = queue.popleft()
            if cell == goal:
                route = []
                while cell != start:
                    route.append(cell)
                    cell = previous[cell]
                return route[::-1]
            for neighbor in self.map.neighbors(cell):
                if neighbor not in blocked and neighbor not in previous:
                    previous[neighbor] = cell
                    queue.append(neighbor)
        return None

    def _leave_station(self, robot: Robot) -> bool:
        blocked = self._blocked_cells(robot)
        reserved = self.dropoff_exits.get(robot.id)
        neighbors = [cell for cell in self.map.neighbors(robot.position) if cell not in blocked]
        if not neighbors:
            return False
        if reserved is not None and reserved in neighbors:
            cell = reserved
        else:
            cell = min(neighbors, key=lambda cell: cell in self._pickups)
        robot.move_to(cell)
        self.dropoff_exits.pop(robot.id, None)
        self._release_robot(robot)
        if robot.battery == 0.0:
            robot.status = RobotStatus.ERROR
        return True

    def _start_pickup(self, robot: Robot, mission: Mission) -> None:
        robot.status = RobotStatus.LOADING
        robot.seconds_remaining = self.handling_seconds
        mission.transition_to(MissionStatus.IN_PROGRESS)

    def _release_robot(self, robot: Robot) -> None:
        robot.status = RobotStatus.IDLE
        robot.mission_id = None
        robot.seconds_remaining = 0
