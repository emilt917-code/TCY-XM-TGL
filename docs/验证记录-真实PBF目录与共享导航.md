# 真实 PBF 目录与共享导航验证（2026-12-08）

## 范围与隔离

- TCY 指定目录实际为 `G:\视频[2022-3-27]\Media\2023`，不是 `G:\视频\[2022-3-27]\Media\2023`。
- 原目录只读盘点：**250 MP4、238 PBF，约 1.27 TB**，无其他扩展名混入。
- 测试库位于 `E:\Tools\TGL\_r28_validation`；另有 E 盘 `media/nested/sample.mp4` 一个合成视频，专测父级展开收起，统计与真实 250 部明确区分。
- 使用现有 Windows venv/vendor，不安装系统依赖、不覆盖正式源码/exe、不打开原 `dist/tgl.db` 作为工作库，不改名、不回写 PBF。

## 新实现

- 扫描自动发现 `stem.pbf` / `filename.ext.pbf`，视频未变化也检查 PBF；按毫秒去重，解析失败不影响视频入库，PBF 消失不删除库内书签。
- PBF 去重与插入使用完整连接锁，自动扫描和手工导入可并发，不重复写。
- 视频墙/播放页共享 `_video_navigation.html`：物理目录、播放列表、智能文件夹及操作复用；父级有独立展开/收起按钮与数量徽标。

## 结果

- 隔离库共 251 条视频（250真实+1合成），**251 个 FFprobe 均 ok**。
- 首次扫描后 PBF 书签共 **8231 条**。
- 两次后续扫描均：`done=251, skipped=251, bookmarks=0, pbf_duplicates=8231`，证明重复扫描幂等。
- 231 个真实视频有同名 PBF；19 个没有同名 PBF；另有 7 个 PBF 无法与当前视频文件名匹配。未强行绑定或把这些报成全部导入。
- Windows Chrome：物理分区展开后，父级按钮 `aria-expanded=false, children.hidden=true`，再次点击恢复；播放页同一导览正常。
- 焦点明确在 `main-video`，B/P 各新增一个书签：当前视频书签 `16→18`，页面无 JS 异常。
- 视频墙与播放页截图已人工复核：导览在左外侧、目录无重复、真实长视频时间轴显示 PBF 刻度。

## 启动与测试过程问题（不冒充产品通过）

1. 独立 `Start-Process` 未保活，改持续 SSH 父进程承载扫描/服务。
2. 首遍完成后脚本打印日文路径触发 GBK `UnicodeEncodeError`，第二遍未启动；改 ASCII 输出后续跑。首次导入结果由隔离数据库核对，未伪称完整两轮都从空库进行。
3. 脚本 `with conn` 不受包装支持，已修正后直接查询。
4. Playwright 持久化浏览器忽略 `newPage` viewport，实际1280导致目录抽屉未展开；改在 context 初始化1920后验证外侧导览。
5. 调试按键事件数组为空是 window `stopImmediatePropagation` 的预期结果，不拿空数组证明键盘事件；以真实焦点、数据库/界面书签增量为准。

## 证据与边界

- Mac 证据：`/private/tmp/tgl-evidence-20261208/r28/`（scan/browser报告、脚本、两张截图）。
- Windows 隔离目录保留供 TCY 复核；服务与浏览器关闭后不再执行扫描。未擅自删除 Windows 隔离目录。
- 真实目录验证只覆盖当前 PotPlayer 样本及命名布局，不承诺其他版本 PBF 或所有文件命名变体。
- 本地自动测试：253 pytest；C9 智能文件夹锚点已随共享导航迁移至 `_video_navigation.html`。
