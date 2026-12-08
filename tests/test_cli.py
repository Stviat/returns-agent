import os
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory


class CommandLine(unittest.TestCase):
    def test_change_confirm_resume_and_retry(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "test.sqlite3"
            command = [sys.executable, "-B", str(Path(__file__).resolve().parents[1] / "returns_cli.py"),
                       "--db", str(path)]

            def run(commands, *extra):
                return subprocess.run(command + list(extra), input=commands, encoding="utf-8",
                                      capture_output=True, check=True,
                                      env={**os.environ, "PYTHONIOENCODING": "utf-8"}).stdout

            output = run("学校\n确认\n家\n提交\n退出\n")
            self.assertIn("当前选择 I2", output)
            self.assertIn("当前选择尚未确认", output)
            with closing(sqlite3.connect(path)) as db:
                task_id, = db.execute("SELECT task_id FROM tasks").fetchone()
                self.assertEqual(db.execute("SELECT count(*) FROM applications").fetchone(), (0,))
            run("确认\n提交\n退出\n", "--resume", task_id)
            with closing(sqlite3.connect(path)) as db:
                item_id, number = db.execute("SELECT item_id,number FROM applications").fetchone()
                self.assertEqual(item_id, "I2")
            output = run("提交\n退出\n", "--resume", task_id)
            self.assertIn(number, output)
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("SELECT number FROM applications").fetchall(), [(number,)])
            output = run(f"撤销 {number}\n退出\n", "--resume", task_id)
            self.assertIn(f"原申请 {number} 已撤销", output)
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("SELECT number,withdrawn FROM applications").fetchall(),
                                 [(number, 1)])
