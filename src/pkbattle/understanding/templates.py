"""战斗日志语义模板（配置驱动，支持热加载）。

和 `data/events.json` 的区别：
    - 本模块是**识别之后**的语义解析（tag 已经由 pipeline 拼好）；
    - 模板在 `config/log_analysis.json`，改完保存 0.5s 内生效；
    - 支持两种写法：`text`（可读，`{名字}` 自动变非贪婪分组）/ `re`（原生正则）。

匹配顺序：
    priority 降序 → 固定字面量长度降序（越具体的先匹配，
    比如「对手的X使出了Y」一定先于「X使出了Y」）。
未命中不猜：返回 matched=False，由上层记录到待补模板列表。
"""
import re
import unicodedata
from dataclasses import dataclass, field

SIDE_MAP = {
    "我方": "my", "my": "my",
    "对方": "opp", "opp": "opp",
    "对手": "opp",
}

_NUM_FIELDS = ("cur", "max", "pct", "cur2", "max2", "pct2",
               "pct_bare", "pct2_bare", "value", "slot")


@dataclass
class ParsedLine:
    kind: str = "text"
    template_id: str = ""
    fields: dict = field(default_factory=dict)
    side: str = ""
    ts: str = ""
    matched: bool = False
    note: str = ""


def _text_to_re(text):
    """`对手的{actor}使出了{move}!` -> 编译用正则；`{x}` 变非贪婪分组。"""
    parts = re.split(r"(\{\w+\})", text or "")
    out = []
    for part in parts:
        if len(part) > 2 and part.startswith("{") and part.endswith("}"):
            out.append("(?P<%s>.+?)" % part[1:-1])
        elif part:
            out.append(re.escape(part))
    # 结尾容忍 OCR 噪声：实测有「脚下传来了奇妙的感觉！—」「…！··」
    return "^" + "".join(out) + r"[\s!！。.·—…]*$"


def _literal_len(rx):
    """粗略估计“固定字面量”有多少字：越具体越优先。"""
    txt = re.sub(r"\(\?P<\w+>", "", rx or "")
    txt = re.sub(r"\(\?:", "", txt)
    txt = re.sub(r"[().*+?\[\]\\^$|{}]", "", txt)
    return len(txt)


class LineTemplates:
    """模板注册表。输入一行正文（已剥时间戳），输出 ParsedLine。"""

    def __init__(self, config):
        self.config = config or {}
        self.errors = []
        self.compiled = []
        self.phrases = []
        self._ts_re = None
        self._noise_suffix = []
        self._ts_cfg = ""
        self.compile()

    # ---- 编译 ------------------------------------------------------------
    def compile(self):
        match_cfg = self.config.get("match") or {}
        self._ts_cfg = match_cfg.get("strip_timestamp") or r"^\[(\d{1,3}:\d{2})\]\s*"
        try:
            self._ts_re = re.compile(self._ts_cfg)
        except re.error:
            self._ts_re = re.compile(r"^\[(\d{1,3}:\d{2})\]\s*")
        self._noise_suffix = [s for s in (match_cfg.get("noise_suffix") or []) if s]

        items = []
        for spec in (self.config.get("templates") or []):
            if not isinstance(spec, dict) or not spec.get("enabled", True):
                continue
            tid = str(spec.get("id") or "")
            rx = spec.get("re")
            text = spec.get("text")
            if not rx and text:
                rx = _text_to_re(text)
            if not rx:
                continue
            try:
                cre = re.compile(rx)
            except re.error as exc:
                self.errors.append("%s 正则错误: %s" % (tid or rx, exc))
                continue
            emit = spec.get("emit") or {}
            try:
                prio = int(spec.get("priority", 0) or 0)
            except (TypeError, ValueError):
                prio = 0
            lit = len(text) if text else _literal_len(rx)
            items.append((prio, lit, tid, cre, emit, spec.get("note") or ""))
        items.sort(key=lambda x: (-x[0], -x[1]))
        self.compiled = items

        phrases = []
        for item in ((self.config.get("effects") or {}).get("phrases") or []):
            text = item.get("text")
            if not text:
                continue
            try:
                cre = re.compile(_text_to_re(text))
            except re.error as exc:
                self.errors.append("phrase 正则错误(%s): %s" % (text, exc))
                continue
            phrases.append((item, cre))
        self.phrases = phrases

    # ---- 规范化 ----------------------------------------------------------
    def normalize(self, raw):
        """全角→半角(NFKC)、剥 [mm:ss]、去尾巴噪声。返回 (ts, 正文)。"""
        text = unicodedata.normalize("NFKC", raw or "").strip()
        ts = ""
        if self._ts_re is not None:
            m = self._ts_re.match(text)
            if m:
                ts = m.group(1) if m.lastindex else (m.groupdict().get("ts") or "")
                text = text[m.end():].strip()
        for suffix in self._noise_suffix:
            if text.endswith(suffix):
                text = text[:-len(suffix)].strip()
        return ts, text

    # ---- 解析 ------------------------------------------------------------
    def parse(self, text):
        text = (text or "").strip()
        if not text:
            return ParsedLine(kind="text", matched=False)
        for prio, lit, tid, cre, emit, note in self.compiled:
            m = cre.match(text)
            if not m:
                continue
            fields = {}
            for key, value in m.groupdict().items():
                if value is None:
                    continue
                value = value.strip() if isinstance(value, str) else value
                if key in _NUM_FIELDS and str(value).isdigit():
                    value = int(value)
                fields[key] = value
            # emit 里的附加参数（sub/split/result…）一并交给处理器
            for key, value in emit.items():
                if key in ("kind", "side") or key in fields:
                    continue
                fields[key] = value
            side = SIDE_MAP.get(str(emit.get("side") or fields.get("side") or ""), "")
            return ParsedLine(kind=str(emit.get("kind") or "text"),
                              template_id=tid, fields=fields, side=side,
                              matched=True, note=note)
        for item, cre in self.phrases:
            m = cre.match(text)
            if not m:
                continue
            fields = {k: v for k, v in m.groupdict().items() if v is not None}
            fields["value"] = item.get("value") or ""
            fields["resolve"] = item.get("resolve") or ""
            side = SIDE_MAP.get(str(item.get("side") or ""), "")
            return ParsedLine(kind=str(item.get("kind") or "field"),
                              template_id="phrase", fields=fields, side=side,
                              matched=True)
        return ParsedLine(kind="text", matched=False)

    # ---- 自查 ------------------------------------------------------------
    def template_ids(self):
        return [item[2] for item in self.compiled]
