# 🕑 更新历史

## `v2.14.0`

### 🎁 Features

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

### 🐞 Fix/Upd

+ ⚠️ 正式移除内置 `scriptWin`（danbooru / pawchive / cbg 等相关模块），相关能力已抽离至独立项目 `ACGGR`，可通过工具工作台 `addons` 卡片管理与启动 &nbsp;&nbsp; <a href="https://github.com/jasoneri/ACGGR/tree/pyapp" target="_blank"><img src="https://img-cgs.101114105.xyz/file/acggr/1796713165392_cgs-showoff.svg" alt="ACGGR" height="56" align="absmiddle"></a>
+ 升级 `PySide6` 至 `6.12.1`，彻底修复上版本遗留的 Qt WebEngine 运行时证书问题，并优化浏览器配置复用与退出释放
+ 优化冷启动速度与机械盘冷读问题（工具工作台懒加载、WebEngine 预读、主窗口位置尺寸记忆），程序运行时放固态能有效缓解启动慢问题
+ 修复 7+ 站点适配问题（`comicabc`、`ehentai`、`jcomic`、`jestful`、`kaobei`、`mangadex`、`mh1234`），并修复 `ehentai` H@H / 509 异常
+ 更新 `wnacg` 与 `JM` 发布页并清理失效旧域名，升级时自动淘汰本地过期发布页缓存
+ 强化运行稳定性与安全性：新增 Windows 低完整性（Low-IL）环境防护、配置原子写入与统一日志脱敏、SQLite WAL 回退与只读查询加固、订阅路径安全边界及 `.cgsRule.json` 生命周期修复
+ 适配 Scrapy 2.17 异步机制与任务自动修复，单页下载失败改为平滑降级并保留失败提示；资源抓取仅对 429 / 5xx 重试
+ 修复明暗主题切换回归、预览空页剧集防护、跳页控件纵向挤压、`SpinBox` 兼容及弹窗遮罩闪烁等问题
+ 升级为 Qt 原生 `QTranslator` 多语言架构（支持中/英文），切换语言触发目标语言圆环倒计时并自动重启，启动引导图支持多语言动态渲染

