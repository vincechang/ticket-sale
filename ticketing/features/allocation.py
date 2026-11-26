from ticketing.features.reconciliation import claim_released_units
from ticketing.web import settle


@settle(20)
def allocate_waitlist(ctx):
    if ctx.now >= ctx.cutoff:
        return
    waiting = ctx.db.execute(
        """SELECT w.id,w.account,w.zone,w.qty,w.price FROM waitlist w
           JOIN sale_options s ON s.zone=w.zone AND s.price=w.price
           WHERE w.status='waiting' ORDER BY w.created,w.rowid"""
    ).fetchall()
    for entry in waiting:
        if entry["qty"] > ctx.free(entry["zone"], entry["price"]) or entry["qty"] > ctx.remaining(entry["account"]):
            continue
        ctx.db.execute(
            "UPDATE waitlist SET status='offered', deadline=? WHERE id=?",
            (min(ctx.now + 3600, ctx.cutoff), entry["id"]),
        )
        ctx.audit("offer", entry["id"], entry["zone"], entry["qty"], actor="system")
        claim_released_units(ctx, entry["zone"], entry["price"], entry["qty"], wait_id=entry["id"])
