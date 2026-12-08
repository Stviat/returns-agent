"""本机模拟用户小林的售后 API。用 uvicorn returns_api:create_app --factory 启动。"""
from dataclasses import asdict
import os
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, Path as PathParam, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from demo import ITEMS
from policy import Selection
from return_store import ReturnStore, TaskNotFound
import chat_agent
import multi_orders


GUIDE = """
### 第一次办理退货

模拟用户小林买了两副黑色耳机，一副送到学校（I1），一副送到家（I2）。
展开下方接口，点 **Try it out（试用）**。填好参数后点 **Execute（执行）**，
在 **Server response（服务器响应）** 的 **Response body（响应正文）** 查看实际结果。

1. **创建任务**，复制返回的 `task_id`。之后每个接口都填同一个任务编号。
2. **查看任务**。新任务的版本是 0，`candidates` 列出两件候选商品。
3. **更新线索**。保留示例中的 `version` 为 0，将 `place` 的值设为“学校”。返回的候选应只剩 I1。
4. **检查退货资格**，记下返回的 `version` 和 `item_id`。
5. **确认所选商品**。把上一步的版本号和商品编号填入请求正文。
6. **提交退货申请**。填入刚刚确认的版本号和商品编号，返回的 `number` 就是申请号。

想重现终端里的改口场景，可以在第 5 步后回到第 3 步，用当前版本把地点改成“家”，再为 I2 检查资格、确认并提交。

**模拟退货期限**　默认业务日为 2026-12-07。签收当天算第 0 天，签收后第 7 天仍可首次提交。
I1 在 12 月 8 日截止，I2 在 12 月 11 日截止。服务端环境变量 `RETURNS_DEMO_DATE` 可指定其他演示日期。
查看任务可见签收日期、截止日期及业务日。建单成功后，同一申请的有效重试可以跨过截止日找回原号。

**取消与重新申请**　提交前，使用当前版本取消任务。提交后，须同时填写原申请号以撤销该申请。
取消保留办理记录并使旧确认失效。期限内可创建新任务重新申请。同一用户的同一订单明细最多有一张有效申请。

**读懂错误提示**　404 表示当前用户查不到该任务。409 表示任务状态与操作冲突，
可先查看任务并阅读 `detail`。422 表示参数校验失败，请按 `detail` 指出的位置检查字段名和类型。
"""

TaskId = Annotated[str, PathParam(description="创建任务后返回的 task_id。请粘贴完整编号。")]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: int = Field(ge=0, description="当前任务版本号。请使用接口最近返回的整数。")


class Clue(Input):
    model_config = ConfigDict(json_schema_extra={"example": {"version": 0, "field": "place", "value": "学校"}})
    field: Literal["place", "delivered_on", "color", "item_id", "product", "order_id"] = Field(description="按收货地点、日期、颜色、明细编号、品名或订单号筛选。")
    value: str | None = Field(description="该线索的值，例如“学校”或“家”。填 null 可撤回这条线索。")


class Choice(Input):
    model_config = ConfigDict(json_schema_extra={"example": {"version": 1, "item_id": "I1"}})
    item_id: str = Field(min_length=1, description="通过退货资格检查的商品编号，例如 I1。")


class Cancellation(Input):
    application_number: str | None = Field(default=None, description="撤销已提交申请时填写该任务的原申请号；提交前可省略。")


class Message(Input):
    previous_turn: int = Field(ge=0)
    message: str = Field(min_length=1, max_length=500)


