"""逐条重算分数；按上一步真实预测决定能否继续，核对 SQLite 最终记录。"""
from contextlib import closing
from datetime import date
import json
import sqlite3
import sys
from tempfile import TemporaryDirectory
from pathlib import Path

from data import HERE, ROOT, records, fingerprint
sys.path.insert(0,str(ROOT))
from hard100.scenes import score
from policy import Item
from return_store import ReturnStore


def replay(db,case,first,second):
    state=case["state"]
    store=ReturnStore(db,user_id=case["pair"],today=lambda:date.fromisoformat(state["业务日"]))
    items=[Item(r["明细"],r["颜色"],r["签收"],r["地址"],not r["商品限制"],r["签收"],r["商品"],r["订单"])
           for r in state["订单明细"]]
    task=store.create(items)
    if state["当前草稿选中"]:
        store.update(task,"item_id",state["当前草稿选中"])
    assert store.order_snapshot(task)==state
    reason="首轮没有正确追问"
    expected=case["gold"]["item"]
    if first=={"action":"clarify","item":""}:
        reason="补充日期后未选中明细"
        if second and second["action"]=="select":
            reason="用户核对后不确认错误明细"
            if second["item"]==expected:
                store.update(task,"item_id",second["item"])
                choice=store.check(task)
                key=store.confirm(choice)
                receipt=store.submit(choice,key)
                assert store.submit(choice,key)==receipt
                reason="用户确认并提交"
    with closing(sqlite3.connect(db)) as conn:
        apps=list(conn.execute("SELECT item_id,number FROM applications WHERE task_id=?",(task,)))
        events=[r[0] for r in conn.execute("SELECT kind FROM events WHERE task_id=? ORDER BY seq",(task,))]
    if reason=="用户确认并提交":
        assert apps==[(expected,receipt.number)] and events[-3:]==["check","confirm","submit"]
    else:
        assert not apps and "submit" not in events
    return dict(pair=case["pair"],outcome=reason,items=[r[0] for r in apps],events=events)


def verified(stage,name,cases):
    rows=records(HERE/"results"/f"{stage}-{name}.jsonl")
    assert [r["id"] for r in rows]==[c["id"] for c in cases]
    for r,c in zip(rows,cases):
        assert score(r["raw"],c)==(r["pred"],r["exact"])
    return rows


def main():
    manifest=json.loads((HERE/"manifest.json").read_text())
    for split in manifest:
        assert fingerprint(HERE/(split+".jsonl"))==manifest[split]["sha256"]
    cases=records(HERE/"test.jsonl")
    table=[]
    family=[]
    regression=[]
    logs=[]
    for stage in ["v1","v2"]:
        rows=verified(stage,"pairs",cases)
        one,two,follow=rows[::3],rows[1::3],rows[2::3]
        assert len(one)==len(two)==len(follow)==48
        with TemporaryDirectory() as temp:
            traces=[replay(Path(temp)/"demo.db",c,x["pred"],y["pred"])
                    for c,x,y in zip(cases[2::3],two,follow)]
        full=sum(bool(t["items"]) for t in traces)
        logs.extend(dict(stage=stage,**t) for t in traces)
        for label in ["attributes","same_order"]:
            pairs=[(a,b) for c,a,b in zip(cases[::3],one,two) if c["family"]==label]
            family.append([stage,label,len(pairs),sum(a["exact"] and b["exact"] for a,b in pairs)])
        table.append([stage,sum(r["exact"] for r in one),sum(r["exact"] for r in two),
                      sum(a["exact"] and b["exact"] for a,b in zip(one,two)),
                      sum((r["pred"] or {}).get("action")=="clarify" for r in one),
                      sum((r["pred"] or {}).get("action")=="select" for r in two),
                      sum(r["exact"] for r in follow),full])
        for name,path in [("hard100",ROOT/"hard100"/"dev100.jsonl"),("oldheld",ROOT/"distill_v1"/"held.jsonl")]:
            old=records(path)
            pred=verified(stage,name,old)
            regression.append([stage,name,len(old),sum(r["exact"] for r in pred)])
    text=["# 第二轮商品定位训练","",
          "从第一版 SFT 适配器继续训练。240 个新训练账户各提供唯一匹配、双匹配和补充签收日期三个决策。"
          "每次更新使用同组的三个决策和第一轮训练集中的一道回放题。共 240 步，学习率 0.00012。"
          "在成对场景中，select 与 clarify 第一个不同的动作 token 使用四倍损失权重。","",
          "验收使用另 48 个新账户和新话术。每对题只改一个商品字段，同组行顺序、用户消息及其余字段一致。"
          "所有签收日期均在期限内。两版使用相同输入和贪心解码。","","|版本|唯一时选对|双匹配时问对|两题都对|唯一时多问|双匹配时猜选|给定正确追问后选对|按实际预测推进并正确建单|",
          "|---|---:|---:|---:|---:|---:|---:|---:|"]
    text+=["|"+"|".join([line[0]]+[f"{n}/48" for n in line[1:]])+"|" for line in table]
    text+=["","|版本|线索类型|两题都对|","|---|---|---:|"]
    text+=[f"|{s}|{ {'attributes':'品名、颜色、地点','same_order':'同单的另一件'}[f]}|{ok}/{n}|" for s,f,n,ok in family]
    text+=["","|版本|既有题集|动作和明细均对|","|---|---|---:|"]
    text+=[f"|{s}|{name}|{ok}/{n}|" for s,name,n,ok in regression]
    text+=["","模型输出先独立保存，再按首轮实际预测回放。只有正确追问才呈现固定的追问句与用户补充的签收日期。"
           "用户仅在明细与其目标一致时确认。后端执行资格检查、确认、提交和同键重试，逐任务核对事件顺序和 SQLite 申请条数。"
           "第七列评估给定追问历史时的模型能力，最后一列评估两轮衔接。","","本实验使用单个种子，"
           "48 组由两个生成规则构造。模板化多轮回放使用预写追问措辞。旧题集用来检查其他能力是否回退。"]
    (HERE/"成对训练报告.md").write_text("\n".join(text)+"\n","utf-8")
    (HERE/"results"/"db-replay.jsonl").write_text("".join(json.dumps(t,ensure_ascii=False)+"\n" for t in logs),"utf-8")
    print("\n".join(text))


if __name__=="__main__":
    main()
