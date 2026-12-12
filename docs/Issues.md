# TGL 待办清单（Issues.md）

> 发布后用户反馈与内部改进项统一记录于此；完成即移入对应版本 CHANGELOG，本表只留未完成项。
> 格式：`[级别] 标题 — 说明 / 前置条件 / 状态`

## 功能需求

- [P1✓] **设置页全局/游戏/视频即时保存（2026-12-12）** — 已闭环：移除位置不明显的普通保存按钮，单行 Enter/失焦、多行失焦/Ctrl+Enter、选项与滑块更改即存；快捷键自动校验保存，背景选图即存。修复全局字段原在 form 外导致旧按钮提交不到的问题；失败保留输入、写盘回滚、刷新不自动重放。421 pytest、check 11/11、真实 Chrome 25+3 项通过，证据 `docs/验证记录-设置即时保存.md`；Windows 正式 exe 未替换。
- [P1✓] **三库统计、设置归属、本地缺失与同系列复用（2026-12-11）** — 已闭环：设置按库属排列；视频统计只算 active，图片库明确未实施；missing 保留刮削/评分/书签/工具封面并可恢复；批量标题规范化保留年份，同系列候选复用不跨作品。真实 TVmaze Office 526 两集复用与选择性绑定，Planet Earth 768 独立候选，Matrix 保留年份且无候选不串绑。真实 Chrome 16/16、设置四档布局、缺失→恢复同一 ID 通过。证据 `docs/验证记录-三库统计与系列复用.md`。
- [P1-实机待验] **真实媒体库与 Windows 升级恢复** — 下一阶段优先：Windows 正式旧库升级、大型库、跨卷大文件、权限/占用、真实强杀、长片、mpv/ASS/多音轨；随后用真实混合目录分别验证电影/剧集/纪录片的合适资料源与失败改选。Mac 隔离样本通过不等于上述现场已通过；NAS-01 另等架构拍板。

- [P1✓] **2026-12-11 日常操作19项** — 已闭环：删除弹窗居中/遮罩关闭、恢复即时反馈、视频评分、卡片底部对齐、目录分区上下文、打开目录、自动播放、书签循环、人物与照片降级、更多菜单、返回链、图标按钮、顶部全选、共用上下跳页、音量、设置分区、快捷键对齐、扫描根说明与 DLsite/Steam/VNDB 封面补抓。真实 Chrome 45/45、349 pytest、check.py 11/11；证据 `docs/验证记录-日常操作19项.md`。补充修复：演员筛选遇到坏 JSON 或 credits/genres=null 不再整页内部错误；删除/更多纯图标、多选框去黑底块。图片库主体仍按原后续切片，不在占位区虚构评分或分页入口。

