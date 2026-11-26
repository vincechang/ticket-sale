import hashlib
import secrets
from urllib.parse import urlencode

from ticketing.features.orders import contact_details, contact_fields
from ticketing.features.payments import ticket_link
from ticketing.web import IDENTITIES, Problem, command, esc, extra_schema, form, stamp, view


extra_schema.append("""
CREATE TABLE IF NOT EXISTS retired_ticket_codes(
 ticket_id TEXT PRIMARY KEY NOT NULL REFERENCES tickets(id), digest TEXT NOT NULL UNIQUE);
""")

TICKET_RECORDS = """
    SELECT t.id,t.order_id,t.holder,t.code,o.zone,o.status,r.digest AS retired_digest,
           x.at AS transferred_at,x.actor AS transferred_by,a.at AS admitted_at
    FROM tickets t JOIN orders o ON o.id=t.order_id
    LEFT JOIN audit x ON x.ref=t.id AND x.kind='transfer'
    LEFT JOIN audit a ON a.ref=t.id AND a.kind='admit'
    LEFT JOIN retired_ticket_codes r ON r.ticket_id=t.id
"""

CODE_STATUS = {
    "retired": "舊入場碼已失效（已轉讓）。",
    "active": "入場碼有效（尚未入場）。",
    "admitted": "已入場，這張入場碼不能再使用。",
    "invalid": "無效的入場碼。",
}


@command("/order/contact")
def correct_contact(ctx):
    ctx.require("support")
    name, email, phone = contact_details(ctx.data)
    order_id = ctx.data.get("order_id", "")
    changed = ctx.db.execute("UPDATE orders SET name=?, email=?, phone=? WHERE id=?",
                             (name, email, phone, order_id))
    if not changed.rowcount:
        raise Problem("找不到這筆訂單。", 404)
    return "/support?" + urlencode({"q": order_id})


def support_order_tools(ctx, order):
    fields = contact_fields(order["name"], order["email"], order["phone"])
    edit = form("/order/contact", fields, "更正訂單聯絡資料", order_id=order["id"])
    controls = [f'<details><summary>更正聯絡資料</summary>{edit}</details>']
    if order["status"] == "paid":
        for ticket in ctx.db.execute(TICKET_RECORDS + " WHERE t.order_id=? ORDER BY t.rowid", (order["id"],)):
            controls.append(f'<p>票號：{esc(ticket["id"])} · 持票帳號：{esc(ticket["holder"])}</p>')
            if ticket["transferred_at"] is not None:
                controls.append(f'<p>已轉讓 · 轉讓時間：{stamp(ticket["transferred_at"])}（臺灣） · '
                                f'操作者：{esc(ticket["transferred_by"])}（客服）</p>')
            if ticket["admitted_at"] is not None:
                controls.append(f'<p>已入場（本機測試）：{stamp(ticket["admitted_at"])}（臺灣）</p>')
            if can_transfer(ticket):
                controls.append(transfer_form(ticket))
    return "".join(controls)


def transfer_form(ticket):
    options = "".join(f'<option value="{esc(account)}">{esc(name)}（{esc(account)}）</option>'
                      for account, (name, role) in IDENTITIES.items() if role == "buyer" and account != ticket["holder"])
    fields = ('<label>受讓帳號 <select name="recipient" required><option value="" selected>請選擇</option>'
              f'{options}</select></label>'
              '<label><input type="checkbox" name="verified" value="yes" required>我已核對受讓帳號</label>')
    return form("/ticket/transfer", fields, "確認轉讓這一張電子票（限一次）", ticket_id=ticket["id"])


def can_transfer(ticket):
    return ticket["status"] == "paid" and ticket["transferred_at"] is None and ticket["admitted_at"] is None


