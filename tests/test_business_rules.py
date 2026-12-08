import json
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier

from demo import ITEMS
from return_store import ReturnStore, TaskNotFound


class BusinessRules(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "returns.sqlite3"
        self.day = date(2026, 12, 8)  # I1 截止日
        self.store = ReturnStore(self.db, user_id="lin", today=lambda: self.day)

    def prepare(self, store=None, place="学校"):
        store = store or self.store
        task = store.create(ITEMS)
        store.update(task, "place", place)
        choice = store.check(task)
        return choice, store.confirm(choice)

    def rows(self):
        with closing(sqlite3.connect(self.db)) as db:
            return db.execute("SELECT number,withdrawn FROM applications ORDER BY rowid").fetchall()

    def test_last_day_then_retry_after_deadline(self):
        request = self.prepare()
        result = self.store.submit(*request)
        self.day += timedelta(days=1)
        self.assertEqual(self.store.submit(*request), result)
        self.assertEqual(self.rows(), [(result.number, 0)])

    def test_confirmed_before_expiry_first_submit_after_expiry(self):
        choice, key = self.prepare()
        self.day += timedelta(days=1)
        self.assertEqual(self.store.read_task(choice.task_id).confirmed, choice)
        with self.assertRaisesRegex(ValueError, "超过退货期限"):
            self.store.submit(choice, key)
        with self.assertRaisesRegex(ValueError, "超过退货期限"):
            self.store.check(choice.task_id)
        self.assertEqual(self.rows(), [])

    def test_not_received_and_receipt_day(self):
        self.day = date(2026, 11, 30)
        with self.assertRaisesRegex(ValueError, "尚未签收"):
            self.prepare()
        self.day += timedelta(days=1)
        self.assertEqual(self.store.submit(*self.prepare()).item_id, "I1")

    def test_cancel_before_submission_and_restart(self):
        choice, key = self.prepare()
        stranger = ReturnStore(self.db, user_id="zhou")
        with self.assertRaises(TaskNotFound):
            stranger.cancel(choice.task_id, choice.version)
        with self.assertRaisesRegex(ValueError, "版本"):
            self.store.cancel(choice.task_id, 0)
        self.store.cancel(choice.task_id, choice.version)
        reopened = ReturnStore(self.db, user_id="lin")
        self.assertEqual(reopened.cancel(choice.task_id, choice.version), choice.version + 1)
        self.assertIsNone(reopened.read_task(choice.task_id).confirmed)
        with self.assertRaisesRegex(ValueError, "取消"):
            reopened.submit(choice, key)
        self.assertEqual(self.rows(), [])

    def test_withdraw_and_reapply(self):
        request = self.prepare()
        second = self.prepare()
        old = self.store.submit(*request)
        with self.assertRaisesRegex(ValueError, "已有有效"):
            self.store.submit(*second)
        choice, _ = request
        for number in [None, "wrong"]:
            with self.assertRaisesRegex(ValueError, "原申请号"):
                self.store.cancel(choice.task_id, choice.version, number)
        self.store.cancel(choice.task_id, choice.version, old.number)
        with self.assertRaisesRegex(ValueError, "取消"):
            self.store.submit(*request)
        new = self.store.submit(*second)
        self.assertNotEqual(old.number, new.number)
        self.assertEqual(self.rows(), [(old.number, 1), (new.number, 0)])

    def test_two_tasks_race_and_other_owner(self):
        requests = [self.prepare(), self.prepare()]
        barrier = Barrier(2)

        def send(request):
            barrier.wait(timeout=5)
            try:
                return self.store.submit(*request).item_id
            except ValueError as error:
                return str(error)

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(send, requests), ["I1", "这件商品已有有效退货申请"])
        other = ReturnStore(self.db, user_id="zhou", today=lambda: self.day)
        other.submit(*self.prepare(other))
        self.store.submit(*self.prepare(place="家"))
        self.assertEqual([state for _, state in self.rows()], [0, 0, 0])

    def test_withdraw_failure_rolls_back(self):
        choice, key = self.prepare()
        result = self.store.submit(choice, key)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("""CREATE TRIGGER fail_cancel BEFORE INSERT ON events WHEN NEW.kind='cancel'
                          BEGIN SELECT RAISE(ABORT,'cancel fault'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "cancel fault"):
            self.store.cancel(choice.task_id, choice.version, result.number)
        self.assertFalse(self.store.read_task(choice.task_id).cancelled)
        self.assertEqual(self.rows(), [(result.number, 0)])

    def test_pre_upgrade_application_remains_recoverable(self):
        request = self.prepare()
        original = self.store.submit(*request)
        with closing(sqlite3.connect(self.db)) as db, db:
            task_id = request[0].task_id
            items = json.loads(db.execute("SELECT items FROM tasks WHERE task_id=?", (task_id,)).fetchone()[0])
            for item in items:
                item.pop("received_date")
            db.execute("UPDATE tasks SET items=? WHERE task_id=?", (json.dumps(items), task_id))
            db.execute("DROP TRIGGER prevent_duplicate_return")
            db.execute("DROP INDEX active_item")
            db.execute("ALTER TABLE applications RENAME TO step5_apps")
            db.execute("""CREATE TABLE applications(task_id TEXT PRIMARY KEY REFERENCES tasks,
                       version INTEGER NOT NULL,item_id TEXT NOT NULL,request_key TEXT NOT NULL UNIQUE,
                       number TEXT NOT NULL UNIQUE)""")
            db.execute("INSERT INTO applications SELECT task_id,version,item_id,request_key,number FROM step5_apps")
            db.execute("DROP TABLE step5_apps")
        migrated = ReturnStore(self.db, user_id="lin")
        self.assertEqual(migrated.submit(*request), original)
        with self.assertRaisesRegex(ValueError, "已有有效"):
            self.prepare(migrated)
        migrated.cancel(task_id, request[0].version, original.number)
        self.assertEqual(self.rows(), [(original.number, 1)])
