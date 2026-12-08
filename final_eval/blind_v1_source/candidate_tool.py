"""只读订单候选查询。模型提取查询条件，后端从当前用户的订单快照交叉筛选。"""
import json
import re

from hard100.scenes import ACTIONS, qualification

FIELDS = ("商品", "颜色", "地址", "订单", "明细", "签收")
IDENTIFIERS = {"O":"订单","L":"明细"}
CODE = re.compile(r"(?<![A-Za-z0-9_])[OL][0-9]+(?![A-Za-z0-9_])",re.I|re.ASCII)
# 去掉编号后，只允许这些指称、动作及标点。剩余内容可能是用户给的品名或其他限定。
REFERENCE_WORDS = re.compile(
    r"(?:订单|明细|商品|编号|号码|里面|这条|这件|这笔|那条|那件|对应|"
    r"我|要|想|决定|退货|退|申请|请|帮忙|帮|办理|按|的|里|中|是|"
    r"只|先|查|一下|还能不能退|能否退|能退吗|资格|[\s，。！？、：,:;；.?!])*"
)
SYSTEM = """你为中文售后助手调用只读工具。用户要退/改退/寄回商品时调用“查找”，只问某件能否退时调用“查资格”。
输出一个JSON对象，顶层只写一个工具名，值是查询参数对象。参数可用 商品、颜色、地址、订单、明细、签收、同单其他。
只复制用户明说的肯定条件，不能猜编号。颜色去掉“色”。“同单其他”指当前选中明细所属订单的另一件，用 true 表示，后台负责找订单号。
示例：寄回送到家里的黑色耳机 -> {"查找":{"商品":"耳机","颜色":"黑","地址":"家"}}
同一张单子，退选中那件以外的另一件 -> {"查找":{"同单其他":true}}
退 O1256 里的水壶 -> {"查找":{"订单":"O1256","商品":"水壶"}}
查一下 L3812 能退吗 -> {"查资格":{"明细":"L3812"}}
通用政策、状态、撤销、暂停、条件选择、否定排除或时间比较等超出该查询表达能力时输出 {"其他":{}}。"""


def extraction_messages(message):
    return [{"role":"system","content":SYSTEM},{"role":"user","content":message}]


def clarify(reason):
    return {"action":"clarify","item":"","meaning":reason}


def direct_item_request(message):
    """识别整句指向单个明细的请求。品名从原话保留，未知品名也必须参与核对。"""
    codes=list(CODE.finditer(message))
    if len(codes)!=1 or not codes[0][0].upper().startswith("L"):
        return None
    code=codes[0]
    left=message[:code.start()].strip()
    right=message[code.end():].strip().rstrip("。.!！").strip()
    verb=re.match(r"^(?:(?:先等等|等一下|我把两件弄反了|之前选错了)[。！!，,\s]+)?"
                  r"(?:这次)?(?:请帮我办理|请帮我退|我决定退|我想退|我要退|改退|退)\s*",left)
    if verb:
        left=left[verb.end():]
        right=right.removesuffix("的退货").strip()
    # 只核对描述完整的直接指称，把咨询、否定和复合请求留给通用意图处理。
    if re.search(r"能否|能不能|能退|可以|如何|如果|还是|或者|不要|不退|取消|撤销|申请号|[?？]",left+right):
        return None
    original_left=left
    left=re.sub(r"[，,\s]*(?:商品明细号?|明细号?|编号)?[：:\s]*$","",left).strip()
    if not verb and left and not re.search(r"[，,]\s*(?:商品明细号?|明细号?|编号)?[：:\s]*$",original_left):
        return None
    if re.search(r"(?:帮我|办理|先查|查询|退货|申请|确认|提交|暂缓|不想|不确定|明细号|订单号)",left+right):
        return None
    if right in ("这件","这一件","那件","那一件"):
        right=""
    else:
        right=re.sub(r"^(?:的|[，,]\s*(?:(?:商品名|品名|商品)(?:是|为|[：:])?)?)\s*","",right)
    if (left and right) or re.search(r"[，,。；;！!：:\n]",left+right):
        return None
    product=left or right
    if not verb and product and not re.fullmatch(r"[\w -]+",product):
        return None
    return ("查找" if verb else "查资格"),code[0].upper(),product


