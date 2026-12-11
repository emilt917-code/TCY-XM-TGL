# Git 边界规范（TCY-XM 项目通用）

> 制定：TCY 2026-12-03。适用：所有小秘负责的 TCY-XM-* 项目（TRename/JVault/TGL/后续新项目）。
> 背景：agent 工作区文件（dailylog/memory/openclaw 配置）不应混入项目 git；多项目并存需统一边界。

## 核心原则：一个项目的 git 只装「这个项目的源码 + 必要文档」

### ✅ 该入库（项目源码资产）
- 源代码：`tgl/`、`*.py`、`*.html`、`*.css`、`*.js`、静态资源（icons/图片）
- 构建配置：`TGL.spec`（PyInstaller 打包配置，**入库以复现构建**）、`build_win.bat`、`requirements.txt`、`requirements-dev.txt`
- 项目文档：`README.md`、`CHANGELOG.md`、`docs/Issues.md`、`docs/基建同步清单.md`、本文件
- 协作规范：`LICENSE`、`.gitignore`

### ❌ 不该入库（按类别排除）

| 类别 | 例子 | 为什么 |
|---|---|---|
| **运行时数据实例** | `*.db`、`*.sqlite`、`tgl_settings.json`、`dlsite_cache.json`、`covers/` | 代码逻辑入库，**用户数据实例**不入库（每个人不同） |
| **agent 工作区文件** | `memory/`、`MEMORY.md`、`dailylog*`、`AGENTS.md`、`SOUL.md`、`IDENTITY.md`、`USER.md`、`openclaw.json`、`.openclaw/` | 属于 **agent 记忆/配置**，与项目源码无关，且可能含私密上下文 |
| **凭据/密钥** | `*.env`、`.env`、`*.secret`、任何 api key | 安全红线，绝不入库 |
| **构建产物** | `dist/`、`build/`、`__pycache__/`、`.venv/` | 可由源码重建，不入库（但 .spec 入库） |
| **导出产物** | `TGL全量导出*.zip/json`、`TGL评分导出*.csv` | 用户数据，不入库 |
| **临时/草稿** | `*.tmp`、`*.bak`、`tmp/`、`repro_*`、`草稿*` | 过程垃圾 |

### 关键区分：「代码」vs「数据实例」
- `tgl/core/settings.py`（设置读写**逻辑**）→ ✅ 入库
- `tgl_settings.json`（某个用户的**设置实例**）→ ❌ 不入库
- `tgl/web/templates/settings.html`（设置页**模板**）→ ✅ 入库

## 多项目管理约定

1. **每个项目独立 git 仓库**（TCY-XM-前缀），不共用 monorepo。
2. **agent 工作区**（`~/openclaw-workspace-A/`）是 agent 的「家」，其 `memory/`、`AGENTS.md` 等**只在工作区**，不进任何项目仓库。
3. **跨项目共享的规范**（版本号管理标准、本 Git 边界规范）：原件在工作区 `docs/`，项目里可放**指向性的引用**（如 README 注明「遵循工作区《版本号管理标准》」），**不复制实体文件**避免多份漂移。
   - 例外：本《Git 边界规范》《基建同步清单》属项目可独立阅读的协作文档，放项目 `docs/` 内可接受（属项目文档资产）。
4. **新起项目时**：第一步先建好 `.gitignore`（复制本规范对应的模板），再写代码。

## 操作纪律（每次 commit 前）

1. `git add -A` 前先 `git status` 看清单，确认没有「数据实例/临时文件/agent文件」混入。
2. 拿不准某个文件该不该入库 → 对照上面表格；仍拿不准 → 问 TCY。
3. 历史已混入的不改写历史（AGENTS.md 规矩），但要从当次起 `.gitignore` 挡住 + `git rm --cached` 移除跟踪。
