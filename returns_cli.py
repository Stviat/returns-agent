"""两副耳机的交互演示，当前用户固定为模拟用户小林。"""
import argparse
from pathlib import Path

from demo import ITEMS
from policy import next_action
from return_store import ReturnStore


def display(task):
    if task.cancelled:
        print("任务已取消。" + (f"原申请 {task.application.number} 已撤销。" if task.application else ""))
        return
    if task.application:
        print(f"已提交 {task.application.item_id}，申请号 {task.application.number}")
        print("如需撤销，请输入「撤销 申请号」。")
        return
    action, field = next_action(task.candidates, {"delivered_on"})
    if (action, field) == ("ask", "place"):
        print("两副都是黑色耳机。日期记不清了，可以按收货地点选：学校 / 家")
        return
    if action == "check_eligibility":
        item = task.candidates[0]
        print(f"当前选择 {item.item_id}，{item.delivered_on}送到{item.place}，版本 {task.version}。")
        print(f"业务日 {task.today()}，退货截止日 {item.deadline or '待核实'}。")
        if task.confirmed:
            print("你已确认。输入「提交」建单，也可以先改选地点。")
        else:
            print("输入「确认」授权退这件商品，或输入另一个地点改选。")
        return
    print("当前候选：" + "、".join(i.item_id for i in task.candidates))


def interact(store, task_id):
    print(f"任务编号 {task_id}")
    print("可输入：学校、家、确认、提交、取消、撤销 申请号、状态、退出")
    while True:
        shown = store.read_task(task_id)
        display(shown)
        try:
            command = input("> ").strip()
        except EOFError:
            command = "退出"
        try:
            if command == "退出":
                print(f"已保存任务。下次启动时使用同一数据库并加上 --resume {task_id}")
                return
            if command in ("学校", "家"):
                store.update(task_id, "place", command, expected_version=shown.version)
            elif command == "取消":
                store.cancel(task_id, shown.version)
            elif command.startswith("撤销 "):
                store.cancel(task_id, shown.version, command[3:].strip())
            elif command == "确认":
                if shown.application:
                    continue
                selection = shown.selection
                checked = store.check(task_id)
                if checked != selection:
                    raise ValueError("商品选择已更新，请查看当前商品后再确认")
                store.confirm(selection)
            elif command == "提交":
                selection, key = store.confirmed_request(task_id)
                if selection != shown.confirmed:
                    raise ValueError("确认记录已更新，请查看当前商品后再提交")
                store.submit(selection, key)
            elif command != "状态":
                print("请输入上面列出的操作。")
        except ValueError as error:
            print(error)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path.home() / "returns-agent-demo.sqlite3")
    parser.add_argument("--resume", metavar="TASK_ID", help="恢复指定的演示任务")
    args = parser.parse_args()
    store = ReturnStore(args.db, user_id="lin")
    task_id = args.resume or store.create(ITEMS)
    try:
        interact(store, task_id)
    except ValueError as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
