"""Private operator settings and outbox for notifications."""
import asyncio
import json
import os
import re
import smtplib
import ssl
import tempfile
import time
from email.message import EmailMessage

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workspace: str = Field(default="Мои формы", min_length=1, max_length=60)
    limit: int = Field(default=30, ge=1, le=60)
    crm: bool = False
    url: str = Field(default="", max_length=500)
    key: str = Field(default="", max_length=200)
    telegram: bool = False
    chat: str = Field(default="", max_length=30)
    bot: str = Field(default="", max_length=200)
    email: bool = False
    host: str = Field(default="", max_length=253)
    port: int = Field(default=465, ge=1, le=65535)
    user: str = Field(default="", max_length=254)
    password: str = Field(default="", max_length=512)
    sender: str = Field(default="", max_length=254)
    recipient: str = Field(default="", max_length=254)


def load(path):
    if not path.exists():
        return None
    return Settings.model_validate_json(path.read_bytes())


def public(config):
    return {**config.model_dump(exclude={"key", "bot", "password"}),
            "hasKey": bool(config.key), "hasBot": bool(config.bot), "hasPassword": bool(config.password)}


def valid_url(value):
    try:
        url = httpx.URL(value)
        return bool(url.host and not url.userinfo and not url.query and not url.fragment
                    and url.path == "/" and "\\" not in value and
                    (url.scheme == "https" or (url.scheme == "http" and
                     url.host in ("localhost", "127.0.0.1", "api", "bazaltix-crm-api"))))
    except httpx.InvalidURL:
        return False


def prepare(new, old):
    new.url = new.url.strip().rstrip("/")
    if not new.workspace.strip() or any(ord(c) < 32 for c in new.workspace):
        raise HTTPException(422, "Укажите название рабочего пространства")
    if new.crm:
        if not new.key and new.url == old.url:
            new.key = old.key
        if not valid_url(new.url) or not re.fullmatch(r"bzk_[0-9a-f]{64}", new.key):
            raise HTTPException(422, "Проверьте адрес CRM и ключ с правом orders:create")
    else:
        new.key = ""
    if new.telegram:
        new.bot = new.bot or old.bot
        if not re.fullmatch(r"[0-9]+:[\w-]{25,100}", new.bot, re.ASCII) or not re.fullmatch(r"-?[0-9]+", new.chat):
            raise HTTPException(422, "Проверьте токен Telegram и числовой ID чата")
    else:
        new.bot = ""
    if new.email:
        if not new.password and (new.host, new.port, new.user) == (old.host, old.port, old.user):
            new.password = old.password
        if not re.fullmatch(r"[a-zA-Z0-9.-]+", new.host) or new.port not in (465, 587):
            raise HTTPException(422, "Проверьте SMTP-сервер и порт 465 или 587")
        if not all(re.fullmatch(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}", x, re.ASCII)
                   for x in (new.sender, new.recipient)) or not new.user or not new.password:
            raise HTTPException(422, "Проверьте адреса, логин и пароль SMTP")
    else:
        new.password = ""
    return new


def store(path, config):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(config.model_dump_json().encode())
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, path)


def mail(cfg, text):
    msg = EmailMessage()
    msg["From"], msg["To"] = cfg.sender, cfg.recipient
    msg["Subject"] = "Bazaltix Forms"
    msg.set_content(text)
    ctx = ssl.create_default_context()
    smtp = (smtplib.SMTP_SSL(cfg.host, 465, timeout=10, context=ctx) if cfg.port == 465
            else smtplib.SMTP(cfg.host, 587, timeout=10))
    with smtp:
        if cfg.port == 587:
            smtp.starttls(context=ctx)
        smtp.login(cfg.user, cfg.password)
        smtp.send_message(msg)


async def send(client, cfg, channel, text):
    if channel == "telegram":
        response = await client.post("https://api.telegram.org/bot" + cfg.bot + "/sendMessage",
                                     json={"chat_id": cfg.chat, "text": text,
                                           "link_preview_options": {"is_disabled": True}})
        if response.status_code != 200 or not response.json().get("ok"):
            raise ValueError("Telegram refused delivery")
    else:
        await asyncio.to_thread(mail, cfg, text)


def recipient(cfg, channel):
    return cfg.chat if channel == "telegram" else cfg.recipient


def enqueue(db, cfg, eid, title):
    for channel in ("telegram", "email"):
        if getattr(cfg, channel):
            db.execute("""INSERT INTO notifications(eid,channel,target,message,due)
                       VALUES(?,?,?,?,?)""", (eid, channel, recipient(cfg, channel),
                       f"{cfg.workspace} · Новый ответ\n{title}\nID {eid}", time.time()))


async def notify(database, client, cfg):
    with database() as db:
        row = db.execute("SELECT * FROM notifications WHERE due<=? ORDER BY due LIMIT 1", (time.time(),)).fetchone()
    if not row:
        return False
    channel = row["channel"]
    due = None
    if not getattr(cfg, channel) or recipient(cfg, channel) != row["target"]:
        state = "cancelled"
    else:
        try:
            await send(client, cfg, channel, row["message"])
            state = "sent"
        except Exception:
            state = "failed"
            if row["attempts"] < 3:
                due = time.time() + 30 * 2 ** row["attempts"]
                state = "retry"
    with database(True) as db:
        db.execute("""UPDATE notifications SET attempts=attempts+1, state=?, due=?
                   WHERE eid=? AND channel=?""", (state, due, row["eid"], channel))
    return True
