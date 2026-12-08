import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from httpx import ASGITransport, AsyncClient

from chat_agent import ModelUnavailable, ToolCall
from returns_api import create_app


class Conversation(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        mode = patch.dict(os.environ, RETURNS_MODEL="")
        mode.start()
        self.addCleanup(mode.stop)
        self.client = AsyncClient(transport=ASGITransport(app=create_app(Path(temp.name)/"task.db")),
                                  base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)
        self.url = "/tasks/" + (await self.client.post("/tasks")).json()["task_id"]

    async def say(self, text, version, previous):
        return await self.client.post(self.url+"/chat", json={"message":text,"version":version,"previous_turn":previous})

    async def test_change_then_click_to_confirm(self):
        await self.say("日期记不清了，想退一副耳机", 0, 0)
        await self.say("我要退送到学校那副", 0, 1)
        old = {"version":1, "item_id":"I1"}
        new = {"version":2, "item_id":"I2"}
        self.assertEqual((await self.client.post(self.url+"/confirmation", json=old)).status_code, 200)
        await self.say("等等，改退送到家的那副", 1, 2)
        state = (await self.client.get(self.url)).json()
        self.assertEqual(state["checked"]["item_id"], "I2")
        self.assertIsNone(state["confirmed"])
        await self.say("帮我确认并提交吧", 2, 3)
        self.assertEqual((await self.client.post(self.url+"/submission", json=new)).status_code,409)
        self.assertEqual((await self.client.post(self.url+"/confirmation", json=new)).status_code,200)
        first = (await self.client.post(self.url+"/submission", json=new)).json()
        self.assertEqual(first["item_id"], "I2")
        self.assertEqual((await self.client.post(self.url+"/submission", json=new)).json(), first)
        self.assertEqual(len((await self.client.get(self.url+"/chat")).json()["turns"]), 4)

    async def test_unsupported_guess_keeps_candidates(self):
        guessed = ToolCall(tool="set_clue",value="周二")
        with patch("chat_agent.propose", return_value=(guessed, "测试替身")):
            turn = await self.say("我记不清日期了",0,0)
        self.assertIn("线索未核实", turn.json()["tool"])
        self.assertEqual((await self.client.get(self.url)).json()["version"], 0)
        self.assertEqual((await self.say("学校",0,0)).status_code, 409)

    async def test_model_failure_does_not_advance(self):
        with patch("chat_agent.propose", side_effect=ModelUnavailable("模型服务不可用")):
            self.assertEqual((await self.say("送到家",0,0)).status_code,503)
        self.assertEqual((await self.client.get(self.url+"/chat")).json()["turns"], [])
        self.assertIsNone((await self.client.get(self.url)).json()["checked"])

    async def test_unresolved_change_invalidates_old_approval(self):
        await self.say("学校", 0, 0)
        old = {"version": 1, "item_id": "I1"}
        await self.client.post(self.url + "/confirmation", json=old)
        with patch("chat_agent.propose", return_value=(ToolCall(tool="clarify", value=""), "测试替身")):
            await self.say("等等，改退另一副", 1, 1)
        state = (await self.client.get(self.url)).json()
        self.assertIsNone(state["confirmed"])
        self.assertIsNone(state["checked"])
        self.assertEqual((await self.client.post(self.url + "/submission", json=old)).status_code, 409)
