from ticketing.web import Problem, command, form, stamp, view


@view("/ops")
def clock_panel(ctx):
    fields = '<label>推進秒數 <input name="seconds" type="number" min="1" max="86400" value="60" required></label>'
    return (f'<section id="clock"><h2>測試時鐘</h2><p>本場測試停售：{stamp(ctx.cutoff)}（臺灣）。'
            "推進後將依新時間處理期限。</p>" + form("/demo/clock", fields, "推進測試時間") + "</section>")


@command("/demo/clock")
def advance_clock(ctx):
    ctx.require("ops")
    seconds = int(ctx.data.get("seconds", "0"))
    if not 1 <= seconds <= 86400:
        raise Problem("每次可推進 1 到 86400 秒。")
    ctx.db.execute("UPDATE config SET offset=offset+?", (seconds,))
    return "/ops"
