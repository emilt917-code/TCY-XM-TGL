# PBF 独立导入预览与选择性导入 验证记录

日期：2026-12-10。测试库、媒体、PBF、浏览器配置均在 `/private/tmp` 隔离目录；正式库与正式 exe 未改。

## 结论

真实 Chrome（系统 Chrome + playwright-core，1280×900 → 390×844）**16 项 PASS**，JS errors=[]：

- 预览列出 3 条书签、默认全部勾选、提示「可导入 3 条」
- 预览阶段不写库（书签数 0）、源 PBF 哈希未变
- 取消勾选第一幕后只导入第二、三幕，未选中项不入库，导入项 `source=pbf`
- 导入后源 PBF 哈希仍不变，预览区清空
- 二次预览：已导入的两条标为「已在库内」且勾选框禁用，未导入那条仍可选，应用按钮保持可见
- 390px 竖屏无横向溢出

后端 2 条专项测试 + 全量 **306 passed、2 warnings**；`check.py` **11/11**、64 条行为锚点、116 路由。

## 实现要点

- 解析层拆出 `_parse_pbf_records`，`parse_pbf` 行为不变（既有 PBF 测试全绿），新增 `preview_pbf(path, existing_keys)` 与 `existing_source_keys()`。
- 预览完全只读；选择性导入复用既有 `import_pbf_bookmarks` 的唯一毫秒去重，不新增数据列。
- 路径仍走 `allowed_pbf_path` 白名单（视频同目录同名），接口不会变成任意文件读取器。
- 不新增依赖，未引入浏览器二进制。

## 证据

- `/private/tmp/tgl-pbf-preview-report.json`（16 项）
- `diagrams/tgl-pbf-preview-390.png`

## 未完成 / 边界

- PBF 回写（导出）仍不在首版范围，未实现。
- Windows 实机未复验；正式 `dist/TGL.exe` 未替换、未打 tag。
