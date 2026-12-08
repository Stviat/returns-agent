"""把一条用户消息转为有限的工具调用。所有业务结果由后端产生。"""
import json
import os
import re
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict


class ToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    tool: Literal["set_clue", "clarify", "view_status", "request_cancel"]
    value: Literal["学校", "家", "周二", "周五", ""]

    def checked(self):
        if (self.tool == "set_clue") != bool(self.value):
            raise ValueError("工具参数无效")
        return self


# 候选订单本身不能用作用户选择某一件商品的证据。
ALIASES = {"学校": ("学校", "校园", "校区"), "家": ("家", "住所"),
           "周二": ("周二", "星期二", "礼拜二"), "周五": ("周五", "星期五", "礼拜五")}


def stated_values(text):
    part = re.split(r"改退|改选|而是", text)[-1]
    if any(word in part for word in ("不是", "别退", "不退", "不要", "好像", "可能", "不确定")):
        return []
    return [value for value, words in ALIASES.items() if any(word in part for word in words)]


def model_name():
    return os.getenv("RETURNS_MODEL", "").strip()


def rule_call(text):
    if any(word in text for word in ("取消", "不退了", "撤销")):
        return ToolCall(tool="request_cancel", value="")
    if any(word in text for word in ("状态", "进度", "申请号")):
        return ToolCall(tool="view_status", value="")
    values = stated_values(text)
    if len(values) == 1:
        return ToolCall(tool="set_clue", value=values[0])
    return ToolCall(tool="clarify", value="")


PROMPT = """你是中文退货助手的工具选择器。根据最后一句用户消息选择一个工具。
明确指定或改选收货地点或日期时调用 set_clue，value 为学校、家、周二或周五。
“退学校那副”对应 {"tool":"set_clue","value":"学校"}。
“改退寄到我家里的那副”对应 {"tool":"set_clue","value":"家"}。
颜色相同、记不清、含糊或单说想退货，使用 clarify。例如“我想退一副，不记得日期”对应 {"tool":"clarify","value":""}。
询问进度使用 view_status。用户想撤销使用 request_cancel。后三种工具 value 为空字符串。
不要根据候选顺序猜测。用户确认和写入申请由网页按钮办理。"""


class ModelUnavailable(RuntimeError):
    pass


def model_messages(text, task, history):
    context = {
        "候选订单明细": [[i.item_id, i.place, i.delivered_on] for i in task.original],
        "当前候选": [i.item_id for i in task.candidates],
        "最近对话": [[t["message"], t["reply"]] for t in history[-4:]],
    }
    # 有明确地点或日期时，这一轮可独立理解。省去旧候选能减少改口时的干扰。
    user_text = text if stated_values(text) else json.dumps({**context, "最后一句用户消息": text}, ensure_ascii=False)
    return [{"role": "system", "content": PROMPT}, {"role": "user", "content": user_text}]


def propose(text, task, history, *, usage=None):
    model = model_name()
    if not model:
        return rule_call(text), "规则演示"
    endpoint = os.getenv("RETURNS_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
    payload = {"model": model, "stream": False, "format": ToolCall.model_json_schema(),
               "options": {"temperature": 0, "num_predict": 128, "num_ctx": 2048},
               "messages": model_messages(text, task, history)}
    try:
        path = "/api/chat"
        if model.split(":")[0] == "deepseek-r1":
            # R1 的推理段会占用结构化输出预算。用其对话模板从 JSON 回答位置开始解码。
            path = "/api/generate"
            system, user = payload.pop("messages")
            payload.update(raw=True, prompt=system["content"] + "\n<｜User｜>" + user["content"]
                           + "<｜Assistant｜></think>\n")
        response = httpx.post(endpoint + path, json=payload, timeout=120)
        response.raise_for_status()
        result = response.json()
        output = result["response"] if path == "/api/generate" else result["message"]["content"]
        if usage is not None:
            usage.update(prompt_tokens=result.get("prompt_eval_count"), output_tokens=result.get("eval_count"),
                         raw_output=output)
        call = ToolCall.model_validate_json(output).checked()
    except (httpx.HTTPError, KeyError, ValueError, TypeError) as error:
        raise ModelUnavailable("模型服务暂时无法返回有效操作，请检查连接后重试。") from error
    return call, model