def lookup_item_request(request,state):
    operation,item,product=request
    filters={"明细":item}
    rows=match_candidates(state,filters)
    if rows and product and product!=rows[0]["商品"]:
        # 允许“黑色耳机”等目录描述，但所有用户给出的限定都须匹配这条明细。
        description=catalog_description(product,state)
        if not description or any(rows[0][key]!=value for key,value in description.items()):
            return {**clarify("明细号和商品描述不一致，请核对后再选择。"),
                    "filters":{**filters,"商品":product},"candidates":[]}
        filters.update(description)
    elif product:
        filters["商品"]=product
    return candidate_result(state,filters,operation,rows)


def changes_selection(message, state, question):
    # 只处理本轮用户原话；询问能否改选、明确表示不改，都保留原确认。
    if re.search(r"(?:怎么|如何|能否|能不能|不能|能|可以|如果|假如|不用|不想|不要|不必|不打算)(?:再)?(?:改|换)|不改|不换",message):
        return False
    if re.search(r"改(?:退|选|成|为|主意|一下|一件)|换(?:退|成|一件|另一|那件)|还是退|"
                 r"等等|等一下|先别提交|先不提交|先别退|不退了|不想退了|不要退了|取消退货|先暂停",message):
        return True
    selected=state["当前草稿选中"]
    if not selected:
        return False
    request=direct_item_request(message)
    if request and request[0]=="查找" and request[1]!=selected:
        return True
    if question and question.get("picked")==selected:
        answer=answer_question(question,state,message,False)
        if answer and selected not in answer["candidates"]:
            return True
    if numbered_operation(message)=="查找":
        row=next(r for r in state["订单明细"] if r["明细"]==selected)
        for match in CODE.finditer(message):
            token=match[0].upper()
            if token!=row[IDENTIFIERS[token[0]]]:
                return True
        for other in state["订单明细"]:
            if other["地址"]!=row["地址"] and re.search(r"(?:送到|寄到|退)"+re.escape(other["地址"])+r"(?:的|那件)",message):
                return True
    return False


def answer_question(question, state, message, change):
    """短回答必须完整指向上次提问的一个选项，只在当时的候选内查。"""
    field=question["field"]
    rows=[r for r in state["订单明细"] if r["明细"] in question["candidates"]]
    answer=message.strip().rstrip("。.!！").strip()
    if change:
        answer=re.sub(r"^(?:(?:等等|等一下)[，, ]*)?(?:改成|改选|改退|还是退|换成)(?:送到|寄到)?","",answer)
    answer=re.sub(r"^(?:对的|对|没错|是的|嗯)[，,\s]+|^(?:我记得很清楚|印象很清楚|确定了)[，,\s]*","",answer)
    answer=re.sub(r"^(?:我说的是|我指的是|我选的是|我选|就是|选|是)","",answer).strip()
    # 顺序与界面列出的字段值一致。多个明细共享同一选项时仍需再区分。
    values=list(dict.fromkeys(r[field] for r in rows))
    ordinal=re.fullmatch(r"(?:第([一二三四五六七八九]|[1-9][0-9]*)(?:个|项)|([前后])者)",answer)
    if ordinal:
        position,relative=ordinal.groups()
        if relative:
            index=("前","后").index(relative) if len(values)==2 else -1
        else:
            index=int(position)-1 if position.isascii() else "一二三四五六七八九".index(position)
        answer=values[index] if 0<=index<len(values) else ""
    for value in values:
        option=re.escape(value)+(r"(?:色)?" if field=="颜色" else "")
        if re.fullmatch(option+r"(?:的?(?:这|那)(?:一)?(?:件|个|副)|的|收到的那个)?",answer):
            matched=[r for r in rows if r[field]==value]
            filters={**question["filters"],field:value}
            return candidate_result(state,filters,question["operation"],matched)
    inconclusive=re.fullmatch(r"(?:我)?(?:记不清|不确定|分不清|拿不准|不知道)(?:了|是哪件)?",answer)
    options="|".join(re.escape(value) for value in values)
    negative=re.fullmatch(rf"(?:我说的)?不是(?:{options})(?:色)?(?:的?[那这]一?件)?",answer)
    option=rf"(?:{options})(?:色)?(?:的?[那这]一?件)?"
    alternatives=re.fullmatch(rf"(?:可能是)?{option}[，, ]*(?:或(?:者)?(?:是)?|还是|也可能是){option}",answer)
    unknown_reference=re.fullmatch(r"[\u4e00-\u9fff]{1,8}(?:那件|这件)",answer) and not re.search(r"退|换|寄|送|改",answer)
    if ordinal or inconclusive or negative or alternatives or unknown_reference:
        return candidate_result(state,question["filters"],question["operation"],rows)
    return None


