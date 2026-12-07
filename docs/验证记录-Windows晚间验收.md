# Windows R01–R10 晚间实体验证（2026-12-07）

## 范围与构建身份

- 完整功能基线：`9a52f40 feat: 实现视频目录与播放列表组织`。
- 最终模板修复：`8a55d67 fix: 修正详情启动区信息列闭合`。
- 正式旧 exe `E:\Tools\TGL\dist\TGL.exe` 未覆盖。
- 最终候选：`E:\Tools\TGL\dist\TGL_8a55d67_candidate.exe`。
- 候选大小：`156,298,933` 字节。
- 候选 SHA256：`fa6a7c09f89dd2ec827792f1a276b2f51aa9731df788b5c33d828b243c4ed0f2`。
- 未打 tag、未发布 Release。

## 本机与 Windows 回归

- Mac 最终：`242 passed`，`check.py 11/11`；games 45 列、videos 28 列、video_bookmarks 8 列、视频组织三表；95 路由、33 锚点。
- `9a52f40` Windows 非 live：`237 passed, 2 skipped, 2 deselected`，耗时 536.82 秒。仅排除 `TestSteamIntegration`、`TestVndbIntegration` 两个 live 类。
- `8a55d67` Windows 详情页专项：`10 passed`。其差异为模板闭合修复及对应结构测试，不将其冒充为重新跑过全部 237 项。
- R08 DOM：`DOM_COLLECTION_OK create reorder smart-filter player-add`。
- 所有构建、数据库副本与合成媒体均在 E 盘隔离目录，原库不作为工作库启动。

## 真实 Steam 截图与信息

使用真实数据库的隔离副本，不改原始媒体：

| 游戏 | 新截图响应 | 字节数 | 结果 |
|---|---|---:|---|
| Bannerlord `#851` | `20261207121112_1.jpg`，JPEG 200 | 1,174,082 | 与原 JPG SHA256 一致 |
| Surviving Mars `#854` | `20261207121334_1.jpg`，JPEG 200 | 837,035 | 与原 JPG SHA256 一致 |

- 两款游戏的 Steam 开发商、发布日期、标签在统一游戏信息区直接可见。
- 截图预览来自客户端 `userdata`，不再错误拼接游戏安装目录；非图片与路径穿越仍拒绝。
- Windows Chrome 中真实截图自然尺寸 `3840×2160` 成功渲染。
- 原 `E:\Tools\TGL\dist\tgl.db` 验证前后 SHA256 均为 `41944fcd439167bcff1bc068e0f7c42b938f2d08194833806861691f56768b55`，未被修改。

## 真实 Steam 官方启动

- 经 TCY 授权调用一次 Bannerlord 官方 `steam://rungameid/261550`。
- 实际匹配进程：`TaleWorlds.MountAndBlade.Launcher.exe`，PID `9656`，并非扫描首候选 `Bannerlord.Native.exe`。
- 隔离库播放次数 `2 → 3`，记录时长 `41.607648611068726` 秒；证明实际进程匹配和计时链生效。
- 仅关闭本次新启动的游戏进程，`test_game_closed=true`；未操作 Steam 本体。
- 原数据库未增加次数或时长。

## 打包态媒体与 Windows Chrome

- 新隔离 exe 的 `/`、`/wall`、`/videos`、`/settings`、`/version`、两款游戏详情均正常。
- 生成 12 秒合成 H.264/AAC 视频，FFprobe、扫描、HTTP 视频流和清空缓存后重新生成缩略图通过。
- 包内 mpv：启动、frame-step/frame-back、暂停、seek、全屏和退出均通过。
- 播放列表、智能文件夹、预览位置 API 写入均通过。
- Windows Chrome：聚焦/空白处空格一次切换、方向键 ±5 秒、回车全屏进出、输入框隔离均通过，页面无 JS 异常。
- 中键全屏进出、P/B 各添加一个书签、预览区域触发与进度条、播放列表排序、智能文件夹动态结果均通过。
- 预览位置在 API 实测保存为 4 秒；墙内 DOM 与真实浏览器验证了恢复和进度行为，但未把自动测试等同于人工键盘/视觉手感验收。
- 浏览器服务曾因 SSH 会话结束退出，最终由持续父进程托管测试与关闭；没有把连接拒绝误报成产品键盘故障。

## 截图发现的布局回归与修复

初版功能通过，但实际截图显示长标题逐字竖排、启动与信息列错位。根因为移动启动区时多余 `</div>` 提前关闭 `info-col`，后续评分与信息成为额外 flex 子项。

- 修复提交：`8a55d67`。
- 新增结构回归：详情页直接内容列必须严格为 `cover-col` + `info-col`，启动 < 评分 < 游戏信息。
- 修复后 Windows Chrome 量化：标题宽 `748px`、高 `31.796875px`；启动区 `top=194.171875`，评分区 `top=464.71875`，顺序正确。
- 最终截图人工复核：标题可读、启动区在评分前、两列清晰，无逐字竖排或明显溢出。
- 旧截图 `game_steam.png` 与修正版 `game_steam_fixed.png` 均保留，未用旧图冒充修复效果。

## 清理闭环

- `_r_validation` 与 `_evening_20261207` 在开始前均不存在，没有历史残留。
- 最终删除 `E:\Tools\TGL\_evening_20261207`：`1827` 个文件、`1,262,371,619` 字节，包含隔离源码、exe 副本、真实库副本、合成视频、构建/测试缓存、浏览器驱动和临时脚本。
- 删除前已把报告、候选 exe 与截图证据另行保存；删除后目录不存在。
- 正式 `TGL.exe` 与最终候选均保留；原数据库哈希复核未变。
- 无测试 TGL/mpv/headless Chrome 残留。浏览器默认临时目录运行后自动清理，未发现残留；后续浏览器测试统一显式指定 E 盘 TEMP/TMP，避免默认路径歧义。
- 证据目录：Mac `/private/tmp/tgl-evidence-20261207/`。
- 本机临时验证脚本与截图查看副本已清理。
