import re
from urllib.parse import urlencode, urlsplit

from tests.journey import Journey
from tests.test_orders import OrderForm, visible_text


def cancel_options(page):
    forms = re.findall(r'<form\b[^>]*\baction="/cancel"[^>]*>(.*?)</form>', page, re.S)
    return {re.search(r'name="order_id" value="([^"]+)"', fields)[1] for fields in forms}


class SupportCancellation(Journey):
    def order(self, actor, email, qty=1, zone="A"):
        fields = OrderForm(self.get("/", actor)).fields
        fields.update(zone=zone, qty=qty, name=actor, email=email, phone="0912345678")
        status, headers, body = self.request("POST", "/order", actor, **fields)
        self.assertEqual(status, 303, body)
        return urlsplit(headers["Location"]).fragment

    def test_staff_can_browse_orders_and_find_matches_by_order_number_or_email(self):
        shared_email = "Family+Show@example.test"
        first = self.order("alice", shared_email)
        second = self.order("bob", shared_email, zone="B")
        other = self.order("carol", "other@example.test")

        support = self.get("/support", "staff")
        search = re.search(r'<form\b[^>]*\baction="/support"[^>]*>.*?</form>', support, re.S)
        self.assertIsNotNone(search, "客服頁缺少訂單查詢表單")
        self.assertIn('method="get"', search[0])
        self.assertIn('name="q"', search[0])
        self.assertEqual(cancel_options(support), {first, second, other})

        for query, expected in ((second, {second}), (shared_email.lower(), {first, second}),
                                ("missing@example.test", set())):
            with self.subTest(query=query):
                page = self.get("/support?" + urlencode({"q": query}), "staff")
                self.assertEqual(cancel_options(page), expected)
                for order_id in expected:
                    self.assertIn(order_id, visible_text(page))
                if not expected:
                    self.assertIn("找不到相符的訂單", page)

    def test_only_staff_can_cancel_the_whole_hold_and_restore_the_buyers_allowance(self):
        self.configure(capacities=(2, 2))
        order_id = self.order("alice", "buyer@example.test", qty=2)
        record_url = f"/support?q={order_id}"
        before = visible_text(self.get("/", "alice"))
        self.assertIn("A 區 · 含費單價 NT$1,800 · 可購 0 張", before)
        self.assertIn("剩餘購買額度：0 張", before)
        self.assertFalse(cancel_options(self.get("/me", "alice")))

        for actor in ("", "alice", "bob", "ops"):
            with self.subTest(actor=actor):
                self.assertEqual(self.request("GET", record_url, actor)[0], 403)
                self.assertEqual(self.request("POST", "/cancel", actor, order_id=order_id)[0], 403)
        self.assertEqual(self.request("POST", "/cancel", "staff", order_id="O-MISSING")[0], 404)

        selected, = cancel_options(self.get(record_url, "staff"))
        result = self.post("/cancel", "staff", order_id=selected, qty=1, zone="B", account="bob")
        self.assertIn(order_id, visible_text(result))
        self.assertFalse(cancel_options(result))
        buyer = self.get("/me", "alice")
        self.assertIn("A 區 · 2 張 · 已取消", visible_text(buyer))
        self.assertNotIn('action="/pay"', buyer)
        after = visible_text(self.get("/", "alice"))
        self.assertIn("A 區 · 含費單價 NT$1,800 · 可購 2 張", after)
        self.assertIn("剩餘購買額度：2 張", after)
        self.order("alice", "buyer@example.test", qty=2, zone="B")

    def test_reopening_or_resubmitting_keeps_the_original_release_record(self):
        email = "buyer+group@example.test"
        order_id = self.order("alice", email, qty=2, zone="B")
        self.now += 83
        receipt = self.post("/cancel", "staff", order_id=order_id, qty=1, zone="A")
        self.assertIn("取消時間：12/19 18:01:23", visible_text(receipt))

        self.now += 60
        self.order("bob", "another@example.test", zone="B")
        retry = self.post("/cancel", "staff", order_id=order_id)
        by_email = self.get("/support?" + urlencode({"q": email}), "staff")
        for page in (receipt, retry, by_email):
            section = re.search(r'<h2>訂單查詢</h2>(.*?)</section>', page, re.S)[1]
            text = visible_text(section)
            for detail in (order_id, "已取消", "操作者：staff", "B 區釋回 2 張", "來源：原名額釋回"):
                self.assertIn(detail, text)
            self.assertEqual(text.count("取消時間："), 1)
            self.assertIn("取消時間：12/19 18:01:23", text)
            self.assertFalse(cancel_options(section))
        self.assertIn("B 區 · 含費單價 NT$1,200 · 可購 2 張", visible_text(self.get("/")))

    def test_a_stale_form_cannot_record_a_support_release_at_the_payment_deadline(self):
        order_id = self.order("alice", "buyer@example.test")
        record_url = f"/support?q={order_id}"
        selected, = cancel_options(self.get(record_url, "staff"))

        self.now += 600
        status, _, _ = self.request("POST", "/cancel", "staff", order_id=selected)
        self.assertEqual(status, 409)
        record = self.get(record_url, "staff")
        self.assertFalse(cancel_options(record))
        self.assertNotIn("取消時間：", record)
        self.assertNotIn("已取消", visible_text(self.get("/me", "alice")))
