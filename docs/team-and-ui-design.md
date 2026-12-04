# 队伍面板 + 双方队伍识别 + 日志校验 —— 设计方案（已定稿，待开工）

> **历史设计稿**：其中 UI 部分为 Tk 时代设计，现行界面为 `src/pkbattle/ui_qt/`（Qt）；
> 队伍数据结构、识别流程与日志校验等业务设计仍然有效。

> 目标：把主界面改成「我方 6 只 | 视频 | 对方 6 只」的对战辅助布局；复用 PokePilot 的
> 队伍识别逻辑；在双打选人阶段自动截图识别对方队伍；对战时用双方队伍词表校验/收窄日志识别。
>
> 本文为设计定稿（2026-11-08），按 §8 的 P0→P1→P2→P3 顺序实施。

---

## 0. 结论先说（TL;DR）

1. **把 PokePilot 的必要源码拷进 pokeBattle，并做两处优化；运行时不需要 torch / easyocr。**
   - 队伍识别真正用到的只有：ResNet50 特征 + 参考精灵特征 + 属性图标 + `db.db` + 卡牌布局 JSON。
   - 拷贝 `detect_team` / `common/pokemon_builder.py` / `common/pokemon_detect.py` /
     `data/pokedb.py` / `roster_db.py` / `usage_db.py` 等必要模块，改成本工程的包路径。
   - 把 ResNet50 导出成 ONNX（约 90 MB），用**已有的 onnxruntime** 做特征推理；
     参考精灵特征在构建期一次性算好存 `.npz`。实测 ONNX 与 torch 特征的余弦距离差
     **0.0004**，排序等价。
   - 我方队伍 OCR 改用 pokeBattle 已有的 `OnnxRec`：**6 只 36 个文字区 1.3 s**；
     PokePilot 的 EasyOCR 同样内容实测 **189 s**。这是必须换的。
2. **PokePilot 的对方队伍检测逻辑本身可用**。用 `test.mp4` 的 75 s 画面、
   把右侧面板标定为 `x=1325,y=173,w=305,h=117,gap=8` 后，**6/6 全对**：
   Charizard / Venusaur / Farigiraf / Sylveon / Incineroar / Garchomp。
   ⚠️ 但它自带的 PC 布局坐标（x0=1554）对不上这段视频，**必须做布局标定**。
3. **触发点用现有的 `battle_start`（画面顶部「双打对战」）**，不是现在的
   `phase == PREP`（那个是战斗内选招菜单）。`test.mp4` 在 10 s 就已经同时显示
   双方 6 只，足够早。
4. **日志校验分两步**：
   - 第一步（本次做）：双方队伍 → 词表 → 对数识别结果做**整词匹配/纠错/标记**，
     并把队伍词表送进识别线程，作为名字槽/招式槽的候选集。
   - 第二步（后续做，已在 `docs/glyph-atlas-and-templates.md` 规划）：
     用这份词表建 L1 字模 + 模板解码，把单行从 200~400 ms 降到 1~3 ms。
     本次只预留接口，不硬塞。

---

## 1. 现状与实测依据

### 1.1 现有 pokeBattle

- 主界面：`ttk.PanedWindow`，左视频 + 右战斗文本。
- 识别：`BattleStartDetector` 命中「单打/双打对战」→ 开一局；
  `PhaseDetector` 在对战内分「准备·菜单/头像」和「对战」；
  `BattleTextDetector` 读底部战斗文本；`HPDetector` 读双方血量。
- 已有能力：ONNX PP-OCRv4 rec、ROI 标定、图片/视频源、缓存、测试视频。
- **没有**：队伍数据、宝可梦立绘、属性图标、招式/道具/特性知识库。

### 1.2 PokePilot 可复用的部分

| 模块 | 用途 | 依赖 |
|---|---|---|
| `detect_team/opponent_team/detect_opponents.py` | 对方 6 槽 → sprite/type1/type2 裁剪 → 识别 | ResNet50 |
| `detect_team/my_team/parse_team.py` | 我方 moves/stats 两页 → 6 张卡 OCR + 识别 | 卡牌布局 + OCR |
| `common/pokemon_detect.py` | 背景去除、属性图标匹配、特征余弦匹配 | torch/torchvision |
| `common/pokemon_builder.py` | detect/OCR/usage → 规范队伍 JSON；EV/性格反推 | sqlite |
| `data/pokedb.py` / `roster_db.py` / `usage_db.py` | `db/db.db` 读取层 | sqlite |
| `config/card_layout.json` | 我方两页的固定像素布局 | — |
| `config/opponent_team_layout.json` | 对方 6 槽的相对区域比例 | — |
| `sprites/champions*` / 属性图标 | 立绘与属性图标 | — |

### 1.3 已做的验证

