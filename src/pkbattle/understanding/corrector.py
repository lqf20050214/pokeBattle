"""落盘前纠错：用本局词表把 OCR 出来的名字 / 技能 / 特性改回标准名。

为什么放在 pipeline 里做：
    日志 txt 是复盘与补模板的第一手素材，名字错了后面全链路都跟着错
    （实测：`大狂拉` 会把「大狃拉」挤成没出场）。所以在写文件、发事件之前就纠正，
    事后分析拿到的是干净的文本。

只做「最小替换」：
    句式交给 `config/log_analysis.json` 的模板解析（和事后分析同一套规则），
    命中的字段（species / actor / target / move / attr）换成标准名写回原句，
    时间戳、标点、其它文字一律不动；模板没命中就原样返回（宁可不改）。
"""
import re
import threading

from .lexicon import Lexicon
from .templates import LineTemplates
from .vocab import BattleVocab

_TS_RE = re.compile(r"^\[\d{1,3}:\d{2}\]\s*")
_MAX_LOG = 200


class TextCorrector:
    """按本局词表做逐行纠错（线程内使用：worker 识别线程）。"""

    #: 处理的字段 → 语义；顺序有讲究：先定名字，技能才能用这只宝可梦的招式表
    _FIELDS = (("species", "species"), ("actor", "species"),
               ("target", "species"), ("move", "move"), ("attr", "attr"))

    def __init__(self, cfg=None):
        self.cfg = cfg
        self._lock = threading.Lock()
        self._version = None
        self._vocab = BattleVocab()
        self._lexicon = Lexicon()
        self._templates = LineTemplates({})
        self.corrections = []

    # ---- 词表 ------------------------------------------------------------
    def update(self, my_team=None, opp_team=None, my_slots=None, opp_slots=None,
               version=None):
        """重建词表（队伍/识别结果变化时调用）。返回是否有可用词表。"""
        if version is not None and version == self._version:
            return self.enabled()
        cfg_data = {}
        if self.cfg is not None and hasattr(self.cfg, "log_analysis"):
            try:
                cfg_data = self.cfg.log_analysis() or {}
            except Exception:
                cfg_data = {}
        with self._lock:
            self._lexicon.configure(cfg_data)
            self._templates = LineTemplates(cfg_data)
            self._vocab = BattleVocab(my_team=my_team, opp_team=opp_team,
                                      my_slots=my_slots, opp_slots=opp_slots)
            self._version = version
        return not self._vocab.empty()

    def enabled(self):
        return not self._vocab.empty()

    def canonical_species(self, raw, side):
        """原文 → 该侧标准名（只看本局闭集）；认不出返回空。"""
        raw = str(raw or "").strip()
        if not raw or not self.enabled():
            return ""
        with self._lock:
            lexicon, vocab = self._lexicon, self._vocab
        v = vocab.side(side)
        res = lexicon.resolve_species(raw, v.species, aliases=v.alias)
        return res.name if res.conf >= 0.80 else ""

    # ---- 纠错 ------------------------------------------------------------
    def fix(self, text):
        """→ 纠正后的文本（模板没命中 / 词表为空时原样返回）。"""
        raw_text = str(text or "")
        if not raw_text or not self.enabled():
            return raw_text
        with self._lock:
            tpl, lexicon, vocab = self._templates, self._lexicon, self._vocab
        ts, body = tpl.normalize(raw_text)
        if not body:
            return raw_text
        parsed = tpl.parse(body)
        if not parsed.matched:
            return raw_text

        match = _TS_RE.match(raw_text)
        prefix = match.group(0) if match else ""
        body_raw = raw_text[len(prefix):]
        if not body_raw:
            return raw_text

        side = self._guess_side(parsed, body_raw)
        v = vocab.side(side)
        # 先把特性/道具定下来：名字被读烂时靠「谁有这条特性」反查（保灰电的日照）
        attr_fix = self._attr_pair(parsed, lexicon, v)
        owner = v.owner_of(attr_fix[2], attr_fix[1]) if attr_fix else ""
        out = body_raw
        actor = ""
        for field, kind in self._FIELDS:
            value = parsed.fields.get(field)
            if not isinstance(value, str) or not value:
                continue
            if kind == "attr":
                pairs = ([(attr_fix[0], attr_fix[1])]
                         if attr_fix and attr_fix[0] != attr_fix[1] else [])
            else:
                pairs = self._pairs(kind, value, side, actor, parsed,
                                    lexicon, vocab, owner, field)
            if kind == "species" and field == "actor" and pairs:
                actor = pairs[0][1]
            # 逐段替换（只动名字本身）：原文里的全角标点/其它文字保持原样
            for old, new in pairs:
                if old and new and old != new and old in out:
                    out = out.replace(old, new, 1)
        return prefix + out

    # ---- 内部 ------------------------------------------------------------
    @staticmethod
    def _guess_side(parsed, body):
        if parsed.side in ("my", "opp"):
            return parsed.side
        return "opp" if "对手的" in body else "my"

    def _attr_pair(self, parsed, lexicon, vocab):
        raw = parsed.fields.get("attr")
        if not isinstance(raw, str) or not raw:
            return None
        kind, name, conf = lexicon.classify_attribute(
            raw, vocab.abilities, vocab.items)
        if conf < 0.80 or not name:
            return None
        if name != raw:
            self._record(kind, raw, name, "roster_fuzzy", conf)
        return raw, name, kind

    def _pairs(self, kind, value, side, actor, parsed, lexicon, vocab,
               owner="", field=""):
        """→ [(原文片段, 标准名)]；没有可纠正的就返回空。"""
        v = vocab.side(side)
        if kind == "species":
            out = []
            for token in self._split_species(value, parsed):
                fixed = self._fix_species(token, lexicon, v)
                if (not fixed and owner and field in ("species", "actor")
                        and len(token) >= 2):
                    fixed = owner               # 名字读烂：按唯一拥有该特性反查
                    self._record("species", token, owner, "ability_owner", 0.80)
                if fixed and fixed != token:
                    out.append((token, fixed))
            return out
        if kind == "move":
            res = lexicon.resolve_move(value, v.moves_for(actor))
            if res.conf >= 0.80 and res.name and res.name != value:
                self._record("move", value, res.name, res.method, res.conf)
                return [(value, res.name)]
            return []
        return []

    @staticmethod
    def _split_species(value, parsed):
        """一句话里可能有两三个名字（`A和B` / `上吧！A！B！`）。"""
        split = str(parsed.fields.get("split") or "")
        seps = {"和": "和", "!": "！!"}.get(split, "和！!")
        # 中文物种名最短 2 字：单字是 OCR 尾巴噪声，不参与纠错
        return [p for p in re.split("[%s]" % re.escape(seps), value)
                if len(p) >= 2]

    def _fix_species(self, raw, lexicon, vocab):
        text = raw.strip()
        if not text:
            return ""
        res = lexicon.resolve_species(text, vocab.species, aliases=vocab.alias)
        if res.conf < 0.80 or not res.name or res.name == text:
            return ""
        if res.name in text:            # 只是带了修饰语，标准名本身已经在里面
            return ""
        self._record("species", text, res.name, res.method, res.conf)
        return res.name

    def _record(self, kind, raw, fixed, method, conf):
        if len(self.corrections) >= _MAX_LOG:
            return
        self.corrections.append({"kind": kind, "raw": raw, "fixed": fixed,
                                 "method": method, "conf": round(float(conf), 2)})

