# 🕑 Changelog

## `v2.14.0`

### 🎁 Features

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

### 🐞 Fix/Upd

+ ⚠️ Officially removed the built-in `scriptWin` module (`danbooru` / `pawchive` / `cbg`); its functionality now lives in the standalone `ACGGR` project, managed and launched from the Tool Workspace → `addons` card &nbsp;&nbsp; <a href="https://github.com/jasoneri/ACGGR/tree/pyapp" target="_blank"><img src="https://img-cgs.101114105.xyz/file/acggr/1796713165392_cgs-showoff.svg" alt="ACGGR" height="56" align="absmiddle"></a>
+ Upgraded `PySide6` to `6.12.1`, resolving the Qt WebEngine runtime certificate issue left over from the previous release, and improved browser profile reuse and clean shutdown release
+ Improved cold-start speed and HDD cold-read performance (Tool Workspace lazy-loading, WebEngine pre-read warmup, main window geometry persistence); running from an SSD noticeably reduces startup latency
+ Fixed compatibility issues across 7+ site providers (`comicabc`, `ehentai`, `jcomic`, `jestful`, `kaobei`, `mangadex`, `mh1234`), and fixed `ehentai` H@H / 509 errors
+ Updated `wnacg` and `JM` publish pages, dropped dead legacy domains, and auto-retired stale cached publish URLs on upgrade
+ Hardened runtime stability and security: added startup permission/writability detection for sandboxed/low-integrity Windows environments, atomic config writes, unified log redaction, SQLite WAL fallback and read-only query hardening, subscription path containment checks, and `.cgsRule.json` lifecycle fixes
+ Adapted to Scrapy 2.17 async behavior with task auto-repair, graceful single-page failure degradation (preserving failure notices), and 429 / 5xx-only retries in asset scrapers
+ Fixed dark/light theme switching regressions, empty-page episode guards in preview, vertical squeeze in stacked page-jump controls, `SpinBox` compatibility, and modal scrim flicker
+ Upgraded to a Qt-native `QTranslator` multi-language architecture (`zh_CN` / `en_US`): switching languages shows a target-language countdown ring before auto-restarting, and the splash guide renders localized text dynamically

