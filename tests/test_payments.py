import re
from concurrent.futures import ThreadPoolExecutor
from html import unescape
from threading import Barrier

from tests.journey import Journey
from tests.test_orders import OrderForm, order_ids, visible_text
from tests.test_waitlist import inbox


class PaidOrders(Journey):
    def order_form(self, page, zone, qty):
        fields = OrderForm(page).fields
        self.assertTrue(fields.get("request_key"))
        fields.update(zone=zone, qty=qty, name="購票人", email="alice@example.test", phone="0912345678")
        return fields

    def order_card(self, page, order_id):
        card = re.search(rf'<article id="{re.escape(order_id)}">(.*?)</article>', page, re.S)
        self.assertIsNotNone(card, "個人頁找不到原單")
        return card[1]

    def payment_form(self, card):
        for fields in re.findall(r'<form\b[^>]*action="/pay"[^>]*>.*?</form>', card, re.S):
            if 'name="outcome"' in fields and 'value="success"' in fields:
                self.assertIn('method="post"', fields)
                return {"order_id": re.search(r'name="order_id" value="([^"]+)"', fields)[1],
                        "outcome": "success"}
        self.fail("原單沒有可送出的付款成功表單")

    def tickets(self, card):
        return [(ticket_id, unescape(url)) for url, ticket_id in re.findall(
            r'<a href="([^"]+)">[^<]*\b(T-[\w-]+)[^<]*</a>', card,
        )]

    def ticket_face(self, url):
        page = self.get(url, "alice")
        face = re.search(r'<h2>電子票</h2>(.*?)</section>', page, re.S)
        self.assertIsNotNone(face, "電子票連結沒有開啟票面")
        return visible_text(face[1])

    def test_original_order_opens_each_paid_ticket_at_its_listed_price(self):
        for zone, qty, price in [("B", 2, "NT$1,200"), ("A", 1, "NT$1,800")]:
            with self.subTest(zone=zone):
                self.configure()
                event = self.get("/", "alice")
                self.assertIn(f"{zone} 區 · 含費單價 {price}", visible_text(event))
                pending = self.post("/order", "alice", **self.order_form(event, zone, qty))
                order_id, = order_ids(pending)
                card = self.order_card(pending, order_id)
                self.assertIn(f"含費單價 {price}", visible_text(card))
                self.assertIn("待付款", visible_text(card))
                self.assertNotRegex(pending, r"\bT-[\w-]+|入場碼：")

                paid = self.post("/pay", "alice", **self.payment_form(card))
                self.assertEqual(order_ids(paid), {order_id})
                card = self.order_card(paid, order_id)
                self.assertIn(f"{zone} 區 · {qty} 張 · 已付款", visible_text(card))
                self.assertNotIn('action="/pay"', card)
                tickets = self.tickets(card)
                self.assertEqual(len(tickets), qty)
                self.assertEqual(len({ticket_id for ticket_id, _ in tickets}), qty)
                codes = set()
                for ticket_id, url in tickets:
                    face = self.ticket_face(url)
                    for detail in ("展演廳首場", f"{zone} 區", f"含費單價 {price}", ticket_id):
                        self.assertIn(detail, face)
                    code = re.search(r"入場碼：\s*(\S+)", face)
                    self.assertIsNotNone(code)
                    codes.add(code[1])
                self.assertEqual(len(codes), qty)

    def test_replayed_payment_delivers_one_email_and_keeps_the_original_tickets_and_hold(self):
        third = self.order_form(self.get("/", "alice"), "A", 1)
        pending = self.post("/order", "alice", **self.order_form(self.get("/", "alice"), "B", 2))
        order_id, = order_ids(pending)
        payment = self.payment_form(self.order_card(pending, order_id))
        self.assertNotIn("電子票", inbox(pending))
        self.assertIn("B 區 · 含費單價 NT$1,200 · 可購 1 張", visible_text(self.get("/")))

        gate = Barrier(2, timeout=10)

        def click(_):
            gate.wait()
            return self.post("/pay", "alice", **payment)

        with ThreadPoolExecutor(max_workers=2) as buyers:
            first, double_click = buyers.map(click, range(2))

        tickets = self.tickets(self.order_card(first, order_id))
        self.assertEqual(len(tickets), 2)
        faces = [self.ticket_face(url) for _, url in tickets]
        receipt = inbox(first)
        self.assertIn("電子票", visible_text(receipt))
        self.assertEqual(visible_text(receipt).count(order_id), 1)
        for ticket_id, _ in tickets:
            self.assertIn(ticket_id, visible_text(receipt))
        original = re.search(rf'<a href="([^"]+)">{order_id}</a>', receipt)
        self.assertIsNotNone(original, "電子票信找不到原單入口")

        self.now += 601
        for reopened in (double_click, self.get(original[1], "alice"), self.post("/pay", "alice", **payment)):
            self.assertEqual(order_ids(reopened), {order_id})
            self.assertEqual(self.tickets(self.order_card(reopened, order_id)), tickets)
            self.assertEqual(inbox(reopened), receipt)
        self.assertEqual([self.ticket_face(url) for _, url in tickets], faces)
        event = self.get("/", "alice")
        self.assertIn("B 區 · 含費單價 NT$1,200 · 可購 1 張", visible_text(event))
        self.assertIn("本場剩餘購買額度：0 張", visible_text(event))
        self.assertNotIn('action="/order"', event)
        status, _, error = self.request("POST", "/order", "alice", **third)
        self.assertEqual(status, 409)
        self.assertIn("購買額度", error)

    def test_only_the_order_buyer_can_pay_and_open_the_issued_code(self):
        pending = self.post("/order", "alice", **self.order_form(self.get("/", "alice"), "B", 1))
        order_id, = order_ids(pending)
        payment = self.payment_form(self.order_card(pending, order_id))
        for actor in ("", "staff", "ops", "bob"):
            with self.subTest(actor=actor):
                status, _, _ = self.request("POST", "/pay", actor, **payment, account="alice")
                self.assertTrue(400 <= status < 500)
        invalid = dict(payment, outcome="invalid")
        self.assertEqual(self.request("POST", "/pay", "alice", **invalid)[0], 400)
        self.assertNotRegex(self.get("/me", "alice"), r"\bT-[\w-]+|入場碼：|電子票通知")

        paid = self.post("/pay", "alice", **payment, holder="bob", code="fake", qty=2, price=1)
        ((ticket_id, url),) = self.tickets(self.order_card(paid, order_id))
        face = self.ticket_face(url)
        self.assertIn("持票帳號：alice", face)
        self.assertIn("含費單價 NT$1,200", face)
        self.assertNotIn("fake", face)
        code = re.search(r"入場碼：\s*(\S+)", face)[1]
        for actor in ("", "staff", "ops", "bob"):
            with self.subTest(actor=actor):
                status, _, body = self.request("GET", url, actor)
                self.assertTrue(400 <= status < 500)
                self.assertNotIn(code, body)
        self.assertNotIn(ticket_id, self.get("/me", "bob"))

    def test_unpaid_order_cannot_issue_tickets_at_its_deadline(self):
        self.configure(seconds=60)
        pending = self.post("/order", "alice", **self.order_form(self.get("/", "alice"), "A", 1))
        order_id, = order_ids(pending)
        payment = self.payment_form(self.order_card(pending, order_id))
        self.now += 60
        status, _, _ = self.request("POST", "/pay", "alice", **payment)
        self.assertEqual(status, 409)
        reopened = self.get("/me", "alice")
        self.assertNotIn('action="/pay"', self.order_card(reopened, order_id))
        self.assertNotRegex(reopened, r"\bT-[\w-]+|入場碼：|電子票通知")
