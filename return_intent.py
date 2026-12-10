"""Bounded, whole-utterance continuation grammar; item identity stays in server state.

This is a deterministic interaction guard, not evidence of model generalization.
Unknown or compound requests are left to the existing grounded lookup pipeline.
"""
import re
import unicodedata


REFERENCE = r"(?:这|那)(?:一)?(?:件|个|副)(?:商品)?"
REQUEST = re.compile(
    rf"(?:(?:那就|那|就|请|麻烦|帮我|请帮我|麻烦帮我))?"
    rf"(?:我)?(?:想要|想|要|需要|决定|决定要)?"
    rf"(?:退(?:货|掉)?(?:{REFERENCE})?(?:一下)?|(?:办理|申请)(?:一下)?退货)"
    rf"(?:吧|了)?"
)
HOLD = re.compile(
    rf"(?:(?:我)?(?:现在|暂时|先))?(?:我)?"
    rf"(?:不想|不要|不|先别|别)(?:再)?(?:退(?:货|掉)?(?:{REFERENCE})?|办理(?:退货)?|办)"
    rf"(?:了|吧)?|(?:先)?(?:等等|等一下|暂停)(?:一下)?"
)
CONSULT = re.compile(rf"(?:{REFERENCE})?(?:还)?(?:能退吗|能退么|能不能退|可以退吗|能否退)")


def continuation_intent(message):
    text = unicodedata.normalize("NFKC", message).strip().rstrip("。.!！ ").strip()
    text = re.sub(r"^(?:好|好的|嗯|对)[,，\s]+", "", text)
    if HOLD.fullmatch(text):
        return "hold"
    if REQUEST.fullmatch(text):
        return "return"
    if CONSULT.fullmatch(text.rstrip("?？")):
        return "consult"
    return None
