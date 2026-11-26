import re
from html import unescape
from urllib.parse import urlsplit

from tests.journey import Journey
from tests.test_cancel import cancel_options
from tests.test_orders import OrderForm, order_ids, visible_text
from tests.test_waitlist import inbox, registration_forms, registration_ids


CONTACT = {"name": "購票人", "email": "buyer@example.test", "phone": "0912345678"}


class OfferJourney(Journey):
    def hold(self, zone="A", qty=1):
        fields = OrderForm(self.get("/", "carol")).fields
        self.assertTrue(fields.get("request_key"))
        fields.update(zone=zone, qty=qty, **CONTACT)
        order_id, = order_ids(self.post("/order", "carol", **fields))
        return order_id

    def register(self, actor, zone="A", qty=1):
        forms = registration_forms(self.get("/", actor))
        self.assertTrue(any(f'name="zone" value="{zone}"' in form for form in forms))
        page = self.post("/waitlist", actor, zone=zone, qty=qty)
        wait_id, = registration_ids(page)
        return wait_id

    def release(self, order_id):
        self.assertIn(order_id, cancel_options(self.get(f"/support?q={order_id}", "staff")))
        return self.post("/cancel", "staff", order_id=order_id)

    def record(self, page, wait_id):
        record = re.search(rf"候補登記編號：{re.escape(wait_id)}(.*?)</article>", page, re.S)
        self.assertIsNotNone(record, wait_id)
        return record[1]

    def order_card(self, page, order_id):
        card = re.search(rf'<article id="{re.escape(order_id)}">(.*?)</article>', page, re.S)
        self.assertIsNotNone(card, order_id)
        return card[1]

    def offer_link(self, part, wait_id):
        links = [unescape(url) for url in re.findall(r'<a href="([^"]+)">', part) if wait_id in url]
        self.assertEqual(len(links), 1, "找不到這筆候補的專屬獲配入口")
        self.assertTrue(links[0].startswith("/me?"))
        return links[0]

    def form_fields(self, page, action, containing=""):
        forms = re.findall(rf'<form\b[^>]*action="{re.escape(action)}"[^>]*>.*?</form>', page, re.S)
        matches = [form for form in forms if containing in form]
        self.assertEqual(len(matches), 1, f"找不到唯一可送出的 {action} 表單")
        self.assertIn('method="post"', matches[0])
        return dict(re.findall(r'<input\b[^>]*name="([^"]+)"(?: value="([^"]*)")?[^>]*>', matches[0]))


