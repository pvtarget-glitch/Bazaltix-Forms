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
