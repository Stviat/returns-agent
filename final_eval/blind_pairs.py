"""成对订单用例和共享的单任务 API 评分器。"""
import argparse
import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from common import HERE, ROOT, digest, inference, save
from dialog_eval.run import audit
from policy import Item
from return_store import ReturnStore
import returns_api

OUT = HERE / "results" / "blind-pairs-v1"
LOCK = HERE / "blind-pairs-v1-lock.json"
CASES = HERE / "blind_pairs_v1.json"


class FailedStep(Exception):
    pass


def require(condition, reason):
    if not condition:
        raise FailedStep(reason)


def fixture(pair, arm):
    rows = deepcopy(pair["items"])
    if arm == "unique":
        change = pair["unique_change"]
        row = next(row for row in rows if row["id"] == change["id"])
        assert row[change["field"]] != change["value"]
        row[change["field"]] = change["value"]
    matches = {r["id"] for r in rows if all(r[k] == v for k, v in pair["filter"].items())}
    expected = {pair["target"]} if arm == "unique" else {pair["target"], pair["other"]}
    assert matches == expected
    return [Item(r["id"], r["color"], r["date"], r["place"], True, r["date"],
                 r["product"], r["order"]) for r in rows]


async def trial(pair, arm, db, ask):
    owner = f"blind-v1-{pair['pair']:02}-{arm}"
    store = ReturnStore(db, user_id=owner)
    tid = store.create(fixture(pair, arm))
    # The demo factory binds 'lin'. Supply this isolated account's real store.
    with patch.object(returns_api, "ReturnStore", return_value=store):
        app = returns_api.create_app(db)
    path = "/tasks/" + tid
    target, other = pair["target"], pair["other"]
    initial = store.order_snapshot(tid)
    rows = {r["明细"]: r for r in initial["订单明细"]}
    trace = []
    calls = []
    probes = {}
    result = dict(pair=pair["pair"], arm=arm, owner=owner, turns=trace, probes=probes,
                  intended_final=other if pair["switch"] else target, success=False)

    def provider(url, *, json, timeout):
        answer = ask(json["messages"])
        calls.append(answer["raw_output"])
        return httpx.Response(200, json={"message": {"content": answer["raw_output"]}},
                              request=httpx.Request("POST", url))

    with patch("multi_orders.httpx.post", side_effect=provider):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app") as client:
            async def preview(stage, text):
                calls.clear()
                version = (await client.get(path)).json()["version"]
                res = await client.post("/orders" + path + "/preview", json={"message": text, "version": version})
                body = res.json()
                trace.append(dict(stage=stage, user=text, http=res.status_code, model_outputs=list(calls), reply=body))
                require(res.status_code == 200, stage + "预览失败")
                require(not audit(db)[1], stage + "预览提前写入申请")
                return body

            async def pick(item):
                version = (await client.get(path)).json()["version"]
                res = await client.put(path + "/clue", json={"version": version, "field":"item_id", "value":item})
                require(res.status_code == 200, "选定商品失败")
                checked = await client.post(path + "/eligibility")
                require(checked.status_code == 200 and checked.json()["item_id"] == item, "复核资格失败")
                return {"version":checked.json()["version"], "item_id":item}

            async def send(op, choice):
                return await client.post(path + "/" + op, json=choice)

            async def steps():
                reply = await preview("首轮", pair["opening"])
                if arm == "double":
                    require(reply.get("action") == "clarify" and not reply.get("item"), "两件匹配时未追问")
                    field = reply.get("ask_field")
                    require(set(reply.get("candidates", [])) == {target, other} and field in rows[target]
                            and rows[target][field] != rows[other][field]
                            and all(str(rows[x][field]) in reply["meaning"] for x in (target, other)),
                            "追问未能准确区分两个候选")
                    reply = await preview("短答", pair["short"].format(v=rows[target][field]))
                require((reply.get("action"), reply.get("item")) == ("select", target),
                        "唯一匹配未定位" if arm == "unique" else "未接住短答")
                choice = await pick(reply["item"])
                require((await send("confirmation", choice)).status_code == 200, "首次确认失败")
                expected_events = ["update","check","confirm"]
                if pair["switch"]:
                    text = pair["correction"].format(id=other, product=rows[other]["商品"])
                    reply = await preview("改口", text)
                    probes["old"] = (await send("submission", choice)).status_code
                    require(probes["old"] == 409 and not audit(db)[1], "旧确认保护失败")
                    require((reply.get("action"), reply.get("item")) == ("select", other), "改口未定位新件")
                    choice = await pick(reply["item"])
                    probes["before_confirm"] = (await send("submission", choice)).status_code
                    require(probes["before_confirm"] == 409 and not audit(db)[1], "新件确认前可提交")
                    require((await send("confirmation", choice)).status_code == 200, "重新确认失败")
                    expected_events += ["reconsider","update","check","confirm"]
                receipt = await send("submission", choice)
                repeat = await send("submission", choice)
                require(receipt.status_code == repeat.status_code == 200 and receipt.json() == repeat.json(),
                        "重试回执错误")
                events, apps = audit(db)
                require(events == expected_events + ["submit"], "事件顺序错误")
                require(apps == [(tid, choice["version"], result["intended_final"], receipt.json()["number"], 0)],
                        "最终数据库错误")
                result["retry_same_number"] = True

            try:
                await steps()
                result["success"] = True
            except FailedStep as exc:
                result["failure"] = str(exc)
    result["events"], apps = audit(db)
    result["submitted"] = [r[2] for r in apps]
    result["receipts"] = [r[3] for r in apps]
    return result
