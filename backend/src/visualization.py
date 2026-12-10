import argparse
import json
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Lock, Thread
from urllib.parse import urlsplit

from .factory import Factory


FRONTEND = Path(__file__).resolve().parents[2] / "frontend"
FILES = {
    "/": ("index.html", "text/html"),
    "/styles.css": ("styles.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
}


class VisualizationServer(ThreadingHTTPServer):
    def __init__(self, address: tuple[str, int]) -> None:
        self.factory = Factory()
        self.lock = Lock()
        super().__init__(address, RequestHandler)

    def simulate(self, stop: Event) -> None:
        while not stop.wait(1):
            with self.lock:
                self.factory.tick()


class RequestHandler(BaseHTTPRequestHandler):
    server: VisualizationServer

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/api/state":
            with self.server.lock:
                factory = self.server.factory
                state = {
                    "second": factory.second,
                    "map": asdict(factory.map),
                    "robots": [asdict(robot) for robot in factory.robots.values()],
                    "missions": [
                        {**asdict(mission), "created_at": mission.created_at.isoformat()}
                        for mission in factory.missions.values()
                    ],
                }
            self._json(HTTPStatus.OK, state)
            return

        if path not in FILES:
            self._json(HTTPStatus.NOT_FOUND, {"error": "Unknown route"})
            return
        filename, content_type = FILES[path]
        self._respond(HTTPStatus.OK, content_type, (FRONTEND / filename).read_bytes())

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        if path != "/api/missions":
            self._json(HTTPStatus.NOT_FOUND, {"error": "Unknown route"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4096:
                raise ValueError("Invalid request size")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError("Send an object with origin, destination and priority")
            origin, destination = data.get("origin"), data.get("destination")
            if not isinstance(origin, str) or not isinstance(destination, str):
                raise ValueError("Origin and destination must be station names")
            with self.server.lock:
                mission = self.server.factory.create_mission(origin, destination, data.get("priority"))
            self._json(HTTPStatus.CREATED, {"id": mission.id})
        except ValueError as error:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(error)})

    def do_DELETE(self) -> None:
        parts = urlsplit(self.path).path.split("/")
        if len(parts) != 4 or parts[1:3] != ["api", "missions"] or not parts[3]:
            self._json(HTTPStatus.NOT_FOUND, {"error": "Unknown route"})
            return
        try:
            with self.server.lock:
                self.server.factory.cancel_mission(parts[3])
        except KeyError:
            self._json(HTTPStatus.NOT_FOUND, {"error": "Unknown mission"})
        except ValueError as error:
            self._json(HTTPStatus.CONFLICT, {"error": str(error)})
        else:
            self._json(HTTPStatus.OK, {"id": parts[3]})

    def _json(self, state: HTTPStatus, data: dict[str, object]) -> None:
        self._respond(state, "application/json", json.dumps(data).encode("utf-8"))

    def _respond(self, state: HTTPStatus, content_type: str, body: bytes) -> None:
        self.send_response(state)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        if self.path != "/api/state" or code != HTTPStatus.OK:
            super().log_request(code, size)


def main() -> None:
    parser = argparse.ArgumentParser(description="Local Nexus Lite visualization")
    parser.add_argument("--port", type=int, default=8000)
    options = parser.parse_args()
    stop = Event()
    with VisualizationServer(("127.0.0.1", options.port)) as server:
        simulation = Thread(target=server.simulate, args=(stop,))
        simulation.start()
        try:
            print(f"Nexus Lite at http://127.0.0.1:{server.server_port}", flush=True)
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            simulation.join()


if __name__ == "__main__":
    main()
