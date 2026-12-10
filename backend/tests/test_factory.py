import unittest
from collections import Counter
from datetime import timedelta

from backend.src.factory import Factory
from backend.src.models import MissionStatus, Position, RobotStatus


class FactoryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.factory = Factory()

    def test_assigns_the_oldest_highest_priority_mission_to_the_closest_eligible_robot(self) -> None:
        robots = self.factory.robots
        robots["R1"].position = Position(16, 0)
        robots["R1"].battery = 29.5
        robots["R2"].position = Position(13, 0)
        robots["R2"].battery = 30.0
        robots["R3"].position = Position(10, 0)
        robots["R4"].status = RobotStatus.ERROR
        robots["R5"].status = RobotStatus.ERROR

        low_priority = self.factory.create_mission("P1", "D1", 1)
        newer = self.factory.create_mission("P1", "D1", 3)
        older = self.factory.create_mission("P1", "D2", 3)
        newer.created_at = low_priority.created_at + timedelta(seconds=2)
        older.created_at = low_priority.created_at + timedelta(seconds=1)

        self.factory.tick()

        self.assertEqual(older.status, MissionStatus.ASSIGNED)
        self.assertEqual(older.robot_id, "R2")
        self.assertEqual(newer.robot_id, "R3")
        self.assertEqual(low_priority.status, MissionStatus.PENDING)

    def test_completes_the_mission_at_one_cell_per_second(self) -> None:
        robot = self.factory.robots["R1"]
        robot.position = Position(17, 1)
        mission = self.factory.create_mission("P1", "D2", 3)
        self.factory.tick()
        self.assertEqual(mission.status, MissionStatus.ASSIGNED)
        self.factory.tick()
        self.assertEqual(robot.position, Position(17, 0))
        self.assertEqual(robot.battery, 99.5)
        self.assertEqual(mission.status, MissionStatus.IN_PROGRESS)
        self.assertEqual(robot.status, RobotStatus.LOADING)

        for _ in range(2):
            self.factory.tick()
        self.assertEqual(robot.status, RobotStatus.LOADING)
        self.factory.tick()
        self.assertEqual(robot.status, RobotStatus.TO_DROP)
        self.assertEqual(robot.position, Position(17, 0))

        for _ in range(9):
            previous = robot.position
            self.factory.tick()
            self.assertEqual(previous.distance_to(robot.position), 1)
        self.assertEqual(robot.position, Position(19, 7))
        self.assertEqual(robot.battery, 95.0)
        self.assertEqual(robot.status, RobotStatus.UNLOADING)

        for _ in range(3):
            self.factory.tick()
            self.assertEqual(mission.status, MissionStatus.IN_PROGRESS)
            self.assertEqual(robot.position, Position(19, 7))
        self.factory.tick()
        self.assertEqual(mission.status, MissionStatus.DONE)
        self.assertEqual(robot.position.distance_to(Position(19, 7)), 1)
        self.assertEqual(robot.battery, 94.5)
        self.assertEqual(robot.status, RobotStatus.IDLE)
        self.assertIsNone(robot.mission_id)

    def test_reserves_two_charging_slots_and_makes_the_third_robot_wait(self) -> None:
        first, second, third = (self.factory.robots[id] for id in ("R1", "R2", "R3"))
        charger = self.factory.map.station("C1").position
        first.position = charger
        second.position = Position(13, 7)
        third.position = Position(12, 8)
        first.battery, second.battery, third.battery = 10.0, 15.0, 19.0

        self.factory.tick()
        self.assertEqual(first.status, RobotStatus.CHARGING)
        self.assertEqual(second.status, RobotStatus.TO_CHARGER)
        self.assertEqual(third.status, RobotStatus.IDLE)

        self.factory.tick()
        self.assertEqual(first.battery, 12.0)
        self.assertEqual(second.position, charger)
        self.assertEqual(second.status, RobotStatus.CHARGING)
        self.assertEqual(third.status, RobotStatus.IDLE)
        first.battery = 99.0
        self.factory.tick()
        self.assertEqual(first.battery, 100.0)
        self.assertEqual(first.position, charger)
        self.factory.tick()
        self.assertEqual(first.status, RobotStatus.IDLE)
        self.assertEqual(first.position.distance_to(charger), 1)
        self.assertEqual(third.status, RobotStatus.TO_CHARGER)

    def test_routes_around_an_unrelated_pickup_station(self) -> None:
        robot = self.factory.robots["R1"]
        robot.position = Position(5, 0)
        other_pickup = self.factory.map.station("P4").position
        mission = self.factory.create_mission("P3", "D1", 3)

        self.factory.tick()
        for _ in range(4):
            self.factory.tick()
            self.assertNotEqual(robot.position, other_pickup)
        self.assertEqual(robot.position, self.factory.map.station("P3").position)
        self.assertEqual(mission.status, MissionStatus.IN_PROGRESS)

    def test_pickup_route_can_use_another_pickup_if_all_other_exits_are_blocked(self) -> None:
        robots = self.factory.robots
        robots["R1"].position = Position(5, 0)
        for robot_id, cell in {"R2": Position(4, 0), "R3": Position(5, 1)}.items():
            robots[robot_id].position = cell
            robots[robot_id].status = RobotStatus.ERROR
        self.factory.create_mission("P3", "D1", 3)

        self.factory.tick()
        self.factory.tick()
        self.assertEqual(robots["R1"].position, self.factory.map.station("P4").position)

    def test_two_robots_can_use_the_same_stations_without_colliding(self) -> None:
        robots = self.factory.robots
        robots["R1"].position = Position(16, 0)
        robots["R2"].position = Position(18, 0)
        first = self.factory.create_mission("P1", "D2", 3)
        second = self.factory.create_mission("P1", "D2", 2)

        for _ in range(60):
            previous = {robot.id: robot.position for robot in robots.values()}
            self.factory.tick()
            occupied = Counter(robot.position for robot in robots.values())
            self.assertEqual(max(occupied.values()), 1)
            for robot in robots.values():
                self.assertLessEqual(previous[robot.id].distance_to(robot.position), 1)
            if first.status == second.status == MissionStatus.DONE:
                break

        self.assertEqual(first.status, MissionStatus.DONE)
        self.assertEqual(second.status, MissionStatus.DONE)
        self.assertNotIn(self.factory.map.station("D2").position, occupied)

    def test_an_idle_robot_moves_aside_when_all_dropoff_approaches_are_blocked(self) -> None:
        robots = self.factory.robots
        arriving = robots["R1"]
        arriving.position = Position(17, 7)
        mission = self.factory.create_mission("P1", "D2", 3)
        mission.robot_id = arriving.id
        mission.status = MissionStatus.IN_PROGRESS
        arriving.mission_id = mission.id
        arriving.status = RobotStatus.TO_DROP
        dropoff = self.factory.map.station("D2").position
        approaches = self.factory.map.neighbors(dropoff)
        for robot_id, cell in zip(("R2", "R3", "R4"), approaches):
            robots[robot_id].position = cell

        for _ in range(20):
            self.factory.tick()
            if mission.status == MissionStatus.DONE:
                break

        self.assertEqual(mission.status, MissionStatus.DONE)
        self.assertEqual(arriving.position.distance_to(dropoff), 1)

    def test_cancelling_an_assigned_mission_releases_the_robot(self) -> None:
        mission = self.factory.create_mission("P1", "D2", 3)
        self.factory.tick()
        self.assertIsNotNone(mission.robot_id)
        robot = self.factory.robots[mission.robot_id]

        self.factory.cancel_mission(mission.id)

        self.assertEqual(mission.status, MissionStatus.CANCELLED)
        self.assertEqual(robot.status, RobotStatus.IDLE)
        self.assertIsNone(robot.mission_id)
