#!/bin/bash

install_macos_app() {
    if [ "${CGS_SKIP_APP_INSTALL:-0}" = "1" ]; then
        return 0
    fi

    local TARGET_APPS_DIR=""
    if [ -n "${CGS_APPS_DIR:-}" ]; then
        TARGET_APPS_DIR="$CGS_APPS_DIR"
        mkdir -p "$TARGET_APPS_DIR"
    elif [ -d "/Applications" ] && [ -w "/Applications" ]; then
        TARGET_APPS_DIR="/Applications"
    else
        TARGET_APPS_DIR="$HOME/Applications"
        mkdir -p "$TARGET_APPS_DIR"
    fi

    if [ "${CGS_FORCE_APP_INSTALL:-0}" != "1" ] && [ -d "$TARGET_APPS_DIR/CGS.app" ] && [ -z "${CGS_DMG_SOURCE:-}" ]; then
        xattr -cr "$TARGET_APPS_DIR/CGS.app" 2>/dev/null || true
        echo "[CGS] CGS.app already present at $TARGET_APPS_DIR/CGS.app"
        return 0
    fi

    local TMP_WORK=""
    local MNT_DIR=""
    local DMG_FILE=""
    local RC=0

    _cgs_dmg_cleanup() {
        if [ -n "${MNT_DIR:-}" ] && [ -d "$MNT_DIR" ]; then
            hdiutil detach "$MNT_DIR" -quiet 2>/dev/null || hdiutil detach "$MNT_DIR" -force -quiet 2>/dev/null || true
        fi
        if [ -n "${MNT_DIR:-}" ]; then
            rm -rf "$MNT_DIR"
        fi
        if [ -n "${TMP_WORK:-}" ]; then
            rm -rf "$TMP_WORK"
        fi
    }

    TMP_WORK="$(mktemp -d "${TMPDIR:-/tmp}/cgs-dmg-work.XXXXXX")" || return 1
    MNT_DIR="$(mktemp -d "${TMPDIR:-/tmp}/cgs-dmg-mnt.XXXXXX")" || {
        rm -rf "$TMP_WORK"
        return 1
    }
    trap '_cgs_dmg_cleanup' EXIT INT TERM

    if [ -n "${CGS_DMG_SOURCE:-}" ]; then
        if [ -f "$CGS_DMG_SOURCE" ]; then
            DMG_FILE="$CGS_DMG_SOURCE"
        else
            case "$CGS_DMG_SOURCE" in
                http://*|https://*)
                    if curl -fsSL --connect-timeout 15 --retry 2 -o "$TMP_WORK/ComicGUISpider-macOS.dmg" "$CGS_DMG_SOURCE"; then
                        DMG_FILE="$TMP_WORK/ComicGUISpider-macOS.dmg"
                    else
                        echo "[CGS] Failed to download DMG from $CGS_DMG_SOURCE" >&2
                        RC=1
                    fi
                    ;;
                *)
                    echo "[CGS] Invalid CGS_DMG_SOURCE: $CGS_DMG_SOURCE" >&2
                    RC=1
                    ;;
            esac
        fi
    elif [ -f "$HOME/Downloads/ComicGUISpider-macOS.dmg" ] && hdiutil imageinfo "$HOME/Downloads/ComicGUISpider-macOS.dmg" >/dev/null 2>&1; then
        DMG_FILE="$HOME/Downloads/ComicGUISpider-macOS.dmg"
    else
        local REL_LATEST_URL="https://github.com/jasoneri/ComicGUISpider/releases/latest/download/ComicGUISpider-macOS.dmg"
        local REL_PRESET_URL="https://github.com/jasoneri/ComicGUISpider/releases/download/preset/ComicGUISpider-macOS.dmg"
        local DOWNLOAD_OK=0
        local CAND_URL=""
        for CAND_URL in "$REL_LATEST_URL" "$REL_PRESET_URL"; do
            if [ -n "${CGS_GH_PROXY:-}" ]; then
                rm -f "$TMP_WORK/ComicGUISpider-macOS.dmg"
                if curl -fsSL --connect-timeout 15 --retry 2 -o "$TMP_WORK/ComicGUISpider-macOS.dmg" "${CGS_GH_PROXY%/}/$CAND_URL" 2>/dev/null; then
                    DOWNLOAD_OK=1
                    break
                fi
            fi
            rm -f "$TMP_WORK/ComicGUISpider-macOS.dmg"
            if curl -fsSL --connect-timeout 15 --retry 2 -o "$TMP_WORK/ComicGUISpider-macOS.dmg" "$CAND_URL" 2>/dev/null; then
                DOWNLOAD_OK=1
                break
            fi
        done
        if [ "$DOWNLOAD_OK" -eq 1 ]; then
            DMG_FILE="$TMP_WORK/ComicGUISpider-macOS.dmg"
        else
            echo "[CGS] Failed to download ComicGUISpider-macOS.dmg" >&2
            RC=1
        fi
    fi

    if [ "$RC" -eq 0 ]; then
        if hdiutil attach -nobrowse -readonly -noverify -mountpoint "$MNT_DIR" "$DMG_FILE" >/dev/null; then
            if [ -d "$MNT_DIR/CGS.app" ] && [ -f "$MNT_DIR/CGS.app/Contents/Info.plist" ]; then
                if [ -e "$TARGET_APPS_DIR/CGS.app" ]; then
                    rm -rf "$TARGET_APPS_DIR/CGS.app"
                fi
                if ditto "$MNT_DIR/CGS.app" "$TARGET_APPS_DIR/CGS.app"; then
                    xattr -cr "$TARGET_APPS_DIR/CGS.app" 2>/dev/null || true
                    echo "[CGS] Installed CGS.app -> $TARGET_APPS_DIR/CGS.app"
                else
                    echo "[CGS] Failed to copy CGS.app to $TARGET_APPS_DIR/CGS.app" >&2
                    RC=1
                fi
            else
                echo "[CGS] CGS.app bundle not found inside DMG: $DMG_FILE" >&2
                RC=1
            fi
        else
            echo "[CGS] Failed to mount DMG: $DMG_FILE" >&2
            RC=1
        fi
    fi

    _cgs_dmg_cleanup
    trap - EXIT INT TERM
    return "$RC"
}

