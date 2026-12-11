import json
import unittest
from contextlib import ExitStack
from os import environ
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.src.factory import Factory
from backend.src.visualization import FactoryRuntime, app, stream_events


class ApiTest(unittest.TestCase):
    def setUp(self) -> None:
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(environ, {"NEXUS_IN_MEMORY": "1"}))
        self.client = stack.enter_context(TestClient(app))

    def test_factory_starts_with_configured_map_and_robot_positions(self) -> None:
        response = self.client.get("/api/robots")
        self.assertEqual(response.status_code, 200)
        robots = response.json()
        layout = Factory().map
        self.assertEqual((layout.width, layout.height), (20, 12))
        self.assertEqual(len(layout.stations), 7)
        self.assertEqual(len(robots), 5)
        self.assertEqual(robots[0]["position"], {"x": 14, "y": 10})
        positions = [(station.position.x, station.position.y) for station in layout.stations]
        positions.extend((robot["position"]["x"], robot["position"]["y"]) for robot in robots)
        self.assertEqual(len(set(positions)), 12)
        self.assertTrue(all(0 <= x < 20 and 0 <= y < 12 for x, y in positions))
        self.assertTrue(all(robot["battery"] == 100 and robot["status"] == "IDLE" for robot in robots))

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

    def test_robot_list_detail_and_dashboard(self) -> None:
        response = self.client.get("/api/robots")
        self.assertEqual(response.status_code, 200)
        robots = response.json()
        self.assertEqual(len(robots), 5)
        robot = self.client.get("/api/robots/R1")
        self.assertEqual(robot.status_code, 200)
        self.assertEqual(robot.json(), robots[0])
        self.assertEqual(robot.json()["status"], "IDLE")
        self.assertEqual(robot.json()["battery"], 100)
        self.assertIn("Mission ID", self.client.get("/").text)
        self.assertEqual(self.client.get("/docs").status_code, 200)


class EventStreamTest(unittest.IsolatedAsyncioTestCase):
    async def test_stream_sends_initial_state_and_mission_changes(self) -> None:
        runtime = FactoryRuntime(Factory(), None)
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(runtime=runtime)))
        response = await stream_events(request)
        self.assertEqual(response.media_type, "text/event-stream")
        events = response.body_iterator

        initial = await anext(events)
        self.assertTrue(initial.startswith("event: state\n"))
        snapshot = json.loads(initial.splitlines()[1].removeprefix("data: "))
        self.assertEqual(snapshot["map"]["width"], 20)
        self.assertEqual(len(snapshot["robots"]), 5)
        self.assertEqual(snapshot["missions"], [])

        mission = await runtime.apply(lambda factory: factory.create_mission("P1", "D1", 1))
        updated = await anext(events)
        snapshot = json.loads(updated.splitlines()[1].removeprefix("data: "))
        self.assertEqual(snapshot["missions"][0]["id"], mission.id)
        await events.aclose()