::: tip Alternative Update Method
Windows portable package (`.exe`): download the [matching version tag zip](https://github.com/jasoneri/ComicGUISpider/tags)  
&emsp;&emsp;and extract it over `<extract_dir>\comicguispider\Lib\site-packages`  
macOS / terminal `uv`: download `{tag}.zip` as above, extract it, and run `uv run CGS.py` directly inside the extracted directory
:::

---

> [!Info] The historical records below omit routine bug-fix entries unless they provide useful guidance.

::: details v2.13.0

+ Redesigned the Tool Workspace window, consolidating Aggregate Search and other tools into one place, with compatibility updates for `hitomiTool` and others
+ Added WebDAV support managed through the Tool Workspace panel and bound to the configured save directory
+ Replaced `kemono` across the board with `pawchive`
+ 🌐 Added support for `mangadex` (partial)
+ ⚠️ Moved the `scriptWin` (`danbooru` / ~~`kemono`~~ `pawchive`) entry to the second tile in Tool Workspace → `addons`, and removed index `7` from the site selector. `scriptWin` will be spun off into a standalone project, and this prepares for that transition
+ Improved publish-page domain management
+ Improved `ehentai` downloads with automatic failover when an image CDN node fails
+ `wnacg` search now ignores anthology collections
+ Fixed multiple tag failures in `hitomi`, and table columns can now be sorted descending by count
+ Reduced jitter when closing `danbooru` items with middle-click
+ Restored the Main Window right-click `Add to Presets` action
+ Fixed the `Index` preset across sites
+ Fixed several runtime certificate issues from the 21st; Qt WebEngine itself still awaits an upstream update in a future release
:::

::: details v2.12.1

+ `danbooru`: added an ultra-simple ComfyUI tag generation workflow powered by the ANIMA model
+ `danbooru`: added floating bottom-right pagination controls to the waterfall view
+ `script`: now downloads `aria2` by default instead of requiring `Motrix` beforehand; see the [Script docs](/en/script/)
+ Added a login module supporting `jm` / `ehentai` / `mangabz` / `nhentai` / `manhuagui` / `dm5` / `comicabc` — open the official login page via the button and right-click to save cookies locally (still experimental, currently only supports some online favorite previews, no guarantees)
+ Introduced an announcement system (currently includes a user survey)
+ Unified local favorites and subscriptions (top-right of comic card covers); separated the [Subscription Management Panel](/en/feat/#_4-subscription-management-panel-experimental) (accessible from the bottom-right button in `rvTool`)
+ Tested automated tray scheduling for subscriptions to download chapters newer than local
+ Several `danbooru` interaction fixes
+ `wnacg`: fixed proxy handling not being affected by mainland domains, fixed progress-bar tracking, ✨ fixed image links
+ ✨ Fixed `jm` access
+ Fixed `nhentai` startup probe environment checks and `jestful` cover loading
+ Optimized `dm5` image source downloads
+ Fixed `jcomic` image source downloads
+ ✨ Canceling preprocessing no longer blocks; optimized `scriptWin` entry and app startup
+ ✨ Improved Enter-key confirmation for autocomplete suggestions in `danbooru`
+ Improved Windows `.int` updater behavior
+ Moved the `aria2` binary into the user configuration directory
:::

::: details v2.11.1

+ Added loading indicators for search / pagination / task submission to improve responsiveness in the built-in browser
+ Added background AI tag translation in the `danbooru` tag management panel
+ `jm`: properly distinguished multi-chapter comic cards, added favorite/subscribe checkboxes to the lower section, and fixed chapter downloads for lower-section cards
+ Added shared cross-site search history to the search input right-click menu
:::

::: details v2.11.0

+ Added `CGS Server` / `MCP`: click `CGS Server` in the Settings dialog to launch the tray service for use with [rv-app](https://rv.101114105.xyz/guide/mobile.html)
+ Added show/hide customization for the site selector dropdown
+ Added Discord share module
+ `Danbooru`: added video playback/download, ZIP download, and extended keybindings
+ 🌐 Added support for `jcomic`
+ 🌐 Added support for `mh1234`
+ 🌐 Added support for `comicabc` (ComicABC)
+ 🌐 Added support for `dm5`
+ 🌐 Added support for `nhentai`
+ 🌐 Added support for `manhuagui`
+ 🌐 Added support for `rumanhua`
+ Missing-page recovery: resubmitting a task now fetches only the missing pages
+ `Danbooru`: added pagination, video, and favorited badges
+ Moved `hitomi` / `Script (Kemono)` / `nhentai` preprocessing assets to CI releases/presets downloaded on demand with progress feedback
+ Improved entry conditions for `scriptWin`

:::

::: details v2.10.0
+ 🌐 Added support for `jestful`
+ ✨ Added `Danbooru`
+ ✨ Added `Cbg` (CornerBackground)
+ Added interactive Site Status board to CGS-docs
+ Architectural refactor: decoupled UI interaction from downloads, added Reset Search
+ Added DoH-related support
+ Migrated HTML/card styling from Bootstrap to Tailwind; added `fixHtml`
+ Added manual trigger for publish-page domain management
+ Added one-click missing-page recovery
:::

::: details v2.9.11
+ Enhanced visual controls on the task board
+ Added fallback slot exception catching
+ Added version-pinned installation in `_pystand_static.int`
+ Added automatic height adjustment for `bg_path`
:::

::: details v2.9.9
+ Major UI overhaul: added animations, removed Search button and index input box, unified scheduling under the Preview button
+ Improved publish-page interaction and preview selection UX
:::

::: details v2.9.0
+ Added `CGSMid`
+ Added regular manga preview (mutually exclusive with `CGSMid`)
+ Added version update notifications
:::

::: details v2.8.6
+ Added [h-comic](https://h-comic.com) site support
+ Updated `rvTool` layout and added `Search by Image`
+ Added [from Clipboard](/en/feat/ags#_2-clipboard) input mode to Aggregate Search
+ Added creator avatar caching for `kemono` local favorites
:::

::: details v2.8.5
+ Updated built-in browser styling
+ Added manual domain input to the publish-page right-click menu launched from the built-in browser
:::

::: details v2.8.0
+ Reorganized save directories to distinguish post-processing modes  
+ Completed metadata records and stored local state in `save_dir/rV.db`  
+ Enhanced `rvTool` record display to distinguish 🔞 works  
:::

<details>
<summary>Older Records ⇩</summary>

::: details v2.2.5

+ ✨ Added chapter support for `jm` (available via `Read clipboard` only); deduplication also applies to chapters  
+ Renamed `eh_cookies` config key to `cookies`  
+ Moved time-consuming operations to background preprocessing threads and converted blocking I/O to async

:::
::: details v2.2.4

+ Added `statusTool` to the Tool Workspace

:::
::: details v2.2.3

+ Added `domainTool` to the Tool Workspace and moved `hitomiTool` into it  
+ Relocated configuration and record files  
+ Switched `hitomi` merging to async concurrency  
+ Removed `macOS-init.app` in favor of self-executing bash commands  
+ Switched macOS Python environment management to `uv`

:::
::: details v2.2.2

+ Added `rV` button and Tool Workspace  
+ Added safeguard checks when configuring the save directory  

:::
::: details v2.2.0 | ~ 2025-05-20

+ 🌐 Added support for `hitomi` (partial)
+ Updated Kemono script suite (powered by `Motrix-RPC` as the download engine)  
+ Improved page numbering: switched to zero-padded numeric filenames with optional [custom file naming suffix](/en/config/#other-yml-fields)  
+ Improved automatic i18n compilation  
+ Adopted `astral-sh/uv` for dependency management

:::
::: details v2.1.3 | ~ 2025-04-19

+ Added i18n support  
+ Added Contributing Guide and documentation improvements; launched GitHub Pages as the official site

:::
::: details v2.1.2 | ~ 2025-04-12

+ Updated mascot artwork  
+ Added site runtime status indicators to the site overview  

:::
::: details v2.1.0 | ~ 2025-03-29

+ Added top-right badges on cover cards in the preview window
+ Compiled separate `requirements.txt` files for `win`, `mac_x86_64`, and `mac_arm64`

:::
::: details v2.0.0 | ~ 2025-03-21

+ Moved `Usage Guide` and `Update` buttons to the bottom-left of the Settings dialog starting from `v2.0.0`; the portable package now ships only the main executable (plus an init `.app` on macOS)  
+ Streamlined the update flow to match standard desktop software UX  
+ ✨ Redesigned UI and interactions with `QFluentWidgets`  
  + Added `Show presets` to the right-click menu of both the search box and index input box  
  + Reworked the preview window right-click menu with pagination actions and app-wide shortcuts inside `CGS`  
  + Properly handled fractional system DPI scaling, delivering crisp UI without needing `Sync System Scaling` (see the code-removal note in `v1.6.3` below; a toggle may be added later based on feedback)

:::
::: details v1.8.2 | ~ 2025-03-08

+ ✨ Added a `Copy` unfinished tasks button in the preview window; pairing it with `Read clipboard` helps re-download stalled tasks or fill missing pages

:::
::: details v1.7.5 | ~ 2025-03-01

+ Extended index input: now accepts a single negative number (e.g., `-3` selects the last three items)

:::
::: details v1.7.2 | ~ 2025-02-24

+ ✨ Added `AddUuid` toggle to append the site URL's work ID to the end of the saved directory name  
+ ✨ Granular task tracking: added `Sub-task Progress` view in the preview window  
+ Handled hidden comics on CopyManga  
+ Fixed `jm` to bypass proxy throughout (please let the developer know if you have a use case requiring proxy for `jm`)

:::
::: details v1.6.3 | ~ 2025-02-13

+ ✨ Added `Dedup` toggle in the Settings dialog with both preview visual hints and automatic filtering
+ ✨ Added CLI tool (`crawl_only.py`)
+ Optimized for high-DPI displays (originally developed at 1080p); if scaling looks off, set desktop display scaling to 100% or remove the two lines containing `setAttribute(Qt.AA_` in [`CGS.py`](https://github.com/jasoneri/ComicGUISpider/blob/GUI/CGS.py)

:::
::: details v1.6.2 | ~ 2024-12-08

+ ✨ Added domain caching (for `jm` / `wnacg` publish-page access errors): refreshes working domains every 12 hours, stored in `__temp/xxx_domain.txt` (safe to delete or edit)
+ Fixed missing UI icon assets on some user environments (if UI icons are still missing compared to the GIFs/videos, please report an issue)

:::
::: details v1.6.1 | ~ 2024-11-23 
+ ✨ Added `Read clipboard` matching to generate download tasks

:::
::: details v1.6.0 | ~ 2024-09-30
+ 🌐 Added support for `Māngabz`
+ ✨ Added `macOS` support
+ 🌐 Added support for `exhentai`
  + [`exhentai`] Improved directory naming to prefer Chinese/Japanese subtitles
+ ✨ Added pagination support
  + Preserves selection state across pages
+ ✨ Added preview feature
> [!Info] Built-in lightweight browser — no need to open an external browser; see Video Guide 3 for usage details

:::
::: details v1.5 | Prehistoric ~ 2024-08-05
+ ✨ Release highlights
> [!Info] Released out-of-the-box portable build and GUI video usage guides

+ ✨ Script suite notes (`kemono`, `saucenao`)
  + Added `nekohouse`
+ 🌐 Added support for `jm` (18comic)
  + Supports direct comic ID input
+ 🌐 Added support for `CopyManga`
  + Configuring a proxy unlocks region-restricted chapters
  + Handled series with more than 300 chapters
+ 🌐 Added support for `wnacg`

:::
</details>
