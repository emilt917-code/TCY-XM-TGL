# 快捷键三档跳转与 Esc 验证记录

日期：2026-12-10。所有数据、视频和浏览器配置均在 `/private/tmp` 隔离目录，正式库与 exe 未改。

## 结论

- 无产品修改的 Chrome 探针：Esc、普通/Ctrl/Shift 方向键在空白与视频控件焦点下均送达页面，无浏览器导航或默认阻止；输入框 Shift+方向键保持文本选择。
- 真实 Chrome 最终 **25 项检查 PASS**：默认 2/5/10 秒双向 seek、mpv 同参数、输入框隔离、目录抽屉优先、全屏显式退出且不同时返回、视频墙保留目录筛选返回、游戏删除弹层优先关闭及第二次 Esc 返回游戏墙。
- 自定义 3/7/12 秒保存后实际 seek 为 23/30/42 秒；设置页显示相同值。后端覆盖非法值拒绝、旧设置缺项、导出/导入恢复。
- 17 个动作共 34 个主/副键输入；390px 无页面横向溢出，Canvas 文字测量无截断，最终局部截图确认完整组合键可读；JS errors=[]。
- 全量 **299 passed、2 warnings，check.py 11/11、61 条行为锚点**。

## 验证中修正的问题

- 测试服务一度保留旧 Jinja 模板，探针读取实际函数体确认后重启，不把旧模板结果算作新功能失败或通过。
- 全屏 Esc 不再依赖浏览器原生差异，显式调用 `exitFullscreen()` 并阻止本次 Esc 继续返回。
- 初版移动端快捷键行出现 17px 横向溢出；修为自适应网格后又发现 DOM 不溢出但键名截断，最终以字号、标签宽度、留白和 Canvas 文本测量共同验收，未以 DOM 存在冒充可用。

证据：`/private/tmp/tgl-key-browser-probe.json`、`/private/tmp/tgl-key-ui-report.json`、`diagrams/tgl-shortcuts-element-390-final.png`。

Windows OS 级组合键与真实 mpv 窗口未因 Mac Chrome 结果而标记完成。