- 对方队伍：`t075.jpg`（1920×1080）按正确面板坐标识别 **6/6**；
  各只 score 0.14~0.21，类型全对。
- 我方队伍：`screenshots/team/moves.png` + `stats.png`
  - PokePilot EasyOCR：**189.5 s**，结果正确。
  - pokeBattle `OnnxRec`：**1.33 s**，6 只昵称/特性/道具/4 招式全对；
    stats/EV **1.24 s**，仅 1 个 EV 的 `0` 被读成 `o`（用数字后处理解决）。
- ResNet50 特征：torch 2.11 CPU 与 ONNX 推理同图余弦距离 **0.00042**。

---

## 2. 总体架构

```
┌─────────────────────────────────────────────────────────────────────┐
│ App (Tk 主线程)                                                      │
│  ├─ MyTeamPanel       ← TeamStore.current()                         │
│  ├─ OppTeamPanel      ← OpponentService 事件                        │
│  ├─ 视频预览 / 战斗日志                                              │
│  └─ TeamContext（线程安全快照：my_team / opp_team / lexicon）        │
│         │                                                            │
│         │ 启动时传入        ▲ 事件队列 ("opponent_team"/"opponent_status")│
│         ▼                  │                                         │
│  AnalysisWorker（识别线程） │         OpponentService（一次性工作线程）│
│  ├─ 进程1..5 现有逻辑       │         ├─ 截当前帧                    │
│  ├─ TeamLexicon.snapshot() │         ├─ 队伍面板 6 槽裁剪            │
│  └─ LogValidator.validate()│         ├─ TeamDetector（ONNX ResNet50）│
│                            │         └─ PokemonBuilder → 队伍 JSON    │
└─────────────────────────────────────────────────────────────────────┘
```

**线程规则不变**：Tk 只在主线程；识别线程只投事件；对方识别单独起一次性线程，
不阻塞 `AnalysisWorker` 的文本/血量节奏。

### 2.1 新增模块（建议）

```
pokeBattle/
├─ src/pkbattle/
│  ├─ team/
│  │  ├─ __init__.py
│  │  ├─ models.py          # Team / TeamMember / 与 PokePilot JSON 互转
│  │  ├─ store.py           # data/teams/*.json CRUD、导入 PokePilot 槽位
│  │  ├─ context.py         # TeamContext（线程安全快照）
│  │  ├─ pokedb.py          # 移植 PokeDB/RosterDB/UsageDB（只读 sqlite）
│  │  ├─ builder.py         # 移植 PokemonBuilder（EV/性格/中文→英文）
│  │  ├─ feature.py         # ONNX ResNet50 特征 + 参考特征 .npz
│  │  ├─ detector.py        # 背景去除/属性匹配/6 槽识别（移植 pokemon_detect）
│  │  ├─ my_team.py         # moves/stats 截图 → 6 张卡（OCR 用 OnnxRec）
│  │  ├─ opponent.py        # 选人画面 6 槽 → 队伍
│  │  ├─ layout.py          # 队伍布局配置 + 标定换算
│  │  └─ lexicon.py         # 双方队伍 → 名字/招式/道具/特性词表 + 校验
│  ├─ ui/
│  │  ├─ app.py             # 改三栏 + 底部日志
│  │  ├─ team_panel.py      # 6 槽卡片（左右各一）
│  │  ├─ team_dialog.py     # 选择/导入/新建/编辑队伍
│  │  ├─ team_layout_editor.py # 对方 6 槽标定
│  │  └─ assets.py          # 立绘/属性图标加载 + ImageTk 缓存
│  └─ resources/team/       # 构建产物（见 §6）
├─ config/
│  ├─ teams.json            # 队伍目录/当前队伍/对手识别参数/词表参数
│  └─ team_layout.json      # 双方队伍布局（1920×1080 基准）
└─ data/teams/              # 队伍槽位 JSON（与 PokePilot 同构）
```

### 2.2 关键事件契约

| 事件 | payload | 说明 |
|---|---|---|
| `battle_start`（已有） | `{mode, source, text, conf}` | 命中「双打对战」→ 启动对方识别 watcher |
| `session_new`（已有） | `{path, mode}` | 复位本局 `opp_captured` |
| `phase`（已有） | `{phase, reason, ...}` | 不变 |
| `opponent_status` | `{state:"watching|recognizing|ok|partial|failed", valid, total, msg}` | 右栏状态 |
| `opponent_team` | `{team:{trainer_name,roster:[...]}, scores:[...], source}` | 右栏 6 卡 |
| `team_loaded` | `{side:"self"|"opp", team}` | 左/右栏刷新 |
| `text`（已有） | 增加 `tag:"verified|corrected|unknown"`、`raw` | 日志着色 |
| `ability`/`hp`（已有） | 同上增加 `tag` | 可选 |

