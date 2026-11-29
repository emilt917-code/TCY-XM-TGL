# TGL 更新日志（TCY's Game Library）

格式：`stable-vX.Y.Z.W — 日期`，四段版本制。tag 只在 TCY 号令下打。

## stable-v0.1.1.0 — 2026-11-29

- 封面候选只扫游戏目录第一层（子目录插图不再混入九宫格）
- 详情页封面自然比例显示（不再竖切）
- 新增 🔎 启动诊断：全深度 exe 清单 + 顶层文件概览
- 新增 📂 打开目录 / 🖼 DLsite 官方封面下载按钮
- 修复 upsert 参数错位（exe_candidates 与 game_root 互换）导致启动候选与元数据写空 —— "游戏打不开"根因
- VERSION 同步修复（v0.1.1.0 标签与常量对齐）

## stable-v0.1.0.2 — 2026-11-29

- 引擎签名扩展（提取版 RPGMaker / Unity 破解版）
- exe 候选递归三层
- DLsite 解析加固
- build_win.bat 自动 taskkill 旧 TGL.exe，失败明确报错

## stable-v0.1.0.1 — 2026-11-29

- 首轮实测修复：扫描器把番号同名子目录识别为真游戏根（启动失败根因）

## stable-v0.1.0.0 — 2026-11-29

- 首版：全库扫描 / 番号解析 / 封面墙 / 评分标签备注 / DLsite 抓取 / direct+mtool 双模式启动 / 统计页
- 60 项 pytest + check.py 功能完整性校验（C1-C9）
