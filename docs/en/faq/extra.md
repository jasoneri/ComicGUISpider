# 📒 Extra Notes

## 1. Domain Management

::: tip Simplified flow > Starting from `v2.10.0-beta`, domain management can be triggered actively
:::
Each site's `publish page` / `permanent link` can be found in `site-packages/utils/website/ins.py`.  
The (mainland China) domain cache file is `site-packages/__temp/xxx_domain.txt` (`xxx` = `wnacg` or `jm`),  
with a cache validity of one week.

::: info If a `publish page` / `permanent link` becomes invalid, users are encouraged to share newly working URLs with the developer so the app stays usable
:::

## 2. When Settings Take Effect

::: tip **Search Lifecycle** (a key CGS concept to remember): starts when you `select a site` and ends when you `reset search`
:::

| Takes Effect | Configuration Items |
| :---: | :---: |
| Immediately | Presets / Clipboard settings / Light & Dark mode (and other GUI settings) |
| Next search lifecycle | Most other settings |

::: tip Exceptions:
1. Switching UI language requires closing and restarting CGS to take effect
2. If a setting still does not take effect after resetting the search lifecycle, try closing and restarting CGS
:::

## 3. Config File Paths

Windows: `%USERPROFILE%\AppData\Local\CGS`  
macOS: `~/Library/Application Support/CGS`

::: tip If you cannot find it, run the following command to check

```shell
uv run python -c "from pathlib import Path;from PySide6.QtCore import QStandardPaths;print(Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppConfigLocation)).joinpath('CGS'))"
```

:::

## 4. Hotfix Updates

::: info Used for tiny, frequent fixes (uncommon — e.g., periods when CopyManga frequently rotated domains)
:::

Developers: handled via `git tag` in the format `hf26/02/10-2_9_0`  
Users: see [Alternative Update Methods](/en/changelog/history) (when the dev team pushes a `tag`, a notice linking there will be added to the latest `release`)
