"""单用户、单任务的内存规则练习。输入是该用户的同款商品快照。"""
from dataclasses import dataclass
from datetime import date, timedelta
import os
from uuid import uuid4


FIELDS = ("color", "delivered_on", "place")
RETURN_DAYS = 7


def business_day():
    """使用固定演示日，可在服务启动环境中切换日期以复现边界。"""
    return date.fromisoformat(os.environ.get("RETURNS_DEMO_DATE", "2026-12-07"))


@dataclass(frozen=True)
class Item:
    item_id: str
    color: str
    delivered_on: str
    place: str
    eligible: bool
    received_date: str | None = None
    product: str = "耳机"
    order_id: str = ""

    @property
    def deadline(self):
        if self.received_date is None:
            return None
        return date.fromisoformat(self.received_date) + timedelta(days=RETURN_DAYS)


def next_action(items, unavailable=()):
    if not items:
        return ("ask", "order_hint")
    if len(items) == 1:
        return ("check_eligibility", items[0].item_id)
    for field in FIELDS:
        if field in unavailable:
            continue
        values = [getattr(item, field) for item in items]
        if all(values) and len(set(values)) > 1:
            return ("ask", field)
    return ("show_choices", None)


@dataclass(frozen=True)
class Selection:
    task_id: str
    version: int
    item_id: str


@dataclass(frozen=True)
class Application:
    number: str
    item_id: str


class ReturnTask:
    def __init__(self, items, today=business_day):
        self.today = today
        self.original = tuple(items)
        ids = [item.item_id for item in self.original]
        if not all(ids) or len(ids) != len(set(ids)):
            raise ValueError("商品明细编号必须非空且唯一")
        self.task_id = uuid4().hex
        self.version = 0
        self._clues = {}
        self.checked = None
        self.confirmed = None
        self.application = None
        self.cancelled = False

    def ensure_open(self):
        if self.cancelled:
            raise ValueError("任务已取消")

    def cancel(self, application_number=None):
        if self.application and application_number != self.application.number:
            raise ValueError("请先查看申请，并提供原申请号以撤销")
        if not self.application and application_number is not None:
            raise ValueError("当前任务尚无此申请")
        if self.cancelled:
            return
        self.cancelled = True
        self.version += 1
        self.checked = self.confirmed = None

    @property
    def candidates(self):
        # 每次从完整快照筛选，之前排除的商品也能重新进入候选。
        matches = self.original
        for field, value in self._clues.items():
            matches = tuple(i for i in matches if getattr(i, field) == value)
        return matches

    def update(self, field, value):
        """更新一条线索。None 表示撤回，其他字段的线索保持不变。"""
        self.ensure_open()
        if self.application is not None:
            raise ValueError("已提交，请先查看原申请")
        if field not in (*FIELDS, "item_id", "product", "order_id") or (value is not None and
                                   (not isinstance(value, str) or not value.strip())):
            raise ValueError("无效线索")
        if self._clues.get(field) == value:
            return
        if value is None:
            self._clues.pop(field)
        else:
            self._clues[field] = value
        self.invalidate_selection()

    def invalidate_selection(self):
        self.version += 1
        self.checked = None
        self.confirmed = None

    @property
    def selection(self):
        self.ensure_open()
        items = self.candidates
        if len(items) != 1:
            raise ValueError("还没确定唯一商品，请继续澄清")
        return Selection(self.task_id, self.version, items[0].item_id)

    def _verify_eligibility(self):
        item = self.candidates[0]
        if item.eligible is not True:
            raise ValueError("商品不符合模拟退货条件")
        if item.deadline is None:
            raise ValueError("缺少签收日期，请核实订单后再办理")
        day = self.today()
        if day < date.fromisoformat(item.received_date):
            raise ValueError("商品尚未签收")
        if day > item.deadline:
            raise ValueError(f"已超过退货期限，截止日期为 {item.deadline}")

    def check(self):
        current = self.selection
        self._verify_eligibility()
        self.checked = current
        return current

    def confirm(self, selection):
        """由模拟用户调用。未来接入模型时，不将确认暴露为工具。"""
        if selection != self.selection or selection != self.checked:
            raise ValueError("请先检查当前商品的退货资格")
        self._verify_eligibility()
        self.confirmed = selection

    def submit(self, selection):
        if selection != self.selection:
            raise ValueError("请求对应的任务、版本或商品已失效")
        if selection != self.checked or selection != self.confirmed:
            raise ValueError("当前商品尚未完成资格检查和用户确认")
        if self.application is None:
            self._verify_eligibility()
            self.application = Application(uuid4().hex, selection.item_id)
        return self.application
