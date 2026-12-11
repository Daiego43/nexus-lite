from dataclasses import dataclass, replace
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
    charging_threshold = 20.0
    handling_seconds = 3

    def __init__(self, layout: Map | None = None) -> None:
        config = FACTORY_CONFIG.validate_json(CONFIG_PATH.read_bytes())
        self.map = layout if layout is not None else config.map
        self.robots = {
            robot_id: Robot(robot_id, position) for robot_id, position in config.robots.items()
        }
        self.missions: dict[str, Mission] = {}
        self.second = 0
        self._stations = {station.position for station in self.map.stations}
        charger = self.map.station("C1").position
        if not self.map.charging_slots:
            # Older checkpoints stored one coordinate for the entire charger.
            neighbors = set(self.map.neighbors(charger)) - self._stations
            second = next(
                (cell for cell in config.map.charging_slots if cell in neighbors),
                min(neighbors, key=lambda cell: (cell.x, cell.y)),
            )
            self.map = replace(self.map, charging_slots=(charger, second))
        bays = set(self.map.charging_slots)
        if len(self.map.charging_slots) != self.charger_capacity or len(bays) != self.charger_capacity or (
            charger not in bays or not bays <= {charger, *self.map.neighbors(charger)}
            or (bays - {charger}) & self._stations
        ):
            raise ValueError("C1 requires two distinct charging cells")
        if len({robot.position for robot in self.robots.values()}) != len(self.robots):
            raise ValueError("Initial robot cells must be distinct")

    def restore_legacy_positions(self) -> None:
        # Older saves can have several robots in one cell. Keep a handling
        # robot in place and let any displaced robot approach its station again.
        occupied = {robot.position for robot in self.robots.values()}
        placed = set()
        processing = (RobotStatus.LOADING, RobotStatus.UNLOADING)
        for robot in sorted(self.robots.values(), key=lambda entry: (entry.status not in processing, entry.id)):
            if robot.position in placed:
                free = (
                    Position(x, y)
                    for y in range(self.map.height)
                    for x in range(self.map.width)
                    if Position(x, y) not in occupied
                )
                robot.position = min(free, key=robot.position.distance_to)
                occupied.add(robot.position)
                if robot.status in processing:
                    robot.seconds_remaining = 0
                    if robot.status == RobotStatus.LOADING:
                        robot.status = RobotStatus.TO_PICKUP
                        mission = self.missions[robot.mission_id]
                        mission.transition_to(MissionStatus.ASSIGNED)
                    else:
                        robot.status = RobotStatus.TO_DROP
            placed.add(robot.position)

        free_bays = set(self.map.charging_slots)
        active = (RobotStatus.TO_CHARGER, RobotStatus.CHARGING)
        for robot in sorted(
            (entry for entry in self.robots.values() if entry.status in active),
            key=lambda entry: (entry.charging_slot is None, entry.position not in free_bays, entry.id),
        ):
            if robot.charging_slot not in free_bays:
                robot.charging_slot = min(
                    free_bays, key=lambda cell: (robot.position.distance_to(cell), cell.x, cell.y),
                )
            free_bays.remove(robot.charging_slot)
            robot.status = RobotStatus.CHARGING if robot.position == robot.charging_slot else RobotStatus.TO_CHARGER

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
        yielded = self._yield_head_on()
        for robot in self.robots.values():
            if robot.id not in yielded:
                self._update_robot(robot)
        self._assign_missions()
        self._send_to_charge()
        timestamp = datetime.now(timezone.utc)
        for robot in self.robots.values():
            robot.timestamp = timestamp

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
            mission.transition_to(MissionStatus.ASSIGNED)
            if robot.position == origin:
                self._start_pickup(robot, mission)

    def _send_to_charge(self) -> None:
        reserved = {robot.charging_slot for robot in self.robots.values()}
        unavailable = {robot.position for robot in self.robots.values() if robot.status == RobotStatus.ERROR}
        free = set(self.map.charging_slots) - reserved - unavailable
        candidates = sorted(
            (robot for robot in self.robots.values()
             if robot.status == RobotStatus.IDLE and robot.battery < self.charging_threshold),
            key=lambda robot: (robot.battery, robot.id),
        )
        for robot in candidates:
            if not free:
                break
            robot.charging_slot = min(
                free, key=lambda cell: (robot.position.distance_to(cell), cell.x, cell.y),
            )
            free.remove(robot.charging_slot)
            robot.status = RobotStatus.CHARGING if robot.position == robot.charging_slot else RobotStatus.TO_CHARGER

    def _update_robot(self, robot: Robot) -> None:
        match robot.status:
            case RobotStatus.IDLE:
                self._yield_cell(robot)
            case RobotStatus.ERROR:
                return
            case RobotStatus.CHARGING:
                robot.battery = min(100.0, robot.battery + 2.0)
                if robot.battery == 100.0:
                    self._release_robot(robot)
            case RobotStatus.TO_CHARGER:
                assert robot.charging_slot is not None
                if self._move_toward(robot, robot.charging_slot):
                    robot.status = RobotStatus.CHARGING
                elif robot.battery == 0.0:
                    self._release_robot(robot)
                    robot.status = RobotStatus.ERROR
            case _:
                self._update_mission(robot)

    def _update_mission(self, robot: Robot) -> None:
        assert robot.mission_id is not None
        mission = self.missions[robot.mission_id]
        if robot.status in (RobotStatus.TO_PICKUP, RobotStatus.TO_DROP):
            picking_up = robot.status == RobotStatus.TO_PICKUP
            station_id = mission.origin if picking_up else mission.destination
            arrived = self._move_toward(robot, self.map.station(station_id).position)
            if robot.battery == 0.0:
                mission.transition_to(MissionStatus.FAILED)
                self._release_robot(robot)
                robot.status = RobotStatus.ERROR
            elif arrived and picking_up:
                self._start_pickup(robot, mission)
            elif arrived:
                robot.status = RobotStatus.UNLOADING
                robot.seconds_remaining = self.handling_seconds
            return

        robot.seconds_remaining = max(0, robot.seconds_remaining - 1)
        if robot.seconds_remaining:
            return
        if robot.status == RobotStatus.LOADING:
            robot.status = RobotStatus.TO_DROP
        else:
            mission.transition_to(MissionStatus.DONE)
            self._release_robot(robot)

    def _move_toward(self, robot: Robot, goal: Position) -> bool:
        if robot.position == goal:
            return True
        if robot.battery == 0.0:
            return False

        step = self._desired_step(robot)
        assert step is not None
        if any(other.position == step for other in self.robots.values()):
            return False
        robot.move_to(step)
        return robot.position == goal

    @staticmethod
    def _next_step(position: Position, goal: Position, *, vertical_first: bool = False) -> Position:
        x, y = position.x, position.y
        if y != goal.y and (vertical_first or x == goal.x):
            y += 1 if y < goal.y else -1
        elif x != goal.x:
            x += 1 if x < goal.x else -1
        return Position(x, y)

    def _desired_step(self, robot: Robot) -> Position | None:
        if robot.status in (RobotStatus.TO_PICKUP, RobotStatus.TO_DROP):
            mission = self.missions[robot.mission_id]
            station = mission.origin if robot.status == RobotStatus.TO_PICKUP else mission.destination
            return self._next_step(robot.position, self.map.station(station).position)
        if robot.status == RobotStatus.TO_CHARGER and robot.charging_slot is not None:
            return self._charging_step(robot, robot.charging_slot)
        return None

    def _charging_step(self, robot: Robot, goal: Position) -> Position:
        first, second = self.map.charging_slots
        vertical_bays = first.x == second.x
        step = self._next_step(robot.position, goal, vertical_first=vertical_bays)
        occupied = {other.position for other in self.robots.values()}
        if step in self.map.charging_slots and step != goal and step in occupied:
            # Approach the assigned bay from the side when its neighbor is occupied.
            reserved = {other.charging_slot for other in self.robots.values()}
            for cell in self.map.neighbors(robot.position):
                sideways = cell.y == robot.position.y if vertical_bays else cell.x == robot.position.x
                if sideways and cell not in occupied and cell not in reserved:
                    return cell
        return step

    def _yield_head_on(self) -> set[str]:
        moved: set[str] = set()
        occupied = {robot.position: robot for robot in self.robots.values()}
        for robot in self.robots.values():
            other = occupied.get(self._desired_step(robot))
            if other is None or robot.id >= other.id or {robot.id, other.id} & moved:
                continue
            if self._desired_step(other) != robot.position:
                continue
            for yielding, approaching in ((other, robot), (robot, other)):
                if self._step_aside(yielding, {approaching.position}, side_only=True):
                    moved.add(yielding.id)
                    break
        return moved

    def _yield_cell(self, robot: Robot) -> None:
        approaches = {
            other.position for other in self.robots.values()
            if self._desired_step(other) == robot.position
        }
        if approaches:
            self._step_aside(robot, approaches)

    def _step_aside(self, robot: Robot, approaches: set[Position], side_only: bool = False) -> bool:
        if robot.battery <= MOVE_BATTERY_COST:
            return False

        def in_lane(cell: Position) -> bool:
            return any(cell.x == approach.x or cell.y == approach.y for approach in approaches)

        occupied = {other.position for other in self.robots.values()}
        reserved = {other.charging_slot for other in self.robots.values()}
        free = [
            cell for cell in self.map.neighbors(robot.position)
            if cell not in occupied and cell not in reserved and (not side_only or not in_lane(cell))
        ]
        if free:
            cell = min(free, key=lambda point: (
                point in self._stations or point in self.map.charging_slots,
                in_lane(point),
            ))
            robot.move_to(cell)
            return True
        return False

    def _start_pickup(self, robot: Robot, mission: Mission) -> None:
        robot.status = RobotStatus.LOADING
        robot.seconds_remaining = self.handling_seconds
        mission.transition_to(MissionStatus.IN_PROGRESS)

    def _release_robot(self, robot: Robot) -> None:
        robot.status = RobotStatus.IDLE
        robot.mission_id = None
        robot.seconds_remaining = 0
        robot.charging_slot = None
