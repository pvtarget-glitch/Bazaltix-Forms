import hub_login
import asyncio
import tempfile
from starlette.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
import base64
import hmac
import channels
import outcomes
from urllib.parse import quote
import csv
import hashlib
import io
import json
import logging
import os
import re
import secrets
import sqlite3
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager, contextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from openpyxl import Workbook
from pydantic import BaseModel, ConfigDict, Field, model_validator

VERSION = "0.10.0"
SIGNING = secrets.token_bytes(32)
ROOT = Path(__file__).parent
DB = ROOT / "data/forms.db"
PASSWORD = os.getenv("ADMIN_PASSWORD", "")
CRM = os.getenv("CRM_URL", "").rstrip("/")
KEY = os.getenv("CRM_KEY", "")
sessions = {}
limits = defaultdict(deque)


@contextmanager
def database(write=False):
    conn = sqlite3.connect(DB, timeout=8)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            if write:
                conn.execute("BEGIN IMMEDIATE")
            yield conn
    finally:
        conn.close()


def initialize():
    if len(PASSWORD) < 16:
        raise RuntimeError("Set ADMIN_PASSWORD (16+ characters)")
    DB.parent.mkdir(exist_ok=True)
    with database() as db:
        db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS conversions(
          eid TEXT PRIMARY KEY,ticket TEXT,ref TEXT,target TEXT,step INTEGER,due REAL,expires REAL);
        CREATE INDEX IF NOT EXISTS conversion_due ON conversions(target,due);
        CREATE TABLE IF NOT EXISTS receipts(ticket TEXT PRIMARY KEY, expires INTEGER NOT NULL, fingerprint TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS expiry ON receipts(expires);
        CREATE TABLE IF NOT EXISTS files(eid TEXT PRIMARY KEY, name TEXT NOT NULL, content BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS notifications(
          eid TEXT NOT NULL, channel TEXT NOT NULL, target TEXT NOT NULL, message TEXT NOT NULL,
          due REAL, attempts INTEGER DEFAULT 0, state TEXT DEFAULT 'pending', PRIMARY KEY(eid,channel)
        );
        CREATE INDEX IF NOT EXISTS notify_due ON notifications(due) WHERE due IS NOT NULL;
        CREATE TABLE IF NOT EXISTS forms (
          id TEXT PRIMARY KEY, draft TEXT NOT NULL, live TEXT, endpoint TEXT, rev INTEGER DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS daily (
          form TEXT NOT NULL, day TEXT NOT NULL, views INTEGER NOT NULL DEFAULT 0,
          submissions INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(form,day)
        );
        CREATE TABLE IF NOT EXISTS archive(form TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS replies (
          seq INTEGER PRIMARY KEY, form TEXT NOT NULL, eid TEXT UNIQUE NOT NULL,
          received TEXT NOT NULL, answers TEXT NOT NULL, event TEXT, destination TEXT,
          state TEXT NOT NULL, attempts INTEGER DEFAULT 0, due REAL, order_id TEXT
        );
        CREATE TABLE IF NOT EXISTS flow_replies(eid TEXT PRIMARY KEY, title TEXT NOT NULL, fields TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS by_form ON replies(form,seq);
        CREATE INDEX IF NOT EXISTS by_due ON replies(due) WHERE due IS NOT NULL;
        """)


def settings_file():
    return DB.with_name("settings.json")


def config():
    return channels.load(settings_file()) or channels.Settings(
        url=CRM, key=KEY, crm=bool(KEY and channels.valid_url(CRM)))


def connected():
    return config().crm


async def deliver(client):
    cfg = config()
    if not cfg.crm:
        return False
    with database() as db:
        row = db.execute("SELECT * FROM replies WHERE due<=? AND destination=? ORDER BY due LIMIT 1",
                         (time.time(), cfg.url)).fetchone()
    if not row:
        return False
    order, due, status = None, None, 0
    attempt = row["attempts"] + 1
    try:
        res = await client.post(cfg.url + "/api/v1/events", content=row["event"].encode(),
                                headers={"Authorization": "Bearer " + cfg.key, "Content-Type": "application/json"})
        status = res.status_code
        if status == 200:
            order = str(UUID(str(res.json()["orderId"])))
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        status = 0
    if not order and attempt < 6 and (not status or status == 429 or status >= 500):
        delay = 30 * 2 ** (attempt - 1)
        if status == 429:
            with suppress(ValueError):
                delay = max(delay, min(86400, int(res.headers.get("Retry-After", "0"))))
        due = time.time() + delay
    with database(True) as db:
        db.execute("""UPDATE replies SET state=?,attempts=?,due=?,order_id=? WHERE seq=?""",
                   ("sent" if order else str(status or "network"), attempt, due, order, row["seq"]))
        if order:
            db.execute("UPDATE conversions SET due=? WHERE eid=?",(time.time(),row["eid"]))
    return True


async def worker(alerts=False):
    async with httpx.AsyncClient(timeout=8, trust_env=False) as client:
        while True:
            try:
                if await (channels.notify(database, client, config()) if alerts else deliver(client)):
                    continue
            except Exception:
                logging.error("Delivery deferred. Check CRM and SQLite availability.")
            await asyncio.sleep(3)


@asynccontextmanager
async def lifespan(app):
    initialize()
    tasks = [asyncio.create_task(worker(flag)) for flag in (True, False)]
    with database(True) as db:
        db.execute("DELETE FROM conversions WHERE target<>? OR expires<=?",(outcomes.destination(),time.time()))
    if outcomes.enabled():
        tasks.append(asyncio.create_task(outcomes.run(database,config)))
    yield
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")


@app.exception_handler(RequestValidationError)
async def validation_error(req, error):
    return JSONResponse({"detail": "Проверьте значения полей"}, status_code=422)


@app.middleware("http")
async def protect(req: Request, call_next):
    if req.method in {"POST", "PUT"}:
        size = req.headers.get("content-length", "")
        cap = 3000000 if req.url.path.startswith("/api/public/") else 131072
        if req.url.path == "/api/forms":
            cap = 1200000
        if req.url.path == "/api/restore":
            cap = 1024**3
        if len(size)>10 or not size.isdecimal() or int(size) > cap or "transfer-encoding" in req.headers:
            return Response(status_code=413)
        if req.url.path == "/api/login" or req.url.path.startswith("/api/public/"):
            now = time.monotonic()
            key = (req.client.host, req.url.path == "/api/login")
            if len(limits) > 5000:
                for k in list(limits):
                    if not limits[k] or limits[k][-1] <= now - 60:
                        del limits[k]
            bucket = limits[key]
            while bucket and bucket[0] <= now - 60:
                bucket.popleft()
            if len(bucket) >= (10 if key[1] else config().limit):
                return Response(status_code=429)
            bucket.append(now)
    if req.url.path.startswith("/api/public/") and req.method == "POST" and not req.headers.get("content-type","").lower().startswith("application/json"):
        return JSONResponse({}, status_code=415)
    response = await call_next(req)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    if not req.url.path.startswith("/f/"):
        response.headers["X-Frame-Options"] = "DENY"
    return response


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


Label = Annotated[str, Field(min_length=1, max_length=100, pattern=r"^[^\x00-\x1f]+$")]


class Item(Model):
    id: str = Field(pattern=r"^[a-z0-9_-]{1,40}$")
    label: Label
    kind: Literal["text", "name", "phone", "email", "long", "select", "check", "file"]
    required: bool
    new_page: bool = False
    options: list[Label] = Field(default_factory=list, max_length=30)
    parent: str = ""
    equals: str = ""


class Design(Model):
    color: str = Field(default="#10b981", pattern="^#[0-9a-fA-F]{6}$")
    background: str = Field(default="#f4f6fb", pattern="^#[0-9a-fA-F]{6}$")
    logo: str = Field(default="", max_length=200000)
    cover: str = Field(default="", max_length=700000)

    @model_validator(mode="after")
    def raster_only(self):
        for image in (self.logo, self.cover):
            if not image:
                continue
            prefix, _, data = image.partition(",")
            signatures = {"data:image/jpeg;base64": b"\xff\xd8\xff",
                          "data:image/png;base64": b"\x89PNG\r\n\x1a\n"}
            if prefix not in signatures or not base64.b64decode(data, validate=True).startswith(signatures[prefix]):
                raise ValueError("Invalid image")
        return self


class Form(Model):
    design: Design = Field(default_factory=Design)
    title: Label
    description: str = Field(max_length=400)
    fields: list[Item] = Field(min_length=1, max_length=30)
    crm: bool = False
    flow: bool = False

    @model_validator(mode="after")
    def check_fields(self):
        seen = {}
        for f in self.fields:
            if f.id in seen or f.id in ("__proto__", "constructor", "prototype"):
                raise ValueError("Duplicate field ID")
            if f.kind == "select" and (not f.options or len(set(f.options)) != len(f.options)):
                raise ValueError("Invalid choices")
            if f.parent and (f.parent not in seen or seen[f.parent].kind != "select"
                             or f.equals not in seen[f.parent].options):
                raise ValueError("Invalid condition")
            seen[f.id] = f
        if sum(f.kind == "file" for f in self.fields) > 1:
            raise ValueError("Only one attachment allowed")
        if self.crm:
            for kind in ("name", "phone"):
                match = [f for f in self.fields if f.kind == kind]
                if len(match) != 1 or match[0].parent or not match[0].required:
                    raise ValueError("CRM requires one unconditional name and phone")
        return self


class Login(BaseModel):
    password: str


@app.post("/api/login")
def login(body: Login):
    if not secrets.compare_digest(body.password.encode(), PASSWORD.encode()):
        raise HTTPException(401)
    token = hub_session("admin",43200)
    return {"token": token}


def admin(authorization: str = Header("")):
    token = authorization.removeprefix("Bearer ")
    if not authorization.startswith("Bearer ") or sessions.get(token, 0) <= time.time():
        raise HTTPException(401)
    return token


@app.post("/api/logout")
def logout(token=Depends(admin)):
    sessions.pop(token, None)


@app.get("/api/settings", dependencies=[Depends(admin)])
def settings():
    return channels.public(config())


@app.post("/api/settings", dependencies=[Depends(admin)])
def configure(body: channels.Settings):
    cfg = channels.prepare(body, config())
    channels.store(settings_file(), cfg)
    return channels.public(cfg)


@app.post("/api/settings/test/{channel}", dependencies=[Depends(admin)])
async def test_channel(channel: Literal["telegram", "email"]):
    cfg = config()
    if not getattr(cfg, channel):
        raise HTTPException(400)
    try:
        async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
            await channels.send(client, cfg, channel, "Bazaltix Forms · Проверка уведомлений")
    except Exception:
        raise HTTPException(502, "Не удалось отправить. Проверьте настройки и доступ к сети.") from None
    return {"ok": True}


@app.get("/api/files/{eid}", dependencies=[Depends(admin)])
def download(eid: UUID):
    with database() as db:
        row = db.execute("SELECT * FROM files WHERE eid=?", (str(eid),)).fetchone()
    if not row:
        raise HTTPException(404)
    return Response(row["content"], media_type="application/octet-stream", headers={
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(row["name"], safe=""),
        "Content-Security-Policy": "sandbox"})


@app.get("/")
@app.get("/f/{form_id}")
def index():
    return FileResponse(ROOT / "static/index.html")


@app.get("/logo.svg")
def logo():
    return FileResponse(ROOT / "assets/logo.svg")


@app.get("/api/health")
def health():
    with database() as db:
        db.execute("SELECT 1 FROM forms LIMIT 1")
    return {"version": VERSION, "status": "ok"}


@app.get("/.well-known/bazaltix.json")
def manifest():
    return {"spec": "1.0", "id": "forms", "name": "Bazaltix Forms", "version": VERSION,
            "api": ["forms.submit.v1"], "publishes": ["crm.order.create.v1","forms.outcome.v1","forms.reply.v1"], "accepts": []}


@app.get("/api/v1/flow/forms")
def flow_feed(form:str="",after:int|None=None,x_flow_key:str=Header("")):
    key=os.getenv("FORMS_FLOW_KEY","")
    if not re.fullmatch("[a-f0-9]{64}",key) or not secrets.compare_digest(key.encode(),x_flow_key.encode()):
        raise HTTPException(403,"Flow отключён")
    with database() as db:
        rows=db.execute("SELECT id,live FROM forms WHERE live IS NOT NULL AND id NOT IN (SELECT form FROM archive)")
        catalog=[]
        for row in rows:
            live=json.loads(row["live"])
            if live.get("flow"):
                fields=[{k:f[k] for k in ("id","kind","label","required")} for f in live["fields"] if f["kind"]!="file"]
                catalog.append(dict(id=row["id"],title=live["title"],crm=live.get("crm",False),fields=fields))
        if not form:
            return dict(forms=catalog)
        if not any(f["id"]==form for f in catalog):
            raise HTTPException(404,"Форма не подключена")
        if after is None:
            return dict(cursor=db.execute("SELECT coalesce(max(seq),0) FROM replies WHERE form=?",(form,)).fetchone()[0],events=[])
        if not 0<=after<2**63:
            raise HTTPException(422)
        events=[]
        for row in db.execute("""SELECT r.seq,r.eid,r.answers,r.event IS NOT NULL direct,f.title,f.fields
              FROM replies r JOIN flow_replies f ON f.eid=r.eid WHERE r.form=? AND r.seq>? ORDER BY r.seq LIMIT 25""",(form,after)):
            answers={fid:value for fid,_,value in json.loads(row["answers"])}
            data={"field."+fid:answers.get(fid,"") for fid in json.loads(row["fields"])}
            events.append(dict(id=row["seq"],direct=bool(row["direct"]),data=dict(data,id=row["eid"],title=row["title"])))
        return dict(cursor=events[-1]["id"] if events else after,events=events)


@app.get("/api/cms-catalog", dependencies=[Depends(admin)])
def cms_catalog():
    with database() as db:
        rows = db.execute("""SELECT id,live FROM forms WHERE live IS NOT NULL AND live!=''
                             AND NOT EXISTS (SELECT 1 FROM archive WHERE form=forms.id)
                             ORDER BY rowid DESC""")
        return [{"id":row["id"],"title":json.loads(row["live"])["title"]} for row in rows]


@app.get("/api/forms", dependencies=[Depends(admin)])
def forms():
    with database() as db:
        rows = db.execute("""SELECT *, EXISTS(SELECT 1 FROM archive WHERE form=forms.id) AS archived, (SELECT count(*) FROM replies WHERE form=forms.id) AS n
                             FROM forms ORDER BY archived, rowid DESC""")
        return {"version": VERSION, "workspace":config().workspace, "setup":not settings_file().exists() and not db.execute("SELECT 1 FROM forms LIMIT 1").fetchone(), "connected": connected(), "forms": [
            {"id": r["id"], "archived": bool(r["archived"]), "draft": json.loads(r["draft"]), "rev": r["rev"], "count": r["n"],
             "published": bool(r["live"]), "changed": bool(r["live"] and r["live"] != r["draft"])}
            for r in rows]}


@app.post("/api/forms", dependencies=[Depends(admin)])
def save(body: Form, action: Literal["draft", "publish", "close"], id: str = "", rev: int = 0):
    raw = body.model_dump_json()
    with database(True) as db:
        old = db.execute("SELECT * FROM forms WHERE id=?", (id,)).fetchone()
        if id and (not old or old["rev"] != rev or db.execute("SELECT 1 FROM archive WHERE form=?", (id,)).fetchone()):
            raise HTTPException(409)
        live = raw if action == "publish" else (old["live"] if old and action == "draft" else None)
        if action == "publish" and body.crm and not connected():
            raise HTTPException(400)
        endpoint = old["endpoint"] if old and action == "draft" else (config().url if live and body.crm else None)
        if old:
            db.execute("UPDATE forms SET draft=?,live=?,endpoint=?,rev=rev+1 WHERE id=?", (raw, live, endpoint, id))
        else:
            id = uuid4().hex
            db.execute("INSERT INTO forms(id,draft,live,endpoint) VALUES(?,?,?,?)", (id, raw, live, endpoint))
    return {"id": id}


def published(db, id):
    row = db.execute("SELECT live,endpoint FROM forms WHERE id=?", (id,)).fetchone()
    if not row or not row[0]:
        raise HTTPException(404)
    return Form.model_validate_json(row[0]), hashlib.sha256((row[0]+(row[1] or "")).encode()).hexdigest(), row[1]


@app.get("/api/public/{id}")
def public(id: str):
    with database() as db:
        form, version, endpoint = published(db, id)
        opened = int(time.time())
        db.execute("""INSERT INTO daily(form,day,views) VALUES(?,date(?, 'unixepoch'),1)
                      ON CONFLICT(form,day) DO UPDATE SET views=views+1""", (id, opened))
        nonce = secrets.token_hex(16)
        expires = opened + 7200
        payload = f"{id}:{version}:{expires}:{nonce}".encode()
        signature = hmac.digest(SIGNING, payload, "sha256").hex()
        return {"form": form, "version": f"{expires}.{nonce}.{signature}", "measure": outcomes.enabled()}


class Upload(Model):
    name: str = Field(min_length=1, max_length=120, pattern=r"^[^/\\\x00-\x1f]+$")
    content: str = Field(max_length=3000000)

    def decode(self):
        try:
            raw = base64.b64decode(self.content, validate=True)
        except ValueError:
            raise HTTPException(422, "Вложение")
        magic = {"pdf": b"%PDF-", "jpg": b"\xff\xd8\xff", "jpeg": b"\xff\xd8\xff", "png": b"\x89PNG\r\n\x1a\n"}
        ext = self.name.lower().split(".")[-1]
        if len(raw) > 2**21:
            raise HTTPException(413)
        if "." not in self.name or ext not in magic or not raw.startswith(magic[ext]):
            raise HTTPException(422, "Вложение")
        return raw


class Submission(Model):
    visit: str = ""
    answers: dict[str, str]
    version: str
    website: str = ""
    upload: Upload | None = None


def validate(form, answers):
    visible, mapped, items = {}, {}, []
    for field in form.fields:
        if field.parent and visible.get(field.parent) != field.equals:
            continue
        value = answers.get(field.id, "").strip()
        if field.kind == "phone":
            value = re.sub(r"[ ()-]", "", value)
        patterns = {"phone": r"\+?[0-9]{10,15}", "email": r"[^@\s]+@[^@\s]+\.[^@\s]+", "check": "yes"}
        if ((field.required and not value) or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", value)
                or len(value) > {"long": 3000, "name": 100}.get(field.kind, 250)
                or (value and field.kind == "select" and value not in field.options)
                or (value and field.kind in patterns and not re.fullmatch(patterns[field.kind], value))):
            raise HTTPException(422, field.label)
        visible[field.id] = value
        mapped[field.kind] = value
        items.append([field.id, field.label, value])
    if set(answers) - visible.keys():
        raise HTTPException(422)
    return mapped, items


@app.post("/api/public/{id}")
def submit(id: str, body: Submission):
    if body.website:
        raise HTTPException(400)
    with database(True) as db:
        form, version, endpoint = published(db, id)
        parts = body.version.split(".")
        if len(parts) != 3 or not re.fullmatch(r"[0-9]{10}", parts[0]):
            raise HTTPException(409)
        expiry, nonce, signature = parts
        expected = hmac.digest(SIGNING, f"{id}:{version}:{expiry}:{nonce}".encode(), "sha256").hex()
        if int(expiry) <= time.time() or not secrets.compare_digest(expected.encode(), signature.encode()):
            raise HTTPException(409)
        db.execute("DELETE FROM receipts WHERE expires<=?", (int(time.time()),))
        file = next((f for f in form.fields if f.kind == "file"), None)
        if file and file.id in body.answers:
            raise HTTPException(422, "Вложение")
        if body.upload:
            if not file:
                raise HTTPException(422, "Вложение")
            body.answers[file.id] = body.upload.name
        data, answers = validate(form, body.answers)
        content = body.upload.decode() if body.upload else b""
        fingerprint = hashlib.sha256(json.dumps(answers).encode() + content).hexdigest()
        if not db.execute("INSERT OR IGNORE INTO receipts VALUES(?,?,?)", (signature, expiry, fingerprint)).rowcount:
            prior = db.execute("SELECT fingerprint FROM receipts WHERE ticket=?", (signature,)).fetchone()
            if fingerprint != prior[0]:
                raise HTTPException(409)
            return {"accepted": True}
        eid = str(uuid4())
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        event = None
        if form.crm:
            event = json.dumps({"id": eid, "type": "crm.order.create.v1", "occurredAt": now,
                                "data": {"title": form.title, "name": data["name"], "phone": data["phone"]}})
        db.execute("""INSERT INTO replies(form,eid,received,answers,event,destination,state,due)
                      VALUES(?,?,?,?,?,?,?,?)""",
                   (id, eid, now, json.dumps(answers), event, endpoint,
                    "pending" if event else "local", time.time() if event else None))
        if form.flow:
            fields=[f.id for f in form.fields if f.kind!="file"]
            db.execute("INSERT INTO flow_replies VALUES(?,?,?)",(eid,form.title,json.dumps(fields)))
        if body.upload:
            if db.execute("SELECT coalesce(sum(length(content)),0) FROM files").fetchone()[0] + len(content) > 512*1024**2:
                raise HTTPException(507, "Лимит вложений исчерпан")
            db.execute("INSERT INTO files VALUES(?,?,?)", (eid, body.upload.name, content))
        # Credit the original opening, even for a response completed after midnight UTC.
        db.execute("""UPDATE daily SET submissions=submissions+1
                      WHERE form=? AND day=date(?, 'unixepoch')""", (id, int(expiry)-7200))
        channels.enqueue(db, config(), eid, form.title)
        outcomes.enqueue(db,eid,body.visit)
    return {"accepted": True}


@app.get("/api/forms/{id}/replies", dependencies=[Depends(admin)])
def replies(id: str, q: str = Query("", max_length=100), export: Literal["csv", "xlsx", ""] = "",
            offset: int = Query(0, ge=0), focus: UUID|None = None):
    rows = []
    cfg = config()
    with database() as db:
        if focus and not q and not export:
            newer=db.execute("""SELECT count(*) FROM replies WHERE form=? AND seq>(
                SELECT seq FROM replies WHERE form=? AND eid=?)""",(id,id,str(focus))).fetchone()[0]
            offset=newer//50*50
        for r in db.execute("SELECT * FROM replies WHERE form=? ORDER BY seq DESC", (id,)):
            answers = json.loads(r["answers"])
            if q.casefold() not in " ".join(v for _, _, v in answers).casefold():
                continue
            rows.append(dict(id=r["eid"], received=r["received"], answers=answers, state=r["state"],
                             attempts=r["attempts"], due=r["due"], order=r["order_id"],
                             blocked=bool(r["event"] and not r["order_id"] and
                                          (not cfg.crm or r["destination"] != cfg.url))))
            if not export:
                attachment = db.execute("SELECT name FROM files WHERE eid=?", (r["eid"],)).fetchone()
                rows[-1]["file"] = attachment[0] if attachment else None
                rows[-1]["alerts"] = dict(db.execute("SELECT channel,state FROM notifications WHERE eid=?", (r["eid"],)))
            if not export and len(rows) > offset + 50:
                break
    if not export:
        return {"offset":offset,"items": rows[offset:offset+50], "more": len(rows) > offset + 50}
    columns = dict.fromkeys((key, label) for r in rows for key, label, v in r["answers"])
    table = [["UTC", "CRM", "Order ID", *[label for _, label in columns]]]
    for r in rows:
        values = {(key, label): v for key, label, v in r["answers"]}
        table.append([r["received"], r["state"], r["order"] or "", *[values.get(k, "") for k in columns]])
    for row in table:
        for i, val in enumerate(row):
            if val.lstrip().startswith(("=", "+", "-", "@")):
                row[i] = "'" + val
    if export == "csv":
        out = io.StringIO()
        csv.writer(out, delimiter=";").writerows(table)
        return Response(out.getvalue().encode("utf-8-sig"), media_type="text/csv")
    book = Workbook(write_only=True)
    sheet = book.create_sheet("Forms")
    for row in table:
        sheet.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    return Response(buffer.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@app.post("/api/retry/{eid}", dependencies=[Depends(admin)])
def retry(eid: UUID):
    with database(True) as db:
        if not connected() or not db.execute("""UPDATE replies SET due=?, attempts=0, state='pending'
            WHERE eid=? AND destination=? AND order_id IS NULL AND due IS NULL""",
                                               (time.time(), str(eid), config().url)).rowcount:
            raise HTTPException(409)
    return {"queued": True}


@app.post("/api/forms/{id}/manage", dependencies=[Depends(admin)])
def manage(id: str, action: Literal["duplicate", "archive", "unarchive"], rev: int):
    with database(True) as db:
        row = db.execute("SELECT * FROM forms WHERE id=? AND rev=?", (id, rev)).fetchone()
        if not row:
            raise HTTPException(409)
        if action == "duplicate":
            draft = Form.model_validate_json(row["draft"])
            draft.title = draft.title[:96] + " (2)"
            draft.flow = draft.crm = False
            id = uuid4().hex
            db.execute("INSERT INTO forms(id,draft) VALUES(?,?)", (id, draft.model_dump_json()))
        else:
            if action == "archive":
                db.execute("INSERT OR IGNORE INTO archive VALUES(?)", (id,))
            elif not db.execute("DELETE FROM archive WHERE form=?", (id,)).rowcount:
                raise HTTPException(409)
            db.execute("UPDATE forms SET live=NULL, endpoint=NULL, rev=rev+1 WHERE id=?", (id,))
    return {"id": id}


@app.get("/api/forms/{id}/stats", dependencies=[Depends(admin)])
def stats(id: str, days: int = Query(30, ge=1, le=366)):
    with database() as db:
        rows = db.execute("""SELECT day,views,submissions FROM daily
            WHERE form=? AND day>=date('now',?) ORDER BY day DESC""", (id, f"-{days-1} days"))
        return [dict(row) for row in rows]


@app.get("/api/storage", dependencies=[Depends(admin)])
def storage(offset: int = Query(0, ge=0)):
    with database() as db:
        usage = db.execute("SELECT coalesce(sum(length(content)),0), count(*) FROM files").fetchone()
        items = db.execute("""SELECT files.eid, name, length(content) AS size, received,
            json_extract(forms.draft,'$.title') AS title FROM files
            JOIN replies ON files.eid=replies.eid JOIN forms ON replies.form=forms.id
            ORDER BY size DESC, files.eid LIMIT 30 OFFSET ?""", (offset,))
        return {"used": usage[0], "count": usage[1], "quota": 512 * 1024**2, "items": list(map(dict, items))}


@app.delete("/api/files/{eid}", dependencies=[Depends(admin)])
def remove_file(eid: UUID):
    with database(True) as db:
        if not db.execute("DELETE FROM files WHERE eid=?", (str(eid),)).rowcount:
            raise HTTPException(404)
    return {"ok": True}


def records(db):
    yield ["Bazaltix Forms", 1]
    for form in db.execute("SELECT id,draft,live FROM forms ORDER BY rowid"):
        yield ["form", json.loads(form["draft"]), json.loads(form["live"]) if form["live"] else None]
        for r in db.execute("""SELECT received,answers,name,content FROM replies
                LEFT JOIN files USING(eid) WHERE form=? ORDER BY seq""", (form["id"],)):
            file = None if not r["content"] else dict(name=r["name"], content=base64.b64encode(r["content"]).decode())
            yield ["reply", r["received"], json.loads(r["answers"]), file]
        for row in db.execute("SELECT day,views,submissions FROM daily WHERE form=?", (form["id"],)):
            yield ["day", *row]


def backup_lines():
    checksum = hashlib.sha256()
    with database() as db:
        db.execute("BEGIN")
        for record in records(db):
            line = (json.dumps(record, ensure_ascii=False) + "\n").encode()
            checksum.update(line)
            yield line
        yield (json.dumps(["end", checksum.hexdigest()]) + "\n").encode()


@app.get("/api/backup", dependencies=[Depends(admin)])
def backup():
    return StreamingResponse(backup_lines(), media_type="application/octet-stream",
                             headers={"Content-Disposition": "attachment; filename=forms.bzf"})


def import_records(source):
    checksum = hashlib.sha256()
    forms_count = replies_count = 0
    current = None
    with database(True) as db:
        used = db.execute("SELECT coalesce(sum(length(content)),0) FROM files").fetchone()[0]
        while line := source.readline(5000000):
            if not line.endswith(b"\n"):
                raise ValueError()
            record = json.loads(line)
            if not isinstance(record, list) or not record:
                raise ValueError()
            if record[0] == "end":
                if record != ["end", checksum.hexdigest()] or source.read(1) or not forms_count:
                    raise ValueError()
                return {"forms": forms_count, "replies": replies_count}
            checksum.update(line)
            if source.tell() == len(line):
                if record != ["Bazaltix Forms", 1]:
                    raise ValueError()
            elif record[0] == "form":
                _, draft, live = record
                current = uuid4().hex
                # Preserve a distinct published revision as a second offline draft.
                for variant in [draft] + ([live] if live and live != draft else []):
                    form = Form.model_validate(variant)
                    form.flow = form.crm = False
                    saved = variant is draft
                    form.title = form.title[:90] + (" (copy)" if saved else " (live)")
                    db.execute("INSERT INTO forms(id,draft) VALUES(?,?)",
                               (current if saved else uuid4().hex, form.model_dump_json()))
                    forms_count += 1
            elif current and record[0] == "reply":
                _, stamp, answers, upload = record
                datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                if not isinstance(answers, list) or len(answers) > 30:
                    raise ValueError()
                for item in answers:
                    if not isinstance(item, list) or len(item) != 3 or not all(
                        isinstance(x, str) and len(x) <= 3000 and not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", x)
                        for x in item):
                        raise ValueError()
                eid = str(uuid4())
                db.execute("""INSERT INTO replies(form,eid,received,answers,state)
                            VALUES(?,?,?,?,'local')""", (current, eid, stamp, json.dumps(answers)))
                if upload:
                    file = Upload.model_validate(upload)
                    content = file.decode()
                    used += len(content)
                    if used > 512*1024**2:
                        raise HTTPException(507, "Лимит вложений исчерпан")
                    db.execute("INSERT INTO files VALUES(?,?,?)", (eid, file.name, content))
                replies_count += 1
            elif current and record[0] == "day":
                _, day, views, count = record
                datetime.strptime(day, "%Y-%m-%d")
                if not (type(views) is type(count) is int and 0 <= count <= views):
                    raise ValueError()
                db.execute("INSERT INTO daily VALUES(?,?,?,?)", (current, day, views, count))
            else:
                raise ValueError()
        raise ValueError()


@app.post("/api/restore", dependencies=[Depends(admin)])
async def restore(request: Request):
    with tempfile.TemporaryFile() as temp:
        async for part in request.stream():
            await run_in_threadpool(temp.write, part)
        temp.seek(0)
        try:
            return await run_in_threadpool(import_records, temp)
        except (ValueError, AttributeError, OverflowError, TypeError, RecursionError, sqlite3.IntegrityError):
            raise HTTPException(422, "Некорректная или неполная копия") from None


def hub_session(account,ttl):
    if account!="admin":
        return None
    for token, expiry in list(sessions.items()):
        if expiry <= time.time():
            sessions.pop(token, None)
    token = secrets.token_urlsafe(32)
    sessions[token] = time.time() + ttl
    return token


def inbox_events(account):
    with database() as db:
        args=()
        rows=db.execute("""SELECT seq,CAST(strftime('%s',received) AS INTEGER),'reply',form||'.'||eid
            FROM replies ORDER BY seq DESC LIMIT 30""",args)
        return [dict(id=i,at=at,kind=kind,obj=str(obj)) for i,at,kind,obj in rows if at]


hub_login.install_feed(app,"forms",lambda:DB,inbox_events)
def search_hub(account,query):
    needle=query.casefold()
    results=[]
    with database() as db:
        names={r["id"]:json.loads(r["draft"])["title"] for r in db.execute("SELECT id,draft FROM forms")}
        for seq,form,eid,answers in db.execute("SELECT seq,form,eid,answers FROM replies ORDER BY seq DESC"):
            if form not in names:
                continue
            if (needle in f"{names[form]} #{seq} {eid}".casefold() or
                    any(needle in str(value).casefold() for _,_,value in json.loads(answers))):
                results.append(dict(kind="reply",obj=form+"."+eid,title=f"№{seq} · {names[form]}"[:120]))
                if len(results)==10:
                    break
    return results


def client_links(account,orders,org):
    marks=",".join("?" for _ in orders)
    with database() as db:
        rows=db.execute(f"""SELECT r.order_id,r.form,r.eid,r.seq,f.draft
            FROM replies r JOIN forms f ON r.form=f.id
            WHERE r.order_id IN ({marks}) AND r.destination=? ORDER BY r.seq DESC LIMIT 21""",(*orders,CRM))
        return [dict(order=oid,kind="reply",obj=form+"."+eid,title=("№"+str(seq)+" · "+json.loads(draft)["title"])[:120])
                for oid,form,eid,seq,draft in rows]


hub_login.install_search(app,"forms",lambda:DB,search_hub,client_links)
hub_login.install(app,"forms","bz.forms",lambda:DB,hub_session)
