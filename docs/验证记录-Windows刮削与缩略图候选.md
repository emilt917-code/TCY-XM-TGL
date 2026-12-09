# Windows 刮削与缩略图候选验证记录

日期：2026-12-09。所有写入均在 `E:\Tools\TGL\verification` 与独立候选目录；真实媒体目录未写入，正式 `dist\TGL.exe` 未替换。

## 结论

- `a611a6b` 单部候选实测 **PASS**：原标题提取唯一 HUNTB-202、自动绑定、JavBus 详情与真实海报下载成功，页面存在全选当前页控件。
- 同候选两部合成视频真实批量实测：两部各取得一个真实 JavBus 候选，均进入 `review`；通过批量应用接口明确勾选两部后，两部均绑定 JavBus，两个海报文件均成功且各 155,091 字节。**不得把这两部描述成批量自动绑定。**
- 首轮迁移实测发现旧文件仍被复用，未报通过。新增回归在旧实现失败后，修复为仅 `thumb_status=ok` 才允许直接复用缓存；`pending` 必须重建。
- 修复提交 `c329cc3` 的新候选迁移专项 **PASS**：三个不同 PID 完成真实启动/关闭；新缩略图与独立生成的中点 JPEG 哈希一致，旧 `legacy.jpg` 保留，`thumbnail_cache_version=2` 持久化，第三次启动复用中点图且不重写。
- 全量 **298 passed、2 warnings，check.py 11/11**。新增测试覆盖旧文件存在时的 pending 重建、输出路径、原文件保留与 `-ss 1.900`。

## 候选与证据

- 最终候选：`E:\Tools\TGL\dist\TGL_c329cc3_candidate.exe`
- 大小：156,406,273 字节；SHA-256：`04E3AB7687867FC10743AA5D1816008C82FBFB6E985908C5AD404D578D516EEF`
- 迁移证据目录：`E:\Tools\TGL\verification\c329cc3_migration_v4`
- 单部证据目录：`E:\Tools\TGL\verification\a611a6b`
- 批量证据目录：`E:\Tools\TGL\verification\a611a6b_batch`
- 候选 ZIP：`E:\Tools\TGL\verification\TGL_c329cc3_candidate.zip`，155,698,354 字节，只含候选 exe，`zipfile.testzip()` 返回 `None`

## 验证中排除的测试问题

- 合成素材最初在 2 秒换色，而中点算法取 `时长×50%−0.1秒`，首尾样本均为蓝帧，不能证明迁移；改为前 1 秒蓝、后 3 秒红，并使用全关键帧。
- 只停止 PyInstaller 启动器可能留下同路径服务子进程，后续启动会命中单实例守卫；验证脚本改为仅按完整隔离 exe 路径停止其父子进程，不按 TGL 名称清理，并核对端口释放与不同 PID。
- 仅请求视频墙 HTML 不会触发图片懒加载；必须实际请求 `/video_cover/<id>`，与浏览器加载 `<img>` 一致。以上测试问题均不记为产品 PASS。

## 依赖与发布边界

- 本次 JavBus 方案复用标准库 `subprocess` 和系统 Chrome/Edge，无新增 Python/npm 包、外部服务或浏览器二进制。
- 构建前正式 exe 156,402,715 字节，最终候选增加 3,558 字节。历史 `stable-v0.1.3.0` 游戏库 ZIP 为 11,748,411 字节；当前候选 ZIP 的总量增长包含后续媒体运行时和全部功能演进，不能归算为本次刮削增量。
- 独立 `browser_profiles/javbus`、海报和缩略图缓存均不进入候选 ZIP 或 Git。

## 尚未完成

- 正式 `E:\Tools\TGL\dist\TGL.exe` 仍为原文件；替换需另行决定，未杀正在使用的正式进程。
- 未打 tag、未发布 Release。Windows 界面仍待 TCY 人工操作验收，API/自动验证不冒充人工验收。
- 图片库、漫画/CBZ/CBR/PDF 阅读、大库性能、完整批量审核历史与断点续跑等总设计剩余项仍未完成。
