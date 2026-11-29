# TGL — TCY's Game Library

私人游戏库可视化管理系统（本地 Web，便携单文件）。TCY-XM 出品，作者标注与动态版本号见界面顶栏。

![status](https://img.shields.io/badge/status-stable--v0.1.0.0-blue)

## 功能

- **扫描引擎**：目录名全文匹配 RJ / RG / RA / d_（DLsite Pro）/ SteamApp 五类番号（支持一目录多码、连写码、前导零），工具目录白名单跳过，日期/类型标签/体积自动解析
- **引擎识别**：RPG Maker MV / MZ / VX Ace / 2000、Unity、KiriKiri、Wolf RPG、SRPG Studio、Godot、Unreal
- **封面墙**：瀑布流卡片 + 搜索（番号/标题/备注）+ 标签筛选 + 排序；封面自动选取（cover 文件名优先 → 最大图），支持从游戏目录图片九宫格手动指定
- **详情页**：完整信息表 + 1-5 星评分 + 备注 + DLsite 元数据抓取按钮
- **启动器**：direct（直接运行 exe）/ MTool 双模式，exe 候选下拉指定
- **DLsite 抓取**：标题/社团/类型标签/发售日/官方封面；限速 3 秒/请求、永久缓存、失败即弃、年龄确认 cookie 自动携带、可选代理
- **统计页**：引擎分布环形图 + 类型标签 TOP10（Chart.js 本地引用）
- **安全**：封面/图片端点防路径穿越、评分 0-5 校验、重扫描保留全部人工数据

## 技术栈

Flask + Jinja2 + 原生 JS + Chart.js + SSE + SQLite（与 TVD Pipeline 网页看板同套）

## 使用

```powershell
# 开发运行
python run.py            # 自动打开浏览器 http://127.0.0.1:8081

# Windows 打包（在 Windows 上执行）
build_win.bat            # 产物 dist\TGL.exe，双击即用（便携，数据存 exe 旁）
```

首次使用：设置页填入扫描根目录（如 `G:\Games Program Files\112720]3`）→ 回封面墙点「重新扫描」。

## 数据位置（便携）

打包态：exe 同目录下 `tgl.db`（数据库）、`tgl_settings.json`（设置）、`dlsite_cache.json`（抓取缓存）。拷走这三个文件 = 完整备份。

## 目录结构

- `tgl/core/` codes（番号）/ parser（目录名解析）/ scanner（扫描）/ engine_detect（引擎）/ db（SQLite）/ launcher（启动器）/ dlsite（抓取）/ covers（封面）/ settings / paths
- `tgl/web/` Flask 应用 + templates + static
- `tests/` 52 项单元测试

## 测试与打包

```bash
.venv/bin/python -m pytest tests/ -q          # 52 项
# macOS:  .venv/bin/pyinstaller --onefile --windowed --name TGL --add-data "tgl/web/templates:tgl/web/templates" --add-data "tgl/web/static:tgl/web/static" run.py
# Windows: build_win.bat
```
