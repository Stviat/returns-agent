"""在终端展示保留的 L40 推理、API 返回和 SQLite 验收记录。"""
import json
from pathlib import Path

RESULTS = Path(__file__).resolve().parent / "final_eval" / "results" / "paired-repair-v2"


def show(version, pair, arm):
    rows = json.loads((RESULTS / f"fresh-{version}.json").read_text("utf-8"))
    row = next(r for r in rows if r["pair"] == pair and r["arm"] == arm)
    print()
    print("修复前" if version == "before" else "修复后", "｜", "唯一匹配" if arm == "unique" else "双匹配")
    for turn in row["turns"]:
        reply = turn["reply"]
        print("用户　", turn["user"])
        for raw in turn["model_outputs"]:
            print("模型原始输出　", raw)
        if "filters" in reply:
            print("工具核对　", json.dumps(reply["filters"], ensure_ascii=False), "→", reply.get("candidates", []))
        print("助手　", reply["action"], reply.get("item",""), reply["meaning"])
    if row["probes"]:
        print("旧确认提交 / 新件确认前提交　", row["probes"]["old"], "/", row["probes"]["before_confirm"])
    print("库中申请（明细，申请号）　", list(zip(row["submitted"], row["receipts"])))
    if row.get("retry_same_number"):
        print("同键重试已核对，返回原申请号。")
    if not row["success"]:
        print("任务在此停止　", row["failure"])


if __name__ == "__main__":
    print("L40 真实记录回看 · 固定 Qwen3-1.7B + 成对 SFT · 模拟订单")
    print("案例一　同一句退收音机，改变第二件的签收日期")
    show("before", 41, "double")
    show("after", 41, "unique")
    show("after", 41, "double")
    print("\n案例二　红色保鲜盒仍被当成资格咨询")
    show("after", 45, "double")
