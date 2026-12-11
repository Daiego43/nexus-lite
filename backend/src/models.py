from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from uuid import uuid4


MOVE_BATTERY_COST = 0.5


def mission_time() -> datetime:
    now = datetime.now(timezone.utc)
    return now.replace(microsecond=now.microsecond // 1000 * 1000)


class RobotStatus(str, Enum):
    IDLE = "IDLE"
    TO_PICKUP = "TO_PICKUP"
    LOADING = "LOADING"
    TO_DROP = "TO_DROP"
    UNLOADING = "UNLOADING"
    TO_CHARGER = "TO_CHARGER"
    CHARGING = "CHARGING"
    ERROR = "ERROR"


class MissionStatus(str, Enum):
    PENDING = "PENDING"
    ASSIGNED = "ASSIGNED"
    IN_PROGRESS = "IN_PROGRESS"
    DONE = "DONE"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"


class StationType(str, Enum):
    PICKUP = "pickup"
    DROPOFF = "dropoff"
    CHARGER = "charger"


@dataclass(frozen=True)
class Position:
    x: int
    y: int

    def distance_to(self, destination: "Position") -> int:
        return abs(destination.x - self.x) + abs(destination.y - self.y)


@dataclass(frozen=True)
class Station:
    id: str
    type: StationType
    position: Position


@dataclass(frozen=True)
class Map:
    width: int
    height: int
    stations: tuple[Station, ...]
    charging_slots: tuple[Position, ...] = ()

    def station(self, station_id: str) -> Station:
        for station in self.stations:
            if station.id == station_id:
                return station
        raise ValueError(f"Unknown station: {station_id}")

    def neighbors(self, position: Position) -> tuple[Position, ...]:
        x, y = position.x, position.y
        return tuple(
            cell
            for cell in (Position(x + 1, y), Position(x - 1, y), Position(x, y + 1), Position(x, y - 1))
            if 0 <= cell.x < self.width and 0 <= cell.y < self.height
        )


@dataclass
class Robot:
    id: str
    position: Position
    battery: float = 100.0
    status: RobotStatus = RobotStatus.IDLE
    mission_id: str | None = None
    seconds_remaining: int = 0
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    charging_slot: Position | None = None

    def move_to(self, cell: Position) -> None:
        if self.position.distance_to(cell) != 1:
            raise ValueError("A robot can only move to an orthogonally adjacent cell")
        self.position = cell
        self.battery = max(0.0, self.battery - MOVE_BATTERY_COST)


@dataclass
class Mission:
    origin: str
    destination: str
    priority: int
    id: str = field(default_factory=lambda: str(uuid4()))
    status: MissionStatus = MissionStatus.PENDING
    robot_id: str | None = None
    created_at: datetime = field(default_factory=mission_time)
    updated_at: datetime = field(default_factory=mission_time)

    def transition_to(self, status: MissionStatus) -> None:
        self.status = status
        self.updated_at = mission_time()
