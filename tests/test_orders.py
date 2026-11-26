import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from html import unescape
from html.parser import HTMLParser
from http.client import HTTPConnection
from threading import Barrier
from urllib.parse import urlencode
from wsgiref.simple_server import make_server

from tests.journey import Journey
from ticketing.__main__ import LocalServer


def visible_text(page):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", page)).split())


def order_ids(page):
    return set(re.findall(r"\bO-[A-Za-z0-9-]+", visible_text(page)))


class OrderForm(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.inside = False
        self.fields = {}
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.inside = attrs.get("action") == "/order"
        elif self.inside and tag in ("select", "input"):
            self.fields[attrs["name"]] = attrs.get("value", "")

    def handle_endtag(self, tag):
        if tag == "form":
            self.inside = False


class PublicOrders(Journey):
    def intent(self, actor, zone="A", qty=1, **changes):
        fields = OrderForm(self.get("/", actor)).fields
        self.assertTrue(fields.get("request_key"), "購票表單缺少本次送單識別碼")
        self.assertTrue({"zone", "qty", "name", "email", "phone"} <= fields.keys())
        fields.update(zone=zone, qty=qty, name="方 & 余", email="pair@example.test", phone="0912-345-678")
        fields.update(changes)
        return fields

    def submit_together(self, submissions):
        gate = Barrier(len(submissions), timeout=10)

        def simultaneous_requests(environ, start_response):
            # Release both HTTP handlers into the real application at the same time.
            gate.wait()
            return self.app(environ, start_response)

        with make_server("127.0.0.1", 0, simultaneous_requests, server_class=LocalServer) as server:
            def send(submission):
                actor, fields = submission
                with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=15)) as client:
                    client.request("POST", "/order", urlencode(fields), {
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

    def test_event_shows_poster_admission_and_both_zones_even_when_sold_out(self):
        self.configure(capacities=(0, 2), reserves=(8, 9))
        page = self.get("/")
        text = visible_text(page)

        self.assertRegex(page, r'(?:alt|aria-label)="[^"]*海報[^"]*"')
        self.assertIn("12 月 19 日", text)
        self.assertRegex(text, r"入場時間：[0-2]\d:[0-5]\d")
        self.assertIn("A 區 · 含費單價 NT$1,800 · 可購 0 張（售罄）", text)
        self.assertIn("B 區 · 含費單價 NT$1,200 · 可購 2 張", text)
        self.assertIn("C 區不開賣", text)
        self.assertIn("不選座，不保證有椅或連座", text)
        self.assertNotIn('action="/order"', page)

    def test_submitting_one_contact_holds_two_tickets_at_the_listed_price(self):
        self.configure(capacities=(0, 2))
        intent = self.intent("alice", "B", 2, price="1", status="paid", account="bob")
        self.assertIn("B 區 · 含費單價 NT$1,200 · 可購 2 張", visible_text(self.get("/")))

        checkout = self.post("/order", "alice", **intent)
        refs = order_ids(checkout)
        self.assertEqual(len(refs), 1)
        summary = visible_text(checkout)
        for detail in ("待付款", "B 區 · 2 張", "含費單價 NT$1,200", "合計 NT$2,400",
                       "付款期限：12/19 18:10:00", "方 & 余", "pair@example.test", "0912-345-678"):
            self.assertIn(detail, summary)
        self.assertEqual(order_ids(self.get("/me", "alice")), refs)
        self.assertFalse(order_ids(self.get("/me", "bob")))
        self.assertIn("B 區 · 含費單價 NT$1,200 · 可購 0 張（售罄）", visible_text(self.get("/")))

    def test_last_ticket_is_held_by_exactly_one_of_two_simultaneous_buyers(self):
        self.configure(capacities=(1, 0))
        attempts = [(actor, self.intent(actor)) for actor in ("alice", "bob")]
        self.assertIn("A 區 · 含費單價 NT$1,800 · 可購 1 張", visible_text(self.get("/")))

        responses = self.submit_together(attempts)
        self.assertCountEqual([status for status, _, _ in responses], [303, 409])
        for (actor, _), (status, _, body) in zip(attempts, responses):
            account = self.get("/me", actor)
            if status == 303:
                self.assertEqual(len(order_ids(account)), 1)
                self.assertIn("A 區 · 1 張 · 待付款", visible_text(account))
            else:
                self.assertIn("可購張數不足", body)
                self.assertFalse(order_ids(account))
            self.assertNotIn("A 區 · 1 張 · 已付款", visible_text(account))
        self.assertIn("A 區 · 含費單價 NT$1,800 · 可購 0 張（售罄）", visible_text(self.get("/")))

    def test_replaying_one_form_reopens_one_order_but_a_fresh_form_can_buy_again(self):
        self.configure(capacities=(2, 0))
        intent = self.intent("alice")
        fresh = self.intent("alice")
        self.assertNotEqual(intent["request_key"], fresh["request_key"])

        responses = self.submit_together([("alice", intent), ("alice", intent)])
        self.assertEqual([status for status, _, _ in responses], [303, 303])
        original_location = responses[0][1]
        self.assertEqual(responses[1][1], original_location)
        original = order_ids(self.get(original_location, "alice"))
        self.assertEqual(len(original), 1)
        self.assertIn("A 區 · 含費單價 NT$1,800 · 可購 1 張", visible_text(self.get("/")))

        self.now += 120
        both = order_ids(self.post("/order", "alice", **fresh))
        self.assertEqual(len(both), 2)
        self.assertTrue(original < both)
        status, headers, _ = self.request("POST", "/order", "alice", **intent)
        self.assertEqual((status, headers["Location"]), (303, original_location))
        refreshed = self.get("/me", "alice")
        self.assertEqual(order_ids(refreshed), both)
        self.assertIn("付款期限：12/19 18:10:00", visible_text(refreshed))
        self.assertIn("A 區 · 含費單價 NT$1,800 · 可購 0 張（售罄）", visible_text(self.get("/")))

    def test_two_orders_across_zones_exhaust_the_account_even_with_another_contact(self):
        stale_form = self.intent("alice", "B", name="朋友", email="friend@example.test", account="bob")
        self.post("/order", "alice", **self.intent("alice"))
        second = self.post("/order", "alice", **self.intent("alice", "B"))
        self.assertEqual(len(order_ids(second)), 2)

        status, _, error = self.request("POST", "/order", "alice", **stale_form)
        self.assertEqual(status, 409)
        self.assertIn("購買額度", error)
        self.assertFalse(OrderForm(self.get("/", "alice")).fields)
        self.assertEqual(order_ids(self.get("/me", "alice")), order_ids(second))
        self.assertIn("B 區 · 含費單價 NT$1,200 · 可購 2 張", visible_text(self.get("/")))
        self.assertEqual(len(order_ids(self.post("/order", "bob", **self.intent("bob", "B")))), 1)

    def test_a_late_order_ends_at_cutoff_and_only_an_existing_intent_can_reopen_then(self):
        self.now += 115 * 60  # 19:55 in the 18:00–20:00 fixture.
        original = self.intent("alice")
        unsubmitted = self.intent("bob")
        order = self.post("/order", "alice", **original)
        self.assertIn("付款期限：12/19 20:00:00", visible_text(order))

        self.now += 5 * 60
        closed = self.get("/", "bob")
        self.assertIn("A 區 · 含費單價 NT$1,800 · 可購 0 張（已停售）", visible_text(closed))
        self.assertFalse(OrderForm(closed).fields)
        status, _, error = self.request("POST", "/order", "bob", **unsubmitted)
        self.assertEqual(status, 409)
        self.assertIn("已停售", error)
        self.assertFalse(order_ids(self.get("/me", "bob")))
        self.assertEqual(order_ids(self.post("/order", "alice", **original)), order_ids(order))

    def test_only_a_buyer_with_complete_contact_and_a_valid_selection_can_hold_tickets(self):
        intent = self.intent("alice")
        for actor in ("", "staff", "ops"):
            with self.subTest(actor=actor):
                self.assertEqual(self.request("POST", "/order", actor, **intent)[0], 403)
        for field, value in (("name", " "), ("email", "invalid"), ("phone", ""), ("phone", "非電話"),
                             ("zone", "C"), ("qty", "0"), ("qty", "3"), ("request_key", "")):
            with self.subTest(field=field, value=value):
                invalid = dict(intent, **{field: value})
                self.assertEqual(self.request("POST", "/order", "alice", **invalid)[0], 400)
        self.assertFalse(order_ids(self.get("/me", "alice")))
        self.assertIn("A 區 · 含費單價 NT$1,800 · 可購 3 張", visible_text(self.get("/")))
        self.assertEqual(len(order_ids(self.post("/order", "alice", **intent))), 1)