---

## 3. UI 设计

### 3.1 已确认布局：保留右侧日志，左区拆成三块

```
┌──────────────────────────────────────────────────────────────────────────────┐
│ 采集源 [▼] 刷新 │ 区域配置 │ 开始识别 │ 测试视频 │ 新对局 │ 清空              │
├──────────────────────┬──────────────────────────────┬──────────────────────┬──────────────────┤
│ 我方队伍 6/6         │                              │ 对方队伍  未识别     │ 战斗文本         │
│ ┌──────────────────┐ │                              │ ┌──────────────────┐ │ ══════ 新对局 ═══ │
│ │ 立绘 名字  类型  │ │        视频预览 16:9         │ │ 立绘 名字  类型  │ │ [已校验] 炽焰... │
│ │      道具  招式▸ │ │                              │ │      道具  招式▸ │ │ [?] 权尾鳞甲...  │
│ └──────────────────┘ │                              │ └──────────────────┘ │                  │
│   ... 6 张           │                              │   ... 6 张           │  已记录 12 行     │
│ [选择队伍]           │                              │ 自动识别中 3/6       │                  │
├──────────────────────┴──────────────────────────────┴──────────────────────┴──────────────────┤
│ 状态栏：● 识别中   对局: 双打   阶段: 对战   已记录 12 行    [提示/警告]                     │
└──────────────────────────────────────────────────────────────────────────────┘
```

- 左区（原视频区域）横向三块：**我方 6 槽 | 视频 | 对方 6 槽**；右侧战斗文本位置不变。
- 队伍卡在 1440 宽时约 **220px**，在 1600/1920 下更宽；卡片内容做紧凑版（见 3.2）。
- 顶部采集源/按钮、测试模式条、底部状态栏都不变。
- 默认窗口建议从 1440×860 调到 **1600×900**，最小 1280×720；
  右侧日志可拖动分隔条调宽，左区三块按权重分配。
- 如果实际使用觉得视频太小，再提供「日志折叠」按钮，把右栏临时收起（不做成第二种布局）。

### 3.2 队伍卡片

每侧 6 张竖排，单张约 **300×96**（A 方案）：

```
┌──────────────────────────────────────────┐
│ ┌──────┐  喷火龙            ♂            │
│ │立绘  │  [火] [飞行]      道具: 喷火龙X │
│ │56×56 │  特性: 猛火      招式 4 ▸       │
│ └──────┘  HP 100%  (对战中有则显示)       │
└──────────────────────────────────────────┘
```

- 保持现有浅色界面：队伍卡用白/浅灰底 + 细边框，**不整体换深色**。
- 我方：蓝色左边条/标题；对方：洋红左边条/标题（借 PokePilot 的双方配色，但底色仍是浅色）。
- 类型用官方颜色的小圆角标签（火/飞行/草/毒…），立绘白底或透明底。
- 空槽：虚线框 +「空 / 等待识别」。
- 对方低置信度：卡片描边琥珀色 + 右上角「?」；仅状态提示，不做手动修正（本期）。
- 点击卡片：弹出详情（特性/道具/4 招式/能力值/EV/性格/克制表）。
- 立绘/属性图标来自内置资源；加载失败时用文字类型标签兜底。

### 3.3 选择/新建我方队伍

左栏标题右侧按钮「选择队伍…」→ 队伍管理窗口：

```
┌ 队伍管理 ─────────────────────────────────────────────┐
│ 已保存队伍                          [导入 PokePilot…] │
│ ┌───────────────────────────────────────────────────┐ │
│ │ ● 我的双打队      [6 个小立绘]      设为当前 编辑  │ │
│ │   沙暴队          [6 个小立绘]      设为当前 编辑  │ │
│ └───────────────────────────────────────────────────┘ │
│ [从截图新建队伍…]  [删除]  [关闭]                      │
└───────────────────────────────────────────────────────┘
```

**从截图新建队伍**（PokePilot 的 `parse_team_init` 逻辑）：

1. 选两张图：`moves.png`（能力页） + `stats.png`（状态页）；
   也可以点「截取当前画面…」在游戏里翻到两页各截一帧（不用先存文件）。
2. 后台跑：
   - `detect_cards`：6 张卡的立绘/属性 → ONNX ResNet50；
   - `move_cards`：昵称/特性/道具/4 招式 → `OnnxRec`；
   - `stat_cards`：6 项能力值 + 6 项加点 → `OnnxRec`；
   - `PokemonBuilder.infer_nature_and_evs` 反推性格/EV。
3. 草稿校对窗口：6 行，每行可编辑昵称/特性/道具/4 招式/能力值/加点/性格；
   OCR 低置信度字段标黄，保存时做中文名/招式/道具/特性模糊校验。
