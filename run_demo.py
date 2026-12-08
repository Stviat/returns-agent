"""通过 FastAPI 接口在独立临时库演示改选、确认和丢响应重试。"""
import asyncio
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from returns_api import create_app


def applications(db, task_id):
    with closing(sqlite3.connect(db)) as conn:
        return conn.execute(
            "SELECT item_id, number FROM applications WHERE task_id = ?", (task_id,)
        ).fetchall()


class DropSubmissionReply(httpx.ASGITransport):
    async def handle_async_request(self, request):
        response = await super().handle_async_request(request)
        if request.url.path.endswith("/submission") and response.status_code == 200:
            await response.aclose()
            raise httpx.ReadError("模拟建单成功后丢失响应", request=request)
        return response


async def run(db):
    app = create_app(db)
    async with httpx.AsyncClient(transport=DropSubmissionReply(app=app), base_url="http://demo") as client:
        task_id = (await client.post("/tasks")).raise_for_status().json()["task_id"]
        path = "/tasks/" + task_id

        async def say(message):
            state = (await client.get(path)).raise_for_status().json()
            history = (await client.get(path + "/chat")).raise_for_status().json()
            body = {"message": message, "version": state["version"], "previous_turn": len(history["turns"])}
            turn = (await client.post(path + "/chat", json=body)).raise_for_status().json()
            print("用户：", message)
            print("助手：", turn["reply"], "｜", turn["tool"])
            return turn

        async def checked_choice(item):
            state = (await client.get(path)).raise_for_status().json()
            assert state["checked"]["item_id"] == item and state["confirmed"] is None
            return {"version": state["version"], "item_id": item}

        question = await say("我要退黑色耳机")
        assert "学校" in question["reply"] and "家" in question["reply"]
        await say("学校那副")
        school = await checked_choice("I1")
        (await client.post(path + "/confirmation", json=school)).raise_for_status()
        print("用户已确认学校 I1，尚未提交。")

        await say("还是退送到家里的那副")
        home = await checked_choice("I2")
        assert home["version"] > school["version"]
        for label, choice in [("旧确认 I1", school), ("重新确认前的 I2", home)]:
            blocked = await client.post(path + "/submission", json=choice)
            assert blocked.status_code == 409 and applications(db, task_id) == []
            print(label, "提交返回 409，数据库有 0 张申请。")
        (await client.post(path + "/confirmation", json=home)).raise_for_status()
        try:
            response = await client.post(path + "/submission", json=home)
            response.raise_for_status()
        except httpx.ReadError as exc:
            print(exc)
        else:
            raise AssertionError("预期客户端收不到首次成功响应")
        before = applications(db, task_id)
        assert len(before) == 1 and before[0][0] == "I2"
        print("重试前，数据库中的 I2 申请号：", before[0][1])

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(db)), base_url="http://demo") as restarted:
        receipt = (await restarted.post(path + "/submission", json=home)).raise_for_status().json()
        assert receipt["number"] == before[0][1] and applications(db, task_id) == before
        print("重开服务后，重试返回同一申请号：", receipt["number"])
        print("验收通过：学校 I1 共 0 张申请，家里 I2 共 1 张申请。")


if __name__ == "__main__":
    os.environ["RETURNS_MODEL"] = ""
    os.environ["RETURNS_DEMO_DATE"] = "2026-12-07"
    print("规则演示 · FastAPI + SQLite")
    with TemporaryDirectory() as folder:
        asyncio.run(run(Path(folder) / "orders.db"))
