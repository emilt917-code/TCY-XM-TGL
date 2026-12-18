# TGL stable-v0.5.0.0 发布验收记录

日期：2026-12-19。发布目标为 Windows 便携单文件 exe；候选构建、数据目录和合成媒体均与正式 TGL 隔离。

## 源码与构建

- 发布候选源码：`b269d17b`（`fix: 串行化阅读列表并发加入事务`），此前发布准备为 `9e1003c`。
- Windows 独立工作树：`E:\Tools\TGL_release_v0.5.0.0`；PyInstaller 6.22.3、Python 3.11.9；候选配置 `TGL_candidate.spec`，输出 `dist\TGL_candidate.exe`。
- 正式 `E:\Tools\TGL\dist\TGL.exe` 未覆盖，正式数据库、设置与真实媒体库未用于候选验收。
- 中断恢复后先检查进程和文件状态。首轮并发修复曾把非重入锁嵌套使用，测试因此卡住并被 SIGTERM；已改为在锁外校验媒体、锁内直接使用同一底层 SQLite 连接完成位置读取/插入/提交/回滚，再重新验证，未把中断轮报成通过。

## 门禁

- Mac 全量：**544 passed、2 deselected**；重复运行的 `check.py` 在 tag 前为 **10/11**，仅 C6 新版本号等待 tag，其余资源、schema、端到端、静态名、import、行为锚点、路由和品牌/媒体随包检查均通过。
- Windows 独立工作树全量：**542 passed、2 skipped、2 deselected，271.60s**。
- 阅读列表并发事务专项：Mac 图片组织 **10 passed**；Windows 图片组织 **10 passed**。全量回归覆盖并发加入位置不重号及原事务错误。
- 实网隔离 Flask + 真实 Chrome 三库回归：**70/70** 通过，覆盖 1920/1280/390 三断点、无横向溢出、筛选控件不相交、共享分页/跳页/方向键、筛选记忆、阅读器跳页、可逆移出书架、原图哈希、局部库色；无页面 JS 异常、无 4xx/5xx 资源。早期驱动等待页码与实际页面状态不一致未认定为产品缺陷，最终同套事件脚本全绿。
- 包内 CArchive 核验：`CHANGELOG.md`、`pdf.worker.mjs`、`jbig2.wasm`、`openjpeg.wasm` 均存在；独立启动 API 和版本页均显示 0.5.0.0。

## Windows 独立 exe 隔离验收

候选复制到全新 `_validation\package`，TEMP/TMP/mpv 配置定向到隔离工作区；仅使用本轮生成的单图、三页文件夹漫画、CBZ、PDF 和一条虚拟游戏记录，不读取真实媒体库或正式 DB/settings。

最终 **34 项检查全部通过**：

1. 候选大小与 SHA-256 已记录。
2. 仅生成 7 个合成夹具文件。
3. 独立 exe 启动与 HTTP 就绪。
4. `/api/device_stats` 返回 0.5.0.0。
5. `/`、`/wall`、`/videos`、`/images`、`/books`、`/settings`、`/version` 均 200，版本页内容正确。
6. `page_size=37` 即时写入隔离 `tgl_settings.json`。
7. 无效代理下检查更新返回失败且无更新标记，不自动下载或覆盖程序。
8. 无番号虚拟游戏离线识别前数据库不变；返回候选流程后可由人工确认绑定 VNDB 元数据。
9. 图片扫描 4/4 成功，文件夹/CBZ/PDF 三类书籍均 active。
10. 三类阅读页均 200；CBZ 页返回 JPEG；带正确来源签名的 PDF 文件返回 `application/pdf`。
11. 包内 `pdf_reader.js`、`pdf.mjs`、`pdf.worker.mjs` 均可访问。
12. 单图软删除保留源文件，恢复成功。
13. 显式文件删除进入回收站，恢复后源文件 SHA-256 与初始一致。
14. 所有合成源文件哈希在恢复后与初始一致。
15. 数据库与设置仅生成在候选隔离目录，候选进程最终无残留。

首轮验收驱动直接请求 `/pdf/<id>/file` 时漏带产品要求的 `size`/`mtime` 来源签名，得到预期 404 并中止。已按真实路由签名修正驱动，在重新生成的全新隔离目录完成上述 34 项复验；未改产品代码，也未把中止轮报成通过。

## 发布包与体积

- 候选 exe：**160,465,706 字节**；SHA-256：`ff54724d4a9ee27689f4680ba583a7491fb4114e93e33f4d49b784f74187ae00`。
- 发布 ZIP：`TGL-v0.5.0.0.zip`，**159,725,973 字节**（约 159.7 MB / 152.3 MiB）。
- ZIP SHA-256：`81df99e667c9344666163eaf6bb8639a48d3914960baf8a7b0598927a9553bda`。
- ZIP 仅含根目录 `TGL.exe`；Windows `testzip=None`，ZIP 内 exe 的 SHA-256 与候选一致。不含数据库、设置、日志、封面、个人媒体、浏览器 profile 或验证夹具。
- 上一版 `TGL-v0.4.0.0.zip` 为 157,144,313 字节；本版 ZIP 增加 **2,581,660 字节**（约 2.6 MB）。这是跨版本功能和随包资源演进的总差值，不归因于某一个依赖。

## 发布核验

- annotated tag `stable-v0.5.0.0` 指向 `bef1b02`；tag 后 Mac `check.py` **11/11** 全绿。
- GitHub Release 资产大小为 159,725,973 字节，线上 digest 为 `sha256:81df99e667c9344666163eaf6bb8639a48d3914960baf8a7b0598927a9553bda`。
- 取回 Mac 后再次执行 ZIP `testzip` 与包内 exe SHA-256 核验，结果一致。
- 百度网盘读取路径与大小为 `我的应用数据/bdpan/TCY-XM-TGL/TGL-v0.5.0.0.zip`、159,725,973 字节；永久分享 period=0。
- 论坛正文与下载面板素材已补齐，但当前浏览器没有有效幻想次元登录态，尚未提交替换；此项不记为完成。

## 证据位置与未覆盖边界

- Windows：`_validation\candidate_smoke.json`、`_validation\carchive.txt`、`release\release_artifact.json`。
- Mac 仓库外证据：`artifacts/tgl-release-050/web/report.json`、`artifacts/tgl-release-050/windows/`、取回后的 `artifacts/tgl-release-050/TGL-v0.5.0.0.zip`；这些均不进入 Git。
- 本记录证明自动隔离验收，不冒充 TCY 人工视觉/键盘手感验收。真实大型库、触屏、Windows 高级播放、真实跨卷设备/占用/断连、EXE 高级播放控制与外部元数据实网搜索成功仍按专项边界保留。
