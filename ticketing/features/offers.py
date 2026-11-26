from urllib.parse import urlencode

from ticketing.features.orders import CONTACT_FIELDS, create_pending_order
from ticketing.web import Problem, awaiting_checkout, command, esc, extra_schema, form, offer_link, settle, stamp, view


extra_schema.append("""
CREATE UNIQUE INDEX IF NOT EXISTS offer_notice ON mail(ref) WHERE kind='offer';
CREATE TABLE IF NOT EXISTS demo_offer_mail_failure(singleton INTEGER PRIMARY KEY CHECK(singleton=1));
""")


@view("/ops")
def delivery_control(ctx):
    armed = ctx.db.execute("SELECT 1 FROM demo_offer_mail_failure").fetchone()
    status = "下一次投遞會失敗" if armed else "正常"
    return (f'<section id="delivery"><h2>本機獲配通知</h2><p>投遞狀態：{status}。可模擬本機信箱暫時無法接收；'
            "客服可從原候補登記重送。</p>"
            + form("/demo/offer-mail", "", "模擬下一次獲配通知寄送失敗") + "</section>")


@command("/demo/offer-mail")
def fail_next_delivery(ctx):
    ctx.require("ops")
    ctx.db.execute("INSERT OR IGNORE INTO demo_offer_mail_failure VALUES(1)")
    return "/ops"


def attempt_delivery(ctx):
    forced_failure = ctx.db.execute("DELETE FROM demo_offer_mail_failure").rowcount
    return "failed" if forced_failure else "sent"


@settle(30)
def notify_offers(ctx):
    offers = ctx.db.execute(
        """SELECT w.* FROM waitlist w WHERE w.status='offered' AND w.deadline>?
           AND NOT EXISTS (SELECT 1 FROM mail m WHERE m.kind='offer' AND m.ref=w.id)
           ORDER BY w.created,w.rowid""", (ctx.now,),
    )
    for offer in offers:
        status = attempt_delivery(ctx)
        ctx.mail(offer["account"], "offer", offer["id"],
                 f'候補獲配通知：{offer["zone"]} 區 · {offer["qty"]} 張 · 含費單價 NT${offer["price"]:,}。'
                 f'付款期限：{stamp(offer["deadline"])}（臺灣）。僅供本人確認結帳，不能憑此入場。', status)
        if status == "failed":
            ctx.audit("offer_mail_failed", offer["id"], offer["zone"], offer["qty"], "本機信箱暫時無法接收", actor="system")


def can_resend_offer(offer, now):
    return awaiting_checkout(offer, now) or (offer["order_status"] == "pending" and now < offer["deadline"])


def own_offer(ctx, wait_id):
    offer = ctx.db.execute("SELECT * FROM waitlist WHERE id=? AND account=?", (wait_id, ctx.actor)).fetchone()
    if not offer:
        raise Problem("找不到這筆候補登記。", 404)
    if not offer["order_id"] and not awaiting_checkout(offer, ctx.now):
        raise Problem("這筆候補目前無法確認結帳。", 409)
    return offer


@view("/me", priority=10)
def due_tasks(ctx):
    rows = ctx.db.execute("""
        SELECT id,zone,qty,deadline,status,id AS order_id FROM orders
        WHERE account=:actor AND status='pending' AND deadline>:now
        UNION ALL
        SELECT id,zone,qty,deadline,status,order_id FROM waitlist
        WHERE account=:actor AND status='offered' AND order_id IS NULL AND deadline>:now
        ORDER BY deadline,id
    """, {"actor": ctx.actor, "now": ctx.now})
    tasks = []
    for row in rows:
        if row["order_id"]:
            state = "訂單待付款"
            link = f'<a href="#{esc(row["id"])}">前往原單付款</a>'
        else:
            state = "候補已獲配"
            link = offer_link(row, ctx.now)
        tasks.append(f'<li><div><strong>{state}</strong> · {esc(row["zone"])} 區 · {row["qty"]} 張'
                     f'<p>付款期限：{stamp(row["deadline"])}（臺灣）</p></div>{link}</li>')
    content = "<p>目前沒有需要付款或確認結帳的項目。</p>"
    if tasks:
        content = '<ul class="due-list">' + "".join(tasks) + "</ul>"
    return f'<section id="tasks"><h2>限時待辦</h2>{content}</section>'


@view("/me", priority=0)
def offer_entry(ctx):
    if "offer" not in ctx.data:
        return ""
    offer = own_offer(ctx, ctx.data["offer"])
    if offer["order_id"]:
        return ""  # The same #offer link now targets the original order on /me.
    return (f'<section id="offer"><h2>確認候補獲配結帳</h2><p>候補登記編號：{esc(offer["id"])}</p>'
            f'<p>{esc(offer["zone"])} 區 · {offer["qty"]} 張 · 含費單價 NT${offer["price"]:,}</p>'
            f'<p>付款期限：{stamp(offer["deadline"])}（臺灣）。確認後才成立待付款訂單。</p>'
            + form("/offer/checkout", CONTACT_FIELDS, "確認結帳", wait_id=offer["id"]) + "</section>")


@command("/offer/checkout")
def checkout(ctx):
    ctx.require("buyer")
    offer = own_offer(ctx, ctx.data.get("wait_id"))
    order_id = offer["order_id"]
    if not order_id:
        order_id = create_pending_order(ctx, offer["zone"], offer["qty"], offer["price"],
                                        offer["deadline"], "offer:" + offer["id"])
        ctx.db.execute("UPDATE waitlist SET status='ordered',order_id=? WHERE id=?", (order_id, offer["id"]))
    return f"/me#{order_id}"


@command("/offer/resend")
def resend_notice(ctx):
    ctx.require("support")
    notice = ctx.db.execute(
        """SELECT w.*, o.status AS order_status, m.id AS mail_id, m.status AS delivery FROM waitlist w
           LEFT JOIN orders o ON o.id=w.order_id
           JOIN mail m ON m.kind='offer' AND m.ref=w.id WHERE w.id=?""", (ctx.data.get("wait_id"),),
    ).fetchone()
    if not notice:
        raise Problem("找不到這封獲配通知。", 404)
    if not can_resend_offer(notice, ctx.now):
        raise Problem("這筆獲配目前無法付款。", 409)
    if notice["delivery"] == "failed":
        status = attempt_delivery(ctx)
        ctx.db.execute("UPDATE mail SET status=?,at=? WHERE id=?", (status, ctx.now, notice["mail_id"]))
        detail = "重送失敗" if status == "failed" else "已重送原獲配通知"
        ctx.audit("offer_mail_resend", notice["id"], notice["zone"], notice["qty"], detail)
    return "/support?" + urlencode({"q": notice["id"]}) + "#" + notice["id"]