4. 保存到 `data/teams/<id>.json`，并设为当前队伍。

> 这一步的 OCR 是**秒级**（实测整队 6.2 秒，含 6 只立绘 + 36 块文字 + 性格/EV 反推），
> 比 PokePilot 的 EasyOCR（3 分钟）快一个数量级。

### 3.4 对方队伍识别与标定

右栏标题：「对方队伍 · 未识别 / 识别中 3/6 / 已识别 6/6」。
本期以**自动识别**为主；自动失败时右栏显示「识别失败，点此重试」作为低成本兜底
（不做逐槽手动图鉴修正）。

标定窗口（`team_layout_editor.py`）：

- 载入一张选人画面（文件或当前帧）；
- 拖一个矩形框住**右侧 6 槽的整体面板**；
- 设置行数 6、行间距（默认 8px）；
- 叠加显示 6 个槽位和 sprite/type1/type2 三个子区域；
- 子区域默认用 PokePilot 的相对比例，可拖角微调；
- 保存到 `config/team_layout.json`，主界面热加载。

**为什么必须标定**：PokePilot 的 PC 默认布局在这段 1920×1080 视频里偏右 37px，
直接套会把属性图标裁掉一半；标定后 6/6 全对。

---

## 4. 流程设计

### 4.1 开局

1. 选采集源（现有逻辑不变）。
2. 选择我方队伍（左栏；未选时启动识别会提示，但允许继续）。
3. 点「开始识别」→ `AnalysisWorker` 启动，`TeamContext` 带上当前我方队伍。

### 4.2 双打选人阶段 → 对方队伍

```
BattleStartDetector 命中「双打对战」
  → App 收到 battle_start(mode=double)
  → 若 config.opponent.auto=true 且本局未识别过：
        OpponentWatcher 启动（500 ms 轮询，最多 60 s）
          每拍：用 team_layout 的 panel ROI 做「6 槽是否都在」的廉价检查
                （每槽的饱和度/边缘密度/方差，阈值可标定）
          连续 2 拍 6/6 在场 → 截当前帧 → OpponentService（工作线程）
              → 6 槽裁剪 → ONNX 特征 + 属性图标 → 6 个 slug
              → PokemonBuilder(detect_data) → 队伍 JSON（含 usage 招式/道具/特性）
              → events.put(("opponent_team", ...))
          若有效槽 < min_valid_slots(默认 5) → 350 ms 后重试，最多 3 次
  → 右栏逐张填卡；状态改为「已识别 6/6」
  → 本局 opp_captured=true，不再自动截
```

- **自动重试**：有效槽 < min_valid_slots（默认 5）→ 350 ms 后重试，最多 3 次；
  仍失败则右栏状态改为「识别失败，点此重试」。
- **兜底**：右栏状态文字本身可点击，用当前帧重跑一次；不提供逐槽手动修正。
- **部分识别**：显示已识别的，缺的显示「?」，状态标「部分识别」。
- **不阻塞**：watcher 和识别都在独立线程；`AnalysisWorker` 继续跑战斗文本/血量。

### 4.3 日志识别 + 队伍校验

识别线程每读到一句：

```
raw_text = BattleTextDetector 的输出
val = TeamLexicon.validate(raw_text)
  ├─ 整词命中双方 12 只宝可梦 → actor/target 校正为规范名
  ├─ 整词命中招式/道具/特性（对方用 usage 列表，我方用精确配置）
  ├─ 命中固定句式模板 → 结构化 BattleEvent
  └─ 未命中 → 保留原文，标 unknown；绝不擅自改成队伍里的名字
emit("text", {text: val.text, raw: raw_text, tag: val.tag, ...})
session.add(val.text)  # txt 里写校正后的；raw 写 sidecar .jsonl
```

**词表来源**：

| 词类 | 来源 |
|---|---|
| 宝可梦 | 我方 roster + 对方 roster（12 只，含别名/昵称/形态） |
| 招式 | 我方精确 4 招 + 对方 usage top N（默认 pct≥1%，最多 8） |
| 道具 | 我方精确道具 + 对方 usage top N（最多 5） |
| 特性 | 我方精确特性 + 对方 usage top N（最多 3） |
| 固定词 | 句式模板里的固定段（使出了/倒下了/效果绝佳/……） |

**纠错策略（必须保守）**：

- 先做 NFKC/全半角/空格归一；精确匹配优先。
- 名字槽只在「双方 12 只」里找，**整词匹配**，不用整句编辑距离；
  歧义（top1-top2 < 0.05）→ 保留原文标 `?`。
