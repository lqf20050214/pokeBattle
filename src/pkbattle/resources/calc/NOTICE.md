# 伤害引擎数据包来源

本目录下的 `data.min.js` / `production.min.js` 是 **@smogon/calc**（Smogon 官方伤害计算器）
构建出来的浏览器包，直接复制自 pokePilot：

- 来源工程：`D:/project/pokemon/pokepilot/pokepilot/ui/calc/`
- 上游项目：https://github.com/smogon/damage-calc （MIT License）
- 用途：本项目内嵌 V8（`mini-racer`）加载这两个包，调用 `window.calc.calculate()`
  做伤害计算，覆盖天气 / 场地 / 特性（含皮肤、气场、灾祸）/ 道具 / 墙 / 能力等级。

## 更新方式

pokePilot 升级这两个文件后，直接覆盖本目录同名文件即可（不要再改文件名，
`src/pkbattle/calc/engine.py` 里写死了路径）。更新后跑一遍：

    python tests/test_calc_engine.py

## 注意

- 这两个包是**浏览器 IIFE**，挂到 `window.calc`。加载前必须准备
  `window = globalThis` 和空 `require()`（见 `bridge.js`）。
- 数据口径是 Smogon 官方 SV/Gen9 数据，与本项目 `db.db` 里的种族值可能有差异
  （例如花叶蒂）。按约定：**伤害计算以引擎数据为准**。
