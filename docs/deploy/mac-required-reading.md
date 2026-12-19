# 💻 macOS( mac 操作系统) 部署

## 📑 说明

::: tip 安装脚本默认使用 Gitee 与国内 PyPI 镜像源；海外网络环境也可直接使用 [uv tool 方式部署安装](/deploy/quick-start#1-下载--部署)
:::

macOS 端现统一采用 **`ComicGUISpider-macOS.dmg`** 分发（已废弃旧版 `CGS-macOS*.7z` 压缩包）。镜像内的 `CGS.app` 是轻量启动器薄壳，实际业务代码由用户态 `uv tool` 托管——**日常版本升级只需使用软件内置更新器或 `uv tool` 命令，无需重复下载 `.dmg`**。

## ⛵️ 安装与首次运行（二选一）

### 方式一：终端一键自动部署（推荐，自动绕过未签名拦截）

在终端（Terminal）直接执行以下命令，脚本会自动检测并安装 `Homebrew`、`uv` 与 `ComicGUISpider`，同时**自动下载（或复用 `~/Downloads/ComicGUISpider-macOS.dmg`）并静默挂载将 `CGS.app` 装入 `/Applications/CGS.app`，自动清理隔离属性**：

```bash
curl -fsSL https://gitee.com/json_eri/ComicGUISpider/raw/GUI/deploy/launcher/mac/init.bash | bash -s 1
```

::: tip 仅补装桌面图标 `CGS.app`
若你之前已通过 `uv tool` 装好 `cgs`，只想单独把 `CGS.app` 静默装入 `/Applications` 并自动剥离隔离属性，可执行：
```bash
curl -fsSL https://gitee.com/json_eri/ComicGUISpider/raw/GUI/deploy/launcher/mac/init.bash | bash -s -- --install-app-only
```
（若 GitHub Release 下载较慢，可在命令前加 `CGS_GH_PROXY=https://你的加速前缀`）
:::

### 方式二：手动下载 `ComicGUISpider-macOS.dmg` 拖拽安装

1. 前往 [Releases 页面](https://github.com/jasoneri/ComicGUISpider/releases/latest) 下载 **`ComicGUISpider-macOS.dmg`**，双击挂载后将左侧 **`CGS.app`** 拖入右侧 **`Applications`** 文件夹。
2. 解除首次打开的系统门禁拦截（见下方说明），随后双击 `/Applications/CGS.app` 启动。

:::: warning mac 由于 Apple 开发者签名证书收费，浏览器下载的 DMG 拖入后初次打开会受 Gatekeeper 拦截
::: details 正确放行操作（实测适配 macOS 15 Sequoia / 26 / 27+ 及更早版本）⇩
- **方法 A（终端一行命令，务必在首次双击前执行）**：将 `CGS.app` 拖入 `/Applications` 后，**切勿先双击打开**，先在终端执行以下命令剥离浏览器下载附加的 `com.apple.quarantine` 隔离属性，之后即可直接双击启动：
  ```bash
  xattr -cr /Applications/CGS.app
  ```
  > 若已在 macOS 15–27+ 上提前双击并弹出拦截框，请直接点 **完成** 并改用下方 **方法 B（系统设置 → 仍要打开）**；或先删除 `/Applications/CGS.app`、从 DMG 重新拖入后再先执行 `xattr -cr /Applications/CGS.app`。
- **方法 B（纯鼠标图形界面放行，无需打开终端）**：
  - **macOS 15 Sequoia / 26 / 27+ 及更新版本**（系统已移除旧版“右键打开两次”入口）：先双击一次 `CGS.app`，弹窗提示无法验证时点 **完成（Done）**（不要移到废纸篓）；随后打开 **系统设置 → 隐私与安全性 → 安全性**，滑到底部点击 **仍要打开（Open Anyway）** 即可全程纯鼠标完成放行，无需使用终端。
  - **macOS 14 Sonoma 及更早版本**：对 `CGS.app` 右键点击 **打开** → 点取消 → 再次右键点击 **打开**，在弹窗中确认打开即可；后续均可直接双击启动。
:::
::::

| 步骤 | `CGS.app` 运行机制解析 |
|:---:|:---|
| 1. 首次初始化 | 初次打开 `CGS.app` 若检测到尚未安装 `uv` / `cgs`，会弹窗提示 **“立即初始化”**，点击后自动唤起终端执行 `init.bash`（Gitee 主源 + GitHub 自动回退）完成 `brew`、`uv` 与 `ComicGUISpider` 安装。 |
| 2. 常规启动与更新 | 后续双击 `CGS.app` 会自动补齐 Homebrew 与 `uv tool dir --bin` 环境变量并直接秒开 `cgs`；通过软件内置更新器升级后，下次双击即自动运行新版本。 |

::: danger 换源相关
初始化过程中若出现带 `pypi` 字样的网络报错，可尝试切换国内镜像源重跑上方一键命令。  
命令末尾 `...-s 1` 的数字对应 PyPI 源序号（`1` 清华、`2` 阿里、`3` 华为、其他数字为官方源），详见 [序号映射](/config/#pypi%E6%BA%90-pypi-source)。  
:::

:::: warning _**源码根目录**_  
在终端执行 `uv tool dir`，输出路径下拼接 `/comicguispider/lib/python3.x/site-packages`（其中 `python3.x` 为具体 Python 版本目录，如 `python3.12` 或 `python3.13`）。  

::: tip 所有文档中由 `site-packages` 开始的目录  
包括本 macOS 部署说明、主 README、Release 页面与 Issue 中提到的 `site-packages`，均指上方定位到的源码根目录。
:::
::::

## 🔰 其他

### 部署后的 `CGS.app` 与终端 `uv tool` 环境完全共通  

所有文档提及的 `uv tool` 命令均可直接在终端混用，例如：

```bash
# 1. 终端直接运行 GUI 或 CLI
cgs
cgs-cli --help
# 或免安装临时运行
uvx --from comicguispider cgs

# 2. 更新或锁定到指定版本（例如 2.14.0）
uv tool install ComicGUISpider==2.14.0 --force --index-url https://pypi.tuna.tsinghua.edu.cn/simple
```

### bug report / 提交报错 issue

macOS 上运行出现问题时，建议先结合日志或 AI 协助排查属于 macOS 环境/权限问题还是 `CGS` 本身问题，并在 Issue 中附上系统版本与芯片架构。

::: tip 获取架构命令
```bash
uv run python -c "import platform; print(platform.machine())"
```
:::
