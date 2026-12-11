from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from pydantic import TypeAdapter

from .models import Map, Mission, MissionStatus, Position, Robot, RobotStatus, StationType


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
        self._charger = self.map.station("C1").position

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
        reserved = sum(
            robot.status in (RobotStatus.TO_CHARGER, RobotStatus.CHARGING)
            for robot in self.robots.values()
        )
        candidates = sorted(
            (robot for robot in self.robots.values()
             if robot.status == RobotStatus.IDLE and robot.battery < self.charging_threshold),
            key=lambda robot: (robot.battery, robot.id),
        )
        for robot in candidates[:max(0, self.charger_capacity - reserved)]:
            robot.status = RobotStatus.CHARGING if robot.position == self._charger else RobotStatus.TO_CHARGER

    def _update_robot(self, robot: Robot) -> None:
        match robot.status:
            case RobotStatus.IDLE | RobotStatus.ERROR:
                return
            case RobotStatus.CHARGING:
                robot.battery = min(100.0, robot.battery + 2.0)
                if robot.battery == 100.0:
                    self._release_robot(robot)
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

    @staticmethod
    def _move_toward(robot: Robot, goal: Position) -> bool:
        if robot.position == goal:
            return True
        if robot.battery == 0.0:
            return False

        x, y = robot.position.x, robot.position.y
        if x != goal.x:
            x += 1 if x < goal.x else -1
        else:
            y += 1 if y < goal.y else -1
        robot.move_to(Position(x, y))
        return robot.position == goal

    def _start_pickup(self, robot: Robot, mission: Mission) -> None:
        robot.status = RobotStatus.LOADING
        robot.seconds_remaining = self.handling_seconds
        mission.transition_to(MissionStatus.IN_PROGRESS)

    def _release_robot(self, robot: Robot) -> None:
        robot.status = RobotStatus.IDLE
        robot.mission_id = None
        robot.seconds_remaining = 0
