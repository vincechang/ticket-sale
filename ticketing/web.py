import html
import importlib
import pkgutil
import secrets
import sqlite3
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from . import features


IDENTITIES = {
    "alice": ("買家甲", "buyer"), "bob": ("買家乙", "buyer"),
    "carol": ("買家丙", "buyer"), "dan": ("買家丁", "buyer"),
    "staff": ("客服", "support"), "ops": ("營運", "ops"),
}
BUYER_EMAILS = {actor: f"{actor}@example.test" for actor, (_, role) in IDENTITIES.items() if role == "buyer"}
VENUE_CAPACITY = {"A": 160, "B": 240}
PAGES = {"/": "活動", "/me": "個人頁", "/support": "客服", "/ops": "營運"}
views = defaultdict(list)
commands = {}
maintenance = []
extra_schema = []
TAIPEI = timezone(timedelta(hours=8))


def view(path):
    def register(function):
        views[path].append(function)
        return function
    return register


def command(path):
    def register(function):
        if path in commands:
            raise RuntimeError("重複操作：" + path)
        commands[path] = function
        return function
    return register


def settle(priority):
    """期限處理與重新分配在同一交易內按順序完成。"""
    def register(function):
        maintenance.append((priority, function))
        return function
    return register


def run_maintenance(ctx, *, not_before=None):
    through = ctx.now
    hooks = sorted(maintenance, key=lambda item: item[0])
    while True:
        deadline = ctx.db.execute("""
            SELECT MIN(due) FROM (
              SELECT MIN(deadline) AS due FROM orders WHERE status='pending'
              UNION ALL
              SELECT MIN(deadline) FROM waitlist WHERE status='offered' AND order_id IS NULL)
        """).fetchone()[0]
        due = through if deadline is None else deadline
        if not_before is not None:
            # A command can make an overdue hold releasable only now (verified nonpayment).
            due = max(due, not_before)
        ctx.now = min(due, through)
        for _, hook in hooks:
            hook(ctx)
        if ctx.now == through:
            return


def esc(value):
    return html.escape(str(value), quote=True)


def stamp(timestamp):
    return datetime.fromtimestamp(timestamp, TAIPEI).strftime("%m/%d %H:%M:%S")


def reference(prefix):
    return f"{prefix}-{secrets.token_hex(6).upper()}"


def form(path, fields, label, **hidden):
    inputs = "".join(f'<input type="hidden" name="{esc(k)}" value="{esc(v)}">' for k, v in hidden.items())
    return f'<form method="post" action="{esc(path)}">{inputs}{fields}<button>{esc(label)}</button></form>'


def awaiting_checkout(offer, now):
    return offer["order_id"] is None and offer["status"] == "offered" and now < offer["deadline"]


def offer_link(offer, now):
    if offer["order_id"]:
        label = "查看原獲配訂單"
    elif awaiting_checkout(offer, now):
        label = "開啟專屬獲配入口"
    else:
        return ""
    url = "/me?" + urlencode({"offer": offer["id"]}) + "#offer"
    return f'<a href="{esc(url)}">{label}</a>'


