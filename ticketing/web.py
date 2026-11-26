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
PAGE_INDEX = {
    "/me": (("tasks", "限時待辦"), ("tickets", "我的電子票"), ("orders", "我的訂單"),
            ("registrations", "我的候補"), ("inbox", "本機信箱")),
    "/support": (("cases", "訂單查詢"), ("registrations", "候補登記紀錄"), ("code-check", "本機測試驗碼"),
                 ("inventory", "票區名額"), ("sources", "核定名額來源")),
    "/ops": (("inventory", "票區名額"), ("approval", "主辦核定名額"), ("sources", "核定名額來源"),
             ("clock", "測試時鐘"), ("delivery", "本機獲配通知")),
}
ASSETS = {
    "/style.css": ("text/css", Path(__file__).with_name("style.css").read_bytes()),
    "/order.js": ("text/javascript", Path(__file__).with_name("order.js").read_bytes()),
}
views = defaultdict(list)
commands = {}
maintenance = []
extra_schema = []
TAIPEI = timezone(timedelta(hours=8))


def view(path, *, priority=50):
    def register(function):
        views[path].append((priority, function))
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


def identity_form(actor="", *, buyers_only=False):
    choices = [] if buyers_only else ['<option value="">訪客</option>']
    for key, (name, role) in IDENTITIES.items():
        if not buyers_only or role == "buyer":
            selected = " selected" if key == actor else ""
            choices.append(f'<option value="{key}"{selected}>{name}</option>')
    label = "買家身分" if buyers_only else "測試身分"
    fields = f'<label>{label}<select name="actor">{"".join(choices)}</select></label>'
    return form("/identity", fields, "切換至買家身分" if buyers_only else "切換身分")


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
            if method == "GET" and path in ASSETS:
                media_type, content = ASSETS[path]
                start_response("200 OK", headers + [("Content-Type", f"{media_type}; charset=utf-8"),
                                                    ("Content-Length", str(len(content)))])
                return [content]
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
                    sections = sorted(views[path], key=lambda item: item[0])
                    body = "".join(fn(ctx) or "" for _, fn in sections)
                    body, status = layout(actor, path, body, ctx.now), 200
                else:
                    raise Problem("找不到此頁。", 404)
            except Problem:
                db.execute("ROLLBACK TO request")
                db.commit()
                raise
            db.commit()
        except Problem as error:
            body, status = error_page(actor, str(error)), error.status
        except (ValueError, UnicodeError):
            body, status = error_page(actor, "無效的表單內容，請重新開啟表單。"), 400
        finally:
            if db is not None:
                db.close()
        payload = body.encode("utf-8")
        headers += [("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(payload)))]
        start_response(f"{status} {HTTPStatus(status).phrase}", headers)
        return [payload]


def layout(actor, path, body, now=None):
    name, role = IDENTITIES.get(actor, ("訪客", "guest"))
    role_page = {"buyer": "/me", "support": "/support", "ops": "/ops"}.get(role)
    links = []
    for destination in ("/", role_page):
        if destination:
            current = ' aria-current="page"' if destination == path else ""
            links.append(f'<a href="{destination}"{current}>{PAGES[destination]}</a>')
    clock = f'<p>測試時間：{stamp(now)}（臺灣）</p>' if now is not None else ""
    title = PAGES.get(path, "無法完成操作")
    if path in PAGE_INDEX:
        index = "".join(f'<a href="#{anchor}">{label}</a>' for anchor, label in PAGE_INDEX[path])
        body = (f'<div class="wrap workspace"><h1>{title}</h1><div class="work-grid">'
                f'<nav class="page-index" aria-label="{title}目錄">{index}</nav>'
                f'<div class="work-sections">{body}</div></div></div>')
    return (f'<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{title}｜展演廳售票</title><link rel="icon" href="data:,">'
            f'<link rel="stylesheet" href="/style.css"></head><body>'
            f'<a class="skip" href="#main">跳至主要內容</a><header class="site-header"><div class="wrap masthead">'
            f'<a class="brand" href="/">展演廳售票</a><details class="identity"><summary>本機演練 · {name}</summary>'
            f'<div class="identity-panel">{identity_form(actor)}{clock}</div></details></div>'
            f'<div class="nav-rule"><nav class="wrap site-nav" aria-label="主要導覽">{"".join(links)}</nav></div></header>'
            f'<main id="main" tabindex="-1">{body}</main><footer class="wrap">'
            f'本機售票演練 · 測試配額與模擬付款；通知只寄到本機信箱。</footer></body></html>')


def error_page(actor, message):
    body = (f'<div class="wrap error-page"><h1>無法完成操作</h1><p class="notice notice-alert">{esc(message)}</p>'
            '<a href="/">回活動頁</a></div>')
    return layout(actor, None, body)


@view("/me", priority=90)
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
    return ('<section id="inbox"><h2>本機信箱</h2>' + ("".join(messages) or "<p>目前沒有收到通知。</p>")
            + f'<p>本機 Email：{esc(BUYER_EMAILS[ctx.actor])}（客服可用此地址查詢候補）</p></section>')
