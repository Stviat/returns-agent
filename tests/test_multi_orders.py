import unittest
import asyncio
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from httpx import ASGITransport, AsyncClient, ReadTimeout
from returns_api import create_app


class MultiOrderFlow(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        app = create_app(Path(directory.name) / "test.sqlite3")
        self.client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    async def test_change_blocks_old_receipt_while_model_is_still_running(self):
        tid=(await self.client.post("/orders/tasks")).json()["task_id"]
        path="/tasks/"+tid
        rows=(await self.client.get("/orders"+path)).json()["订单明细"]
        item=max((r for r in rows if r["商品"]=="耳机" and not r["商品限制"]),key=lambda r:r["签收"])["明细"]
        selected=await self.client.put(path+"/clue",json={"version":0,"field":"item_id","value":item})
        choice={"version":selected.json()["version"],"item_id":item}
        self.assertEqual((await self.client.post(path+"/eligibility")).status_code,200)
        self.assertEqual((await self.client.post(path+"/confirmation",json=choice)).status_code,200)
        entered,release=threading.Event(),threading.Event()

        def slow_model(*args,**kwargs):
            entered.set()
            release.wait(5)
            raise ReadTimeout("模拟模型超时")

        url="/orders"+path+"/preview"
        with patch("multi_orders.model_name",return_value=None):
            advice = await self.client.post(url,json={"message":"怎么改选商品？"})
            self.assertEqual(advice.status_code, 200)
            self.assertIn("重新核对", advice.json()["meaning"])
        self.assertIsNotNone((await self.client.get(path)).json()["confirmed"])
        with patch("multi_orders.model_name",return_value="test"),patch("multi_orders.httpx.post",side_effect=slow_model):
            pending=asyncio.create_task(self.client.post(url,json={"message":"我改主意了，还没想好退哪件。","version":choice["version"]}))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait,4))
                self.assertEqual((await self.client.post(path+"/submission",json=choice)).status_code,409)
            finally:
                release.set()
            self.assertEqual((await pending).status_code,503)
        task=(await self.client.get(path)).json()
        self.assertIsNone(task["confirmed"])
        self.assertIsNone(task["application"])
        self.assertEqual(task["version"],choice["version"]+1)

    async def test_direct_item_lookup_cross_checks_spoken_product_before_confirmation(self):
        tid=(await self.client.post("/orders/tasks")).json()["task_id"]
        path="/tasks/"+tid
        url="/orders"+path
        rows=(await self.client.get(url)).json()["订单明细"]
        item=max((r for r in rows if r["商品"]=="耳机" and not r["商品限制"]),key=lambda r:r["签收"])["明细"]
        wrong=next(r["商品"] for r in rows if r["商品"]!="耳机")
        with patch("multi_orders.model_name",return_value=None),patch("multi_orders.httpx.post",side_effect=AssertionError):
            for message,action in [(item,"eligible"),(f"先等等。改退{item}这一件。","select"),
                                   (f"改退明细{item}的耳机。","select"),(f"改退耳机，明细号{item}。","select"),
                                   (f"我把两件弄反了，请帮我办理明细{item}的耳机的退货。","select"),
                                   (f"明细号{item}，商品名：耳机。","eligible"),
                                   (f"我把两件弄反了，请帮我办理明细{item}的{wrong}的退货。","clarify"),
                                   (f"改退{item}，品名是{wrong}。","clarify"),(f"改退{item}的耳机保护套","clarify"),
                                   ("改退L0000000000。","clarify")]:
                with self.subTest(message=message):
                    reply=(await self.client.post(url+"/preview",json={"message":message})).json()
                    self.assertEqual((reply["action"],reply["item"]),(action,"" if action=="clarify" else item))
            task=(await self.client.get(path)).json()
            self.assertIsNone(task["confirmed"])
            self.assertIsNone(task["application"])

    async def test_shared_clues_expiry_and_repeat_application(self):
        async def create():
            return (await self.client.post("/orders/tasks")).json()["task_id"]
        task_id = await create()
        path = "/tasks/" + task_id
        self.assertIn("多订单退货", (await self.client.get("/")).text)
        snapshot = (await self.client.get("/orders" + path)).json()
        rows = snapshot["订单明细"]
        self.assertEqual((len(rows), len({r["订单"] for r in rows})), (6, 3))
        twins = sorted((r for r in rows if r["商品"]=="耳机" and r["颜色"]=="黑" and r["地址"]=="学校"),
                       key=lambda r: r["签收"])
        self.assertEqual(len(twins), 2)
        async def choose(task, version, item):
            return await self.client.put(task+"/clue", json={"version":version,"field":"item_id","value":item})
        for version, row in enumerate(twins):
            self.assertEqual((await choose(path, version, row["明细"])).status_code, 200)
            check = await self.client.post(path+"/eligibility")
            self.assertEqual(check.status_code, [409,200][version])
        choice = {"version":2,"item_id":twins[1]["明细"]}
        self.assertEqual((await self.client.post(path+"/confirmation",json=choice)).status_code,200)
        self.assertEqual((await self.client.post(path+"/submission",json=choice)).status_code,200)
        second = "/tasks/" + await create()
        state = (await self.client.get("/orders"+second)).json()
        self.assertEqual([r["明细"] for r in state["订单明细"] if r["申请"]=="有效"],[choice["item_id"]])
        await choose(second,0,choice["item_id"])
        self.assertEqual((await self.client.post(second+"/eligibility")).status_code,409)

    async def test_preview_does_not_change_draft(self):
        tid = (await self.client.post("/orders/tasks")).json()["task_id"]
        url = "/orders/tasks/" + tid
        before = (await self.client.get(url)).json()
        with patch("multi_orders.model_name", return_value="demo"), patch("multi_orders.httpx.post") as post:
            post.return_value.json.return_value = {"message":{"content":'{"action":"clarify","item":""}'}}
            response = await self.client.post(url+"/preview",json={"message":"退黑色耳机"})
        self.assertEqual(response.json()["action"],"clarify")
        self.assertEqual(before,(await self.client.get(url)).json())

    async def test_report_navigation_and_content(self):
        landing = (await self.client.get("/orders")).text
        self.assertIn('href="/orders/report"', landing)
        self.assertNotIn('href="/classic"', landing)
        report = await self.client.get("/orders/report")
        self.assertEqual(report.status_code, 200)
        self.assertIn("text/html", report.headers["content-type"])
        for value in ("训练前", "H001", "H100", "16/24", "仍未完成的四对"):
            self.assertIn(value, report.text)

    async def test_offline_clarification_and_change_from_confirmed_item(self):
        tid = (await self.client.post("/orders/tasks")).json()["task_id"]
        path = "/tasks/" + tid
        snapshot = (await self.client.get("/orders" + path)).json()
        charger = next(r["明细"] for r in snapshot["订单明细"] if r["商品"] == "充电器" and r["地址"] == "公司")
        chosen = await self.client.put(path+"/clue", json={"version":0,"field":"item_id","value":charger})
        choice = {"version":chosen.json()["version"], "item_id":charger}
        self.assertEqual((await self.client.post(path+"/eligibility")).status_code, 200)
        self.assertEqual((await self.client.post(path+"/confirmation", json=choice)).status_code, 200)
        async def send(message):
            reply = await self.client.post("/orders"+path+"/preview", json={"message":message})
            self.assertEqual(reply.status_code, 200)
            return reply.json()
        with patch("multi_orders.model_name",return_value=""), patch("multi_orders.httpx.post",side_effect=AssertionError):
            await send("黑色耳机能退吗")
            self.assertIsNotNone((await self.client.get(path)).json()["confirmed"])
            first = await send("我想退黑色耳机")
            self.assertEqual((first["ask_field"], first["model"]), ("地址", "离线规则助手"))
            self.assertEqual((await self.client.post(path+"/submission", json=choice)).status_code, 409)
            second = await send("学校那件")
            self.assertEqual(second["ask_field"], "签收")
            result = await send("2026-12-06")
            self.assertEqual((result["action"], result["item"]), ("select", "L1018"))
            self.assertIsNone((await self.client.get(path)).json()["application"])

    async def test_candidate_lookup_and_followup(self):
        tid=(await self.client.post("/orders/tasks")).json()["task_id"]
        url="/orders/tasks/"+tid
        before=(await self.client.get(url)).json()
        twins=[r for r in before["订单明细"] if (r["商品"],r["颜色"],r["地址"])==("耳机","黑","学校")]
        original="我想退送到学校的黑色耳机"
        with patch("multi_orders.model_name",return_value="test"),patch("multi_orders.httpx.post") as post:
            def respond(filters):
                import json
                post.return_value.json.return_value={"message":{"content":json.dumps({"查找":filters},ensure_ascii=False)}}
            filters={"商品":"耳机","颜色":"黑","地址":"学校"}
            respond(filters)
            ask=(await self.client.post(url+"/preview",json={"message":original})).json()
            self.assertEqual(ask["action"],"clarify")
            self.assertEqual(set(ask["candidates"]),{r["明细"] for r in twins})
            self.assertIn(ask["ask_field"],["签收","订单","明细"])
            row=max(twins,key=lambda r:r["签收"])
            respond({**filters,"签收":row["签收"]})
            answer=(await self.client.post(url+"/preview",json={"previous_message":original,
                    "message":row["签收"]+"收到的那个"})).json()
            self.assertEqual((answer["action"],answer["item"]),("select",row["明细"]))
            row=min(twins,key=lambda r:r["签收"])
            respond({"明细":row["明细"]})
            expired=(await self.client.post(url+"/preview",json={"message":"我要退"+row["明细"]})).json()
            self.assertEqual(expired["action"],"expired")
        self.assertEqual((await self.client.get(url)).json(),before)

    async def test_uncertain_then_answer_same_question(self):
        tid=(await self.client.post("/orders/tasks")).json()["task_id"]
        url="/orders/tasks/"+tid
        rows=(await self.client.get(url)).json()["订单明细"]
        original="我要给送到学校的黑色耳机办退货。"
        with patch("multi_orders.model_name",return_value="test"),patch("multi_orders.httpx.post") as post:
            post.return_value.json.return_value={"message":{"content":'{"查资格":{"商品":"耳机","颜色":"黑","地址":"学校"}}'}}
            first=(await self.client.post(url+"/preview",json={"message":original})).json()
            self.assertEqual((first["ask_field"],first["operation"]),("签收","查找"))
            post.side_effect=AssertionError("已给出的候选可以在本地核对")
            undecided="我记不清了。"
            again=(await self.client.post(url+"/preview",json={"message":undecided,"previous_message":original})).json()
            self.assertEqual((again["action"],again["item"],again["candidates"]),("clarify","",first["candidates"]))
            latest=max((r for r in rows if r["明细"] in first["candidates"]),key=lambda r:r["签收"])
            selected=(await self.client.post(url+"/preview",json={"message":"我指的是"+latest["签收"],
                "previous_message":original+"\n用户补充："+undecided})).json()
            self.assertEqual((selected["action"],selected["item"]),("select",latest["明细"]))
            task=(await self.client.get("/tasks/"+tid)).json()
            self.assertIsNone(task["confirmed"])
            self.assertIsNone(task["application"])
