import json
import unittest
from candidate_tool import answer_question, direct_item_request, resolve
from grounded_language import parse_request


class GroundedLanguage(unittest.TestCase):
    def setUp(self):
        self.state={"业务日":"2028-03-10","当前草稿选中":None,"订单明细":[
            {"商品":"透明胶枪","颜色":"蓝","地址":place,"签收":day,"订单":oid,
             "明细":lid,"商品限制":False,"申请":"无"}
            for place,day,oid,lid in [("门卫","2028-03-09","O71","L71"),("公寓","2028-03-08","O72","L72")]]}

    def test_composition_keeps_date_product_and_address_roles(self):
        for text in ("我要退透明胶枪，礼拜四收到的，送到门卫。",
                     "透明胶枪，2028-03-09那天签收的，麻烦办理退货。",
                     "我有个送到门卫的蓝色透明胶枪要办退货。",
                     "透明胶枪我要退，就选礼拜四到的那一把。",
                     "想办理退货。是收在门卫的透明胶枪。",
                     "麻烦退一下透明胶枪，寄到门卫的。",
                     "麻烦申请退货：商品是礼拜四收到的透明胶枪。"):
            with self.subTest(text=text):
                result=resolve(json.dumps({"查资格":{"地址":"礼拜四","颜色":"透明"}}),self.state,text)
                self.assertEqual((result["action"],result["item"]),("select","L71"))
                self.assertEqual(result["filters"]["商品"],"透明胶枪")
                self.assertNotEqual(result["filters"].get("地址"),"礼拜四")

    def test_full_match_rejects_unknown_or_compound_constraints(self):
        for text in ("我要退透明胶枪保护套", "我要退门卫附近的透明胶枪", "我要退透明胶枪但先别办理",
                     "我有个透明胶枪不想办退货", "如果能退透明胶枪就办理退货", "我要退透明胶枪或者耳机",
                     "麻烦申请退货：不是门卫的透明胶枪", "我要退上周四收到的透明胶枪"):
            with self.subTest(text=text):self.assertIsNone(parse_request(text,self.state))

    def test_consultation_and_candidate_ambiguity_are_preserved(self):
        result=resolve('{"查找":{}}',self.state,"请问送到公寓的透明胶枪能否退？")
        self.assertEqual((result["action"],result["item"]),("eligible","L72"))
        result=resolve('{"查资格":{}}',self.state,"我有个蓝色透明胶枪要申请退货")
        self.assertEqual(result["action"],"clarify")
        self.assertCountEqual(result["candidates"],["L71","L72"])

    def test_tail_does_not_admit_extra_constraints_or_wrong_choices(self):
        question={"field":"地址","candidates":["L71","L72"],"filters":{},"operation":"查找"}
        self.assertEqual(answer_question(question,self.state,"就是公寓那件，选这件。",False)["item"],"L72")
        self.assertEqual(answer_question(question,self.state,"我要的是公寓那个。",False)["item"],"L72")
        for text in ("公寓旁边，先选它", "不是公寓，先选它", "公寓那个，别选它", "公寓或者门卫，选它", "我要的不是公寓那个"):
            result=answer_question(question,self.state,text,False)
            self.assertTrue(result is None or result["action"]=="clarify")

    def test_explicit_change_names_new_item_and_rejects_compound_limits(self):
        self.assertEqual(direct_item_request("之前选的那件不办，换成明细L72，我要退这件。"),("查找","L72",""))
        for text in ("别改选明细L72", "改选明细L72可以吗", "改选明细L72，但不办理", "改选明细L72或L71"):
            result=direct_item_request(text)
            self.assertTrue(result is None or result[0]!="查找")
