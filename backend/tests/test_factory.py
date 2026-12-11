import unittest
from collections import Counter
from datetime import timedelta

from backend.src.factory import Factory
from backend.src.models import Map, MissionStatus, Position, Robot, RobotStatus, Station, StationType


class FactoryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.factory = Factory()

    @staticmethod
    def corner_layout() -> Map:
        return Map(20, 12, (
            Station("P1", StationType.PICKUP, Position(0, 0)),
            Station("C1", StationType.CHARGER, Position(0, 1)),
            Station("D1", StationType.DROPOFF, Position(19, 11)),
        ))
    def test_battery_fault_during_delivery_distinguishes_done_and_failed(self) -> None:
        for robot_status, start, status, remaining in (
            (RobotStatus.UNLOADING, Position(19, 11), MissionStatus.DONE, 0.0),
            (RobotStatus.TO_DROP, Position(19, 10), MissionStatus.FAILED, 0.5),
        ):
            with self.subTest(robot_status=robot_status):
                layout = self.corner_layout()
                factory = Factory(layout)
                robot = Robot("R1", start, battery=0.5, status=robot_status)
                factory.robots = {robot.id: robot}
                mission = factory.create_mission("P1", "D1", 1)
                mission.transition_to(MissionStatus.IN_PROGRESS)
                mission.robot_id = robot.id
                robot.mission_id = mission.id

                factory.tick()

                self.assertEqual(mission.status, status)
                self.assertEqual(robot.status, RobotStatus.ERROR)
                self.assertEqual(robot.battery, remaining)
                self.assertIsNone(robot.mission_id)
                self.assertEqual(robot.position.distance_to(layout.station("D1").position), 1)

    def test_charger_dispatch_requires_enough_battery_to_arrive(self) -> None:
        for battery, status in ((1.0, RobotStatus.CHARGING), (0.5, RobotStatus.IDLE)):
            with self.subTest(battery=battery):
                factory = Factory()
                robot = Robot("R1", Position(13, 6), battery=battery)
                factory.robots = {robot.id: robot}
                for _ in range(3):
                    factory.tick()

                self.assertEqual(robot.status, status)
                self.assertEqual(robot.battery, 0.0 if status == RobotStatus.CHARGING else battery)

    def test_unexpected_battery_loss_en_route_to_charger_keeps_error_state(self) -> None:
        robot = Robot("R1", Position(13, 6), battery=0.0, status=RobotStatus.TO_CHARGER)
        self.factory.robots = {robot.id: robot}
        self.factory.tick()
        self.assertEqual(robot.status, RobotStatus.ERROR)

    def test_robot_waits_instead_of_taking_an_unaffordable_charging_detour(self) -> None:
        start = Position(13, 6)
        robot = Robot("R1", start, battery=1.0, status=RobotStatus.TO_CHARGER)
        blocker = Robot("R2", Position(13, 7), status=RobotStatus.ERROR)
        self.factory.robots = {entry.id: entry for entry in (robot, blocker)}

        self.factory.tick()
        self.assertEqual(robot.position, start)
        self.assertEqual(robot.battery, 1.0)

        blocker.position = Position(14, 7)
        self.factory.tick()
        self.factory.tick()
        self.assertEqual(robot.status, RobotStatus.CHARGING)
        self.assertEqual(robot.battery, 0.0)

    def test_assigns_the_closest_robot_with_enough_battery_for_the_round_trip(self) -> None:
        factory = Factory(self.corner_layout())
        near = Robot("R1", Position(17, 11), battery=40.0)
        far = Robot("R2", Position(18, 11), battery=44.0)
        factory.robots = {robot.id: robot for robot in (near, far)}
        mission = factory.create_mission("P1", "D1", 1)

        factory.tick()

        self.assertEqual(mission.robot_id, far.id)
        self.assertEqual(near.status, RobotStatus.IDLE)

    def test_pending_mission_sends_robot_to_charge_above_the_assignment_threshold(self) -> None:
        factory = Factory(self.corner_layout())
        robot = Robot("R1", Position(18, 11), battery=40.0)
        factory.robots = {robot.id: robot}
        mission = factory.create_mission("P1", "D1", 1)

        factory.tick()

        self.assertEqual(mission.status, MissionStatus.PENDING)
        self.assertEqual(robot.status, RobotStatus.TO_CHARGER)
        for _ in range(150):
            factory.tick()
            self.assertNotEqual(robot.status, RobotStatus.ERROR)
            if mission.status == MissionStatus.DONE:
                break
        self.assertEqual(mission.status, MissionStatus.DONE)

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