- 招式/道具/特性：精确 → 去空格 → 唯一编辑距离 1 才纠正；否则保留。
- 未知名字**不硬改**。例如 `烈箭鹰` vs `烈箭雀` 必须靠上下文/字模分数，不能靠编辑距离。

### 4.4 「减少识别范围」的两级实现

**本次（P1）**：

- 词表进入识别线程，作为名字槽/招式槽的候选集；
- 日志行先用词表校验，未知行不重复重试、不刷屏；
- 为 `OnnxRec` 增加可选的 `allowed_chars`（把 logits 里非候选字置 -inf），
  只对「已匹配固定句式」的行启用，作为准确率兜底；
- 预留 `glyph_atlas` / `template_decode` 接口，不在本次硬做。

**后续（P2，解 AGENTS 四之六的阻塞）**：

- 用双方队伍词表建 L1 字模（固定段 + 候选名字），模板 DP 对齐；
- 名字槽在 ≤12 候选里重打分，固定段允许模板填充；
- 目标：单行 1~3 ms，≥80% 行不调 ONNX；
- 不劣化保证：候选 margin 不足/固定段命中率 <0.7/未收录句式 → 回退 ONNX。

> 注意：本次的「效率」主要体现在**准确率/去噪/少重复**；
> 真正把 200~400 ms 降到 1~3 ms 是 P2 的字模+模板，不能在本期承诺。

---

## 5. 数据模型与配置

### 5.1 队伍 JSON（与 PokePilot 兼容）

```json
{
  "id": "20261108_153000_myteam",
  "slot_name": "我的双打队",
  "source": "pokepilot|ocr|manual",
  "trainer_name": "",
  "created_at": "2026-11-08T15:30:00",
  "updated_at": "2026-11-08T15:30:00",
  "roster": [
    {
      "nickname": "", "name": "Charizard", "name_zh": "喷火龙",
      "slug": "charizard", "types": ["fire", "flying"],
      "sprite": "sprites/champions/Menu CP 0006.png",
      "ability": [{"name": "Blaze", "name_zh": "猛火"}],
      "held_item": [{"name": "Charizardite X", "name_zh": "喷火龙进化石X"}],
      "moves": [{"name": "Protect", "name_zh": "守住", "pct": 90.8}],
      "stats": {"hp": 161, "attack": 117, "defense": 145,
                 "sp_atk": 158, "sp_def": 126, "speed": 135},
      "evs": {"hp": 11, "attack": 0, "defense": 0,
               "sp_atk": 24, "sp_def": 1, "speed": 30},
      "nature": "sp_atk↑"
    }
  ]
}
```

- 直接兼容 PokePilot `data/my_team/*.json`（多出的 `id/source/时间` 被忽略）。
- 对方队伍同构；额外带 `scores`/`matched_team` 可选。

### 5.2 `config/teams.json`

```json
{
  "dir": "data/teams",
  "current_team_id": "",
  "pokepilot_dir": "D:/workproject/pokepilot",
  "opponent": {
    "auto": true,
    "settle_ms": 800,
    "watch_interval_ms": 500,
    "watch_timeout_s": 60,
    "presence_confirm": 2,
    "min_valid_slots": 5,
    "max_attempts": 3,
    "score_max": 0.30
  },
  "lexicon": {
    "usage_pct_min": 1.0,
    "max_moves": 8,
    "max_items": 5,
    "max_abilities": 3
  },
  "log": {
    "validation_sidecar": true,
    "unknown_tag": "?"
  }
}
```

### 5.3 `config/team_layout.json`

```json
{
  "_meta": {"reference_size": [1920, 1080], "updated_at": "2026-11-08"},
  "opponent": {
    "panel": [1550, 160, 305, 750],
    "panel_alternates": [[1325, 173, 305, 750]],
    "rows": 6,
    "gap": 8,
    "bg_color": [58, 0, 142],
    "regions": {
      "sprite": [0.20, 0.02, 0.40, 0.97],
      "type1":  [0.639, 0.13, 0.159, 0.42],
      "type2":  [0.815, 0.12, 0.159, 0.42]
    }
  },
  "my_team": {
    "card_layout": "resources/team/card_layout.json",
    "note": "PokePilot 的 1920×1080 固定像素布局，默认可用"
  }
}
```

`panel` 是整体面板；每槽 `h = (panel_h - (rows-1)*gap) / rows`；
`regions` 是槽内相对比例 `[x,y,w,h]`。`panel_alternates` 是同一局其它阶段的面板位置
（实测选人 `x≈1550` → 锁定后 `x≈1325`），watcher 逐个试、用第一个 6 槽齐全的。
`bg_color` 是卡片底色，构建参考特征时用它合成（换主题后要重建特征）。

### 5.4 配置管理

