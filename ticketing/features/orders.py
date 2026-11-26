import re
import secrets

from ticketing.features.payment_review import refund_request_panel
from ticketing.features.payments import order_payment
from ticketing.features.reconciliation import claim_released_units
from ticketing.web import Problem, command, esc, form, identity_form, reference, stamp, view


POSTER = """<svg class="date-mark" viewBox="0 0 60 84" role="img" aria-label="12 月 19 日展演廳首場海報">
 <text x="30" y="30" text-anchor="middle" font-size="36">12</text>
 <path d="M1 39H59" stroke="currentColor"/>
 <text x="30" y="79" text-anchor="middle" font-size="48">19</text>
</svg>"""

ORDER_STATUS = {
    "pending": "待付款", "confirming": "付款確認中", "paid": "已付款",
    "cancelled": "已取消", "expired": "已逾期",
}


def contact_fields(name="", email="", phone=""):
    return (
        '<fieldset><legend>訂單聯絡資料</legend>'
        f'<label>姓名 <input name="name" value="{esc(name)}" autocomplete="name" required></label>'
        f'<label>Email <input name="email" type="email" value="{esc(email)}" autocomplete="email" required></label>'
        f'<label>手機 <input name="phone" type="tel" value="{esc(phone)}" autocomplete="tel" required></label></fieldset>'
    )


CONTACT_FIELDS = contact_fields()


def contact_details(data):
    name, email, phone = (data.get(field, "").strip() for field in ("name", "email", "phone"))
    digits = re.sub(r"[ +()-]", "", phone)
    if not name or not re.fullmatch(r"[^@\s]+@[^@\s]+", email) or not digits.isdecimal():
        raise Problem("請填寫姓名、有效的 Email 與手機。")
    return name, email, phone


@view("/")
def event(ctx):
    selling = ctx.now < ctx.cutoff
    listings = {}
    choices = []
    most_available = 0
    has_other_price = False
    for option in ctx.sale_options():
        code, price = option["zone"], option["price"]
        available = ctx.public_free(code, price)
        batch = "" if option["choice"] == code else "另批核定"
        availability = f"可購 {available} 張"
        if not selling:
            availability += "（已停售）"
        elif not available:
            availability += "（售罄）"
        stock_class = "available" if available else "unavailable"
        listing = (f'<li><b class="zone-name">{esc(code)} 區</b><span class="sep"> · </span>'
                   f'<span class="unit-label">{batch}含費單價</span> <strong class="price">NT${price:,}</strong>'
                   f'<span class="sep"> · </span><span class="{stock_class}">{availability}</span></li>')
        listings.setdefault(code, []).append(listing)
        if available:
            label = f"{batch} " if batch else ""
            if batch:
                has_other_price = True
            choices.append(f'<option value="{esc(option["choice"])}" data-available="{available}">{esc(code)} 區 · '
                           f'{label}NT${price:,}／張</option>')
            most_available = max(most_available, available)
    purchase = ""
    if ctx.role == "buyer":
        remaining = ctx.remaining(ctx.actor)
        allowance = f"<p>本場剩餘購買額度：{remaining} 張。</p>"
        if choices and remaining > 0:
            if has_other_price:
                choices.insert(0, '<option value="" disabled selected>請選擇票區與單價</option>')
            quantities = "".join(f'<option value="{qty}">{qty} 張</option>'
                                 for qty in range(1, min(remaining, most_available) + 1))
            fields = (f'<div class="selection"><label>票區與單價 <select name="zone" required>{"".join(choices)}</select></label>'
                      f'<label>張數 <select name="qty">{quantities}</select></label></div>{allowance}')
            purchase = form("/order", fields + CONTACT_FIELDS, "成立待付款訂單", request_key=secrets.token_urlsafe(18))
            purchase += '<script defer src="/order.js"></script>'
        else:
            purchase = allowance + '<a href="/me">查看我的訂單與候補</a>'
    elif ctx.role == "guest" and selling:
        purchase = "<p>請切換至買家身分登入購票或登記候補。</p>" + identity_form(buyers_only=True)
    elif selling:
        purchase = "<p>要購票請從頁首切換買家身分。</p>"
    if not selling:
        purchase = '<p class="notice">售票已截止，無法成立新訂單。</p>' + purchase
    elif not choices and ctx.role == "buyer":
        purchase = '<p class="notice">公開票區已售罄，請查看下方候補資訊。</p>' + purchase
    zones = "".join(f'<ul aria-label="{esc(code)} 區票價">{"".join(prices)}</ul>'
                    for code, prices in listings.items())
    return (f'<div class="event-banner"><div class="wrap banner-inner">{POSTER}<div><h1>展演廳首場</h1>'
            '<p>12 月 19 日 · 入場時間：18:00（臺灣）</p></div></div></div>'
            '<div class="wrap event-sheet"><section class="comparison"><h2>票區與張數</h2>'
            f'<div class="zone-spread">{zones}</div>'
            '<p>依票區入場，不選座，不保證有椅或連座。</p>'
            f'<p>本場售票截止：<strong>{stamp(ctx.cutoff)}</strong>（臺灣）</p>'
            '<details class="rules"><summary>購票與名額保留規則</summary>'
            '<p>C 區不開賣。每個下單帳號同場最多 2 張，跨區、跨單合計；送出成立訂單才暫留名額。</p>'
            '<p>一般訂單保留 10 分鐘，最晚至本場停售。付款成功後可至個人頁開啟電子票。</p></details></section>'
            f'<section class="checkout"><h2>選票</h2>{purchase}</section></div>')