@command("/ticket/transfer")
def transfer_ticket(ctx):
    ctx.require("support")
    ticket = ctx.db.execute(TICKET_RECORDS + " WHERE t.id=?", (ctx.data.get("ticket_id"),)).fetchone()
    if not ticket:
        raise Problem("找不到這張電子票。", 404)
    if not can_transfer(ticket):
        raise Problem("只能轉讓已付款、未曾轉讓且尚未入場的電子票。", 409)
    recipient = ctx.data.get("recipient", "")
    if (ctx.data.get("verified") != "yes" or IDENTITIES.get(recipient, ("", ""))[1] != "buyer"
            or recipient == ticket["holder"]):
        raise Problem("請選擇並核對另一位買家的受讓帳號；姓名或 Email 不能代替帳號。")
    ctx.db.execute("INSERT INTO retired_ticket_codes(ticket_id,digest) VALUES(?,?)",
                   (ticket["id"], code_digest(ticket["code"])))
    replacement = "R-" + secrets.token_urlsafe(18)
    ctx.db.execute("UPDATE tickets SET holder=?,code=? WHERE id=?", (recipient, replacement, ticket["id"]))
    ctx.audit("transfer", ticket["id"], ticket["zone"], 1, f'原單 {ticket["order_id"]}：{ticket["holder"]} → {recipient}')
    return "/support?" + urlencode({"q": ticket["order_id"]})


@view("/me", priority=20)
def held_tickets(ctx):
    tickets = ctx.db.execute(
        """SELECT t.id,o.zone,a.at AS admitted FROM tickets t JOIN orders o ON o.id=t.order_id
           LEFT JOIN audit a ON a.kind='admit' AND a.ref=t.id
           WHERE t.holder=? ORDER BY a.at IS NOT NULL,t.rowid""", (ctx.actor,),
    )
    links = []
    for ticket in tickets:
        state = "尚未入場" if ticket["admitted"] is None else "已入場"
        links.append(f'<li><strong>{esc(ticket["zone"])} 區 · {state}</strong>'
                     f'{ticket_link(ticket["id"], "查看票面")}</li>')
    content = "<p>尚無電子票。付款成功或收到轉讓後，可在這裡開啟票面。</p>"
    if links:
        content = '<ul class="ticket-list">' + "".join(links) + "</ul>"
    return f'<section id="tickets"><h2>我的電子票</h2>{content}</section>'


def code_digest(code):
    return hashlib.sha256(code.encode()).hexdigest()


def code_status(ticket, digest):
    if not ticket or ticket["status"] != "paid":
        return "invalid"
    if digest == ticket["retired_digest"]:
        return "retired"
    if digest != code_digest(ticket["code"]):
        return "invalid"
    return "active" if ticket["admitted_at"] is None else "admitted"


@command("/ticket/check")
def check_code(ctx):
    ctx.require("support")
    code = ctx.data.get("code", "").strip()
    operation = ctx.data.get("operation")
    if not code or operation not in ("check", "admit"):
        raise Problem("請輸入測試入場碼並選擇操作。")
    digest = code_digest(code)
    ticket = ctx.db.execute(
        TICKET_RECORDS + " WHERE t.code=? OR t.id=(SELECT ticket_id FROM retired_ticket_codes WHERE digest=?)",
        (code, digest),
    ).fetchone()
    if operation == "admit":
        status = code_status(ticket, digest)
        if status != "active":
            raise Problem(CODE_STATUS[status], 409)
        ctx.audit("admit", ticket["id"], ticket["zone"], 1, "本機測試入場")
    # Reopening the result rechecks this exact code without putting a usable code in the URL.
    result = {"q": ticket["order_id"], "checked": ticket["id"], "digest": digest} if ticket else {"checked": ""}
    return "/support?" + urlencode(result) + "#code-check"


@view("/support", priority=30)
def verification_panel(ctx):
    result = ""
    if "checked" in ctx.data:
        ticket = ctx.db.execute(TICKET_RECORDS + " WHERE t.id=?", (ctx.data["checked"],)).fetchone()
        ref = f'票號：{esc(ticket["id"])} · ' if ticket else ""
        status = code_status(ticket, ctx.data.get("digest", ""))
        result = f'<p class="notice">查驗結果：{ref}{CODE_STATUS[status]}</p>'
    fields = ('<label>測試入場碼 <input type="password" name="code" autocomplete="off" required></label>'
              '<label>操作 <select name="operation"><option value="check">只查驗入場碼</option>'
              '<option value="admit">記錄測試入場（限一次）</option></select></label>')
    check = form("/ticket/check", fields, "送出驗碼操作")
    return f'<section id="code-check"><h2>本機測試驗碼</h2>{result}{check}</section>'
