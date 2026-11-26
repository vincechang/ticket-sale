import secrets

from ticketing.web import Problem, command, esc, extra_schema, form, reference, view


extra_schema.append("""
CREATE TABLE IF NOT EXISTS tickets(
 id TEXT PRIMARY KEY NOT NULL, order_id TEXT NOT NULL REFERENCES orders(id),
 holder TEXT NOT NULL, code TEXT NOT NULL UNIQUE);
CREATE INDEX IF NOT EXISTS tickets_order ON tickets(order_id);
""")


def payable(ctx, order):
    return order["status"] == "pending" and ctx.now < order["deadline"]


def payment_attempts(ctx, order_id):
    return ctx.db.execute(
        """SELECT id,kind,at,actor,detail FROM audit
           WHERE ref=? AND kind IN ('payment_failure','payment_unknown','paid') ORDER BY id DESC""",
        (order_id,),
    )


def latest_payment_attempt(ctx, order_id):
    return payment_attempts(ctx, order_id).fetchone()


def settle_paid(ctx, order_id):
    """Settle an authorized success once, including late confirmation, in the request transaction."""
    order = ctx.db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not order:
        raise Problem("找不到這筆訂單。", 404)
    if order["status"] == "paid":
        return
    if order["status"] != "confirming" and not payable(ctx, order):
        raise Problem("這筆訂單已無法付款。", 409)

    ctx.db.execute("UPDATE orders SET status='paid' WHERE id=?", (order_id,))
    ticket_ids = [reference("T") for _ in range(order["qty"])]
    for ticket_id in ticket_ids:
        ctx.db.execute("INSERT INTO tickets(id,order_id,holder,code) VALUES(?,?,?,?)",
                       (ticket_id, order_id, order["account"], secrets.token_urlsafe(18)))
    ctx.mail(order["account"], "ticket", order_id,
             f'電子票通知：{order["zone"]} 區 · {order["qty"]} 張 · 票號：{"、".join(ticket_ids)}。'
             '持票人可從個人頁開啟入場碼。', recipient=order["email"])
    ctx.audit("paid", order_id, order["zone"], order["qty"])


@command("/pay")
def pay(ctx):
    ctx.require("buyer")
    order_id = ctx.data.get("order_id", "")
    order = ctx.db.execute("SELECT * FROM orders WHERE id=? AND account=?", (order_id, ctx.actor)).fetchone()
    if not order:
        raise Problem("找不到這筆訂單。", 404)
    if order["status"] == "confirming":
        raise Problem("付款確認中，請勿重複付款。", 409)
    outcome = ctx.data.get("outcome")
    if outcome not in ("success", "failure", "unknown"):
        raise Problem("請選擇有效的模擬付款結果。")
    if order["status"] == "pending":
        attempt = latest_payment_attempt(ctx, order_id)
        if ctx.data.get("attempt", "0") != str(attempt["id"] if attempt else 0):
            raise Problem("付款紀錄已變更，請從原單重新送付。", 409)
    if outcome == "success":
        settle_paid(ctx, order_id)
    elif not payable(ctx, order):
        raise Problem("這筆訂單已無法付款。", 409)
    elif outcome == "failure":
        ctx.audit("payment_failure", order_id, order["zone"], order["qty"], "付款確定失敗")
    else:
        ctx.db.execute("UPDATE orders SET status='confirming' WHERE id=?", (order_id,))
        ctx.audit("payment_unknown", order_id, order["zone"], order["qty"], "已送付，結果未明")
    return f"/me#{order_id}"


def order_payment(ctx, order):
    if payable(ctx, order):
        attempt = latest_payment_attempt(ctx, order["id"])
        message = ""
        if attempt and attempt["kind"] == "payment_failure":
            message = '<p class="notice notice-alert">付款確定失敗，可在原付款期限內回原單重試。</p>'
        fields = ('<label>模擬付款結果 <select name="outcome"><option value="success">成功</option>'
                  '<option value="failure">確定失敗</option><option value="unknown">結果未明</option></select></label>')
        return message + form("/pay", fields, "送出模擬付款", order_id=order["id"],
                              attempt=attempt["id"] if attempt else 0)
    if order["status"] == "confirming":
        return '<p class="notice">已送出付款，請勿重複付款。可提供訂單號請客服核對。</p>'
    if order["status"] == "expired":
        return "<p>付款期限已過且確認未付，名額已釋回。</p>"
    if order["status"] != "paid":
        return ""
    tickets = ctx.db.execute("SELECT id,holder FROM tickets WHERE order_id=? ORDER BY rowid", (order["id"],))
    return "<ul>" + "".join(
        f'<li>{ticket_link(ticket["id"])}</li>' if ticket["holder"] == ctx.actor else
        f'<li>票號：{esc(ticket["id"])} · 已轉讓</li>'
        for ticket in tickets
    ) + "</ul>"


def ticket_link(ticket_id, label="開啟電子票"):
    ticket_id = esc(ticket_id)
    return f'<a href="/me?ticket={ticket_id}#ticket">{esc(label)} {ticket_id}</a>'


@view("/me", priority=0)
def ticket_face(ctx):
    ticket_id = ctx.data.get("ticket")
    if not ticket_id:
        return ""
    ticket = ctx.db.execute(
        """SELECT t.id,t.code,o.zone,o.price,a.at AS admitted_at FROM tickets t JOIN orders o ON t.order_id=o.id
           LEFT JOIN audit a ON a.ref=t.id AND a.kind='admit'
           WHERE t.id=? AND t.holder=?""", (ticket_id, ctx.actor),
    ).fetchone()
    if not ticket:
        raise Problem("找不到這張電子票。", 404)
    admission = ('已入場（本機測試），入場碼已使用。' if ticket["admitted_at"] is not None
                 else f'入場碼：<code>{esc(ticket["code"])}</code>')
    return ('<section id="ticket"><h2>電子票</h2><p>活動：12 月 19 日展演廳首場</p>'
            f'<p>{esc(ticket["zone"])} 區 · 含費單價 NT${ticket["price"]:,}</p>'
            f'<p>票號：{esc(ticket["id"])} · 持票帳號：{esc(ctx.actor)}</p>'
            f'<p class="admission">{admission}</p></section>')
