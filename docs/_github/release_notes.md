## 🎁 Features

+ ✨ 新增 L2D 喵C，在配置面板提供 `L2D` 开关切换
+ ✨ L2D 伴随语料库，点击头部区域触发对话气泡，特定语料触发部分功能跳转,后续将定时云端更新
+ ✨ 主界面工具窗按钮（原`rvBtn`）改为动态svg，现版本起选择站点会进行延迟测速（用表情图展示）
+ 新增 macOS 专属 DMG 安装包构建脚本与部署文档，发布流程同步产出 `ComicGUISpider-macOS.dmg`
+ 内置四窗口交互式引导教程（主界面 / 预览浏览 / 工具工作台与订阅 / 配置面板）
  + 并新增只读快捷键速查表 (按 `?` / `Ctrl+/` 触发)
+ 每 6 整点内缓存第一次选 A 站的「成功」检测状态，即 `0, 6, 12, 18` 每段内再选 A 站不预检，各站缓存状态独立；
  + 配置快照变化或夜间模式右侧按键可`即时清理缓存状态`（仅持有站点缓存状态时出现）
+ 搜索栏新增统一联想补全（含站点语法提示）、双排预设标签，普通点击即可呼出
+ 选择站点后会有站点延图按钮（支持热采样校准阈值与 `Proxy On/Off` 状态切换）
+ 配置面板升级：支持自动保存、Bento 弹性开关与剪裁展开动画、独立 Cookie 浮窗管理，以及全窗口统一的右下角通知提示
+ 预览窗口增强：新增章节断档提示、
  + 卡片右键的二级菜单可提取作者 / 汉化组 / 系列名快速加进预设
  + 右下可热切换的浮动控制栏（去重 / UUID 等快捷操作）
+  `rvTool` 改为 `recordTool`（记录工具），改造底栏新增筛选输入框（带右键菜单弹输入历史）  
   + 右下发送搜索可下拉提取作者 / 汉化组 / 系列名（不保证准确度，按需输入框再调整）；订阅管理支持批量编辑
+ 聚合搜索（AGS）新增简繁中文智能实时过滤与离线本地封面展示；
+ `hitomiTool` 发送后会记忆已选 tag 并新增标签标记；WebDAV 面板支持快速加载、OpenList 路径与状态徽标
+ 工具工作台 `addons` 新增持久化标题重映射规则弹窗，并支持跨平台通过 `uv` 管理与启动独立项目 `ACGGR`（`acggr-py`）
+ 接入统一应用内更新器，重构并简化更新弹窗流程；`CGS Server` / MCP 新增账号状态、任务修复与诊断工具
+ 下载管线新增独立后处理队列与请求退避重试机制；
+ 文档站新增完整英文双语文档、更新站点监控图表

## 🐞 Fix/Upd

+ ⚠️ 正式移除内置 `scriptWin`（danbooru / pawchive / cbg 等相关模块），相关能力已抽离至独立项目 `ACGGR`，可通过工具工作台 `addons` 卡片管理与启动 &nbsp;&nbsp; <a href="https://github.com/jasoneri/ACGGR/tree/pyapp" target="_blank"><img src="https://img-cgs.101114105.xyz/file/acggr/1796713165392_cgs-showoff.svg" alt="ACGGR" height="56" align="absmiddle"></a>
+ 升级 `PySide6` 至 `6.12.1`，彻底修复上版本遗留的 Qt WebEngine 运行时证书问题，并优化浏览器配置复用与退出释放
+ 优化冷启动速度与机械盘冷读问题（工具工作台懒加载、WebEngine 预读、主窗口位置尺寸记忆），程序运行时放固态能有效缓解启动慢问题
+ 修复 7+ 站点适配问题（`comicabc`、`ehentai`、`jcomic`、`jestful`、`kaobei`、`mangadex`、`mh1234`），并修复 `ehentai` H@H / 509 异常
+ 更新 `wnacg` 与 `JM` 发布页并清理失效旧域名，升级时自动淘汰本地过期发布页缓存
+ 强化运行稳定性与安全性：新增 Windows 低完整性（Low-IL）环境防护、配置原子写入与统一日志脱敏、SQLite WAL 回退与只读查询加固、订阅路径安全边界及 `.cgsRule.json` 生命周期修复
+ 适配 Scrapy 2.17 异步机制与任务自动修复，单页下载失败改为平滑降级并保留失败提示；资源抓取仅对 429 / 5xx 重试
+ 修复明暗主题切换回归、预览空页剧集防护、跳页控件纵向挤压、`SpinBox` 兼容及弹窗遮罩闪烁等问题
+ 升级为 Qt 原生 `QTranslator` 多语言架构（支持中/英文），切换语言触发目标语言圆环倒计时并自动重启，启动引导图支持多语言动态渲染

***

## 🎁 Features

