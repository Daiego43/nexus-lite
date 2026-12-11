import unittest
from datetime import timedelta

from backend.src.factory import Factory
from backend.src.models import MissionStatus, Position, Robot, RobotStatus


class FactoryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.factory = Factory()

    def test_mission_fails_when_robot_runs_out_of_battery_on_the_way(self) -> None:
        robot = Robot("R1", Position(13, 6), battery=100.0)
        self.factory.robots = {robot.id: robot}
        mission = self.factory.create_mission("P1", "D1", 1)
        self.factory.tick()
        robot.battery = 0.5

        self.factory.tick()

        self.assertEqual(robot.battery, 0.0)
        self.assertEqual(robot.status, RobotStatus.ERROR)
        self.assertEqual(mission.status, MissionStatus.FAILED)
        self.assertIsNone(robot.mission_id)

    def test_charger_arrival_at_zero_and_depletion_before_arrival(self) -> None:
        for battery, status in ((1.0, RobotStatus.CHARGING), (0.5, RobotStatus.ERROR)):
            with self.subTest(battery=battery):
                factory = Factory()
                robot = Robot("R1", Position(13, 6), battery=battery)
                factory.robots = {robot.id: robot}
                for _ in range(3):
                    factory.tick()
                self.assertEqual(robot.status, status)
                self.assertEqual(robot.battery, 0.0)

    def test_charging_threshold_is_strictly_below_twenty_percent(self) -> None:
        at_threshold = self.factory.robots["R1"]
        below_threshold = self.factory.robots["R2"]
        at_threshold.battery = 20.0
        below_threshold.battery = 19.5

        self.factory.tick()

        self.assertEqual(at_threshold.status, RobotStatus.IDLE)
        self.assertEqual(below_threshold.status, RobotStatus.TO_CHARGER)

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

        for position in [Position(18, 0), Position(19, 0)] + [Position(19, y) for y in range(1, 8)]:
            self.factory.tick()
            self.assertEqual(robot.position, position)
        self.assertEqual(robot.position, Position(19, 7))
        self.assertEqual(robot.battery, 95.0)
        self.assertEqual(robot.status, RobotStatus.UNLOADING)

        for _ in range(2):
            self.factory.tick()
            self.assertEqual(mission.status, MissionStatus.IN_PROGRESS)
            self.assertEqual(robot.position, Position(19, 7))
        self.factory.tick()
        self.assertEqual(mission.status, MissionStatus.DONE)
        self.assertEqual(robot.position, Position(19, 7))
        self.assertEqual(robot.battery, 95.0)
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

        for _ in range(4):
            self.factory.tick()
            self.assertEqual(len({robot.position for robot in self.factory.robots.values()}), len(self.factory.robots))
        self.assertEqual(second.position, Position(13, 9))
        self.assertEqual(second.status, RobotStatus.CHARGING)
        self.assertEqual(first.position, charger)
        self.assertEqual(third.status, RobotStatus.IDLE)
        first.battery = 99.0
        self.factory.tick()
        self.assertEqual(first.battery, 100.0)
        self.assertEqual(first.position, charger)
        self.assertEqual(first.status, RobotStatus.IDLE)
        self.assertEqual(third.status, RobotStatus.TO_CHARGER)

    def test_robot_waits_without_spending_battery_when_its_next_cell_is_occupied(self) -> None:
        robots = self.factory.robots
        robots["R1"].position = Position(5, 0)
        robots["R2"].position = self.factory.map.station("P4").position
        robots["R2"].status = RobotStatus.ERROR
        mission = self.factory.create_mission("P3", "D1", 3)

        self.factory.tick()
        self.factory.tick()
        self.assertEqual(robots["R1"].position, Position(5, 0))
        self.assertEqual(robots["R1"].battery, 100.0)
        robots["R2"].position = Position(6, 1)
        self.factory.tick()
        self.factory.tick()
        self.assertEqual(robots["R1"].position, self.factory.map.station("P3").position)
        self.assertEqual(mission.status, MissionStatus.IN_PROGRESS)

    def test_two_missions_can_use_the_same_stations_without_sharing_a_cell(self) -> None:
        robots = self.factory.robots
        robots["R1"].position = Position(16, 0)
        robots["R2"].position = Position(18, 0)
        first = self.factory.create_mission("P1", "D2", 3)
        second = self.factory.create_mission("P1", "D2", 2)

        for _ in range(40):
            previous = {robot.id: robot.position for robot in robots.values()}
            self.factory.tick()
            self.assertEqual(len({robot.position for robot in robots.values()}), len(robots))
            for robot in robots.values():
                self.assertLessEqual(previous[robot.id].distance_to(robot.position), 1)
            if first.status == second.status == MissionStatus.DONE:
                break

        self.assertEqual(first.status, MissionStatus.DONE)
        self.assertEqual(second.status, MissionStatus.DONE)

    def test_restoring_a_legacy_checkpoint_separates_robots_in_the_same_cell(self) -> None:
        first, second = self.factory.robots["R1"], self.factory.robots["R2"]
        first.position = second.position = Position(13, 8)
        first.status = second.status = RobotStatus.CHARGING
        first.battery, second.battery = 40.0, 60.0
        self.factory.restore_legacy_positions()

        self.assertEqual(len({robot.position for robot in self.factory.robots.values()}), len(self.factory.robots))
        self.assertSetEqual({first.charging_slot, second.charging_slot}, set(self.factory.map.charging_slots))
        self.assertEqual((first.battery, second.battery), (40.0, 60.0))

    def test_cancelling_an_assigned_mission_releases_the_robot(self) -> None:
        mission = self.factory.create_mission("P1", "D2", 3)
        self.factory.tick()
        self.assertIsNotNone(mission.robot_id)
        robot = self.factory.robots[mission.robot_id]

        self.factory.cancel_mission(mission.id)

        self.assertEqual(mission.status, MissionStatus.CANCELLED)
        self.assertEqual(robot.status, RobotStatus.IDLE)
        self.assertIsNone(robot.mission_id)
