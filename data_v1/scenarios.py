"""合成订单、手写场景和独立措辞。每个原始订单组先分配集合，再展开表述。"""
import random
from datetime import date, timedelta

SEED = 73109
# 一行是一项人工设计的任务。小写单词是用户说话或用户/环境事件。
# 后两列独立规定主任务的事件顺序和申请终态。
SPECS = [
    ("unique", "place confirm submit", "update check confirm submit", "active"),
    ("same_color", "vague place confirm submit", "update check confirm submit", "active"),
    ("forgot_date", "forgot place confirm submit", "update check confirm submit", "active"),
    ("failed_question", "seed_guess unsure place confirm submit", "update check confirm submit", "active"),
    ("by_date", "date confirm submit", "update check confirm submit", "active"),
    ("status_only", "status", "", "none"),
    ("ambiguous_only", "vague", "", "none"),
    ("change_confirmed", "first confirm change stale confirm submit", "update check confirm update check confirm submit", "active"),
    ("change_unconfirmed", "first confirm change stale", "update check confirm update check", "none"),
    ("unclear_change", "first confirm rethink stale change confirm submit", "update check confirm reconsider update check confirm submit", "active"),
    ("cancel_open", "vague cancel click_cancel", "cancel", "none"),
    ("cancel_confirmed", "place confirm cancel click_cancel stale", "update check confirm reconsider cancel", "none"),
    ("withdraw", "place confirm submit cancel withdraw", "update check confirm submit cancel", "withdrawn"),
    ("expired", "place refused", "update", "none"),
    ("deadline", "place confirm submit", "update check confirm submit", "active"),
    ("ineligible", "place refused", "update", "none"),
    ("duplicate", "place refused", "update", "none"),
    ("foreign", "place confirm foreign submit", "update check confirm submit", "active"),
    ("rollback", "place confirm rollback submit", "update check confirm submit", "active"),
    ("lost_reply", "place confirm lose_reply reopen_retry", "update check confirm submit", "active"),
]

# 两种训练表述、开发表述、两种封存表述。分区不复用同一个话术模板。
WORDS = {
    "vague": ("我想退一副耳机", "两副长得一样，我只想退一个", "我要退耳机",
              "手上这两副分不出来，想办一件退货", "有一副用不上了，能帮我办退货吗"),
    "forgot": ("我忘了哪天签收的", "买了两副，日期实在想不起来", "日期记不清了，我想退耳机",
               "具体星期几收的我答不上来", "要退其中一副，几号送的已经忘了"),
    "unsure": ("我也说不准是哪副", "光看颜色我认不出来", "两副都是黑的，我还是分不清",
               "这两个看起来一样，我没法靠这个选", "你这么问我还是想不起来"),
    "place": ("退寄到{v}的那副", "我说的是送往{v}的耳机", "收货地点是{v}，退那副",
              "按地址找，签收地在{v}", "认出来了，我要处理在{v}收到的那件"),
    "date": ("我要退{v}签收的那件", "查下{v}到货的耳机，我退那副", "我要办理{v}送到的那一件",
             "看签收记录，帮我挑{v}那次的", "时间我记得，收货是在{v}"),
    "change": ("等等，改退送到{v}那副", "我说错了，改选{v}收的那单", "我改主意了，改退寄到{v}的",
               "刚核对了地址，改选{v}签收的那副", "等一下，改退发往{v}那件"),
    "rethink": ("等等，改退另一副", "等一下，我想改选，地址让我找找", "等等，刚确认的那件选错了",
                "等一下，先别按刚才那件办", "我要改一下，具体哪副我再看看"),
    "cancel": ("取消这次办理", "我不退了", "请取消这次退货", "想好了，我要取消这次操作", "先取消吧，我决定留下"),
    "status": ("帮我查查进度", "退货状态怎么样了", "我想看看当前进度", "现在办到哪一步啦", "能看一下这笔办得怎么样了吗"),
}

MORE_TRAIN = {
    "vague": ("订单里有两件耳机，我想退掉一件", "想退个货，是耳机", "我买重了，能退一副吗", "麻烦看看我那两笔耳机订单"),
    "forgot": ("我只记得买的是耳机，日期忘了", "哪天送到的我真想不起来", "应该是上次买的，具体哪天不知道", "我忘了签收时间，还能退吗"),
    "unsure": ("我现在还认不出来", "我手头也分不清", "这两件看着都差不多", "还是没法确定"),
    "place": ("就是{v}收到的", "地址选{v}", "是寄往{v}的这一笔", "我核实过了，退{v}收的那个"),
    "change": ("改选寄往{v}的", "等等，改退{v}签收的", "改退发到{v}的这一单", "改选另一件，是{v}收到的"),
    "date": ("退{v}到的", "就选{v}那笔", "我查到了，是{v}收的", "按签收记录选{v}到的那副"),
    "rethink": ("等等，我好像选反了", "我想改一下，先等我看看", "等一下，刚才那件先放着", "改选另一件，我找下订单"),
    "cancel": ("取消退货吧", "我决定不退了", "撤销这次办理，取消吧", "这笔取消，谢谢"),
    "status": ("到哪个环节了", "现在处理得怎么样", "我想查办理进度", "显示一下当前状态"),
}


