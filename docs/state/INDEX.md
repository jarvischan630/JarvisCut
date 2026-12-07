# 开发主线状态索引

唯一登记表。**没有登记的主线等于不存在。**

- 开工：先看本表，读自己那条 + 依赖方那条；没有自己那条就先建。
- 收工：更新自己那条的「更新于/head/做到哪/下一步/阻塞/受影响」，否则这次交付算未完成。
- 新增主线：`python tools/state.py new <ID> --owner "拥有模块"`
- 收工盖时间戳与当前 commit：`python tools/state.py touch <ID>`
- 校验：`python tools/state.py check`（CI 也跑，失败即红）

主线按**工作流**划分，不按文件编号。

| id | 状态文件 | 拥有模块 |
|---|---|---|
| CORE | CORE.md | 外壳、配置、场次、时间轴窗口、归款、API |
| RECORD | RECORD.md | 收流封段、商品卡采集 |
| ASR | ASR.md | 逐句转写与对齐 |
| LIB | LIB.md | 款库、未采用库、索引与账本 |
| RENDER | RENDER.md | 成片渲染、配乐、核验、`.motion` 导出 |
| UI | UI.md | 单页界面 |
| DOC | DOC.md | 工程纪律、状态层、验证记录 |
