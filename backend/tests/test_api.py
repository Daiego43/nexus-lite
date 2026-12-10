import unittest
from contextlib import ExitStack

from fastapi.testclient import TestClient

from backend.src.visualization import app


class ApiTest(unittest.TestCase):
    def setUp(self) -> None:
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.client = stack.enter_context(TestClient(app))

    def test_create_list_filter_and_cancel_missions(self) -> None:
        payload = {"origin": "P1", "destination": "D1", "priority": 2}
        created = self.client.post("/api/missions", json=payload)
        self.assertEqual(created.status_code, 201)
        mission = created.json()
        self.assertEqual(mission["status"], "PENDING")
        second = self.client.post("/api/missions", json=payload)
        self.assertEqual(second.status_code, 201)
        self.assertEqual(len(self.client.get("/api/missions").json()), 2)

        route = f"/api/missions/{mission['id']}"
        cancelled = self.client.delete(route)
        self.assertEqual(cancelled.status_code, 200)
        self.assertEqual(cancelled.json()["status"], "CANCELLED")
        filtered = self.client.get("/api/missions", params={"status": "CANCELLED"})
        self.assertEqual(filtered.status_code, 200)
        self.assertEqual(filtered.json(), [cancelled.json()])
        self.assertEqual(self.client.delete(route).status_code, 409)

    def test_validation_and_unknown_resources(self) -> None:
        payload = {"origin": "P1", "destination": "D1", "priority": True}
        self.assertEqual(self.client.post("/api/missions", json=payload).status_code, 422)
        payload.update(origin="D2", priority=3)
        self.assertEqual(self.client.post("/api/missions", json=payload).status_code, 400)
        self.assertEqual(self.client.get("/api/missions?status=UNKNOWN").status_code, 422)
        self.assertEqual(self.client.delete("/api/missions/missing").status_code, 404)
        self.assertEqual(self.client.get("/api/robots/missing").status_code, 404)

    def test_robot_list_detail_and_dashboard_snapshot(self) -> None:
        response = self.client.get("/api/robots")
        self.assertEqual(response.status_code, 200)
        robots = response.json()
        self.assertEqual(len(robots), 5)
        robot = self.client.get("/api/robots/R1")
        self.assertEqual(robot.status_code, 200)
        self.assertEqual(robot.json(), robots[0])
        self.assertEqual(robot.json()["status"], "IDLE")
        self.assertEqual(robot.json()["battery"], 100)
        snapshot = self.client.get("/api/state")
        self.assertEqual(snapshot.status_code, 200)
        self.assertEqual(snapshot.json()["robots"], robots)
        self.assertEqual(snapshot.json()["map"]["width"], 20)
        self.assertIn("Mission ID", self.client.get("/").text)
        self.assertEqual(self.client.get("/docs").status_code, 200)
