# 验证分层与测试入口

配套政策：`docs/engineering/README.md` §1。本页只写「跑什么、怎么跑、还缺什么」。

## 1. 三层

| 层 | 何时 | 跑什么 |
|---|---|---|
| T1 受影响 | 默认 | 覆盖被改行为的最小测试集 |
| T2 模块回归 | 触到 `windows/library/render` 或对外结构 | T1 + 该模块全部测试 + `verification/` 冒烟 |
| T3 全量 | L3 / 发布前 | T2 + 全量 + 端到端证据 + 独立审查 |

## 2. 本机入口（仓库根目录）

```powershell
python -m unittest discover -s tests -v      # 单元与契约
python tools/state.py check                  # 状态层
python verification/e2e-synthetic/run.py     # 端到端：合成素材 → 归款 → 导出 → 核验
```

`e2e-synthetic` 不联网、不依赖真实直播：它自己造一段测试视频、逐句时间码和商品卡，跑完整链路，
最后校验 MP4 的分辨率、帧数、音画时长与整片解码，并把回执写进同目录。

## 3. 覆盖范围（当前）

| 模块 | 覆盖 | 说明 |
|---|---|---|
| `capture.parse_room` | ✅ | 三种链接写法 |
| `windows.build_blocks / coverage` | ✅ | 断块、兜底合并、覆盖率 |
| `cards.projection / dominant_sku` | ✅ | 时间窗投影与主导款 |
| `classify.rule_blocks` | ✅ | take/idle/drop/pending 四类 |
| `library.save_window` | ✅ | 幂等、目录结构、索引 |
| `render.build_plan / build_ass` | ✅ | 1.2 倍帧数、字幕映射 |
| 端到端导出 | ✅ | `verification/e2e-synthetic` |
| 真实录制收流 | ⚠️ 手测 | 依赖抖音直播与网络，见 STATUS |
| 真实转写 | ⚠️ 手测 | 依赖听写工坊模型与显存 |

## 4. 缺口

- 无真实主播素材的回归集（待用户提供一场允许留存的录屏）。
- 字幕断句规则库只做到「≤13 字 + 标点断行」，未对照人工成片校准。
- 归款的模型路径只在 12-06 旧回执上验证过，新仓未跑真实 b.ai 请求（规则路径已端到端验证）。
- 无前端自动化测试，界面靠 `e2e-synthetic` + 手测。

## 5. 实测记录

每次实跑把命令与结果追加到本文件或 `verification/<主题>-<日期>/`，不要只写"通过"。

2026-12-07（首版，模型强制关闭走规则）：

```
python -m unittest discover -s tests -q      Ran 11 tests  OK
python tools/state.py check                  状态层校验通过：7 条主线
python verification/e2e-synthetic/run.py     26 项检查全部通过，35.6s
```

端到端关键值：覆盖率 100%（18 块 = 选入 9 + 舍弃 1 + 废话 7 + 待核 1）；成片 800/800 帧、1080×1920、
音画时长差 0 ms；`.motion` 工程 31.0 MB；API 5 个只读接口与首页 HTML 均 200。
证据：`verification/e2e-synthetic/last-summary.json`、`verification/ui-*.png`。