- 新增文件纳入 `ConfigManager.FILES`（`teams.json`、`team_layout.json`），继续 mtime 热加载。
- 队伍文件不走热加载；通过事件刷新。
- 缺 `team_layout.json` 时禁用自动识别，右栏提示「先标定对方队伍区域」。

---

## 6. 资源与依赖策略

### 6.1 运行时依赖

**不新增 Python 包**（除可选的 `onnx` 仅构建期）：

- `onnxruntime`（已有）：ResNet50 特征推理；
- `opencv` / `numpy` / `Pillow`（已有）：裁剪、背景去除、属性图标、Tk 显示；
- `sqlite3`（标准库）：`db.db`。

### 6.2 构建期工具 `tools/build_team_assets.py`

先把 PokePilot 的必要源码拷成 `pkbattle/team/` 下的模块（保持逻辑，改 import 与路径），
再在有 PokePilot 的机器上跑一次构建（需要 torch/torchvision/onnx）：

0. 源码拷贝与优化：
   - `pokemon_detect.py` → `team/detector.py` + `team/feature.py`（特征推理改 ONNX）；
   - `parse_team.py` → `team/my_team.py`（OCR 改 `OnnxRec`，不再用 EasyOCR）；
   - `detect_opponents.py` → `team/opponent.py`；
   - `pokemon_builder.py` / `pokedb.py` / `roster_db.py` / `usage_db.py` / `pokemon.py`
     → `team/` 下，保留原有中文→英文、EV/性格逻辑。
1. 从 PokePilot 复制/同步：
   - `db/db.db` → `resources/team/db.db`
   - `sprites/champions/*`、`champions_shiny/*`、`champions_features*/*`
   - 属性图标 18 张
   - `config/card_layout.json`
2. 导出 `resnet50(weights=IMAGENET1K_V1)` 去掉 fc 的 ONNX →
   `resources/team/resnet50_feat.onnx`
3. **用同一个 ONNX** 对 272 个非 mega 参考精灵（普通+闪光）算特征 →
   `resources/team/champions_features.npz`
4. 生成 `manifest.json`（版本、文件数、hash、PokePilot 源路径）。

产物约 **125 MB**（ONNX 90 MB + 精灵 12 MB + db 17 MB + 特征 5 MB）。
可选：ONNX int8 量化到 ~23 MB，但需重新验证识别率，默认不做。

### 6.3 降级

- 缺资源 / 缺 `db.db`：队伍面板仍可显示**已导入的 JSON**（立绘缺失用名字兜底），
  但「从截图新建」「对方识别」按钮置灰并提示运行构建工具。
- 缺 `torch` 不影响运行（运行时不依赖）。

---

## 7. 线程与性能

| 环节 | 线程 | 预计耗时 |
|---|---|---|
| 我方 6 只 OCR（36 区） | 一次性工作线程 | 1.3 s |
| 我方 6 只立绘识别 | 同上 | 0.3~0.6 s |
| 对方 6 槽识别 | 一次性工作线程 | 0.3~0.8 s（ONNX CPU） |
| 词表构建/更新 | 主线程 <50 ms 或工作线程 | <100 ms |
| 每句日志校验 | 识别线程 | <1 ms |
| 对方面板存在性检查 | watcher 线程 | <2 ms/次 |

- `OrtSession` 单例，避免重复加载 90 MB 模型；首次加载约 1~2 s，放在后台预热。
- 立绘 `ImageTk.PhotoImage` 必须缓存并持有引用（Tk 不持有可能被 GC）。
- `TeamContext` 用 `threading.Lock` + 不可变快照，识别线程每句取一次引用，不持锁做 OCR。

---

## 8. 实施阶段与验收

### P0 基础（无 UI 改动）

- [x] `tools/build_team_assets.py`：导出 ONNX、参考特征、同步资源（产物 110.6 MB）。
- [x] `team/pokedb.py`、`builder.py`、`feature.py`、`detector.py`。
- [x] 离线验收：
  - [x] 对方 6/6（`tests/fixtures/team-select-a.png`，另有 `-b.png` 验证备用坐标）；
  - [x] `moves.png+stats.png` 我方 6 只与 PokePilot 结果一致（OCR 6.2 s → 1.3 s）；
  - [x] 单次对方识别 **1.1~1.8 s**（首帧含建库）；我方截图 OCR **6 s 级**（含反推性格/EV）。

### P1 界面 + 我方队伍

- [x] 三栏布局（方案 B：左区 `我方6 | 视频 | 对方6`，右侧日志保留）。
- [x] `TeamPanel` 6 卡（立绘/名字/类型/道具/空槽/低置信 `?`）。
- [x] 保持现有浅色主题，只新增队伍卡（白底 + 细边框 + 我方蓝/对方洋红左边条）。
- [x] 队伍管理：导入 PokePilot 槽位、设为当前、删除、编辑（双击）。
- [x] 从截图新建：选两张图 → 后台 OCR（进度窗）→ 草稿校对 → 保存并设为当前。
- [x] 启动识别时未选队伍提示（状态行提示，允许继续）。
- [x] 验收：导入现有 PokePilot 队伍后左栏 6 卡正确；新建流程 1 分钟内完成。