- [P2-待评估] **使用统计遥测（内部统计）** — 来源：TCY 2026-12-11 提问，拍板「先记录，以后再评估」。现状：零遥测，检查更新为匿名只读 GET，渠道侧只能看到下载量（GitHub Release 资产下载次数/仓库 Traffic、度盘分享页下载次数），拿不到使用人数/活跃/版本分布。若做：匿名 UUID + 心跳/事件上报，可获取活跃用户数、版本分布、功能使用频率、崩溃报告；但与已拍板的「默认不出网」原则直接冲突，且论坛用户隐私敏感，需 TCY 拍板 + 界面明示 + 独立开关 + 上报方案按依赖规矩评审。未排期。
- [P2-待评估] **强制更新门禁（新版本否则部分功能不可用）** — 来源：TCY 2026-12-11 提问，拍板「先记录，以后再评估」。技术上可行：版本比对已有（/api/check_update），加「最低可接受版本」配置锁定部分功能即可。三个前置：① 必须 fail-open（检查失败/无代理/离线包用户必须放行，否则网络问题误伤）；② 与「只提示不强管」安全原则相冲，需拍板；③ 若配合遥测做版本分布/灰度，前提是先落地遥测项。未排期。
- [P2✓] **V04 视频库 IMDb 评分与排序（评分融合+源合并已实施）** — 来源：TCY 2026-12-11 实机反馈④；2026-12-11 探源实测完成。**Emby 机制**：IMDb 评分非 Emby 自抓，默认来自 OMDb（omdbapi.com，IMDb 数据第三方代理 API，需 key，免费档 1000 次/天、新片延迟明显，社区长期抱怨）；元数据主体仍是 TMDb，评分存入 rating 节点后列表即按字段排序。**实测可用路径（推荐 A）**：① tv_maze 已接入免 key，`/shows/:id` 返回 `externals.imdb`（The Office US 实测 tt0386676）；② IMDb 官方数据集 `datasets.imdbws.com/title.ratings.tsv.gz` 免费官方日更（实测 8.8MB/0.6s 下载，gzip 全量解析+查三剧 0.34s，tt0386676=9.0/86 万票），标准库 gzip 即可、零新依赖；③ 电影路径：TMDb details 响应自带 `imdb_id`（TGL 已有 tmdb_movie/tv provider，需用户填 key）。**边界**：JAV 源无 IMDb ID → 评分显示未知不编造；JavDB 自有评分——2026-12-11 补充实测：JavBus 无评分体系（TGL 真实刮削器 search+details rating 均 None，只有「想看」计数）；JavDB 详情页可解析（javdb.com/v/RdxgNg 实测 HTTP 200，评分 4.18 / 1442 人，score-stars 面板，补一个正则即可入库）；Emby 的 JAV 评分实为第三方 JavScraper 插件 / JavSP 预刮削 NFO 从 JavDB 抓取注入，非 Emby 官方能力。落地时 javdb provider 补 rating 字段，与 IMDb 评分共用同一套 rating 基建与排序维度；需注意 JavDB Cloudflare 风控（限速+已有验证页兜底）。**落地形态**：工具目录缓存 ratings 数据集 + 懒更新，score 入库后复用现有 sort 基建加一维。待 TCY 拍板后实施。
- [P3-说明已答+待评估] **V03 browser_profiles 文件夹体积** — 来源：TCY 2026-12-11 实机反馈③。机制：browser_html.py 用 Chrome `--user-data-dir` 持久 profile（JavBus 遇验证页兜底时创建于工具目录 browser_profiles/<平台>），体积增长主要来自 HTTP 缓存/Cookie，保留可免重复过验证；删除安全但下次重新建。待评估：设置页「浏览器缓存清理」按钮 + 体积展示（清理前需确认无刮削进行中）。状态：已向 TCY 说明机制，清理功能未排期。
- [P1✓] **V01 批量刮削「预览所选」** — 场景：250 部中勾选 50 部未刮削，原两个按钮只按当前页/筛选预览，所选无法直接预览。新增「预览所选（N）」按钮（勾选即时计数，空则隐藏）；「预览当前页」改为严格当前页，不再静默优先勾选。真 Chrome 交互验证（证据 `docs/验证记录-批量应用进度与多选.md`）。来源：TCY 2026-12-11 ①。
- [P1✓] **V02 视频墙 Shift 区间多选** — 点选锚点后 Shift 点尾部区间全选/取消，反向同理；实现细节：Chromium checkbox 先切换后派发 click，区间设置延迟到 setTimeout(0) 避免被取消回滚覆盖。图片库（FB9）沿用同规则。真 Chrome 验证通过。来源：TCY 2026-12-11 ②。
- [P1✓] **V05 批量刮削应用进度闭环** — 应用勾选候选改为后台线程逐项（`/api/video_batch_scrape/apply_start` + status 轮询），进度文案「正在后台应用：完成 x/y（失败 n）」，结束 toast+自动刷新；单项失败不再中断整批（旧实现一部失败 raise 全停），失败项保留 apply_error 可勾选重试；应用中进程中断标「绑定结果未知，请人工核对」，不自动重放；应用中刷新自动恢复轮询。测试锁 ×2 + 真 Chrome 验证。来源：TCY 2026-12-11 ⑤。
- [P2✓] **V06 多选框对勾溢出** — 根因：全局 `input{padding:8px 12px}` + 同特异性更靠后的 `.fenable input{width:14px}` 覆盖原 `.video-batch-check input` 尺寸，框体实际 26×18。修复：选择器升为 `.video-batch-check.fenable input` + `padding:0; box-sizing:border-box`，::after 对勾改绝对定位居中（8px，旋转对角线 11.3px < 内框 15px 不溢出）。计算样式断言 18×18 + 截图复核。来源：TCY 2026-12-11 ⑥（「做好验证再交付」——本次全部真 Chrome 交互断言后才交付）。
- [P2-方向讨论] **NAS-01 NAS / Linux / Docker 服务端与玩家端启动拆分** — 来源：论坛用户 2026-12-08 建议（TCY 2026-12-10 转评）。现状：正式发布与验证对象为 Windows 便携 exe；Web 服务固定监听 127.0.0.1；启动由运行 TGL 的机器通过 Popen / Steam / MTool 执行。原样部署 NAS 只能尝试在 NAS 上启动，浏览器无法仅凭 SMB 挂载直接在玩家电脑运行 exe。建议方向：NAS Docker 负责只读游戏挂载、扫描、元数据和网页，玩家电脑以轻量启动端负责路径映射、本机依赖与启动鉴权；游戏目录与工具数据/缓存分离。Linux 原生支持、SMB 实机读取/启动兼容性、多人写入与访问控制均须独立验证，不能以 Flask 可运行等同完整 Linux 版。状态：架构待 TCY 拍板，未排期；可先提供 NAS 管理端，再评估玩家启动端，不承诺浏览器免客户端启动或云游戏串流。

