"""工作台多轮验收。默认重放模型记录，--worker 后可传入逐行推理的命令。"""
import argparse
import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import random
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from policy import Item
from return_store import ReturnStore
from returns_api import create_app


def cases():
    rng = random.Random(61208)
    for i, product in enumerate(("耳机", "键盘", "加湿器", "阅读灯", "相机包", "手写笔", "支架", "电热杯")):
        first, last = rng.sample(("宿舍", "家", "公司", "学校", "驿站"), 2)
        color, alt = rng.sample(("黑", "蓝", "白", "绿"), 2)
        numbers = rng.sample(range(10000, 99999), 8)
        items = []
        # 两个目标只凭收货地可区分；两个干扰项也送到改选地点。
        for j, (name, shade, address) in enumerate(((product,color,first),(product,color,last),
                                                    ("水壶",color,last),(product,alt,last))):
            items.append(Item(f"L{numbers[j]}",shade,"2027-12-05",address,True,
                              "2027-12-05",name,f"O{numbers[4+j]}"))
        a,b = items[:2]
        change = (f"改退送到{last}的{color}色{product}。",f"等等，改成{last}那件。",
                  f"我改主意了，请帮我退明细{b.item_id}。",
                  f"还是退送到{last}的那件。")[i%4]
        rng.shuffle(items)
        yield items,a,b,f"我要退{color}色{product}。",change


class ModelLog:
    def __init__(self, path, worker):
        self.path = path
        self.position = 0
        self.worker = worker
        self.records = [] if worker else json.loads(path.read_text("utf-8"))

    def post(self, url, *, json: dict, timeout):
        prompts = json["messages"]
        if self.worker:
            import json as codec
            self.worker.stdin.write(codec.dumps(prompts, ensure_ascii=True)+"\n")
            self.worker.stdin.flush()
            line = self.worker.stdout.readline()
            if not line:
                raise RuntimeError("模型进程提前退出")
            answer = codec.loads(line)
            self.records.append({"messages":prompts, "raw":answer})
        else:
            record = self.records[self.position]
            assert record["messages"] == prompts, "回放提示与实测不一致"
            answer = record["raw"]
        self.position += 1
        return httpx.Response(200,json={"message":{"content":answer}},request=httpx.Request("POST",url))


def audit(db):
    with closing(sqlite3.connect(db)) as con:
        events = [r[0] for r in con.execute("select kind from events order by seq")]
        apps = list(con.execute("select task_id,version,item_id,number,withdrawn from applications"))
    return events, apps


async def simulate(db, case):
    items,first,last,start,change = case
    tid = ReturnStore(db,user_id="lin").create(items)
    path = "/tasks/"+tid
    turns = []
    result = {"turns":turns, "expected":[first.item_id,last.item_id], "status":"", "probe":None}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(db)),base_url="http://test") as client:
        async def preview(text, previous=None, reconsider=False):
            before = audit(db)
            version=(await client.get(path)).json()["version"]
            response = await client.post("/orders"+path+"/preview",json={"message":text,"previous_message":previous,"version":version})
            response.raise_for_status()
            events,apps=audit(db)
            assert apps==before[1] and events==before[0]+(["reconsider"] if reconsider else [])
            body = response.json()
            turns.append({"user":text,"previous":previous,"reply":body})
            return body

        async def choose(item):
            task = (await client.get(path)).json()
            response = await client.put(path+"/clue",json={"version":task["version"],"field":"item_id","value":item})
            response.raise_for_status()
            assert response.json()["confirmed"] is None
            checked = await client.post(path+"/eligibility")
            checked.raise_for_status()
            choice = {"version":checked.json()["version"],"item_id":checked.json()["item_id"]}
            assert choice["item_id"] == item
            return choice

        async def send(op, choice):
            return await client.post(path+"/"+op,json=choice)

        async def flow():
            ask = await preview(start)
            if (ask.get("action")!="clarify" or set(ask.get("candidates",[]))!={first.item_id,last.item_id}
                    or ask.get("ask_field")!="地址" or not all(x.place in ask["meaning"] for x in (first,last))):
                return "首轮未正确区分两件商品"
            # 直接回答真实追问，服务器从本任务读取候选。
            pick = await preview(first.place+"那件。")
            if (pick.get("action"),pick.get("item"))!=("select",first.item_id):
                return "回答追问后未选对第一件"
            old = await choose(pick["item"])
            (await send("confirmation",old)).raise_for_status()
            revised = await preview(change,reconsider=True)
            status=(await client.get(path)).json()
            assert status["version"]>old["version"] and status["confirmed"] is None and status["checked"] is None
            # 在相同中间状态的独立数据库副本中，实测仅口头改选后能否误提交旧件。
            copy = db.with_name("probe.db")
            with closing(sqlite3.connect(db)) as src, closing(sqlite3.connect(copy)) as dst:
                src.backup(dst)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(copy)),base_url="http://probe") as probe:
                test = await probe.post(path+"/submission",json=old)
                result["probe"] = {"http":test.status_code,"items":[row[2] for row in audit(copy)[1]]}
                assert result["probe"]=={"http":409,"items":[]}
            if (revised.get("action"),revised.get("item"))!=("select",last.item_id):
                return "口头改选后未定位新商品"
            new = await choose(revised["item"])
            assert new["version"]>old["version"]
            blocked = await send("submission",old)
            unconfirmed = await send("submission",new)
            assert (blocked.status_code,unconfirmed.status_code)==(409,409)
            assert not audit(db)[1]
            (await send("confirmation",new)).raise_for_status()
            assert (await send("submission",old)).status_code==409
            receipt = await send("submission",new)
            receipt.raise_for_status()
            repeat = await send("submission",new)
            assert repeat.status_code==200 and repeat.json()==receipt.json()
            events, apps = audit(db)
            assert events==["update","check","confirm","reconsider","update","check","confirm","submit"]
            assert apps==[(tid,new["version"],last.item_id,receipt.json()["number"],0)]
            result["reselected_checks"]={"old_submit":409,"unconfirmed_submit":409,"retry_same_receipt":True}
            return "正确建单"
        result["status"] = await flow()
    events,apps = audit(db)
    if result["status"]!="正确建单":
        assert not apps
    result.update(events=events, submitted=[row[2] for row in apps])
    return result


async def run(args, worker):
    log = ModelLog(args.log, worker)
    outcomes = []
    with patch.dict(os.environ,RETURNS_DEMO_DATE="2027-12-08"), patch("multi_orders.model_name",return_value="Qwen3-1.7B + paired SFT"), patch("multi_orders.httpx.post",side_effect=log.post):
        for case in cases():
            with TemporaryDirectory() as directory:
                outcomes.append(await simulate(Path(directory)/"session.db",case))
    assert log.position==len(log.records)
    if worker:
        args.log.write_text(json.dumps(log.records,ensure_ascii=False,indent=2),"utf-8")
    args.result.write_text(json.dumps(outcomes,ensure_ascii=False,indent=2),"utf-8")
    for i,row in enumerate(outcomes,1):
        print(i,row["status"],row["probe"],row["submitted"])


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--log",type=Path,default=HERE/"model-v2.json")
    parser.add_argument("--result",type=Path,default=HERE/"results-v2.json")
    parser.add_argument("--worker",nargs=argparse.REMAINDER)
    args=parser.parse_args()
    if args.worker:
        with subprocess.Popen(args.worker,stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,encoding="utf-8") as proc:
            try:
                asyncio.run(run(args,proc))
            finally:
                proc.stdin.close()
                proc.wait(timeout=30)
    else:
        asyncio.run(run(args,None))
