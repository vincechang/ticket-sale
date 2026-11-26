import re
from html import unescape

from tests.journey import Journey
from tests.test_orders import OrderForm, order_ids, visible_text
from tests.test_waitlist import inbox


class PaymentOutcomes(Journey):
    def hold(self, qty=1):
        fields = OrderForm(self.get("/", "alice")).fields
        self.assertTrue(fields.get("request_key"))
        fields.update(zone="A", qty=qty, name="買家甲", email="alice@example.test", phone="0912345678")
        page = self.post("/order", "alice", **fields)
        order_id, = order_ids(page)
        return order_id, page

    def form_fields(self, page, path, order_id, outcome=None):
        for form in re.findall(rf'<form\b[^>]*action="{re.escape(path)}"[^>]*>.*?</form>', page, re.S):
            fields = {name: unescape(value) for name, value in
                      re.findall(r'<input\b[^>]*name="([^"]+)" value="([^"]*)"', form)}
            if fields.get("order_id") != order_id:
                continue
            if outcome is not None:
                if 'name="outcome"' not in form or f'value="{outcome}"' not in form:
                    continue
                fields["outcome"] = outcome
            self.assertIn('method="post"', form)
            return fields
        self.fail(f"原單沒有可送出的表單：{path} {outcome or ''}")

    def single_ticket(self, page, order_id):
        card = re.search(rf'<article id="{re.escape(order_id)}">(.*?)</article>', page, re.S)
        self.assertIsNotNone(card, "個人頁找不到原單")
        links = re.findall(r'<a href="([^"]+)">[^<]*\bT-[\w-]+[^<]*</a>', card[1])
        self.assertEqual(len(links), 1, "原單應只有一張電子票")
        return unescape(links[0])

    def ticket_code(self, url):
        match = re.search(r"入場碼：\s*(\S+)", visible_text(self.get(url, "alice")))
        self.assertIsNotNone(match, "電子票缺少入場碼")
        return match[1]

    def support_order_text(self, order_id):
        page = self.get(f"/support?q={order_id}", "staff")
        return visible_text(re.search(r"<h2>訂單查詢</h2>(.*?)</section>", page, re.S)[1])

    def test_definite_failure_keeps_the_original_order_payable_until_its_original_deadline(self):
        self.configure(capacities=(1, 2))
        order_id, pending = self.hold()
        self.now += 8 * 60
        failed = self.post("/pay", "alice", **self.form_fields(pending, "/pay", order_id, "failure"))
        for page in (failed, self.get("/me", "alice")):
            self.assertEqual(order_ids(page), {order_id})
            text = visible_text(page)
            self.assertIn("付款確定失敗", text)
            self.assertIn("原單重試", text)
            self.assertIn("付款期限：12/19 18:10:00", text)
            self.assertNotIn("電子票通知", text)
        event = visible_text(self.get("/", "alice"))
        self.assertIn("A 區 · 含費單價 NT$1,800 · 可購 0 張", event)
        self.assertIn("剩餘購買額度：1 張", event)

        self.now += 60
        paid = self.post("/pay", "alice", **self.form_fields(failed, "/pay", order_id, "success"))
        self.assertEqual(order_ids(paid), {order_id})
        self.assertIn("A 區 · 1 張 · 已付款", visible_text(paid))
        self.assertIn("開啟電子票", paid)

    def test_unknown_payment_holds_capacity_and_allowance_until_support_can_verify_it(self):
        self.configure(capacities=(2, 2))
        order_id, pending = self.hold(qty=2)
        self.post("/waitlist", "bob", zone="A", qty=1)
        support = "/support?q=alice%40example.test"
        cancel = self.form_fields(self.get(support, "staff"), "/cancel", order_id)
        payment = self.form_fields(pending, "/pay", order_id, "unknown")
        self.now += 9 * 60
        confirming = self.post("/pay", "alice", **payment)
        self.assertIn("付款確認中", visible_text(confirming))
        self.assertNotIn('action="/pay"', confirming)
        self.assertEqual(self.request("POST", "/cancel", "staff", **cancel)[0], 409)

        self.now += 60
        for outcome in ("success", "failure", "unknown"):
            stale = self.form_fields(pending, "/pay", order_id, outcome)
            self.assertEqual(self.request("POST", "/pay", "alice", **stale)[0], 409)
        self.assertEqual(self.request("POST", "/cancel", "staff", **cancel)[0], 409)
        page = self.get("/me", "alice")
        self.assertIn("A 區 · 2 張 · 付款確認中", visible_text(page))
        self.assertIn("請勿重複付款", visible_text(page))
        self.assertNotIn('action="/pay"', page)
        self.assertNotRegex(page, r"\bT-[\w-]+|電子票通知")
        event = visible_text(self.get("/", "alice"))
        self.assertIn("A 區 · 含費單價 NT$1,800 · 可購 0 張", event)
        self.assertIn("剩餘購買額度：0 張", event)
        self.assertIn("狀態：候補中", visible_text(self.get("/me", "bob")))
        record = self.get(support, "staff")
        self.assertIn(order_id, visible_text(record))
        self.assertIn("付款確認中", visible_text(record))
        self.assertNotIn('action="/cancel"', record)

    def test_unpaid_holds_expire_once_at_ten_minutes_or_the_earlier_sales_cutoff(self):
        for created, deadline, time, free in ((0, 600, "18:10:00", 2), (115 * 60, 7200, "20:00:00", 0)):
            with self.subTest(time=time):
                self.now = self.start
                self.configure(capacities=(2, 2))
                self.now += created
                order_id, pending = self.hold(qty=2)
                self.assertIn(f"付款期限：12/19 {time}", visible_text(pending))
                self.now = self.start + deadline - 1
                if created:
                    self.post("/pay", "alice", **self.form_fields(pending, "/pay", order_id, "failure"))
                stale = self.form_fields(self.get("/me", "alice"), "/pay", order_id, "success")

                self.post("/demo/clock", "ops", seconds=1)
                self.assertEqual(self.request("POST", "/pay", "alice", **stale)[0], 409)
                expired = self.get("/me", "alice")
                self.assertIn("A 區 · 2 張 · 已逾期", visible_text(expired))
                self.assertNotIn('action="/pay"', expired)
                event = visible_text(self.get("/", "alice"))
                self.assertIn(f"A 區 · 含費單價 NT$1,800 · 可購 {free} 張", event)
                self.assertIn("剩餘購買額度：2 張", event)
                self.now += 60
                record = self.support_order_text(order_id)
                self.assertEqual(record.count("A 區釋回 2 張"), 1)
                self.assertIn(f"釋回時間：12/19 {time}", record)
                self.assertIn("操作者：system", record)

    def test_expiry_offers_the_last_ticket_before_accepting_another_public_checkout(self):
        self.configure(capacities=(1, 1))
        public_form = OrderForm(self.get("/", "carol")).fields
        public_form.update(zone="A", qty=1, name="丙", email="carol@example.test", phone="0912345678")
        order_id, _ = self.hold()
        waiting = self.post("/waitlist", "bob", zone="A", qty=1)
        self.assertIn("狀態：候補中", visible_text(waiting))

        self.now += 600
        self.assertEqual(self.request("POST", "/order", "carol", **public_form)[0], 409)
        self.assertIn("需求 1 張 · 狀態：已獲配", visible_text(self.get("/me", "bob")))
        self.assertIn("A 區 · 含費單價 NT$1,800 · 可購 0 張", visible_text(self.get("/")))
        self.assertEqual(self.support_order_text(order_id).count("A 區釋回 1 張"), 1)

    def test_support_can_confirm_a_late_success_and_the_buyer_finds_the_original_ticket_once(self):
        order_id, page = self.hold()
        self.now += 8 * 60
        failed = self.post("/pay", "alice", **self.form_fields(page, "/pay", order_id, "failure"))
        self.now += 60
        self.post("/pay", "alice", **self.form_fields(failed, "/pay", order_id, "unknown"))
        self.now += 7200
        record = self.get("/support?q=alice%40example.test", "staff")
        self.assertIn("付款期限：12/19 18:10:00", visible_text(record))
        resolution = self.form_fields(record, "/pay/resolve", order_id, "success")
        for actor in ("", "alice", "bob", "ops"):
            self.assertEqual(self.request("POST", "/pay/resolve", actor, **resolution)[0], 403)
        invalid = dict(resolution, outcome="unknown")
        self.assertEqual(self.request("POST", "/pay/resolve", "staff", **invalid)[0], 400)
        resolved = self.post("/pay/resolve", "staff", **resolution)
        self.assertIn(order_id, visible_text(resolved))
        self.assertIn("已付款", visible_text(resolved))
        self.assertNotIn('action="/pay/resolve"', resolved)

        paid = self.get("/me", "alice")
        self.assertEqual(order_ids(paid), {order_id})
        url = self.single_ticket(paid, order_id)
        code = self.ticket_code(url)
        self.assertEqual(visible_text(inbox(paid)).count("電子票通知"), 1)
        self.assertEqual(self.request("POST", "/pay/resolve", "staff", **resolution)[0], 409)
        self.assertEqual(self.request("POST", "/cancel", "staff", order_id=order_id)[0], 409)
        reopened = self.get("/me", "alice")
        self.assertEqual(self.single_ticket(reopened, order_id), url)
        self.assertEqual(inbox(reopened), inbox(paid))
        self.assertEqual(self.ticket_code(url), code)

    def test_verified_nonpayment_reopens_before_deadline_and_releases_after_deadline(self):
        for at, expected in ((599, "待付款"), (601, "已逾期")):
            with self.subTest(expected=expected):
                self.now = self.start
                self.configure(capacities=(1, 2))
                order_id, page = self.hold()
                self.now += 540
                self.post("/pay", "alice", **self.form_fields(page, "/pay", order_id, "unknown"))
                record_url = f"/support?q={order_id}"
                fields = self.form_fields(self.get(record_url, "staff"), "/pay/resolve", order_id, "failure")
                self.now = self.start + at
                record = self.post("/pay/resolve", "staff", **fields)
                self.assertIn("付款確定失敗", visible_text(record))
                self.assertIn("操作者：staff", visible_text(record))
                self.assertEqual(self.request("POST", "/pay/resolve", "staff", **fields)[0], 409)
                buyer = self.get("/me", "alice")
                self.assertIn(f"A 區 · 1 張 · {expected}", visible_text(buyer))
                self.assertIn("付款期限：12/19 18:10:00", visible_text(buyer))
                event = visible_text(self.get("/", "alice"))
                if expected == "待付款":
                    self.assertIn("原單重試", visible_text(buyer))
                    self.assertIn("A 區 · 含費單價 NT$1,800 · 可購 0 張", event)
                    self.assertIn("剩餘購買額度：1 張", event)
                    paid = self.post("/pay", "alice", **self.form_fields(buyer, "/pay", order_id, "success"))
                    self.assertIn("A 區 · 1 張 · 已付款", visible_text(paid))
                else:
                    self.assertNotIn('action="/pay"', buyer)
                    self.assertIn("確認未付，名額已釋回", visible_text(buyer))
                    self.assertIn("A 區 · 含費單價 NT$1,800 · 可購 1 張", event)
                    self.assertIn("剩餘購買額度：2 張", event)
                    recorded = self.support_order_text(order_id)
                    self.assertEqual(recorded.count("A 區釋回 1 張"), 1)
                    self.assertIn("釋回時間：12/19 18:10:01", recorded)
                    self.assertIn("操作者：system", recorded)

    def test_stale_support_result_cannot_release_a_later_unconfirmed_attempt_on_the_same_order(self):
        order_id, pending = self.hold()
        support = f"/support?q={order_id}"
        self.now += 540
        self.post("/pay", "alice", **self.form_fields(pending, "/pay", order_id, "unknown"))
        first = self.form_fields(self.get(support, "staff"), "/pay/resolve", order_id, "failure")
        self.post("/pay/resolve", "staff", **first)
        reopened = self.get("/me", "alice")
        self.post("/pay", "alice", **self.form_fields(reopened, "/pay", order_id, "unknown"))
        second = self.form_fields(self.get(support, "staff"), "/pay/resolve", order_id, "success")

        self.now += 60
        self.assertEqual(self.request("POST", "/pay/resolve", "staff", **first)[0], 409)
        self.assertIn("A 區 · 1 張 · 付款確認中", visible_text(self.get("/me", "alice")))
        self.post("/pay/resolve", "staff", **second)
        self.assertIn("A 區 · 1 張 · 已付款", visible_text(self.get("/me", "alice")))

    def test_replaying_the_original_payment_form_cannot_restart_a_resolved_attempt(self):
        order_id, pending = self.hold()
        original = self.form_fields(pending, "/pay", order_id, "unknown")
        self.post("/pay", "alice", **original)
        support = f"/support?q={order_id}"
        resolve = self.form_fields(self.get(support, "staff"), "/pay/resolve", order_id, "failure")
        self.post("/pay/resolve", "staff", **resolve)

        self.request("POST", "/pay", "alice", **original)
        reopened = self.get("/me", "alice")
        self.assertIn("A 區 · 1 張 · 待付款", visible_text(reopened))
        self.assertEqual(self.support_order_text(order_id).count("已送付，結果未明"), 1)
        retry = self.form_fields(reopened, "/pay", order_id, "unknown")
        self.assertNotEqual(retry, original)
        confirming = self.post("/pay", "alice", **retry)
        self.assertIn("A 區 · 1 張 · 付款確認中", visible_text(confirming))
        self.assertEqual(self.support_order_text(order_id).count("已送付，結果未明"), 2)

    def test_requesting_a_refund_neither_releases_paid_capacity_nor_invalidates_the_ticket(self):
        self.configure(capacities=(1, 1))
        order_id, pending = self.hold()
        self.assertNotIn('action="/refund/request"', pending)
        self.assertEqual(self.request("POST", "/refund/request", "alice", order_id=order_id)[0], 409)
        self.post("/pay", "alice", **self.form_fields(pending, "/pay", order_id, "unknown"))
        record_url = f"/support?q={order_id}"
        success = self.form_fields(self.get(record_url, "staff"), "/pay/resolve", order_id, "success")
        self.now += 601
        self.post("/pay/resolve", "staff", **success)
        paid = self.get("/me", "alice")
        request = self.form_fields(paid, "/refund/request", order_id)
        self.assertEqual(self.request("POST", "/refund/request", "bob", **request)[0], 404)
        url = self.single_ticket(paid, order_id)
        code = self.ticket_code(url)

        for _ in range(2):
            received = self.post("/refund/request", "alice", **request)
            self.assertIn("已登記退票申請", visible_text(received))
            self.assertIn("A 區 · 1 張 · 已付款", visible_text(received))
        self.assertEqual(self.request("POST", "/cancel", "staff", order_id=order_id)[0], 409)
        self.assertEqual(self.support_order_text(order_id).count("已登記退票申請"), 1)
        self.assertNotIn('action="/cancel"', self.get(record_url, "staff"))
        event = visible_text(self.get("/", "alice"))
        self.assertIn("A 區 · 含費單價 NT$1,800 · 可購 0 張", event)
        self.assertIn("剩餘購買額度：1 張", event)
        self.assertEqual(self.ticket_code(url), code)
