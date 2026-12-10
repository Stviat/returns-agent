"""多订单模拟工作台，复用原有的 SQLite 资格检查、确认、提交和撤销。"""
import csv
import hashlib
from datetime import date, timedelta
import os
from pathlib import Path
import re
from time import perf_counter

from fastapi import HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
import httpx
from pydantic import BaseModel, Field

from chat_agent import model_name
from candidate_tool import (answer_question, candidate_result, clarify, direct_item_request, extraction_messages, offline_request, offline_refinement,
                            lookup_item_request, legacy_result, numbered_operation, resolve, suffix_answer, uncertain_delivery)
from hard100.scenes import ACTIONS, NO_TARGET, make_scene, messages, score
from policy import Item
from order_import import csv_items
from return_intent import continuation_intent


RETURN_OPENING = re.compile(
    r"(?:你好[，,！! ]*)?(?:我)?(?:想要|想|要|需要|打算)?(?:进行|办理|申请)?(?:一下)?退货(?:申请)?[。！! ]*"
)
RETURN_THIS_ITEM = re.compile(
    r"(?:我(?:想要|想|要|决定)退(?:货)?(?:这(?:一)?(?:件|个|副)(?:商品)?)?|"
    r"(?:就|帮我|请帮我)退这(?:一)?(?:件|个|副)(?:商品)?|(?:请)?办理退货)[。！! ]*"
)
ASK_PRODUCT = "好的，你想退哪件商品？告诉我商品名，或者发订单里的明细号就可以。"
CHAT_REPLIES = {
    "clarify": "你指的是哪件商品？可以告诉我商品名，或者发订单里的明细号。",
    "select": "这件商品可以退。请核对下面的商品信息，确认后就可以提交申请。",
    "eligible": "这件商品可以退。如果想办理，请告诉我你要退这件商品。",
    "expired": "这件商品已经过了签收后 7 天的退货期限。",
    "excluded": "这件商品有退货限制，无法在这里申请退货。",
    "verify": "这件商品的签收日期还需要核实，请先核对签收记录。",
    "existing": "这件商品已经有一张有效的退货申请了。",
    "status": "可以在左侧商品明细查看申请记录。",
    "withdraw": "请先核对要撤销的申请。如果是当前任务里的申请，可以点击「撤销这份申请」。",
    "cancel_draft": "确定要取消这次退货吗？可以点击工作台里的「取消任务」。",
    "hold": "好的，先暂停。想继续时再告诉我。",
    "policy": "签收当天算第 0 天，第 7 天仍可申请退货。具体商品能否退，我可以帮你查。",
}


class Preview(BaseModel):
    message: str = Field(min_length=1, max_length=500)
    previous_message: str | None = Field(default=None, min_length=1, max_length=500)
    version: int | None = Field(default=None, ge=0)
    offer_card: bool = False


class OrderImport(BaseModel):
    csv_text: str = Field(min_length=1, max_length=150000)


class CardChoice(BaseModel):
    version: int = Field(ge=0)
    item_id: str = Field(min_length=1, max_length=100)
    turn: str = Field(pattern=r"^[a-f0-9]{32}$")


def demo_items():
    scene, _ = make_scene(1, "day8")
    offset = date(2026, 12, 7) - date.fromisoformat(scene["业务日"])
    items = []
    for r in scene["订单明细"]:
        day = date.fromisoformat(r["签收"]) + offset
        items.append(Item(r["明细"], r["颜色"], day.isoformat(), r["地址"], not r["商品限制"],
                          day.isoformat(), r["商品"], r["订单"]))
    return items