- [P2✓] **TGL 重启自动重连运行中游戏（时长无缝）** — 已闭环（2026-12-04）：启动落运行会话 running_sessions.json（pid/exe/create_time/心跳 last_seen），重启按 PID+exe+create_time 三重校验（防 PID 复用）恢复监控，停机时段按心跳一次性补记；顺修 pop_tracked 致 is_running/409 全程失效的潜在缺陷（改为运行全程保持登记，watch 收尾 untrack）。启动按钮 title 说明。2 测试锁（launcher 恢复/app 重连补记）。127 全绿。
> 2026-12-04 晚 TCY 验证 9 条反馈（全部闭环）：①封面按钮提示文案+确认逻辑修正（5f84e09）②误聚类根因=YYMMDD 裸日期误识别 Steam AppID（a2689d9，已实测生效）③四色块状态含义悬停说明+用法文案（b239510）⑤关联/解除幂等不再假报生效 changed=False 提示（7298db5）⑥评分 CSV 导入按行消费——同作共享码广播扩散根因，远程实证 20 组共享码/3 条误赋值，原地导入零副作用（c1b003b）⑦统计页上榜游戏名详情链接+未标记数量（8af7465）⑧状态卡根因=requirements.txt 漏 psutil→venv 未装→hiddenimports 静默跳过（4701c19）+PyInstaller 旧 Analysis 缓存复用假 Build complete（de228fb bat 清缓存+--clean），已远程重打实测数据正常。

> 2026-12-03 TCY 十条反馈登记（编号 FB1~FB10，全部冻结期后处理，简单项优先闭环）。