@command("/order")
def create_order(ctx):
    ctx.require("buyer")
    key = ctx.data.get("request_key", "").strip()
    if not key:
        raise Problem("缺少送單識別碼，請重新開啟購票表單。")
    key = "order:" + key
    existing = ctx.db.execute("SELECT id FROM orders WHERE account=? AND request_key=?", (ctx.actor, key)).fetchone()
    if existing:
        return f'/me#{existing["id"]}'
    if ctx.now >= ctx.cutoff:
        raise Problem("本場已停售。", 409)
    listing = ctx.sale_option(ctx.data.get("zone", ""))
    zone, price = listing["zone"], listing["price"]
    if ctx.data.get("qty") not in ("1", "2"):
        raise Problem("每筆訂單請選擇同一票區的 1 或 2 張。")
    qty = int(ctx.data["qty"])
    if qty > ctx.free(zone, price):
        raise Problem("這個票區的可購張數不足，請重新查看活動頁。", 409)
    if qty > ctx.remaining(ctx.actor):
        raise Problem("超過下單帳號本場的剩餘購買額度。", 409)
    order_id = create_pending_order(ctx, zone, qty, price, min(ctx.now + 600, ctx.cutoff), key)
    claim_released_units(ctx, zone, price, qty, order_id=order_id)
    return f"/me#{order_id}"


def create_pending_order(ctx, zone, qty, price, deadline, request_key):
    name, email, phone = contact_details(ctx.data)
    order_id = reference("O")
    ctx.db.execute(
        """INSERT INTO orders(id,account,zone,qty,price,name,email,phone,status,created,deadline,request_key)
           VALUES(?,?,?,?,?,?,?,?,'pending',?,?,?)""",
        (order_id, ctx.actor, zone, qty, price, name, email, phone, ctx.now, deadline, request_key),
    )
    ctx.audit("order", order_id, zone, qty)
    return order_id


@view("/me", priority=30)
def my_orders(ctx):
    orders = ctx.db.execute(
        """SELECT o.*, w.id AS selected_offer FROM orders o
           LEFT JOIN waitlist w ON w.id=? AND w.order_id=o.id
           WHERE o.account=? ORDER BY o.created DESC,o.rowid DESC""", (ctx.data.get("offer"), ctx.actor),
    )
    cards = []
    for order in orders:
        order_id = esc(order["id"])
        anchor = ' id="offer"' if order["selected_offer"] else ""
        cards.append(
            f'<article id="{order_id}"><h3{anchor}>訂單號 {order_id}</h3>'
            f'<p>{esc(order["zone"])} 區 · {order["qty"]} 張 · '
            f'<strong class="state-{esc(order["status"])}">{ORDER_STATUS[order["status"]]}</strong></p>'
            f'<p>含費單價 NT${order["price"]:,} · 合計 NT${order["price"] * order["qty"]:,}</p>'
            f'<p>付款期限：{stamp(order["deadline"])}（臺灣）</p>'
            f'<p>聯絡人：{esc(order["name"])} · Email：{esc(order["email"])} · 手機：{esc(order["phone"])}</p>'
            f'{order_payment(ctx, order)}{refund_request_panel(ctx, order)}</article>'
        )
    return '<section id="orders"><h2>我的訂單</h2>' + (
        "".join(cards) or '<p>尚無訂單。可到<a href="/">活動頁</a>查看票區與張數。</p>'
    ) + "</section>"
