# 💻 macOS Deployment

## 📑 Notes

::: tip The portable package (`CGS.app`) uses Gitee and Chinese PyPI mirrors. Users outside mainland China are recommended to install directly via [`uv tool`](/en/deploy/quick-start#_1-download-deploy).
:::

## ⛵️ Portable Package Usage

:::: warning Because Apple developer signing requires a paid certificate, macOS Gatekeeper restricts opening the distributed app for the first time
::: details How to open it properly ⇩
1. Right-click `CGS.app` and choose **Open**. When the security warning pops up, do **not** move it to Trash — click **Cancel**.
2. Right-click `CGS.app` and choose **Open** again. An **Open** button will now appear in the dialog; click it to launch.
3. After that, you can double-click the app normally without right-clicking.
:::
::::

| Step | Details |
|:---:|:---|
| 1. Initialization | On first launch of `CGS.app` after extraction (read the signing warning above first), it checks for `brew` and `uv`, installs any missing ones, and runs `uv tool install` for CGS. |
| 2. Regular Launch | On subsequent launches, it checks whether `cgs` exists in `uv tool dir --bin` and opens it directly if found. |

::: danger Switching PyPI Mirrors
If initialization fails with a network error mentioning `pypi`, try switching mirrors by running the command below.  
The trailing number in `...-s 1` corresponds to a Chinese PyPI mirror index — see the [mirror index mapping](/en/config/#pypi-source).
:::

::: tip Actual command executed by `CGS.app`
**Standalone command for initialization / environment update / CGS update:**
```bash
curl -fsSL https://gitee.com/json_eri/ComicGUISpider/raw/GUI/deploy/launcher/mac/init.bash | bash -s 1
```
_**Follow the terminal prompts.**_
:::

:::: warning _**Source Code Root Directory**_
Append `/comicguispider/Lib/site-packages` to the output of `uv tool dir` (inside `/com.../site-packages` or under `lib/python3.x/site-packages` depending on platform layout).

::: tip Whenever documentation refers to paths starting with `site-packages`
Across this macOS guide, the main README, release notes, issues, etc., `site-packages` refers to the source code root directory obtained from the command above.
:::
::::

## 🔰 Others

### Portable `CGS.app` shares the same `uv tool` environment as the terminal

All `uv tool` commands mentioned across the documentation work directly after deployment, for example:

```bash
# 1. Run from terminal
cgs
# Or
uvx --from comicguispider cgs
# 2. Update to a specific version (e.g., 2.5.0)
uv tool install ComicGUISpider==2.5.0 --force
# (For mainland China mirror, append: --index-url https://pypi.tuna.tsinghua.edu.cn/simple)
```

### Bug Reports / Submitting Issues

When encountering issues running CGS on macOS, please first troubleshoot with an AI assistant or check logs to distinguish whether the issue comes from macOS compatibility or from `CGS` itself, and include your macOS version and CPU architecture in the issue.

::: tip Check your architecture
```bash
uv run python -c "import platform; print(platform.machine())"
```
:::
