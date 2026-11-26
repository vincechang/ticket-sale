import secrets

from ticketing.features.offers import can_resend_offer
from ticketing.features.reconciliation import MATCHING_CASES, mail_receipt, release_destinations, search_params, support_link
from ticketing.web import Problem, awaiting_checkout, command, esc, extra_schema, form, offer_link, reference, stamp, view


STATUS = {
    "waiting": "候補中", "offered": "已獲配", "ordered": "已確認結帳",
    "withdrawn": "已放棄獲配", "expired": "獲配已逾期", "replaced": "已更換需求",
}

extra_schema.append("""
CREATE TABLE IF NOT EXISTS registration_requests(
 account TEXT NOT NULL, request_key TEXT NOT NULL, wait_id TEXT NOT NULL REFERENCES waitlist(id),
 PRIMARY KEY(account,request_key));
""")


def active_registration(ctx):
    return ctx.db.execute(
        "SELECT * FROM waitlist WHERE account=? AND status IN ('waiting','offered')", (ctx.actor,),
    ).fetchone()


@view("/")
def registration_entries(ctx):
    if ctx.now >= ctx.cutoff:
        return '<p class="wrap event-note">售票已截止，候補登記已停止。</p>'
    sold_out = [option for option in ctx.sale_options() if ctx.free(option["zone"]) == 0]
    if not sold_out:
        return ""
    if ctx.role != "buyer":
        labels = "、".join(f"{esc(item['zone'])} 區 NT${item['price']:,}" for item in sold_out)
        return f'<p class="wrap event-note">{labels} 已售罄；切換至買家身分即可登記候補。</p>'
    active = active_registration(ctx)
    if active and active["status"] == "offered":
        return '<p class="wrap event-note">已有候補獲配，請至<a href="/me">個人頁</a>查看。</p>'
    remaining = ctx.remaining(ctx.actor)
    if remaining <= 0:
        return '<p class="wrap event-note">本場剩餘購買額度：0 張，無法登記新的候補需求。</p>'
    options = "".join(f'<option value="{n}">{n} 張</option>' for n in range(1, remaining + 1))
    entries = []
    for option in sold_out:
        label = f'{option["zone"]} 區 NT${option["price"]:,}'
        fields = (f'<label>{esc(label)} 已售罄，需求張數 <select name="qty" required>'
                  f'<option value="" disabled selected>請選擇</option>{options}</select></label>')
        entries.append(form("/waitlist", fields, f"登記 {label} 候補", zone=option["choice"],
                            request_key=secrets.token_urlsafe(18)))
    return (f'<section class="wrap waitlist-entry"><h2>售罄票區候補</h2><p>本場剩餘購買額度：{remaining} 張。登記僅取得排隊資格。'
            "重送相同需求保留原登記；換區、改單價或改張數會重新排到隊尾。</p>" + "".join(entries) + "</section>")


@command("/waitlist")
def register(ctx):
    ctx.require("buyer")
    key = ctx.data.get("request_key")
    if key:
        prior = ctx.db.execute("SELECT wait_id FROM registration_requests WHERE account=? AND request_key=?",
                               (ctx.actor, key)).fetchone()
        if prior:
            return f'/me#{prior["wait_id"]}'
    wait_id = register_demand(ctx)
    if key:
        ctx.db.execute("INSERT INTO registration_requests(account,request_key,wait_id) VALUES(?,?,?)",
                       (ctx.actor, key, wait_id))
    return f"/me#{wait_id}"


def register_demand(ctx):
    option = ctx.sale_option(ctx.data.get("zone"))
    zone, price, qty = option["zone"], option["price"], ctx.data.get("qty")
    if qty not in ("1", "2"):
        raise Problem("請選擇一或兩張。")
    qty = int(qty)
    if not ctx.data.get("request_key"):
        # Old forms identify only the demand; a fresh form carries a key to explicitly rejoin.
        prior = ctx.db.execute(
            "SELECT id FROM waitlist WHERE account=? AND zone=? AND price=? AND qty=? ORDER BY rowid DESC LIMIT 1",
            (ctx.actor, zone, price, qty),
        ).fetchone()
        if prior:
            return prior["id"]
    if ctx.now >= ctx.cutoff:
        raise Problem("售票已截止，候補登記已停止。")
    active = active_registration(ctx)
    if active and (active["zone"], active["price"], active["qty"]) == (zone, price, qty):
        return active["id"]
    if active and active["status"] == "offered":
        raise Problem("已獲配；如要放棄獲配，請聯絡客服。")
    if ctx.free(zone) != 0:
        raise Problem("此票區尚有可購張數，僅全區售罄時可登記候補。")
    if qty > ctx.remaining(ctx.actor):
        raise Problem("需求張數超過本場剩餘購買額度。")
    if active:
        ctx.db.execute("UPDATE waitlist SET status='replaced' WHERE id=?", (active["id"],))
    wait_id = reference("W")
    ctx.db.execute(
        "INSERT INTO waitlist(id,account,zone,qty,price,status,created) "
        "VALUES(?,?,?,?,?,'waiting',?)",
        (wait_id, ctx.actor, zone, qty, price, ctx.now),
    )
    ctx.mail(ctx.actor, "registration", wait_id,
             f"候補登記信：{zone} 區，需求 {qty} 張，含費單價 NT${price:,}。目前僅取得排隊資格，尚無付款名額，不能憑此入場。")
    return wait_id


