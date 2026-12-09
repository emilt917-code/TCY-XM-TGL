# A-B 区间循环 验证记录

日期：2026-12-10。测试库、合成媒体、浏览器配置均在 `/private/tmp` 隔离目录；正式库与正式 exe 未改。

## 设计决策（TCY 未在线，按最保守默认执行，可随时推翻）

1. **存储**：A/B 点为播放器会话内临时状态，不写库、不进全量备份，切视频或刷新即清空。理由：A-B 是一次性观看行为，不是收藏；写入数据库会与「个人数据」边界混淆。
2. **到达 B 点**：静音跳回 A，不改暂停状态，避免打断用户手动操作。
3. **快捷键**：`Shift+Backslash`（Backslash）。原因：`KeyB` 已是 `bookmark_add` 副键，`BracketLeft/Right` 已用于逐帧，`Shift+Backslash` 未被占用且贴近 A-B 语义。

## 结论

真实 Chrome（系统 Chrome + playwright-core，1280×900 → 390×844）**13 项 PASS**，JS errors=[]：

- 初始无区间；设 A 点后按钮变「设 B 点」、状态条与时间轴区间出现
- B 必须晚于 A（同时间点被拒）
- 设 B 点后显示「A → B · 循环中」，区间几何位置正确（A=10s/B=25s，left 16.67%、width 25%）
- 播放到 B 点后实际跳回 A（时间从 25.2 回到 10）
- 第三次按清除，状态完全复位
- 会话内临时：刷新页面后 A-B 状态为空
- `Shift+Backslash` 快捷键可设 A 点
- 390px 竖屏无横向溢出

后端 306 passed、`check.py` **11/11**、65 条行为锚点、116 路由。

## 实现要点

- 新增 `ab_loop` 动作进既有 `SHORTCUT_ACTIONS` 单一注册表，设置页自动出现、随快捷键保存，无需新设置项。
- HTML5 与 mpv 共用同一状态机；mpv 侧调用既有 `seek_absolute`，未新增 mpv 动作。
- 区间可视化复用 `renderTimeline()` 单入口，不新增独立渲染循环。
- 无新增依赖。

## 证据

- `/private/tmp/tgl-ab-loop-report.json`（13 项）
- `diagrams/tgl-ab-loop-390.png`

## 未完成 / 边界

- 合成媒体无法真实解码，验证通过注入 duration/currentTime 测边界逻辑；真实长视频连续循环播放与 mpv 实机尚未验收。
- Windows 实机未复验；正式 `dist/TGL.exe` 未替换、未打 tag。
