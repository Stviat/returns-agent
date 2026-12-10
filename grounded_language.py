"""Conservative compositional parsing of complete, catalogue-grounded requests.

No substring-only intent inference: every non-punctuation token must belong to
an accepted request envelope or an explicit product/date/address description.
Unknown qualifications and negation therefore remain unresolved.
"""
import re
from itertools import permutations

WEEKDAY = r"(?:周|星期|礼拜)[一二三四五六日天]"


def parse_request(message, state):
    text = message.strip().rstrip("。.!！").strip()
    envelopes = [
        ("查找", r"(?:请|麻烦|想)?(?:帮我)?(?:申请|办理|办一下)退货[，,:：。]\s*(?:我说的是|商品是|是)?(?P<description>.+?)(?:[，,](?:请)?(?:先)?帮我(?:找出来|核对商品|确认商品))?"),
        ("查找", r"我有(?:一)?[个件副台把双](?P<description>.+?)(?:要|想)(?:办|办理|申请)退货"),
        ("查找", r"(?:请帮我退|麻烦退|我想退|我要退|我决定退|退)(?:一下)?(?P<description>.+)"),
        ("查找", r"(?P<description>.+?)(?:我想退|我要退)[，,](?:选|就选)(?P<detail>.+)"),
        ("查找", r"(?P<description>.+?)[，,](?:请|麻烦)?(?:帮我)?(?:申请|办理|办一下)退货"),
        ("查资格", r"(?:请问|我想问一下|只问一下)?(?P<description>.+?)(?:还能退吗|还能退么|可以退吗|能不能退|能否退)[？?]?"),
    ]
    def options(key):
        values = {r[key] for r in state["订单明细"] if r[key]}
        return "|".join(re.escape(v) for v in sorted(values, key=len, reverse=True)) or r"(?!)"
    product = rf"(?:一?[件个副台把双])?(?:(?P<颜色>{options('颜色')})色的?)?(?P<商品>{options('商品')})"
    day = rf"(?:是)?(?P<day>{WEEKDAY}|\d{{4}}-\d\d-\d\d)(?:那天)?(?:签收|收到|送达|到)的?(?:那一?[件个副台把双])?"
    place = rf"(?:配送到|送到|寄到|送至|收在)(?P<地址>{options('地址')})(?:的)?(?:那|这)?(?:件|台|副)?"
    separator = r"[，,\s]*"
    for operation, envelope in envelopes:
        outer = re.fullmatch(envelope, text)
        if not outer:
            continue
        description = outer["description"]
        if outer.groupdict().get("detail"):
            description += "，" + outer["detail"]
        for components in ((product,), (day, product), (place, product), (day, place, product)):
            for order in permutations(components):
                match = re.fullmatch(separator.join(order), description)
                if match:
                    return operation, {k:v for k,v in match.groupdict().items() if v}
    return None