def numbered_operation(message):
    """仅在用户原话明确时修正工具类型。咨询措辞与暂缓办理优先。"""
    if re.search(r"能不能退|可不可以退|能否退|是否.{0,5}可退|能退[吗么]|可以退[吗么]|"
                 r"(?:只|先)(?:想|是)?(?:问|查|看|了解|咨询)|(?:暂时|先)不(?:申请|办)",message):
        return "查资格"
    if re.search(r"不退|不想|不办|不申请|不打算|不改|不换|别改|别办|不能|能改|可以改|如果|假如|打算|考虑|以前|原本|能不能|怎么|如何|[吗么?？]",message):
        return None
    if re.search(r"^我要给[^，。！？?]+办退货[。！! ]*$|(?:我要|我决定|决定要|请帮我|帮我|改为|要求)退|(?:改退|应该退)(?:商品|明细|编号|订单|[OL]\d)|想退的(?:商品|明细)|"
                 r"我准备退掉(?:[，,。！!]|$)|(?:请|帮我|麻烦)(?:帮我)?办理|(?:申请|办理)退货|退货.{0,20}(?:办理|来办)",message):
        return "查找"
    return None


def number_filters(message,filters):
    """以原话里的完整编号确定字段。模型提供了用户没提到的编号时，保持待核对。"""
    matches=list(CODE.finditer(message))
    if len(matches)!=len(re.findall(r"[OL][0-9]+",message,re.I|re.ASCII)):
        return None
    tokens={m[0].upper() for m in matches}
    result=filters.copy()
    for key in IDENTIFIERS.values():
        if key in result:
            value=result.pop(key)
            if not isinstance(value,str) or value.upper() not in tokens:
                return None
    for token in tokens:
        key=IDENTIFIERS[token[0]]
        if key in result:
            return None
        result[key]=token
    return result


def match_candidates(state, filters):
    rows=state["订单明细"]
    if filters.get("同单其他"):
        anchor=next((r for r in rows if r["明细"]==state["当前草稿选中"]),None)
        if anchor is None:
            return []
        rows=[r for r in rows if r["订单"]==anchor["订单"] and r["明细"]!=anchor["明细"]]
    return [r for r in rows if all(r[k]==v for k,v in filters.items() if k in FIELDS)]


def explicit_delivery_address(message, filters, address):
    """只补肯定的收货描述。整句还含否定、备选或其他未核实的修饰语时继续核对。"""
    product=filters.get("商品")
    if not product:
        return False
    color=filters.get("颜色")
    description=(re.escape(color)+"色" if color else "")+re.escape(product)
    request=r"(?:我想申请退货|我想退货|我要退货|请帮我退|我想退|我要退|退)"
    phrase=r"(?:配送到|送到|寄到)"+re.escape(address)+r"的(?:那件|这件)?"+description
    return re.fullmatch(f"(?:{request}{phrase}|{phrase}[，, ]*{request})[。.!！]?",message.strip()) is not None


