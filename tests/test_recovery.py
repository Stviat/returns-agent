import sqlite3
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from demo import ITEMS
from return_store import ReturnStore


class Recovery(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "returns.db"
        self.store = ReturnStore(self.path, user_id="lin")
        self.task = self.store.create(ITEMS)
        self.store.update(self.task, "place", "学校")
        self.old = self.store.check(self.task)
        self.old_key = self.store.confirm(self.old)
        self.store.update(self.task, "place", "家")

    def confirm_home(self):
        selection = self.store.check(self.task)
        return selection, self.store.confirm(selection)

    def rows(self, sql):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(sql).fetchall()

    def test_stale_request(self):
        with self.assertRaises(ValueError):
            self.store.submit(self.old, self.old_key)
        with self.assertRaises(ValueError):
            ReturnStore(self.path, user_id="lin").confirmed_request(self.task)
        self.assertEqual(self.rows("SELECT * FROM applications"), [])

    def test_before_commit_rollback(self):
        selection, key = self.confirm_home()
        # 申请行已写入，在同一事务记录 submit 事件时制造故障。
        self.rows("""CREATE TRIGGER fail_once BEFORE INSERT ON events
                     WHEN NEW.kind='submit' BEGIN SELECT RAISE(ABORT,'injected'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "injected"):
            self.store.submit(selection, key)
        self.assertEqual(self.rows("SELECT * FROM applications"), [])
        self.assertEqual(self.rows("SELECT seq FROM events WHERE kind='submit'"), [])
        self.rows("DROP TRIGGER fail_once")
        self.store.submit(selection, key)
        self.assertEqual(self.rows("SELECT item_id FROM applications"), [("I2",)])

    def test_process_exit_after_commit(self):
        self.confirm_home()
        # 独立进程已提交就退出。调用方只知道任务编号，没有收到申请号。
        worker = ("import sys\nfrom return_store import ReturnStore\n"
                  "store = ReturnStore(sys.argv[1], user_id='lin')\n"
                  "store.submit(*store.confirmed_request(sys.argv[2]))\n")
        run = subprocess.run([sys.executable, "-B", "-c", worker, str(self.path), self.task],
                             cwd=Path(__file__).resolve().parents[1], capture_output=True, check=True)
        self.assertEqual(run.stdout, b"")
        before = self.rows("SELECT item_id,number FROM applications")
        self.assertEqual([item for item, _ in before], ["I2"])
        reopened = ReturnStore(self.path, user_id="lin")
        result = reopened.submit(*reopened.confirmed_request(self.task))
        self.assertEqual(before, [(result.item_id, result.number)])
        self.assertEqual(self.rows("SELECT item_id,number FROM applications"), before)
        self.assertEqual([kind for kind, in self.rows("SELECT kind FROM events ORDER BY seq")],
                         ["update", "check", "confirm", "update", "check", "confirm", "submit"])

    def test_double_click_and_conflicts(self):
        selection, key = self.confirm_home()
        with ThreadPoolExecutor(max_workers=2) as pool:
            requests = [pool.submit(self.store.submit, selection, key) for _ in range(2)]
            self.assertEqual(requests[0].result(), requests[1].result())
        with self.assertRaises(ValueError):
            self.store.submit(self.old, key)
        with self.assertRaises(ValueError):
            self.store.submit(selection, "another-key")
        with self.assertRaises(ValueError):
            self.store.update(self.task, "place", "学校")
        self.assertEqual(self.rows("SELECT item_id FROM applications"), [("I2",)])

    def test_only_owner_can_recover(self):
        selection, key = self.confirm_home()
        zhou = ReturnStore(self.path, user_id="zhou")
        with self.assertRaisesRegex(ValueError, "^任务不存在$"):
            zhou.confirmed_request(self.task)
        self.assertEqual(self.store.confirmed_request(self.task), (selection, key))
        result = self.store.submit(selection, key)
        with self.assertRaisesRegex(ValueError, "^任务不存在$"):
            zhou.submit(selection, key)
        self.assertEqual(self.store.submit(selection, key), result)
        self.assertEqual(self.rows("SELECT number FROM applications"), [(result.number,)])

    def test_legacy_task_requires_known_owner(self):
        legacy = self.path.with_name("legacy.db")
        with closing(sqlite3.connect(legacy)) as db, db:
            db.execute("CREATE TABLE tasks(task_id TEXT PRIMARY KEY,items TEXT NOT NULL)")
            db.execute("INSERT INTO tasks VALUES('legacy','[]')")
        store = ReturnStore(legacy, user_id="lin")
        with self.assertRaisesRegex(ValueError, "^任务不存在$"):
            store.confirmed_request("legacy")
        with closing(sqlite3.connect(legacy)) as db:
            self.assertEqual(db.execute("SELECT items,owner_id FROM tasks").fetchall(), [("[]", None)])
