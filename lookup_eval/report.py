"""将 L40 的原始回答送回工作台入口，检查真实账户快照、筛选和用户收到的建议。"""
import asyncio
import argparse
from collections import Counter
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from httpx import AsyncClient, ASGITransport, Response
from build import HERE, ROOT, read
from candidate_tool import extraction_messages
from hard100.scenes import messages,score
from policy import Item
from return_store import ReturnStore
from returns_api import create_app


async def check(product_run=False, address_run=False):
    pairs={c["id"]:c for c in read(ROOT/"pair_v2"/"test.jsonl")}
    summary=["# 订单编号与办理意图验收","",
             "在原 62 道题与新增的 8 个模拟账户、48 道编号题上进行对照。旧版和新版复用每道题相同的 L40 原始模型回答。"
             "使用新版工作台接口重放，对照旧版候选查询的已保存结果。","",
             "|集合|方式|答对动作及明细|追问|直接选商品|仅查资格|","|---|---|---:|---:|---:|---:|"]
    detail=[]
    by_intent=[]
    product_rows=[]
    fixed={"id-0-apply","id-3-both","id-5-both","id-6-apply"}
    fixed_passed=set()
    address_rows=[]
    splits=["regression","fresh","identifiers"]
    if product_run or address_run:
        splits.append("product_names")
    if address_run:
        splits.append("addresses")
    for split in splits:
        cases=read(HERE/(split+".jsonl"))
        runs=read(HERE/"results"/(split+".jsonl"))
        assert [r["id"] for r in runs]==[c["id"] for c in cases]
        counts={k:Counter() for k in ["原候选工具","编号解析后"]}
        families={}
        for c,r in zip(cases,runs):
            state=c["state"]
            pred,_=score(r["direct_raw"],c)
            assert pred==r["before"]
            # 每份测试快照是独立账户世界，业务日和草稿选中项均需与 L40 输入一致。
            with TemporaryDirectory() as tmp,patch.dict(os.environ,RETURNS_DEMO_DATE=state["业务日"]):
                db=Path(tmp)/"preview.db"
                store=ReturnStore(db,user_id="lin")
                items=[Item(x["明细"],x["颜色"],x["签收"],x["地址"],not x["商品限制"],x["签收"],x["商品"],x["订单"])
                       for x in state["订单明细"]]
                task=store.create(items)
                if state["当前草稿选中"]:
                    store.update(task,"item_id",state["当前草稿选中"])
                assert store.order_snapshot(task)==state
                def recorded(url,*,json,timeout):
                    chat=json["messages"]
                    if chat==extraction_messages(c["user"]):
                        answer=r["tool_raw"]
                    else:
                        assert chat==messages(c)
                        answer=r["direct_raw"]
                    from httpx import Request
                    return Response(200,json={"message":{"content":answer}},request=Request("POST",url))
                with patch("multi_orders.model_name",return_value="v2"),patch("multi_orders.httpx.post",side_effect=recorded):
                    async with AsyncClient(transport=ASGITransport(app=create_app(db)),base_url="http://test") as client:
                        response=await client.post("/orders/tasks/"+task+"/preview",json={"message":c["user"]})
                assert response.status_code==200,response.text
                result=response.json()
                assert result.pop("model")=="v2"
                assert store.order_snapshot(task)==state
            if split=="regression":
                single=pairs[c["pair"]+"-1"]
                changed=[b["明细"] for a,b in zip(single["state"]["订单明细"],state["订单明细"]) if a!=b]
                expected={single["gold"]["item"],*changed}
                assert len(expected)==2
                if result.get("tool"):
                    assert set(result["candidates"])==expected
                    field=result["ask_field"]
                    options={row[field] for row in state["订单明细"] if row["明细"] in expected}
                    assert len(options)==2 and all(x in result["meaning"] for x in options)
            elif split=="fresh" and result.get("tool"):
                assert result["candidates"]==[c["gold"]["item"]]
            correct=all(result.get(key)==v for key,v in c["gold"].items())
            if split=="addresses":
                assert sorted(result["candidates"])==sorted(c["expected_candidates"])
                if len(result["candidates"])>1:
                    options={r[result["ask_field"]] for r in state["订单明细"] if r["明细"] in result["candidates"]}
                    assert len(options)>1 and all(v in result["meaning"] for v in options)
            if c["id"]=="fresh-00" or split=="addresses":
                address_rows.append("|"+"|".join([c["id"],c["user"],r["tool_raw"],r["after"]["action"],
                                                  result["action"]+" "+result["item"],result["meaning"],
                                                  "通过" if correct else "错误"])+"|")
            if split=="identifiers" and c["id"] in fixed and correct:
                fixed_passed.add(c["id"])
            if split=="product_names" or c["id"] in fixed:
                product_rows.append("|"+"|".join([c["id"],c["user"],r["tool_raw"].replace("\n"," "),
                                                  result["action"]+" "+result["item"],"通过" if correct else "错误"])+"|")
            for k,p in [("原候选工具",r["after"]),("编号解析后",result)]:
                counts[k][p.get("action")]+=1
                counts[k]["exact"]+=all(p.get(key)==v for key,v in c["gold"].items())
            if split=="identifiers":
                f=families.setdefault(c["family"],Counter())
                f["total"]+=1
                f["exact"]+=correct
            detail.append("|"+"|".join([c["id"],c["user"],r["after"]["action"],r["tool_raw"].replace("\n"," "),
                                         result["action"]+" "+result["item"],result["meaning"]])+"|")
        for k,n in counts.items():
            summary.append(f"|{split}|{k}|{n['exact']}/{len(cases)}|{n['clarify']}|{n['select']}|{n['eligible']}|")
        if split=="identifiers":
            names={"apply":"明确办理","ask":"仅询问资格","conditional":"提到想退后先查资格","both":"两个编号一致",
                   "conflict":"两个编号冲突","absent":"明细不存在"}
            by_intent=[f"|{names[k]}|{n['exact']}/{n['total']}|" for k,n in families.items()]
    summary+=["","|新增题类型|答对动作及明细|","|---|---:|",*by_intent,"","新增题每类 8 道，覆盖明确办理、仅咨询、提到想退后先查资格、订单与明细双条件、编号互相矛盾、查无明细。"
              "出现冲突或查无商品时，追问是正确动作。这里测的是只读建议，办理需用户另行确认。","",
              "## 逐题记录","","|编号|原话|原工具动作|实际模型参数|新版动作及明细|呈现给用户的解释|","|---|---|---|---|---|---|",*detail]
    if address_run:
        report=["# 明确收货地的订单验收","","用同一学生输出比较修复前后的接口建议。fresh-00 使用历史 L40 输出，"
                "其余 8 笔使用本轮 L40 输出。回放核对候选明细与订单快照。另在单元测试中对 8 笔新订单统一省去地址参数。","",
                "|案例|用户原话|模型实际参数|历史动作|本版建议|给用户的说明|结果|","|---|---|---|---|---|---|---|",*address_rows]
        (HERE/"收货地验收.md").write_text("\n".join(report)+"\n","utf-8")
    elif product_run:
        total=sum(row.endswith("|通过|") for row in product_rows)
        report=["# 商品名误填验收","",f"原四个多问案例正确 {len(fixed_passed)}/4，新订单正确 {total-len(fixed_passed)}/10。"
                "新订单使用 Qwen3-1.7B 和第二轮成对 SFT 适配器在 L40 推理，再将原始输出送入本机工作台接口。"
                "每次回放均核对模拟订单状态。","","|编号|用户原话|学生实际参数|接口建议|结果|","|---|---|---|---|---|",*product_rows]
        (HERE/"商品名验收.md").write_text("\n".join(report)+"\n","utf-8")
        print(report[2])
    else:
        (HERE/"编号验收.md").write_text("\n".join(summary)+"\n","utf-8")
    print("\n".join(summary[:18] if address_run else summary[:16]))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--product-names",action="store_true")
    parser.add_argument("--addresses",action="store_true")
    args=parser.parse_args()
    asyncio.run(check(args.product_names,args.addresses))
