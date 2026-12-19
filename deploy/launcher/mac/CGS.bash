#!/bin/bash
set -euo pipefail

export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
if command -v uv >/dev/null 2>&1; then
    UV_BIN_DIR="$(uv tool dir --bin 2>/dev/null || true)"
    if [ -n "$UV_BIN_DIR" ]; then
        export PATH="$UV_BIN_DIR:$PATH"
    fi
fi

if command -v cgs >/dev/null 2>&1; then
    exec cgs "$@"
fi

CHOICE="$(osascript -e 'button returned of (display dialog "检测到首次运行：尚未安装 ComicGUISpider 运行环境（uv + cgs）。\n\n是否立即打开终端自动完成初始化？" buttons {"取消", "立即初始化"} default button "立即初始化" with title "ComicGUISpider")' 2>/dev/null || echo "取消")"
if [ "$CHOICE" = "立即初始化" ]; then
    osascript -e 'tell application "Terminal"
        activate
        do script "CGS_SKIP_APP_INSTALL=1 bash -c '\''(curl -fsSL --connect-timeout 10 https://gitee.com/json_eri/ComicGUISpider/raw/GUI/deploy/launcher/mac/init.bash || curl -fsSL https://raw.githubusercontent.com/jasoneri/ComicGUISpider/GUI/deploy/launcher/mac/init.bash) | bash -s 1'\''"
    end tell'
fi
exit 0
