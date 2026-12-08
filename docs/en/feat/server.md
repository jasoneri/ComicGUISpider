# 🖥️ CGS Server / MCP

<div class="cgs-server-overview">

<div class="cgs-server-overview__media">
  <a href="{{URL_IMG}}/file/rv/1783171021752_app.webm" target="_blank">
    <img src="{{URL_IMG}}/file/rv/1783000491990_app_cover.png" alt="rV app demo">
  </a>
</div>

<div class="cgs-server-overview__notes">

:::: tip Currently used primarily as a system-tray service providing communication and download capabilities to rv-app; see the video on the left after 01:50
::: warning Launch the tray service from the Main Window → Settings dialog → `CGS Server` button
:::
::::

::: tip Key Notes
+ Download runtime mutual exclusion: when the Main Window is open, the `tray process` enters the `occupied` state;  
  when the Main Window exits, it is released to prevent concurrent conflicting submissions.
+ The tray management window includes basic log and status views so you can inspect runtime health directly.
:::

</div>

</div>

<style>
.cgs-server-overview {
  display: grid;
  grid-template-columns: minmax(180px, 240px) minmax(0, 1fr);
  gap: 16px;
  align-items: start;
  margin: 16px 0 24px;
}

.cgs-server-overview__media {
  display: flex;
  align-items: flex-start;
  justify-content: center;
}

.cgs-server-overview__media a {
  display: flex;
  align-items: flex-start;
  justify-content: center;
}

.cgs-server-overview__media img {
  width: 100%;
  max-width: 240px;
  height: auto;
  object-fit: cover;
  border-radius: 8px;
}

.cgs-server-overview__notes {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.cgs-server-overview__notes > .custom-block {
  margin: 0;
}

@media (max-width: 719px) {
  .cgs-server-overview {
    grid-template-columns: 1fr;
  }

  .cgs-server-overview__media img {
    width: min(100%, 260px);
    height: auto;
  }
}
</style>

## Tray Management Window

Three tabs: `Schedule` / `Server` / `MCP`

::: tip Schedule = Subscription Execution Surface
Checking and downloading for followed titles is **executed exclusively by the CGS Server tray scheduler**. The Tool Workspace [Subscriptions tab](/en/feat/#_4-subscription-management-panel-experimental) (window title "Subscription Management") only manages profiles, book lists, check windows, per-site proxy toggles, share links, and subscription feeds;  
it has **no "Run Now" action**. To trigger a manual pass, use the tray menu action "Run Schedule".
:::

| Tab | Contents |
|:---|:---|
| Schedule | Next check, automation status, run now, current stage, pending items, history, cache status, Debug payload |
| Server | connect URL / bind / surfaces; the error list only records Server-level errors — click a row to inspect details |
| MCP | endpoint / bridge / Auth, tools / resources, call log, details, Debug drawer |

## Subscriptions / Schedule

### Responsibility Split

| Location | What It Does | What It Does NOT Do |
|:---|:---|:---|
| Tool Workspace "Subscriptions" | Profile binding, book cards, card-level / profile-default check windows, whether a site uses `conf.proxies`, share links / follow | Does **not** submit check runs; does **not** download chapters |
| Tray / `Schedule` | Schedules checks according to check windows and follow-up polling; tray menu or panel "Run Now" triggers `run_once`; displays last / next run and pending items | Does not edit book lists or profile structure (configure those in the Main Window) |

The primary path for regular users is `Follow Updates`: check titles in the preview page to follow them, configure check days and times, and **keep the CGS Server tray running** so it checks for new chapters in the background and submits downloads automatically. `Subscription Feeds` is an advanced path: add a `follow bid` published by someone else to fetch its metadata feed on a polling interval and submit new items when auto-download is enabled.

### Manual Immediate Run (Tray Only)

1. Main Window Settings dialog → click `CGS Server` to start the tray (or use an already running tray process).  
2. Right-click the system tray icon → **Run Now**; or open the Tray Management Window → `Schedule` → **Run Now**.  
3. Run results write back to `Schedule`'s last run / pending / history views; the Subscription Management status bar shows the cached last / next run timestamps in read-only mode.

The `Schedule` panel displays:

| Section | Description |
|:---|:---|
| Plan | Current mode, status, next check, check time, publish bid, item count, blocking reason, and next step |
| Sources | Configured works, authors/tags, and follow bid list |
| Run | Current/latest run's `run id`, `trigger`, stage, scanned count, pending count, and submitted count |
| Pending Items | Queued download entries, source, chapter, stage, and shortcut to open source |
| History | Recent subscription run events and error summaries |
| Debug | Redacted raw Schedule payload for diagnostics only |

Common blocking reasons:

| Reason | Next Step |
|:---|:---|
| No enabled follow targets | Check titles in the preview page to follow them, or enable existing targets in the Main Window |
| No auto-check days selected | Select at least one check day in the follow settings |
| Share link not yet published | Local follow checks and downloads still run; publish the share link to generate a `publish bid` if you want to sync to feeds |
| Feed auto-download is disabled | Enable auto-download in Subscription Feed settings |
| No subscription feed `follow bid` | Add at least one `follow bid` |
| CGS Server runtime is not idle | Wait for the current task to finish, or close the foreground task occupying the runtime |

Privacy and compliance boundaries: metadata `.pkl` files are hosted on the Discord attachment CDN, and the Cloudflare Worker only stores the `{bid -> attachment_url}` index; subscription feed runs never poll Discord channel messages. Local follow checks and downloads do not require a token; publishing share links, syncing the metadata index, and fetching follow feeds require `discord_share_user_token` in your local configuration. The UI Debug view redacts tokens automatically.

## Endpoints

```text
GET  /health          # Only endpoint exempt from token auth
GET  /sites
POST /search
POST /submit-books
GET  /status
GET  /events
POST /foreground/enter
POST /foreground/leave
MCP  /mcp
```

```text
%LOCALAPPDATA%/CGS/runtime/cgs-server-*.json
```

## Status Reference

| Display | Cause |
|:---|:---|
| Foreground Occupied | The Main Window is currently open |
| Task Running | A download task is already in progress |
| Server Not Found | Server is not running or its discovery record is stale |
| Unauthorized | Missing or invalid token |
