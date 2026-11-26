import re
from concurrent.futures import ThreadPoolExecutor
from html import unescape
from threading import Barrier

from tests.journey import Journey
from tests.test_orders import OrderForm, order_ids, visible_text


def ticket_links(page):
    return {ticket: unescape(link) for link, ticket in
            re.findall(r'<a href="([^"]+)">[^<]*\b(T-[\w-]+)[^<]*</a>', page)}


class TicketTransfers(Journey):
    def paid_pair(self):
        fields = OrderForm(self.get("/", "alice")).fields
        fields.update(zone="B", qty=2, name="購票人", email="old@example.test", phone="0912345678")
        pending = self.post("/order", "alice", **fields)
        order_id, = order_ids(pending)
        self.assertIn('action="/pay"', pending)
        paid = self.post("/pay", "alice", order_id=order_id, outcome="success")
        links = ticket_links(paid)
        self.assertEqual(len(links), 2)
        return order_id, links

    def code(self, link, actor="alice"):
        page = visible_text(self.get(link, actor))
        match = re.search(r"入場碼：\s*(\S+)", page)
        self.assertIsNotNone(match, "持票人找不到入場碼")
        return match[1]

    def support_form(self, page, path, ref):
        forms = re.findall(rf'<form\b[^>]*action="{re.escape(path)}"[^>]*>.*?</form>', page, re.S)
        matching = [form for form in forms if f'value="{ref}"' in form]
        self.assertEqual(len(matching), 1, f"找不到 {ref} 的 {path} 客服表單")
        return matching[0]

    def test_correcting_the_order_contact_keeps_both_codes_with_the_buyer(self):
        order_id, links = self.paid_pair()
        codes = {ticket: self.code(link) for ticket, link in links.items()}
        url = f"/support?q={order_id}"
        edit = self.support_form(self.get(url, "staff"), "/order/contact", order_id)
        fields = {key: unescape(value) for key, value in re.findall(r'name="(\w+)"[^>]*value="([^"]*)"', edit)}
        self.assertEqual(fields, dict(order_id=order_id, name="購票人", email="old@example.test", phone="0912345678"))
        fields.update(name="乙 & 朋友", email="bob@example.test", phone="0987654321")
        for actor in ("", "alice", "bob", "ops"):
            self.assertEqual(self.request("POST", "/order/contact", actor, **fields)[0], 403)
        self.assertEqual(self.request("POST", "/order/contact", "staff", **dict(fields, email="bob"))[0], 400)
        corrected = self.post("/order/contact", "staff", **fields, recipient="bob", holder="bob", account="bob")
        self.assertIn("bob@example.test", visible_text(corrected))
        personal = self.get("/me", "alice")
        self.assertIn("聯絡人：乙 & 朋友 · Email：bob@example.test · 手機：0987654321", visible_text(personal))
        self.assertEqual(ticket_links(personal), links)
        self.assertEqual({ticket: self.code(link) for ticket, link in links.items()}, codes)
        self.assertFalse(ticket_links(self.get("/me", "bob")))

    def test_verified_transfer_moves_only_the_selected_ticket_and_preserves_the_original_order(self):
        order_id, links = self.paid_pair()
        (ticket, old_link), (sibling, sibling_link) = links.items()
        old_code, sibling_code = self.code(old_link), self.code(sibling_link)
        support = self.post("/order/contact", "staff", order_id=order_id, name="乙", email="bob@example.test",
                            phone="0912345678")
        transfer = self.support_form(support, "/ticket/transfer", ticket)
        for field in ('name="recipient"', 'value="bob"', 'name="verified"', "核對受讓帳號"):
            self.assertIn(field, transfer)

        for actor in ("alice", "bob", "ops", ""):
            self.assertEqual(self.request("POST", "/ticket/transfer", actor, ticket_id=ticket,
                                          recipient="bob", verified="yes")[0], 403)
        for unverified in ({"name": "乙", "email": "bob@example.test"}, {"recipient": "bob"},
                           {"recipient": "bob@example.test", "verified": "yes"}, {"recipient": "unknown", "verified": "yes"},
                           {"recipient": "ops", "verified": "yes"}, {"recipient": "alice", "verified": "yes"}):
            self.assertEqual(self.request("POST", "/ticket/transfer", "staff", ticket_id=ticket, **unverified)[0], 400)
        self.assertEqual(self.code(old_link), old_code)
        self.assertFalse(ticket_links(self.get("/me", "bob")))

        self.now += 83
        receipt = self.post("/ticket/transfer", "staff", ticket_id=ticket, recipient="bob", verified="yes",
                            code="forged", price=1, qty=2, holder="dan")
        for page in (receipt, self.get("/support?q=bob%40example.test", "staff")):
            text = visible_text(page)
            for detail in (order_id, ticket, "已轉讓", "持票帳號：bob", "轉讓時間：12/19 18:01:23", "操作者：staff"):
                self.assertIn(detail, text)
            self.support_form(page, "/ticket/transfer", sibling)
            self.assertNotRegex(page, rf'action="/ticket/transfer"[^>]*>\s*<input[^>]*value="{ticket}"')

        original = self.get("/me", "alice")
        card = re.search(rf'<article id="{order_id}">(.*?)</article>', original, re.S)[1]
        self.assertIn(f"{ticket} · 已轉讓", visible_text(card))
        self.assertIn("B 區 · 2 張 · 已付款", visible_text(card))
        self.assertEqual(ticket_links(card), {sibling: sibling_link})
        received = ticket_links(self.get("/me", "bob"))
        self.assertEqual(set(received), {ticket})
        new_code = self.code(received[ticket], "bob")
        self.assertNotIn(new_code, (old_code, sibling_code, "forged"))
        self.assertIn("B 區 · 含費單價 NT$1,200", visible_text(self.get(received[ticket], "bob")))
        for actor in ("alice", "carol", "staff", "ops", ""):
            status, _, page = self.request("GET", received[ticket], actor)
            self.assertIn(status, (403, 404))
            self.assertNotIn(new_code, page)
        self.assertNotIn(new_code, original)
        self.assertNotIn(new_code, receipt)
        self.assertEqual(self.code(sibling_link), sibling_code)
        self.assertIn("B 區 · 含費單價 NT$1,200", visible_text(self.get(sibling_link, "alice")))
        self.assertIn("本場剩餘購買額度：0 張", visible_text(self.get("/", "alice")))
        self.assertIn("本場剩餘購買額度：2 張", visible_text(self.get("/", "bob")))
        status, _, error = self.request("POST", "/order", "alice", request_key="third", zone="A", qty=1,
                                        name="乙", email="bob@example.test", phone="0912345678")
        self.assertEqual(status, 409)
        self.assertIn("購買額度", error)

        self.now += 60
        self.assertEqual(self.request("POST", "/ticket/transfer", "staff", ticket_id=ticket,
                                      recipient="carol", verified="yes")[0], 409)
        self.assertFalse(ticket_links(self.get("/me", "carol")))
        self.assertEqual(self.code(received[ticket], "bob"), new_code)
        self.assertIn("轉讓時間：12/19 18:01:23", visible_text(self.get(f"/support?q={order_id}", "staff")))

    def check_result(self, page):
        panel = re.search(r'<section id="code-check">(.*?)</section>', page, re.S)
        self.assertIsNotNone(panel, "客服頁沒有本機驗碼區塊")
        return visible_text(panel[1])

    def test_staff_can_check_the_old_new_and_sibling_codes_without_opening_mail(self):
        order_id, links = self.paid_pair()
        (ticket, old_link), (sibling, sibling_link) = links.items()
        screenshot, sibling_code = self.code(old_link), self.code(sibling_link)
        support = self.get(f"/support?q={order_id}", "staff")
        self.assertIn('action="/ticket/check"', support)
        self.assertIn('name="code"', support)
        self.assertIn("本機測試", self.check_result(support))
        for actor in ("", "alice", "bob", "ops"):
            self.assertEqual(self.request("POST", "/ticket/check", actor, code=screenshot, operation="check")[0], 403)
        unknown = self.post("/ticket/check", "staff", code=ticket, operation="check")
        self.assertIn("無效的入場碼", self.check_result(unknown))

        status, headers, _ = self.request("POST", "/ticket/check", "staff", code=screenshot, operation="check")
        self.assertEqual(status, 303)
        checked = headers["Location"]
        self.assertNotIn(screenshot, checked)
        active = self.check_result(self.get(checked, "staff"))
        self.assertIn(ticket, active)
        self.assertIn("入場碼有效", active)

        self.post("/ticket/transfer", "staff", ticket_id=ticket, recipient="bob", verified="yes")
        old = self.post("/ticket/check", "staff", code=screenshot, operation="check")
        for page in (old, self.get(checked, "staff")):
            result = self.check_result(page)
            self.assertIn(ticket, result)
            self.assertIn("舊入場碼已失效", result)
            self.assertNotIn("入場碼有效", result)
            self.assertNotIn(screenshot, page)
        new_code = self.code(ticket_links(self.get("/me", "bob"))[ticket], "bob")
        for which, code in ((ticket, new_code), (sibling, sibling_code)):
            page = self.post("/ticket/check", "staff", code=code, operation="check")
            result = self.check_result(page)
            self.assertIn(which, result)
            self.assertIn("入場碼有效", result)
            self.assertNotIn(code, page)

    def test_recording_admission_uses_an_active_code_once_and_blocks_a_stale_transfer(self):
        order_id, links = self.paid_pair()
        (ticket, link), (sibling, sibling_link) = links.items()
        code, sibling_code = self.code(link), self.code(sibling_link)
        url = f"/support?q={order_id}"
        support = self.get(url, "staff")
        self.support_form(support, "/ticket/transfer", ticket)
        self.assertIn('value="admit"', support)
        self.assertIn("記錄測試入場", self.check_result(support))

        gate = Barrier(2, timeout=10)

        def admit(_):
            gate.wait()
            return self.request("POST", "/ticket/check", "staff", code=code, operation="admit")

        with ThreadPoolExecutor(max_workers=2) as workers:
            attempts = list(workers.map(admit, range(2)))
        self.assertEqual(sorted(status for status, _, _ in attempts), [303, 409])
        for status, headers, body in attempts:
            result = self.check_result(self.get(headers["Location"], "staff")) if status == 303 else visible_text(body)
            self.assertIn("已入場", result)
        self.assertEqual(self.request("POST", "/ticket/transfer", "staff", ticket_id=ticket,
                                      recipient="bob", verified="yes")[0], 409)
        admitted = self.get(link, "alice")
        self.assertIn("已入場", visible_text(admitted))
        self.assertNotIn(code, admitted)
        self.assertFalse(ticket_links(self.get("/me", "bob")))
        self.assertIn("已入場", self.check_result(self.post("/ticket/check", "staff", code=code, operation="check")))
        support = self.get(url, "staff")
        self.assertNotRegex(support, rf'action="/ticket/transfer"[^>]*>\s*<input[^>]*value="{ticket}"')
        self.support_form(support, "/ticket/transfer", sibling)
        self.post("/ticket/transfer", "staff", ticket_id=sibling, recipient="bob", verified="yes")
        status, _, error = self.request("POST", "/ticket/check", "staff", code=sibling_code, operation="admit")
        self.assertEqual(status, 409)
        self.assertIn("舊入場碼已失效", error)
        new_code = self.code(ticket_links(self.get("/me", "bob"))[sibling], "bob")
        self.assertIn("入場碼有效", self.check_result(self.post("/ticket/check", "staff", code=new_code, operation="check")))

    def test_competing_verified_recipients_cannot_both_receive_the_ticket(self):
        _, links = self.paid_pair()
        (ticket, link), _ = links.items()
        screenshot = self.code(link)
        gate = Barrier(2, timeout=10)

        def transfer(recipient):
            gate.wait()
            status, _, _ = self.request("POST", "/ticket/transfer", "staff", ticket_id=ticket,
                                        recipient=recipient, verified="yes")
            return status, recipient

        with ThreadPoolExecutor(max_workers=2) as workers:
            (first, winner), (second, other) = sorted(workers.map(transfer, ("bob", "carol")))
        self.assertEqual((first, second), (303, 409))
        self.assertFalse(ticket_links(self.get("/me", other)))
        new_code = self.code(ticket_links(self.get("/me", winner))[ticket], winner)
        for code, expected in ((screenshot, "舊入場碼已失效"), (new_code, "入場碼有效")):
            self.assertIn(expected, self.check_result(self.post("/ticket/check", "staff", code=code, operation="check")))
