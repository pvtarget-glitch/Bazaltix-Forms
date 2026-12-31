"""Optional server-side conversion delivery. No contact fields or CRM IDs leave Forms."""
import asyncio
import hashlib
import logging
import os
import re
import secrets
import time

import httpx

URL = os.getenv("ANALYTICS_URL","").rstrip("/")
KEY = os.getenv("ANALYTICS_KEY","")


def enabled():
    try:
        u=httpx.URL(URL)
        return bool(re.fullmatch("[a-f0-9]{64}",KEY) and u.host and u.path=="/"
                    and not (u.userinfo or u.query or u.fragment) and
                    (u.scheme=="https" or (u.scheme=="http" and
                     u.host in ("analytics","127.0.0.1","localhost"))))
    except httpx.InvalidURL:
        return False


def destination():
    return hashlib.sha256((URL+"|"+KEY).encode()).hexdigest()


def enqueue(db,eid,ticket):
    if enabled() and re.fullmatch(r"[a-f0-9]{48}",ticket):
        db.execute("INSERT INTO conversions VALUES(?,?,?,?,0,?,?)",
                   (eid,ticket,secrets.token_hex(16),destination(),time.time(),time.time()+90*86400))


async def deliver(client,database,cfg):
    if not enabled():
        return False
    now=time.time()
    with database() as db:
        row=db.execute("""SELECT c.*,r.destination crm,r.order_id,r.state
               FROM conversions c JOIN replies r ON r.eid=c.eid
               WHERE c.target=? AND c.due<=? ORDER BY c.due LIMIT 1""",(destination(),now)).fetchone()
    if not row:
        return False
    step=row["step"]
    delay=300
    finished=row["expires"]<=now
    try:
        if not finished:
            target=step
            if step==0:
                target=1
            elif row["state"]=="local":
                finished=True
            elif row["order_id"] and row["crm"]==cfg.url and cfg.crm:
                if step==1:
                    target=2
                else:
                    res=await client.get(cfg.url+"/api/v1/orders/"+row["order_id"],
                                         headers={"Authorization":"Bearer "+cfg.key})
                    stage=res.raise_for_status().json()["stage"]
                    if stage=="done":
                        target=3
                    elif stage=="cancelled":
                        finished=True
            if target>step:
                res=await client.post(URL+"/api/v1/outcomes",
                    headers={"Authorization":"Bearer "+KEY},
                    json=dict(ticket=row["ticket"],ref=row["ref"],step=target))
                if res.status_code==410:
                    finished=True
                elif res.raise_for_status().json().get("ok") is True:
                    step=target
                    delay=3
                    finished=step==3 or row["state"]=="local"
    except (httpx.HTTPError,ValueError,TypeError,KeyError,AttributeError):
        logging.warning("Conversion delayed. Check Analytics and CRM permissions.")
        delay=60 if not step else 300
    with database(True) as db:
        if finished:
            db.execute("DELETE FROM conversions WHERE eid=?",(row["eid"],))
        else:
            db.execute("UPDATE conversions SET step=?,due=? WHERE eid=?",(step,now+delay,row["eid"]))
    return True


async def run(database,config):
    async with httpx.AsyncClient(timeout=6,trust_env=False) as client:
        while True:
            try:
                if await deliver(client,database,config()):
                    await asyncio.sleep(.2)
                    continue
            except Exception:
                logging.error("Conversion worker paused. Check local storage.")
            await asyncio.sleep(3)
