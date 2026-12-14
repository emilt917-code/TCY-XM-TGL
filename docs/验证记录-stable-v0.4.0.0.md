# TGL stable-v0.4.0.0 发布验收记录

日期：2026-12-14。发布目标为 Windows 便携单文件 exe；图片库尚未实施，不纳入本版功能验收。

## 源码与构建

- 发布功能基线：`276c123`；实际构建候选源码：`1f4af7ba419b566b4507a5abb92a3c155a338b92`。
- 两者仅 `scripts/release_to_pan.sh` 不同；应用源码、模板、静态资源、`TGL.spec` 与打包输入一致，无需因度盘脚本变化重建。后续发布文档提交也不改变应用或打包输入。
- Windows 独立候选目录：`E:\Tools\TGL_release_v0.4.0.0`；PyInstaller 6.22.3、Python 3.11.9。
- 凌晨 SSH 中断后未盲目重启构建。恢复后先核查，确认后台构建已经完成，候选 exe 已生成且无候选构建进程残留。
- 正式 `E:\Tools\TGL\dist\TGL.exe` 未覆盖；正式进程 PID 10396、25396 在验收后仍存活，正式数据库与设置未用于测试。

## 门禁

- Mac：421 pytest、check.py 11/11；设置即时保存真实 Chrome 25 项交互与 3 项视觉检查通过。
- Windows 候选源码全量测试：**419 passed、2 skipped、2 deselected in 195.84s**。
- 包内 CArchive 核验：`CHANGELOG.md` 含 `stable-v0.4.0.0` 与即时保存条目，`tgl/web/templates/settings.html` 存在；独立启动 API 与版本页均显示 0.4.0.0。

## Windows 独立 exe 隔离验收

候选复制到全新 `_validation_r2\package`，TEMP/TMP/mpv 配置均定向到隔离工作区；仅使用本轮生成的两部 12 秒 H.264/AAC 视频，不读取真实媒体库。

15 项检查全部通过：

1. 候选大小、SHA-256 与正式 exe 差异已记录。
2. 两部合成媒体生成成功。
3. 无 Python 环境的独立 exe 启动与 HTTP 就绪。
4. `/api/device_stats` 返回版本 0.4.0.0。
5. `/`、`/wall`、`/videos`、`/settings`、`/version` 均 200 且显示当前版本。
6. `/api/settings/update` 将 `page_size` 改为 37，磁盘 JSON 同步为 37，证明打包态即时保存生效。
7. 视频扫描完成 2/2、成功 2、失败 0。
8. SQLite 新 schema 与 FFprobe 字段正确：两部均 active、12 秒、640×360；分区与播放 profile 表存在。
9. 视频播放页和独立信息页均 200。
10. 视频 Range 请求返回 206，首段 1024 字节与 Content-Range 正确。
11. 显式重新生成缩略图返回 JPEG，文件写入隔离工具目录 `video_thumbs/video_1.jpg`，证明包内 FFmpeg 可用。
12. 包内 mpv 启动并建立 IPC。
13. 暂停、绝对 seek、前进一帧、后退一帧、全屏切换两次均成功。
14. mpv 退出成功。
15. 正式 TGL 进程保持运行；候选及测试 mpv 最终无残留进程。

初次驱动曾误用不存在的 `duration` 列而中止，已按真实 schema 改为 `duration_seconds`，在全新 r2 隔离目录完成上述验收；该失败属于测试驱动断言问题，未改产品代码，也未把中止轮报成通过。

## 发布包与体积

- 候选 exe：**157,861,973 字节**；SHA-256：`547bcdfd52f06ebf89356c6b8f105927e51cc1153f9e0b0f8b0e9d4bd1b8486d`。
- 构建前正式 exe：157,862,260 字节；候选相对当前正式 exe **少 287 字节**。exe 差异只是本次构建产物对比，不代表功能减少。
- 发布 ZIP：`TGL-v0.4.0.0.zip`，**157,144,313 字节**（约 157.1 MB / 149.9 MiB）。
- ZIP SHA-256：`c91b241dc30e122c94fc5fe763ee20a8769d3a732e32e141aef2b14e14e5cc01`。
- ZIP 仅含根目录 `TGL.exe`；Windows 与 Mac 两侧均 `testzip=None`，ZIP 内 exe 的 SHA-256 与候选一致。不含数据库、设置、日志、封面、个人媒体、浏览器 profile 或验证夹具。
- 上一 GitHub Release `TGL-v0.3.0.2.zip` 为 14,621,295 字节；本版 ZIP 总量增加 142,523,018 字节。增量主要来自本版集成的 mpv/FFmpeg/FFprobe 媒体运行时与跨版本功能演进，不能归为某一个依赖或单一功能。

## 证据位置与未覆盖边界

- Windows：候选目录 `_validation_r2\candidate_smoke.json`、`release\release_artifact.json`。
- Mac 发布工作临时证据：工作区 `.tmp/candidate_smoke.json`、`.tmp/release_artifact.json`、`.tmp/TGL-v0.4.0.0.zip`；这些均不进入 Git。
- 本记录证明自动隔离验收，不冒充 TCY 人工视觉/键盘手感验收。Windows Explorer 实际选中状态、ASS 样式、多音轨、超长片完整观看与真实大型库性能仍按专项边界保留。
