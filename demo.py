from policy import Item, ReturnTask, next_action

ITEMS = (
    Item("I1", "黑", "周二", "学校", True, "2026-12-01"),
    Item("I2", "黑", "周五", "家", True, "2026-12-04"),
)


def main():
    t = ReturnTask(ITEMS)
    print("两副黑色耳机，用户记不清日期。", next_action(t.candidates, {"delivered_on"}))
    t.update("place", "学校")
    old = t.check()
    t.confirm(old)
    print(f"版本 {old.version}，已确认 {old.item_id}，尚未提交。")

    t.update("place", "家")
    print(f"改选送到家的那副。版本 {t.version}，候选 {t.selection.item_id}。")
    try:
        t.submit(old)
    except ValueError as error:
        print("旧请求被拒绝。", error)
    else:
        raise AssertionError("旧请求不应成功")

    new = t.check()
    t.confirm(new)
    result = t.submit(new)
    print(f"重新查资格并确认后，模拟申请对应 {result.item_id}。")
    print("同一任务再次提交，申请号相同：", t.submit(new).number == result.number)


if __name__ == "__main__":
    main()
