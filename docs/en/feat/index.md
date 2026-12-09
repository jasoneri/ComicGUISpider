# 🎸 Core Features

::: tip Feature suggestions are welcome via issues, PRs, or the comment section below.
:::

## Applicability

::: info Features not listed below apply to all supported sites; site-exclusive tools such as `hitomiTool` are also omitted.
Regular (non-R18) manga sites do not support the matrix features below.
:::

|  | 📋 Read clipboard | 🔎 Aggregate Search | Search by Image |
|:---|:---:|:---:|:---:|
| [JM (18comic)](https://18comic.vip/) | ✔️ | ✔️ | ✔️ |
| [wnacg](https://www.wnacg.com/) | ✔️ | ✔️ | ✔️ |
| [ExHentai](https://exhentai.org/) | ✔️ | ✔️ | ✔️ |
| [hitomi](https://hitomi.la/) | 🚧 | 🚧 | 🚧 |
| [hcomic](https://h-comic.com) | ❌ | ✔️ | ✔️ |
| [nhentai](https://nhentai.net) | ❌ | ✔️ | ✔️ |

---

![mainBtnGroup]({{URL_IMG}}/file/cgs/1783624759721_mainBtnGroup.png)

## 1. Main Window

| Feature | Description |
|:-------------:|:---------|
| Search Box Presets | Press `Space` in the search box or right-click and select `Show presets` to open preset items (works the same for the index input box).<br>Select text in the main window and right-click to quickly add it to presets. |
| Search Box History | Right-click the search box and select `Open history` to view past queries (shared across all sites, up to 50 entries). |
| Pagination Buttons | Enabled once list results are loaded. |
| Read clipboard | As shown above; see [📋 Read clipboard > Usage](/en/feat/clip). |
| Reset Search | As shown above; enabled after selecting a site. |
| Domain Manager | Only shown for `jm` and `wnacg` when running without a proxy, used to switch domains. |

## 2. Preview / Built-in Browser

| Feature | Description |
|:-------------:|:---------|
| Top Bar Buttons | Top-left pins the window on top; the remaining buttons work like a standard browser.<br>You can **press and drag the empty area of the top bar** to move the built-in browser window. |
| Top-Right Copy Button | Copies unfinished task links; see [📋 Read clipboard > Copy Unfinished Task Links](/en/feat/clip#copy-unfinished-task-links). |
| Other Controls | Multi-select, pagination, and other actions work as shown in the GIFs. For detailed usage, see `🎥 Video Guide 3`. |

### 2.1 Regular Manga Preview

::: tip Click ★ in the top-right corner of a card to add it to local favorites
Favoriting any book automatically adds `Local Favorites` to presets and adds the title to the subscription list.  
Afterward, selecting the `Local Favorites` preset in the search box lists only your favorited book cards.
:::

## 3. Tool Workspace

Click the Tools button in the main window to open the workspace (defaults to `rvTool`).  
Some tabs appear conditionally: `aggrSearch` depends on the selected site, and `hitomiTool` depends on hitomi data.

![toolWorkspace]({{URL_IMG}}/file/cgs/1792438002237_toolWorkspace.png)

<table>
  <thead>
    <tr>
      <th style="text-align: center;">Tab</th>
      <th style="text-align: left;">Description</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td style="text-align: center; vertical-align: middle;">rvTool</td>
      <td style="text-align: left;">Persistent table listing the latest read chapter and latest downloaded chapter; supports deleting selected rows or sending a book title to the main window for search.<br>The top-right refresh button rescans local files and saves to <code>save_dir/rV.db</code> (shared with rV).<br><code>Latest Read</code> records only appear after reading with <a href="https://github.com/jasoneri/redViewer" target="_blank" rel="noopener noreferrer">rV</a>.</td>
    </tr>
    <tr>
      <td style="text-align: center;">aggrSearch</td>
      <td style="text-align: left;"><a href="/en/feat/ags">🔎 Jump to guide > Usage</a></td>
    </tr>
    <tr>
      <td style="text-align: center;">hitomiTool</td>
      <td style="text-align: left;"><a href="{{URL_IMG}}/file/1764957586207_hitomi-tools-usage.gif" target="_blank" rel="noopener noreferrer">📹 Usage demo</a>; table columns can be clicked to sort (e.g., descending by count).</td>
    </tr>
    <tr>
      <td style="text-align: center;">midTool</td>
      <td style="text-align: left;"><a href="/en/feat/mid">🀄️ Jump to guide > Usage</a></td>
    </tr>
    <tr>
      <td style="text-align: center;">Subscriptions</td>
      <td style="text-align: left;">For subscription management, see <a href="#_4-subscription-management-panel-experimental">§4</a>.</td>
    </tr>
    <tr>
      <td style="text-align: center;">webdav</td>
      <td style="text-align: left;">Select folders from the local library tree and upload them to WebDAV.</td>
    </tr>
    <tr>
      <td style="text-align: center; vertical-align: middle;" rowspan="3">addons<br><small>Grid Page</small></td>
      <td style="text-align: left;"><strong>rV</strong>: download / clear <code>anchor</code> / locate &amp; launch via <code>anchor</code>.<br>Newly added tiles follow this same pattern.</td>
    </tr>
    <tr><td style="text-align: left;"><strong>Search by Image</strong>: powered by SauceNAO; follow the in-app instructions in CGS (only shown on R18 sites).</td></tr>
    <tr><td style="text-align: left;"><strong>+ / 🗑</strong>: add a custom tile (executable / command line);<br>🗑 enters cleanup mode (the first three built-in tiles cannot be removed).</td></tr>
  </tbody>
</table>

## 4. Subscription Management Panel (Experimental)

Located in the `Subscriptions` tab of the Tool Workspace.

![subscribeWin]({{URL_IMG}}/file/cgs/1792436087646_subscribeWin.png)
