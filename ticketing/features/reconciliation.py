from urllib.parse import urlencode

from ticketing.web import BUYER_EMAILS, esc, extra_schema, stamp


extra_schema.append("""
CREATE TABLE IF NOT EXISTS released_units(
 id INTEGER PRIMARY KEY, release_id INTEGER NOT NULL REFERENCES audit(id), price INTEGER NOT NULL,
 wait_id TEXT REFERENCES waitlist(id), order_id TEXT REFERENCES orders(id),
 CHECK(wait_id IS NULL OR order_id IS NULL));
CREATE INDEX IF NOT EXISTS unclaimed_releases ON released_units(price,id)
 WHERE wait_id IS NULL AND order_id IS NULL;
CREATE INDEX IF NOT EXISTS units_by_release ON released_units(release_id);
CREATE INDEX IF NOT EXISTS mail_by_ref ON mail(ref,kind);
""")


MATCHING_CASES = """
WITH matching_refs(ref) AS (
 SELECT id FROM orders WHERE :q='' OR :q COLLATE NOCASE IN (id,email) OR account=:mailbox
 UNION ALL SELECT id FROM waitlist WHERE :q='' OR id=:q COLLATE NOCASE OR account=:mailbox
 UNION ALL SELECT ref FROM mail WHERE recipient=:q COLLATE NOCASE
 UNION ALL SELECT order_id FROM tickets WHERE holder=:mailbox
), matches(wait_id,order_id) AS (
 SELECT id,order_id FROM waitlist WHERE id IN matching_refs OR order_id IN matching_refs
 UNION ALL
 SELECT NULL,id FROM orders WHERE id IN matching_refs
)
"""


def search_params(ctx):
    query = ctx.data.get("q", "").strip()
    mailbox = next((actor for actor, email in BUYER_EMAILS.items() if email == query.lower()), None)
    return {"q": query, "mailbox": mailbox}


def audit_release(ctx, kind, row, detail, *, actor=None):
    release_id = ctx.audit(kind, row["id"], row["zone"], row["qty"], detail, actor=actor)
    ctx.db.executemany("INSERT INTO released_units(release_id,price) VALUES(?,?)",
                       [(release_id, row["price"])] * row["qty"])


def claim_released_units(ctx, zone, price, qty, *, wait_id=None, order_id=None):
    # Trace the oldest unclaimed releases of this price, including units taken by public checkout.
    ctx.db.execute(
        """UPDATE released_units SET wait_id=?,order_id=? WHERE id IN (
             SELECT u.id FROM released_units u JOIN audit a ON a.id=u.release_id
             WHERE u.wait_id IS NULL AND u.order_id IS NULL AND a.zone=? AND u.price=?
             ORDER BY u.id LIMIT ?)""", (wait_id, order_id, zone, price, qty),
    )


def support_link(ref):
    return f'<a href="/support?{esc(urlencode({"q": ref}))}#{esc(ref)}">{esc(ref)}</a>'


def mail_receipt(ctx, ref, kind, label):
    rows = ctx.db.execute("SELECT recipient,status,at FROM mail WHERE ref=? AND kind=? ORDER BY id", (ref, kind))
    return "".join(
        f'<p>{label}：{"已寄送" if row["status"] == "sent" else "寄送失敗"} · '
        f'收件 Email：{esc(row["recipient"])} · {stamp(row["at"])}（臺灣）</p>' for row in rows
    )


def release_destinations(ctx, release_id):
    rows = ctx.db.execute(
        """SELECT u.wait_id,u.order_id,o.account,COUNT(*) AS qty FROM released_units u
           LEFT JOIN orders o ON o.id=u.order_id
           WHERE u.release_id=? GROUP BY u.wait_id,u.order_id,o.account ORDER BY MIN(u.id)""", (release_id,),
    )
    items = []
    for row in rows:
        if row["wait_id"]:
            items.append(f'<p>遞補登記：{support_link(row["wait_id"])} · 承接 {row["qty"]} 張</p>')
        elif row["order_id"]:
            items.append(f'<p>公開購票承接 {row["qty"]} 張 · 下單帳號：{esc(row["account"])} · '
                         f'訂單號：{support_link(row["order_id"])}</p>')
        else:
            items.append(f'<p>尚未再分配 {row["qty"]} 張。</p>')
    return "".join(items) or "<p>此筆舊釋回未留存遞補連結。</p>"


def zone_counts(ctx, zone):
    waiting, demand, offered = ctx.db.execute(
        """SELECT COUNT(*) FILTER (WHERE status='waiting'),
                  COALESCE(SUM(qty) FILTER (WHERE status='waiting'),0),
                  COALESCE(SUM(qty) FILTER (WHERE status='offered'),0)
           FROM waitlist WHERE zone=?""", (zone,),
    ).fetchone()
    orders = dict(ctx.db.execute(
        "SELECT status,SUM(qty) FROM orders WHERE zone=? GROUP BY status", (zone,),
    ))
    return (f'<div class="counts"><span>候補 {waiting} 筆／需求 {demand} 張</span><span>候補獲配 {offered} 張</span>'
            f'<span>待付款 {orders.get("pending", 0)} 張</span><span>付款確認中 {orders.get("confirming", 0)} 張</span>'
            f'<span>已售 {orders.get("paid", 0)} 張</span></div>')