- [P1✓] **FB2 下载日期支持多格式** — 已闭环（2026-12-03）：新增 `normalize_date_input`（parser.py），支持 YYYY-MM-DD/YYYY-M-D/点/斜杠/8位紧凑/中文/YYMMDD + 全角数字转半角 + 不可见字符(LRM/BOM/零宽)容错。目录名解析 `_norm_date` 与手写输入 `api_set_date` 统一复用。测试锁 test_normalize_date_input_multi_format（含 TCY 实测含 LRM 的 `‎2018‎0‎8‎‎31` 样例）+ test_a2 斜杠断言更新。120 测试全绿。
- [P1✓] **FB6 详情页作者/社团名跳转筛选** — 已闭环（2026-12-03）：首页 circle 筛选维度已存在（circles_sel/circles_all 齐全），只需详情页社团名包成链接 `url_for('index', circle=...)` + `.circle-link` 样式（蓝色虚线下划线，hover 实线）。手写优先（circle_manual or circle）。
- [P1✓] **FB7 详情页返回按钮 + 标题间距** — 已闭环（2026-12-03）：detail-wrap 上方加 `.detail-topbar` 返回按钮（ph:arrow-left SVG，history.back() 智能回退/无历史回首页）；`.detail-title` margin-bottom 18px 拉开与下方卡片间距。纯 HTML/CSS。
- [P1✓] **FB8 详情页图片目录/exe路径自定义** — 已闭环（2026-12-03）：①exe 手动输入框（exe-manual，与下拉共用 exe_override 后端，安全 path_within 兜底；launch 用 exeEffective() 优先读手动框）②新增 image_dir_manual 列（schema 迁移+注册表+set_image_dir_manual+api_image_dir 端点，绝对路径校验+目录存在校验），详情页九宫格图片目录自定义（有值扫该目录 subdirs=True，空恢复 list_all_cover_candidates）。测试锁 test_fb8_image_dir_manual。121 测试全绿。
- [P2✓-手动] **FB1 FANZA(d_848845)抓取游戏信息+封面** — d_ 是 DLsite Pro 码（codes.py `_PRO_RE` 已识别）。登录墙已实测确认，TCY 拍板放弃自动抓取；详情页 FANZA 手动输入/封面 URL/保存已落地。来源：TCY 2026-12-03；状态更新：2026-12-06
- [P2✓] **FB3 DLsite 发售日期抓取+排序+筛选** — 已闭环（2026-12-04）：双日期模型（入库日期 vs 发布日期）。dlsite.py 解析 release_date（旧テーブル + 新版 SPA dt/dd c-productInfo 双路径，RJ01578853 实测 2026/04/01）；新增 release_date 列（schema 迁移+导出导入注册表）+ 排序维度 + release_year 筛选。commit c34dbd2 + 36c1615。
- [P2✓] **FB5 同作品其他版本识别健壮性（A+B 已闭环）** — 已闭环（2026-12-04）：①两个 bug 修复（误聚类+单向聚类，改码集合交集对称判定，commit 5d0c8b2）；②A 标题归一化聚类 normalize_title_for_cluster（剥版本/日期/体积/语言tag，同作不同番号二次匹配，commit 48bbf71）；③B 详情页手动关联同作 linked_ids 双向绑定（schema迁移+导出导入注册表+api_link_sibling+前端关联/解除按钮，commit cca8746）。C(DLsite同シリーズ)不做（成本高）。
- [P2✓-archived] **FB5 原始需求存档（A+B 均已落地，补标 ✓ 2026-12-05：A=48bbf71 标题归一化聚类 normalize_title_for_cluster，B=cca8746 手动关联双向绑定；加固 5d0c8b2/a2689d9/c1b003b/718dc3e/7298db5）** — 现状：按主番号(primary_code)匹配 dlsite 码，漏因：①同作不同版本番号不同(RJ305687≠RJ411830) ②裸数字兜底全归 steam 桶互不互通 ③只比 dlsite 一码 ④无标题相似度兜底。TCY 拍板 **A+B 先做**：A 标题归一化聚类（剥版本号/日期/体积/语言 tag 后核心标题二次匹配）+ B 详情页手动「关联同作」绑定（人工兜底）。改动较大，先闭环简单项再做。C(DLsite同シリーズ字段)不做——成本高：额外HTTP请求加剧风控、DOM易碎、图关系维护复杂、跨语言不链。来源：TCY 2026-12-03 拍板。状态：方向明确，冻结期后大项
  - **FB5-bug-a 误聚类（TCY 2026-12-04 实测）**：「迷宮堕落譚 303M」和「RIALIVE Beta 2.0(官中汉化)」是不同游戏却被识别为同作。待查根因：很可能是裸数字兜底把两目录的 6-8 位数字都归进 steam 桶、或 primary_code 相同（如都无 RJ 时 fallback 到同值）导致误匹配。修时需加「不同标题不得仅凭裸数字/空码聚类」的防护。
  - **FB5-bug-b 单向聚类（TCY 2026-12-04 实测）**：「脳筋巫女カンナ 忍の里の危機 2026-02-25」(A) 能链到同名「2024-04-26」(B)，但 B 没链到 A。待查根因：siblings 用「pc in xcodes OR xpc==pc」双向判定但依赖各自 primary_code——若 A 的 primary_code 与 B 的 codes 集不一致（A 多码/B 单码、或主码选取顺序不同），则 A→B 成立而 B→A 不成立，聚类非对称。修时应基于「码集合交集」而非「主码单值」判定，保证对称。
  - 这两个 bug 在做 FB5 A+B 时一并查证根因并修复（先记录，不单独动手）。
