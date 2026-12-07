# Windows 媒体构建与打包态验证记录

日期：2026-12-07（TCY 授权小秘通过 `admin@192.168.10.101` 在 Windows `E:\Tools\TGL` 执行）。

## 构建身份

- 源码提交：`c430eb2 test: 修正Windows媒体夹具扩展名`
- 正式产物：`E:\Tools\TGL\dist\TGL.exe`
- 大小：`156,280,200` 字节
- 构建时间：`2026-12-07 10:10:30`
- SHA256：`39BA9EDF6743F0E93FE6671F52B7780434E2B722A59749FC14ECABEC50B13569`
- PyInstaller 日志：`build_remote.log`，`Building EXE from EXE-00.toc completed successfully`。
- 未打 tag、未发布 Release。

## 媒体准备实证

- `prepare_media_win.ps1` 在 Windows PowerShell 实际执行成功，修复 PS5.1 无 BOM UTF-8 中文按 ANSI 读取的问题（脚本已全 ASCII）。
- shinchiro mpv 与 gyan FFmpeg essentials 均已下载，`vendor/SOURCES.json` 记录来源和 SHA256。
- `vendor/ffmpeg.exe`、`ffprobe.exe`、`mpv.exe` 均可启动并返回版本。
- 不再使用缺少 `ffprobe.exe` 的旧 FFmpeg 资产。

## 隔离数据与真实调用

所有验证文件均位于 `E:\Tools\TGL\_validation`；没有读取或修改真实媒体数据库，没有写入真实游戏/视频目录。生成的是 2 秒 H.264/AAC 测试视频，真实用户媒体未参与。

已实际通过：

- FFprobe：H.264/AAC，320×240；扫描正常入库。
- Range 分段、后台缩略图、PBF 上传与书签、快捷键冲突/持久化、Steam 官方目录唯一候选绑定。
- 真实 mpv Windows 命名管道：启动、frame-step/frame-back-step、seek、暂停、全屏和退出。
- Windows 非 live 测试：`229 passed, 2 skipped, 2 deselected`（仅排除 `TestSteamIntegration`、`TestVndbIntegration` 两个 live 类）。
- 测试中发现的 UTF-8 默认读取与 vendor 夹具问题已修复并推送；没有把这些测试夹具问题当作产品故障。

## 新 exe 隔离打包态验证

正式 dist exe 复制到 `_validation/package` 后启动，使用隔离数据库和工具目录，HTTP 实测：

- `/`、`/wall`、`/videos`、`/settings`、`/version`、`/video/1` 全部 200，未见旧工具名。
- 视频流可读取；清空隔离缩略图缓存后，包内 FFmpeg 重新生成缩略图成功，证明不是旧缓存命中。
- 通过 HTTP 启动包内 mpv 成功，逐帧、暂停、seek、全屏和退出均成功。
- 报告：`E:\Tools\TGL\_validation\package_smoke.json`，`result=PASS`。
- 测试启动的 TGL 与 mpv 进程已退出。

## 未宣称完成

- 未对真实 144 部视频库做加载耗时/闪窗对比；这里只证明后台机制和打包态功能。
- 未用真实 Steam 用户目录做跨账号截图验收，本项仅验证官方结构发现与隔离夹具。
- 浏览器实际键盘手感、首页动画观感和真实长视频播放仍由 TCY 操作确认。
- 真实 PBF 不同 PotPlayer 版本样本、完整媒体库压力测试、正式发布验收仍待继续。

## M13 浏览器键盘验证（2026-12-07 11:26）

- 后端仍为上述 Windows 打包 exe 的隔离副本；仅使用合成媒体，不读真实媒体库。浏览器为 Mac mini 的真实 Chromium（headless），通过本机 SSH 转发访问 Windows `127.0.0.1:8081`，**不等同 Windows 人工浏览器手感验收**。
- 恢复默认快捷键后逐项通过：视频聚焦时空格播放/暂停各一次；页面空白处同样各一次；聚焦与空白处右键均前进 5 秒、左键后退 5 秒；回车进入/退出全屏；书签标题输入框中方向键不触发 seek；页面无 JS 异常。
- 过程排除两类测试脚本问题：错误恢复快捷键请求导致仍使用自定义键；2 秒夹具无法验证 5 秒 seek。最终使用 12 秒合成视频完成所有断言，报告 `result=PASS`。未改产品代码，未将中间失败报成通过。
- 证据保存在 Mac `/private/tmp/tgl-evidence-20261207/`（`m13_report.json`、`m13_test.js`、`m13_player.png`，另含先前 `package_smoke.json`、`report.json`）。

## 隔离目录清理闭环（2026-12-07 11:27）

- 早上验证未复制真实数据库，也没有生成单独备份；全部数据为本轮生成的合成媒体、隔离 SQLite、缓存及 exe 副本，没有原始备份需保留。
- 已删除 Windows `E:\Tools\TGL\_validation`（1032 文件，548814580 字节，包括 PyInstaller 临时解压内容）、`E:\Tools\TGL\_pytest_tmp`（864 文件，19102170 字节）、`E:\Tools\TGL\_package_smoke.py`、`E:\Tools\TGL\_validate_windows.py`。
- 正式 `E:\Tools\TGL\dist\TGL.exe` 保留；未跟踪的 `tgl_debug.py` 与用户文件未动；无 TGL/mpv 残留进程或 8081 监听。