def register(app, store):
    app.mount("/static", StaticFiles(directory=Path(__file__).with_name("static")), name="static")
    @app.get("/", include_in_schema=False)
    @app.get("/orders", include_in_schema=False)
    def workspace():
        return FileResponse(Path(__file__).with_name("orders.html"), media_type="text/html")

    @app.get("/orders/report", include_in_schema=False)
    def report():
        return FileResponse(Path(__file__).with_name("evaluation.html"), media_type="text/html")

    @app.post("/orders/tasks", status_code=201, summary="创建三笔订单、六件明细的模拟任务")
    def create_orders():
        return {"task_id": store.create(demo_items())}

    @app.get("/orders/mode")
    def mode():
        return {"model": getattr(app.state,"student_name",None) or model_name() or None}

    @app.post("/orders/import", status_code=201)
    def import_orders(body: OrderImport):
        try:
            items = csv_items(body.csv_text)
        except (csv.Error, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"task_id": store.create(items, verify_import=True)}

    @app.post("/orders/tasks/{task_id}/accept-card")
    def accept_card(task_id: str, body: CardChoice):
        return store.accept_card(task_id, body.version, body.item_id, body.turn)

    @app.get("/orders/tasks/{task_id}", summary="读取多订单及售后记录")
    def snapshot(task_id: str):
        return store.order_snapshot(task_id)

    @app.post("/orders/tasks/{task_id}/preview", summary="核对改口并生成订单建议")
    def preview(task_id: str, body: Preview):
        started = perf_counter()
        model_calls, model_seconds = 0, 0.0
        student = getattr(app.state,"student_infer",None)
        model = app.state.student_name if student else model_name()
        turn,question,state,change=store.begin_preview(task_id,body.message,body.version,offline=not model or body.offer_card)
        eligible_item = question.pop("eligible_item", None) if question else None
        question = question or None
        text=body.message if not body.previous_message or change else body.previous_message+"\n用户补充："+body.message

        def finish(decision, keep=None, source=None):
            if decision.get("ask_field"):
                decision={**decision,"operation":numbered_operation(text) or decision["operation"]}
                keep={"field":decision["ask_field"],"candidates":decision["candidates"],
                      "filters":decision["filters"],"text":text,
                      "operation":decision["operation"]}
                if decision.get("skip_field"):
                    keep["skip_field"] = decision["skip_field"]
                if "_before_suffix" in decision:
                    keep["before_suffix"] = decision.pop("_before_suffix")
            if body.offer_card and decision["action"] in {"eligible", "select"} and decision["item"]:
                # Preserve a verified referent for a repeated short request. This
                # never confirms or submits; the latest card still needs a click.
                keep = {**(keep or {}), "eligible_item": decision["item"]}
            item = decision["item"] if body.offer_card and decision["action"] == "select" else None
            version = store.finish_preview(task_id,turn,keep,card_item=item)
            result = {**decision,"model":source or model or "离线规则助手"}
            if body.offer_card and decision["meaning"] == ACTIONS.get(decision["action"]):
                result["meaning"] = CHAT_REPLIES[decision["action"]]
            if item:
                result["card"] = {"turn":turn, "version":version, "item_id":item}
            result["trace"] = {
                "trace_id":turn, "task_version":version, "model_calls":model_calls,
                "model_seconds":round(model_seconds,6), "total_seconds":round(perf_counter()-started,6),
                "decision_source":"model_with_backend_validation" if model_calls else "backend_rule",
                "extraction_prompt_sha256":hashlib.sha256(extraction_messages("")[0]["content"].encode()).hexdigest(),
                "application_written":False,
            }
            return result

        utterance = body.message.strip()
        intent = continuation_intent(utterance) if body.offer_card else None
        if intent == "hold":
            return finish({"action":"hold", "item":"", "meaning":ACTIONS["hold"]}, source="对话状态约束")
        if intent == "consult" and eligible_item and not change:
            return finish(lookup_item_request(("查资格", eligible_item, ""), state), source="订单候选查询")
        if body.offer_card and (intent == "return" or RETURN_THIS_ITEM.fullmatch(utterance) or RETURN_OPENING.fullmatch(utterance)):
            if eligible_item and not change:
                decision = lookup_item_request(("查找", eligible_item, ""), state)
                return finish(decision, source="订单候选查询")
            if question and not question.get("picked") and not question.get("opening"):
                rows = [r for r in state["订单明细"] if r["明细"] in question["candidates"]]
                if len(rows) > 1:
                    return finish(candidate_result(state, question["filters"], "查找", rows,
                                                   skip_field=question.get("skip_field")), source="订单候选查询")
            keep = {"field":"商品", "filters":{}, "candidates":[r["明细"] for r in state["订单明细"]],
                    "operation":"查找", "text":body.message, "opening":True}
            return finish(clarify(ASK_PRODUCT), keep, source="订单候选查询")
        if body.offer_card:
            scope = question if question and not question.get("picked") and not change else None
            answer = suffix_answer(scope, state, body.message)
            if answer is not None:
                return finish(answer, scope if answer["action"] == "clarify" else None, source="订单候选查询")
        if question and question.get("opening") and not change:
            answer = offline_refinement(question, state, body.message)
            if answer is not None:
                return finish(answer, source="订单候选查询")
            direct = direct_item_request(body.message)
            if direct:
                return finish(lookup_item_request(("查找", *direct[1:]), state), source="订单候选查询")
        elif question and (not body.previous_message or question["text"]==body.previous_message):
            if change or not question.get("picked"):
                answer = offline_refinement(question,state,body.message) if not model and not change else None
                if answer is None:
                    answer=answer_question(question,state,body.message,change)
                if answer is not None:
                    source = "订单候选查询" if model and body.offer_card else None
                    return finish(answer,{**question,"picked":answer["item"]}, source=source)
        direct=direct_item_request(text)
        if direct:
            decision=lookup_item_request(direct,state)
            keep=None
            if question and decision["item"] in question["candidates"]:
                keep={**question,"picked":decision["item"]}
            return {**finish(decision,keep), "model":"订单候选查询"}
        if not model:
            decision = uncertain_delivery(body.message, state) if body.offer_card else None
            if decision is None:
                decision = offline_request(body.message, state)
            if decision is None:
                if question and question.get("opening") and not change:
                    return finish(clarify(ASK_PRODUCT), question)
                if body.message.strip().rstrip("？?。") in ("怎么改选商品", "怎么换商品", "如何改选商品"):
                    help_text = "点选另一条商品明细即可改选。改选后需要重新核对并确认商品。"
                else:
                    help_text = "我可以按订单帮你查退货。你想退哪件商品？可以说「我要退黑色耳机」，也可以发商品明细号。"
                if question and not change and not question.get("picked"):
                    rows = [r for r in state["订单明细"] if r["明细"] in question["candidates"]]
                    decision = candidate_result(state,question["filters"],question["operation"],rows)
                else:
                    decision = clarify(help_text)
            return finish(decision)
        endpoint = os.getenv("RETURNS_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
        def ask(chat):
            nonlocal model_calls, model_seconds
            began = perf_counter()
            model_calls += 1
            try:
                if student:
                    return student(chat)
                payload={"model":model,"stream":False,"format":"json","think":False,"messages":chat,
                         "options":{"temperature":0,"num_ctx":4096,"num_predict":128}}
                response=httpx.post(endpoint+"/api/chat",json=payload,timeout=120)
                response.raise_for_status()
                return response.json()["message"]["content"]
            finally:
                model_seconds += perf_counter()-began
        def model_decision():
            decision=resolve(ask(extraction_messages(text)),state,text)
            if decision is not None:
                return decision
            raw=ask(messages({"state":state,"user":text}))
            pred, _ = score(raw, {"gold":None})
            if pred is None:
                raise ValueError("动作格式错误")
            allowed = {""} if pred["action"] in NO_TARGET else {r["明细"] for r in state["订单明细"]}
            if pred["item"] not in allowed:
                raise ValueError("模型返回了无效明细")
            return legacy_result(pred,state,text)
        try:
            decision=model_decision()
        except (httpx.HTTPError, OSError, KeyError, TypeError, ValueError) as exc:
            raise HTTPException(503, "模型未能给出有效建议，请核对服务或重试。") from exc
        if body.offer_card:
            decision = uncertain_delivery(body.message, state) or decision
        return finish(decision)