### P2 对方队伍自动识别

- [x] `team_layout_editor` 标定 + `config/team_layout.json`（另支持 `panel_alternates`）。
- [x] `battle_start`(`session_new`) → watcher → 截图 → 识别 → 右栏。
- [x] 状态文字可点击重试（**不做逐槽手动修正**）。
- [x] 状态：未识别/识别中/部分/完成/失败；低置信度标黄。
- [x] 验收：选人画面 6 卡与画面一致（5~6/6，低置信度会标 `?`）；文本/血量记录不受影响
      （worker 只多了一个 `team_ctx` 引用，识别逻辑零改动）。

### P3 日志校验

- [ ] `lexicon.py`：双方队伍 → 词表；整词匹配/保守纠错。
- [ ] `TeamContext` 注入 worker；`text` 事件带 `tag/raw`。
- [ ] 日志着色 + sidecar `.jsonl`。
- [ ] 验收：
  - 现有 318 s 视频 58 行**逐行内容不劣化**（只允许把明确错误的名字纠正）；
  - 未知名字不被硬改；
  - 识别线程单帧耗时增加 <2 ms。

### P4（后续，不阻塞本期）字模+模板

- [ ] `OnnxRec` 返回逐字分数。
- [ ] L1 字模 + 模板 DP + 名字槽候选重打分。
- [ ] 单行 ≤5 ms、≥80% 行不调 ONNX。
- [ ] 不劣化回退链。

---

## 9. 风险 / 已知坑

1. **布局不是通用的**：PokePilot 的 PC 坐标在 `test.mp4` 上偏 37px；必须标定。
   提供「面板整体框 + 行数/间距」的最小标定，不要让用户画 18 个框。
2. **对方识别依赖 torch 特征**：已用 ONNX 替代；但参考特征必须用**同一 ONNX**
   在同一预处理下生成，否则排序会漂。
3. **我方队伍 OCR 的 `o/0`、`l/1`**：解析数字前做 `O/o→0`、`I/l→1`，
   再用「EV ≤32、能力值合理范围」约束。
4. **PokePilot 的 `build_pokemon` 会做中文模糊纠错**：保留它的保守策略；
   名字槽不要用编辑距离硬改（`烈箭鹰/烈箭雀`）。
5. **日志 txt 兼容**：默认写校正后的文本；raw + 校验信息写 `.jsonl` sidecar，
   避免影响现有分析脚本。若用户要求纯原始日志，加配置开关。
6. **视频测试模式**：对方识别也走测试视频；watcher 必须用视频时间轴，
   不能用墙钟硬等 60 s（文件播完就停）。
7. **Tk 图片引用**：6×2 张立绘 + 类型图标，必须缓存 `PhotoImage`。
8. **窗口宽度**：三栏 + 日志在 1440 下偏挤；默认窗口建议 1600×900，
   最小 1280×720；侧栏可折叠。

---

## 10. 已确认的决策（2026-11-08）

| # | 问题 | 决定 |
|---|---|---|
| 1 | 布局 | **方案 B**：右侧战斗日志保持原位，左区拆成 `我方6 \| 视频 \| 对方6` |
| 2 | 资源策略 | **拷贝 PokePilot 必要源码进 `pkbattle/team/`**，构建期用 torch 导出 ONNX，运行时只用 `onnxruntime`（不加新依赖） |
| 3 | 主题 | **保持现有浅色**，只新增队伍卡（不换深色主题） |
| 4 | 我方队伍输入 | **导入 PokePilot 槽位 JSON + 从两张截图 OCR 新建**（从视频当前帧截两页 → 复用同一 OCR 流程） |
| 5 | 对方识别触发 | **双打选人阶段自动触发**（`battle_start`），失败时状态文字可点击重试；**不做逐槽手动修正** |
| 6 | 日志校验范围 | 本期只做**整词校验 / 保守纠错 / 标记 + 候选集**，字模+模板提速放到 P4 |

### 仍然开放、实施中再定的小项

1. 默认窗口尺寸：建议 **1600×900**（最小 1280×720），先用这个跑起来再按实机调。
2. 队伍卡紧凑度：先按 §3.2 的「立绘 + 名字 + 类型 + 道具 + 招式▸」；如果 1600 宽下显挤，
   把「特性」行收进详情弹窗。
3. `unknown` 行是否在日志里默认显示 `?` 前缀：先做，配置 `log.unknown_tag` 可关。