main() {
    local INSTALL_APP_ONLY=0
    local SOURCE_OPTION=""
    local arg=""
    for arg in "$@"; do
        case "$arg" in
            --install-app-only)
                INSTALL_APP_ONLY=1
                ;;
            *)
                if [ -z "$SOURCE_OPTION" ]; then
                    SOURCE_OPTION="$arg"
                fi
                ;;
        esac
    done

    if [ "$INSTALL_APP_ONLY" = "1" ]; then
        install_macos_app
        return $?
    fi

    # 将终端窗口置于最前
    if [ "${CI:-}" != "true" ] && [ "${CGS_NO_ACTIVATE_TERMINAL:-0}" != "1" ]; then
        osascript -e 'tell application "Terminal" to activate' -e 'tell application "System Events" to tell process "Terminal" to set frontmost to true' 2>/dev/null || true
    fi

    # 检测是否为 Apple Silicon
    local BREW_PATH=""
    local BREW_BIN=""
    if [ "$(uname -m)" = "arm64" ]; then
        BREW_PATH="/opt/homebrew/bin/brew"
        BREW_BIN="/opt/homebrew/bin"
    else
        BREW_PATH="/usr/local/bin/brew"
        BREW_BIN="/usr/local/bin"
    fi
    export PATH="$BREW_BIN:$PATH"

    # 如果没有安装 Homebrew，则安装它
    if [ ! -x "$BREW_PATH" ]; then
        echo "[CGS]installing Homebrew..."
        if [ -r /dev/tty ]; then
            /bin/zsh -c "$(curl -fsSL https://gitee.com/cunkai/HomebrewCN/raw/master/Homebrew.sh)" < /dev/tty
        else
            /bin/zsh -c "$(curl -fsSL https://gitee.com/cunkai/HomebrewCN/raw/master/Homebrew.sh)"
        fi
        if [ ! -x "$BREW_PATH" ]; then
            echo "[CGS] Error: Homebrew installation failed ($BREW_PATH not found)." >&2
            return 1
        fi
    fi

    # 安装 uv（如果尚未安装）
    if ! command -v uv >/dev/null 2>&1; then
        echo "[CGS]installing uv..."
        if ! "$BREW_PATH" install uv; then
            echo "[CGS] Error: failed to install uv via Homebrew ($BREW_PATH)." >&2
            return 1
        fi
        hash -r
        if ! command -v uv >/dev/null 2>&1; then
            echo "[CGS] Error: uv not found in PATH after Homebrew installation." >&2
            return 1
        fi
    fi
    uv tool update-shell
    export PATH="$(uv tool dir --bin):$PATH"

    local DEFAULT_SOURCE="1"
    SOURCE_OPTION=${SOURCE_OPTION:-$DEFAULT_SOURCE}
    local INDEX_URL=""
    case $SOURCE_OPTION in
        1 | "")
            INDEX_URL="https://pypi.tuna.tsinghua.edu.cn/simple/"
            ;;
        2)
            INDEX_URL="https://mirrors.aliyun.com/pypi/simple/"
            ;;
        3)
            INDEX_URL="https://repo.huaweicloud.com/repository/pypi/simple/"
            ;;
        *)
            echo "将使用pypi官方源。"
            INDEX_URL="https://pypi.org/simple"
            ;;
    esac
    echo "$INDEX_URL"

    if ! command -v cgs >/dev/null 2>&1; then
        echo "[CGS]installing cgs..."
        if ! uv tool install ComicGUISpider --force --index-url "$INDEX_URL"; then
            echo "[CGS] Error: failed to install ComicGUISpider from $INDEX_URL." >&2
            echo "[CGS] Hint: retry with a different PyPI mirror index (1=Tsinghua, 2=Aliyun, 3=Huawei, 0=official PyPI)." >&2
            return 1
        fi
        hash -r
        if ! command -v cgs >/dev/null 2>&1; then
            echo "[CGS] Error: cgs command not found after uv tool install." >&2
            return 1
        fi
    else
        echo "→ cgs installed, now runing"
    fi

    install_macos_app || echo "[CGS] Warning: automatic CGS.app installation skipped; CLI remains ready." >&2

    cgs
}

main "$@"
