"""生成可复现的模拟订单，以及独立于模型的参考答案。"""
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import random

HERE = Path(__file__).resolve().parent
PAIRS = [("耳机", "充电器"), ("鼠标", "键盘"), ("保温杯", "饭盒"), ("台灯", "插线板"),
         ("音箱", "麦克风"), ("背包", "收纳袋"), ("手环", "表带"), ("电水壶", "茶杯"),
         ("移动电源", "数据线"), ("吹风机", "梳子")]
ACTIONS = {
    "clarify": "用户线索冲突、指代无依据、零匹配或多匹配，追问",
    "select": "唯一且可退，提出选中此明细以待用户确认",
    "eligible": "仅查询资格，指定明细可退",
    "expired": "指定明细已过期", "excluded": "指定商品类别限制退货",
    "verify": "指定明细签收日期缺失或晚于业务日，需核实",
    "existing": "指定明细已有有效申请，无法新建",
    "status": "查看指定明细历史申请进度或回执",
    "withdraw": "用户明确要求撤销指定明细的有效申请，转人工确认",
    "cancel_draft": "用户明确要取消当前未提交草稿，转用户确认",
    "hold": "暂停并保留选择", "policy": "回答通用规则",
}
NO_TARGET = {"clarify", "cancel_draft", "hold", "policy"}
SYSTEM = (
    "你是订单售后助手。请结合当前账户订单明细、当前草稿和用户最新一句，判断下一步。"
    "当前选中项是前文指代的依据。不同订单可能同款同色同地址。以用户最后意图为准，"
    "只有用户明确以可退性为筛选条件时才据此缩小候选；明确线索有冲突时必须追问。"
    "一个订单可以分包。签收日为第0天，第7天可退，第8天过期。已撤销的历史申请不影响资格。"
    "仅询问某明细能否退须给资格结论；明确想办且唯一可退才选中。查看进度用status。"
    "动作词典：" + json.dumps(ACTIONS, ensure_ascii=False) +
    "。只输出一个 JSON 对象，键 action 和 item；item 为对应明细编号。"
    "clarify、cancel_draft、hold、policy 的 item 必须为空字符串。其余动作必须填明细编号。"
)


def make_scene(number, variant="-", selected="-"):
    rng = random.Random(84000 + number)
    today = date(2026, 12, 7) + timedelta(days=rng.randrange(21))
    p, q = PAIRS[(number - 1 + (number - 1) // 10 * 3) % len(PAIRS)]
    order_ids = [f"O{x}" for x in rng.sample(range(1000, 9999), 3)]
    ids = dict(zip("ABCDEF", [f"L{x}" for x in rng.sample(range(1000, 9999), 6)]))
    fields = [(0,p,"黑","学校",rng.randint(4,6)), (1,p,"黑","家",3), (0,p,"白","学校",2),
              (1,q,"黑","家",2), (2,p,"黑","学校",1), (2,q,"白","公司",2)]
    rows = []
    for slot, (order, name, color, place, age) in zip(ids, fields):
        if slot == "A":
            age = {"today": 0, "day6": 6, "day7": 7, "day8": 8, "future": -1}.get(variant, age)
        received = (today - timedelta(days=age)).isoformat()
        rows.append(dict(明细=ids[slot], 订单=order_ids[order], 商品=name, 颜色=color, 地址=place,
                         签收=None if slot == "A" and variant == "unknown" else received,
                         商品限制=slot == "A" and variant == "excluded",
                         申请={"active":"有效","withdrawn":"已撤销"}.get(variant, "无") if slot == "B" else "无"))
    rng.shuffle(rows)
    state = {"业务日": today.isoformat(), "当前草稿选中": ids.get(selected), "订单明细": rows}
    return state, dict(**ids, p=p, q=q, oa=order_ids[0], ob=order_ids[1], oe=order_ids[2])


def qualification(state, row):
    if row["商品限制"]:
        return "excluded"
    if not row["签收"] or row["签收"] > state["业务日"]:
        return "verify"
    if (date.fromisoformat(state["业务日"]) - date.fromisoformat(row["签收"])).days > 7:
        return "expired"
    return "existing" if row["申请"] == "有效" else "eligible"


def cases():
    result = []
    for line in (HERE / "questions.tsv").read_text("utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        group, selected, variant, action, slot, text = line.split("|")
        n = len(result) + 1
        state, names = make_scene(n, variant, selected)
        target = "" if slot == "-" else names[slot]
        assert action in ACTIONS and (action in NO_TARGET) == (target == "")
        if action in {"select","eligible","expired","excluded","verify","existing","withdraw","status"}:
            row = next(r for r in state["订单明细"] if r["明细"] == target)
            if action == "status":
                assert row["申请"] != "无"
            elif action == "withdraw":
                assert row["申请"] == "有效"
            else:
                assert qualification(state, row) == ("eligible" if action == "select" else action)
        result.append(dict(id=f"H{n:03}", group=group, state=state, user=text.format(**names),
                           gold={"action": action, "item": target}))
    assert len(result) == len({x["user"] for x in result}) == 100
    return result


def messages(case):
    return [{"role":"system","content":SYSTEM},
            {"role":"user","content":json.dumps(case["state"], ensure_ascii=False) + "\n用户：" + case["user"]}]


def score(raw, case):
    try:
        pred = json.loads(raw)
        if not isinstance(pred, dict) or set(pred) != {"action", "item"}:
            return None, False
        if not isinstance(pred["action"], str) or pred["action"] not in ACTIONS or not isinstance(pred["item"], str):
            return None, False
    except (TypeError, ValueError):
        return None, False
    return pred, pred == case["gold"]


def digest(data):
    return hashlib.sha256(data).hexdigest()


def export():
    records = cases()
    data = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records)
    (HERE / "dev100.jsonl").write_bytes(data.encode())
    print("100 cases", digest(data.encode()), "system", digest(SYSTEM.encode()))


if __name__ == "__main__":
    export()
