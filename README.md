# Jarvis 工作台

一个窗口完成：**录制 → 商品卡 → 逐句转写 → 10 分钟归款 → 款×日期素材库 → 商用成片导出**。

自有 Electron 外壳 + 本机流水线；ADu Director 只作为可选的精修工具（`.motion` 互操作）。

## 怎么启动

双击桌面 **「Jarvis 工作台」**，或运行仓库根的 `Jarvis工作台.cmd`。

外壳会自己拉起后端（回环地址、自动选端口），关窗口就整体退出。
没有 Electron 时自动退到 Edge 应用窗模式（`tools/launch-fallback.ps1`）。

## 怎么用（一场直播）

1. **录制**：粘贴抖音直播间链接 → 开一场 → 开始录制。
   同时在另一个 **Edge 窗口**打开同一个直播间（商品卡就是从那个页面的可访问性树里读的）。
2. **转写**：分段封好（30 分钟一段、通过完整解码校验）后点“转写本场”。
3. **分析**：点“分析本场（10 分钟窗口）”。每 10 分钟一个窗、切成话题块，
   判成 选入 / 舍弃 / 废话 / 待核，**覆盖率必须 100%**，账本落盘。
4. **款库**：按款 × 日期看素材；点 ▶ 回听原片段。
5. **导出**：在款上点“导出商用成片”（1080×1920 / 30fps / 1.2 倍 / 烧字幕 / 原创配乐 / 技术核验）
   或“导出审片草稿”。导出的 `.motion` 可以直接用 ADu Director 打开精修。
6. **未采用库**：废话按类型分（开场/福利/催单/闲聊/下播），舍弃与待核也在这里，可回放、可一键改判。

## 目录与配置

| 变量 | 默认 | 用途 |
|---|---|---|
| `JARVIS_LIBRARY` | `D:\JarvisLibrary` | 款库、未采用库、账本、成片 |
| `JARVIS_RECORDINGS` | `<仓库>\data\sessions` | 场次录像（只增不删，已 gitignore） |
| `JARVIS_WORK` | `<仓库>\data\work` | 转写产物、片段缓存、渲染临时 |
| `JARVIS_MODEL` | `deepseek-v4.1-flash` | 归款模型；设成 `off` 强制走规则模式 |
| `BAI_API_KEY` | — | 未设置时从 OpenCode 凭据库读 `bai-deepseek` |

复用本机已验证环境：`D:\Project\Youtube-Partner`（收流/封段/ffmpeg）、`D:\Project\听写工坊`（ASR+对齐）。

## 开发

```powershell
python -m unittest discover -s tests -v      # 单元与契约
python tools/state.py check                  # 状态层
python verification/e2e-synthetic/run.py     # 端到端（合成素材，离线）
```

规则从这里读起：`AGENTS.md`（真相表/不变量）→ `docs/ROADMAP.md`（模块归属/门禁）
→ `docs/state/INDEX.md`（主线状态）→ `docs/engineering/`（风险分级/验证分层）→ `STATUS.md`（做过什么）。

