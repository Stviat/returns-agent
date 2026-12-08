"""演示提交成功、响应丢失后，重新连接 SQLite 查回原申请。"""
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from demo import ITEMS
from return_store import ReturnStore


def main():
    with TemporaryDirectory() as directory:
        path = Path(directory) / "returns.db"
        store = ReturnStore(path, user_id="lin")
        task_id = store.create(ITEMS)
        store.update(task_id, "place", "学校")
        old = store.check(task_id)
        store.confirm(old)
        store.update(task_id, "place", "家")
        current = store.check(task_id)
        key = store.confirm(current)

        # 模拟服务端成功执行，但调用方没收到返回值。
        store.submit(current, key)
        print("模拟响应丢失，用户还没有看到申请号。")
        with closing(sqlite3.connect(path)) as db:
            print("重试前数据库中的申请：", db.execute(
                "SELECT item_id,number FROM applications").fetchall())

        reopened = ReturnStore(path, user_id="lin")
        selection, saved_key = reopened.confirmed_request(task_id)
        recovered = reopened.submit(selection, saved_key)
        print("恢复后返回的申请号：", recovered.number)
        with closing(sqlite3.connect(path)) as db:
            print("重试后申请条数：", db.execute("SELECT count(*) FROM applications").fetchone()[0])


if __name__ == "__main__":
    main()
