import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from httpx import ASGITransport, AsyncClient

from demo import ITEMS
from return_store import ReturnStore
from returns_api import create_app


class ApiFlow(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "returns.sqlite3"
        self.client = AsyncClient(transport=ASGITransport(app=create_app(self.path)),
                                  base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)
        created = await self.client.post("/tasks")
        self.assertEqual(created.status_code, 201)
        self.url = "/tasks/" + created.json()["task_id"]

    async def test_change_confirm_and_retry(self):
        old = {"version": 1, "item_id": "I1"}
        new = {"version": 2, "item_id": "I2"}
        async def post(action, data):
            return await self.client.post(self.url + "/" + action, json=data)

        for version, place, choice in [(0, "学校", old), (1, "家", new)]:
            changed = await self.client.put(self.url + "/clue",
                                            json={"version": version, "field": "place", "value": place})
            self.assertEqual(changed.json()["version"], version + 1)
            self.assertIsNone(changed.json()["confirmed"])
            self.assertEqual((await post("submission", old)).status_code, 409)
            self.assertEqual((await self.client.post(self.url + "/eligibility")).json()["item_id"],
                             choice["item_id"])
            self.assertEqual((await post("confirmation", choice)).status_code, 200)
        self.assertEqual((await post("submission", old)).status_code, 409)
        first = await post("submission", new)
        self.assertEqual(first.status_code, 200)
        self.assertEqual((await post("submission", new)).json(), first.json())
        self.assertEqual((await self.client.get(self.url)).json()["application"], first.json())
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT item_id,number FROM applications").fetchall(),
                             [("I2", first.json()["number"])])

    async def test_validate_input_and_version(self):
        clue = {"version": 0, "field": "place", "value": "学校"}
        self.assertEqual((await self.client.put(self.url + "/clue", json={**clue, "user_id": "zhou"})).status_code, 422)
        self.assertEqual((await self.client.put(self.url + "/clue", json=clue)).status_code, 200)
        self.assertEqual((await self.client.put(self.url + "/clue", json={**clue, "value": "家"})).status_code, 409)
        self.assertEqual((await self.client.get(self.url)).json()["candidates"][0]["item_id"], "I1")

    async def test_deadline_and_cancellation(self):
        state = (await self.client.get(self.url)).json()
        self.assertEqual(state["candidates"][0]["deadline"], "2026-12-08")
        await self.client.put(self.url + "/clue", json={"version": 0, "field": "place", "value": "学校"})
        await self.client.post(self.url + "/eligibility")
        choice = {"version": 1, "item_id": "I1"}
        await self.client.post(self.url + "/confirmation", json=choice)
        number = (await self.client.post(self.url + "/submission", json=choice)).json()["number"]
        self.assertEqual((await self.client.post(self.url + "/cancellation", json={"version": 1})).status_code, 409)
        result = await self.client.post(self.url + "/cancellation", json={"version": 1, "application_number": number})
        self.assertEqual(result.status_code, 200)
        self.assertEqual((await self.client.post(self.url + "/submission", json=choice)).status_code, 409)
        state = (await self.client.get(self.url)).json()
        self.assertTrue(state["cancelled"])
        self.assertIsNone(state["confirmed"])
        self.assertEqual(state["application"]["number"], number)

    async def test_task_visibility(self):
        other = ReturnStore(self.path, user_id="zhou").create(ITEMS)
        for task_id in (other, "unknown"):
            response = await self.client.get("/tasks/" + task_id)
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json()["detail"], "任务不存在")