---

## 附：关键代码位置（实施时）

| 位置 | 改动 |
|---|---|
| `src/pkbattle/ui/app.py` | 三栏布局；队伍面板；日志 dock；battle_start 触发；事件处理 |
| `src/pkbattle/config.py` | 增加 `teams.json`/`team_layout.json` 到 `FILES` |
| `src/pkbattle/pipeline/worker.py` | `_run_text` 前调 `LogValidator`；接收 `TeamContext` |
| `src/pkbattle/pipeline/session.py` | `add(text, meta)` sidecar（可选） |
| `src/pkbattle/perception/ocr.py` | `OnnxRec` 可选 `allowed_chars`（P1）；逐字分数（P4） |
| `src/pkbattle/ui/roi_editor.py` | 不动；新增独立 `team_layout_editor.py` |
| `requirements.txt` | 不加运行时依赖；构建期另开 `requirements-build.txt` |

---

## 11. 实施记录（2026-11-08，P0–P2 已完成）

### 11.1 与设计稿的偏差（都是实测逼出来的）

1. **参考特征要分两组**。PokePilot 原来只有「透明图 resize 后合白底」一组。
   对方卡片是洋红底白参考图，两边都抠白会留一圈洋红描边 —— 实测喷火龙被判成
   烈箭鹰（距离 0.25 全错）。现在构建期多算一组「α 紧裁成方形 + 合成到卡片底色」
   (`normal_bg` / `shiny_bg`)，目标图**不去背景**直接 resize，距离降到 0.15，6/6。
   `white` 组仍用于我方小头像截图（PokePilot 原口径，实测 6/6）。
2. **属性图标要「原图 + 紧裁」两种口径取较优**。图标在裁框里偏小、四周带卡片底色时，
   直接 resize 比对会把「超能力」判失败（粉图标压粉底），进而把属性候选筛空。
   现在两种口径各算一次取最小差值，双打 6 槽的属性全部判对。
3. **属性预筛从「完全相同」放宽到「包含」**。只认出一个属性时（第二个图标被特效盖住），
   原来会筛出空集然后退化成全库；现在先找属性集合完全相同的，找不到再找「包含该属性」的。
4. **面板会横移**。同一局：选人阶段面板在 `x≈1550`，锁定阵容后横移到 `x≈1325`。
   配置里因此多了 `panel_alternates`，watcher 每拍对每个候选各做一次廉价在场检查，
   用第一个 6 槽齐全的坐标去识别。
5. **自动触发点用 `session_new(mode=double)`** 而不是 `battle_start`：两者同一帧发出，
   但 `session_new` 带 `path`，且顺序在后，重置面板 + 启动 watcher 不会被覆盖。
6. **`OcrProgress` 的进度文字必须走队列**。`parse_team_draft(progress=...)` 在工作线程
   回调，直接改 `StringVar` 违反 Tk 单线程铁律。

### 11.2 实测数字

| 项 | 数字 |
|---|---|
| 对方单帧识别（6 槽） | **1.1~1.8 s**（6 次 ResNet50 + 建 Pokemon） |
| 6 槽在场检查 | **~3.5 ms**（每拍，watcher 里 500 ms 一次） |
| watcher 从启动到出结果 | **3.8 s**（2 拍确认 + 300 ms 稳定 + 识别） |
| 我方两页截图 OCR | **6.2 s**（含 6 只立绘识别 + 性格/EV 反推） |
| 队伍面板首屏 | 无额外开销（模型/特征库都是惰性加载） |
| UI 构建（含两列 6 卡） | <0.2 s |

### 11.3 已知限制

- 对方识别准确率 **5~6/6**，偶发把同属性相近体型认错（例：喷火龙 ↔ 烈箭鹰、
  红莲铠骑 ↔ 煤炭龟）。`score_max=0.25` 会把这类低分标成橙色 `?`，可点重试。
- 面板坐标**不是通用的**：换分辨率 / 游戏 UI 缩放 / 录像窗口不同都要重新标定
  （右栏「区域标定…」拖一次即可）。默认值取自 `pokeBattle/tests/test.mp4` 选人阶段。
- 对方卡片上的「常见道具」是**使用率候选**（来自 db），不是真实携带物 —— 文案已写成
  「常见道具: xxx 95%」，不要当既定事实。

### 11.4 新增测试

| 文件 | 内容 |
|---|---|
| `tests/test_team_recognition.py` | 两张选人 fixture：6 槽在场 + 5/5 名称命中 |
| `tests/test_watcher.py` | 模拟推帧 → watcher 自动出 `opponent_team` |
| `tests/test_ui_smoke.py` | 建窗口 / 我方 6 卡 / `session_new` 触发自动识别 / 状态可点击 |
