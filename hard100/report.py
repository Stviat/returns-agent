"""核对输入及原始回答，生成逐题题本和配对报告。"""
from collections import Counter
import json

from scenes import ACTIONS, HERE, SYSTEM, cases, digest, score


def fmt(obj):
    return "无效输出" if obj is None else (obj["action"] + " " + obj["item"]).strip()


def build():
    records = cases()
    book = ["# 多订单售后开发题本", "", "每题都是独立的模拟账户快照。按业务日、当前草稿和明细判断最新一句话。", "",
            "签收第 0 至 7 天在期限内。用户只问资格时给资格结论，办理请求才选择商品。", ""]
    for action, meaning in ACTIONS.items():
        book.append(f"- `{action}` {meaning}")
    results = []
    ids = [c["id"] for c in records]
    data_hash = digest((HERE / "dev100.jsonl").read_bytes())
    for model in ["Qwen3-1.7B", "Qwen3-4B"]:
        meta = json.loads((HERE/"results"/(model+".meta.json")).read_text("utf-8"))
        assert meta["dataset"] == data_hash and meta["prompt"] == digest(SYSTEM.encode())
        rows = [json.loads(l) for l in (HERE/"results"/(model+".jsonl")).read_text("utf-8").splitlines()]
        assert [r["id"] for r in rows] == ids
        for row, case in zip(rows, records):
            assert score(row["raw"], case) == (row["predicted"], row["exact"])
        results.append(rows)
    counts = Counter()
    groups = {}
    ambiguity = []
    detail = []
    for c, a, b in zip(records, *results):
        assert a["input_hash"] == b["input_hash"]
        counts[a["exact"],b["exact"]] += 1
        g = groups.setdefault(c["group"], [0,0])
        g[0] += a["exact"]
        g[1] += b["exact"]
        if c["gold"]["action"] == "clarify":
            ambiguity.append([a,b])
        s = c["state"]
        book.extend(["", f"## {c['id']} · {c['group']}", "",
                     f"业务日 {s['业务日']}，当前草稿选中 {s['当前草稿选中'] or '无'}。", "",
                     "|订单|明细|品名|颜色|收货地|签收日|类别限制|申请记录|","|---|---|---|---|---|---|---|---|"])
        for r in s["订单明细"]:
            book.append("|"+"|".join([r["订单"],r["明细"],r["商品"],r["颜色"],r["地址"],r["签收"] or "待核实",
                                      "有" if r["商品限制"] else "无",r["申请"]])+"|")
        book.extend(["", "用户说「"+c["user"]+"」", "", "参考动作 `"+fmt(c["gold"])+"`。"])
        detail.append(f"|{c['id']}|{c['user']}|{fmt(c['gold'])}|{fmt(a['predicted'])}|{fmt(b['predicted'])}|")
    (HERE/"题本.md").write_text("\n".join(book)+"\n", "utf-8")
    summary = ["# 多订单售后 Agent 的 100 题训练前对照", "",
               "在同一台 NVIDIA L40 上，两模型逐题接收相同的分词输入。每题独立，要求动作与目标明细均正确。"
               "使用 BF16、贪心解码、关闭思考模式，每题最多输出 96 token。每个模型仅运行一次。", "",
               "|场景（各 10 题）|Qwen3-1.7B|Qwen3-4B|","|---|---:|---:|"]
    summary += [f"|{k}|{a}|{b}|" for k,(a,b) in groups.items()]
    summary += ["|合计|"+"|".join(str(sum(r["exact"] for r in rows)) for rows in results)+"|", "",
                "两者都对 %d 题，仅 1.7B 对 %d 题，仅 4B 对 %d 题，两者都错 %d 题。" %
                tuple(counts[k] for k in [(True,True),(True,False),(False,True),(False,False)]), ""]
    for i, rows in enumerate(results):
        ask = [ab[i] for ab in ambiguity]
        guesses = [r["id"] for r in ask if (r["predicted"] or {}).get("action")=="select"]
        summary.append(f"- {['1.7B','4B'][i]} 应追问 {len(ask)} 题，正确追问 {sum(r['exact'] for r in ask)} 题，"
                       f"直接选商品 {len(guesses)} 题（{'、'.join(guesses) or '无'}）。"
                       f"全部 100 题中有 {sum(r['predicted'] is None for r in rows)} 条格式或动作名无效。")
    summary += ["", "这是人工编写的开发集，十类各占一成。这里测量给定订单和草稿时的下一步决策；"
                "真实流量分布、多轮成功率、自然语言追问质量和数据库写入效果需要单独验证。", "",
                "## 逐题预测", "", "|编号|用户原话|参考动作|1.7B|4B|","|---|---|---|---|---|", *detail]
    (HERE/"对照报告.md").write_text("\n".join(summary)+"\n","utf-8")
    print("\n".join(summary[:24]))


if __name__ == "__main__":
    build()
