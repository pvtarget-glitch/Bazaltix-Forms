import asyncio
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from openpyxl import load_workbook

import main


class Forms(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        config = patch.multiple(main, PASSWORD="test-forms-admin-123", DB=Path(tmp.name)/"test.db",
                                KEY="", CRM="", sessions={})
        config.start()
        self.addCleanup(config.stop)
        main.limits.clear()
        main.initialize()
        self.client = TestClient(main.app)
        self.addCleanup(self.client.close)
        token = self.client.post("/api/login", json={"password": main.PASSWORD}).json()["token"]
        self.admin = {"Authorization": "Bearer " + token}
        self.body = dict(title="Workshop", description="", fields=[
            dict(id="n", kind="name", label="Name", required=True),
            dict(id="p", kind="phone", label="Phone", required=True),
            dict(id="s", kind="select", label="Device", required=True, options=["PC", "TV"]),
            dict(id="m", kind="text", label="Model", required=True, parent="s", equals="PC")])
        self.answers = {"n": "Anna", "p": "+7 (900) 000-00-01", "s": "TV"}

    def publish(self):
        result = self.client.post("/api/forms?action=publish", headers=self.admin, json=self.body)
        self.assertEqual(result.status_code, 200, result.text)
        self.id = result.json()["id"]
        self.url = "/api/public/" + self.id
        self.inbox = "/api/forms/" + self.id + "/replies"
        self.version = self.client.get(self.url).json()["version"]

    def submit(self):
        return self.client.post(self.url, json=dict(version=self.version, answers=self.answers))

    def test_cms_catalog(self):
        self.publish()
        url = "/api/cms-catalog"
        self.assertIn(self.client.get(url).status_code,(401,403))
        self.submit().raise_for_status()
        self.body["title"] = "Private draft"
        self.client.post(f"/api/forms?action=draft&id={self.id}&rev=1",headers=self.admin,json=self.body).raise_for_status()
        self.assertEqual(self.client.get(url,headers=self.admin).json(),[dict(id=self.id,title="Workshop")])
        self.client.post(f"/api/forms?action=close&id={self.id}&rev=2",headers=self.admin,json=self.body).raise_for_status()
        self.assertEqual(self.client.get(url,headers=self.admin).json(),[])

    def test_auth(self):
        self.publish()
        self.assertEqual(self.client.get(self.inbox).status_code, 401)
        self.assertEqual(self.client.post("/api/forms?action=draft", json=self.body).status_code, 401)
        self.client.post("/api/logout", json={}, headers=self.admin)
        self.assertEqual(self.client.get("/api/forms", headers=self.admin).status_code, 401)

    def test_draft_close_and_stale_write(self):
        self.publish()
        self.body["title"] = "New"
        def save(action, rev):
            return self.client.post(f"/api/forms?action={action}&id={self.id}&rev={rev}",
                                    headers=self.admin, json=self.body).status_code
        self.assertEqual(save("draft", 1), 200)
        self.assertEqual(self.client.get(self.url).json()["form"]["title"], "Workshop")
        self.assertEqual(save("publish", 1), 409)
        self.assertEqual(save("publish", 2), 200)
        self.assertEqual(self.submit().status_code, 409)
        self.assertEqual(save("close", 3), 200)
        self.assertEqual(self.submit().status_code, 404)

    def test_conditions(self):
        self.publish()
        self.answers["m"] = "hidden"
        self.assertEqual(self.submit().status_code, 422)
        self.answers.update(s="PC", m="")
        self.assertEqual(self.submit().status_code, 422)
        self.answers.update(m="Example")
        self.assertEqual(self.submit().status_code, 200)
        self.answers.update(p="bad")
        self.assertEqual(self.submit().status_code, 422)

    def test_export(self):
        self.publish()
        self.answers.update(n="=1+1")
        self.assertEqual(self.submit().status_code, 200)
        csv = self.client.get(self.inbox+"?export=csv", headers=self.admin)
        self.assertIn("'=1+1", csv.text)
        file = self.client.get(self.inbox+"?export=xlsx", headers=self.admin)
        self.assertEqual(load_workbook(io.BytesIO(file.content)).active["D2"].value, "'=1+1")
        self.assertEqual(self.client.get(self.inbox+"?q=zzz", headers=self.admin).json()["items"], [])

    def test_delivery(self):
        main.CRM, main.KEY = "https://crm.example", "example"
        self.body["crm"] = True
        self.publish()
        main.CRM = ""
        self.assertEqual(self.submit().status_code, 200)
        sent = []
        order = str(uuid4())

        def handle(req):
            sent.append(req.content)
            if len(sent) == 1:
                return httpx.Response(503)
            return httpx.Response(200, json={"orderId": order})

        async def run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
                main.CRM = "https://different.example"
                self.assertFalse(await main.deliver(client))
                main.CRM = "https://crm.example"
                self.assertTrue(await main.deliver(client))
                self.assertFalse(await main.deliver(client))
                with main.database(True) as db:
                    db.execute("UPDATE replies SET due=0")
                self.assertTrue(await main.deliver(client))
                self.assertFalse(await main.deliver(client))
        asyncio.run(run())
        self.assertEqual(sent[0], sent[1])
        self.assertNotIn(b"TV", sent[0])
        self.assertEqual(self.client.get(self.inbox, headers=self.admin).json()["items"][0]["order"], order)

    def test_receipt_replay_and_bounds(self):
        self.publish()
        self.assertEqual(self.submit().status_code, 200)
        self.assertEqual(self.submit().status_code, 200)
        self.answers["n"] = "Somebody else"
        self.assertEqual(self.submit().status_code, 409)
        self.assertEqual(len(self.client.get(self.inbox, headers=self.admin).json()["items"]), 1)
        self.version = self.version + "broken"
        self.assertEqual(self.submit().status_code, 409)
        self.version = self.client.get(self.url).json()["version"]
        with patch("main.time.time", return_value=9999999999):
            self.assertEqual(self.submit().status_code, 409)

    def test_limits_and_honeypot(self):
        self.publish()
        self.client.post("/api/settings", headers=self.admin, json={"limit": 1}).raise_for_status()
        self.assertEqual(self.client.post(self.url, json=dict(version=self.version, answers=self.answers,
                                                              website="spam")).status_code, 400)
        self.assertEqual(self.submit().status_code, 429)

    def test_attachment(self):
        import base64
        self.body["fields"].append(dict(id="a", kind="file", label="File", required=True))
        self.publish()
        def attach(name, data):
            return self.client.post(self.url, json={
                "version": self.version, "answers": self.answers,
                "upload": {"name": name, "content": base64.b64encode(data).decode()}})
        self.assertEqual(self.submit().status_code, 422)
        self.assertEqual(attach("photo.png", b"%PDF-1.6").status_code, 422)
        self.assertEqual(attach("../a.pdf", b"%PDF-1.6").status_code, 422)
        self.assertEqual(attach("a.pdf", b"%PDF-" + b"0"*2097152).status_code, 413)
        self.assertEqual(attach("файл.pdf", b"%PDF-1.6").status_code, 200)
        row = self.client.get(self.inbox, headers=self.admin).json()["items"][0]
        self.assertEqual(row["file"], "файл.pdf")
        url = "/api/files/" + row["id"]
        self.assertEqual(self.client.get(url).status_code, 401)
        self.assertEqual(self.client.get(url, headers=self.admin).content, b"%PDF-1.6")

    def test_secrets_and_legacy_settings(self):
        key = "bzk_" + "a"*64
        main.CRM, main.KEY = "https://crm.example", key
        path = "/api/settings"
        self.assertEqual(self.client.get(path).status_code, 401)
        self.assertEqual(self.client.post(path, json={}).status_code, 401)
        cfg = self.client.get(path, headers=self.admin)
        self.assertTrue(cfg.json()["hasKey"])
        self.assertNotIn(key, cfg.text)
        def save(url):
            return self.client.post(path, headers=self.admin, json={"crm":True,"url":url})
        self.assertEqual(save(main.CRM).status_code, 200)
        self.assertEqual(main.settings_file().stat().st_mode & 0o777, 0o600)
        self.assertNotIn(key, save("https://other.example").text)
        self.assertEqual(save("https://other.example").status_code, 422)
        self.client.post(path, headers=self.admin, json={}).raise_for_status()
        self.assertFalse(main.connected())

    def test_channels(self):
        token = "1234:" + "A"*32
        cfg = dict(telegram=True, chat="-123", bot=token, email=True, host="smtp.example.org",
                   sender="sender@example.org", recipient="recipient@example.org",
                   user="sender", password="testing-secret")
        res = self.client.post("/api/settings", headers=self.admin, json=cfg)
        self.assertEqual(res.status_code, 200)
        self.assertNotIn(token, res.text)
        self.assertNotIn(cfg["password"], res.text)
        self.publish()
        self.submit().raise_for_status()
        calls = []
        def telegram(req):
            calls.append(req.content)
            return httpx.Response(503) if len(calls) == 1 else httpx.Response(200, json={"ok":True})
        async def run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(telegram)) as client:
                for _ in range(2):
                    self.assertTrue(await main.channels.notify(main.database,client,main.config()))
                with main.database(True) as db:
                    db.execute("UPDATE notifications SET due=0 WHERE state='retry'")
                self.assertTrue(await main.channels.notify(main.database,client,main.config()))
        with patch("channels.smtplib.SMTP_SSL") as smtp:
            asyncio.run(run())
            sent = smtp.return_value.send_message.call_args.args[0]
            self.assertNotIn("Anna", sent.get_content())
            self.assertEqual(str(sent["To"]),cfg["recipient"])
        self.assertEqual(calls[0], calls[1])
        self.assertNotIn(b"Anna",calls[0])
        alerts = self.client.get(self.inbox,headers=self.admin).json()["items"][0]["alerts"]
        self.assertEqual(alerts,{"telegram":"sent","email":"sent"})

    def test_upgrade(self):
        with main.database(True) as db:
            for table in ("notifications","receipts","files"):
                db.execute("DROP TABLE " + table)
            import json
            raw = json.dumps(self.body)
            db.execute("INSERT INTO forms(id,draft,live) VALUES('previous',?,?)", (raw,raw))
            db.execute("""INSERT INTO replies(form,eid,received,answers,state)
                          VALUES ('previous','legacy','2026-01-01','[]','local')""")
        main.initialize()
        main.initialize()
        state = self.client.get("/api/forms",headers=self.admin).json()
        self.assertFalse(state["setup"])
        self.assertEqual(state["forms"][0]["count"],1)
        self.assertEqual(self.client.get("/api/public/previous").status_code,200)

    def test_stats_and_archive(self):
        self.body["fields"][1]["new_page"] = True
        self.body["design"] = {"color": "#5500aa"}
        self.publish()
        self.assertEqual(self.submit().status_code, 200)
        self.assertEqual(self.submit().status_code, 200)
        live = self.client.get(self.url).json()["form"]
        self.assertTrue(live["fields"][1]["new_page"])
        self.assertEqual(live["design"]["color"], "#5500aa")
        path = "/api/forms/" + self.id
        self.assertEqual(self.client.get(path+"/stats").status_code, 401)
        days = self.client.get(path+"/stats", headers=self.admin).json()
        self.assertEqual((days[0]["views"], days[0]["submissions"]), (2, 1))

        def manage(action, rev):
            return self.client.post(f"{path}/manage?action={action}&rev={rev}", headers=self.admin)
        self.assertNotEqual(manage("duplicate", 1).json()["id"], self.id)
        self.assertEqual(manage("archive", 1).status_code, 200)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(manage("unarchive", 1).status_code, 409)
        self.assertEqual(manage("unarchive", 2).status_code, 200)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(len(self.client.get(self.inbox, headers=self.admin).json()["items"]), 1)

    def test_backup_atomic_and_private(self):
        self.body["crm"] = True
        main.KEY, main.CRM = "private-key", "https://crm.example"
        self.publish()
        self.submit().raise_for_status()
        for path in ("/api/storage", "/api/backup"):
            self.assertEqual(self.client.get(path).status_code, 401)
        data = self.client.get("/api/backup", headers=self.admin).content
        self.assertNotIn(main.KEY.encode(), data)
        self.assertNotIn(main.CRM.encode(), data)
        self.assertEqual(self.client.post("/api/restore", content=data).status_code, 401)
        def restore(content):
            return self.client.post("/api/restore", headers=self.admin, content=content)
        for broken in (data[:-20], data.replace(b"Anna", b"Emma"), b"not a backup"):
            self.assertEqual(restore(broken).status_code, 422)
        self.assertEqual(len(self.client.get("/api/forms", headers=self.admin).json()["forms"]), 1)
        self.assertEqual(restore(data).json(), {"forms": 1, "replies": 1})
        copy, original = self.client.get("/api/forms", headers=self.admin).json()["forms"]
        self.assertFalse(copy["published"] or copy["draft"]["crm"])
        self.assertTrue(original["published"])
        with main.database() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM replies WHERE due IS NOT NULL").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM daily").fetchone()[0], 2)

    def test_storage_and_backup_files(self):
        self.body["fields"].append(dict(id="a", kind="file", label="File", required=True))
        self.publish()
        self.client.post(self.url, json=dict(version=self.version, answers=self.answers,
            upload={"name":"example.pdf","content":"JVBERi0xLjY="})).raise_for_status()
        def storage():
            return self.client.get("/api/storage", headers=self.admin).json()
        first = storage()
        self.assertEqual(first["used"], 8)
        path = "/api/files/"+first["items"][0]["eid"]
        data = self.client.get("/api/backup", headers=self.admin).content
        self.assertEqual(self.client.delete(path).status_code, 401)
        self.assertEqual(self.client.delete(path, headers=self.admin).status_code, 200)
        self.assertEqual(storage()["used"], 0)
        self.assertEqual(len(self.client.get(self.inbox, headers=self.admin).json()["items"]), 1)
        self.client.post("/api/restore", content=data, headers=self.admin).raise_for_status()
        second = storage()
        self.assertEqual(second["used"], 8)
        restored = "/api/files/"+second["items"][0]["eid"]
        self.assertNotEqual(path, restored)
        self.assertEqual(self.client.get(restored, headers=self.admin).content, b"%PDF-1.6")

    def test_invalid_design(self):
        for design in ({"color":"url(./bad)"}, {"cover":"https://example.org"},
                       {"logo":"data:image/svg+xml;base64,YQ=="}):
            result = self.client.post("/api/forms?action=publish", headers=self.admin,
                                      json={**self.body, "design":design})
            self.assertEqual(result.status_code, 422)

    def test_visit_is_optional(self):
        self.publish()
        self.client.post(self.url,json=dict(version=self.version,answers=self.answers,visit="a"*48)).raise_for_status()
        with main.database() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM conversions").fetchone()[0],0)

    def test_outcome_retry_without_answers(self):
        import json
        with patch.multiple(main.outcomes,URL="https://analytics.example.org",KEY="a"*64):
            self.publish()
            for _ in range(2):
                self.client.post(self.url,json=dict(version=self.version,answers=self.answers,visit="b"*48)).raise_for_status()
            sent=[]
            async def transport(request):
                sent.append(json.loads(request.content))
                return httpx.Response(503 if len(sent)==1 else 200,json={"ok":True})
            async def run():
                async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
                    for _ in range(2):
                        with main.database(True) as db:
                            db.execute("UPDATE conversions SET due=0")
                        await main.outcomes.deliver(client,main.database,main.config())
            asyncio.run(run())
            self.assertEqual(len(sent),2)
            self.assertEqual(sent[0],sent[1])
            self.assertEqual(set(sent[0]),{"ticket","ref","step"})
            self.assertNotIn("Anna",str(sent))
            with main.database() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM conversions").fetchone()[0],0)

    def test_flow_consent_and_cursor(self):
        path="/api/v1/flow/forms"
        self.publish()
        self.submit().raise_for_status()
        with patch.dict("os.environ",FORMS_FLOW_KEY="a"*64):
            headers={"X-Flow-Key":"a"*64}
            self.assertEqual(self.client.get(path,headers=self.admin).status_code,403)
            self.assertFalse(self.client.get(path,headers=headers).json()["forms"])
            self.body["flow"]=True
            self.body["fields"].append(dict(id="upload",label="Private",kind="file",required=False))
            self.client.post(f"/api/forms?action=publish&id={self.id}&rev=1",headers=self.admin,json=self.body).raise_for_status()
            self.version=self.client.get(self.url).json()["version"]
            self.submit().raise_for_status()
            catalog=self.client.get(path,headers=headers).json()["forms"]
            self.assertNotIn("upload",str(catalog))
            result=self.client.get(path,params={"form":self.id,"after":0},headers=headers).json()
            row,=result["events"]
            self.assertEqual(row["data"]["field.p"],"+79000000001")
            self.assertNotIn("field.upload",row["data"])
            self.assertEqual(self.client.get(path,params={"form":self.id,"after":result["cursor"]},headers=headers).json()["events"],[])
