from ticketing.web import esc, settle, view


@settle(20)
def allocate_waitlist(ctx):
    if ctx.now >= ctx.cutoff:
        return
    waiting = ctx.db.execute(
        """SELECT w.id,w.account,w.zone,w.qty FROM waitlist w
           JOIN zones z ON z.code=w.zone AND z.price=w.price
           WHERE w.status='waiting' ORDER BY w.created,w.rowid"""
    ).fetchall()
    for entry in waiting:
        if entry["qty"] > ctx.free(entry["zone"]) or entry["qty"] > ctx.remaining(entry["account"]):
            continue
        ctx.db.execute(
            "UPDATE waitlist SET status='offered', deadline=? WHERE id=?",
            (min(ctx.now + 3600, ctx.cutoff), entry["id"]),
        )
        ctx.audit("offer", entry["id"], entry["zone"], entry["qty"], actor="system")


@view("/support")
def zone_availability(ctx):
    items = []
    for zone in ctx.db.execute("SELECT code,quota FROM zones ORDER BY code"):
        available = ctx.free(zone["code"]) if ctx.now < ctx.cutoff else 0
        items.append(f"<li>{esc(zone['code'])} 區 · 可售配額 {zone['quota']} 張 · 公開可購 {available} 張</li>")
    return f"<section><h2>票區名額</h2><ul>{''.join(items)}</ul></section>"
