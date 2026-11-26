import re

from ticketing.features.reconciliation import zone_counts
from ticketing.web import VENUE_CAPACITY, Problem, command, esc, extra_schema, form, reference, stamp, view


SOURCES = {"increase": "主辦增加配額", "reserve": "保留量轉公售"}

extra_schema.append("""
CREATE TABLE IF NOT EXISTS capacity_batches(
 audit_id INTEGER PRIMARY KEY REFERENCES audit(id), price INTEGER NOT NULL CHECK(price>0));
CREATE UNIQUE INDEX IF NOT EXISTS capacity_approval_ref ON audit(ref) WHERE kind IN ('capacity_increase','capacity_reserve');
CREATE VIEW IF NOT EXISTS sale_options AS
 WITH other_prices AS (
   SELECT a.zone,b.price,SUM(a.qty) AS quota
   FROM capacity_batches b JOIN audit a ON a.id=b.audit_id JOIN zones z ON z.code=a.zone
   WHERE b.price<>z.price GROUP BY a.zone,b.price
 )
 SELECT z.code AS choice,z.code AS zone,z.price,
        z.quota-COALESCE((SELECT SUM(p.quota) FROM other_prices p WHERE p.zone=z.code),0) AS quota
 FROM zones z
 UNION ALL SELECT zone||':'||price,zone,price,quota FROM other_prices;
""")


@view("/ops", priority=20)
def approval_form(ctx):
    sources = "".join(f'<option value="{key}">{label}</option>' for key, label in SOURCES.items())
    zones = "".join(f'<option value="{zone}">{zone} 區</option>' for zone in VENUE_CAPACITY)
    fields = (f'<label>核定來源 <select name="source">{sources}</select></label>'
              f'<label>票區 <select name="zone">{zones}</select></label>'
              '<label>核定張數 <input name="qty" type="number" min="1" required></label>'
              '<label>該批含費單價（NT$） <input name="price" type="number" min="1" required></label>')
    return ('<section id="approval"><h2>主辦核定名額</h2><p>依本場測試核定條件輸入張數與價格。'
            '工作人員與公關憑證由主辦另行處理。</p>'
            + form("/ops/capacity", fields, "登錄核定名額", request_key=reference("C")) + '</section>')


def positive_integer(value, label):
    if value.isascii() and value.isdecimal() and len(value) <= 19:
        number = int(value)
        if 0 < number <= 2**63 - 1:
            return number
    raise Problem(f"{label}必須是有效的正整數。")


@command("/ops/capacity")
def approve_capacity(ctx):
    ctx.require("ops")
    source, zone = ctx.data.get("source"), ctx.data.get("zone")
    if source not in SOURCES or zone not in VENUE_CAPACITY:
        raise Problem("請選擇有效的名額來源與票區。")
    qty = positive_integer(ctx.data.get("qty", ""), "核定張數")
    price = positive_integer(ctx.data.get("price", ""), "含費單價")
    key = ctx.data.get("request_key", "")
    if not re.fullmatch(r"C-[0-9A-F]{12}", key):
        raise Problem("請重新開啟核定名額表單。")
    kind = "capacity_" + source
    prior = ctx.db.execute(
        "SELECT a.kind,a.zone,a.qty,b.price FROM audit a JOIN capacity_batches b ON b.audit_id=a.id WHERE a.ref=?",
        (key,),
    ).fetchone()
    if prior:
        if tuple(prior) != (kind, zone, qty, price):
            raise Problem("這個編號已登錄其他核定條件，請重新開啟表單。", 409)
        return f"/ops#{key}"
    stock = ctx.db.execute("SELECT quota,reserved FROM zones WHERE code=?", (zone,)).fetchone()
    from_reserve = qty if source == "reserve" else 0
    if from_reserve > stock["reserved"]:
        raise Problem("本區實際保留量不足。", 409)
    if stock["quota"] + stock["reserved"] + qty - from_reserve > VENUE_CAPACITY[zone]:
        raise Problem("核定張數超過本區場容。", 409)
    ctx.db.execute("UPDATE zones SET quota=quota+?, reserved=reserved-? WHERE code=?", (qty, from_reserve, zone))
    audit_id = ctx.audit(kind, key, zone, qty, SOURCES[source])
    ctx.db.execute("INSERT INTO capacity_batches(audit_id,price) VALUES(?,?)", (audit_id, price))
    return f"/ops#{key}"


@view("/ops", priority=10)
@view("/support")
def zone_availability(ctx):
    items = []
    batches = []
    for zone in ctx.db.execute("SELECT code,quota,reserved FROM zones ORDER BY code"):
        code = zone["code"]
        available = ctx.public_free(code)
        counts = zone_counts(ctx, code) if ctx.role == "ops" else ""
        items.append(f'<li><strong>{esc(code)} 區 · 可售配額 {zone["quota"]} 張</strong> · '
                     f'<b>公開可購 {available} 張</b> · 保留量 {zone["reserved"]} 張 · 場容 {VENUE_CAPACITY[code]} 人'
                     f'{counts}</li>')
    for option in ctx.sale_options():
        code, price = option["zone"], option["price"]
        available = ctx.public_free(code, price)
        batches.append(f"<li>{esc(code)} 區 · 含費單價 NT${price:,} · 配額 {option['quota']} 張 · 公開可購 {available} 張</li>")
    return (f'<section id="inventory"><h2>票區名額</h2><ul class="ledger">{"".join(items)}</ul>'
            f'<h3>依含費單價核對</h3><ul class="price-ledger">{"".join(batches)}</ul></section>')


@view("/ops", priority=30)
@view("/support")
def capacity_history(ctx):
    query = ctx.data.get("capacity_ref", "").strip()
    path = "/ops" if ctx.role == "ops" else "/support"
    search = (f'<form method="get" action="{path}"><label>核定紀錄編號 '
              f'<input type="search" name="capacity_ref" value="{esc(query)}"></label><button>查詢名額來源</button></form>')
    rows = ctx.db.execute(
        """SELECT a.*,b.price FROM capacity_batches b JOIN audit a ON a.id=b.audit_id
           WHERE ?='' OR a.ref=? COLLATE NOCASE ORDER BY a.id DESC""", (query, query),
    )
    records = "".join(
        f'<article id="{esc(row["ref"])}"><h3>核定紀錄 {esc(row["ref"])}</h3>'
        f'<p>來源：{esc(row["detail"])} · {esc(row["zone"])} 區 · {row["qty"]} 張 · 含費單價 NT${row["price"]:,} · '
        f'操作者：{esc(row["actor"])} · 時間：{stamp(row["at"])}（臺灣）</p></article>' for row in rows)
    return '<section id="sources"><h2>核定名額來源</h2>' + search + (records or "<p>找不到相符的核定紀錄。</p>") + "</section>"