- [P2-部分完成] **FB4 平台标签筛选/排序（不拆板块，已拍板）** — 首页已升级为顶部多选平台库（范围持久化/三层统计/多平台归属集合），替代筛选器单选；卡片全部平台归属角标、详情页主卡切换/比对已落地；平台排序维度仍待做。来源：TCY 2026-12-03 拍板；状态更新：2026-12-06
- [P3] **FB9 多媒体娱乐库（游戏/视频/图片三库）** — v0.6 总体方案已修订并获 TCY 方向认可：TGL = TCY’s General Library；共享外壳/分库墙/分表 schema；视频 HTML5 墙内预览+mpv 完整播放器，PBF 只读导入、逐帧/复合快捷键、字幕/播放列表/刮削；图片参考 Wallpaper/Eagle/Hydrus/digiKam/Bridge，物理相册+虚拟集合+标签+智能文件夹。按共享骨架→视频→图片→高级智能垂直切片，未开始代码改造。来源：TCY 2026-12-03 登记、12-06 方案评审与补充。状态：首页框架、视频基础、内部书签/PBF、mpv IPC、播放列表、快捷键设置与 Steam 官方截图发现已实现（233 测试+check 11/11+首页/设置/播放器 jsdom）；独立 PBF 导入预览页、书签缩略图、字幕、图片库待实施。M01–M13 逐项记录见 `docs/实机反馈_M01-M13.md`；Windows 命名管道/真实逐帧/媒体打包/真实用户库仍待验证
- [P3✓] **FB10 设备监控卡片** — 已闭环（2026-12-04）：设置页「运行状态」卡片，工具进程（版本/PID/CPU/内存+发光进度条）+扫描根磁盘（容量+占比发光进度条），psutil双平台，手动刷新不轮询。commit 44fdc5b。
- [P3✓-archived] **FB10 原始需求存档（已落地：设置页设备卡片 PID/运行时长/CPU多核制/内存/版本/根盘容量，补标 ✓ 2026-12-05）** — TCY 补充：内存指**工具自身占用**占比，只做关乎工具的信息，不做整机监控。方案：设备页卡片=TGL进程内存(psutil `Process.memory_info`)/CPU%/运行时长/PID/版本；磁盘卡=**扫描根所在盘**容量；发光色条进度条 + SVG 手动刷新图标。来源：TCY 2026-12-03 拍板。状态：方案明确，冻结期后做
- [P2✓] **统计页游玩统计表** — 已闭环（2026-12-04）：游玩统计卡片（总时长/总次数/平均单次/玩过数 + 最常玩TOP10 + 最近游玩TOP5 + 游玩状态分布四色条）。commit 350c836。
- [P2✓-archived] **统计页游玩统计表原始（已落地，补标 ✓ 2026-12-05）** — 基于已采集的 play_count/play_seconds/last_played（Steam 式边玩边写），统计页新增：总游玩时长、平均单次时长、最常玩 TopN、最近运行、游玩状态分布（在玩/通关/弃坑/搁置）等汇总表。数据齐只差呈现。来源：TCY 2026-12-01。状态：待排期（火山额度 12-02~12-08 冻结期后）
- [P2✓] **封面墙底部加分页条 + 跳页输入** — 已闭环（2026-12-04 项1）：分页抽成 Jinja 宏 pager_macro 复用顶部+底部；底部加「跳至第 N 页」输入框（回车/失焦跳转，越界钳制 1~total，保留筛选参数 URLSearchParams）；jump-input 去 spin 箭头居中样式。commit 6bc0419。
- [P1✓] **封面墙位置记忆（进程级）** — 已闭环（2026-12-04）：localStorage `tgl_wall_state` 记完整 URL query（排序+筛选+页码），裸访问首页（无 query）时恢复上次状态，有 query（用户主动操作）则记为最新。刷新/来回跳转保持，重启浏览器也保留。
- [P3✓] **详情页手动选目录 + 删除记录连带删磁盘文件（可选项）** — 已闭环（2026-12-05）：删除弹窗默认只删记录（文件不动），勾选连带删除目录需确认；后端安全边界=仅生效扫描根内/非根本身/真实存在目录，先处理文件成功才删记录，根外/根本身/虚拟记录拒绝。**回收站可撤销（TCY 同日追加）**：连带删除改为移动目录到工具 _trash/（index.json 备份全字段记录），设置页回收站卡片「恢复」=目录回原路径+记录按原 id 插回（原路径被占用拒绝防覆盖），「彻底删除/清空」才不可恢复。测试 test_delete_with_files_optional + test_delete_trash_restore（恢复评分保留/占用拒恢复/purge 真清；restore_record 对 dict/list 字段重新 JSON 序列化）。手动改根目录已由 root_override 下拉覆盖。来源：TCY 2026-12-01。
- [P2✓] **详情页标签/下载日期/引擎点击跳转筛选** — 已闭环（2026-12-04）：标签 `.tag-link`（?tag=）、下载日期按年份（?year_from=year_to=）、引擎（?engine=）均加 circle-link 同款跳转；筛选器默认收起（移除 active_count 自动 open，即便激活筛选中也收起）。平台筛选联动记入 FB4。
  - 修正（2026-12-04）：下载日期改 `date_exact` 参数同一天精确筛选（date_manual 优先，计入 active_count）——原按年份跳转不符合「同一天」预期。
  - 增强（2026-12-04）：滚动条 Y 位置记忆（tgl_wall_scroll），恢复时回到之前浏览高度。
  - 新增（2026-12-04）：细分隔线 .divider/.divider-sm（TVD 看板同款），封面按钮区与图片目录/九宫格分隔。
