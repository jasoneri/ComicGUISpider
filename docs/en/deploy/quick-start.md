# 🚀 Quick Start

::: warning ⚠️ The CGS source / extraction path must not contain non-ASCII (e.g., Chinese) characters or punctuation
:::

## 1. Download / Deploy

+ Directly download the [📦Portable Package](https://github.com/jasoneri/ComicGUISpider/releases/latest) (on Windows, extract `CGS.7z`; on macOS, mount `ComicGUISpider-macOS.dmg` and drag `CGS.app` into `Applications`). Launching the app for the first time will automatically run the deployment setup.

::: warning macOS users must read the [macOS Deploy](./mac-required-reading.md) guide
:::

+ Or install via `uv tool`

::: details Detailed `uv tool` deployment steps: ⇩
1. Install [uv](https://github.com/astral-sh/uv) — easiest via `brew`, or use the official [install script](https://docs.astral.sh/uv/#installation).
2. Install Python (if not already installed):
```bash
uv python install 3.13
# For mainland China mirror:
# uv python install 3.13 --mirror https://mirror.nju.edu.cn/github-release/astral-sh/python-build-standalone
```
3. (Optional) Keep your Windows `C:` drive clean: replace `D:\uv` below with your preferred folder, create `cache`, `tools`, and `bin` subdirectories, then run the following commands in PowerShell and restart your terminal:
```powershell
[System.Environment]::SetEnvironmentVariable("UV_CACHE_DIR", "D:\uv\cache", "User")
[System.Environment]::SetEnvironmentVariable("UV_TOOL_DIR", "D:\uv\tools", "User")
[System.Environment]::SetEnvironmentVariable("UV_TOOL_BIN_DIR", "D:\uv\bin", "User")
uv tool update-shell
```

4. Install / run CGS with `uv`:
```bash
uv tool install ComicGUISpider
# Or run directly via uvx:
# uvx ComicGUISpider
# (For mainland China mirror, append: --index-url https://pypi.tuna.tsinghua.edu.cn/simple)
```
:::
::: info If you clone the source code via `git`, manage the environment yourself using `uv sync`
:::

## 2. Usage

::: tip The non-portable commands below assume you have already run `uv tool update-shell`
Otherwise, use `uvx --from comicguispider cgs`
:::

### Standard GUI

```cmd
cgs
```

Or launch the 📦portable package executable directly.

### CLI Tool

```cmd
cgs-cli --help
```

Or using the portable package environment, open a terminal in the extracted folder and run:

```cmd
.\bin\cgs-cli.exe --help
```

::: info Check `--help` for usage instructions
The current version supports basic downloading and debugging (more capabilities will be added over time).  
CLI settings can be edited via the GUI or directly in `conf.yml` ([📒3. Config File Paths](/en/faq/extra#_3-config-file-paths)).
:::

## 3. Configuration

For custom preferences and options, see the [🔨Main Config](/en/config/index.md) documentation.

## 4. Update

+ CGS includes a built-in updater and daily update check.
::: info When `local version` < `latest stable version` < `latest dev version`
You must update to the `latest stable version` first before updating to the `latest dev version`.
:::

+ Or install a specific version with `uv tool` (e.g., `2.9.11`):

```zsh
uv tool install ComicGUISpider==2.9.11 --force --reinstall
# (For mainland China mirror, append: --index-url https://pypi.tuna.tsinghua.edu.cn/simple)
```

+ Or install a specific version via the Windows portable package (e.g., `2.9.11`):

```cmd
.\CGS.exe -v 2.9.11
# (For mainland China mirror, append: -i https://pypi.tuna.tsinghua.edu.cn/simple)
```

::: warning
Extra `uv` options: append `--` followed by extra `uv tool install` flags, for example to pin a dependency version temporarily:

```cmd
.\CGS.exe -v 2.9.11 -- --with Scrapy==2.15.1
```
:::

## 5. Companion Reader

[![Go to redViewer]({{URL_GHSTAT}}/api/pin/?username=jasoneri&repo=redViewer&show_icons=true&bg_color=60,ef4057,cf4057,c44490&title_color=4df5b4&hide_border=true&icon_color=e9ede1&text_color=e9ede1)](https://github.com/jasoneri/redViewer)
