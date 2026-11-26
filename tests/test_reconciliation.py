import re
from html import unescape
from urllib.parse import parse_qs, urlencode, urlsplit

from tests.test_allocation import AllocationJourney
from tests.test_orders import OrderForm, order_ids, visible_text
from tests.test_transfers import ticket_links
from tests.test_waitlist import inbox, registration_ids


class Reconciliation(AllocationJourney):
    def tick_during_next_request(self, seconds):
        first_read = iter([self.start + seconds])
        self.now = self.start + seconds + 1
        self.app.clock = lambda: next(first_read, self.now)

    def lookup(self, query):
        return self.get("/support?" + urlencode({"q": query}), "staff")

    def follow_record(self, page, ref):
        for href in re.findall(r'<a href="([^"]+)"', page):
            url = urlsplit(unescape(href))
            if url.path == "/support" and parse_qs(url.query).get("q") == [ref]:
                return self.get(url.geturl(), "staff")
        self.fail(f"查詢紀錄缺少 {ref} 的客服連結")

    def submit(self, page, actor, path, ref="", **values):
        forms = re.findall(rf'<form method="post" action="{re.escape(path)}">(.*?)</form>', page, re.S)
        fields, = (fields for fields in forms if not ref or f'value="{ref}"' in fields)
        data = {name: unescape(value) for name, value in
                re.findall(r'<input\b[^>]*name="([^"]+)"[^>]*\bvalue="([^"]*)"', fields)}
        data.update(values)
        return self.post(path, actor, **data)

    def assert_zone(self, zone, *, free, waiting=0, demand=0, offered=0, pending=0, confirming=0, sold=0):
        page = self.get("/ops", "ops")
        rows = [visible_text(row) for row in re.findall(r"<li>(.*?)</li>", page, re.S)]
        row = next((row for row in rows if row.startswith(f"{zone} 區 · 可售配額")), "")
        self.assertTrue(row, f"營運缺少 {zone} 區對帳")
        for detail in (f"公開可購 {free} 張", f"候補 {waiting} 筆／需求 {demand} 張", f"候補獲配 {offered} 張",
                       f"待付款 {pending} 張", f"付款確認中 {confirming} 張", f"已售 {sold} 張"):
            self.assertIn(detail, row)
        prices = re.findall(rf"{zone} 區 · (?:另批核定)?含費單價 NT\$[\d,]+ · 可購 (\d+) 張",
                            visible_text(self.get("/")))
        self.assertTrue(prices, "首頁沒有列出此區的核定價格")
        self.assertEqual(sum(map(int, prices)), free)

    def test_each_same_second_release_leads_to_its_actual_recipient(self):
        self.configure(capacities=(2, 0))
        carol = self.hold("carol", "A", 1)
        dan = self.hold("dan", "A", 1)
        alice = self.register("alice", "A", 1)
        bob = self.register("bob", "A", 1)
        self.now += 12
        self.cancel(dan)
        self.cancel(carol)

        for original, recipient, other in ((dan, alice, bob), (carol, bob, alice)):
            with self.subTest(original=original):
                page = self.lookup(original)
                order = re.search(rf"訂單號 {original}(.*?)</article>", page, re.S)[1]
                for detail in ("A 區釋回 1 張", "取消時間：12/19 18:00:12", "操作者：staff"):
                    self.assertIn(detail, visible_text(order))
                self.assertNotIn(other, order)
                destination = self.follow_record(order, recipient)
                self.assertIn("獲配通知：已寄送", self.record(destination, recipient))

    def test_public_successors_are_linked_per_order_even_when_the_same_buyer_takes_both_units(self):
        for next_buyer in ("dan", "bob"):
            with self.subTest(next_buyer=next_buyer):
                self.configure(capacities=(2, 0))
                source = self.hold("carol", "A", 2)
                self.cancel(source)
                first = self.hold("bob", "A", 1)
                self.assertIn("尚未再分配 1 張", self.lookup(source))
                second = self.hold(next_buyer, "A", 1)
                card = re.search(rf'<article id="{source}">(.*?)</article>', self.lookup(source), re.S)[1]
                destinations = re.findall(r"<p>公開購票承接.*?</p>", card)
                self.assertEqual(len(destinations), 2)
                for order, buyer in ((first, "bob"), (second, next_buyer)):
                    summary, = (row for row in destinations if order in row)
                    self.assertIn("公開購票承接 1 張", visible_text(summary))
                    self.assertIn(buyer, visible_text(summary))
                    self.assertEqual(order_ids(self.follow_record(summary, order)), {order})

    def test_idle_expiries_allocate_at_each_deadline_and_keep_the_release_chain(self):
        for visit_at_first_deadline in (False, True):
            with self.subTest(visit_at_first_deadline=visit_at_first_deadline):
                self.now = self.start
                self.configure(capacities=(2, 0))
                first = self.hold("carol", "A", 1)
                self.now += 60
                second = self.hold("dan", "A", 1)
                alice = self.register("alice", "A", 2)
                bob = self.register("bob", "A", 1)
                if visit_at_first_deadline:
                    self.now = self.start + 600
                    self.get("/")

                self.now = self.start + 660
                self.assert_zone("A", free=1, waiting=1, demand=2, offered=1)
                self.assertIn("釋回時間：12/19 18:10:00", visible_text(self.lookup(first)))
                self.assertIn("釋回時間：12/19 18:11:00", visible_text(self.lookup(second)))
                record = self.record(self.follow_record(self.lookup(first), bob), bob)
                for detail in ("獲配時間：12/19 18:10:00", "最後投遞：12/19 18:10:00", "付款期限：12/19 19:10:00"):
                    self.assertIn(detail, record)
                self.assertIn("狀態：候補中", self.record(self.lookup(alice), alice))

                self.now = self.start + 71 * 60
                expired = self.lookup(bob)
                self.assertIn("釋回時間：12/19 19:10:00", self.record(expired, bob))
                for source in (expired, self.lookup(second)):
                    successor = self.record(self.follow_record(source, alice), alice)
                    self.assertIn("獲配時間：12/19 19:10:00", successor)
                    self.assertIn("獲配付款期限：12/19 20:00:00", successor)

    def test_a_clock_tick_during_cancellation_keeps_the_command_and_scheduled_release_in_order(self):
        for cancel_at, time in ((599, "18:09:59"), (600, "18:10:00")):
            with self.subTest(cancel_at=time):
                self.now = self.start
                self.configure(capacities=(2, 0))
                expiring = self.hold("carol", "A", 1)
                self.now += 60
                cancelled = self.hold("dan", "A", 1)
                alice = self.register("alice", "A", 2)
                bob = self.register("bob", "A", 1)
                form = self.lookup(cancelled)

                self.tick_during_next_request(cancel_at)
                self.submit(form, "staff", "/cancel", cancelled)

                self.assert_zone("A", free=1, waiting=1, demand=2, offered=1)
                self.assertIn("狀態：候補中", self.record(self.lookup(alice), alice))
                self.assertIn(f"取消時間：12/19 {time}", visible_text(self.lookup(cancelled)))
                self.assertIn("釋回時間：12/19 18:10:00", visible_text(self.lookup(expiring)))
                first, second = (cancelled, expiring) if cancel_at < 600 else (expiring, cancelled)
                awarded = self.record(self.follow_record(self.lookup(first), bob), bob)
                self.assertIn(f"獲配時間：12/19 {time}", awarded)
                self.assertIn(f"最後投遞：12/19 {time}", awarded)
                self.assertIn("尚未再分配 1 張", self.lookup(second))

    def test_tied_deadlines_release_together_while_an_on_time_unknown_payment_awaits_confirmation(self):
        self.configure(capacities=(3, 0))
        first = self.hold("carol", "A", 1)
        second = self.hold("carol", "A", 1)
        disputed = self.hold("dan", "A", 1)
        alice = self.register("alice", "A", 2)
        bob = self.register("bob", "A", 1)

        payment = self.get("/me", "dan")
        self.tick_during_next_request(599)
        self.submit(payment, "dan", "/pay", disputed, outcome="unknown")
        self.assert_zone("A", free=0, waiting=1, demand=1, offered=2, confirming=1)
        for source in (first, second):
            offer = self.record(self.follow_record(self.lookup(source), alice), alice)
            self.assertIn("獲配時間：12/19 18:10:00", offer)
        unresolved = self.lookup(disputed)
        self.assertIn("付款確認中", unresolved)
        self.assertNotIn("釋回時間", unresolved)

        self.tick_during_next_request(601)
        self.submit(unresolved, "staff", "/pay/resolve", disputed, outcome="failure")
        released = self.lookup(disputed)
        self.assertIn("釋回時間：12/19 18:10:01", visible_text(released))
        offer = self.record(self.follow_record(released, bob), bob)
        self.assertIn("獲配時間：12/19 18:10:01", offer)
        self.assert_zone("A", free=0, offered=3)

    def test_local_mailbox_finds_only_its_registrations_before_checkout(self):
        self.configure(capacities=(0, 1))
        directory = visible_text(self.get("/support", "staff"))
        for actor in ("alice", "bob", "carol", "dan"):
            self.assertIn(f"{actor}@example.test", directory)
        alice = self.register("alice", "A", 2)
        bob = self.register("bob", "A", 1)
        unrelated_order = self.hold("carol", "B", 1)
        buyer = visible_text(self.get("/me", "bob"))
        address = re.search(r"\bbob@[\w.-]+", buyer)
        self.assertIsNotNone(address, "買家需能提供自己的本機 Email")

        match = self.lookup(address[0].upper())
        self.assertEqual(registration_ids(match), {bob})
        record = self.record(match, bob)
        for detail in ("需求 1 張", "狀態：候補中", "候補登記信：已寄送", "尚無訂單號"):
            self.assertIn(detail, record)
        self.assertNotIn(unrelated_order, match)
        self.assertNotIn(alice, match)
        for query in ("bob@another.test", "bob", address[0] + ".invalid"):
            self.assertFalse(registration_ids(self.lookup(query)), query)

    def test_ticket_notice_uses_the_contact_at_payment_and_never_grants_order_or_ticket_access(self):
        for address, mailbox in (("Bob@Example.Test", "bob"), ("group+show@family.test", None)):
            with self.subTest(address=address):
                self.configure()
                order = self.hold("alice", "A", 1)
                buyer = self.get("/me", "alice")
                if mailbox:
                    self.submit(buyer, "alice", "/pay", order, outcome="unknown")
                self.submit(self.lookup(order), "staff", "/order/contact", order, email=address)
                if mailbox:
                    self.submit(self.lookup(order), "staff", "/pay/resolve", order, outcome="success")
                else:
                    self.submit(buyer, "alice", "/pay", order, outcome="success")
                paid = self.get("/me", "alice")
                ticket, = ticket_links(paid)
                link = ticket_links(paid)[ticket]
                self.assertIn("持票帳號：alice", self.get(link, "alice"))

                for actor in ("alice", "bob", "carol", "dan"):
                    page = self.get("/me", actor)
                    self.assertEqual(inbox(page).count("電子票通知"), int(actor == mailbox), actor)
                    if actor == mailbox:
                        self.assertIn(order, inbox(page))
                        self.assertIn(ticket, inbox(page))
                        self.assertNotIn(f'href="/me#{order}"', inbox(page))
                        self.assertNotIn(f'<article id="{order}">', page)
                        self.assertFalse(ticket_links(page))
                        self.assertEqual(self.request("GET", link, actor)[0], 404)

                corrected = self.submit(self.lookup(order), "staff", "/order/contact", order, email="carol@example.test")
                receipt = re.search(r"<p>電子票通知：([^<]+)</p>", corrected)[1]
                self.assertIn(address, receipt)
                self.assertNotIn("carol@example.test", receipt)
                self.assertNotIn("電子票通知", inbox(self.get("/me", "carol")))

    def test_exact_email_lookup_distinguishes_recipient_contact_buyer_and_transferred_holder(self):
        notified = "concert+group@family.test"
        current = "current@family.test"
        fields = self.order_fields("alice", "A", 1)
        pending = self.post("/order", "alice", **dict(fields, email=notified))
        first, = order_ids(pending)
        paid = self.submit(pending, "alice", "/pay", first, outcome="success")
        ticket, = ticket_links(paid)
        corrected = self.submit(self.lookup(first), "staff", "/order/contact", first, email=current)
        self.submit(corrected, "staff", "/ticket/transfer", ticket, recipient="bob", verified="yes")

        fields = self.order_fields("alice", "B", 1)
        second, = order_ids(self.post("/order", "alice", **dict(fields, email="other@family.test"))) - {first}
        paid = self.submit(self.get("/me", "alice"), "alice", "/pay", second, outcome="success")
        second_ticket, = ticket_links(paid)
        self.hold("carol", "A", 1)
        for address, expected in ((notified.upper(), {first}), (current.upper(), {first}),
                                  ("ALICE@example.test", {first, second}), ("bob@example.test", {first}),
                                  ("other@family.test", {second}), ("family.test", set())):
            with self.subTest(address=address):
                result = self.lookup(address)
                self.assertEqual(order_ids(result), expected)
                for ref, own_ticket, unrelated in ((first, ticket, second_ticket), (second, second_ticket, ticket)):
                    if ref in expected:
                        card = re.search(rf'<article id="{ref}">(.*?)</article>', result, re.S)[1]
                        self.assertIn(own_ticket, card)
                        self.assertNotIn(unrelated, card)
                        self.assertIn("下單帳號：alice", visible_text(card))

    def test_lookup_follows_mail_retries_pending_payment_and_only_the_linked_ticket(self):
        self.configure(capacities=(1, 1))
        fields = OrderForm(self.get("/", "bob")).fields
        fields.update(zone="B", qty=1, name="乙", email="separate@example.test", phone="0912345678")
        separate = self.post("/order", "bob", **fields)
        other_order, = order_ids(separate)
        other_ticket, = ticket_links(self.submit(separate, "bob", "/pay", other_order, outcome="success"))
        original = self.hold("carol", "A", 1)
        skipped = self.register("alice", "A", 2)
        wait = self.register("bob", "A", 1)
        self.submit(self.get("/ops", "ops"), "ops", "/demo/offer-mail")
        self.now += 10
        self.cancel(original)
        offered = self.lookup("bob@example.test")
        self.assertIn("獲配通知：寄送失敗", self.record(offered, wait))
        self.now += 20
        resent = self.submit(offered, "staff", "/offer/resend", wait)
        history = self.record(resent, wait)
        for detail in ("首次寄送失敗", "12/19 18:00:10", "已重送原獲配通知", "12/19 18:00:30", "操作者：staff"):
            self.assertIn(detail, history)
        self.assertNotIn(other_ticket, resent)
        self.assertNotIn(skipped, resent)

        buyer = self.get("/me", "bob")
        link = re.search(r'<a href="([^"]+)">開啟專屬獲配入口', buyer)[1]
        checkout = self.get(unescape(link), "bob")
        contact = "Show+family@example.test"
        pending = self.submit(checkout, "bob", "/offer/checkout", wait, name="乙", email=contact, phone="0912345678")
        order, = order_ids(pending) - {other_order}
        self.assertIn("待付款", visible_text(self.follow_record(self.lookup(wait), order)))
        self.submit(pending, "bob", "/pay", order, outcome="failure")
        self.now += 60
        self.submit(self.get("/me", "bob"), "bob", "/pay", order, outcome="unknown")
        record = self.lookup(contact)
        self.assertIn("付款確認中", visible_text(record))
        self.assertNotRegex(visible_text(record), r"\bT-[\w-]+")
        self.now += 60
        self.submit(record, "staff", "/pay/resolve", order, outcome="success")
        ticket, = ticket_links(self.get("/me", "bob")).keys() - {other_ticket}

        self.assertEqual(order_ids(self.lookup("bob@example.test")), {order, other_order})
        for query in (order.lower(), contact.upper(), wait):
            page = self.lookup(query)
            self.assertEqual(registration_ids(page), {wait})
            self.assertEqual(order_ids(page), {order})
            self.assertEqual(set(re.findall(r"\bT-[\w-]+", visible_text(page))), {ticket})
            for detail in ("候補登記信：已寄送", "首次寄送失敗", "已重送原獲配通知", "付款確定失敗",
                           "已送付，結果未明", "付款成功", "電子票通知：已寄送"):
                self.assertIn(detail, visible_text(page))

    def test_zones_reconcile_the_same_two_places_from_waiting_through_late_confirmation(self):
        self.configure(capacities=(2, 2))
        original = self.hold("carol", "A", 2)
        self.hold("dan", "B", 1)
        wait = self.register("bob", "A", 2)
        self.assert_zone("A", free=0, waiting=1, demand=2, pending=2)
        self.assert_zone("B", free=1, pending=1)

        self.cancel(original)
        self.assert_zone("A", free=0, offered=2)
        buyer = self.get("/me", "bob")
        link = re.search(r'<a href="([^"]+)">開啟專屬獲配入口', buyer)[1]
        checkout = self.get(unescape(link), "bob")
        pending = self.submit(checkout, "bob", "/offer/checkout", wait,
                              name="乙", email="pair@example.test", phone="0912345678")
        order, = order_ids(pending)
        self.assert_zone("A", free=0, pending=2)
        self.submit(pending, "bob", "/pay", order, outcome="unknown")
        self.now += 3600
        self.assert_zone("A", free=0, confirming=2)
        self.assert_zone("B", free=2)
        self.now += 3600  # At the sales cutoff, B's unoccupied units are no longer publicly sellable.
        self.assert_zone("A", free=0, confirming=2)
        self.assert_zone("B", free=0)

        self.submit(self.lookup(order), "staff", "/pay/resolve", order, outcome="success")
        self.assert_zone("A", free=0, sold=2)
        tickets = set(ticket_links(self.get("/me", "bob")))
        self.assertEqual(len(tickets), 2)
        self.assertEqual(set(re.findall(r"\bT-[\w-]+", visible_text(self.lookup(order)))), tickets)

    def test_verified_nonpayment_reallocates_only_the_second_release_of_the_same_place(self):
        self.configure(capacities=(1, 1))
        first = self.hold("carol", "A", 1)
        self.cancel(first)
        self.assertIn("尚未再分配 1 張", visible_text(self.lookup(first)))
        second = self.hold("dan", "A", 1)
        wait = self.register("alice", "A", 1)
        self.submit(self.get("/me", "dan"), "dan", "/pay", second, outcome="unknown")
        self.now += 600
        self.assert_zone("A", free=0, waiting=1, demand=1, confirming=1)
        self.submit(self.lookup(second), "staff", "/pay/resolve", second, outcome="failure")
        self.assert_zone("A", free=0, offered=1)

        old = self.lookup(first)
        self.assertIn("公開購票承接 1 張", visible_text(old))
        self.assertNotIn(wait, old)
        released = self.lookup(second)
        for detail in ("釋回時間：12/19 18:10:00", "操作者：system", "A 區釋回 1 張"):
            self.assertIn(detail, visible_text(released))
        self.assertIn("獲配通知：已寄送", self.record(self.follow_record(released, wait), wait))

    def test_each_relinquished_or_expired_registration_keeps_the_link_to_its_successor(self):
        self.configure(capacities=(1, 1))
        original = self.hold("carol", "A", 1)
        unrelated = self.hold("carol", "B", 1)
        alice = self.register("alice", "A", 1)
        bob = self.register("bob", "A", 1)
        dan = self.register("dan", "A", 1)
        self.cancel(original)
        first = self.follow_record(self.lookup(original), alice)
        receipt = self.submit(first, "staff", "/offer/relinquish", alice)
        second = self.follow_record(self.lookup(alice), bob)
        self.assertIn("獲配通知：已寄送", self.record(second, bob))
        self.assertNotIn(unrelated, receipt)

        self.now += 3600
        expired = self.lookup(bob)
        self.assertIn("獲配逾期未結帳", self.record(expired, bob))
        last = self.follow_record(expired, dan)
        self.assertEqual(registration_ids(last), {dan})
        self.assertIn("獲配通知：已寄送", self.record(last, dan))

    def test_zone_totals_span_approved_prices_but_only_until_the_public_cutoff(self):
        self.configure(capacities=(1, 1))
        original = self.hold("carol", "A", 1)
        self.register("alice", "A", 1)
        self.submit(self.get("/ops", "ops"), "ops", "/ops/capacity",
                    source="increase", zone="A", price=1450, qty=2)
        self.assert_zone("A", free=2, waiting=1, demand=1, pending=1)
        option = re.search(r'<option value="([^"]+)"[^>]*>A 區 · 另批核定 NT\$1,450', self.get("/", "bob"))[1]
        other_price = self.hold("bob", option, 1)
        self.submit(self.get("/me", "bob"), "bob", "/pay", other_price, outcome="success")
        self.cancel(original)
        self.assert_zone("A", free=1, offered=1, sold=1)
        self.now += 7200
        self.assert_zone("A", free=0, sold=1)