- [P2✓] **根目录路径过长溢出** — 已闭环（2026-12-04）：#root-select 限宽 flex:1 + option ellipsis + title 悬停显完整路径。
- [P2✓] **封面图片自动压缩** — 已闭环（2026-12-04）：covers.compress_image_file（长边≤1600/JPEG82/PNG optimize），上传+抓取两路统一调用，控制全量导出体积。原则拍板：工具文件统一存 covers/ 永不写入游戏目录（写入会改 dir_mtime 误触发重扫），image_dir_manual 只读不写（读取与写入分离）。
- [P2✓] **封面按钮悬停说明** — 已闭环（2026-12-04）：上传封面/自动选取/cover-drop 加 title 说明存储位置（covers/）+自动压缩+不覆盖旧图。
- [P2✓] **日期排序无日期一律沉底** — 已闭环（2026-12-04 项3）：新增 _date_of()（date_manual 优先）；date 排序 key 改（有日期1/无日期0,日期串）不再回退 created_at；排序处 date 特判无日期项 desc/asc 双向稳定沉底。可发现性改由搜索命中保证（更新 test_manual_record 语义）。测试锁 test_date_sort_undated_sink。commit 67995a1。
- [P2✓] **筛选器 UI 整理 + 状态色块** — 已闭环（2026-12-04 项4）：版本/作者社团/标签三包 fsub 折叠（默认收起，防多筛选同时展开页面滚动）；游玩状态 chips 改四色大色块 ps-grid 满宽；年份筛选改入库年份 + 新增发布年份 release_year 筛选；详情页 play-status select 按当前值上色（green/blue/gray/orange 同步 home 色块）。commit 8d3a85c。补充（2026-12-05）：色块文字没生效根因=play_status_all 是 Counter.most_common() 的 (ps,n) 元组，模板误用 meta_p.label/meta_p.n 全取空；修正为 play_status_meta[ps]+meta_p 数量，文字居中+字间距，锚点 test_play_status_block_label_rendered。扫描按钮旁加可见改名找回说明。
- [P3✓] **官方封面按钮按封面来源管理状态** — 已闭环（2026-12-04 项1）：封面来源=抓取获取时官方封面按钮常灰 disabled（title 提示已有官方封面）；来源=手动上传/目录识别时点抓取弹确认窗（会覆盖自定义封面）。commit 8d3a85c。
- [P2✓] **批量抓取顺带下载封面（可选项）** — 已闭环（2026-12-04）：BatchFetchRunner加with_cover参数，设置页「顺带下载封面」勾选框默认关防风控，covers/内已有封面不覆盖。commit aca62b7。
- [P2✓-archived] **批量抓取顺带下载封面原始（已落地：设置页「顺带下载封面」显式勾选默认关，补标 ✓ 2026-12-05）** — 批量抓取时新增「顺带下载封面」勾选项（默认关，风控考量——此前裁决批量不自动下载避风控，这次做成显式可选项）。来源：TCY 2026-12-01。状态：待排期（冻结期后）
- [已修✓] **全量导出 zip 500MB** — 已闭环（2026-12-04 项2）：**原「真实体积」判断有误**。SSH 实测 covers/ 实际 225 文件 38MB，但导出 zip 539MB/634 条目——根因是目录自动识别的游戏 CG/纹理/动图（texture_00.png 30MB/Scene1.gif 等）被 cover_path 引用打包进 zip。修复（拍板 A）：导出只打包工具 covers/ 目录内封面（DLsite 抓取+上传），游戏目录内的图不打包（用户原始文件，迁移后重扫自动识别），zip 539MB→38MB。附加：导出按钮 tglBusy 防连点+打包中提示。commit 86ee761。
- [P1✓] **目录名改了就丢锚点（依赖目录名识别）** — 已闭环（2026-12-05 拍板集成）：spike VALIDATED 后落地。新目录与 missing 记录三轮匹配（码集合交集→目录名精确→标题归一化键），一对一 auto 自动合并（merge_recovery：人工字段迁移/dlsite_meta 随记录/play 累加/linked_ids 全库重指向/目录内封面重映射，旧记录删除），冲突进待确认队列 recovery_queue.json（设置页卡片人工合并/忽略，api_recover_confirm/dismiss）。oplog RECOVER+扫描汇总找回数。测试 tests/test_recovery.py：spike 14 场景+2 端到端（auto 找回/queue 确认）。130 全绿。来源：TCY 2026-12-02 登记，12-04 实测 Roshutsu&H 踩坑，12-05 spike 误匹配 0 后拍板。
- [已修✓] **评分 CSV 导入失效** — 已闭环（2026-12-04）：多番号连成串→拆回列表逐个注册；加预览/确认/备份/回滚两步流程。commit 8c71b54。
- [✓-archived] **评分 CSV 导入失效原始记录（已修：番号列逗号拆回列表逐条比对+导入干跑预览确认+可回滚，补标 ✓ 2026-12-05）** — 导出把 codes.dlsite 列表 `",".join()` 成 `RJ123,RJ456` 单串写入「番号」列；导入 DictReader 读成整串，库里比对的是逐条 RJ → **多番号游戏(一个目录含多 RJ)导入全失效**；`rating_by_code` 去重后「文件有效 237」vs 遍历更新 250 的矛盾源于此。另缺导入确认窗口(直接覆盖无预览/无备份，危险)。修复方向：导入时番号列按逗号拆回列表再比对 + 加导入确认+预览+可回滚。来源：TCY 2026-12-02 02:30 实测。状态：待修(冻结期后，高优)
- [P3✓] **封面下载防重复点击 + 封面来源说明** — 已闭环（2026-12-04 项4）：①防重复点击已由 tglBusy 天然具备（btn-fetch-cover 点击即 disable 完成恢复）；②_cover_source() 按 cover_path 位置+命名约定判断来源（covers/内 _up{ts}=手动上传、covers/内其他=抓取获取、目录内=目录自动识别），详情页封面下方小字标注。commit 3ce25ca。
- [P3✓] **详情页点击封面/目录图片放大浏览** — 已闭环（2026-12-04 项2）：全局 tglLightbox(src) 放 base.html 复用；遮罩层放大 max94vw/vh，点击空白/ESC 关闭，淡入缩放动画；封面 .cover-big 单击放大，九宫格 .pick 双击放大（单击仍选封面不冲突）。commit 702906f。
- [P3/bug✓] **游玩状态筛选 chips 圆点颜色** — 已闭环（2026-12-03）：chips 加 `<i class="ps-dot ps-dot-{status}">` 四色圆点（与卡片角标 ps-badge 同色：玩绿#2e7d32/通关蓝#1565c0/弃坑灰#616161/搁置橙#ef6c00，带发光 box-shadow）。
- [P2✓] **版本检查 + 手动一键更新提示** — 已闭环（2026-12-04）：多渠道兜底只读检查不自动覆盖，commit c402d79。
- [P2✓] **VNDB 刮削源** — 公开 API 搜索、候选人工选择绑定、详情页元数据卡已落地；低置信度专门待确认队列仍未实现。状态更新：2026-12-06
- [P2✓] **Steam 刮削源** — Storefront API 元数据/封面、国区→美区/日区回退、AppID 与 RJ 共存提取、详情页元数据卡已落地。状态更新：2026-12-06
- [P3✓] **DLsite 版本更新日期** — 已闭环（2026-12-05）：dlsite.py 解析最終更新日（旧文本+新 SPA dt/dd 双路径）存 dlsite_meta.update_date；>入库日期即「官方有新版」——首页卡片角标 + 详情页更新行（含去下载新版链接）+排序维度 update_date；批量刷新复用现有限速批量抓取通道。测试 test_parse_update_date/test_update_date_norm。来源：论坛反馈④ + TCY 2026-12-05 拍板。
- [P3-不做] **自由输入任意路径手动框** — YAGNI（TCY 2026-12-05 拍板不加）：目录改名→自动找回覆盖，嵌套多版本→root_override 下拉覆盖；「换盘换根保数据链」属推演边缘场景非真实痛点，先不加。