class Problem(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class Context:
    def __init__(self, db, actor, data, now, cutoff):
        self.db, self.actor, self.data = db, actor, data
        self.role = IDENTITIES.get(actor, ("訪客", "guest"))[1]
        self.now, self.cutoff = now, cutoff

    def require(self, *roles):
        if self.role not in roles:
            raise Problem("請切換至有權操作的本機測試身分。", 403)

    def sale_options(self):
        return self.db.execute("SELECT * FROM sale_options ORDER BY zone, choice<>zone, price")

    def sale_option(self, choice):
        row = self.db.execute("SELECT * FROM sale_options WHERE choice=?", (choice,)).fetchone()
        if not row:
            raise Problem("沒有這個票區與價格選項。")
        return row

    def free(self, zone, price=None):
        quota = self.db.execute(
            "SELECT SUM(quota) FROM sale_options WHERE zone=? AND (? IS NULL OR price=?)", (zone, price, price),
        ).fetchone()[0]
        if quota is None:
            raise Problem("沒有這個票區與價格選項。")
        return quota - self._occupied("zone", zone, price)

    def public_free(self, zone, price=None):
        return self.free(zone, price) if self.now < self.cutoff else 0

    def remaining(self, account):
        return 2 - self._occupied("account", account)

    def _occupied(self, column, value, price=None):
        selection = f"{column}=? AND (? IS NULL OR price=?)"
        parameters = (value, price, price)
        orders = self.db.execute(
            f"SELECT COALESCE(SUM(qty),0) FROM orders WHERE {selection} AND status IN ('pending','confirming','paid')",
            parameters,
        ).fetchone()[0]
        offers = self.db.execute(
            f"SELECT COALESCE(SUM(qty),0) FROM waitlist WHERE {selection} AND status='offered'", parameters,
        ).fetchone()[0]
        return orders + offers

    def audit(self, kind, ref, zone, qty, detail="", *, actor=None):
        return self.db.execute("INSERT INTO audit(kind,ref,actor,zone,qty,at,detail) VALUES(?,?,?,?,?,?,?)",
                               (kind, ref, self.actor if actor is None else actor, zone, qty, self.now, detail)).lastrowid

    def mail(self, account, kind, ref, body, status="sent", *, recipient=None):
        address = BUYER_EMAILS[account] if recipient is None else recipient
        return self.db.execute("INSERT INTO mail(account,recipient,kind,ref,body,status,at) VALUES(?,?,?,?,?,?,?)",
                               (account, address, kind, ref, body, status, self.now)).lastrowid


SCHEMA = """
CREATE TABLE IF NOT EXISTS config(singleton INTEGER PRIMARY KEY CHECK(singleton=1), cutoff INTEGER NOT NULL, offset INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS zones(code TEXT PRIMARY KEY, price INTEGER NOT NULL, quota INTEGER NOT NULL CHECK(quota>=0), reserved INTEGER NOT NULL CHECK(reserved>=0));
CREATE TABLE IF NOT EXISTS orders(
 id TEXT PRIMARY KEY, account TEXT NOT NULL, zone TEXT NOT NULL REFERENCES zones(code), qty INTEGER NOT NULL CHECK(qty IN (1,2)),
 price INTEGER NOT NULL, name TEXT NOT NULL, email TEXT NOT NULL, phone TEXT NOT NULL,
 status TEXT NOT NULL, created INTEGER NOT NULL, deadline INTEGER NOT NULL, request_key TEXT NOT NULL, UNIQUE(account,request_key));
CREATE TABLE IF NOT EXISTS waitlist(
 id TEXT PRIMARY KEY, account TEXT NOT NULL, zone TEXT NOT NULL REFERENCES zones(code), qty INTEGER NOT NULL CHECK(qty IN (1,2)),
 price INTEGER NOT NULL, status TEXT NOT NULL, created INTEGER NOT NULL, deadline INTEGER, order_id TEXT REFERENCES orders(id));
CREATE UNIQUE INDEX IF NOT EXISTS active_waitlist ON waitlist(account) WHERE status IN ('waiting','offered');
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY,kind TEXT NOT NULL,ref TEXT NOT NULL,actor TEXT NOT NULL,zone TEXT NOT NULL,qty INTEGER NOT NULL,at INTEGER NOT NULL,detail TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS mail(id INTEGER PRIMARY KEY,account TEXT NOT NULL,kind TEXT NOT NULL,ref TEXT NOT NULL,body TEXT NOT NULL,status TEXT NOT NULL,at INTEGER NOT NULL,recipient TEXT);
"""


class Application:
    def __init__(self, database, *, capacities=(3, 3), reserves=(1, 1), cutoff=None, clock=time.time):
        self.database, self.clock = str(database), clock
        for module in pkgutil.iter_modules(features.__path__):
            importlib.import_module(f"{features.__name__}.{module.name}")
        Path(self.database).parent.mkdir(parents=True, exist_ok=True)
        db = self.connect()
        try:
            db.executescript(SCHEMA + "\n" + "\n".join(extra_schema))
            db.execute("BEGIN IMMEDIATE")
            if "recipient" not in {column["name"] for column in db.execute("PRAGMA table_info(mail)")}:
                db.execute("ALTER TABLE mail ADD COLUMN recipient TEXT")
            # Earlier versions delivered to the account, regardless of the order contact.
            db.executemany("UPDATE mail SET recipient=? WHERE recipient IS NULL AND account=?",
                           [(email, account) for account, email in BUYER_EMAILS.items()])
            db.execute("INSERT OR IGNORE INTO config(singleton,cutoff) VALUES(1,?)",
                       (int(clock()) + 86400 if cutoff is None else cutoff,))
            for i, (zone, price) in enumerate((("A", 1800), ("B", 1200))):
                if db.execute("SELECT 1 FROM zones WHERE code=?", (zone,)).fetchone():
                    continue
                quota, reserved = capacities[i], reserves[i]
                if any(type(count) is not int or count < 0 for count in (quota, reserved)):
                    raise ValueError(f"{zone} 區的可售配額與保留量必須是非負整數。")
                if quota + reserved > VENUE_CAPACITY[zone]:
                    raise ValueError(f"{zone} 區的可售配額與保留量合計超過場容 {VENUE_CAPACITY[zone]} 人。")
                db.execute("INSERT INTO zones VALUES(?,?,?,?)", (zone, price, quota, reserved))
            db.commit()
        finally:
            db.close()

    def connect(self):
        db = sqlite3.connect(self.database, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def __call__(self, environ, start_response):
        path, method = environ.get("PATH_INFO", "/"), environ["REQUEST_METHOD"]
        headers = [("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff")]
        actor = ""
        db = None
        try:
            host = environ.get("HTTP_HOST", "")
            if host.split(":")[0] not in ("localhost", "127.0.0.1"):
                raise Problem("只接受本機連線。", 403)
            if method not in ("GET", "POST"):
                raise Problem("不支援的操作。", 405)
            cookie = SimpleCookie(environ.get("HTTP_COOKIE", "")).get("demo_actor")
            if cookie and cookie.value in IDENTITIES:
                actor = cookie.value
            raw = environ.get("QUERY_STRING", "")
            if method == "POST":
                origin = environ.get("HTTP_ORIGIN")
                if origin and (urlsplit(origin).netloc != host or urlsplit(origin).scheme != "http"):
                    raise Problem("請在本機頁面送出表單。", 403)
                length = int(environ.get("CONTENT_LENGTH") or "0")
                if not 0 <= length <= 65536:
                    raise Problem("表單過大。", 413)
                raw = environ["wsgi.input"].read(length).decode("utf-8")
            data = {k: v[-1] for k, v in parse_qs(raw, keep_blank_values=True, max_num_fields=60).items()}
            db = self.connect()
            db.execute("BEGIN IMMEDIATE")
            cfg = db.execute("SELECT cutoff,offset FROM config").fetchone()
            request_time = int(self.clock())
            ctx = Context(db, actor, data, request_time + cfg["offset"], cfg["cutoff"])
            run_maintenance(ctx)
            db.execute("SAVEPOINT request")
            try:
                if method == "POST":
                    if path == "/identity":
                        actor = data.get("actor", "")
                        if actor and actor not in IDENTITIES:
                            raise Problem("未知的測試身分。")
                        headers.append(("Set-Cookie", f"demo_actor={actor}; Path=/; HttpOnly; SameSite=Strict"))
                        location = "/"
                    elif path in commands:
                        location = commands[path](ctx) or "/me"
                    else:
                        raise Problem("找不到此操作。", 404)
                    command_at = ctx.now
                    cfg = db.execute("SELECT cutoff,offset FROM config").fetchone()
                    ctx.now, ctx.cutoff = request_time + cfg["offset"], cfg["cutoff"]
                    run_maintenance(ctx, not_before=command_at)
                    headers.append(("Location", location))
                    body, status = "", 303
                elif path in PAGES:
                    if path != "/":
                        ctx.require({"/me": "buyer", "/support": "support", "/ops": "ops"}[path])
                    body = "".join(fn(ctx) or "" for fn in views[path])
                    body, status = layout(ctx, PAGES[path], body), 200
                else:
                    raise Problem("找不到此頁。", 404)
            except Problem:
                db.execute("ROLLBACK TO request")
                db.commit()
                raise
            db.commit()
        except Problem as error:
            body, status = f'<html lang="zh-Hant"><meta charset="utf-8"><p>{esc(error)}</p><a href="/">回活動頁</a></html>', error.status
        except (ValueError, UnicodeError):
            body, status = "無效的表單內容。", 400
        finally:
            if db is not None:
                db.close()
        payload = body.encode("utf-8")
        headers += [("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(payload)))]
        start_response(f"{status} {HTTPStatus(status).phrase}", headers)
        return [payload]


def layout(ctx, title, body):
    actor_name = IDENTITIES.get(ctx.actor, ("訪客", ""))[0]
    choices = '<option value="">訪客</option>' + "".join(
        f'<option value="{actor}"{" selected" if actor == ctx.actor else ""}>{name}</option>'
        for actor, (name, _) in IDENTITIES.items()
    )
    links = '<a href="/">活動</a>'
    page = {"buyer": "/me", "support": "/support", "ops": "/ops"}.get(ctx.role)
    if page:
        links += f' · <a href="{page}">{PAGES[page]}</a>'
    selector = form("/identity", f'<label>測試身分 <select name="actor">{choices}</select></label>', "切換")
    return (f'<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{title}｜展演廳售票</title><style>body{{font:1rem/1.6 system-ui;max-width:60rem;margin:auto;padding:1rem;color:#182437}}'
            f'button,input,select{{font:inherit;max-width:100%}}button{{cursor:pointer}}section,article,fieldset{{padding:.75rem;margin:.75rem 0;border:1px solid #bac5d2}}'
            f'form{{margin:.5rem 0}}label{{display:inline-block;margin:.2rem .4rem .2rem 0}}table{{display:block;overflow:auto}}th,td{{padding:.3rem}}</style></head>'
            f'<body><header><strong>本機售票演練</strong> · {esc(actor_name)} · 測試時間 {stamp(ctx.now)}（臺灣）{selector}<nav>{links}</nav></header>'
            f'<main><h1>{esc(title)}</h1>{body}</main><footer>測試配額與模擬付款；通知只寄到本機信箱。</footer></body></html>')


@view("/me")
def inbox(ctx):
    rows = ctx.db.execute(
        """SELECT m.ref,m.body,m.kind,m.account,w.id,w.order_id,w.status,w.deadline
           FROM mail m LEFT JOIN waitlist w ON m.kind='offer' AND w.id=m.ref AND w.account=?
           WHERE m.recipient=? COLLATE NOCASE AND m.status='sent' ORDER BY m.id DESC""",
        (ctx.actor, BUYER_EMAILS[ctx.actor]),
    )
    messages = []
    for row in rows:
        ref = esc(row["ref"])
        body = esc(row["body"])
        if row["kind"] == "ticket" and row["account"] == ctx.actor:
            ref = f'<a href="/me#{ref}">{ref}</a>'
        elif row["kind"] == "offer":
            link = offer_link(row, ctx.now)
            if link:
                body += " " + link
        messages.append(f'<p>{ref}：{body}</p>')
    return ("<section><h2>本機信箱</h2>" + "".join(messages)
            + f'<p>本機 Email：{esc(BUYER_EMAILS[ctx.actor])}（客服可用此地址查詢候補）</p></section>')
