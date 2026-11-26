import re
from urllib.parse import urlsplit

from tests.journey import Journey
from tests.test_cancel import cancel_options
from tests.test_orders import OrderForm, visible_text
from tests.test_waitlist import registration_forms, registration_ids


class AllocationJourney(Journey):
    def order_fields(self, actor, zone, qty):
        fields = OrderForm(self.get("/", actor)).fields
        self.assertIn("request_key", fields)
        fields.update(zone=zone, qty=qty, name=actor, email=f"{actor}@example.test", phone="0912345678")
        return fields

    def hold(self, actor, zone, qty):
        fields = self.order_fields(actor, zone, qty)
        status, headers, body = self.request("POST", "/order", actor, **fields)
        self.assertEqual(status, 303, body)
        return urlsplit(headers["Location"]).fragment

    def register(self, actor, zone, qty):
        entries = registration_forms(self.get("/", actor))
        self.assertTrue(any(f'name="zone" value="{zone}"' in entry for entry in entries))
        wait_id, = registration_ids(self.post("/waitlist", actor, zone=zone, qty=qty))
        return wait_id

    def cancel(self, order_id):
        self.assertIn(order_id, cancel_options(self.get(f"/support?q={order_id}", "staff")))
        status, _, body = self.request("POST", "/cancel", "staff", order_id=order_id)
        self.assertEqual(status, 303, body)

    def record(self, page, wait_id):
        match = re.search(rf"候補登記編號：{re.escape(wait_id)}(.*?)</article>", page, re.S)
        self.assertIsNotNone(match, wait_id)
        return visible_text(match[1])


class ReleasedCapacity(AllocationJourney):
    def test_one_released_ticket_goes_to_the_first_whole_request_and_stays_off_sale(self):
        self.configure(capacities=(1, 2))
        stale_form = self.order_fields("dan", "A", 1)
        original = self.hold("carol", "A", 1)
        alice = self.register("alice", "A", 2)
        self.now += 12
        bob = self.register("bob", "A", 1)
        dan = self.register("dan", "A", 1)  # Same second as Bob, but registered after him.

        self.now += 18
        self.cancel(original)
        self.assertEqual(self.request("POST", "/order", "dan", **stale_form)[0], 409)
        buyer = self.get("/me", "bob")
        self.assertIn("A 區 · 需求 1 張 · 狀態：已獲配", self.record(buyer, bob))
        self.assertNotRegex(visible_text(buyer), r"\b[OT]-[A-Za-z0-9-]+")
        self.assertIn("狀態：候補中", self.record(self.get("/me", "dan"), dan))
        support = self.get("/support", "staff")
        self.assertIn("帳號：bob · A 區 · 需求 1 張 · 狀態：已獲配", self.record(support, bob))
        self.assertIn("需求 2 張 · 狀態：候補中 · 登記時間：12/19 18:00:00", self.record(support, alice))
        self.assertIn("A 區 · 含費單價 NT$1,800 · 可購 0 張", visible_text(self.get("/")))

    def test_account_allowance_can_skip_an_earlier_request_and_limit_the_recipient(self):
        self.configure(capacities=(2, 3))
        original = self.hold("carol", "A", 2)
        alice = self.register("alice", "A", 2)
        self.hold("alice", "B", 1)
        self.hold("bob", "B", 1)
        third_ticket = self.order_fields("bob", "B", 1)
        bob = self.register("bob", "A", 1)

        self.now += 45
        self.cancel(original)
        skipped = self.record(self.get("/me", "alice"), alice)
        self.assertIn("需求 2 張 · 狀態：候補中 · 登記時間：12/19 18:00:00", skipped)
        self.assertIn("需求 1 張 · 狀態：已獲配", self.record(self.get("/me", "bob"), bob))
        home = visible_text(self.get("/", "bob"))
        self.assertIn("剩餘購買額度：0 張", home)
        self.assertIn("A 區 · 含費單價 NT$1,800 · 可購 1 張", home)
        status, _, error = self.request("POST", "/order", "bob", **third_ticket)
        self.assertEqual(status, 409)
        self.assertIn("購買額度", error)
        self.hold("dan", "A", 1)

    def test_original_registration_traces_one_offer_with_a_fixed_deadline(self):
        for start_offset, offered_at, deadline in [(0, "18:01:00", "19:01:00"), (89 * 60, "19:30:00", "20:00:00")]:
            with self.subTest(offered_at=offered_at):
                self.now = self.start
                self.configure(capacities=(1, 0))
                self.now += start_offset
                original = self.hold("carol", "A", 1)
                wait_id = self.register("bob", "A", 1)
                self.now += 60
                self.cancel(original)

                expected = f"付款期限：12/19 {deadline}"
                self.assertIn(expected, self.record(self.get("/me", "bob"), wait_id))
                self.now += 60
                self.post("/cancel", "staff", order_id=original)
                trace = self.record(self.get("/support", "staff"), wait_id)
                self.assertIn(f"獲配時間：12/19 {offered_at}", trace)
                self.assertIn("操作者：system", trace)
                self.assertIn(expected, trace)
                self.assertIn(expected, self.record(self.get("/me", "bob"), wait_id))

    def test_support_can_account_for_a_public_release_when_no_registration_fits(self):
        self.configure(capacities=(1, 0))
        original = self.hold("carol", "A", 1)
        two_in_a = self.register("alice", "A", 2)
        one_in_b = self.register("bob", "B", 1)
        self.assertIn("A 區 · 可售配額 1 張 · 公開可購 0 張", visible_text(self.get("/support", "staff")))

        self.cancel(original)
        support = self.get("/support", "staff")
        self.assertIn("A 區 · 可售配額 1 張 · 公開可購 1 張", visible_text(support))
        self.assertIn("A 區 · 需求 2 張 · 狀態：候補中", self.record(support, two_in_a))
        self.assertIn("B 區 · 需求 1 張 · 狀態：候補中", self.record(support, one_in_b))
        self.assertIn("A 區 · 含費單價 NT$1,800 · 可購 1 張", visible_text(self.get("/")))
        self.hold("dan", "A", 1)
