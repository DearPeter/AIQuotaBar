#!/bin/zsh
# 构建 AIQuotaBar.app 到 build/ 目录
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
APP="$ROOT/build/AIQuotaBar.app"

if ! command -v clang >/dev/null 2>&1; then
  echo "error: 需要 clang（xcode-select --install）" >&2
  exit 1
fi

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$ROOT/app.py" "$APP/Contents/Resources/app.py"

# 真正的 Mach-O 启动器：保证 NSBundle.mainBundle() = 本应用，AppKit 才能正常初始化
PF="/Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/3.9"
clang -O2 -I"$PF/Headers" -F /Library/Developer/CommandLineTools/Library/Frameworks -framework Python3 \
  -Wl,-rpath,/Library/Developer/CommandLineTools/Library/Frameworks \
  -o "$APP/Contents/MacOS/AIQuotaBar" "$ROOT/launcher.c"

cp "$ROOT/Info.plist.j2" "$APP/Contents/Info.plist"

if command -v codesign >/dev/null 2>&1; then
  codesign --force --sign - "$APP" >/dev/null 2>&1 || true
fi
echo "built: $APP"
