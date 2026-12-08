import json
import unittest
from candidate_tool import legacy_result, resolve
from hard100.scenes import make_scene


class CandidateLookup(unittest.TestCase):
    def setUp(self):
        self.state,self.names=make_scene(1,selected="A")

    def call(self,text,**filters):
        return resolve(json.dumps({"查找":filters},ensure_ascii=False),self.state,text)

    def test_same_order_excludes_anchor(self):
        res=self.call("当前同一订单里的另一件要退",同单其他=True)
        self.assertEqual(res["candidates"],[self.names["C"]])
        self.state["当前草稿选中"]=None
        self.assertEqual(self.call("当前同一订单里的另一件要退",同单其他=True)["action"],"clarify")

    def test_evidence_and_zero_match(self):
        self.assertEqual(self.call("退黑色耳机",商品="耳机",明细=self.names["A"])["action"],"clarify")
        self.assertEqual(self.call("退学校的黑色耳机",地址="学校",商品="耳机")["action"],"clarify")
        missing=self.call("退蓝色耳机",颜色="蓝",商品="耳机")
        self.assertEqual((missing["action"],missing["candidates"]),("clarify",[]))

    def test_other_intent_passes_through(self):
        self.assertIsNone(resolve('{"其他":{}}',self.state,"查看原申请进度"))
        self.assertIsNone(self.call("不是学校那件",地址="学校"))

    def test_delivery_address_omitted_by_student(self):
        from lookup_eval.build import HERE, read
        for case in read(HERE/"addresses.jsonl"):
            with self.subTest(case=case["id"]):
                # 故意只传商品和颜色，覆盖学生漏填地址时的唯一、多解和零解。
                state=case["state"]
                message=case["user"]
                row=next(r for r in state["订单明细"] if r["商品"] in message and r["颜色"]+"色" in message)
                raw=json.dumps({"查找":{"商品":row["商品"],"颜色":row["颜色"]}})
                actual=resolve(raw,state,message)
                self.assertEqual(actual["action"],case["gold"]["action"])
                self.assertEqual(actual["item"],case["gold"]["item"])
                self.assertCountEqual(actual["candidates"],case["expected_candidates"])

    def test_location_mentioned_outside_an_affirmative_delivery_phrase(self):
        for message in ("我家人想退黑色耳机。","我想退送到学校附近的黑色耳机。",
                        "我想退送到学校或家的黑色耳机。","我想退送到学校的黑色耳机，但别办理。"):
            with self.subTest(message=message):
                self.assertEqual(self.call(message,商品="耳机",颜色="黑")["action"],"clarify")
        self.assertEqual(self.call("我想退送到学校的黑色耳机。",商品="耳机",颜色="黑",地址="家")["action"],"clarify")

    def test_ranked_suggestion_must_match_snapshot(self):
        text="学校收到的两件黑色耳机，我想退晚到的那件。"
        pred={"action":"select","item":self.names["E"]}
        self.assertEqual(legacy_result(pred,self.state,text)["item"],self.names["E"])
        pred["item"]=self.names["A"]
        self.assertEqual(legacy_result(pred,self.state,text)["action"],"clarify")

    def test_id_prefix_decides_field_and_keeps_other_clues(self):
        row=self.state["订单明细"][0]
        oid,lid=row["订单"],row["明细"]
        text=f"我要退订单{oid.lower()}里的明细{lid}。"
        r=self.call(text,商品=row["商品"],订单=lid)
        self.assertEqual(r["action"],"clarify")  # 用户没提品名，模型不能自行添加。
        r=self.call(text,明细=oid,订单=lid)
        self.assertEqual(r["filters"],{"订单":oid,"明细":lid})
        self.assertEqual(r["candidates"],[lid])

    def test_conflicting_or_partial_ids_cannot_narrow(self):
        a,b=self.names["A"],self.names["B"]
        for text in [f"我要退{a}或{b}",f"我要退X{a}",f"我要退{a}_foo",f"要退{a}或ABC{a}"]:
            with self.subTest(text=text):
                self.assertEqual(self.call(text,明细=a)["action"],"clarify")
        self.assertEqual(self.call(f"我要退{a}",明细=b)["action"],"clarify")
        wrong_order=next(row["订单"] for row in self.state["订单明细"] if row["明细"]==b)
        self.assertEqual(self.call(f"我要退{wrong_order}里的{a}",明细=a)["candidates"],[])

    def test_request_and_consultation_have_different_actions(self):
        lid=self.names["A"]
        apply=resolve(json.dumps({"查资格":{"订单":lid}}),self.state,f"我决定退{lid}，帮我办理。")
        self.assertEqual((apply["action"],apply["item"]),("select",lid))
        for text in [f"只问{lid}能退吗？",f"我想退的商品是{lid}，但先只查资格。"]:
            self.assertEqual(self.call(text,明细=lid)["action"],"eligible")
        self.assertIsNone(self.call(f"撤销{lid}的申请",明细=lid))

    def test_redundant_product_in_number_only_request(self):
        item=self.names["A"]
        for product in ("商品",item,item.lower()):
            with self.subTest(product=product):
                r=self.call(f"我决定退{item}，请帮我办理。",订单=item,商品=product)
                self.assertEqual((r["action"],r["item"],r["filters"]),("select",item,{"明细":item}))

    def test_real_product_constraint_is_preserved(self):
        item=self.names["A"]
        named=self.call(f"退明细{item}的耳机",商品="耳机")
        self.assertEqual(named["filters"]["商品"],"耳机")
        conflict=self.call(f"退明细{item}的充电器",商品="充电器")
        self.assertEqual(conflict["candidates"],[])
        for name in ("显卡","充电器"):
            ambiguous=self.call(f"我要退{item}的{name}",商品="商品")
            self.assertEqual(ambiguous["action"],"clarify")
        invented=self.call(f"退明细{item}",商品=self.names["B"])
        self.assertEqual(invented["action"],"clarify")
