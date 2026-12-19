# 💻 macOS Deployment

## 📑 Notes

::: tip The launcher script defaults to Gitee and mainland China PyPI mirrors (`-s 1`). Users outside mainland China can pass `-s 0` for official PyPI or install directly via [`uv tool`](/en/deploy/quick-start#_1-download-deploy).
:::

macOS releases are now distributed exclusively as **`ComicGUISpider-macOS.dmg`** (legacy `CGS-macOS*.7z` archives have been retired). `CGS.app` inside the DMG is a lightweight launcher shell while the actual application lives in `uv tool` — **for routine version updates, use the built-in updater or `uv tool`, with no need to re-download the `.dmg`**.

## ⛵️ Installation & First Launch (Choose Either)

### Option 1: One-Line Terminal Setup (Recommended — Auto-Clears Gatekeeper Quarantine)

Run the command below in `Terminal.app`. It automatically installs `Homebrew` (if missing), `uv`, and `ComicGUISpider`, then **reuses `~/Downloads/ComicGUISpider-macOS.dmg` or downloads it from GitHub Releases, silently installs `CGS.app` into `/Applications/CGS.app`, and strips quarantine attributes automatically**:

```bash
curl -fsSL https://raw.githubusercontent.com/jasoneri/ComicGUISpider/GUI/deploy/launcher/mac/init.bash | bash -s 0
```

*(In mainland China, replace the URL with `https://gitee.com/json_eri/ComicGUISpider/raw/GUI/deploy/launcher/mac/init.bash` and use `bash -s 1`.)*

::: tip Install `CGS.app` Desktop Launcher Only
If you already installed `cgs` via `uv tool` and only want `CGS.app` silently installed into `/Applications` with quarantine stripped:
```bash
curl -fsSL https://raw.githubusercontent.com/jasoneri/ComicGUISpider/GUI/deploy/launcher/mac/init.bash | bash -s -- --install-app-only
```
:::

### Option 2: Manual `ComicGUISpider-macOS.dmg` Drag-and-Drop

1. Download **`ComicGUISpider-macOS.dmg`** from the [Releases page](https://github.com/jasoneri/ComicGUISpider/releases/latest), double-click to mount it, and drag **`CGS.app`** into **`Applications`**.
2. Clear the first-launch Gatekeeper restriction (see below), then open `/Applications/CGS.app`.

:::: warning Because Apple developer signing requires a paid certificate, macOS Gatekeeper restricts opening browser-downloaded apps on first launch
::: details How to allow `CGS.app` (verified on macOS 15 Sequoia / 26 / 27+ & earlier) ⇩
- **Method A (One-line Terminal command — run BEFORE first double-click)**: After dragging `CGS.app` into `/Applications`, **do not double-click it yet** — run the command below in Terminal first to strip the browser `com.apple.quarantine` attribute, then double-click `CGS.app` normally:
  ```bash
  xattr -cr /Applications/CGS.app
  ```
  > If you already double-clicked and got blocked on macOS 15–27+, either click **Done** and use **Method B** below (**System Settings → Open Anyway**), or delete `/Applications/CGS.app`, drag it in again from the DMG, and run `xattr -cr /Applications/CGS.app` before opening it.
- **Method B (Pure-GUI mouse approval — no Terminal needed)**:
  - **macOS 15 Sequoia / 26 / 27+ and later** (Apple removed the old right-click-twice shortcut): Double-click `CGS.app` once and click **Done** on the Gatekeeper dialog (do **not** move to Trash). Then open **System Settings → Privacy & Security → Security**, scroll down, and click **Open Anyway** — works purely with the mouse, no Terminal required.
  - **macOS 14 Sonoma and earlier**: Right-click `CGS.app` → **Open** → click Cancel → right-click `CGS.app` → **Open** again and confirm. Subsequent launches work via normal double-click.
:::
::::

| Step | How `CGS.app` Works |
|:---:|:---|
| 1. First-Run Setup | If `uv` / `cgs` is not installed yet when `CGS.app` opens, a dialog offers to launch `Terminal.app` and run `init.bash` automatically to set up `brew`, `uv`, and `ComicGUISpider`. |
| 2. Regular Launch & Updates | On subsequent launches, `CGS.app` injects Homebrew and `uv tool dir --bin` into `PATH` and starts `cgs` directly. Updates applied via the built-in updater take effect immediately on the next launch. |

::: danger Switching PyPI Mirrors
If initialization fails with a network error mentioning `pypi`, switch mirrors via the trailing argument in `...-s <index>` (`1` Tsinghua, `2` Aliyun, `3` Huawei Cloud, `0` official PyPI) — see the [mirror index mapping](/en/config/#pypi-source).
:::

:::: warning _**Source Code Root Directory**_
Run `uv tool dir` in Terminal and append `/comicguispider/lib/python3.x/site-packages` (where `python3.x` matches your Python version directory, e.g. `python3.12` or `python3.13`).

::: tip Whenever documentation refers to paths starting with `site-packages`
Across this macOS guide, the main README, release notes, and issues, `site-packages` refers to the source code root directory above.
:::
::::

## 🔰 Others

### `CGS.app` shares the exact same `uv tool` environment as Terminal

All `uv tool` commands documented across the site work interchangeably with `CGS.app`, for example:

```bash
# 1. Run GUI or CLI from terminal
cgs
cgs-cli --help
# Or run ephemerally
uvx --from comicguispider cgs

# 2. Update or pin to a specific version (e.g., 2.14.0)
uv tool install ComicGUISpider==2.14.0 --force
# (For mainland China mirror, append: --index-url https://pypi.tuna.tsinghua.edu.cn/simple)
```

### Bug Reports / Submitting Issues

When encountering issues running CGS on macOS, please check logs (or troubleshoot with an AI assistant) first to distinguish macOS environment/permission issues from `CGS` bugs, and include your macOS version and CPU architecture in the issue.

::: tip Check your architecture
```bash
uv run python -c "import platform; print(platform.machine())"
```
:::
