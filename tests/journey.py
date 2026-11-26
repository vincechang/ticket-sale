"""Drive the same HTTP form interface that is available to a local browser."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from urllib.parse import urlencode, urlsplit
from wsgiref.util import setup_testing_defaults

from ticketing.web import Application


class Journey(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.start = self.now = 1797674400
        self.configure()

    def configure(self, capacities=(3, 3), reserves=(1, 1), seconds=7200):
        db = Path(self.temp.name) / f"test-{len(list(Path(self.temp.name).glob('*.db')))}.db"
        self.app = Application(db, capacities=capacities, reserves=reserves, cutoff=self.now + seconds, clock=lambda: self.now)

    def request(self, method, url, actor="", **data):
        env = {}
        setup_testing_defaults(env)
        path = urlsplit(url)
        raw = urlencode(data).encode()
        env.update(REQUEST_METHOD=method, PATH_INFO=path.path, QUERY_STRING=path.query,
                   HTTP_HOST="localhost", HTTP_COOKIE=f"demo_actor={actor}", CONTENT_LENGTH=str(len(raw)))
        env["wsgi.input"] = BytesIO(raw)
        response = []
        body = b"".join(self.app(env, lambda status, headers: response.extend((int(status.split()[0]), dict(headers)))))
        return response[0], response[1], body.decode()

    def get(self, url, actor=""):
        status, _, body = self.request("GET", url, actor)
        self.assertEqual(status, 200, body)
        return body

    def post(self, url, actor="", **data):
        status, headers, body = self.request("POST", url, actor, **data)
        self.assertEqual(status, 303, body)
        return self.get(headers["Location"], actor)