+ ✨ Added L2D MiaoC mascot with an `L2D` toggle in the Settings panel
+ ✨ Added L2D dialogue corpus: clicking the head area triggers speech bubbles, specific lines jump directly to app features, and the corpus will receive scheduled cloud updates
+ ✨ Replaced the Main Window tool workspace button (formerly `rvBtn`) with an animated SVG, and selecting a site now runs a latency check displayed with mascot expression cards
+ Added macOS DMG packaging scripts and deployment docs, shipping `ComicGUISpider-macOS.dmg` in GitHub Releases
+ Built-in interactive spotlight guided tours across all four windows (Main Window / Preview Browser / Tool Workspace & Subscriptions / Settings Panel)
  + Added a read-only shortcut cheatsheet modal (triggered by `?` / `Ctrl+/`)
+ Cached the first successful pre-check result per site within each 6-hour window (`0, 6, 12, 18`), skipping redundant pre-checks within the same window (cached independently per site)
  + Config snapshot changes or the button next to Dark Mode can `clear cached state immediately` (shown only when cached state exists)
+ Added unified search autocomplete suggestions (with site syntax hints) and 2-row preset pills that open on a normal click
+ Added a site latency button after selecting a site (with warm-sampled calibrated thresholds and a `Proxy On/Off` state toggle)
+ Upgraded the Settings panel with auto-save, Bento spring switches, clip-reveal expand animations, dedicated Cookie management flyouts, and unified bottom-right toast notifications across all windows
+ Enhanced the Preview window with episode gap indicators:
  + Card right-click submenu extracts author / scanlation group / series name and adds them directly to presets
  + Hot-toggleable floating control bar at bottom-right (dedup / UUID and quick actions)
+ Renamed `rvTool` to `recordTool` and reworked its bottom bar with a filter input box (right-click shows input history)
  + Bottom-right "Send to Search" dropdown extracts author / scanlation group / series names (best-effort accuracy; adjust in the search box as needed); added batch editing to Subscription management
+ Added Simplified/Traditional Chinese-aware live filtering and offline local covers to Aggregate Search (AGS)
+ `hitomiTool` now remembers selected tags after sending and adds tag marks; WebDAV panel gains fast-loading, OpenList path support, and status badges
+ Added a persistent title remap rules dialog to Tool Workspace → `addons`, along with cross-platform `uv`-managed installation and launch for the standalone `ACGGR` (`acggr-py`) project
+ Integrated a unified in-app updater and streamlined the update dialog flow; added account status, task repair, and diagnostics tools to `CGS Server` / MCP
+ Upgraded the download pipeline with a dedicated post-processing queue and request backoff retries
+ Added full English bilingual documentation and updated site status monitor charts on the docs site

## 🐞 Fix/Upd

+ ⚠️ Officially removed the built-in `scriptWin` module (`danbooru` / `pawchive` / `cbg`); its functionality now lives in the standalone `ACGGR` project, managed and launched from the Tool Workspace → `addons` card &nbsp;&nbsp; <a href="https://github.com/jasoneri/ACGGR/tree/pyapp" target="_blank"><img src="https://img-cgs.101114105.xyz/file/acggr/1796713165392_cgs-showoff.svg" alt="ACGGR" height="56" align="absmiddle"></a>
+ Upgraded `PySide6` to `6.12.1`, resolving the Qt WebEngine runtime certificate issue left over from the previous release, and improved browser profile reuse and clean shutdown release
+ Improved cold-start speed and HDD cold-read performance (Tool Workspace lazy-loading, WebEngine pre-read warmup, main window geometry persistence); running from an SSD noticeably reduces startup latency
+ Fixed compatibility issues across 7+ site providers (`comicabc`, `ehentai`, `jcomic`, `jestful`, `kaobei`, `mangadex`, `mh1234`), and fixed `ehentai` H@H / 509 errors
+ Updated `wnacg` and `JM` publish pages, dropped dead legacy domains, and auto-retired stale cached publish URLs on upgrade
+ Hardened runtime stability and security: added startup permission/writability detection for sandboxed/low-integrity Windows environments, atomic config writes, unified log redaction, SQLite WAL fallback and read-only query hardening, subscription path containment checks, and `.cgsRule.json` lifecycle fixes
+ Adapted to Scrapy 2.17 async behavior with task auto-repair, graceful single-page failure degradation (preserving failure notices), and 429 / 5xx-only retries in asset scrapers
+ Fixed dark/light theme switching regressions, empty-page episode guards in preview, vertical squeeze in stacked page-jump controls, `SpinBox` compatibility, and modal scrim flicker
+ Upgraded to a Qt-native `QTranslator` multi-language architecture (`zh_CN` / `en_US`): switching languages shows a target-language countdown ring before auto-restarting, and the splash guide renders localized text dynamically
