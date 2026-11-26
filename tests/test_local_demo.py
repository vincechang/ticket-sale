import subprocess
import sys
from io import BytesIO
from pathlib import Path
from wsgiref.util import setup_testing_defaults

from tests.journey import Journey
from ticketing.web import Application


class LocalDemoTest(Journey):
    def test_cli_rejects_an_over_capacity_seed_without_committing_either_zone(self):
        database = Path(self.temp.name) / "cli.db"
        result = subprocess.run(
            [sys.executable, "-m", "ticketing", "--db", str(database), "--port", "0",
             "--capacity-a", "42", "--capacity-b", "240"],
            capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("B 區", result.stderr)
        self.assertIn("場容", result.stderr)
        self.app = Application(database, capacities=(1, 2), clock=lambda: self.now)
        stock = self.get("/ops", "ops")
        self.assertIn("A 區 · 可售配額 1 張", stock)
        self.assertIn("B 區 · 可售配額 2 張", stock)

    def test_operator_advances_demo_clock(self):
        before = self.get("/ops", "ops")
        self.assertIn('action="/demo/clock"', before)
        after = self.post("/demo/clock", "ops", seconds=600)
        self.assertNotEqual(before, after)
        self.assertIn("18:10:00", after)
        self.assertEqual(self.request("POST", "/demo/clock", "alice", seconds=600)[0], 403)
        self.assertEqual(self.request("POST", "/demo/clock", "ops", seconds=-1)[0], 400)

    def test_switch_identity_from_the_browser(self):
        env = {}
        setup_testing_defaults(env)
        data = b"actor=alice"
        env.update(PATH_INFO="/identity", REQUEST_METHOD="POST", HTTP_HOST="127.0.0.1",
                   CONTENT_LENGTH=str(len(data)))
        env["wsgi.input"] = BytesIO(data)
        response = []
        list(self.app(env, lambda status, headers: response.append((status, dict(headers)))))
        self.assertTrue(response[0][0].startswith("303"))
        self.assertIn("demo_actor=alice", response[0][1]["Set-Cookie"])
        self.assertIn("買家甲", self.get("/me", "alice"))
