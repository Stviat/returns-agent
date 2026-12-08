"""构造按账号隔离的训练及保留集。动作由场景约束和资格函数核验。"""
from copy import deepcopy
from datetime import date, timedelta
import json
from pathlib import Path
import random
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from hard100.scenes import ACTIONS, NO_TARGET, digest, qualification

TRAIN = {
    "match":["帮我把{place}收到的{color}色{p}挑出来办退货。","我填售后，目标是送到{place}的{color}色{p}。"],
    "switch":["订单照旧，换成跟眼下选中那件同单的另一件。","上一件先留着，要办的是它同单的另一条明细。"],
    "qual":["麻烦只核对{item}的退货资格，我暂时不办。","还在考虑，先说说{item}现在能否办理。"],
    "apply":["请受理明细{item}的退货意向。","我决定要退{item}，给我选这一条。"],
    "status":["我想看{item}上回售后的进展。","替我找一下{item}那份退货单的记录。"],
    "withdraw":["我要撤回{item}那份还有效的申请。","麻烦走撤销流程，把{item}的已有申请撤回。"],
    "hold":["让我再想想，草稿先留着。","我晚点再决定，当前的选择请保留。"],
    "cancel_draft":["把手上这份没提交的草稿作废吧。","这次不办了，结束当前没提交的流程。"],
    "policy":["七天的第一天该从哪天起算？","讲讲撤回后再次申请的一般要求。"],
}
HELD = {
    "match":["我要寄回的是{color}色{p}，收件地点写的{place}。"],
    "switch":["看正在处理的那张订单，我其实要退其中另外一件。"],
    "qual":["我只打听明细{item}够不够条件，决定等会再做。"],
    "apply":["想清楚了，走{item}的退货流程吧。"],
    "status":["{item}以前那次申请现在走到哪一步了？"],
    "withdraw":["请开始撤掉{item}之前交上去的那份售后。"],
    "hold":["先停一停，这个草稿明天接着用。"],
    "cancel_draft":["今天开的草稿不需要了，把这次办理取消。"],
    "policy":["一般情况下，签收一周之后还能不能按七天规则退？"],
}


def bundle(split, index, codes, rng):
    p,q = rng.sample(["电饭盒","无线鼠标","耳麦","充电座","保温壶","阅读灯","键盘","音响"],2)
    color,other = rng.sample(["银","黑","蓝","白"],2)
    place,away = rng.sample(["公司","家","学校","宿舍","驿站"],2)
    today = date(2027,1,1) + timedelta(days=rng.randrange(85))
    def received(age):
        return (today-timedelta(days=age)).isoformat()
    items = []
    for k,(name,tint,where) in enumerate([(p,color,place),(q,other,away),(p,color,away),
                                          (q,color,place),(p,other,place),(q,other,away)]):
        items.append(dict(明细="L"+str(codes[k]),订单="O"+str(codes[6+k//2]),商品=name,
                          颜色=tint,地址=where,签收=received(rng.randrange(6)),商品限制=False,申请="无"))
    fields = dict(p=p,place=place,color=color,item=items[0]["明细"])
    pool = HELD if split=="held" else TRAIN
    texts = {kind:rng.choice(choices).format(**fields) for kind,choices in pool.items()}
    order = rng.sample(range(len(items)),len(items))
    series = []
    def add(kind, variation, changed=(), selected=None):
        rows = deepcopy(items)
        for position, patch in changed:
            rows[position].update(patch)
        state = {"业务日":today.isoformat(),"当前草稿选中":None if selected is None else rows[selected]["明细"],
                 "订单明细":[rows[k] for k in order]}
        action = kind
        target = None
        if kind == "match":
            candidates = [r for r in rows if (r["商品"],r["颜色"],r["地址"])==(p,color,place)]
        elif kind == "switch":
            candidates = [] if selected is None else [r for r in rows if r != rows[selected] and r["订单"]==rows[selected]["订单"]]
        if kind in {"match","switch"}:
            target = candidates[0] if len(candidates)==1 else None
            action = "select" if target else "clarify"
        elif kind in {"qual","apply","status","withdraw"}:
            target = rows[0]
            if kind in {"qual","apply"}:
                action = qualification(state,target)
                if action=="eligible" and kind=="apply":
                    action="select"
            elif kind=="withdraw":
                assert target["申请"]=="有效"
            else:
                assert target["申请"]!="无"
        assert action in ACTIONS and (target is None)==(action in NO_TARGET)
        group = f"{split}-{index:02}"
        series.append(dict(id=f"{group}-{variation}",group=group,state=state,user=texts[kind],
                           gold={"action":action,"item":target["明细"] if target else ""}))
    add("match","one")
    add("match","two",[(2,{"地址":place})])
    add("match","none",[(0,{"地址":away})])
    add("switch","other",selected=rng.randrange(6))
    add("switch","missing")
    if split!="guide":
        variants = [{"签收":received(7)},{"签收":received(8)},{"签收":None},{"商品限制":True},
                    {"申请":"有效"},{"申请":"已撤销"},{"签收":received(-1)}]
        for j,patch in enumerate(variants):
            kind = "qual" if (index+j)%2 else "apply"
            add(kind,"check"+str(j),[(0,patch)])
        add("status","history",[(0,{"申请":rng.choice(["有效","已撤销"])})])
        add("withdraw","revoke",[(0,{"申请":"有效"})])
        for kind in ["hold","policy","cancel_draft"]:
            add(kind,kind,selected=1)
    return series


def main():
    hard = (HERE.parent/"hard100"/"dev100.jsonl").read_bytes()
    dev = [json.loads(line) for line in hard.splitlines()]
    used = {int(r[k][1:]) for c in dev for r in c["state"]["订单明细"] for k in ["明细","订单"]}
    rng = random.Random(91047)
    codes = rng.sample(sorted(set(range(1000,10000))-used),9*(24+16+8))
    manifest = {"hard100":digest(hard),"splits":{}}
    past = {c["user"] for c in dev}
    for split,count in [("train",24),("guide",16),("held",8)]:
        records = []
        for i in range(count):
            records.extend(bundle(split,i,codes[-9:],rng))
            del codes[-9:]
        if split=="held":
            assert not past.intersection(c["user"] for c in records)
        past.update(c["user"] for c in records)
        assert len(set(c["id"] for c in records))==len(records)
        data = "".join(json.dumps(c,ensure_ascii=False)+"\n" for c in records).encode()
        (HERE/(split+".jsonl")).write_bytes(data)
        manifest["splits"][split] = {"sha256":digest(data),"cases":len(records),"groups":count}
    (HERE/"manifest.json").write_text(json.dumps(manifest,indent=2),"utf-8")
    print(manifest)


if __name__=="__main__":
    main()
