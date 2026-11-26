import re
import secrets

from ticketing.features.payment_review import refund_request_panel
from ticketing.features.payments import order_payment
from ticketing.features.reconciliation import claim_released_units
from ticketing.web import Problem, command, esc, form, reference, stamp, view


POSTER = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 200"
 role="img" aria-label="12 月 19 日展演廳首場海報" style="display:block;width:100%;max-width:40rem">
 <rect width="640" height="200" fill="#17334a"/>
 <path d="M340 200 442 24 530 200Z" fill="#287c83"/><circle cx="512" cy="75" r="42" fill="#f7bf66"/>
 <text x="28" y="88" fill="white" font-size="64" font-weight="bold">12.19</text>
 <text x="32" y="151" fill="white" font-size="39">展演廳首場</text>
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
    listings = []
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
        listings.append(f'<li>{esc(code)} 區 · {batch}含費單價 NT${price:,} · '
                        f'{availability}</li>')
        if available:
            label = f"{batch} " if batch else ""
            if batch:
                has_other_price = True
            choices.append(f'<option value="{esc(option["choice"])}">{esc(code)} 區 · '
                           f'{label}NT${price:,}／張 · 可購 {available} 張</option>')
            most_available = max(most_available, available)
    purchase = ""
    if ctx.role == "buyer":
        remaining = ctx.remaining(ctx.actor)
        purchase = f"<p>本場剩餘購買額度：{remaining} 張。</p>"
        if choices and remaining > 0:
            if has_other_price:
                choices.insert(0, '<option value="" disabled selected>請選擇票區與單價</option>')
            quantities = "".join(f"<option>{qty}</option>" for qty in range(1, min(remaining, most_available) + 1))
            fields = (f'<label>票區與單價 <select name="zone" required>{"".join(choices)}</select></label>'
                      f'<label>張數 <select name="qty">{quantities}</select></label>')
            purchase += form("/order", fields + CONTACT_FIELDS, "成立待付款訂單", request_key=secrets.token_urlsafe(18))
    elif ctx.role == "guest":
        purchase = "<p>請切換至買家身分登入購票。</p>"
    return (f"<section><h2>展演廳首場</h2>{POSTER}"
            "<p>活動日期：12 月 19 日 · 入場時間：18:00（本機演練，臺灣時間）</p>"
            f"<p>本場售票截止：{stamp(ctx.cutoff)}（臺灣）</p>"
            "<p>依票區入場，不選座，不保證有椅或連座。C 區不開賣。</p>"
            f"<h3>票區與張數</h3><ul>{''.join(listings)}</ul>"
            "<p>每個下單帳號同場最多 2 張，跨區、跨單合計；送出成立訂單才暫留名額。</p>"
            f"{purchase}</section>")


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


@view("/me")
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
            f'<p>{esc(order["zone"])} 區 · {order["qty"]} 張 · {ORDER_STATUS[order["status"]]}</p>'
            f'<p>含費單價 NT${order["price"]:,} · 合計 NT${order["price"] * order["qty"]:,}</p>'
            f'<p>付款期限：{stamp(order["deadline"])}（臺灣）</p>'
            f'<p>聯絡人：{esc(order["name"])} · Email：{esc(order["email"])} · 手機：{esc(order["phone"])}</p>'
            f'{order_payment(ctx, order)}{refund_request_panel(ctx, order)}</article>'
        )
    return "<section><h2>我的訂單</h2>" + ("".join(cards) or "<p>尚無訂單。</p>") + "</section>"