def create_app(db_path: Path | None = None):
    app = FastAPI(title="订单售后 · 接口操作指南", description=GUIDE)
    path = db_path or os.getenv("RETURNS_DB_PATH") or Path.home() / "returns-agent-demo.sqlite3"
    store = ReturnStore(path, user_id="lin")
    multi_orders.register(app, store)

    @app.get("/classic", include_in_schema=False)
    def workspace():
        return FileResponse(Path(__file__).with_name("workspace.html"), media_type="text/html")

    @app.get("/tasks/{task_id}/chat", tags=["对话"], summary="查看本任务的对话及工具记录")
    def chat(task_id: TaskId):
        _, turns = store.conversation(task_id)
        return {"turns": turns, "mode": chat_agent.model_name() or "规则演示"}

    @app.post("/tasks/{task_id}/chat", tags=["对话"], summary="理解用户消息并办理下一步")
    def send(task_id: TaskId, body: Message):
        task, history = store.conversation(task_id)
        if task.version != body.version or body.previous_turn != len(history):
            raise ValueError("任务已有更新，请查看最新状态再发送")
        text = body.message.strip()
        if not text:
            raise ValueError("请输入消息")
        try:
            call, mode = chat_agent.propose(text, task, history)
        except chat_agent.ModelUnavailable as error:
            return JSONResponse(status_code=503, content={"detail": str(error)})
        return store.apply_turn(task_id, body.version, body.previous_turn, text, call, mode)

    @app.exception_handler(ValueError)
    async def rule_error(request: Request, exc: ValueError):
        code = 404 if isinstance(exc, TaskNotFound) else 409
        return JSONResponse(status_code=code, content={"detail": str(exc)})

    @app.post("/tasks", status_code=201, tags=["退货办理"], summary="1. 创建任务",
              description="点执行即可开始一次新的退货演示。看到 201 后，从响应正文复制 task_id。")
    def create_task():
        return {"task_id": store.create(ITEMS)}

    @app.get("/tasks/{task_id}", tags=["退货办理"], summary="2. 查看任务",
             description="输入任务编号，查看候选商品 candidates、资格检查结果 checked、用户确认 confirmed 和申请 application。null 表示尚无该项记录。")
    def status(task_id: TaskId):
        task = store.read_task(task_id)
        return {
            "task_id": task_id, "version": task.version,
            "business_date": task.today(), "cancelled": task.cancelled,
            "candidates": [{"item_id": i.item_id, "place": i.place, "color": i.color,
                            "received_date": i.received_date, "deadline": i.deadline,
                            "delivered_on": i.delivered_on} for i in task.candidates],
            "checked": task.checked, "confirmed": task.confirmed, "application": task.application,
        }

    @app.put("/tasks/{task_id}/clue", tags=["退货办理"], summary="3. 更新线索",
             description="填写当前版本和线索，例如收货地点。线索变化后，查看返回的新版本和候选商品，原资格检查和确认随之失效。")
    def update_clue(task_id: TaskId, clue: Clue):
        store.update(task_id, clue.field, clue.value, expected_version=clue.version)
        return status(task_id)

    @app.post("/tasks/{task_id}/eligibility", tags=["退货办理"], summary="4. 检查退货资格",
              description="当候选只剩一件时执行。通过后，复制返回的 version 和 item_id，用于下一步确认。")
    def check(task_id: TaskId):
        return asdict(store.check(task_id))

    @app.post("/tasks/{task_id}/confirmation", tags=["退货办理"], summary="5. 确认所选商品",
              description="由模拟用户操作。请核对商品，再填写资格检查返回的版本和商品编号。响应中的 confirmed 记录这次同意退哪一件。")
    def confirm(task_id: TaskId, choice: Choice):
        selection = Selection(task_id, choice.version, choice.item_id)
        store.confirm(selection)
        return {"confirmed": selection}

    @app.post("/tasks/{task_id}/submission", tags=["退货办理"], summary="6. 提交退货申请",
              description="填写已确认的版本和商品编号，执行后查看 number（申请号）。同一任务用相同确认重试，会返回原申请号。")
    def submit(task_id: TaskId, choice: Choice):
        selection = Selection(task_id, choice.version, choice.item_id)
        confirmed, key = store.confirmed_request(task_id)
        if confirmed != selection:
            raise ValueError("请求与当前确认不符")
        return asdict(store.submit(selection, key))

    @app.post("/tasks/{task_id}/cancellation", tags=["退货办理"], summary="取消任务或撤销申请",
              description="输入查看任务时得到的 version。已建单时还须填写 application_number。成功后 cancelled 为 true。")
    def cancel(task_id: TaskId, body: Cancellation):
        version = store.cancel(task_id, body.version, body.application_number)
        return {"task_id": task_id, "version": version, "cancelled": True}

    return app
