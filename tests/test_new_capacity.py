import re
from urllib.parse import urlencode

from tests.journey import Journey
from tests.test_orders import OrderForm, order_ids, visible_text
from tests.test_waitlist import registration_forms
from ticketing.web import Application


class NewPublicCapacity(Journey):
    def adjustment(self, source, zone, qty, price):
        page = self.get("/ops", "ops")
        match = re.search(r'<form method="post" action="/ops/capacity">(.*?)</form>', page, re.S)
        self.assertIsNotNone(match, "營運頁缺少核定名額表單")
        for field in ("source", "zone", "qty", "price"):
            self.assertIn(f'name="{field}"', match[1])
        self.assertIn(f'value="{source}"', match[1])
        key = re.search(r'name="request_key" value="([^"]+)"', match[1])[1]
        return dict(source=source, zone=zone, qty=qty, price=price, request_key=key)

    def order_fields(self, actor, zone, qty):
        fields = OrderForm(self.get("/", actor)).fields
        self.assertIn("request_key", fields)
        fields.update(zone=zone, qty=qty, name=actor, email=f"{actor}@example.test", phone="0912345678")
        return fields

    def register(self, actor, zone, qty):
        self.assertTrue(any(f'name="zone" value="{zone}"' in form
                            for form in registration_forms(self.get("/", actor))))
        self.post("/waitlist", actor, zone=zone, qty=qty)

    def other_price_choice(self, page, price):
        option = re.search(rf'<option value="([^"]+)"[^>]*>A 區 · 另批核定 NT\${price}／張', page)
        self.assertIsNotNone(option, f"購票表單缺少另批核定單價 NT${price}")
        return option[1]

    def test_approved_increase_is_public_and_traceable_without_issuing_any_tickets(self):
        self.configure(capacities=(2, 0), reserves=(3, 1))
        self.now += 23
        fields = self.adjustment("increase", "A", 1, 1800)
        receipt = self.post("/ops/capacity", "ops", **fields)
        for page in (receipt, self.get("/support", "staff")):
            self.assertIn("A 區 · 可售配額 3 張 · 公開可購 3 張 · 保留量 3 張 · 場容 160 人", visible_text(page))
            self.assertIn(fields["request_key"], page)
        self.assertIn("A 區 · 含費單價 NT$1,800 · 可購 3 張", visible_text(self.get("/")))
        self.assertFalse(order_ids(self.get("/me", "alice")))
        self.assertNotRegex(self.get("/support", "staff"), r"\b[OT]-[0-9A-F]{12}\b")

        support = self.get("/support?" + urlencode({"capacity_ref": fields["request_key"]}), "staff")
        self.assertIn('name="capacity_ref"', support)
        for detail in ("來源：主辦增加配額", "A 區 · 1 張", "含費單價 NT$1,800",
                       "操作者：ops", "12/19 18:00:23"):
            self.assertIn(detail, visible_text(support))
        missing = self.get("/support?capacity_ref=missing", "staff")
        self.assertNotIn(fields["request_key"], missing)

    def test_first_seed_checks_sale_quota_plus_actual_reserves_and_reopen_keeps_existing_stock(self):
        for zone, quotas in (("A", (160, 0)), ("B", (0, 240))):
            with self.subTest(zone=zone):
                with self.assertRaisesRegex(ValueError, zone + " 區.*場容"):
                    self.configure(capacities=quotas, reserves=(1, 1))

        self.configure(capacities=(160, 238), reserves=(0, 2))
        # Initial options apply only to a new zone, including when reopening at the venue limit.
        self.app = Application(self.app.database, capacities=(160, 240), clock=lambda: self.now)
        stock = visible_text(self.get("/ops", "ops"))
        self.assertIn("A 區 · 可售配額 160 張 · 公開可購 160 張 · 保留量 0 張", stock)
        self.assertIn("B 區 · 可售配額 238 張 · 公開可購 238 張 · 保留量 2 張", stock)
        receipt = self.post("/ops/capacity", "ops", **self.adjustment("reserve", "B", 2, 1200))
        self.assertIn("B 區 · 可售配額 240 張 · 公開可購 240 張 · 保留量 0 張", visible_text(receipt))

    def test_reserve_conversion_and_original_order_release_feed_one_whole_request_at_a_time(self):
        self.configure(capacities=(1, 0), reserves=(1, 1))
        original, = order_ids(self.post("/order", "carol", **self.order_fields("carol", "A", 1)))
        self.register("alice", "A", 2)
        self.now += 5
        self.register("bob", "A", 1)
        self.register("dan", "B", 1)

        self.now += 12
        moved = self.adjustment("reserve", "A", 1, 1800)
        self.post("/ops/capacity", "ops", **moved)
        support = visible_text(self.get(f'/support?capacity_ref={moved["request_key"]}', "staff"))
        for detail in ("來源：保留量轉公售 · A 區 · 1 張", "操作者：ops · 時間：12/19 18:00:17",
                       "A 區 · 可售配額 2 張 · 公開可購 0 張 · 保留量 0 張 · 場容 160 人"):
            self.assertIn(detail, support)
        self.assertIn("狀態：已獲配", self.get("/me", "bob"))
        self.assertIn("狀態：候補中", self.get("/me", "alice"))
        self.assertIn("狀態：候補中", self.get("/me", "dan"))
        self.assertIn("A 區 · 含費單價 NT$1,800 · 可購 0 張", visible_text(self.get("/")))

        cancelled = visible_text(self.post("/cancel", "staff", order_id=original))
        for detail in (original, "來源：原名額釋回", "A 區釋回 1 張", "操作者：staff",
                       "A 區 · 可售配額 2 張 · 公開可購 1 張 · 保留量 0 張 · 場容 160 人"):
            self.assertIn(detail, cancelled)
        self.post("/ops/capacity", "ops", **self.adjustment("increase", "A", 1, 1800))
        self.assertIn("A 區 · 需求 2 張 · 狀態：已獲配", visible_text(self.get("/me", "alice")))
        self.assertIn("狀態：候補中", self.get("/me", "dan"))
        self.assertIn("A 區 · 可售配額 3 張 · 公開可購 0 張 · 保留量 0 張",
                      visible_text(self.get("/ops", "ops")))

    def test_other_prices_have_separate_quantities_and_a_buyer_must_explicitly_choose_one(self):
        self.configure(capacities=(1, 0), reserves=(2, 1))
        original_price_form = self.order_fields("dan", "A", 1)
        self.post("/order", "carol", **self.order_fields("carol", "A", 1))
        self.register("alice", "A", 1)
        self.register("bob", "B", 1)
        self.post("/ops/capacity", "ops", **self.adjustment("reserve", "A", 2, 1200))
        self.post("/ops/capacity", "ops", **self.adjustment("increase", "A", 1, 1700))

        for actor in ("alice", "bob"):
            self.assertIn("狀態：候補中", self.get("/me", actor))
        for path, actor in (("/ops", "ops"), ("/support", "staff")):
            totals = visible_text(self.get(path, actor))
            self.assertIn("A 區 · 可售配額 4 張 · 公開可購 3 張 · 保留量 0 張", totals)
            for price, quota, available in [("1,800", 1, 0), ("1,200", 2, 2), ("1,700", 1, 1)]:
                self.assertIn(f"A 區 · 含費單價 NT${price} · 配額 {quota} 張 · 公開可購 {available} 張", totals)

        page = self.get("/", "dan")
        self.assertIn('<option value="" disabled selected>請選擇票區與單價</option>', page)
        for detail in ("A 區 · 含費單價 NT$1,800 · 可購 0 張", "B 區 · 含費單價 NT$1,200 · 可購 0 張",
                       "A 區 · 另批核定含費單價 NT$1,200 · 可購 2 張", "A 區 · 另批核定含費單價 NT$1,700 · 可購 1 張"):
            self.assertIn(detail, visible_text(page))
        self.assertEqual(self.request("POST", "/order", "dan", **original_price_form, price=1200)[0], 409)
        too_many = self.order_fields("dan", self.other_price_choice(page, "1,700"), 2)
        self.assertEqual(self.request("POST", "/order", "dan", **too_many)[0], 409)
        selected = self.order_fields("dan", self.other_price_choice(page, "1,200"), 2)
        checkout = self.post("/order", "dan", **selected, price=1800)
        self.assertIn("含費單價 NT$1,200 · 合計 NT$2,400", visible_text(checkout))
        order_id, = order_ids(checkout)
        paid = self.post("/pay", "dan", order_id=order_id, outcome="success")
        ticket = re.search(r'href="(/me\?ticket=[^"]+)"', paid)[1]
        self.assertIn("A 區 · 含費單價 NT$1,200", visible_text(self.get(ticket, "dan")))
        self.assertIn("A 區 · 另批核定含費單價 NT$1,700 · 可購 1 張", visible_text(self.get("/")))
        self.post("/ops/capacity", "ops", **self.adjustment("increase", "A", 1, 1800))
        self.assertIn("狀態：已獲配", self.get("/me", "alice"))
        self.assertIn("狀態：候補中", self.get("/me", "bob"))

    def test_waiters_keep_the_price_they_selected_when_another_batch_is_added_or_released(self):
        self.configure(capacities=(0, 1), reserves=(1, 0))
        self.register("alice", "A", 1)
        self.post("/ops/capacity", "ops", **self.adjustment("reserve", "A", 1, 1450))
        choice = self.other_price_choice(self.get("/", "carol"), "1,450")
        original, = order_ids(self.post("/order", "carol", **self.order_fields("carol", choice, 1)))
        self.now += 10
        self.register("bob", choice, 2)
        self.register("dan", choice, 1)
        self.assertIn("登記含費單價 NT$1,450", visible_text(self.get("/me", "bob")))

        self.post("/ops/capacity", "ops", **self.adjustment("increase", "A", 1, 1450))
        self.assertIn("狀態：候補中", self.get("/me", "alice"))
        self.assertIn("狀態：候補中", self.get("/me", "bob"))
        self.assertIn("狀態：已獲配", self.get("/me", "dan"))
        self.post("/cancel", "staff", order_id=original)
        self.assertIn("A 區 · 另批核定含費單價 NT$1,450 · 可購 1 張", visible_text(self.get("/")))
        self.post("/ops/capacity", "ops", **self.adjustment("increase", "A", 1, 1450))
        awarded = self.get("/me", "bob")
        self.assertIn("A 區 · 需求 2 張 · 狀態：已獲配", visible_text(awarded))
        link = re.search(r'href="(/me\?offer=[^"]+)"', awarded)[1]
        entry = self.get(link, "bob")
        self.assertIn("A 區 · 2 張 · 含費單價 NT$1,450", visible_text(entry))
        wait_id = re.search(r'action="/offer/checkout">.*?name="wait_id" value="([^"]+)"', entry, re.S)[1]
        order = self.post("/offer/checkout", "bob", wait_id=wait_id, name="Bob", email="bob@example.test",
                          phone="0912345678", price=1800)
        self.assertIn("含費單價 NT$1,450 · 合計 NT$2,900", visible_text(order))
        self.assertIn("A 區 · 另批核定含費單價 NT$1,450 · 可購 0 張", visible_text(self.get("/")))
        self.assertIn("狀態：候補中", self.get("/me", "alice"))

    def test_a_publicly_available_price_closes_all_new_waitlist_entries_for_its_zone(self):
        self.configure(capacities=(0, 1))
        self.register("alice", "A", 1)
        entry, = registration_forms(self.get("/", "bob"))
        stale = dict(re.findall(r'<input\b[^>]*name="([^"]+)" value="([^"]*)"', entry))
        self.post("/ops/capacity", "ops", **self.adjustment("increase", "A", 1, 1450))

        status, _, _ = self.request("POST", "/waitlist", "bob", **stale, qty=1)
        self.assertTrue(400 <= status < 500, status)
        self.assertFalse(registration_forms(self.get("/", "bob")))
        self.assertNotIn("候補登記編號：", self.get("/me", "bob"))
        self.assertIn("狀態：候補中", self.get("/me", "alice"))

    def test_invalid_or_unauthorized_adjustments_leave_both_balances_and_history_intact(self):
        self.configure(capacities=(157, 0), reserves=(2, 1))
        fields = self.adjustment("increase", "A", 1, 1800)
        for actor in ("", "alice", "staff"):
            self.assertEqual(self.request("POST", "/ops/capacity", actor, **fields)[0], 403)
        for change in ({"source": "credential"}, {"zone": "C"}, {"qty": "1.5"}, {"qty": 0}, {"qty": -1},
                       {"qty": str(2**63)}, {"price": ""}, {"price": 0}, {"price": "1.5"}, {"price": str(2**63)},
                       {"request_key": ""}):
            with self.subTest(change=change):
                self.assertEqual(self.request("POST", "/ops/capacity", "ops", **dict(fields, **change))[0], 400)
        for change in ({"qty": 2}, {"source": "reserve", "zone": "B", "qty": 2}):
            with self.subTest(change=change):
                self.assertEqual(self.request("POST", "/ops/capacity", "ops", **dict(fields, **change))[0], 409)
        support = self.get("/support", "staff")
        self.assertNotIn(fields["request_key"], support)
        self.assertIn("A 區 · 可售配額 157 張 · 公開可購 157 張 · 保留量 2 張", visible_text(support))
        self.assertIn("B 區 · 可售配額 0 張 · 公開可購 0 張 · 保留量 1 張", visible_text(support))
        approved = self.post("/ops/capacity", "ops", **fields)
        self.assertIn("A 區 · 可售配額 158 張 · 公開可購 158 張 · 保留量 2 張", visible_text(approved))

    def test_replaying_an_approval_reopens_one_receipt_and_cannot_spend_reserves_twice(self):
        self.configure(capacities=(0, 0), reserves=(1, 2))
        fields = self.adjustment("reserve", "B", 1, 1250)
        self.post("/ops/capacity", "ops", **fields)
        self.now += 17
        self.post("/ops/capacity", "ops", **fields)
        self.assertEqual(self.request("POST", "/ops/capacity", "ops", **dict(fields, price=1200))[0], 409)
        trace = visible_text(self.get(f'/support?capacity_ref={fields["request_key"]}', "staff"))
        self.assertEqual(trace.count("來源：保留量轉公售"), 1)
        self.assertIn("操作者：ops · 時間：12/19 18:00:00", trace)
        self.assertIn("B 區 · 可售配額 1 張 · 公開可購 1 張 · 保留量 1 張", trace)
