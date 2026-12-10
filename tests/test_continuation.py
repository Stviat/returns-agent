"""Conversation regressions through the API and real SQLite, without a model."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from httpx import ASGITransport, AsyncClient
from returns_api import create_app
from return_intent import continuation_intent


class Continuation(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.dict("os.environ", {"RETURNS_DEMO_DATE":"2026-12-07"}))
        self.enterContext(patch("multi_orders.model_name", return_value="student"))
        self.model = self.enterContext(patch("multi_orders.httpx.post", side_effect=AssertionError("unexpected model call")))
        self.db = Path(self.enterContext(TemporaryDirectory())) / "returns.db"
        await self.reopen()

    async def reopen(self):
        self.api = await self.enterAsyncContext(AsyncClient(
            transport=ASGITransport(app=create_app(self.db)), base_url="http://test"))

    async def start(self):
        result = await self.api.post("/orders/tasks")
        self.assertEqual(result.status_code, 201)
        self.url = "/orders/tasks/" + result.json()["task_id"]

    async def say(self, text):
        result = await self.api.post(self.url+"/preview", json={"message":text,"offer_card":True})
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    async def qualify(self):
        await self.start()
        self.assertEqual((await self.say("订单尾号66的"))["ask_field"], "商品")
        reply = await self.say("耳机")
        self.assertEqual((reply["action"], reply["item"]), ("eligible", "L1018"))
        self.assertNotIn("card", reply)

    async def assert_no_application(self):
        rows = (await self.api.get(self.url)).json()["订单明细"]
        self.assertTrue(all(row["申请"] == "无" for row in rows))

    async def test_paraphrases_reuse_verified_item_without_writing(self):
        for text in ("要退", "退吧", "退掉吧", "帮我退", "退一下", "那就退这件", "就退这个",
                     "申请退货", "帮我办理退货", "我决定退", "好的，那就退这件。", "我要退"):
            with self.subTest(text=text):
                await self.qualify()
                result=await self.say(text)
                self.assertEqual(result["card"]["item_id"], "L1018")
                self.assertEqual(result["trace"]["model_calls"],0)
                self.assertEqual(result["trace"]["decision_source"],"backend_rule")
                self.assertFalse(result["trace"]["application_written"])
                await self.assert_no_application()
        self.model.assert_not_called()

    async def test_no_identity_or_multiple_candidates_never_guesses(self):
        for text in ("要退", "退吧", "帮我退一下", "申请退货"):
            with self.subTest(text=text):
                await self.start()
                self.assertNotIn("card", await self.say(text))
                await self.say("订单尾号66的")
                reply = await self.say(text)
                self.assertNotIn("card", reply)
                self.assertEqual(set(reply["candidates"]), {"L1018", "L7642"})

    async def test_repeat_restart_and_single_explicit_submission(self):
        await self.qualify()
        old = (await self.say("要退"))["card"]
        await self.reopen()
        new = (await self.say("退吧"))["card"]
        self.assertEqual(new["item_id"], "L1018")
        await self.assert_no_application()
        self.assertEqual((await self.api.post(self.url+"/accept-card", json=old)).status_code, 409)
        receipt = await self.api.post(self.url+"/accept-card", json=new)
        self.assertEqual(receipt.status_code, 200, receipt.text)
        await self.reopen()
        retry = await self.api.post(self.url+"/accept-card", json=new)
        self.assertEqual(retry.json(), receipt.json())
        self.assertNotIn("card", await self.say("要退"))

    async def test_hold_invalidates_card_and_clears_referent(self):
        for text in ("不退", "不退了", "暂时不退", "先别退这件", "不办了", "等等"):
            with self.subTest(text=text):
                await self.qualify()
                card = (await self.say("要退"))["card"]
                self.assertEqual((await self.say(text))["action"], "hold")
                self.assertEqual((await self.api.post(self.url+"/accept-card", json=card)).status_code, 409)
                self.assertNotIn("card", await self.say("要退"))
                await self.assert_no_application()

    async def test_consult_stays_read_only_and_rechecks_expiry(self):
        await self.qualify()
        self.assertEqual((await self.say("还能退吗？"))["action"], "eligible")
        await self.assert_no_application()
        with patch.dict("os.environ", {"RETURNS_DEMO_DATE":"2026-12-14"}):
            reply = await self.say("要退")
            self.assertEqual(reply["action"], "expired")
            self.assertNotIn("card", reply)

    async def test_new_item_replaces_referent(self):
        await self.qualify()
        self.assertEqual((await self.say("明细号尾号46的"))["item"], "L6446")
        self.assertEqual((await self.say("退吧"))["card"]["item_id"], "L6446")

    async def test_compound_negative_and_questions_not_affirmative(self):
        for text in ("不要退", "不想退", "要退吗", "如果能退就退", "退另外一件", "别退这件，退另一件",
                     "我原本要退", "要退的钱到账了吗", "要退耳机", "不退也行", "退了没有"):
            with self.subTest(text=text):
                self.assertNotEqual(continuation_intent(text), "return")