- [已完成] **抓取后自动下载 DLsite 官方封面（单款）** — 单款「🌐 抓取信息」成功后自动下载官方封面落 covers/（TCY 2026-11-30 实现）。守则：用户上传的封面/已有官方图不覆盖；失败不影响抓取。- [拒绝] **批量抓取后自动下载封面** — TCY 裁决：批量本就高频请求，再叠加封面下载会加深风控概率，太重不做（2026-11-30）。来源：论坛用户反馈「扫描出来全都没有封面」

- [FEATURE] **Steam 商店元数据接入** — 目前 Steam 游戏可扫可管可启动（目录名 SteamApp_ 番号可识别），但元数据自动抓取只接 DLsite，Steam 商店名称/封面/标签不自动抓。论坛 2026-11-30 有用户询问，呼声多了再做。评估要点：SteamDB/商店 API 无需登录即可读公开信息，但涉及另一套抓取与限速策略。状态：待观察呼声
- [FEATURE] **批量改番号** — 已评估暂不做（2026-11-30 TCY 拍板）：场景少、易误操作；单款改番号已上线（stable-v0.2.0.0）。状态：搁置，呼声多了再议

## 已完成（8b6e126 待 0.3.0.3 打包）

- [P1✓] **MTool 打开的游戏时长记录不到** — 根因：mtool 两分支未登记 _ACTIVE_PROCS（只有 direct 有）；修：盯 MTool 进程（游戏是其子进程/手动自选够不到句柄），mtool/mtool_manual 双登记 + 测试锁
- [P1✓] **B 边界：同款运行中二次启动** — 同款已在 running 二次启动 409「该游戏已在运行中」（Steam 式单款单实例）；异游戏多开天然支持（字典+独立线程）；mtool 多开同款共用 MTool 句柄的边界由 B 拦截
- [✓] **时长智能单位 durationfmt** — 分钟起步（<1h 显示「X 分钟」，整除小时「X 小时」，否则「X 小时Y 分钟」）

