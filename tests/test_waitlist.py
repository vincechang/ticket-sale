import re

from tests.journey import Journey


def registration_forms(page):
    return re.findall(r'<form\b[^>]*\baction="/waitlist"[^>]*>.*?</form>', page, re.S)


def registration_ids(page):
    return set(re.findall(r'\bW-[A-Za-z0-9-]+', page))


def inbox(page):
    return re.search(r'<h2>本機信箱</h2>(.*?)</section>', page, re.S)[1]


class WaitlistRegistration(Journey):
    def test_each_sold_out_public_zone_has_its_own_entry(self):
        for capacities, expected in [((0, 0), ["A", "B"]), ((1, 0), ["B"]), ((1, 1), [])]:
            with self.subTest(capacities=capacities):
                self.configure(capacities=capacities)
                forms = registration_forms(self.get("/", "alice"))
                self.assertCountEqual(
                    [re.search(r'name="zone" value="([^"]+)"', entry)[1] for entry in forms],
                    expected,
                )
                for entry in forms:
                    self.assertIn('method="post"', entry)
                    self.assertIn('name="qty"', entry)

    def test_registration_gives_the_buyer_progress_and_a_queue_only_receipt(self):
        self.configure(capacities=(0, 0))
        page = self.post("/waitlist", "alice", zone="A", qty=2)
        wait_id, = registration_ids(page)
        self.assertIn(f"候補登記編號：{wait_id}", page)
        self.assertIn("A 區", page)
        self.assertIn("需求 2 張", page)
        self.assertIn("狀態：候補中", page)
        self.assertNotRegex(page, r"第\s*\d+\s*名")
        receipt = inbox(page)
        self.assertIn(wait_id, receipt)
        self.assertIn("僅取得排隊資格", receipt)
        self.assertNotRegex(page, r'\b[OT]-[A-Za-z0-9-]+|action="/pay"')
        self.assertNotIn(wait_id, self.get("/me", "bob"))

    def test_repeat_keeps_the_same_registration_time_and_single_receipt(self):
        self.configure(capacities=(0, 0))
        first = self.post("/waitlist", "alice", zone="A", qty=2)
        self.now += 60
        repeat = self.post("/waitlist", "alice", zone="A", qty=2)
        self.assertEqual(registration_ids(repeat), registration_ids(first))
        self.assertEqual(inbox(repeat), inbox(first))
        self.assertIn("登記時間：12/19 18:00:00", repeat)
        self.assertIn("需求 2 張", repeat)

    def test_replaying_a_pre_upgrade_registration_form_leaves_a_newer_demand_at_its_place(self):
        self.configure(capacities=(0, 0))
        old_form = dict(zone="A", qty=1)  # The previously issued form had no request key.
        original, = registration_ids(self.post("/waitlist", "alice", **old_form))
        newer, = registration_ids(self.post("/waitlist", "alice", zone="B", qty=1)) - {original}
        replay = self.post("/waitlist", "alice", **old_form)
        self.assertEqual(registration_ids(replay), {original, newer})
        self.assertEqual(inbox(replay).count("候補登記信"), 2)
        self.assertIn("B 區 · 需求 1 張 · 狀態：候補中", replay)

        fresh = next(entry for entry in registration_forms(self.get("/", "alice")) if 'value="A"' in entry)
        fields = dict(re.findall(r'<input\b[^>]*name="([^"]+)" value="([^"]*)"', fresh))
        rejoined = self.post("/waitlist", "alice", **fields, qty=1)
        self.assertEqual(len(registration_ids(rejoined)), 3)
        self.assertIn("A 區 · 需求 1 張 · 狀態：候補中", rejoined)

    def test_switching_zone_or_quantity_rejoins_after_other_buyers_and_keeps_history(self):
        self.configure(capacities=(0, 0))
        original, = registration_ids(self.post("/waitlist", "alice", zone="A", qty=1))
        self.now += 60
        earlier, = registration_ids(self.post("/waitlist", "bob", zone="B", qty=2))
        self.now += 60
        page = self.post("/waitlist", "alice", zone="B", qty=1)
        moved, = registration_ids(page) - {original}
        self.now += 60
        page = self.post("/waitlist", "alice", zone="B", qty=2)
        changed, = registration_ids(page) - {original, moved}
        self.assertNotIn(earlier, page)
        self.assertEqual(page.count("狀態：候補中"), 1)

        support = self.get("/support", "staff")
        for ref, account, request, state, time in [
            (original, "alice", "A 區 · 需求 1 張", "已更換需求", "18:00:00"),
            (earlier, "bob", "B 區 · 需求 2 張", "候補中", "18:01:00"),
            (moved, "alice", "B 區 · 需求 1 張", "已更換需求", "18:02:00"),
            (changed, "alice", "B 區 · 需求 2 張", "候補中", "18:03:00"),
        ]:
            with self.subTest(ref=ref):
                record = re.search(rf'候補登記編號：{ref}(.*?)</article>', support, re.S)[1]
                for text in (account, request, f"狀態：{state}", f"登記時間：12/19 {time}"):
                    self.assertIn(text, record)
        self.assertIn("隊尾", self.get("/", "alice"))

    def test_invalid_or_still_available_request_preserves_the_waiting_registration(self):
        self.configure(capacities=(0, 1))
        first = self.post("/waitlist", "alice", zone="A", qty=2)
        for data in [dict(zone="B", qty=1), dict(zone="C", qty=1), dict(zone="A", qty=0),
                     dict(zone="A", qty=3), dict(zone="A", qty="1.5"), dict(zone="A")]:
            with self.subTest(data=data):
                code, _, _ = self.request("POST", "/waitlist", "alice", **data)
                self.assertTrue(400 <= code < 500, code)
        page = self.get("/me", "alice")
        self.assertEqual(inbox(page), inbox(first))
        self.assertEqual(registration_ids(page), registration_ids(first))
        self.assertIn("狀態：候補中", page)

    def test_only_a_buyer_post_can_register(self):
        self.configure(capacities=(0, 0))
        for actor in ("", "staff", "ops"):
            with self.subTest(actor=actor):
                code, _, _ = self.request("POST", "/waitlist", actor, zone="A", qty=1)
                self.assertEqual(code, 403)
                self.assertFalse(registration_forms(self.get("/", actor)))
        code, _, _ = self.request("GET", "/waitlist?zone=A&qty=1", "alice")
        self.assertIn(code, (404, 405))
        self.get("/?zone=A&qty=1", "alice")
        self.assertFalse(registration_ids(self.get("/support", "staff")))
        self.assertEqual(self.request("GET", "/support", "alice")[0], 403)

    def test_cutoff_stops_new_registrations_and_changes_without_losing_history(self):
        self.configure(capacities=(0, 0), seconds=60)
        self.now += 59
        first = self.post("/waitlist", "alice", zone="A", qty=1)
        self.now += 1
        for actor in ("alice", "bob"):
            with self.subTest(actor=actor):
                code, _, _ = self.request("POST", "/waitlist", actor, zone="B", qty=2)
                self.assertTrue(400 <= code < 500, code)
                self.assertFalse(registration_forms(self.get("/", actor)))
        self.assertEqual(inbox(self.get("/me", "alice")), inbox(first))
        self.assertEqual(registration_ids(self.get("/support", "staff")), registration_ids(first))

    def test_waiting_for_two_tickets_does_not_use_the_buyers_allowance(self):
        self.configure(capacities=(0, 0))
        self.post("/waitlist", "alice", zone="A", qty=2)
        page = self.get("/", "alice")
        self.assertIn("剩餘購買額度：2 張", page)
        for entry in registration_forms(page):
            self.assertIn('value="2"', entry)
        changed = self.post("/waitlist", "alice", zone="B", qty=2)
        self.assertIn("B 區 · 需求 2 張 · 狀態：候補中", changed)