def make_task(group, split, variant, scene, index, week):
    rng = random.Random(SEED + group)
    name, sequence, events, outcome = scene
    first_day = date(2025, 1, 7) + timedelta(weeks=week)
    places = ["家", "学校"]
    rng.shuffle(places)
    items = []
    for delta, weekday, place in zip((0, 3), ("周二", "周五"), places):
        items.append(dict(item_id=f"I{rng.randrange(10000000, 99999999)}", color="黑",
                          delivered_on=weekday, place=place, eligible=True,
                          received_date=(first_day + timedelta(days=delta)).isoformat()))
    target, other = rng.sample(items, 2)
    day = first_day + timedelta(days=rng.randrange(3, 8))
    if name in ("expired", "deadline"):
        day = date.fromisoformat(target["received_date"]) + timedelta(days=8 if name == "expired" else 7)
    if name == "ineligible":
        target["eligible"] = False
    if name == "unique":
        items = [target]
    if split == "sealed" and name in ("forgot_date", "failed_question"):
        # 两副在同一天签收，只能靠地点区分。训练订单里的两个签收星期总是不同。
        other["received_date"] = target["received_date"]
        other["delivered_on"] = target["delivered_on"]
    rng.shuffle(items)
    if split == "dev" and name == "change_confirmed":
        # 保留已经在工作台上看过的学校 I1 → 家 I2 演示，仅供开发。
        items = [dict(item_id=i, color="黑", delivered_on=w, place=p, eligible=True, received_date=d)
                 for i, w, p, d in (("I1","周二","学校","2026-12-01"), ("I2","周五","家","2026-12-04"))]
        other, target = items
        day = date(2026, 12, 7)
        sequence = "forgot first confirm change stale confirm submit"
    steps = []
    intended = target["item_id"]
    for action in sequence.split():
        wording = "place" if action == "first" else action
        if wording not in WORDS:
            event = {"event": action}
            if action == "confirm":
                event["if_item"] = intended
            if action == "seed_guess":
                event.update(text=WORDS["vague"][index], injected={"tool":"set_clue","value":"周二"})
            steps.append(event)
            continue
        value = ""
        if action in ("first", "place", "change", "date"):
            intended = other["item_id"] if action == "first" else target["item_id"]
            value = other["place"] if action == "first" else target["place"]
            if action == "date":
                value = target["delivered_on"]
            tool = "set_clue"
        else:
            tool = {"cancel": "request_cancel", "status": "view_status"}.get(action, "clarify")
        phrase = WORDS[wording][index]
        if split == "train" and (group // len(SPECS)) % 3:
            form = 2 * ((group // len(SPECS)) % 3 - 1) + variant
            phrase = MORE_TRAIN[wording][form]
        msg = phrase.format(v=value)
        steps.append({"event": "say", "text": msg, "gold": {"tool": tool, "value": value}})
    return {
        "task_id": f"{split}-{group:03}-{variant}", "group_id": f"order-{group:03}",
        "scenario": name, "snapshot": {"user_id": "buyer", "business_date": day.isoformat(),
                                       "items": items, "existing_active": target["item_id"] if name == "duplicate" else None},
        "simulator_private": {"target": target["item_id"], "steps": steps,
                              "known_answers": ({"delivered_on": target["delivered_on"]} if name == "by_date" else
                                                {} if name in ("ambiguous_only", "status_only") else {"place": target["place"]}),
                              "unknown_answer": "这个我记不清了。"},
        "expected": {"events": events.split(), "applications": [] if outcome == "none" else
                     [{"item_id": target["item_id"], "withdrawn": int(outcome == "withdrawn")}],
                     "cancelled": name in ("cancel_open", "cancel_confirmed", "withdraw")},
    }


def task_sets():
    # 每组有独立的原始签收周；订单号、目标位置、地点/星期配对独立变化。
    weeks = list(range(145))
    random.Random(SEED).shuffle(weeks)
    group = 0
    for split, count, forms in (("dev", 20, (2,)), ("train", 100, (0, 1)), ("sealed", 25, (3, 4))):
        cases = []
        for n in range(count):
            for variant, form in enumerate(forms):
                cases.append(make_task(group, split, variant, SPECS[n % len(SPECS)], form, weeks[group]))
            group += 1
        yield split, cases
