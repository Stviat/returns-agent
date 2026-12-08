"""每个 ReturnStore 绑定一个由调用端验证的用户身份。"""
import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict
from uuid import uuid4

from policy import Application, Item, ReturnTask, Selection, business_day


class TaskNotFound(ValueError):
    pass


class ReturnStore:
    def __init__(self, path, *, user_id, today=business_day):
        if not isinstance(user_id, str) or not user_id.strip():
            raise ValueError("需要有效的用户身份")
        self.user_id = user_id
        self.today = today
        self.path = path
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY, items TEXT NOT NULL, owner_id TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks,
                    kind TEXT NOT NULL, data TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS events_by_task ON events(task_id, seq);
                CREATE TABLE IF NOT EXISTS chat_turns (
                    task_id TEXT NOT NULL REFERENCES tasks, turn INTEGER NOT NULL,
                    message TEXT NOT NULL, reply TEXT NOT NULL, tool TEXT NOT NULL, mode TEXT NOT NULL,
                    PRIMARY KEY(task_id,turn)
                );
                CREATE TABLE IF NOT EXISTS preview_context (
                    task_id TEXT PRIMARY KEY REFERENCES tasks,
                    version INTEGER NOT NULL, turn TEXT NOT NULL, question TEXT
                );
                CREATE TABLE IF NOT EXISTS applications (
                    task_id TEXT PRIMARY KEY REFERENCES tasks, version INTEGER NOT NULL,
                    item_id TEXT NOT NULL, request_key TEXT NOT NULL UNIQUE,
                    number TEXT NOT NULL UNIQUE
                );
            """)
        with self._transaction() as db:
            if "card_item" not in {c["name"] for c in db.execute("PRAGMA table_info(preview_context)")}:
                db.execute("ALTER TABLE preview_context ADD COLUMN card_item TEXT")
            if "owner_id" not in {c["name"] for c in db.execute("PRAGMA table_info(tasks)")}:
                # 旧版没有归属记录。保留原数据，等待从可信来源补齐归属。
                db.execute("ALTER TABLE tasks ADD COLUMN owner_id TEXT")
            if "withdrawn" not in {c["name"] for c in db.execute("PRAGMA table_info(applications)")}:
                db.execute("ALTER TABLE applications ADD COLUMN withdrawn INTEGER NOT NULL DEFAULT 0")
            db.execute("CREATE INDEX IF NOT EXISTS active_item ON applications(item_id) WHERE withdrawn=0")
            # 归属以 tasks 为准。已有历史行参与检查，包括旧版产生的重复行。
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS prevent_duplicate_return BEFORE INSERT ON applications
                WHEN EXISTS (
                    SELECT 1 FROM applications a JOIN tasks t ON t.task_id=a.task_id
                    WHERE a.item_id=NEW.item_id AND a.withdrawn=0
                    AND t.owner_id=(SELECT owner_id FROM tasks WHERE task_id=NEW.task_id)
                )
                BEGIN SELECT RAISE(ABORT,'active_return_exists'); END
            """)

    @contextmanager
    def _transaction(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("BEGIN IMMEDIATE")
            yield db

    @staticmethod
    def _record(db, task_id, kind, data):
        db.execute("INSERT INTO events(task_id,kind,data) VALUES(?,?,?)",
                   (task_id, kind, json.dumps(data, ensure_ascii=False)))

    def create(self, items, *, verify_import=False):
        task = ReturnTask(items)
        with self._transaction() as db:
            if verify_import:
                incoming = {i.item_id:i for i in task.original}
                existing = db.execute("""SELECT DISTINCT j.value FROM tasks t, json_each(t.items) j
                    WHERE t.owner_id=? AND json_extract(j.value,'$.item_id') IN (SELECT value FROM json_each(?))""",
                    (self.user_id,json.dumps(list(incoming))))
                for row in existing:
                    saved = Item(**json.loads(row[0]))
                    if saved != incoming[saved.item_id]:
                        raise ValueError(f"明细号 {saved.item_id} 已对应其他数据，请核对编号")
            db.execute("INSERT INTO tasks(task_id,items,owner_id) VALUES(?,?,?)",
                       (task.task_id, json.dumps([asdict(i) for i in task.original]), self.user_id))
        return task.task_id

    def _restore(self, db, task_id):
        row = db.execute("SELECT items FROM tasks WHERE task_id=? AND owner_id=?",
                         (task_id, self.user_id)).fetchone()
        if row is None:
            raise TaskNotFound("任务不存在")
        task = ReturnTask((Item(**item) for item in json.loads(row["items"])), today=self.today)
        task.task_id = task_id
        key = None
        # 按发生顺序重放已成功的操作，继续使用 policy.py 的规则。
        for event in db.execute("SELECT kind,data FROM events WHERE task_id=? ORDER BY seq",
                                (task_id,)):
            data = json.loads(event["data"])
            if event["kind"] == "update":
                task.update(data["field"], data["value"])
                key = None
            elif event["kind"] == "check":
                # 恢复过去已成功的检查。新的业务操作才使用今天的日期。
                task.checked = Selection(**data)
            elif event["kind"] == "confirm":
                task.confirmed = Selection(**data["selection"])
                key = data["key"]
            elif event["kind"] == "submit":
                task.application = Application(**data)
            elif event["kind"] == "cancel":
                task.cancel(data.get("application_number"))
                key = None
            elif event["kind"] == "reconsider":
                task.invalidate_selection()
                key = None
            else:
                raise ValueError("无法识别任务事件")
        return task, key

    def read_task(self, task_id):
        """读取当前用户的任务快照，供界面显示。"""
        with self._transaction() as db:
            task, _ = self._restore(db, task_id)
            return task

    def update(self, task_id, field, value, *, expected_version=None):
        with self._transaction() as db:
            task, _ = self._restore(db, task_id)
            previous = task.version
            if expected_version is not None and previous != expected_version:
                raise ValueError("任务版本已更新，请重新查看")
            task.update(field, value)
            db.execute("UPDATE preview_context SET card_item=NULL WHERE task_id=?", (task_id,))
            if task.version != previous:
                self._record(db, task_id, "update", {"field": field, "value": value})
                if field=="item_id":
                    db.execute("""UPDATE preview_context SET version=?
                        WHERE task_id=? AND version=? AND json_extract(question,'$.picked')=?""",
                        (task.version,task_id,previous,value))

    def begin_preview(self, task_id, message, expected_version, *, offline=False):
        """在模型推理前提交改口事件。记录本轮凭据，防止迟到的回答覆盖新追问。"""
        from candidate_tool import changes_selection, offline_request

        with self._transaction() as db:
            task,_=self._restore(db,task_id)
            if expected_version is not None and expected_version!=task.version:
                raise ValueError("任务版本已更新，请重新查看")
            row=db.execute("SELECT question FROM preview_context WHERE task_id=? AND version=?",
                           (task_id,task.version)).fetchone()
            question=json.loads(row[0]) if row and row[0] else None
            state=self._order_snapshot(db,task)
            change=changes_selection(message,state,question)
            if offline and not change and task.checked and not task.application and not task.cancelled:
                request = offline_request(message, state)
                if request and request.get("operation") == "查找":
                    change = request.get("candidates", []) != [task.checked.item_id]
            if change and task.checked and not task.application and not task.cancelled:
                task.invalidate_selection()
                self._record(db,task_id,"reconsider",{})
            turn=uuid4().hex
            db.execute("INSERT OR REPLACE INTO preview_context(task_id,version,turn) VALUES(?,?,?)",
                       (task_id,task.version,turn))
            return turn,question,state,change

    def finish_preview(self, task_id, turn, question, *, card_item=None):
        with self._transaction() as db:
            task,_=self._restore(db,task_id)
            updated=db.execute("UPDATE preview_context SET question=?,card_item=? WHERE task_id=? AND version=? AND turn=?",
                               (json.dumps(question,ensure_ascii=False) if question else None, card_item,
                                task_id,task.version,turn))
            if not updated.rowcount:
                raise ValueError("任务或查询已更新，请重新查看")
            if card_item and task.checked and task.checked.item_id != card_item:
                task.invalidate_selection()
                self._record(db,task_id,"reconsider",{})
                db.execute("UPDATE preview_context SET version=? WHERE task_id=?", (task.version,task_id))
            return task.version

    def accept_card(self, task_id, version, item_id, turn):
        """One explicit click: bind the proposal, check eligibility and create one receipt atomically."""
        with self._transaction() as db:
            task, key = self._restore(db, task_id)
            task.ensure_open()
            if task.application and key == turn and task.application.item_id == item_id:
                return task.application
            current = db.execute("SELECT 1 FROM preview_context WHERE task_id=? AND version=? AND turn=? AND card_item=?",
                                 (task_id,version,turn,item_id)).fetchone()
            if not current or task.version != version or task.application:
                raise ValueError("这张商品卡已失效，请按最新对话重新确认")
            task.update("item_id",item_id)
            if task.version != version:
                self._record(db, task_id, "update", {"field":"item_id","value":item_id})
            selected = self._check(db,task)
            task.confirm(selected)
            self._record(db,task_id,"confirm",{"selection":asdict(selected),"key":turn})
            return self._save_application(db,task,selected,turn)

    def order_snapshot(self, task_id):
        """同一事务读取任务、明细和当前用户的历史申请。"""
        with self._transaction() as db:
            task, _ = self._restore(db, task_id)
            return self._order_snapshot(db,task)

    def _order_snapshot(self,db,task):
        if not all(i.order_id for i in task.original):
            raise ValueError("请先创建多订单任务")
        history = {r["item_id"]: ("已撤销" if r["all_withdrawn"] else "有效") for r in db.execute(
            """SELECT a.item_id,min(a.withdrawn) AS all_withdrawn
               FROM applications a JOIN tasks t ON a.task_id=t.task_id
               WHERE t.owner_id=? AND a.item_id IN (SELECT value FROM json_each(?))
               GROUP BY a.item_id""", (self.user_id, json.dumps([i.item_id for i in task.original])))}
        selected = task.candidates[0].item_id if len(task.candidates) == 1 else None
        return {"业务日":task.today().isoformat(), "当前草稿选中":selected,
                "订单明细":[{"明细":i.item_id,"订单":i.order_id,"商品":i.product,"颜色":i.color,
                           "地址":i.place,"签收":i.received_date,"商品限制":not i.eligible,
                           "申请":history.get(i.item_id,"无")} for i in task.original]}

    def check(self, task_id):
        with self._transaction() as db:
            task, _ = self._restore(db, task_id)
            return self._check(db, task)

    def _check(self, db, task):
        current = task.check()
        active = db.execute("""
            SELECT 1 FROM applications a JOIN tasks t ON t.task_id=a.task_id
            WHERE t.owner_id=? AND a.item_id=? AND a.withdrawn=0 AND a.task_id<>?
            LIMIT 1
        """, (self.user_id, current.item_id, task.task_id)).fetchone()
        if active:
            raise ValueError("这件商品已有有效退货申请")
        self._record(db, task.task_id, "check", asdict(current))
        return current

    def conversation(self, task_id):
        with self._transaction() as db:
            task, _ = self._restore(db, task_id)
            turns = db.execute("SELECT turn,message,reply,tool,mode FROM chat_turns WHERE task_id=? ORDER BY turn",
                               (task_id,))
            return task, [dict(row) for row in turns]

    def apply_turn(self, task_id, version, previous_turn, message, call, mode):
        from chat_agent import stated_values

        with self._transaction() as db:
            task, _ = self._restore(db, task_id)
            last = db.execute("SELECT coalesce(max(turn),0) FROM chat_turns WHERE task_id=?", (task_id,)).fetchone()[0]
            if last != previous_turn or task.version != version:
                raise ValueError("任务已有更新，请查看最新状态再发送")
            trace = call.tool
            stated = stated_values(message)
            change = any(word in message for word in ("改", "等等", "等一下", "取消", "不要", "不退"))
            if task.checked and not task.application:
                item = task.candidates[0]
                change = change or any(v not in (item.place, item.delivered_on) for v in stated)
            trusted_clue = call.tool == "set_clue" and stated == [call.value]
            if change and task.checked and not task.application and not trusted_clue:
                task.invalidate_selection()
                self._record(db, task_id, "reconsider", {})
            if task.cancelled:
                reply = "本次退货已取消。"
            elif call.tool == "request_cancel":
                reply = "请核对任务面板，再点击取消或撤销按钮。"
            elif task.application:
                reply = f"已为 {task.application.item_id} 建单，申请号 {task.application.number}。"
            elif call.tool == "set_clue" and not trusted_clue:
                trace = f"set_clue({call.value}) · 线索未核实"
                reply = "还需要核对一下。你想退送到学校的那副，还是送到家里的那副？"
            elif call.tool == "set_clue":
                field = "place" if call.value in ("学校", "家") else "delivered_on"
                task.update(field, call.value)
                if task.version != version:
                    self._record(db, task_id, "update", {"field": field, "value": call.value})
                trace = f"update({field}={call.value}) → check"
                try:
                    selected = self._check(db, task)
                    reply = f"已核对 {selected.item_id} 的退货资格。请查看明细，或告诉我你想改选哪一副。"
                except ValueError as error:
                    reply = str(error)
            elif call.tool == "view_status":
                reply = f"任务版本 {task.version}，当前有 {len(task.candidates)} 件候选商品。办理状态见任务面板。"
            elif task.confirmed:
                reply = f"你已确认 {task.confirmed.item_id}。可以点击提交，也可以告诉我新的收货地点。"
            elif task.checked:
                reply = f"当前明细是 {task.checked.item_id}。如果选对了，请点击确认；想改选时请告诉我地点。"
            else:
                reply = "你想退送到学校的那副，还是送到家里的那副？"
            db.execute("INSERT INTO chat_turns VALUES(?,?,?,?,?,?)",
                       (task_id, last + 1, message, reply, trace, mode))
            return {"turn": last + 1, "message": message, "reply": reply, "tool": trace, "mode": mode}

    def confirm(self, selection):
        with self._transaction() as db:
            task, key = self._restore(db, selection.task_id)
            task.confirm(selection)
            if key is None:
                key = uuid4().hex
                self._record(db, task.task_id, "confirm", {"selection": asdict(selection), "key": key})
            return key

    def confirmed_request(self, task_id):
        """找回当前用户在这项任务上的选择和请求键。"""
        with self._transaction() as db:
            task, key = self._restore(db, task_id)
            task.ensure_open()
            if key is None:
                raise ValueError("当前选择尚未确认")
            return task.confirmed, key

    def submit(self, selection, key):
        with self._transaction() as db:
            task, confirmed_key = self._restore(db, selection.task_id)
            task.ensure_open()
            saved = db.execute("SELECT * FROM applications WHERE task_id=? AND request_key=?",
                               (task.task_id, key)).fetchone()
            if saved is not None:
                if Selection(saved["task_id"], saved["version"], saved["item_id"]) != selection:
                    raise ValueError("请求键已用于其他内容")
                return Application(saved["number"], saved["item_id"])

            if not key or key != confirmed_key:
                raise ValueError("请求键与当前确认不符")
            return self._save_application(db,task,selection,key)

    def _save_application(self, db, task, selection, key):
        result = task.submit(selection)
        try:
            db.execute("INSERT INTO applications(task_id,version,item_id,request_key,number) VALUES(?,?,?,?,?)",
                       (task.task_id, task.version, result.item_id, key, result.number))
        except sqlite3.IntegrityError as exc:
            if str(exc) == "active_return_exists":
                raise ValueError("这件商品已有有效退货申请") from exc
            raise
        self._record(db, task.task_id, "submit", asdict(result))
        return result

    def cancel(self, task_id, version, application_number=None):
        with self._transaction() as db:
            task, _ = self._restore(db, task_id)
            if version != task.version and not (task.cancelled and version == task.version - 1):
                raise ValueError("任务版本已更新，请重新查看")
            already_cancelled = task.cancelled
            task.cancel(application_number)
            if not already_cancelled:
                if task.application:
                    db.execute("UPDATE applications SET withdrawn=1 WHERE task_id=?", (task_id,))
                self._record(db, task_id, "cancel", {"application_number": application_number})
            return task.version
