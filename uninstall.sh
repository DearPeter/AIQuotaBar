#!/bin/zsh
# 卸载 AIQuotaBar（保留配置与日志）
set -euo pipefail
UID_NUM="$(id -u)"
PLIST="$HOME/Library/LaunchAgents/com.local.aiquotabar.plist"

launchctl bootout "gui/$UID_NUM" "$PLIST" >/dev/null 2>&1 || true
killall AIQuotaBar >/dev/null 2>&1 || true
rm -f "$PLIST"
rm -rf /Applications/AIQuotaBar.app "$HOME/Applications/AIQuotaBar.app"
echo "uninstalled (配置与日志保留在 ~/Library/Application Support/AIQuotaBar/)"
