from tests.test_allocation import AllocationJourney
from tests.test_orders import visible_text
from tests.test_waitlist import registration_forms, registration_ids


class RestoredAllowance(AllocationJourney):
    def queue_for_two_in_a_then_order_one_in_b(self):
        self.configure(capacities=(2, 1))
        order_a = self.hold("carol", "A", 2)
        wait_id = self.register("alice", "A", 2)
        self.now += 30
        order_b = self.hold("alice", "B", 1)
        return order_a, wait_id, order_b

    def test_stale_waitlist_registration_request_for_two_is_rejected_after_ordering_one_in_b(self):
        self.configure(capacities=(0, 2))
        entry, = registration_forms(self.get("/", "alice"))
        self.assertIn('name="zone" value="A"', entry)
        self.assertIn('value="2"', entry)
        registration_request = dict(zone="A", qty=2)

        self.hold("alice", "B", 1)
        current, = registration_forms(self.get("/", "alice"))
        self.assertNotIn('value="2"', current)
        code, _, error = self.request("POST", "/waitlist", "alice", **registration_request)
        self.assertTrue(400 <= code < 500, code)
        self.assertIn("剩餘購買額度", error)
        self.assertFalse(registration_ids(self.get("/me", "alice")))

        one = self.register("alice", "A", 1)
        self.assertIn("需求 1 張 · 狀態：候補中", self.record(self.get("/support", "staff"), one))

    def test_cancelling_b_immediately_offers_the_two_available_a_tickets_to_the_original_entry(self):
        order_a, wait_id, order_b = self.queue_for_two_in_a_then_order_one_in_b()
        self.now += 30
        self.cancel(order_a)
        home = visible_text(self.get("/", "alice"))
        self.assertIn("A 區 · 含費單價 NT$1,800 · 可購 2 張", home)
        self.assertIn("剩餘購買額度：1 張", home)
        for path, actor in (("/me", "alice"), ("/support", "staff")):
            with self.subTest(path=path):
                entry = self.record(self.get(path, actor), wait_id)
                self.assertIn("A 區 · 需求 2 張 · 狀態：候補中 · 登記時間：12/19 18:00:00", entry)
                self.assertIn("剩餘購買額度：1 張", entry)
                self.assertIn("保留原登記時間", entry)
                self.assertIn("整筆", entry)

        self.now += 30
        self.cancel(order_b)
        self.now += 15  # Distinguish the cancellation from the next page view.
        offered = self.record(self.get("/me", "alice"), wait_id)
        self.assertIn("A 區 · 需求 2 張 · 狀態：已獲配 · 登記時間：12/19 18:00:00", offered)
        self.assertIn("獲配時間：12/19 18:01:30", offered)
        home = visible_text(self.get("/", "alice"))
        self.assertIn("A 區 · 含費單價 NT$1,800 · 可購 0 張", home)
        self.assertIn("剩餘購買額度：0 張", home)

    def cancel_b_with_only_one_free_ticket_in_a(self, order_b, wait_id):
        one_free = "A 區 · 含費單價 NT$1,800 · 可購 1 張"
        self.assertIn(one_free, visible_text(self.get("/")))
        self.now += 30
        self.cancel(order_b)
        home = visible_text(self.get("/", "alice"))
        self.assertIn(one_free, home)
        self.assertIn("剩餘購買額度：2 張", home)
        entry = self.record(self.get("/me", "alice"), wait_id)
        self.assertIn("A 區 · 需求 2 張 · 狀態：候補中 · 登記時間：12/19 18:00:00", entry)
        self.assertIn("剩餘購買額度：2 張", entry)

    def test_restoring_allowance_leaves_another_buyers_pending_a_order_intact(self):
        order_a, wait_id, order_b = self.queue_for_two_in_a_then_order_one_in_b()
        self.cancel(order_a)
        bob_order = self.hold("bob", "A", 1)
        self.cancel_b_with_only_one_free_ticket_in_a(order_b, wait_id)
        self.assertIn(f"訂單號 {bob_order} A 區 · 1 張 · 待付款", visible_text(self.get("/me", "bob")))

    def test_restoring_allowance_leaves_the_later_buyers_one_ticket_offer_intact(self):
        order_a, wait_id, order_b = self.queue_for_two_in_a_then_order_one_in_b()
        bob_wait = self.register("bob", "A", 1)
        self.cancel(order_a)
        self.cancel_b_with_only_one_free_ticket_in_a(order_b, wait_id)
        offer = self.record(self.get("/me", "bob"), bob_wait)
        self.assertIn("A 區 · 需求 1 張 · 狀態：已獲配", offer)
        self.assertIn("獲配時間：12/19 18:00:30", offer)
