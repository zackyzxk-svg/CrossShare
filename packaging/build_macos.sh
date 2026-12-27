#!/bin/bash
# 构建 macOS 安装包: <输出目录>/dist/CrossShare-<版本>-macOS.dmg
# 用法: packaging/build_macos.sh          (在仓库内任意位置运行均可)
# 输出目录默认是仓库的上一层 (与仓库分开, 不会混进源码); 可用 CROSSSHARE_OUT 指定, 例如 CI 中设为 "."。
set -euo pipefail
cd "$(dirname "$0")/.."
PY=${PYTHON:-../.venv/bin/python}
OUT=$(cd "${CROSSSHARE_OUT:-..}" && pwd)
VERSION=$(sed -n 's/^VERSION = "\(.*\)"/\1/p' src/crossshare/constants.py)
DMG="$OUT/dist/CrossShare-${VERSION}-macOS.dmg"

echo "==> 构建 CrossShare ${VERSION}"
"$PY" -m PyInstaller --noconfirm --clean --distpath "$OUT/dist" --workpath "$OUT/build" packaging/CrossShare.spec

echo "==> 生成 ${DMG}"
STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT
cp -R "$OUT/dist/CrossShare.app" "$STAGE/"
ln -s /Applications "$STAGE/Applications"   # 打开 DMG 后把应用拖到这里即可安装
rm -f "$DMG"
hdiutil create -volname "CrossShare ${VERSION}" -srcfolder "$STAGE" \
    -fs HFS+ -format UDZO -imagekey zlib-level=9 -ov "$DMG" >/dev/null
echo "==> 完成: $DMG ($(du -h "$DMG" | cut -f1))"
