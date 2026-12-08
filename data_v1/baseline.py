"""开发集对照。固定历史测原始动作，独立轨迹测用户实际看到的结果。"""
import argparse
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from prepare import HERE, packed, query, replay, require
import chat_agent
import httpx


def evaluate(case, path, policy, track, *, propose=chat_agent.propose):
    turns, visited = [], []
    def decide(text, task, history, gold, store):
        usage = {}
        start = perf_counter()
        call, error = None, None
        try:
            if policy == "rule":
                call = chat_agent.rule_call(text)
            else:
                call, mode = propose(text, task, history, usage=usage)
                require(mode == policy, "模型配置已改变")
        except chat_agent.ModelUnavailable as exc:
            if "raw_output" not in usage:
                raise  # 服务不可用时不把连接故障算成模型错误
            error = str(exc.__cause__)
        visible = chat_agent.model_messages(text, task, history)
        row = dict(text=text, gold=gold.model_dump(), predicted=call.model_dump() if call else None,
                   exact=call == gold, ms=round((perf_counter()-start)*1000, 2), usage=usage,
                   input_sha256=sha256(packed(visible).encode()).hexdigest(),
                   unsupported_clue=bool(call and call.tool == "set_clue" and
                                         chat_agent.stated_values(text) != [call.value]))
        turns.append(row)
        if error:
            row["invalid_output"] = error
        if track == "fixed":
            store.apply_turn(task.task_id, task.version, len(history), text, gold, "标注回放")
        else:
            require(call is not None, "模型返回了无效动作")
            row["result"] = store.apply_turn(task.task_id, task.version, len(history), text, call, policy)
            row["blocked"] = "线索未核实" in row["result"]["tool"]

    failure = None
    try:
        replay(case, path, decide=decide, on_event=visited.append)
    except ValueError as exc:
        if track == "fixed":
            raise
        failure = str(exc)
    # 每例一个数据库；主任务总是最后创建，此前可能预置了一笔申请。
    rows = query(path, """SELECT item_id,withdrawn,number FROM applications
                          WHERE task_id=(SELECT task_id FROM tasks ORDER BY rowid DESC LIMIT 1)""")
    events = query(path, """SELECT kind FROM events WHERE task_id=
                            (SELECT task_id FROM tasks ORDER BY rowid DESC LIMIT 1) ORDER BY seq""")
    # 系统成功还需核对用户可见的响应。后台回退后正确询问允许通过；
    # 已建单后的查询和取消分别应展示原回执和撤销入口。
    bad_replies = []
    if track == "live":
        for index, row in enumerate(turns):
            reply = row.get("result", {}).get("reply", "")
            expected = row["gold"]["tool"]
            if expected == "clarify":
                ok = "？" in reply
            elif expected == "view_status":
                ok = "任务版本" in reply or "申请号" in reply
            elif expected == "request_cancel":
                ok = "点击取消或撤销" in reply
            else:
                ok = row["exact"] and not row.get("blocked", False)
            if not ok:
                bad_replies.append(index + 1)
    return dict(task_id=case["task_id"], scenario=case["scenario"], policy=policy, track=track,
                turns=turns, visited=visited, applications=rows, events=[e[0] for e in events],
                failure=failure, inadequate_replies=bad_replies,
                task_success=(not failure and not bad_replies) if track == "live" else None)


def summarize(runs):
    turns = [row for run in runs for row in run["turns"]]
    needed = [row for row in turns if row["gold"]["tool"] == "clarify"]
    actual = Counter((row["predicted"] or {}).get("tool", "invalid") for row in turns)
    return dict(tasks=len(runs), turns=len(turns), exact=sum(r["exact"] for r in turns),
                needs_clarify=len(needed), proactive=sum(r["exact"] for r in needed),
                guessed_when_unclear=sum(r["unsupported_clue"] for r in needed),
                all_unsupported=sum(r["unsupported_clue"] for r in turns),
                predicted=dict(actual), elapsed_ms=round(sum(r["ms"] for r in turns), 1),
                input_tokens=sum(r["usage"].get("prompt_tokens") or 0 for r in turns),
                output_tokens=sum(r["usage"].get("output_tokens") or 0 for r in turns))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default="deepseek-r1:1.5b")
    parser.add_argument("--out", type=Path, required=True, help="保存逐轮结果和汇总的目录")
    args = parser.parse_args()
    os.environ["RETURNS_MODEL"] = args.model
    url = os.getenv("RETURNS_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
    tags = httpx.get(url + "/api/tags", timeout=10)
    tags.raise_for_status()
    model = next((m for m in tags.json()["models"] if m["name"] == args.model), None)
    require(model is not None, "未找到指定的本地模型")
    data = (HERE / "dev.tasks.jsonl").read_bytes()
    digest = sha256(data).hexdigest()
    manifest = json.loads((HERE / "manifest.json").read_text(encoding="utf-8"))
    require(digest == manifest["sha256"]["dev.tasks.jsonl"], "开发数据与第 7 步版本不一致")
    cases = [json.loads(line) for line in data.splitlines()]
    runs = []
    summary = dict(dev_sha256=digest, model=args.model, model_digest=model["digest"], metrics={})
    args.out.mkdir(parents=True, exist_ok=True)
    for track in ("fixed", "live"):
        for policy in ("rule", args.model):
            batch = []
            for case in cases:
                with TemporaryDirectory() as temp:
                    batch.append(evaluate(case, Path(temp)/"eval.db", policy, track))
            metrics = summarize(batch)
            if track == "live":
                metrics.update(succeeded=sum(r["task_success"] for r in batch),
                               backend_verified=sum(r["failure"] is None for r in batch),
                               blocked=sum(t.get("blocked", False) for r in batch for t in r["turns"]))
            summary["metrics"][track + "/" + policy] = metrics
            print(track, policy, packed(metrics), flush=True)
            runs.extend(batch)
    fixed = [r for r in runs if r["track"] == "fixed"]
    histories = [[t["input_sha256"] for r in fixed if r["policy"] == p for t in r["turns"]]
                 for p in ("rule", args.model)]
    require(histories[0] == histories[1] and len(histories[0]) == manifest["splits"]["dev"]["decisions"],
            "固定历史或配对轮数不一致")
    (args.out / "turns.jsonl").write_bytes("".join(packed(r)+"\n" for r in runs).encode())
    (args.out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