class OfferCheckout(OfferJourney):
    def test_personal_tasks_put_the_earliest_payable_deadline_first(self):
        self.configure(capacities=(1, 1))
        original = self.hold()
        wait_id = self.register("bob")
        self.release(original)
        fields = OrderForm(self.get("/", "bob")).fields
        page = self.post("/order", "bob", **dict(fields, zone="B", qty=1, **CONTACT))
        order_id, = order_ids(page)
        tasks = re.search(r'<section id="tasks">(.*?)</section>', page, re.S)[1]
        self.assertLess(tasks.index(f'href="#{order_id}"'), tasks.index(wait_id))
        self.assertNotIn(wait_id, self.get("/me", "alice"))

        pending_review = self.post("/pay", "bob", order_id=order_id, outcome="unknown")
        tasks = re.search(r'<section id="tasks">(.*?)</section>', pending_review, re.S)[1]
        self.assertNotIn(order_id, tasks)
        self.assertIn(wait_id, tasks)

    def test_inbox_and_personal_registration_open_the_owners_unconfirmed_offer(self):
        self.configure(capacities=(1, 1))
        original = self.hold()
        wait_id = self.register("bob")
        registration = inbox(self.get("/me", "bob"))
        self.assertIn("候補登記信", registration)
        self.assertNotIn("<a ", registration)
        self.now += 30
        self.release(original)

        page = self.get("/me", "bob")
        messages = inbox(page)
        self.assertIn(registration, messages)
        self.assertIn("候補獲配通知", messages)
        self.assertIn("付款期限：12/19 19:00:30", messages)
        self.assertNotRegex(messages, r"\b[OT]-[\w-]+|入場碼：")
        mail_link = self.offer_link(messages, wait_id)
        personal_link = self.offer_link(self.record(page, wait_id), wait_id)
        for url in (mail_link, personal_link):
            opened = self.get(url, "bob")
            self.assertIn(f'id="{urlsplit(url).fragment}"', opened)
            self.assertIn('action="/offer/checkout"', opened)
            self.assertIn('name="wait_id" value="' + wait_id + '"', opened)
            self.assertIn("含費單價 NT$1,800", visible_text(opened))
            self.assertFalse(order_ids(opened))
            for other in ("alice", "", "staff", "ops"):
                status, _, body = self.request("GET", url, other)
                self.assertIn(status, (403, 404))
                self.assertNotIn(wait_id, body)

    def test_first_show_demo_from_the_email_to_one_ticket_on_the_original_order(self):
        self.configure(capacities=(1, 1))
        original = self.hold()
        alice = self.register("alice", qty=2)
        self.now += 20
        bob = self.register("bob")
        self.now += 40
        support = self.release(original)
        self.assertIn("A 區釋回 1 張", visible_text(support))
        self.assertIn("A 區 · 可售配額 1 張 · 公開可購 0 張", visible_text(support))

        offered = self.get("/me", "bob")
        notices = inbox(offered)
        self.assertEqual(notices.count("不能憑此入場"), 2)
        self.assertNotRegex(notices, r"\b[OT]-[\w-]+|入場碼：")
        mail_link = self.offer_link(notices, bob)
        personal_link = self.offer_link(self.record(offered, bob), bob)
        self.now += 12 * 60
        checkout = self.form_fields(self.get(mail_link, "bob"), "/offer/checkout")
        self.assertEqual(set(checkout), {"wait_id", "name", "email", "phone"})
        self.assertEqual(checkout["wait_id"], bob)
        checkout.update(CONTACT)
        pending = self.post("/offer/checkout", "bob", **checkout)
        order_id, = order_ids(pending)
        for page in (pending, self.get(personal_link, "bob")):
            self.assertEqual(order_ids(page), {order_id})
            card = self.order_card(page, order_id)
            for detail in ("A 區 · 1 張 · 待付款", "含費單價 NT$1,800", "付款期限：12/19 19:01:00",
                           CONTACT["name"], CONTACT["email"], CONTACT["phone"]):
                self.assertIn(detail, visible_text(card))
            self.assertNotIn('action="/offer/checkout"', page)
        with_same_hold = visible_text(self.get("/", "bob"))
        self.assertIn("A 區 · 含費單價 NT$1,800 · 可購 0 張", with_same_hold)
        self.assertIn("剩餘購買額度：1 張", with_same_hold)
        self.assertNotIn("A 區 · 1 張 · 已付款", visible_text(self.get("/support", "staff")))

        payment = self.form_fields(card, "/pay", 'value="success"')
        self.assertEqual(payment["order_id"], order_id)
        paid = self.post("/pay", "bob", **dict(payment, outcome="success"))
        self.assertEqual(order_ids(paid), {order_id})
        ticket_link, = re.findall(r'<a href="([^"]+)">開啟電子票 [^<]+</a>', paid)
        ticket = self.get(unescape(ticket_link), "bob")
        face = re.search(r"<h2>電子票</h2>(.*?)</section>", ticket, re.S)[1]
        self.assertIn("A 區 · 含費單價 NT$1,800", visible_text(face))
        self.assertRegex(face, r"入場碼：<code>[^<]+</code>")
        self.assertEqual(visible_text(self.get("/support", "staff")).count("A 區 · 1 張 · 已付款"), 1)
        self.assertIn("需求 2 張 · 狀態：候補中 · 登記時間：12/19 18:00:00",
                      visible_text(self.record(self.get("/me", "alice"), alice)))
        self.assertEqual(inbox(paid).count("不能憑此入場"), 2)

        self.now += 3600
        for url in (mail_link, self.offer_link(self.record(paid, bob), bob)):
            after_payment = self.get(url, "bob")
            self.assertEqual(order_ids(after_payment), {order_id})
            card = self.order_card(after_payment, order_id)
            self.assertIn(f'id="{urlsplit(url).fragment}"', card)
            self.assertIn("A 區 · 1 張 · 已付款", visible_text(card))
            self.assertNotIn('action="/offer/checkout"', after_payment)
            self.assertNotIn('action="/pay"', after_payment)
        status, headers, _ = self.request("POST", "/offer/checkout", "bob", **checkout)
        self.assertEqual((status, headers.get("Location")), (303, f"/me#{order_id}"))
        self.assertEqual(inbox(self.get("/me", "bob")), inbox(paid))

    def test_confirmed_offer_mail_links_to_the_original_order_in_every_payment_state(self):
        for state in ("待付款", "付款確認中", "已付款", "已取消", "已逾期"):
            with self.subTest(state=state):
                self.now = self.start
                self.configure(capacities=(1, 0))
                original = self.hold()
                wait_id = self.register("bob")
                self.release(original)
                live = self.offer_link(inbox(self.get("/me", "bob")), wait_id)
                fields = self.form_fields(self.get(live, "bob"), "/offer/checkout")
                fields.update(CONTACT)
                pending = self.post("/offer/checkout", "bob", **fields)
                order_id, = order_ids(pending)
                if state in ("付款確認中", "已付款"):
                    payment = self.form_fields(pending, "/pay")
                    self.post("/pay", "bob", **payment, outcome="unknown" if state == "付款確認中" else "success")
                elif state == "已取消":
                    self.release(order_id)
                elif state == "已逾期":
                    self.now += 3600

                receipt = inbox(self.get("/me", "bob"))
                self.assertIn(f"{wait_id}：候補獲配通知", receipt)
                self.assertNotIn("開啟專屬獲配入口", receipt)
                link, = re.findall(r'<a href="([^"]+)">查看原獲配訂單</a>', receipt)
                reopened = self.get(unescape(link), "bob")
                self.assertIn(f"A 區 · 1 張 · {state}", visible_text(self.order_card(reopened, order_id)))
                self.assertNotIn('action="/offer/checkout"', reopened)

    def test_staff_resends_the_failed_message_with_the_original_cutoff(self):
        self.configure(capacities=(1, 1))
        self.now += 89 * 60
        original = self.hold()
        wait_id = self.register("bob")
        control = self.form_fields(self.get("/ops", "ops"), "/demo/offer-mail")
        self.assertEqual(self.request("POST", "/demo/offer-mail", "bob", **control)[0], 403)
        self.post("/demo/offer-mail", "ops", **control)
        self.now += 60  # 19:30: the one-hour window is capped at the 20:00 cutoff.
        support = self.record(self.release(original), wait_id)
        self.assertIn("獲配通知：寄送失敗", visible_text(support))
        retry = self.form_fields(support, "/offer/resend")
        self.assertEqual(retry, {"wait_id": wait_id})

        before = self.get("/me", "bob")
        registration = inbox(before)
        self.assertNotIn("候補獲配通知", registration)
        personal = self.get(self.offer_link(self.record(before, wait_id), wait_id), "bob")
        self.assertIn("付款期限：12/19 20:00:00", visible_text(personal))
        self.assertIn('action="/offer/checkout"', personal)

        self.now += 20 * 60
        for actor in ("", "bob", "ops"):
            self.assertEqual(self.request("POST", "/offer/resend", actor, **retry)[0], 403)
        self.assertEqual(inbox(self.get("/me", "bob")), registration)
        sent = self.record(self.post("/offer/resend", "staff", **retry), wait_id)
        self.assertIn("獲配通知：已寄送", visible_text(sent))
        self.assertNotIn('action="/offer/resend"', sent)
        message = inbox(self.get("/me", "bob"))
        self.assertIn(registration, message)
        self.assertEqual(message.count("候補獲配通知"), 1)
        self.assertIn("付款期限：12/19 20:00:00", visible_text(message))
        self.assertIn("剩餘購買額度：1 張", visible_text(self.get("/", "bob")))
        self.assertIn("A 區 · 可售配額 1 張 · 公開可購 0 張", visible_text(self.get("/support", "staff")))

        self.now += 5 * 60
        self.post("/offer/resend", "staff", **retry)
        after_retry = self.get("/me", "bob")
        self.assertEqual(inbox(after_retry), message)
        self.assertFalse(order_ids(after_retry))
        form = self.form_fields(self.get(self.offer_link(message, wait_id), "bob"), "/offer/checkout")
        form.update(CONTACT)
        order = self.post("/offer/checkout", "bob", **form)
        order_id, = order_ids(order)
        card = self.order_card(order, order_id)
        self.assertIn("付款期限：12/19 20:00:00", visible_text(card))

    def test_two_tabs_confirm_one_whole_b_zone_offer(self):
        self.configure(capacities=(1, 2))
        original = self.hold("B", 2)
        wait_id = self.register("bob", "B", 2)
        self.release(original)
        page = self.get("/me", "bob")
        tabs = [self.offer_link(part, wait_id) for part in (inbox(page), self.record(page, wait_id))]
        forms = [self.form_fields(self.get(url, "bob"), "/offer/checkout") for url in tabs]
        for fields in forms:
            fields.update(CONTACT, zone="A", qty=1, price=1, deadline=self.now, account="alice")
        first, replay = self.submit_together([("/offer/checkout", "bob", fields) for fields in forms])
        self.assertEqual((first[0], replay[0]), (303, 303))
        self.assertEqual(first[1], replay[1])
        pending = self.get(first[1], "bob")
        order_id, = order_ids(pending)
        self.assertEqual(first[1], f"/me#{order_id}")
        self.assertIn("B 區 · 2 張 · 待付款", visible_text(pending))
        self.assertIn("含費單價 NT$1,200 · 合計 NT$2,400", visible_text(pending))
        for part in ("B 區 · 含費單價 NT$1,200 · 可購 0 張", "剩餘購買額度：0 張"):
            self.assertIn(part, visible_text(self.get("/", "bob")))
        self.assertFalse(order_ids(self.get("/me", "alice")))

    def test_failed_offer_mail_can_only_be_resent_while_its_original_order_is_payable(self):
        for ending in ("cancelled", "confirming", "paid", "expired"):
            with self.subTest(ending=ending):
                self.now = self.start
                self.configure(capacities=(1, 1))
                original = self.hold()
                bob = self.register("bob")
                alice = self.register("alice")
                self.post("/demo/offer-mail", "ops")
                resend = self.form_fields(self.record(self.release(original), bob), "/offer/resend")
                link = self.offer_link(self.record(self.get("/me", "bob"), bob), bob)
                checkout = self.form_fields(self.get(link, "bob"), "/offer/checkout")
                checkout.update(CONTACT)
                pending = self.post("/offer/checkout", "bob", **checkout)
                order_id, = order_ids(pending)
                self.assertIn('action="/offer/resend"', self.record(self.get("/support", "staff"), bob))

                if ending == "cancelled":
                    self.release(order_id)
                elif ending == "expired":
                    self.now += 3600
                else:
                    payment = self.form_fields(pending, "/pay")
                    self.post("/pay", "bob", **payment, outcome="success" if ending == "paid" else "unknown")

                support = self.get("/support", "staff")
                self.assertNotIn('action="/offer/resend"', self.record(support, bob))
                self.assertEqual(self.request("POST", "/offer/resend", "staff", **resend)[0], 409)
                self.assertNotIn("候補獲配通知", inbox(self.get("/me", "bob")))
                historical = self.get(link, "bob")
                self.assertNotIn('action="/pay"', self.order_card(historical, order_id))
                self.assertNotIn('action="/offer/checkout"', historical)
                if ending in ("cancelled", "expired"):
                    self.assertIn("狀態：已獲配", self.record(support, alice))
                if ending == "confirming":
                    verify = self.form_fields(support, "/pay/resolve")
                    self.post("/pay/resolve", "staff", **verify, outcome="failure")
                    self.post("/offer/resend", "staff", **resend)
                    self.assertIn("付款期限：12/19 19:00:00", inbox(self.get("/me", "bob")))

    def test_first_confirmation_requires_the_owner_valid_contact_and_an_unexpired_offer(self):
        self.configure(capacities=(1, 1))
        original = self.hold()
        wait_id = self.register("bob")
        status, _, _ = self.request("POST", "/offer/checkout", "bob", wait_id=wait_id, **CONTACT)
        self.assertEqual(status, 409)
        self.release(original)
        url = self.offer_link(inbox(self.get("/me", "bob")), wait_id)
        form = self.form_fields(self.get(url, "bob"), "/offer/checkout")
        form.update(CONTACT)
        for actor in ("", "ops", "staff", "alice"):
            status, _, body = self.request("POST", "/offer/checkout", actor, **form, account="bob")
            self.assertIn(status, (403, 404))
            self.assertNotIn(wait_id, body)
        self.assertEqual(self.request("POST", "/offer/checkout", "bob", **dict(form, email=""))[0], 400)
        self.now += 3599
        self.assertFalse(order_ids(self.get(url, "bob")))
        self.now += 1
        self.assertEqual(self.request("POST", "/offer/checkout", "bob", **form)[0], 409)
        self.assertNotIn('action="/offer/checkout"', self.request("GET", url, "bob")[2])
        self.assertFalse(order_ids(self.get("/me", "bob")))
