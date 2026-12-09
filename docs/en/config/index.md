# 🔨 Main Config

![conf](../../assets/img/config/conf_usage_en.png)

::: tip **Search Lifecycle** (a key CGS concept to remember): starts when you `select a site` and ends when you `reset search`.  
See [📒2. When Settings Take Effect](../faq/extra.md#_2-when-settings-take-effect) for when each setting applies.
:::
::: info The configuration file is `conf.yml`, generated after initial launch ([📒3. Config File Paths](/en/faq/extra#_3-config-file-paths)).
:::
::: warning Multi-line input boxes use `yaml` format (except for cookies); a ⚠️ `space` ⚠️ is required after every colon.
:::

## Config Reference / Corresponding `yml` Fields {#config-fields}

### Save Path / `sv_path` {#sv-path}

::: tip Unless you are familiar with the rules, always pick a new empty directory
Foolproof validation will reject invalid paths: ① a drive root; ② inside CGS's own directories; ③ a directory already using a different post-processing mode.
:::

Default: &emsp;`win: C:\Users\<UserName>\Downloads\Comic`&emsp;`macOS: ~/Downloads/Comic`

### Log Level / `log_level` {#log-level}

A `log` directory is created alongside the app once background tasks run, and the GUI provides troubleshooting guidance when errors occur.  
New: **Includes a button to open the log directory directly.**

### DoH (DNS over HTTPS) {#doh}

You can deploy your own endpoint using `cmliu/CF-Workers-DoH` as a reference.

### Proxy / `proxies` {#proxies}

Configure an HTTP/SOCKS proxy for sites that require bypassing regional blocks.

> [!Info] A search lifecycle ends when you `reset search`. Proxy changes only take effect after the current lifecycle ends (upon resetting search).

---

### Post-processing / `downloaded_handle` {#downloaded-handle}

::: info Metadata is stored in `<save_path>/rv.db` for upcoming features.
:::

Action executed after all images of a task have finished downloading:

1. `-`: Default, no post-processing
2. `.cbz`: Package into `.cbz` and write `ComicInfo.xml` metadata  
   (Tested seamlessly with Komga; other ComicRack-compatible servers such as Kavita should behave similarly)

::: info Post-processing Notes

1. To separate 🔞 storage paths when using frameworks other than rV (such as Komga), use separate save directories for downloading.
2. Mixing different post-processing formats in the same save directory will cause rV/CGS scanning anomalies.
3. Available metadata fields may vary by source — search APIs generally return fewer fields than book-detail APIs (e.g., `Read clipboard` or direct comic IDs).
:::

### Concurrency / `concurr_num` {#concurr-num}

Controls how many download tasks the GUI submits to Scrapy simultaneously.  
Lowering this value helps mitigate rate-limiting or IP bans triggered by parallel downloads.

### Clipboard DB / `clip_db` {#clip-db}

::: tip Prerequisite: read the [`📋 Read clipboard`](/en/feat/clip) documentation first.
:::

::: info DB location reference:
Ditto (Windows): Open Options → Database Path  
Maccy (macOS): [See related GitHub issue](https://github.com/p0deje/Maccy/issues/271)
:::

Click the button to browse and select your clipboard database file; once the `ClipEntries` control becomes editable, setup is complete and `Read clipboard` is ready to use.

### Clipboard Read Count / `clip_read_num` {#clip-read-num}

Number of entries to read from the clipboard manager database.

---

![confSwitchGroup.png]({{URL_IMG}}/file/cgs/1783625866120_confSwitchGroup.png)

### Deduplication / `isDeduplicate` {#deduplicate}

When enabled, already-downloaded works are visually marked in the preview window, and duplicate records are automatically filtered out when downloading.

### Add Identifier / `addUuid` {#add-uuid}

Appends a unique identifier to the end of saved folder names to prevent collisions between different works sharing the same title ([see detailed logic](../faq/other.md#_1-deduplication-and-identifier-explained)).

### Dark Mode {#dark-mode}

Theme state is managed by `qconfig` and is no longer written to `conf.yml`.  
Clicking the toggle immediately switches between light and dark mode and saves in real time.

---

### Presets / `completer` {#completer}

Custom search presets.  
Hovering over the input box displays a tooltip mapping site indices to websites (matching the site selector order).  
You can also right-click selected text to quickly add a preset.  
See `🎥Video Guide 3` for a walkthrough.

## Other Settings {#other-settings}

### Cookies / `cookies` {#cookies}

Currently supports selecting and editing cookies for `ehentai` and `jm`.

[🎬 How to get cookies]({{URL_IMG}}/file/1764957600555_ehentai_get_cookies_new.gif) (**The GIF is not updated frequently — use it to locate where to click, and follow the text steps below**)  
This works the same way for any supported site: while logged in, open F12 DevTools, navigate to the homepage, filter for `html` / `Document` requests, and copy the request as `cURL (POSIX/bash)`.  
You can paste the raw cURL command directly into the input box — CGS parses and converts it automatically.

::: warning Required when using ExHentai
After configuring cookies, you are solely responsible for any account restrictions resulting from heavy downloading.
:::

### Mapping / `custom_map` {#custom-map}

Search input mapping (briefly covered in `🎥Video Guide 3`).

Its main purpose is to give CGS `pagination` support on custom-mapped `site preset navigation pages`.  
Refer to `custom_map` in [assets/conf_sample.yml](https://github.com/jasoneri/ComicGUISpider/blob/GUI/assets/conf_sample.yml) as a template.  
For sites with `html` responses, copying the page URL is sufficient; for `json` sites, inspect F12 DevTools to capture the actual XHR URL.

| Site | Response Type | Key Pattern |
| --- | --- | --- |
| wnacg | html | `cate-(key).html` |
| jm | html | `promotes/(key)` |
| nhentai | json | `tag_id=(key)` |
| jestful | html | `genre=(key)` |

Sites not listed above have not been tested yet — feel free to experiment.

::: tip Notes

1. You do not need to worry about the domain name in the mapping as long as it is for the active site, the site is accessible without mapping, and the URL is valid. CGS automatically replaces it with a working domain (for example, `wnacg.com` is swapped to an accessible mirror when not using a proxy).
2. Custom mappings may fall outside existing pagination rules — if so, let the developer know so pagination support can be extended.

:::

### UI Language / `lang` {#lang}

Switching the UI language requires saving, closing, and restarting CGS to take effect.

### PyPI Mirror / `pypi_source` {#pypi-source}

Used for CGS updates and installing extra dependencies. Index mapping:

```yaml
0: pypi
1: Tsinghua mirror
2: Alibaba mirror
3: Huawei mirror
```

### Show CopyManga Tankobon / `kbShowDhb` {#kb-show-dhb}

When checked and active, the chapter selection view additionally displays Tankobon (collected volumes) and other categories.

### DiscordToken {#discord-token}

Located at `Settings > Pandora box > input box next to Discord`.  
Used for sharing features: click the bot button in the Discord `welcome` channel to obtain your token, which serves as the credential for uploading and downloading shared items.

## Other `yml` Fields {#other-yml-fields}

::: info These fields are not exposed in Settings (or may be added later); default values apply when omitted.
:::

### `img_sv_type`

Default: `jpg`  
File extension used when saving images.

### `bg_path`

Default: *(empty)*  
Recursively scans all `.png` images in the specified directory and randomly picks one as the dialog background.