def catalog_description(text,state):
    """从当前账户目录完整匹配商品描述，保留颜色和收货地。"""
    def options(key):
        values={r[key] for r in state["订单明细"] if r[key]}
        return "|".join(re.escape(v) for v in sorted(values,key=len,reverse=True)) or r"(?!)"
    phrase=(rf"(?:(?:配送到|送到|寄到)(?P<地址>{options('地址')})的(?:那件|这件)?)?"
            rf"(?:(?P<颜色>{options('颜色')})色)?(?P<商品>{options('商品')})")
    m=re.fullmatch(phrase,text)
    return {key:value for key,value in m.groupdict().items() if value} if m else {}


def delivery_description(message,state):
    # 只剥离办理请求的外层措辞，剩下的整个短语必须恰好匹配，防止吞掉否定或备选。
    text=message.strip().rstrip("。.!！")
    text=re.sub(r"[，,]\s*(?:麻烦|请帮我|帮我)(?:找出来|找找|定位|看看订单)$","",text)
    text=re.sub(r"^(?:我这边要申请退货[，, ]*(?:商品是)?|我决定退|我想退|我要退|请帮我退|麻烦办一下|我要给|退货选)","",text)
    text=re.sub(r"(?:的退货|办退货|我准备退掉|[，, ]*(?:帮我找找|这件我打算寄回去|我想申请退货|我要退货))$","",text)
    return catalog_description(text,state)


def resolve(raw, state, message):
    """None 表示交给原有的非定位意图处理。未核实条件的请求不能缩小候选。"""
    try:
        call=json.loads(raw)
    except (ValueError,TypeError):
        call=None
    unresolved=clarify("还需要核对查询条件。请补充商品、收货地或明细编号。")
    if not isinstance(call,dict) or len(call)!=1:
        return unresolved
    operation,filters=next(iter(call.items()))
    numbered=bool(CODE.search(message))
    requested=numbered_operation(message) if numbered else None
    if operation=="其他" and filters=={}:
        return None
    if operation not in {"查找","查资格"} or not isinstance(filters,dict):
        return unresolved
    if set(filters)-set(FIELDS)-{"同单其他"}:
        return unresolved
    # 以下表达需要排除、比较或改变办理意图，不能当作等值条件查询。
    if re.search(r"不是|不要|除了|排除|记不清|不确定|最早|最晚|晚到|早到|撤销|取消|暂停|进度|申请号|"
                 r"不想退|不退了|不打算退",message):
        return None
    description=delivery_description(message,state)
    validated=number_filters(message,filters)
    if validated is None:
        # 用户未给编号、整句描述可核实时，只允许用描述重新提出多选问题。
        # 用户给出的编号（含残缺的编号）始终走原有的严格校验。
        if description and not re.search(r"[OL][0-9]+",message,re.I|re.ASCII):
            candidates=match_candidates(state,description)
            non_ids={key:value for key,value in filters.items() if key not in IDENTIFIERS.values()}
            if len(candidates)>1 and all(key in description and description[key]==value for key,value in non_ids.items()):
                return candidate_result(state,description,numbered_operation(message) or operation,candidates)
        return clarify("编号有冲突或格式不完整，请核对订单号和商品明细号。")
    filters=validated
    if description:
        product=filters.get("商品")
        if isinstance(product,str) and product and product in description["商品"]:
            filters["商品"]=description["商品"]
        if "颜色" not in description and filters.get("颜色")=="无" and "无" not in message:
            del filters["颜色"]
        for key,value in description.items():
            filters.setdefault(key,value)
    product=filters.get("商品")
    if "明细" in filters and isinstance(product,str):
        identifiers={filters[k] for k in IDENTIFIERS.values() if k in filters}
        redundant=product=="商品" or product.upper() in identifiers
        if redundant and REFERENCE_WORDS.fullmatch(CODE.sub("",message).strip()) is not None:
            if not any(r["商品"]==product for r in state["订单明细"]):
                del filters["商品"]
    if requested:
        operation=requested
    relative=bool(re.search(r"另.{0,2}[一件条个]|另外",message) and
                  re.search(r"单|当前.{0,3}这笔|正选着的这笔",message))
    if "同单其他" in filters and type(filters["同单其他"]) is not bool:
        return unresolved
    if bool(filters.get("同单其他"))!=relative:
        return unresolved
    if not any(k in FIELDS for k in filters) and not relative:
        return unresolved
    for key in FIELDS:
        if key not in filters:
            continue
        val=filters[key]
        if key in IDENTIFIERS.values():
            continue  # number_filters 已按完整 token 验证、归类并统一大小写。
        if not isinstance(val,str) or not val or val not in message:
            return unresolved
        if key=="颜色":
            filters[key]=val.removesuffix("色")
    # 避免模型漏掉用户明说的编号、日期或目录里的另一个限制条件。
    dates=set(re.findall(r"\d{4}-\d\d-\d\d",message))
    if dates and dates!={filters.get("签收")}:
        return unresolved
    for key in ["商品","颜色","地址"]:
        values={r[key] for r in state["订单明细"] if r[key]}
        clues={v for v in values if (v+"色" if key=="颜色" else v) in message}
        # “耳机套”与“耳机”可能同时出现于目录，优先保留较长的明确表述。
        clues={v for v in clues if not any(v!=w and v in w for w in clues)}
        if key=="商品" and numbered and key not in filters and len(clues)==1:
            filters[key]=next(iter(clues))
        if key=="地址" and key not in filters and len(clues)==1:
            address=next(iter(clues))
            if explicit_delivery_address(message,filters,address):
                filters[key]=address
        if clues and clues!={filters.get(key)}:
            return unresolved
    return candidate_result(state,filters,operation,match_candidates(state,filters))