::: tip 备用更新方法  
win绿色包(exe): 先去 [对应版本的tag下载zip](https://github.com/jasoneri/ComicGUISpider/tags)  
&emsp;&emsp;然后解压覆盖在`解压目录\comicguispider\Lib\site-packages`里  
mac/终端uv：如上下载 {tag}.zip，解压目录直接跑 `uv run CGS.py`  
:::

---

> [!Info] 下方记录会忽略修复动作相关的记录，含引导意义的条目除外

::: details v2.13.0

+ 工具视窗改版，聚合搜索等全整合至此，hitomiTool 等已做了适配性更新
+ 新增 webdav 功能，通过工具视窗内面板管理，跟配置的储存目录绑定
+ kemono 全面改为 `pawchive`
+ 🌐支持 `mangadex` (不全面)
+ ⚠️ scriptWin(danbooru/~~kemono~~pawchive) 的入口更改为 工具视窗-addons 的第二个按钮格，网站选择框的序号7已清除。scriptWin 因个人判断后续将抽离出单独的项目，此举为提前适应
+ 发布页管理优化
+ ehentai 下载优化，图床节点失败自动转移
+ wnacg 搜索将忽略合集
+ 修复 hitomi 内多种 tag 失败问题，现表格可数量倒序
+ 优化 danbooru 中键点击关闭的抖动
+ 恢复主界面的右键`加进预设`
+ 修复各站点预设的 `首页` 问题
+ 修复 21 号的多个运行时证书等问题，但 qt webengine 官方始终没更新得等下版本处理
:::

::: details v2.12.1

+ danbooru 新增 单细胞生物也能轻松出图 的 comfy tag 生成流，使用的 ANIMA 模型
+ danbooru 瀑布流新增右下分页导航悬浮
+ script 选择时会默认下载 aira2 代替此前的 motrix 前置需求，具体[参阅文档](https://cgs.101114105.xyz/script/#%E2%9A%A0%EF%B8%8F-%E9%80%9A%E7%94%A8%E5%89%8D%E7%BD%AE%E9%A1%BB%E7%9F%A5)
+ 追加登录模块，支持 jm/ehentai/mangabz/nhentai/manhuagui/dm5/comicabc，点按钮进官方登录页右键保存 cookies 到本地，实际使用仍在试行中仅支持一些线上收藏预览的功能，不保证可用
+ 引入公告系统，当前有个问卷调查
+ 本地收藏与订阅触发一致（漫画卡封面右上），[订阅管理面板](https://cgs.101114105.xyz/feat/#_4-%E8%AE%A2%E9%98%85%E7%AE%A1%E7%90%86%E9%9D%A2%E6%9D%BF-%E8%AF%95%E8%A1%8C%E4%B8%AD)已独立，入口设在 rvTool 的右下按钮
+ 配合订阅管理，托盘调度已测试自动下载 > 本地最新
+ danbooru 若干交互修复
+ wnacg 代理不受国内域名影响修复，进度条跟进修复，✨ 图链修复
+ ✨ jm 访问修复
+ nh 的启动探针环境测试修复，jestful 封面加载修复
+ dm5 图源下载优化
+ 修复 jcomic 图源下载
+ ✨ 优化预处理取消后不再阻塞；优化 scriptWin 进入；优化启动
+ ✨ danbooru 输入框联想选择回车优化
+ 优化 win int 的更新相关
+ aria2 二进制改存用户配置目录
:::

::: details v2.11.1

+ 加入 搜索/翻页/提交任务的 Loader ，优化内置浏览器的等待体感
+ danbooru tag 管理面板新增 ai 后台翻译 tag 功能
+ jm：扩展正确区分出带章节的漫画卡片，下半区补齐收藏/订阅勾选，并修复下半区域漫画卡片的章节下载
+ 搜索输入栏右键菜单增设历史记录，共用不分站点
****
:::

::: details v2.11.0

+ CGS server/mcp ，由配置窗口点击 `CGS server` 触发托盘，配合 [rv-app](https://rv.101114105.xyz/guide/mobile.html) 使用
+ 自定义站点选择框支持显示/隐藏
+ discord 分享模块
+ Danbooru 支持 视频播放下载，zip下载，扩展按键绑定
+ 🌐支持 `jcomic`
+ 🌐支持 `mh1234`
+ 🌐支持 `无限动漫` （comicabc，暂定用这英文映射啊嗯..）
+ 🌐支持 `dm5`
+ 🌐支持 `nhentai`
+ 🌐支持 `manhuagui` （漫画柜）
+ 🌐支持 `rumanhua` （如漫画）
+ 补漏页:重新提交任务优化为细化只补漏掉的页
+ Danbooru 分页标识,视频标识,已收藏标识等
+ hitomi/Script(Kemono)/nhentai 预处理改为 ci raleases/preset生成，使用时下载（带进度反馈）
+ 优化 scriptWin 的进入条件

:::

::: details v2.10.0
+ 🌐支持 `jestful`
+ ✨新增 Danbooru
+ ✨新增 Cbg(CornerBackground)
+ CGS-docs 增设 站点状态 交互
+ 架构改变，交互与下载分离，重置搜索
+ doh 相关
+ html/卡片样式改变(bootstrap转tailwind)，新增 fixHtml
+ 发布页域名管理主动触发
+ 一键补漏页
:::

::: details v2.9.11
+ 任务板视觉操作增强
+ slot 兜底捕捉
+ _pystand_static.int 指定版本安装
+ bg_path 高度自动调节
:::

::: details v2.9.9
+ ui 大改，加入几个动画，去掉搜索键/序号输入框，统一预览键调度
+ 发布页交互优化，预览选择交互增强
:::

::: details v2.9.0
+ CGSMid
+ 常规漫预览，与 CGSMid 相斥
+ 版本更新提醒
:::

::: details v2.8.6
+ 新增 [h-comic](https://h-comic.com) 站点支持
+ rvTool 布局更改，并加入新功能 `以图搜索`
+ 聚合搜索增加 [from 剪贴板](/feat/ags.html#_2-%E5%89%AA%E8%B4%B4%E6%9D%BF) 方式
+ kemono 本地收藏增加作者头像缓存
:::

::: details v2.8.5
+ 更新内置浏览器样式
+ (内置浏览器发起的)发布页右键菜单支持手动输入域名
:::

::: details v2.8.0
+ 整改存储目录，区分后处理模式  
+ 补全元数据，并基于 `储存目录/rV.db` 本地储存信息  
+ rvTool 的显示记录增强，区分🔞  
:::

<details>
<summary> 古早记录 ⇩</summary>

::: details v2.2.5

+ ✨jm 支持章节，仅在读剪贴板可用；去重机制对于章节同样生效  
+ 配置栏 eh_cookies 改为 cookies  
+ 将耗时操作置于预处理后台线程；将诸多耗时 io 改为异步

:::
::: details v2.2.4

+ 工具视窗增设 statusTool

:::
::: details v2.2.3

+ 工具视窗增设 domainTool；hitomiTool 也转移至其中  
+ 配置系记录系的文件转移位置  
+ hitomi 用异步并发做归并了  
+ macOS-init.app 去除，改为 bash 命令自执行  
+ mac python 改为 uv

:::
::: details v2.2.2

+ 增设 rV 按钮，工具视窗  
+ 设置储存目录防呆  

:::
::: details v2.2.0 | ~ 2025-05-20

+ 🌐支持`hitomi` （部分）
+ Kemono 脚本集更新（下载引擎使用强大的 `Motrix-PRC`）  
+ 页数命名优化：更改为纯数字补零命名，附带可选 [文件命名后缀修改](/config/#其他-yml-字段)  
+ i18n 自动编译优化  
+ 使用 astral-sh/uv 管理依赖

:::
::: details v2.1.3 | ~ 2025-04-19

+ 支持 i18n  
+ 增加贡献指南等，文档优化，并建成 github-pages 做官网

:::
::: details v2.1.2 | ~ 2025-04-12

+ 更换看板娘  
+ 版面增设各网站运行状态

:::
::: details v2.1.0 | ~ 2025-03-29

+ 为预览窗口各封面右上增设badge
+ 将`requirements.txt`分别以`win`,`mac_x86_64`,`mac_arm64`编译

:::
::: details v2.0.0 | ~ 2025-03-21

+ `使用说明`与`更新`在`v2.0.0`后将设置在配置窗口的左下按钮，绿色包可执行程序只保留主程序（macOS加个初始化.app）  
+ 优化更新流程，贴近主流软件体验  
+ ✨使用`QFluentWidgets`优化界面与操作体验  
  + 搜索框右键选项`展开预设`, 序号输入框也有  
  + 预览窗口改造了右键菜单，增设翻页进去菜单项，附带有`CGS`内的全局快捷键  
  + 正确处理小数位级系统缩放，去掉`同步系统缩放`也有良好界面体验
（操作参考[`v1.6.3`删代码部分](#v1-6-3-2025-02-13)，后续若有反响则做成开关之类提供切换）

:::
::: details v1.8.2 | ~ 2025-03-08

+ ✨预览窗口新增`复制`未完成任务按钮，配合剪贴板功能功能的流程，常用于进度卡死不动重下或补漏页

:::
::: details v1.7.5 | ~ 2025-03-01

+ 序号输入扩展：输入框支持单个负数，例`-3`表示选择倒数三个

:::
::: details v1.7.2 | ~ 2025-02-24

+ ✨新增`增加标识`开关勾选，为储存目录最后加上网站url上的作品id  
+ ✨细化任务：预览窗口的`子任务进度`视图  
+ 处理拷贝的隐藏漫画  
+ 修正往后jm全程不走代理（如有jm需要走代理的场景请告知开发者） 

:::
::: details v1.6.3 | ~ 2025-02-13

+ ✨配置窗口新增`去重`勾选开关：分别有预览提示样式和自动过滤
+ ✨增加命令行工具(crawl_only.py)使用
+ 优化高分辨率(原开发环境为1080p)；若显示不理想可桌面右键显示设置缩放改为100%，或在[`CGS.py`](https://github.com/jasoneri/ComicGUISpider/blob/GUI/CGS.py)中删除带`setAttribute(Qt.AA_` 的两行代码

:::
::: details v1.6.2 | ~ 2024-12-08

+ ✨增加域名缓存机制（针对jm/wnacg发布页访问错误），每12小时才刷新可用域名，缓存文件为`__temp/xxx_domain.txt`，可删可改
+ 处理部分用户环境无法显示ui图标相关资源问题（如对比动图/视频仍有ui图标没显示，请反馈）

:::
::: details v1.6.1 | ~ 2024-11-23 
+ ✨新增读剪切板匹配生成任务功能

:::
::: details v1.6.0 | ~ 2024-09-30
+ 🌐支持`Māngabz`
+ ✨支持`macOS`
+ 🌐支持`exhentai`
  + [`exhentai`]优化e绅士标题取名，优先使用副标题的中/日文作为目录名
+ ✨新增翻页功能
  + 翻页时保留选择状态
+ ✨新增预览功能
> [!Info] 内置小型浏览器，无需打开电脑浏览器，视频3有介绍各种用法

:::
::: details v1.5 | 上世纪 ~ 2024-08-05
+ ✨发布相关
> [!Info] 发布开箱即用版，GUI视频使用指南

+ ✨脚本集说明(kemono,saucenao)
  + 新增`nekohouse`
+ 🌐支持`jm(禁漫)`
  + 支持车号输入
+ 🌐支持`拷贝漫画`
  + 在配置设了代理后能解锁部分漫画章节
  + 处理章节数量大于300
+ 🌐支持`wnacg`

:::
</details>
