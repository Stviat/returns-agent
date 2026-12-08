import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from httpx import ASGITransport, AsyncClient
from returns_api import create_app
from candidate_tool import resolve


class ImportedReturns(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch("multi_orders.model_name", return_value=""))
        directory = self.enterContext(TemporaryDirectory())
        self.api = await self.enterAsyncContext(AsyncClient(
            transport=ASGITransport(app=create_app(Path(directory)/"test.db")),base_url="http://test"))
        self.csv = "订单,明细,商品,颜色,地址,签收\nO300,L300,水壶,蓝色,前台,2026-12-05\nO301,L301,水壶,白,家,2026-12-04"

    async def start(self, imported=True):
        r = await self.api.post("/orders/import",json={"csv_text":self.csv}) if imported else await self.api.post("/orders/tasks")
        self.assertEqual(r.status_code,201,r.text)
        self.url = "/orders/tasks/"+r.json()["task_id"]

    async def say(self, text):
        r = await self.api.post(self.url+"/preview",json={"message":text,"offer_card":True})
        self.assertEqual(r.status_code,200,r.text)
        return r.json()

    async def test_screenshot_words(self):
        await self.start(False)
        first = await self.say("我想退一个耳机")
        self.assertEqual((first["ask_field"],len(first["candidates"])),("颜色",4))
        second = await self.say("黑色的耳机")
        self.assertEqual((second["ask_field"],len(second["candidates"])),("地址",3))
        self.assertEqual((await self.say("学校那件"))["ask_field"],"签收")
        self.assertEqual((await self.say("2026-12-06"))["card"]["item_id"],"L1018")

    async def test_opening_and_product_answer_with_model_configured(self):
        from hard100.scenes import ACTIONS
        await self.start(False)
        with patch("multi_orders.model_name", return_value="student"), patch("multi_orders.httpx.post") as infer:
            first = await self.say("我想进行退货")
            self.assertIn("你想退哪件商品", first["meaning"])
            self.assertNotIn("card", first)
            self.assertEqual((await self.say("耳机"))["ask_field"], "颜色")
            chosen = await self.say("白色的")
            self.assertEqual(chosen["card"]["item_id"], "L3525")
            self.assertNotIn(chosen["meaning"], ACTIONS.values())
            infer.assert_not_called()

    async def test_opening_needs_identity_even_with_one_order_line(self):
        self.csv = self.csv.rsplit("\n",1)[0]
        await self.start()
        self.assertNotIn("card", await self.say("我要申请退货"))
        self.assertNotIn("card", await self.say("我也不知道"))
        self.assertEqual((await self.say("L300"))["card"]["item_id"], "L300")
        self.assertEqual((await self.api.get(self.url)).json()["订单明细"][0]["申请"], "无")

    async def test_uncertain_delivery_then_suffix(self):
        await self.start(False)
        first = await self.say("我想退一副黑色耳机，记不清是寄到学校的还是寄到家里的了。")
        self.assertEqual(first["filters"], {"商品":"耳机","颜色":"黑"})
        self.assertEqual((first["ask_field"],len(first["candidates"])), ("签收",3))
        for mismatch in ("黑色耳机编号结尾是99","白色耳机编号结尾是25","订单号尾号46"):
            self.assertNotIn("card", await self.say(mismatch))
        result = await self.say("黑色耳机编号结尾是46")
        self.assertEqual(result["card"]["item_id"], "L6446")
        self.assertTrue(all(r["申请"]=="无" for r in (await self.api.get(self.url)).json()["订单明细"]))

    async def test_shared_suffix_needs_another_clue(self):
        self.csv = self.csv.replace("L300","L3046").replace("L301","L4046").replace("水壶,白","水壶,蓝")
        await self.start()
        await self.say("我想退一个蓝色水壶，不确定是送到前台还是送到家。")
        multiple = await self.say("编号结尾是46")
        self.assertEqual((multiple["ask_field"],len(multiple["candidates"])), ("签收",2))
        self.assertNotIn("card",multiple)
        self.assertEqual((await self.say("2026-12-04"))["card"]["item_id"], "L4046")

    async def test_first_turn_order_suffix_uses_order_numbers(self):
        self.csv = self.csv.replace("L300","L354").replace("O301","O305")
        await self.start()
        with patch("multi_orders.model_name", return_value="student"), patch("multi_orders.httpx.post") as infer:
            miss = await self.say("订单尾号是54的")
            self.assertIn("没有找到订单号尾号为 54", miss["meaning"])
            self.assertNotIn("card", miss)
            hit = await self.say("订单编号的后两位是05的")
            self.assertEqual((hit["action"],hit["item"]), ("eligible","L301"))
            self.assertNotIn("card", hit)
            self.assertEqual((await self.say("明细尾号是54的"))["item"], "L354")
            infer.assert_not_called()

    async def test_first_turn_shared_order_suffix_then_two_items(self):
        self.csv = (self.csv.replace("O300","O154").replace("O301","O254")
                    + "\nO154,L654,饭盒,蓝,前台,2026-12-05")
        await self.start()
        first = await self.say("我想退订单尾号是54的")
        self.assertEqual(first["ask_field"], "订单")
        self.assertEqual(set(first["candidates"]), {"L300","L301","L654"})
        second = await self.say("O154")
        self.assertEqual((second["ask_field"],set(second["candidates"])), ("商品",{"L300","L654"}))
        self.assertEqual((await self.say("饭盒"))["card"]["item_id"], "L654")
        self.assertTrue(all(r["申请"]=="无" for r in (await self.api.get(self.url)).json()["订单明细"]))

    async def test_correct_order_to_product_suffix(self):
        await self.start(False)
        with patch("multi_orders.model_name", return_value="student"), patch("multi_orders.httpx.post") as infer:
            self.assertNotIn("card", await self.say("订单尾号是54的"))
            for msg in ("说错了，是商品尾号54的","商品尾号是54的"):
                reply = await self.say(msg)
                self.assertEqual((reply["item"],reply["action"]), ("L2354","eligible"))
                self.assertIn("送到家的黑色充电器", reply["meaning"])
                self.assertIn("O2431", reply["meaning"])
                self.assertNotIn("card", reply)
            infer.assert_not_called()

    async def test_return_after_eligibility_reply(self):
        await self.start(False)
        with patch("multi_orders.model_name",return_value="student"), patch("multi_orders.httpx.post") as infer:
            self.assertEqual((await self.say("订单尾号66的"))["ask_field"], "商品")
            info = await self.say("耳机")
            self.assertEqual((info["action"], info["item"]), ("eligible","L1018"))
            card = (await self.say("我要退"))["card"]
            self.assertEqual(card["item_id"], "L1018")
            self.assertTrue(all(r["申请"]=="无" for r in (await self.api.get(self.url)).json()["订单明细"]))
            receipt = await self.api.post(self.url+"/accept-card",json=card)
            self.assertEqual(receipt.json()["item_id"], "L1018")
            infer.assert_not_called()

    async def test_return_after_switch_or_ambiguous_lookup(self):
        await self.start(False)
        self.assertNotIn("card", await self.say("我要退"))
        await self.say("明细号尾号是18的")
        await self.say("明细号尾号是46的")
        self.assertEqual((await self.say("就退这件"))["card"]["item_id"], "L6446")
        await self.say("明细号尾号是18的")
        await self.say("订单尾号66的")
        again = await self.say("我要退")
        self.assertNotIn("card",again)
        self.assertEqual(set(again["candidates"]), {"L1018","L7642"})

    async def test_correction_replaces_only_last_suffix(self):
        self.csv += "\nO300,L401,饭盒,白,家,2026-12-03\nO301,L501,饭盒,白,家,2026-12-04"
        await self.start()
        first = await self.say("订单尾号00的")
        self.assertEqual(first["ask_field"], "商品")
        revised = await self.say("说错了，是商品尾号01的")
        self.assertEqual(set(revised["candidates"]), {"L301","L401","L501"})
        self.assertNotIn("card", revised)

    async def test_single_card_change_and_duplicate_click(self):
        await self.start()
        old = (await self.say("我想退一个蓝色的水壶"))["card"]
        new = (await self.say("等等，我改退白色水壶"))["card"]
        accept = self.url+"/accept-card"
        self.assertEqual((await self.api.post(accept,json=old)).status_code,409)
        self.assertEqual((await self.api.post(accept,json={**new,"item_id":"L300"})).status_code,409)
        results = await asyncio.gather(*(self.api.post(accept,json=new) for _ in range(2)))
        self.assertEqual([r.status_code for r in results],[200,200])
        self.assertEqual(results[0].json(),results[1].json())
        self.assertEqual(results[0].json()["item_id"],"L301")
        rows = (await self.api.get(self.url)).json()["订单明细"]
        self.assertEqual([r["申请"] for r in rows],["无","有效"])

    async def test_approximate_date_prompts_for_record(self):
        await self.start(False)
        reply = await self.say("前两天送到学校的那副耳机，我想退")
        self.assertEqual(reply["ask_field"], "签收")
        self.assertNotIn("card",reply)
        self.assertEqual((await self.say("2026-12-06"))["card"]["item_id"], "L1018")

    async def test_model_misreads_explicit_change_as_consult(self):
        await self.start()
        state = (await self.api.get(self.url)).json()
        raw = '{"查资格":{"商品":"水壶","颜色":"白"}}'
        self.assertEqual(resolve(raw,state,"等等，我改退白色水壶")["action"], "select")
        self.assertEqual(resolve(raw,state,"白色水壶能退吗")["action"], "eligible")

    async def test_read_only_consult_and_atomic_import(self):
        await self.start()
        self.assertNotIn("card",await self.say("白色水壶能退吗"))
        r = await self.api.post("/orders/import",json={"csv_text":self.csv.replace("L301","L300")})
        self.assertEqual(r.status_code,422)
        r = await self.api.post("/orders/import",json={"csv_text":self.csv.replace("水壶","收音机")})
        self.assertEqual(r.status_code,409)
        self.assertEqual(len((await self.api.get(self.url)).json()["订单明细"]),2)
