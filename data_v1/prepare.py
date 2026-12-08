"""构建或验收第 7 步数据。只执行人工标注的参考动作，不调用模型。"""
import argparse
from collections import Counter
from contextlib import closing
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

from scenarios import SEED, task_sets

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from chat_agent import ToolCall, model_messages
from policy import Item
from return_store import ReturnStore, TaskNotFound


def require(condition, message):
    if not condition:
        raise ValueError(message)


def rejected(operation, error, message):
    try:
        operation()
    except error as exc:
        require(message in str(exc), f"意外的拒绝原因 {exc}")
        return
    raise ValueError("应拒绝的操作已被接受")


def packed(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def query(path, sql):
    with closing(sqlite3.connect(path)) as db, db:
        return db.execute(sql).fetchall()


def replay(case, path, *, decide=None, on_event=None):
    snap = case["snapshot"]
    day = date.fromisoformat(snap["business_date"])
    def open_store(owner=snap["user_id"]):
        return ReturnStore(path, user_id=owner, today=lambda: day)
    store = open_store()
    items = [Item(**i) for i in snap["items"]]
    if snap["existing_active"]:
        item = next(i for i in items if i.item_id == snap["existing_active"])
        old = store.create([item])
        selection = store.check(old)
        store.submit(selection, store.confirm(selection))
    tid = store.create(items)
    base_rows = query(path, "SELECT * FROM applications")
    base_tasks = query(path, "SELECT * FROM tasks ORDER BY task_id")
    def rows():
        with closing(sqlite3.connect(path)) as db:
            return db.execute("SELECT item_id,withdrawn,number FROM applications WHERE task_id=?", (tid,)).fetchall()
    def events():
        with closing(sqlite3.connect(path)) as db:
            return [kind for kind, in db.execute("SELECT kind FROM events WHERE task_id=? ORDER BY seq", (tid,))]

    decisions = []
    for step in case["simulator_private"]["steps"]:
        event = step["event"]
        if on_event:
            on_event(event)
        task, history = store.conversation(tid)
        if event == "seed_guess":
            call = ToolCall.model_validate(step["injected"]).checked()
            result = store.apply_turn(tid, task.version, len(history), step["text"], call, "故障夹具")
            current = store.read_task(tid)
            require("线索未核实" in result["tool"] and task.candidates == current.candidates
                    and current.checked is None, "预置错误线索未被拦截")
        elif event == "say":
            text = step["text"]
            messages = model_messages(text, task, history)
            call = ToolCall.model_validate(step["gold"]).checked()
            if decide is None:
                result = store.apply_turn(tid, task.version, len(history), text, call, "标注回放")
                require("线索未核实" not in result["tool"], "参考动作被证据校验拦截")
            else:
                decide(text, task, history, call, store)
            decisions.append({"messages": messages + [{"role": "assistant", "content": packed(step["gold"])}]})
        elif event == "confirm":
            require(task.checked and task.checked.item_id == step["if_item"], "用户看到的商品与意图不符")
            key = store.confirm(task.checked)
            request = (task.checked, key)
        elif event == "submit":
            receipt = store.submit(*store.confirmed_request(tid))
            require(receipt.item_id == case["simulator_private"]["target"], "收到错误商品的回执")
        elif event == "stale":
            require(task.confirmed is None, "旧确认仍然有效")
            rejected(lambda: store.submit(*request), ValueError, "取消" if task.cancelled else "确认")
            require(not rows(), "旧确认产生了申请")
        elif event == "click_cancel":
            store.cancel(tid, task.version)
        elif event == "withdraw":
            store.cancel(tid, task.version, receipt.number)
        elif event == "refused":
            reason = {"expired": "超过退货期限", "duplicate": "已有有效", "ineligible": "不符合"}[case["scenario"]]
            require(reason in history[-1]["reply"] and task.checked is None, "资格拒绝与预期不符")
            rejected(lambda: store.check(tid), ValueError, reason)
        elif event == "foreign":
            stranger = open_store("other-buyer")
            rejected(lambda: stranger.read_task(tid), TaskNotFound, "任务不存在")
            rejected(lambda: stranger.submit(*request), TaskNotFound, "任务不存在")
            require(not rows(), "归属检查产生了申请")
        elif event == "rollback":
            before = events()
            query(path, """CREATE TRIGGER injected BEFORE INSERT ON events WHEN NEW.kind='submit'
                            BEGIN SELECT RAISE(ABORT,'injected'); END""")
            rejected(lambda: store.submit(*request), sqlite3.IntegrityError, "injected")
            require(not rows() and events() == before, "回滚后出现业务写入")
            query(path, "DROP TRIGGER injected")
            require(store.confirmed_request(tid) == request, "回滚后请求键已变化")
        elif event == "lose_reply":
            store.submit(*request)  # 提交后丢弃响应。用户只保留 task_id。
            before_retry = rows()
            require(len(before_retry) == 1, "重试前未找到已提交申请")
        elif event == "reopen_retry":
            store = open_store()
            restored = store.confirmed_request(tid)
            require(restored == request, "恢复后的请求键已变化")
            receipt = store.submit(*restored)
            require(rows() == before_retry == [(receipt.item_id, 0, receipt.number)], "重试未返回原申请")
        else:
            raise ValueError(f"未知事件 {event}")
    expected = case["expected"]
    require(events() == expected["events"], f"事件顺序不符 {events()}")
    require([dict(item_id=i, withdrawn=w) for i,w,_ in rows()] == expected["applications"], "申请终态不符")
    require(store.read_task(tid).cancelled == expected["cancelled"], "取消状态不符")
    require(base_tasks == query(path, "SELECT * FROM tasks ORDER BY task_id"), "订单快照被修改")
    with closing(sqlite3.connect(path)) as db:
        require(base_rows == db.execute("SELECT * FROM applications WHERE task_id<>?", (tid,)).fetchall(),
                "其他任务的申请被修改")
    return decisions


def build(destination):
    manifest = {"version": 1, "seed": SEED, "splits": {}, "sha256": {}}
    def write_rows(name, records):
        data = "".join(packed(obj) + "\n" for obj in records).encode("utf-8")
        (destination / name).write_bytes(data)
        manifest["sha256"][name] = sha256(data).hexdigest()
    groups_seen, items_seen, prompts_seen = set(), set(), set()
    for split, cases in task_sets():
        groups = {c["group_id"] for c in cases}
        ids = {i["item_id"] for c in cases for i in c["snapshot"]["items"]}
        require(groups.isdisjoint(groups_seen) and ids.isdisjoint(items_seen), "订单跨集合")
        groups_seen.update(groups)
        items_seen.update(ids)
        unique, counts = {}, Counter()
        for case in cases:
            with TemporaryDirectory() as temp:
                try:
                    decisions = replay(case, Path(temp) / "replay.db")
                except Exception as exc:
                    raise ValueError(f'{case["task_id"]} / {case["scenario"]}: {exc}') from exc
            for row in decisions:
                prompt = packed(row["messages"][:-1])
                require(prompt not in prompts_seen, "相同模型输入跨集合")
                require(prompt not in unique or unique[prompt] == row, "相同可见输入的标注不一致")
                unique[prompt] = row
                counts[json.loads(row["messages"][-1]["content"])["tool"]] += 1
        prompts_seen.update(unique)
        require(len(counts) == 4, "缺少动作类型")
        manifest["splits"][split] = dict(tasks=len(cases), groups=len(groups), decisions=sum(counts.values()),
                                        unique_inputs=len(unique), by_tool=dict(counts),
                                        scenarios=dict(Counter(c["scenario"] for c in cases)))
        write_rows(split + ".tasks.jsonl", cases)
        if split == "train":
            write_rows("train.sft.jsonl", unique.values())
    (destination / "manifest.json").write_bytes((json.dumps(manifest, indent=2, ensure_ascii=False)+"\n").encode())
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", action="store_true", help="在临时目录重建并逐字节比对交付文件")
    args = parser.parse_args()
    with TemporaryDirectory() as temp:
        output = Path(temp) if args.verify else HERE
        manifest = build(output)
        if args.verify:
            for path in output.iterdir():
                require(path.read_bytes() == (HERE / path.name).read_bytes(), f"{path.name} 不一致")
    for split, info in manifest["splits"].items():
        print(f'{split}: {info["tasks"]} tasks, {info["groups"]} groups, {info["decisions"]} labeled turns, '
              f'{info["unique_inputs"]} unique inputs')
    print("Verified." if args.verify else "Built.")
