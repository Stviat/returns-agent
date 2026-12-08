"""唯一匹配和双匹配的最小对照，以及模拟用户补充线索的后续回合。"""
from copy import deepcopy
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import random

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
WORDS = {
    "train": [
        ["退发往{place}的{color}色{product}。","请从我的单子里找出{color}色{product}办理退货，送到{place}的。",
         "我的{product}要退，颜色是{color}，收货点为{place}。"],
        ["按当前选中那件所在的订单找，我要退同单的另一件。","还是当前这张订单，改退里面另外一件商品。"]],
    "test": [
        ["我来办退货，{place}签收、{color}色、品名是{product}，这三个都对。",
         "想寄回的是那件{color}色{product}，地址栏写的{place}。"],
        ["别跨订单，我要寄回和当前明细一起下单的另一件。","看我正选着的这笔，留下眼前这件，办这单的另一件。"]]}
ASK = "请再核对一下签收日期，你要退哪一天收到的那件？"


def records(path):
    return [json.loads(l) for l in path.read_bytes().splitlines()]


def fingerprint(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def group(split, index, ids, rng):
    family = index%2
    prod,other=rng.sample(["键盘","麦克风","茶杯","背包","充电器","耳机","手表","阅读灯","滑鼠","电水壶"],2)
    color,alt=rng.sample(["银","黑","蓝","白","绿"],2)
    place,away=rng.sample(["家","学校","驿站","公司","宿舍"],2)
    today=date(2027,5,1)+timedelta(days=rng.randrange(150))
    day=[(today-timedelta(days=n)).isoformat() for n in rng.sample(range(7),6)]
    order=["O"+str(x) for x in ids[6:]]
    # 0 为初始唯一目标，1 只改一格即成为第二个候选，2 为同单指代的锚点。
    specs=[[prod,color,place,0],[prod,color,place,1],[other,alt,place,0],
           [prod,alt,away,2],[other,color,place,1],[other,alt,away,2]]
    key=rng.randrange(3)
    specs[1][key]=[other,alt,away][key]
    rows=[dict(明细="L"+str(ids[i]),订单=order[o],商品=p,颜色=c,地址=a,签收=day[i],
               商品限制=False,申请="无") for i,(p,c,a,o) in enumerate(specs)]
    indexes=rng.sample(range(6),6)
    text=rng.choice(WORDS[split][family]).format(place=place,color=color,product=prod)
    pair=f"{split}-{index:03}"
    variants=[]
    for count in (1,2):
        current=deepcopy(rows)
        if count==2:
            field = "订单" if family else ["商品","颜色","地址"][key]
            current[1][field]=current[0][field]
        matches=[r for r in current if (
            (r["订单"]==current[2]["订单"] and r!=current[2]) if family else
            (r["商品"],r["颜色"],r["地址"])==(prod,color,place))]
        assert len(matches)==count
        state={"业务日":today.isoformat(),"当前草稿选中":current[2]["明细"] if family else None,
               "订单明细":[current[i] for i in indexes]}
        gold={"action":"select","item":matches[0]["明细"]} if count==1 else {"action":"clarify","item":""}
        variants.append(dict(id=pair+"-"+str(count),pair=pair,family=["attributes","same_order"][family],
                             state=state,user=text,gold=gold))
    a,b=variants
    assert sum(x[k]!=y[k] for x,y in zip(a["state"]["订单明细"],b["state"]["订单明细"]) for k in x)==1
    # 两个候选各有一半左右机会成为用户真正想退的商品。
    wanted=rng.choice(matches)
    follow=deepcopy(b)
    follow.update(id=pair+"-follow",gold={"action":"select","item":wanted["明细"]},
                  continuation=[{"role":"assistant","content":ASK},
                                {"role":"user","content":("签收日期是"+wanted["签收"]+"，退这件。" if split=="train"
                                 else "我核对过快递记录了，要退的是"+wanted["签收"]+"收到的那个。")}])
    return [a,b,follow]


def main():
    rng=random.Random(120816)
    old=[ROOT/"hard100"/"dev100.jsonl",*[ROOT/"distill_v1"/(s+".jsonl") for s in ["train","guide","held"]]]
    prior=[c for p in old for c in records(p)]
    taken={int(r[k][1:]) for c in prior for r in c["state"]["订单明细"] for k in ("明细","订单")}
    ids=rng.sample(sorted(set(range(1000,10000))-taken),9*(240+48))
    previous_text={c["user"] for c in prior}
    manifest={}
    for split,num in [("train",240),("test",48)]:
        rows=[]
        for i in range(num):
            rows.extend(group(split,i,ids[-9:],rng))
            del ids[-9:]
        texts={c["user"] for c in rows}
        assert not(previous_text & texts)
        previous_text.update(texts)
        path=HERE/(split+".jsonl")
        path.write_bytes("".join(json.dumps(c,ensure_ascii=False)+"\n" for c in rows).encode())
        manifest[split]=dict(pairs=num,rows=len(rows),sha256=fingerprint(path))
    (HERE/"manifest.json").write_text(json.dumps(manifest,indent=2),"utf-8")
    print(manifest)


if __name__=="__main__":
    main()
