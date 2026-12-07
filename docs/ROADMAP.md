# ROADMAP · 唯一进度权威

## 1. 模块归属（谁该改哪个文件）

| 模块 | 文件 | 归属主线 | 说明 |
|---|---|---|---|
| 外壳 | `electron/main.js`、`electron/preload.js` | CORE | 窗口、单实例、后端进程管理 |
| 配置 | `app/config.py` | CORE | 路径、外部工具、可调参数、模型凭据 |
| 录制 | `app/capture.py`、`app/capture_worker.py`、`tools/watch_edge_cards.ps1` | RECORD | 收流封段、商品卡采集 |
| 转写 | `app/asr.py`、`app/asr_worker.py` | ASR | 逐句 + 逐字对齐 |
| 时间轴/窗口 | `app/windows.py`、`app/cards.py` | CORE | 会话时间轴、10 分钟窗、话题块、覆盖率 |
| 归款 | `app/classify.py` | CORE | 模型优先，规则兜底 |
| 款库/账本 | `app/library.py` | LIB | 款×日期目录、索引、账本 |
| 渲染/导出 | `app/render.py`、`app/music.py` | RENDER | 1.2 倍、烧字幕、配乐、核验、`.motion` |
| API | `app/api.py` | CORE | 所有路由、任务队列 |
| 界面 | `app/static/*` | UI | 单页，无构建 |
| 工程纪律 | `docs/**`、`tools/state.py`、`AGENTS.md`、`STATUS.md` | DOC | 状态层与验证记录 |

同一文件同一时刻只能有一个写者；并行开发另开 worktree。

## 2. 风险分级（与 engineering/README.md §1 一致）

L0 只读 / L1 文案样式注释 / L2 改持久化、对外结构、计算逻辑 / L3 触到渲染校验、账本、数据迁移、并发、安全。
定级不确定按高一级走；降级必须写理由。

## 3. 提交前缀

`CORE:` `RECORD:` `ASR:` `LIB:` `RENDER:` `UI:` `DOC:`，后面跟一句中文说明。

## 4. 推送门禁（本地 main 也遵守）

1. `python -m unittest discover -s tests -q` 全绿
2. `python tools/state.py check` 全绿
3. `git status` 无本次任务无关改动
4. 交付报告五件事齐备（改了什么/行为变化/验证命令+结果/未验证/阻塞）

## 5. 阶段与优先级

| 阶段 | 目标 | 状态 |
|---|---|---|
| M0 | 外壳 + 单端口后端 + 工程纪律骨架 | ✅ 2026-12-07（Electron 冒烟通过） |
| M1 | 录制台内置（粘贴链接→开录→封段→卡片） | ✅ 代码完成，真实直播待验 |
| M2 | 10 分钟窗归款 + 覆盖率对账 + 款×日期目录 | ✅ 端到端通过（覆盖率 100%） |
| M3 | 商用成片导出（1.2×/字幕/配乐/核验） | ✅ 端到端通过（800 帧/1080×1920/音画 0 ms） |
| M4 | 引擎接入（`adu-motion` CLI 渲染 `.motion`）+ 审片改判闭环 | 改判闭环 ✅；引擎接入待开始 |
| M5 | 多主播/多房间、模板、指标回流 | 待开始 |

证据：`verification/README.md`、`verification/e2e-synthetic/last-summary.json`。

## 6. 已知取舍

- 字幕按字级时间码切（≤13 字/行），尚未实现《字幕断句》的完整规则库。
- 归款在无模型时只用「卡片时间窗 + 文本关键词」，召回低但不会瞎猜。
- 窗口按 10 分钟硬切到分段边界，跨段重叠上下文目前只做前文 `CONTEXT_SECONDS`。
- 成片自动配齐 60–80 秒，未做人工挑镜头的可视化时间线（M4 之后）。
