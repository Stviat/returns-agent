"""用冻结的推理记录和空 SQLite 库重新执行四组退货任务。"""
import asyncio
import importlib.util
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from blind_pairs import CASES, HERE, ROOT, trial
from common import digest, inference
import candidate_tool
import multi_orders

RESULTS = HERE / "results"
FRESH = HERE / "blind_pairs_v2.json"
BINDINGS = ("answer_question", "direct_item_request", "extraction_messages", "lookup_item_request",
            "legacy_result", "numbered_operation", "resolve")


def load_baseline():
    source = HERE / "blind_v1_source/candidate_tool.py"
    spec = importlib.util.spec_from_file_location("frozen_candidate_tool", source)
    baseline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(baseline)
    return baseline


def comparable(row):
    # 每次回放都有新的申请号；trial 在本次执行内部核对重试同号。
    return {**row, "receipts": len(row["receipts"])}


async def replay(label, cases, out, record, module, checkpoint):
    if json.loads((out / "checkpoint.json").read_text("utf-8")) != checkpoint:
        raise ValueError("模型指纹不一致")
    expected = json.loads((out / record).read_text("utf-8"))
    bindings = {name: getattr(module, name) for name in BINDINGS}
    measured = []
    with inference(out, None) as ask, patch.multiple(multi_orders, **bindings), patch.object(
            candidate_tool, "changes_selection", module.changes_selection):
        for pair in json.loads(cases.read_text("utf-8")):
            for arm in ("unique", "double"):
                with TemporaryDirectory() as folder:
                    measured.append(await trial(pair, arm, Path(folder) / "case.db", ask))
    def ordered(rows):
        return sorted((comparable(row) for row in rows), key=lambda row: (row["pair"], row["arm"]))
    if ordered(expected) != ordered(measured):
        raise ValueError(f"{label}逐笔结果与原始记录不同")
    print(f"{label}  {sum(r['success'] for r in measured)}/{len(measured)}")


async def main():
    lock = json.loads((HERE / "public-replay-lock.json").read_text("utf-8"))
    for name, expected in lock["files"].items():
        if digest(ROOT / name) != expected:
            raise ValueError("回放输入已改变 " + name)
    old = load_baseline()
    original = RESULTS / "blind-pairs-v1"
    updated = RESULTS / "paired-repair-v2"
    groups = [
        ("原题修复前", CASES, original, "tasks.json", old),
        ("原题修复后", CASES, updated, "regression.json", candidate_tool),
        ("新订单修复前", FRESH, updated, "fresh-before.json", old),
        ("新订单修复后", FRESH, updated, "fresh-after.json", candidate_tool),
    ]
    with patch.dict(os.environ, RETURNS_DEMO_DATE="2029-04-16"), patch("multi_orders.model_name", return_value="paired"):
        for group in groups:
            await replay(*group, lock["checkpoint"])


if __name__ == "__main__":
    asyncio.run(main())
