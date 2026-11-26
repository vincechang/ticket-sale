from urllib.parse import urlencode

from ticketing.features.payments import latest_payment_attempt, payment_attempts, settle_paid
from ticketing.features.reconciliation import audit_release
from ticketing.web import Problem, command, esc, extra_schema, form, settle, stamp


extra_schema.append("""
CREATE INDEX IF NOT EXISTS pending_order_deadlines ON orders(deadline) WHERE status='pending';
CREATE INDEX IF NOT EXISTS audit_by_ref ON audit(ref);
""")


@settle(10)
def expire_unpaid_orders(ctx):
    expired = ctx.db.execute(
        "SELECT id,zone,price,qty FROM orders WHERE status='pending' AND deadline<=?", (ctx.now,),
    ).fetchall()
    for order in expired:
        ctx.db.execute("UPDATE orders SET status='expired' WHERE id=?", (order["id"],))
        audit_release(ctx, "expire", order, "原名額釋回（付款逾期）", actor="system")


@command("/pay/resolve")
def resolve_payment(ctx):
    ctx.require("support")
    order_id = ctx.data.get("order_id", "")
    order = ctx.db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not order:
        raise Problem("找不到這筆訂單。", 404)
    if order["status"] != "confirming":
        raise Problem("只能核對付款確認中的訂單。", 409)
    attempt = latest_payment_attempt(ctx, order_id)
    if ctx.data.get("attempt") != str(attempt["id"] if attempt else 0):
        raise Problem("這次付款已變更，請重新開啟原單核對。", 409)
    outcome = ctx.data.get("outcome")
    if outcome == "success":
        settle_paid(ctx, order_id)
    elif outcome == "failure":
        ctx.db.execute("UPDATE orders SET status='pending' WHERE id=?", (order_id,))
        ctx.audit("payment_failure", order_id, order["zone"], order["qty"], "付款確定失敗（客服查明未付）")
    else:
        raise Problem("請選擇已核對的付款結果。")
    return "/support?" + urlencode({"q": order_id})


def support_payment_review(ctx, order):
    attempts = payment_attempts(ctx, order["id"]).fetchall()
    note = "".join(
        f'<p>付款紀錄：{esc(attempt["detail"] or "付款成功")}{"（付款確認中）" if attempt["kind"] == "payment_unknown" else ""}'
        f' · {stamp(attempt["at"])}（臺灣） · 操作者：{esc(attempt["actor"])}</p>' for attempt in reversed(attempts)
    )
    if order["status"] == "confirming":
        fields = ('<label>已核對的付款結果 <select name="outcome" required>'
                  '<option value="" disabled selected>請選擇</option><option value="success">查明成功</option>'
                  '<option value="failure">查明未付</option></select></label>')
        note += form("/pay/resolve", fields, "登記核對結果", order_id=order["id"],
                     attempt=attempts[0]["id"] if attempts else 0)
    return note + refund_request_panel(ctx, order)


def existing_refund_request(ctx, order_id):
    return ctx.db.execute("SELECT at FROM audit WHERE ref=? AND kind='refund_request' LIMIT 1",
                          (order_id,)).fetchone()


@command("/refund/request")
def request_refund(ctx):
    ctx.require("buyer")
    order_id = ctx.data.get("order_id", "")
    order = ctx.db.execute("SELECT status,zone,qty FROM orders WHERE id=? AND account=?",
                           (order_id, ctx.actor)).fetchone()
    if not order:
        raise Problem("找不到這筆訂單。", 404)
    if order["status"] != "paid":
        raise Problem("只有已付款的訂單可以登記退票申請。", 409)
    if not existing_refund_request(ctx, order_id):
        ctx.audit("refund_request", order_id, order["zone"], order["qty"], "退票申請，未退款或釋回名額")
    return f"/me#{order_id}"


def refund_request_panel(ctx, order):
    if order["status"] != "paid":
        return ""
    request = existing_refund_request(ctx, order["id"])
    if request:
        return f'<p>{stamp(request["at"])} 已登記退票申請；尚未退款，電子票與名額不變。</p>'
    if ctx.role == "buyer":
        return form("/refund/request", "<p>申請僅交客服登記，不會直接退款或釋回名額。</p>",
                    "登記退票申請", order_id=order["id"])
    return ""
