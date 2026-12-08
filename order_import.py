"""Read one simulated account's UTF-8 order export."""
import csv
import io
import re
from datetime import date, timedelta

from policy import Item, RETURN_DAYS


def csv_items(content):
    reader = csv.DictReader(io.StringIO(content.removeprefix("\ufeff"), newline=""), strict=True)
    required = {"订单", "明细", "商品", "颜色", "地址", "签收"}
    header = reader.fieldnames or []
    if len(set(header)) != len(header) or not required <= set(header) <= required | {"可退"}:
        raise ValueError("表头需要：订单,明细,商品,颜色,地址,签收。可追加「可退」列。")
    result = []
    ids = set()
    for record in reader:
        if None in record or any(v is None or len(v) > 100 for v in record.values()):
            raise ValueError(f"第 {reader.line_num} 行列数或字段长度有误")
        row = {k: v.strip() for k, v in record.items()}
        oid, iid = row["订单"].upper(), row["明细"].upper()
        if not re.fullmatch(r"O[0-9]{1,32}", oid) or not re.fullmatch(r"L[0-9]{1,32}", iid) or iid in ids:
            raise ValueError(f"第 {reader.line_num} 行需要 O+数字的订单号、唯一的 L+数字明细号")
        color = row["颜色"].removesuffix("色")
        if not (row["商品"] and color and row["地址"]) or row.get("可退", "是") not in ("是","否"):
            raise ValueError(f"第 {reader.line_num} 行需要商品、颜色、地址；可退请填是或否")
        received = row["签收"]
        if received:
            try:
                day = date.fromisoformat(received)
                if day.isoformat() != received or day > date.max - timedelta(days=RETURN_DAYS):
                    raise ValueError()
            except ValueError:
                raise ValueError(f"第 {reader.line_num} 行签收日期请用 YYYY-MM-DD") from None
        result.append(Item(iid,color,received,row["地址"],row.get("可退","是")=="是",received or None,row["商品"],oid))
        ids.add(iid)
        if len(result) > 200:
            raise ValueError("一次最多导入 200 条明细")
    if not result:
        raise ValueError("请至少提供一条订单明细")
    return result
