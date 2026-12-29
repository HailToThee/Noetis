"""译文语言：论文翻成哪种语言。默认中文；设置里可以改，每篇论文第一次翻译时记下当时的语言。

数据格式不变：译文仍然存在 zh / caption_zh / title_zh 这些字段里，字段名只是历史叫法。
"""
from __future__ import annotations

import re

# 判断“读者这句提问用什么语言”之前，先剔掉不属于提问本身的：代码块/行内代码、LaTeX、URL、大段引用。
_CODE = re.compile(r"```[\s\S]*?(?:```|$)|`[^`\n]+`")
_MATH = re.compile(r"\$\$[\s\S]*?(?:\$\$|$)|\\\[[\s\S]*?(?:\\\]|$)|\\\([\s\S]*?(?:\\\)|$)|\$[^$\n]+\$")
_URL = re.compile(r"(?:https?|ftp)://\S+|www\.\S+", re.I)
# 只剔够长的引号内容：短引号多半是被问的术语，长引号才是粘进来的原文。
_QUOTE = re.compile(r'"[^"]{20,}"|“[^”]{20,}”|「[^」]{20,}」|『[^』]{20,}』')
_KANA = re.compile("[぀-ゟ゠-ヿㇰ-ㇿ]")  # 平假名、片假名
_HANGUL = re.compile("[가-힯ᄀ-ᇿ㄰-㆏]")  # 谚文
_HANZI = re.compile("[㐀-䶿一-鿿豈-﫿]")  # 汉字（简繁共用）
_WORD = re.compile(r"[A-Za-z]+(?:['’\-][A-Za-z]+)*")

# 代码 → (界面上显示的名字, 提示词里怎么称呼, 英文名)
TARGETS = {
    "zh": ("简体中文", "中文", "Chinese"),  # i18n-ok 语言名
    "zh-Hant": ("繁體中文", "繁体中文（正體中文）", "Traditional Chinese"),  # i18n-ok
    "en": ("English", "英文（English）", "English"),  # i18n-ok 原文可能是任何语言，见 prompts.py 的 _EN
    "ja": ("日本語", "日语（日本語）", "Japanese"),  # i18n-ok
    "ko": ("한국어", "韩语（한국어）", "Korean"),  # i18n-ok
    "es": ("Español", "西班牙语（Español）", "Spanish"),  # i18n-ok
    "fr": ("Français", "法语（Français）", "French"),  # i18n-ok
    "de": ("Deutsch", "德语（Deutsch）", "German"),  # i18n-ok
    "it": ("Italiano", "意大利语（Italiano）", "Italian"),  # i18n-ok
}
DEFAULT = "zh"


def valid(code: str | None) -> str:
    return code if code in TARGETS else DEFAULT


def of_paper(meta: dict | None, cfg: dict | None = None) -> str:
    """这篇论文的译文语言：翻过的用当时记下的，没翻过的用设置里的。"""
    meta = meta or {}
    if meta.get("target") in TARGETS:
        return meta["target"]
    if meta.get("title_zh"):  # 1.3 以前译的论文没记语言，都是中文
        return DEFAULT
    if cfg is None:
        from ..app import config
        cfg = config.load()
    return valid(cfg.get("target"))


def remember(ws, code: str | None) -> None:
    """导入时选了译文语言：记到这篇论文上。已经有译文的论文不改，免得一篇里混两种语言。"""
    if code not in TARGETS:
        return

    def apply(paper):
        meta = paper.setdefault("meta", {})
        if not meta.get("target") and not any(b.get("zh") or b.get("caption_zh") for b in paper.get("blocks", [])):
            meta["target"] = code
    ws.update("paper", apply)


def chinese(code: str | None) -> bool:
    """简体、繁体都按中文写提示词（中文标点、短标题按字数），繁体再加一条用字要求。"""
    return valid(code) in ("zh", "zh-Hant")


def prompt_name(code: str) -> str:
    return TARGETS[valid(code)][1]


def listing() -> list[dict]:
    return [{"id": k, "name": v[0]} for k, v in TARGETS.items()]


def detect_question_lang(text: str) -> str | None:
    """只看读者自己那句提问判断语言：引用的原文、代码、公式、URL 都不参与。

    优先级：假名→日语，谚文→韩语，两个以上汉字→中文，两个以上英文词→英文；
    空串、纯符号、公式、单个词或缩写看不出来，返回 None 让调用方走兜底语言。
    判成中文时统一返回 "zh"，简体还是繁体由 reply_lang 按论文/界面语言定。
    """
    if not isinstance(text, str) or not text.strip():
        return None
    skeleton = _URL.sub(" ", _MATH.sub(" ", _CODE.sub(" ", text))).strip()
    question = _QUOTE.sub(" ", skeleton).strip() or skeleton  # 整条都是引用时，引用本身就算提问
    if not question:
        return None
    if _KANA.search(question):
        return "ja"
    if _HANGUL.search(question):
        return "ko"
    if len(_HANZI.findall(question)) >= 2:
        return "zh"
    words = _WORD.findall(question)
    # 全是四个字母以内的大写缩写（TTT、RLHF）不算英文词，免得公式/代号被当成提问。
    if len(words) >= 2 and any(not (w.isupper() and len(w) <= 4) for w in words):
        return "en"
    return None


def _zh_variant(meta: dict) -> str:
    """判成中文时用简体还是繁体：论文记了中文译文语言就听论文的，否则听界面语言。"""
    if meta.get("target") in ("zh", "zh-Hant"):
        return meta["target"]
    from ..app import i18n
    return "zh-Hant" if i18n.lang() == "zh-Hant" else "zh"


def reply_lang(meta: dict | None, question: str = "") -> str:
    """问 AI、整理笔记用什么语言回答。提示词里的称呼。

    优先级：读者这句提问的语言 → 论文的译文语言（meta.target / title_zh）→
    设置里的译文语言 → 界面语言。不传 question 时保持老行为（译文语言 → 界面语言），
    notehelp 这类没有具体提问的调用点不受影响。
    """
    meta = meta or {}
    if question:
        code = detect_question_lang(question)
        if code:
            return prompt_name(_zh_variant(meta) if code == "zh" else code)
    if meta.get("target") in TARGETS:
        return prompt_name(meta["target"])
    if meta.get("title_zh"):  # 1.3 以前译的论文没记语言，都是中文
        return "中文"  # i18n-ok 提示词
    if question:
        # 提问看不出语种：没译过的论文按设置里的译文语言兜底，别跟着界面语言跑。
        from ..app import config
        target = config.load().get("target")
        if target in TARGETS:
            return prompt_name(target)
    from ..app import i18n
    return prompt_name(i18n.lang())
