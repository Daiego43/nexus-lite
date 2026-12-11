import csv
import json
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from os import environ
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from pydantic import TypeAdapter
from pymongo import MongoClient
from pymongo.errors import PyMongoError
from pymongo.write_concern import WriteConcern

from .factory import Factory
from .models import Map, Mission, Position, Robot, RobotStatus


CHECKPOINT_ID = "factory"
MEASUREMENT = "robot_state"
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
MISSIONS = TypeAdapter(list[Mission])
LAYOUT = TypeAdapter(Map)


class PersistenceError(RuntimeError):
    pass


class RobotTelemetry:
    def __init__(self, url: str, org: str, bucket: str, token: str) -> None:
        self.url = url.rstrip("/")
        self.org = org
        self.bucket = bucket
        self.token = token

    def _post(self, path: str, params: dict[str, str], body: str, content_type: str) -> str:
        request = Request(
            f"{self.url}/api/v2/{path}?{urlencode(params)}",
            data=body.encode(),
            headers={
                "Authorization": f"Token {self.token}",
                "Content-Type": content_type,
                "Accept": "text/csv",
            },
        )
        with urlopen(request, timeout=5) as response:
            return response.read().decode()

    def write(self, factory: Factory, timestamp: datetime) -> None:
        microseconds = (timestamp - EPOCH) // timedelta(microseconds=1)
        layout = json.dumps(LAYOUT.dump_json(factory.map).decode())
        lines = []
        for robot in factory.robots.values():
            mission_id = json.dumps(robot.mission_id or "")
            slot = robot.charging_slot or Position(-1, -1)
            lines.append(
                f"{MEASUREMENT},robot_id={robot.id} "
                f"x={robot.position.x}i,y={robot.position.y}i,battery={float(robot.battery)},"
                f'status="{robot.status.value}",mission_id={mission_id},'
                f"seconds_remaining={robot.seconds_remaining}i,"
                # The routing variant uses -1 for a robot without a reserved exit.
                f"exit_x=-1i,exit_y=-1i,second={factory.second}i,"
                f"charge_x={slot.x}i,charge_y={slot.y}i,"
                f"layout={layout} {microseconds}"
            )
        self._post(
            "write", {"org": self.org, "bucket": self.bucket, "precision": "us"},
            "\n".join(lines), "text/plain; charset=utf-8",
        )

    def read(self, timestamp: datetime) -> list[dict[str, str]]:
        start = (timestamp - EPOCH) // timedelta(microseconds=1) * 1000
        query = (
            f"from(bucket: {json.dumps(self.bucket)})"
            f" |> range(start: time(v: {start}), stop: time(v: {start + 1000}))"
            f' |> filter(fn: (r) => r._measurement == "{MEASUREMENT}")'
            ' |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")'
            " |> group()"
        )
        data = self._post(
            "query", {"org": self.org},
            json.dumps({"query": query, "dialect": {"annotations": []}}), "application/json",
        )
        return list(csv.DictReader(data.splitlines()))


class FactoryPersistence:
    def __init__(self, mongo_uri: str, database: str, telemetry: RobotTelemetry) -> None:
        self.client = MongoClient(mongo_uri, tz_aware=True, timeoutMS=5000)
        self.missions = self.client[database].get_collection(
            "missions", write_concern=WriteConcern(j=True),
        )
        self.telemetry = telemetry
        self.last_timestamp = EPOCH
        self.commit_uncertain = False

    def close(self) -> None:
        self.client.close()

    def load(self) -> Factory:
        factory = Factory()
        try:
            checkpoint = self.missions.find_one({"_id": CHECKPOINT_ID})
        except PyMongoError as error:
            raise PersistenceError("Could not read the mission checkpoint from MongoDB") from error
        if checkpoint is None:
            self.save(factory)
            return factory
        try:
            timestamp = datetime.fromisoformat(checkpoint["telemetry_timestamp"])
            rows = {row["robot_id"]: row for row in self.telemetry.read(timestamp)}
            if rows.keys() != factory.robots.keys():
                raise PersistenceError("The saved checkpoint does not contain all robots")
            layouts = {row.get("layout") for row in rows.values()}
            if len(layouts) != 1:
                raise PersistenceError("The saved robots belong to different factory layouts")
            layout = layouts.pop()
            if layout:
                factory = Factory(LAYOUT.validate_json(layout))
            seconds = {int(row["second"]) for row in rows.values()}
            if len(seconds) != 1:
                raise PersistenceError("The saved robots belong to different simulation ticks")
            factory.second = seconds.pop()
            for robot_id, row in rows.items():
                charge_x = int(row.get("charge_x", "-1"))
                factory.robots[robot_id] = Robot(
                    id=robot_id,
                    position=Position(int(row["x"]), int(row["y"])),
                    battery=float(row["battery"]),
                    status=RobotStatus(row["status"]),
                    mission_id=row["mission_id"] or None,
                    seconds_remaining=int(row["seconds_remaining"]),
                    timestamp=timestamp,
                    charging_slot=Position(charge_x, int(row["charge_y"])) if charge_x >= 0 else None,
                )
            factory.missions = {
                mission.id: mission for mission in MISSIONS.validate_python(checkpoint["missions"])
            }
            factory.restore_legacy_positions()
            self.last_timestamp = timestamp
            return factory
        except OSError as error:
            raise PersistenceError("Could not read robot telemetry from InfluxDB") from error
        except (KeyError, ValueError) as error:
            raise PersistenceError("The saved factory checkpoint contains invalid data") from error

    def save(self, factory: Factory) -> None:
        if self.commit_uncertain:
            raise PersistenceError("Restart the backend to verify the last MongoDB commit")
        timestamp = max(datetime.now(timezone.utc), self.last_timestamp + timedelta(microseconds=1))
        self.last_timestamp = timestamp
        try:
            self.telemetry.write(factory, timestamp)
        except OSError as error:
            raise PersistenceError("Could not write robot telemetry to InfluxDB") from error
        try:
            self.missions.replace_one(
                {"_id": CHECKPOINT_ID},
                {
                    "telemetry_timestamp": timestamp.isoformat(),
                    "missions": [asdict(mission) for mission in factory.missions.values()],
                },
                upsert=True,
            )
        except PyMongoError as error:
            self.commit_uncertain = True
            raise PersistenceError("Could not confirm the mission checkpoint in MongoDB") from error
        for robot in factory.robots.values():
            robot.timestamp = timestamp


def persistence_from_env() -> FactoryPersistence | None:
    if environ.get("NEXUS_IN_MEMORY") == "1":
        return None
    return FactoryPersistence(
        environ.get("NEXUS_MONGO_URI", "mongodb://127.0.0.1:27017"),
        environ.get("NEXUS_MONGO_DATABASE", "nexus"),
        RobotTelemetry(
            environ.get("NEXUS_INFLUX_URL", "http://127.0.0.1:8086"),
            environ.get("NEXUS_INFLUX_ORG", "nexus"),
            environ.get("NEXUS_INFLUX_BUCKET", "robot-telemetry"),
            environ.get("NEXUS_INFLUX_TOKEN", "nexus-local-token"),
        ),
    )
