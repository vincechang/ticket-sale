from urllib.parse import urlencode

from ticketing.features.orders import ORDER_STATUS
from ticketing.features.payment_review import support_payment_review
from ticketing.features.transfers import support_order_tools
from ticketing.web import Problem, command, esc, form, stamp, view


def can_cancel(order, now):
    return order["status"] == "pending" and now < order["deadline"]


@command("/cancel")
def cancel_order(ctx):
    ctx.require("support")
    order = ctx.db.execute(
        "SELECT id,status,zone,qty,deadline FROM orders WHERE id=?", (ctx.data.get("order_id"),),
    ).fetchone()
    if not order:
        raise Problem("找不到這筆訂單。", 404)
    if can_cancel(order, ctx.now):
        ctx.db.execute("UPDATE orders SET status='cancelled' WHERE id=?", (order["id"],))
        ctx.audit("cancel", order["id"], order["zone"], order["qty"], "原名額釋回（取消未付訂單）")
    elif order["status"] != "cancelled":
        raise Problem("只能在付款期限前整筆取消確定未付的待付款訂單。", 409)
    return "/support?" + urlencode({"q": order["id"]})


@view("/support")
def support_orders(ctx):
    query = ctx.data.get("q", "").strip()
    search = ('<form method="get" action="/support">'
              f'<label>訂單號或聯絡 Email <input type="search" name="q" value="{esc(query)}"></label>'
              '<button>查詢訂單</button></form>')
    orders = ctx.db.execute(
        """SELECT o.id,o.zone,o.qty,o.name,o.email,o.phone,o.status,o.deadline,a.at AS released_at,a.kind,a.actor,
                   a.zone AS released_zone,a.qty AS released_qty,a.detail
           FROM orders o LEFT JOIN audit a ON a.ref=o.id AND a.kind IN ('cancel','expire')
           WHERE ?='' OR o.id=? COLLATE NOCASE OR o.email=? COLLATE NOCASE
           ORDER BY o.created DESC,o.rowid DESC""", (query, query, query),
    )
    cards = []
    for order in orders:
        action = ""
        if can_cancel(order, ctx.now):
            action = form("/cancel", "", "整筆取消未付訂單", order_id=order["id"])
        elif order["released_at"] is not None:
            label, role = ("取消時間", "客服") if order["kind"] == "cancel" else ("釋回時間", "系統")
            action = (f'<p>{label}：{stamp(order["released_at"])}（臺灣） · 操作者：{esc(order["actor"])}（{role}） · '
                      f'{esc(order["released_zone"])} 區釋回 {esc(order["released_qty"])} 張 · '
                      f'來源：{esc(order["detail"])}</p>')
        cards.append(
            f'<article><h3>訂單號 {esc(order["id"])}</h3><p>{esc(order["zone"])} 區 · '
            f'{esc(order["qty"])} 張 · {ORDER_STATUS[order["status"]]} · '
            f'聯絡 Email：{esc(order["email"])}</p><p>付款期限：{stamp(order["deadline"])}（臺灣）</p>'
            f'{support_payment_review(ctx, order)}{action}{support_order_tools(ctx, order)}</article>'
        )
    results = "".join(cards) or "<p>找不到相符的訂單。</p>"
    return f"<section><h2>訂單查詢</h2>{search}{results}</section>"
