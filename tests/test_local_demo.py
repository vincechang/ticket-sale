from io import BytesIO
from wsgiref.util import setup_testing_defaults

from tests.journey import Journey


class LocalDemoTest(Journey):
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
