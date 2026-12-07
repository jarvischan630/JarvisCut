# LIB · 款库、未采用库、索引与账本

- 归属：app/library.py
- 分支：main
- head：5e04a90
- 更新于：2026-12-07
- 做到哪：款×日期目录（takes/drops/pending）+ 顶层 idle 分型目录；append-only 索引；窗口账本；人工改判追加新记录并标记 supersedes；覆盖率按块对账。
- 下一步：款合并/改名（aliases 展开）；跨天时间线物化；索引超过万行后的分页。
- 阻塞：无
- 受影响：CORE（记录口径）、RENDER（选入的读取）
