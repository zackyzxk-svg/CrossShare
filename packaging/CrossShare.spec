# PyInstaller 配置: 在仓库根目录运行 pyinstaller packaging/CrossShare.spec
# 产物默认在当前目录的 dist/; packaging/build_macos.sh 会把产物放到仓库外层。
# 需在目标系统上分别构建 (PyInstaller 不支持交叉编译)。
import os
import re
import sys

HERE = os.path.abspath(SPECPATH)      # packaging/
ROOT = os.path.dirname(HERE)          # 仓库根目录
SRC = os.path.join(ROOT, "src")
with open(os.path.join(SRC, "crossshare", "constants.py"), encoding="utf-8") as f:
    VERSION = re.search(r'^VERSION = "([^"]+)"', f.read(), re.M).group(1)

if sys.platform == "darwin":
    icon = os.path.join(ROOT, "resources", "icons", "icon.icns")
elif os.name == "nt":
    icon = os.path.join(ROOT, "resources", "icons", "icon.ico")
else:
    icon = None

a = Analysis(
    [os.path.join(HERE, "run.py")],
    pathex=[SRC],
    # 界面文件不是 Python 模块, 需要单独打包
    datas=[
        (os.path.join(SRC, "crossshare", "desktop", "ui"), "crossshare/desktop/ui"),
        (os.path.join(SRC, "crossshare", "server", "web"), "crossshare/server/web"),
    ],
    hiddenimports=[],
    excludes=["tkinter"],
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="CrossShare",
    console=False,  # 图形界面程序, 不弹出控制台窗口
    icon=icon,
    # macOS: 同时包含 Apple 芯片和 Intel 代码。需要 Python 和所有扩展模块本身是 universal2;
    # 用环境变量 CROSSSHARE_ARCH=arm64 / x86_64 可只构建单一架构。
    target_arch=os.environ.get("CROSSSHARE_ARCH", "universal2") if sys.platform == "darwin" else None,
)
coll = COLLECT(exe, a.binaries, a.datas, name="CrossShare")

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="CrossShare.app",
        icon=icon,
        bundle_identifier="com.crossshare.app",
        version=VERSION,
        info_plist={
            "CFBundleDisplayName": "CrossShare",
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
            # 最低系统版本取决于构建所用的 Python: Xcode 自带的 Python 3.9 需要 macOS 14;
            # 用 python.org 的 universal2 安装包构建可支持到 macOS 10.13 / 11。
            "LSMinimumSystemVersion": os.environ.get("CROSSSHARE_MIN_MACOS", "14.0"),
            "NSHighResolutionCapable": True,
            "NSHumanReadableCopyright": "CrossShare",
            "NSLocalNetworkUsageDescription": "CrossShare 需要访问本地网络以发现附近设备并传输文件。",
        },
    )
