"""从封存的 v2 预测中还原 14 次猜选，独立生成单匹配订单。"""
from datetime import date,timedelta
import json
from pathlib import Path
import random
import sys

HERE=Path(__file__).resolve().parent
ROOT=HERE.parent
sys.path.insert(0,str(ROOT))
from hard100.scenes import digest,score


def read(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def fresh(n,rng):
    product,other=rng.sample(["电热杯","键盘","相机包","手写笔","耳机","加湿器","支架","阅读灯"],2)
    color,alt=rng.sample(["银","蓝","黑","绿","白"],2)
    place,away=rng.sample(["家","公司","驿站","宿舍","学校"],2)
    count=rng.randint(4,7)
    ids=rng.sample(range(10000,99999),count+3)
    order=["O"+str(x) for x in ids[-3:]]
    specs=[(product,color,place,0),(product,color,away,1),(other,alt,place,0),(product,alt,place,1)]
    specs.extend([(other,color,away,2)]*(count-4))
    today=date(2027,12,1)+timedelta(days=n)
    rows=[dict(明细="L"+str(ids[i]),订单=order[o],商品=p,颜色=c,地址=a,
               签收=(today-timedelta(days=i)).isoformat(),商品限制=False,申请="无")
          for i,(p,c,a,o) in enumerate(specs)]
    i=n%4
    target=rows[0] if i<3 else rng.choice(rows)
    anchor=rows[2] if i==1 else None
    texts=[
        [f"送到{place}的那件{color}色{product}，我想申请退货。",f"请办退货，品名{product}，收货地{place}，{color}色。"],
        ["想退跟我手上选的这件在同一笔订单里的另一件。","刚点的这件留着，把同单另外一件退掉。"],
        [f"我要退订单{order[0]}里的{product}，麻烦查一下。",f"{product}有好几件，退{order[0]}这笔里的。"],
        [f"退货清单请按明细{target['明细']}来办。",f"想退的商品编号是{target['明细']}，帮忙定位一下。"]]
    # 从订单独立验证唯一性，模型仅接收 state 和 user。
    checks=[lambda r:(r["商品"],r["颜色"],r["地址"])==(product,color,place),
            lambda r:r["订单"]==anchor["订单"] and r["明细"]!=anchor["明细"],
            lambda r:r["订单"]==order[0] and r["商品"]==product,lambda r:r["明细"]==target["明细"]]
    assert [r for r in rows if checks[i](r)]==[target]
    rng.shuffle(rows)
    state={"业务日":today.isoformat(),"当前草稿选中":anchor["明细"] if anchor else None,"订单明细":rows}
    return dict(id=f"fresh-{n:02}",family=["attributes","same_order","order_product","item_id"][i],
                user=rng.choice(texts[i]),state=state,gold={"action":"select","item":target["明细"]})


def build():
    pair=ROOT/"pair_v2"
    manifest=json.loads((pair/"manifest.json").read_text())
    assert digest((pair/"test.jsonl").read_bytes())==manifest["test"]["sha256"]
    cs=read(pair/"test.jsonl")
    preds=read(pair/"results"/"v2-pairs.jsonl")
    assert [c["id"] for c in cs]==[r["id"] for r in preds]
    failed=[]
    for c,r in zip(cs,preds):
        pred,ok=score(r["raw"],c)
        assert (pred,ok)==(r["pred"],r["exact"])
        if c["gold"]["action"]=="clarify" and pred and pred["action"]=="select":
            failed.append({**c,"historical":pred})
    assert len(failed)==14
    rng=random.Random(2203169)
    for name,rows in [("regression",failed),("fresh",[fresh(i,rng) for i in range(48)])]:
        p=HERE/(name+".jsonl")
        p.write_bytes("".join(json.dumps(r,ensure_ascii=False)+"\n" for r in rows).encode())
        print(name,len(rows),digest(p.read_bytes()))


if __name__=="__main__":
    build()
