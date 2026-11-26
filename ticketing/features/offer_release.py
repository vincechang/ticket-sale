from urllib.parse import urlencode

from ticketing.features.offers import can_open_offer
from ticketing.features.reconciliation import audit_release
from ticketing.web import Problem, command, extra_schema, settle


extra_schema.append("""
CREATE INDEX IF NOT EXISTS unconfirmed_offer_deadlines ON waitlist(deadline)
 WHERE status='offered' AND order_id IS NULL;
""")


def can_relinquish(offer, now):
    return offer["order_id"] is None and can_open_offer(offer, now)


@settle(15)
def expire_unconfirmed_offers(ctx):
    due = ctx.db.execute(
        """SELECT id,zone,qty,price FROM waitlist
           WHERE status='offered' AND order_id IS NULL AND deadline<=?""", (ctx.now,),
    ).fetchall()
    for offer in due:
        ctx.db.execute("UPDATE waitlist SET status='expired' WHERE id=?", (offer["id"],))
        audit_release(ctx, "expire", offer, "原名額釋回（獲配逾期未結帳）", actor="system")


@command("/offer/relinquish")
def relinquish_offer(ctx):
    ctx.require("support")
    offer = ctx.db.execute("SELECT * FROM waitlist WHERE id=?", (ctx.data.get("wait_id"),)).fetchone()
    if not offer:
        raise Problem("找不到這筆候補登記。", 404)
    if can_relinquish(offer, ctx.now):
        ctx.db.execute("UPDATE waitlist SET status='withdrawn' WHERE id=?", (offer["id"],))
        audit_release(ctx, "withdraw", offer, "原名額釋回（本人請客服放棄獲配）")
    elif offer["status"] != "withdrawn":
        raise Problem("只能在期限前放棄尚未確認結帳的獲配。", 409)
    query = "?" + urlencode({"q": offer["id"]}) if ctx.data.get("q") else ""
    return f'/support{query}#{offer["id"]}'
