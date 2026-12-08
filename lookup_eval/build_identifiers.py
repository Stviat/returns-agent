"""训练之外的编号验收题。相同的商品可被要求办理，也可只被询问资格。"""
import json
import random

from build import HERE, fresh


def main():
    rng=random.Random(126190)
    rows=[]
    for i in range(8):
        base=fresh(i*4,rng)
        state=base["state"]
        target=next(r for r in state["订单明细"] if r["明细"]==base["gold"]["item"])
        order,item,product=target["订单"],target["明细"],target["商品"]
        wrong_order=next(r["订单"] for r in state["订单明细"] if r["订单"]!=order)
        locator=[item,f"订单{order}里的{product}"][i%2]
        cases=[
            ("apply",f"我决定退{locator}，请帮我办理。","select"),
            ("ask",f"我只想知道{locator}还能不能退，暂时不申请。","eligible"),
            ("conditional",f"我有点想退{locator}，但先只查退货资格。","eligible"),
            ("both",f"我要退订单{order}里面这条明细{item}。","select"),
            ("conflict",f"请办理订单{wrong_order}内明细{item}的退货，两项都要对上。","clarify"),
            ("absent",f"我要退明细L9{item[1:]}，请按这个号码找。","clarify"),
        ]
        for family,user,action in cases:
            rows.append(dict(id=f"id-{i}-{family}",family=family,user=user,state=state,
                             gold={"action":action,"item":"" if action=="clarify" else item}))
    (HERE/"identifiers.jsonl").write_bytes("".join(json.dumps(r,ensure_ascii=False)+"\n" for r in rows).encode())


if __name__=="__main__":
    main()
