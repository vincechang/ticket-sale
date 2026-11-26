from tests.test_offer_checkout import CONTACT, OfferJourney
from tests.test_orders import OrderForm, order_ids, visible_text
from tests.test_waitlist import inbox, registration_ids


class OfferRelease(OfferJourney):
    def offer_to_alice_ahead_of_bob(self, qty=1):
        hold = self.hold(qty=qty)
        alice = self.register("alice", qty=qty)
        bob = self.register("bob", qty=qty)
        self.release(hold)
        return alice, bob, self.get("/support", "staff")

    def relinquish_fields(self, support, wait_id):
        return self.form_fields(self.record(support, wait_id), "/offer/relinquish")

    def checkout_fields(self, actor, link):
        return {**self.form_fields(self.get(link, actor), "/offer/checkout"), **CONTACT}

    def test_reassigned_offer_stays_in_the_inbox_as_a_receipt_without_a_checkout_link(self):
        for ending in ("withdrawn", "expired"):
            with self.subTest(ending=ending):
                self.now = self.start
                self.configure(capacities=(1, 0))
                alice, bob, support = self.offer_to_alice_ahead_of_bob()
                original = inbox(self.get("/me", "alice"))
                old_link = self.offer_link(original, alice)
                self.assertIn("開啟專屬獲配入口", original)
                if ending == "withdrawn":
                    self.post("/offer/relinquish", "staff", **self.relinquish_fields(support, alice))
                else:
                    self.now += 3600

                receipt = inbox(self.get("/me", "alice"))
                self.assertIn(f"{alice}：候補獲配通知", receipt)
                self.assertIn("付款期限：12/19 19:00:00", receipt)
                self.assertNotIn("<a ", receipt)
                self.assertEqual(self.request("GET", old_link, "alice")[0], 409)
                successor = inbox(self.get("/me", "bob"))
                self.assertIn("開啟專屬獲配入口", successor)
                live_link = self.offer_link(successor, bob)
                self.assertEqual(self.request("GET", live_link, "alice")[0], 404)
                fields = self.checkout_fields("bob", live_link)
                self.assertEqual(fields["wait_id"], bob)
                self.assertEqual(len(order_ids(self.post("/offer/checkout", "bob", **fields))), 1)

    def test_replaying_a_registration_form_after_checkout_or_withdrawal_keeps_the_original_entry(self):
        def registration(zone):
            return dict(self.form_fields(self.get("/", "alice"), "/waitlist", f'value="{zone}"'), qty=1)

        for ending in ("paid", "withdrawn"):
            with self.subTest(ending=ending):
                self.configure(capacities=(1, 0))
                hold = self.hold()
                original_form = registration("A")
                original, = registration_ids(self.post("/waitlist", "alice", **original_form))
                same_demand = registration("A")
                self.post("/waitlist", "alice", **same_demand)
                self.register("bob")
                self.release(hold)
                if ending == "paid":
                    link = self.offer_link(inbox(self.get("/me", "alice")), original)
                    pending = self.post("/offer/checkout", "alice", **self.checkout_fields("alice", link))
                    self.post("/pay", "alice", **self.form_fields(pending, "/pay"), outcome="success")
                else:
                    support = self.get("/support", "staff")
                    self.post("/offer/relinquish", "staff", **self.relinquish_fields(support, original))

                replay = self.post("/waitlist", "alice", **original_form)
                self.assertEqual(registration_ids(replay), {original})
                self.assertEqual(inbox(replay).count("候補登記信"), 1)
                changed = self.post("/waitlist", "alice", **registration("B"))
                newer, = registration_ids(changed) - {original}
                for old_form in (same_demand, original_form):
                    replay = self.post("/waitlist", "alice", **old_form)
                    self.assertEqual(registration_ids(replay), {original, newer})
                    self.assertIn("狀態：候補中", self.record(replay, newer))
                    self.assertEqual(inbox(replay).count("候補登記信"), 2)
                fresh = self.post("/waitlist", "alice", **registration("A"))
                new, = registration_ids(fresh) - {original, newer}
                self.assertIn("狀態：候補中", self.record(fresh, new))

    def test_staff_relinquishes_the_selected_whole_offer_once(self):
        self.configure(capacities=(2, 2))
        alice, bob, support = self.offer_to_alice_ahead_of_bob(qty=2)
        relinquish = self.relinquish_fields(support, alice)
        self.assertEqual(relinquish, {"wait_id": alice})
        self.assertNotIn('action="/offer/relinquish"', self.record(support, bob))
        self.assertEqual(self.request("POST", "/offer/relinquish", "staff", wait_id=bob)[0], 409)
        self.assertEqual(self.request("POST", "/offer/relinquish", "staff", wait_id="W-MISSING")[0], 404)

        buyer = self.get("/me", "alice")
        personal = self.record(buyer, alice)
        self.assertIn("聯絡客服", visible_text(personal))
        self.assertNotIn('action="/offer/relinquish"', buyer)
        links = [self.offer_link(part, alice) for part in (personal, inbox(buyer))]
        checkout = self.checkout_fields("alice", links[0])
        self.assertIn("剩餘購買額度：0 張", visible_text(self.get("/", "alice")))
        for actor in ("", "alice", "bob", "ops"):
            self.assertEqual(self.request("POST", "/offer/relinquish", actor, **relinquish)[0], 403)

        self.now += 37
        support = self.post("/offer/relinquish", "staff", **relinquish, qty=1, zone="B", account="bob")
        self.assertIn("A 區 · 可售配額 2 張 · 公開可購 0 張", visible_text(support))
        self.assertIn("狀態：已獲配", self.record(support, bob))
        self.assertIn("剩餘購買額度：2 張", visible_text(self.get("/", "alice")))
        self.now += 10
        retry = self.post("/offer/relinquish", "staff", **relinquish)
        for page in (support, retry):
            record = visible_text(self.record(page, alice))
            for detail in ("狀態：已放棄獲配", "釋回時間：12/19 18:00:37（臺灣） · 操作者：staff",
                           "A 區釋回 2 張", "本人請客服放棄獲配"):
                self.assertIn(detail, record)
            self.assertEqual(page.count(f'<article id="{alice}">'), 1)
            self.assertEqual(record.count("釋回時間："), 1)
        for url in links:
            self.assertEqual(self.request("GET", url, "alice")[0], 409)
        self.assertEqual(self.request("POST", "/offer/checkout", "alice", **checkout)[0], 409)
        self.assertFalse(order_ids(self.get("/me", "alice")))

    def test_first_visit_at_the_deadline_gives_the_next_buyer_the_exclusive_offer(self):
        self.configure(capacities=(1, 1))
        public = OrderForm(self.get("/", "dan")).fields
        public.update(zone="A", qty=1, **CONTACT)
        hold = self.hold()
        alice = self.register("alice")
        bob = self.register("bob")
        self.now += 40
        self.release(hold)
        support = self.get("/support", "staff")
        relinquish = self.relinquish_fields(support, alice)
        buyer = self.get("/me", "alice")
        links = [self.offer_link(part, alice) for part in (self.record(buyer, alice), inbox(buyer))]
        self.now += 3599
        checkout = self.checkout_fields("alice", links[0])
        self.assertNotIn("候補獲配通知", inbox(self.get("/me", "bob")))

        self.now += 1
        successor = self.get("/me", "bob")
        self.assertIn("狀態：已獲配", self.record(successor, bob))
        self.assertEqual(inbox(successor).count("候補獲配通知"), 1)
        self.assertEqual(self.request("POST", "/order", "dan", **public)[0], 409)
        self.assertIn("A 區 · 含費單價 NT$1,800 · 可購 0 張", visible_text(self.get("/")))
        self.assertIn("剩餘購買額度：2 張", visible_text(self.get("/", "alice")))
        self.assertEqual(self.request("POST", "/offer/relinquish", "staff", **relinquish)[0], 409)
        for url in links:
            self.assertEqual(self.request("GET", url, "alice")[0], 409)
        self.assertEqual(self.request("POST", "/offer/checkout", "alice", **checkout)[0], 409)
        self.assertFalse(order_ids(self.get("/me", "alice")))

        self.now += 20
        support = self.get("/support", "staff")
        record = visible_text(self.record(support, alice))
        for detail in ("狀態：獲配已逾期", "釋回時間：12/19 19:00:40（臺灣） · 操作者：system",
                       "A 區釋回 1 張", "獲配逾期未結帳"):
            self.assertIn(detail, record)
        self.assertEqual(support.count(f'<article id="{alice}">'), 1)
        self.assertNotIn('action="/offer/relinquish"', self.record(support, alice))
        self.assertIn("A 區 · 可售配額 1 張 · 公開可購 0 張", visible_text(support))

    def test_a_former_recipient_rejoins_at_the_tail_and_only_the_new_offer_can_checkout(self):
        for ending in ("已放棄獲配", "獲配已逾期"):
            with self.subTest(ending=ending):
                self.now = self.start
                self.configure(capacities=(1, 1))
                hold = self.hold()
                original = self.register("alice")
                bob = self.register("bob")
                dan = self.register("dan")
                self.release(hold)
                support = self.get("/support", "staff")
                old_link = self.offer_link(inbox(self.get("/me", "alice")), original)
                old_checkout = self.checkout_fields("alice", old_link)
                if ending == "已放棄獲配":
                    self.post("/offer/relinquish", "staff", **self.relinquish_fields(support, original))
                else:
                    self.now += 3600
                entry = self.form_fields(self.get("/", "alice"), "/waitlist", 'name="zone" value="A"')
                history = self.post("/waitlist", "alice", **entry, qty=1)
                new, = registration_ids(history) - {original}
                self.assertIn("狀態：" + ending, self.record(history, original))
                self.assertIn("狀態：候補中", self.record(history, new))

                support = self.get("/support", "staff")
                for ahead in (bob, dan):
                    self.assertIn("狀態：候補中", self.record(support, new))
                    support = self.post("/offer/relinquish", "staff", **self.relinquish_fields(support, ahead))
                self.assertIn("狀態：已獲配", self.record(support, new))
                self.assertIn("狀態：" + ending, self.record(support, original))
                self.assertEqual(self.request("GET", old_link, "alice")[0], 409)
                self.assertEqual(self.request("POST", "/offer/checkout", "alice", **old_checkout)[0], 409)
                buyer = self.get("/me", "alice")
                self.assertFalse(order_ids(buyer))
                link = self.offer_link(self.record(buyer, new), new)
                pending = self.post("/offer/checkout", "alice", **self.checkout_fields("alice", link))
                self.assertEqual(len(order_ids(pending)), 1)
                self.assertIn("狀態：已確認結帳", self.record(pending, new))

    def test_a_stale_staff_form_cannot_release_a_pending_or_confirming_order(self):
        self.configure(capacities=(1, 1))
        alice, bob, support = self.offer_to_alice_ahead_of_bob()
        relinquish = self.relinquish_fields(support, alice)
        link = self.offer_link(inbox(self.get("/me", "alice")), alice)
        self.now += 3599
        pending = self.post("/offer/checkout", "alice", **self.checkout_fields("alice", link))
        order_id, = order_ids(pending)
        self.assertEqual(self.request("POST", "/offer/relinquish", "staff", **relinquish)[0], 409)
        card = self.order_card(self.get(link, "alice"), order_id)
        self.assertIn("A 區 · 1 張 · 待付款", visible_text(card))
        payment = self.form_fields(card, "/pay")
        self.post("/pay", "alice", **payment, outcome="unknown")

        self.now += 1
        self.assertEqual(self.request("POST", "/offer/relinquish", "staff", **relinquish)[0], 409)
        self.assertIn("A 區 · 1 張 · 付款確認中", visible_text(self.order_card(self.get(link, "alice"), order_id)))
        support = self.get("/support", "staff")
        record = self.record(support, alice)
        self.assertIn("狀態：已確認結帳", record)
        self.assertNotIn('action="/offer/relinquish"', record)
        self.assertNotIn("釋回時間", record)
        self.assertIn("狀態：候補中", self.record(support, bob))
        self.assertIn("A 區 · 可售配額 1 張 · 公開可購 0 張", visible_text(support))

    def test_an_offer_expires_at_the_sale_cutoff_without_inviting_the_next_buyer(self):
        self.configure(capacities=(1, 1), seconds=60)
        alice, bob, support = self.offer_to_alice_ahead_of_bob()
        stale = self.relinquish_fields(support, alice)
        self.now += 60
        self.assertEqual(self.request("POST", "/offer/relinquish", "staff", **stale)[0], 409)
        support = self.get("/support", "staff")
        self.assertIn("狀態：獲配已逾期", self.record(support, alice))
        self.assertIn("狀態：候補中", self.record(support, bob))
        self.assertNotIn("候補獲配通知", inbox(self.get("/me", "bob")))
        self.assertIn("剩餘購買額度：2 張", visible_text(self.get("/", "alice")))

    def test_two_staff_submissions_racing_buyer_checkout_have_one_outcome(self):
        for seconds in (3599, 3600):
            with self.subTest(seconds=seconds):
                self.now = self.start
                self.configure(capacities=(1, 1))
                alice, bob, support = self.offer_to_alice_ahead_of_bob()
                form = self.relinquish_fields(support, alice)
                link = self.offer_link(inbox(self.get("/me", "alice")), alice)
                checkout = self.checkout_fields("alice", link)
                self.now += seconds
                first, repeat, buyer = self.submit_together([
                    ("/offer/relinquish", "staff", form), ("/offer/relinquish", "staff", form),
                    ("/offer/checkout", "alice", checkout),
                ])
                self.assertEqual(first[0], repeat[0])
                if seconds == 3600:
                    self.assertEqual((first[0], buyer[0]), (409, 409))
                    ended = "獲配已逾期"
                else:
                    self.assertCountEqual((first[0], buyer[0]), (303, 409))
                    ended = "已確認結帳" if buyer[0] == 303 else "已放棄獲配"

                ordered = buyer[0] == 303
                support = self.get("/support", "staff")
                self.assertIn("狀態：" + ended, self.record(support, alice))
                self.assertEqual(support.count(f'<article id="{alice}">'), 1)
                self.assertEqual(len(order_ids(self.get("/me", "alice"))), 1 if ordered else 0)
                self.assertIn("狀態：" + ("候補中" if ordered else "已獲配"), self.record(support, bob))
                self.assertEqual(inbox(self.get("/me", "bob")).count("候補獲配通知"), 0 if ordered else 1)
                self.assertIn("A 區 · 可售配額 1 張 · 公開可購 0 張", visible_text(support))