def candidate_result(state,filters,operation,candidates):
    ids=[r["明细"] for r in candidates]
    trace={"tool":"订单候选查询","filters":filters,"candidates":ids}
    if not candidates:
        return {**clarify("当前订单没有匹配项。请核对订单号或商品线索。"),**trace}
    if len(candidates)>1:
        for field in ("商品","颜色","地址","签收","订单","明细"):
            values=list(dict.fromkeys(r[field] for r in candidates))
            if len(values)>1 and all(values):
                question=f"有 {len(ids)} 件符合。请核对{field}，你指的是{'、'.join(values)}中的哪一个？"
                return {**clarify(question),**trace,"ask_field":field,"operation":operation}
    row=candidates[0]
    action=qualification(state,row)
    if action=="eligible" and operation=="查找":
        action="select"
    return {"action":action,"item":row["明细"],"meaning":ACTIONS[action],**trace}


def legacy_result(pred,state=None,message=""):
    # 兼容原工作台按签收先后选商品的请求。旧模型的建议仍须和实际订单极值一致。
    ranking=re.search(r"最早|最晚|晚到|早到",message)
    if state and ranking and pred["action"] in {"select","eligible","expired","existing","excluded","verify"}:
        if not re.search(r"不是|不要|除了|排除|记不清|不确定|另一|同单|[OL]\d+|\d{4}-\d\d-\d\d",message):
            rows=state["订单明细"]
            for key in ("商品","颜色","地址"):
                values={r[key] for r in state["订单明细"] if r[key] and (r[key]+"色" if key=="颜色" else r[key]) in message}
                if values:
                    rows=[r for r in rows if r[key] in values]
                if len(values)>1:
                    return clarify("请再核对你指的商品和收货地点。")
            if rows and all(r["签收"] for r in rows):
                pick=(min if ranking[0] in {"最早","早到"} else max)(r["签收"] for r in rows)
                matches=[r for r in rows if r["签收"]==pick]
                if len(matches)==1 and matches[0]["明细"]==pred["item"]:
                    action=qualification(state,matches[0])
                    if action=="eligible" and pred["action"]=="select":
                        action="select"
                    return {"action":action,"item":pred["item"],"meaning":ACTIONS[action],
                            "tool":"订单候选查询","candidates":[pred["item"]],"sort":ranking[0]}
    if pred["action"] in {"select","eligible","expired","existing","excluded","verify"}:
        return clarify("需要先核对订单候选，请说明要查询的明细或商品线索。")
    return {**pred,"meaning":ACTIONS[pred["action"]]}
