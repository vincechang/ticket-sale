from urllib.parse import urlencode

from ticketing.features.orders import ORDER_STATUS
from ticketing.features.payment_review import support_payment_review
from ticketing.features.reconciliation import (
    MATCHING_CASES, audit_release, mail_receipt, release_destinations, search_params, support_link,
)
from ticketing.features.transfers import support_order_tools
from ticketing.web import BUYER_EMAILS, Problem, command, esc, form, stamp, view


def can_cancel(order, now):
    return order["status"] == "pending" and now < order["deadline"]


@command("/cancel")
def cancel_order(ctx):
    ctx.require("support")
    order = ctx.db.execute(
        "SELECT id,status,zone,price,qty,deadline FROM orders WHERE id=?", (ctx.data.get("order_id"),),
    ).fetchone()
    if not order:
        raise Problem("找不到這筆訂單。", 404)
    if can_cancel(order, ctx.now):
        ctx.db.execute("UPDATE orders SET status='cancelled' WHERE id=?", (order["id"],))
        audit_release(ctx, "cancel", order, "原名額釋回（取消未付訂單）")
    elif order["status"] != "cancelled":
        raise Problem("只能在付款期限前整筆取消確定未付的待付款訂單。", 409)
    return "/support?" + urlencode({"q": order["id"]})


@view("/support", priority=10)
def support_orders(ctx):
    params = search_params(ctx)
    search = ('<form method="get" action="/support">'
              f'<label>訂單號、候補登記編號或 Email <input type="search" name="q" value="{esc(params["q"])}"></label>'
              '<button>查詢訂單與候補</button></form>'
              '<p>可用訂單聯絡或通知收件 Email 查詢，也可用下單帳號、候補者或持票人的本機 Email。</p>')
    if not params["q"]:
        addresses = "、".join(esc(email) for email in BUYER_EMAILS.values())
        search += f"<details><summary>本機測試買家的 Email</summary><p>{addresses}</p></details>"
    orders = ctx.db.execute(
        MATCHING_CASES + """
           SELECT o.id,o.account,o.zone,o.qty,o.name,o.email,o.phone,o.status,o.created,o.deadline,w.id AS wait_id,
                  a.id AS release_id,a.at AS released_at,a.kind,a.actor,
                   a.zone AS released_zone,a.qty AS released_qty,a.detail
           FROM orders o LEFT JOIN audit a ON a.ref=o.id AND a.kind IN ('cancel','expire')
           LEFT JOIN waitlist w ON w.order_id=o.id
           WHERE o.id IN (SELECT order_id FROM matches)
           ORDER BY o.created DESC,o.rowid DESC""", params,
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
            action += release_destinations(ctx, order["release_id"])
        origin = f'<p>原候補登記：{support_link(order["wait_id"])}</p>' if order["wait_id"] else ""
        receipt = mail_receipt(ctx, order["id"], "ticket", "電子票通知") if order["status"] == "paid" else ""
        cards.append(
            f'<article id="{esc(order["id"])}"><h3>訂單號 {esc(order["id"])}</h3>{origin}<p>{esc(order["zone"])} 區 · '
            f'{esc(order["qty"])} 張 · {ORDER_STATUS[order["status"]]} · '
            f'下單帳號：{esc(order["account"])}（{esc(BUYER_EMAILS[order["account"]])}） · '
            f'聯絡 Email：{esc(order["email"])}</p><p>成立時間：{stamp(order["created"])}（臺灣） · '
            f'付款期限：{stamp(order["deadline"])}（臺灣）</p>'
            f'{support_payment_review(ctx, order)}{receipt}{action}{support_order_tools(ctx, order)}</article>'
        )
    results = "".join(cards) or "<p>找不到相符的訂單。</p>"
    return f'<section id="cases"><h2>訂單查詢</h2>{search}{results}</section>'
