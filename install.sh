#!/bin/zsh
# 安装 AIQuotaBar 并注册开机自启 (LaunchAgent)
#
#   ./install.sh                 # 装到 /Applications（推荐，与系统设置里的「登录项」一致）
#   ./install.sh ~/Applications   # 装到用户 Applications 目录（不需要管理员权限）
#
# 卸载：./uninstall.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"

DEST_BASE="${1:-/Applications}"
case "$DEST_BASE" in
  "$HOME") DEST_BASE="$HOME/Applications" ;;
esac
DEST="$DEST_BASE/AIQuotaBar.app"
SUPPORT="$HOME/Library/Application Support/AIQuotaBar"

if [ ! -d "$ROOT/build/AIQuotaBar.app" ]; then
  echo "error: 没有构建产物，先跑 ./build_app.sh" >&2
  exit 1
fi

mkdir -p "$DEST_BASE"
rm -rf "$DEST"
cp -R "$ROOT/build/AIQuotaBar.app" "$DEST"
chmod -R u+rw "$DEST"
codesign --force --sign - "$DEST" >/dev/null 2>&1 || true

# 同步 Cookie 刷新脚本（GUI App 无「完全磁盘访问」时需要用它手动刷新登录态）
mkdir -p "$SUPPORT"
chmod 700 "$SUPPORT"
cp "$ROOT/tools/refresh_minimax_cookie.py" "$SUPPORT/refresh_minimax_cookie.py"
chmod 600 "$SUPPORT/refresh_minimax_cookie.py"

# 注册 LaunchAgent，路径必须与实际安装位置一致
UID_NUM="$(id -u)"
PLIST="$HOME/Library/LaunchAgents/com.local.aiquotabar.plist"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.local.aiquotabar</string>
  <key>ProgramArguments</key>
  <array><string>$DEST/Contents/MacOS/AIQuotaBar</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
</dict></plist>
PL

launchctl bootout "gui/$UID_NUM" "$PLIST" >/dev/null 2>&1 || true
launchctl bootstrap "gui/$UID_NUM" "$PLIST" >/dev/null 2>&1 || true

# 重启应用使新版本生效
killall AIQuotaBar >/dev/null 2>&1 || true
sleep 1
open "$DEST" >/dev/null 2>&1 || true

echo "installed: $DEST (+ launch at login)"
echo "config:    $SUPPORT/config.json"
echo "uninstall: $ROOT/uninstall.sh"