def support_registration_details(ctx, row):
    details = mail_receipt(ctx, row["id"], "registration", "候補登記信")
    details += (f'<p>獲配訂單號：{support_link(row["order_id"])}</p>' if row["order_id"]
                else "<p>尚無訂單號。</p>")
    if awaiting_checkout(row, ctx.now):
        focus = {"q": row["id"]} if ctx.data.get("q") else {}
        details += form("/offer/relinquish", "", "依本人要求放棄獲配", wait_id=row["id"], **focus)
    if row["released_at"] is not None:
        details += (f'<p>釋回時間：{stamp(row["released_at"])}（臺灣） · 操作者：{esc(row["released_by"])} · '
                    f'{esc(row["released_zone"])} 區釋回 {esc(row["released_qty"])} 張 · 來源：{esc(row["detail"])}</p>')
        details += release_destinations(ctx, row["release_id"])
    if row["delivery"]:
        failed = row["delivery"] == "failed"
        status = "寄送失敗（本機信箱暫時無法接收）" if failed else "已寄送"
        details += f"<p>獲配通知：{status} · 最後投遞：{stamp(row['attempted'])}（臺灣）</p>"
        attempts = ctx.db.execute(
            """SELECT kind,detail,at,actor FROM audit WHERE ref=? AND kind IN ('offer_mail_failed','offer_mail_resend')
               ORDER BY id""", (row["id"],),
        )
        for attempt in attempts:
            result = "首次寄送失敗" if attempt["kind"] == "offer_mail_failed" else attempt["detail"]
            details += (f'<p>獲配通知投遞紀錄：{esc(result)} · {stamp(attempt["at"])}（臺灣） · '
                        f'操作者：{esc(attempt["actor"])}</p>')
        if failed and can_resend_offer(row, ctx.now):
            details += form("/offer/resend", "", "重送同一封獲配通知", wait_id=row["id"])
    return details


def history(ctx, title, account=None):
    query = """SELECT w.*, o.status AS order_status, a.at AS offered_at, a.actor AS offered_by,
                      m.status AS delivery, m.at AS attempted,
                      r.id AS release_id,r.at AS released_at,r.actor AS released_by,r.zone AS released_zone,
                      r.qty AS released_qty,r.detail
               FROM waitlist w LEFT JOIN audit a ON a.ref=w.id AND a.kind='offer'
               LEFT JOIN orders o ON o.id=w.order_id
               LEFT JOIN audit r ON r.ref=w.id AND r.kind IN ('withdraw','expire')
               LEFT JOIN mail m ON m.kind='offer' AND m.ref=w.id """
    if account is None:
        query = MATCHING_CASES + query + """WHERE w.id IN (
                    SELECT wait_id FROM matches UNION ALL
                    SELECT u.wait_id FROM released_units u JOIN audit src ON src.id=u.release_id
                    WHERE src.ref=:q COLLATE NOCASE)"""
        params = search_params(ctx)
    else:
        query += "WHERE w.account=:account"
        params = {"account": account}
    rows = ctx.db.execute(query + " ORDER BY w.created DESC,w.rowid DESC", params)
    cards = []
    for row in rows:
        waiting = ""
        if row["status"] == "waiting" and ctx.now < ctx.cutoff:
            waiting = (f"<p>本場剩餘購買額度：{ctx.remaining(row['account'])} 張。"
                       "額度或同區同價的名額不足時，保留原登記時間與需求張數，不拆配。"
                       "額度恢復或有名額時，會依原順序整筆比對，無須重新登記。</p>")
        offer = ""
        if row["offered_at"] is not None:
            offer = (f"<p>獲配時間：{stamp(row['offered_at'])}（臺灣） · "
                     f"操作者：{esc(row['offered_by'])}（系統）</p>")
        if row["deadline"] is not None:
            offer += (f"<p>獲配付款期限：{stamp(row['deadline'])}（臺灣）。"
                      "獲配僅提供專屬付款機會，不能憑此入場。</p>")
        if ctx.role == "support":
            offer += support_registration_details(ctx, row)
        else:
            offer += offer_link(row, ctx.now)
            if awaiting_checkout(row, ctx.now):
                offer += "<p>如要放棄獲配，請在確認結帳前聯絡客服。</p>"
        cards.append(
            f'<article id="{esc(row["id"])}"><h3>候補登記編號：{esc(row["id"])}</h3><p>帳號：{esc(row["account"])} · '
            f"{esc(row['zone'])} 區 · 需求 {esc(row['qty'])} 張"
            f" · 狀態：{STATUS[row['status']]} · 登記時間：{stamp(row['created'])}"
            f" · 登記含費單價 NT${row['price']:,}</p>{waiting}{offer}</article>"
        )
    empty = "目前沒有候補登記。" if account else "找不到相符的候補登記。"
    records = "".join(cards) or f"<p>{empty}</p>"
    return f'<section id="registrations"><h2>{title}</h2>{records}</section>'


@view("/me")
def my_registrations(ctx):
    return history(ctx, "我的候補", ctx.actor)


@view("/support", priority=20)
def registration_history(ctx):
    return history(ctx, "候補登記紀錄")
