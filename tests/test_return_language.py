import unittest
import json

from candidate_tool import answer_question, delivery_description, numbered_operation, resolve


class ReturnLanguage(unittest.TestCase):
    def setUp(self):
        self.state={"业务日":"2028-03-10","订单明细":[
            {"商品":"运动耳塞","颜色":"白","地址":place,"签收":"2028-03-09","订单":order,
             "明细":item,"商品限制":False,"申请":"无"}
            for place,order,item in [("前台","O10","L10"),("公寓","O20","L20")]]}

    def test_delivery_requires_whole_affirmative_description(self):
        self.assertEqual(delivery_description("我想退寄到前台的白色运动耳塞",self.state),
                         {"地址":"前台","颜色":"白","商品":"运动耳塞"})
        for text in ("我想退寄到前台附近的白色运动耳塞","我想退寄到前台或公寓的白色运动耳塞",
                     "不是寄到前台的白色运动耳塞","我想退寄到前台的白色运动耳塞保护套"):
            self.assertEqual(delivery_description(text,self.state),{})

    def test_short_answer_must_be_one_whole_option(self):
        question={"field":"地址","candidates":["L10","L20"],"filters":{"商品":"运动耳塞"},"operation":"查找"}
        self.assertEqual(answer_question(question,self.state,"就是公寓的那一件。",False)["item"],"L20")
        self.assertIsNone(answer_question(question,self.state,"印象很清楚，就是公寓旁边。",False))

    def test_spurious_id_can_only_recover_a_grounded_question(self):
        state=self.state
        text="白色运动耳塞我准备退掉，帮我看看订单。"
        for filters in ({"订单":"O999"},{"明细":"白色运动耳塞"}):
            raw=json.dumps({"查资格":filters})
            reply=resolve(raw,state,text)
            self.assertEqual((reply["ask_field"],reply["operation"],reply["candidates"]),("地址","查找",["L10","L20"]))
            for unsafe in ("寄到前台的"+text,"O10里的"+text,"XO10里的"+text,"可能是"+text):
                with self.subTest(unsafe=unsafe):
                    reply=resolve(raw,state,unsafe)
                    self.assertEqual((reply["action"],reply["item"]),("clarify",""))
                    self.assertNotIn("candidates",reply)
        conflict=resolve(json.dumps({"查找":{"明细":"O999","地址":"公寓"}}),state,text)
        self.assertNotIn("candidates",conflict)

    def test_option_answers_use_only_the_displayed_values(self):
        question={"field":"地址","candidates":["L10","L20"],"filters":{},"operation":"查找"}
        for text in ("对，就是公寓那件。","我指的是公寓","选公寓那个","第二个","后者"):
            with self.subTest(text=text):
                self.assertEqual(answer_question(question,self.state,text,False)["item"],"L20")
        for text in ("我记不清了","不是公寓","第三个","不是前台那件","可能是公寓，也可能是前台"):
            with self.subTest(text=text):
                result=answer_question(question,self.state,text,False)
                self.assertEqual((result["action"],result["item"],result["candidates"]),("clarify","",["L10","L20"]))
        question["operation"]="查资格"
        self.assertEqual(answer_question(question,self.state,"第一个",False)["action"],"eligible")

    def test_short_answer_can_leave_more_than_one_item(self):
        self.state["订单明细"].append({**self.state["订单明细"][0],"明细":"L30"})
        question={"field":"地址","candidates":["L10","L20","L30"],"filters":{},"operation":"查找"}
        result=answer_question(question,self.state,"我说的是前台。",False)
        self.assertEqual((result["action"],result["candidates"],result["ask_field"]),("clarify",["L10","L30"],"明细"))

    def test_change_and_qualify(self):
        self.assertEqual(numbered_operation("之前那件留着，我改退明细L20。"),"查找")
        self.assertEqual(numbered_operation("如果改退明细L20，能不能退？"),"查资格")
        self.assertIsNone(numbered_operation("不改退明细L20。"))
        self.assertIsNone(numbered_operation("可以改退明细L20吗"))

    def test_grounded_receipt_weekday_and_missing_evidence(self):
        state=self.state
        rows=state["订单明细"]
        rows[0]["签收"]="2028-03-09"  # Thursday
        rows[1]["签收"]="2028-03-08"
        raw='{"查找":{"商品":"运动耳塞","颜色":"黑","地址":"家"}}'
        self.assertEqual(resolve(raw,state,"我要退星期四签收的运动耳塞")["item"],"L10")
        rows[1]["签收"]=None
        self.assertEqual(resolve(raw,state,"我要退星期四签收的运动耳塞")["action"],"clarify")
        self.assertEqual(resolve(raw,state,"我要退上周四签收的运动耳塞")["action"],"clarify")

    def test_operation_survives_the_actual_question(self):
        for text,raw,wanted in [
            ("我想退白色运动耳塞。",'{"查资格":{"商品":"运动耳塞"}}',"select"),
            ("请问白色运动耳塞能退吗？",'{"查找":{"商品":"运动耳塞"}}',"eligible")]:
            reply=resolve(raw,self.state,text)
            question=dict(field=reply["ask_field"], candidates=reply["candidates"],
                          operation=reply["operation"],filters=reply["filters"])
            choice=answer_question(question,self.state,"就公寓。",False)
            self.assertEqual((choice["action"],choice["item"]),(wanted,"L20"))