## 已完成（0.3.0.2 待发布）

- [P3✓] **PyInstaller onefile 强杀残留 _MEI* 堆积** — 外部用户 AI 分析反馈（2026-12-01），启动时自动清 %TEMP%\_MEI* 残留（跳过自身、占用中锁定自动跳过零风险）。方案 A TCY 批准。

## 已完成（0.3.0.1）

- [P1✓] **标题编辑 + DLsite 官方名回填** — 抓取成功回填 title 列 + h1 编辑面板（title_manual 优先）。commit 7a0be5f
- [P1✓] **游玩状态字段** — playing/cleared/dropped/on_hold 下拉即存 + 首页筛选 chips + 四色角标。commit 7a0be5f
- [P1✓] **手动创建游戏记录** — 首页模态框（名称/路径/番号）+ 虚拟记录 manual: 占位 + 绑定/合并全链（实体化补算、人工数据迁移、游玩统计累加）。commit cae23d3
- [✓] **游玩统计（Steam 式）** — play_count/play_seconds/last_played 边玩边写 + 详情页游玩行三态。commit 672a014/a032486
- [✓] **真全量导出（A 方案）** — zip = JSON+covers/ 封面；导入封面重指向+官方名恢复+防 zip-slip；字段注册表动态绑定（play_*/last_played 自动并入，漏注册测试红）。commit f8e68d4/c118112

## 已核实闭环（2026-12-01，均为旧 exe 构建未更新导致）

- [P2✓] **「上传封面」显示「\>」** — 封面 title 属性污染，已修（9c83634），渲染复验干净。
- [P2✓] **搜索框未输完就跳转** — 防抖自动提交已移除，回车原生提交（08a3d44）。
- [P3✓] **清理缺失记录日志精度** — 已记完整文件夹名（08a3d44）。
- [P3✓] **A1 根不可读无提示** — 不可读根跳过并提示「跳过不可读目录：xxx」，不影响其他根（scan_runner.py）。

## 安全/技术债

- [P2✓] **B1 回环不等于授权（已修 2026-12-05）** — 服务只监听 127.0.0.1 但无 Origin 的 POST 放行，恶意网页可打评分/备注/删除等接口（launcher 任意执行链已封死）。修复：_check_origin 前置 Sec-Fetch-Site 校验——cross-site 直接 403，same-origin/same-site/none 放行，无头=非浏览器（curl/脚本）放行；Origin 白名单保留兜底。测试锁 test_b1_sec_fetch_site_guard。
- [P3] **B3 封面信任规则统一** — 读取（游戏目录内校验）/下载（DLsite URL→covers/）/清理（covers/ 内+引用判断）三套规则并存，当前无已知漏洞，属一致性债。状态：暂缓


## 模型平台现状（2026-12-05 更新）

- **当前用 NVIDIA NIM**（nvidia-nim/moonshotai/kimi-k3.1-pro），火山方舟额度问题已不存在
- 冻结期限制解除，可正常开新功能（TCY 2026-12-05 确认）
- 恢复后优先：FB1 FANZA 抓取（P2）、FB4 平台标签（P2）、VNDB/Steam 刮削评估（P2）、FB9 多媒体库立项讨论（P3）
