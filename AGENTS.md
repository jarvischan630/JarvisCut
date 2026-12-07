# Jarvis 工作台

本机一体化直播切片工作台：**一个 Electron 窗口**里完成「录制 → 商品卡 → 逐句转写 → 10 分钟归款 → 按款攒素材 → 商用成片导出」。
自有外壳 + 本地流水线；ADu Director 只作为可选精修工具（`.motion` 互操作）。

本仓是**产品仓**。研究、课程笔记、旧原型留在 `D:\Project\Live-Commerce-Clips`，不往这里搬。

## Where truth lives

| 问题 | 权威位置 |
|---|---|
| 当前任务、优先级、状态 | `docs/ROADMAP.md`（唯一进度权威） |
| 已拍板的需求与约束 | `docs/requirements.md`（带日期，只写"已拍板"） |
| 做过什么、证据是什么 | `STATUS.md`（只记日志，永不写计划） |
| 每条开发主线的状态 | `docs/state/INDEX.md` + `docs/state/<ID>.md` |
| 代码 → 模块 → 文档映射 | `docs/architecture.md` |
| 风险分级、审查、交接、交付清单 | `docs/engineering/README.md` |
| 测什么、怎么跑、还缺什么 | `docs/engineering/testing.md` |
| 一次验收的实际证据 | `verification/<主题>-<日期>/` |

**会话不承载长期记忆。** 换人接手先看 `git status`、`git log -1`、`docs/state/CORE.md`，再看相关代码。

## 不变量（违反即回退）

1. **原始素材只增不删**：`sessions/` 下的录制、`cards.jsonl`、`aligned.json` 不可覆盖、不可裁改；"删除"只能是标记归档。
2. **每一句都有去处**：进某款某天的 `take/drop/pending`，或进 `idle` 的某一类。**不存在第五种状态。** 覆盖率不到 100% 就是 bug。
3. **口播身份 ≠ 画面身份 ≠ 卡片身份**：三者分开记录；冲突时进 `pending`，不静默合并。
4. **不改变原意**：价格、规格、否定词、前提条件不得因剪接改变；不写主播没说过的话。
5. **模型判断与人工判断可区分**：`by` 字段必须是 `rule|model|human`。
6. **校验不过不算完成**：成片必须过帧数/分辨率/音画时长/整片解码四项检查，回执要落盘。
7. **失败必须可见**：不允许用空结果、默认值或"应该没问题"掩盖错误。
8. **第三方边界**：不复制无授权代码；`motion-studio`（MIT）可用并保留声明；ADu Director 的 asar/后端代码只读不搬。

## 变更纪律

- 先按 `docs/engineering/README.md` §1 定风险级（L0–L3），L3 必须先独立审查再合。
- 改动前在 `docs/state/` 找到自己的主线；找不到就先 `python tools/state.py new <ID> --owner "…"`。
- 收工：更新主线的「更新于/head/做到哪/下一步/阻塞/受影响」，`python tools/state.py touch <ID>`，`check` 必须绿。
- 只跑覆盖被改行为的测试（T1）；触到流水线契约/渲染/账本时升到 T2/T3。命令写进交付报告。
- 提交信息用主线前缀：`CORE:`、`RECORD:`、`RENDER:`、`UI:`、`DOC:`。

## 交付时报告五件事

改了什么文件 · 行为变化 · 验证命令+结果 · 尚未验证的部分 · 阻塞。
**数字必须能追到一次运行记录**；区分「已核验事实 / 推断 / 未实现」。
