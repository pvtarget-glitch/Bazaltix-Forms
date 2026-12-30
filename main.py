import asyncio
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
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from openpyxl import Workbook
from pydantic import BaseModel, ConfigDict, Field, model_validator

VERSION = "0.1.0"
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
        CREATE TABLE IF NOT EXISTS forms (
          id TEXT PRIMARY KEY, draft TEXT NOT NULL, live TEXT, endpoint TEXT, rev INTEGER DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS replies (
          seq INTEGER PRIMARY KEY, form TEXT NOT NULL, eid TEXT UNIQUE NOT NULL,
          received TEXT NOT NULL, answers TEXT NOT NULL, event TEXT, destination TEXT,
          state TEXT NOT NULL, attempts INTEGER DEFAULT 0, due REAL, order_id TEXT
        );
        CREATE INDEX IF NOT EXISTS by_form ON replies(form,seq);
        CREATE INDEX IF NOT EXISTS by_due ON replies(due) WHERE due IS NOT NULL;
        """)


def connected():
    if not CRM or not KEY:
        return False
    try:
        url = httpx.URL(CRM)
        return bool(url.host and not url.userinfo and not url.query and not url.fragment and
                    (url.scheme == "https" or (url.scheme == "http" and
                     url.host in ("localhost", "127.0.0.1", "api", "bazaltix-crm-api"))))
    except httpx.InvalidURL:
        return False


async def deliver(client):
    if not connected():
        return False
    with database() as db:
        row = db.execute("SELECT * FROM replies WHERE due<=? AND destination=? ORDER BY due LIMIT 1",
                         (time.time(), CRM)).fetchone()
    if not row:
        return False
    order, due, status = None, None, 0
    attempt = row["attempts"] + 1
    try:
        res = await client.post(CRM + "/api/v1/events", content=row["event"].encode(),
                                headers={"Authorization": "Bearer " + KEY, "Content-Type": "application/json"})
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
    return True


async def worker():
    async with httpx.AsyncClient(timeout=8, trust_env=False) as client:
        while True:
            try:
                if await deliver(client):
                    continue
            except Exception:
                logging.error("Delivery deferred. Check CRM and SQLite availability.")
            await asyncio.sleep(3)


@asynccontextmanager
async def lifespan(app):
    initialize()
    task = asyncio.create_task(worker())
    yield
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")


@app.middleware("http")
async def protect(req: Request, call_next):
    if req.method in {"POST", "PUT"}:
        size = req.headers.get("content-length", "")
        if len(size)>9 or not size.isdecimal() or int(size) > 131072 or "transfer-encoding" in req.headers:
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
            if len(bucket) >= (10 if key[1] else 60):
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
    kind: Literal["text", "name", "phone", "email", "long", "select", "check"]
    required: bool
    options: list[Label] = Field(default_factory=list, max_length=30)
    parent: str = ""
    equals: str = ""


class Form(Model):
    title: Label
    description: str = Field(max_length=400)
    fields: list[Item] = Field(min_length=1, max_length=30)
    crm: bool = False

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
    for token, expiry in list(sessions.items()):
        if expiry <= time.time():
            sessions.pop(token, None)
    token = secrets.token_urlsafe(32)
    sessions[token] = time.time() + 43200
    return {"token": token}


def admin(authorization: str = Header("")):
    token = authorization.removeprefix("Bearer ")
    if not authorization.startswith("Bearer ") or sessions.get(token, 0) <= time.time():
        raise HTTPException(401)
    return token


@app.post("/api/logout")
def logout(token=Depends(admin)):
    sessions.pop(token, None)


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
            "api": ["forms.submit.v1"], "publishes": ["crm.order.create.v1"], "accepts": []}


@app.get("/api/forms", dependencies=[Depends(admin)])
def forms():
    with database() as db:
        rows = db.execute("""SELECT *, (SELECT count(*) FROM replies WHERE form=forms.id) AS n
                             FROM forms ORDER BY rowid DESC""")
        return {"version": VERSION, "connected": connected(), "forms": [
            {"id": r["id"], "draft": json.loads(r["draft"]), "rev": r["rev"], "count": r["n"],
             "published": bool(r["live"]), "changed": bool(r["live"] and r["live"] != r["draft"])}
            for r in rows]}


@app.post("/api/forms", dependencies=[Depends(admin)])
def save(body: Form, action: Literal["draft", "publish", "close"], id: str = "", rev: int = 0):
    raw = body.model_dump_json()
    with database(True) as db:
        old = db.execute("SELECT * FROM forms WHERE id=?", (id,)).fetchone()
        if id and (not old or old["rev"] != rev):
            raise HTTPException(409)
        live = raw if action == "publish" else (old["live"] if old and action == "draft" else None)
        if action == "publish" and body.crm and not connected():
            raise HTTPException(400)
        endpoint = old["endpoint"] if old and action == "draft" else (CRM if live and body.crm else None)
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
        return {"form": form, "version": version}


class Submission(Model):
    answers: dict[str, str]
    version: str
    website: str = ""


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
        if version != body.version:
            raise HTTPException(409)
        data, answers = validate(form, body.answers)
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
    return {"accepted": True}


@app.get("/api/forms/{id}/replies", dependencies=[Depends(admin)])
def replies(id: str, q: str = Query("", max_length=100), export: Literal["csv", "xlsx", ""] = "",
            offset: int = Query(0, ge=0)):
    rows = []
    with database() as db:
        for r in db.execute("SELECT * FROM replies WHERE form=? ORDER BY seq DESC", (id,)):
            answers = json.loads(r["answers"])
            if q.casefold() not in " ".join(v for _, _, v in answers).casefold():
                continue
            rows.append(dict(id=r["eid"], received=r["received"], answers=answers, state=r["state"],
                             attempts=r["attempts"], due=r["due"], order=r["order_id"],
                             blocked=bool(r["event"] and not r["order_id"] and
                                          (not connected() or r["destination"] != CRM))))
            if not export and len(rows) > offset + 50:
                break
    if not export:
        return {"items": rows[offset:offset+50], "more": len(rows) > offset + 50}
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
                                               (time.time(), str(eid), CRM)).rowcount:
            raise HTTPException(409)
    return {"queued": True}
