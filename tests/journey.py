"""Drive the same HTTP form interface that is available to a local browser."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase
from urllib.parse import urlencode, urlsplit
from wsgiref.simple_server import make_server
from wsgiref.util import setup_testing_defaults

from ticketing.__main__ import LocalServer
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

    def submit_together(self, submissions):
        gate = Barrier(len(submissions), timeout=10)

        def simultaneous_requests(environ, start_response):
            # Release all HTTP handlers into the real application at the same time.
            gate.wait()
            return self.app(environ, start_response)

        with make_server("127.0.0.1", 0, simultaneous_requests, server_class=LocalServer) as server:
            def send(submission):
                path, actor, fields = submission
                with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=15)) as client:
                    client.request("POST", path, urlencode(fields), {
                        "Cookie": f"demo_actor={actor}", "Content-Type": "application/x-www-form-urlencoded",
                    })
                    response = client.getresponse()
                    return response.status, response.getheader("Location"), response.read().decode()

            with ThreadPoolExecutor(max_workers=len(submissions) + 1) as workers:
                workers.submit(server.serve_forever, 0.02)
                try:
                    return list(workers.map(send, submissions))
                finally:
                    server.shutdown()
