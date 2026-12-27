# CrossShare

跨平台局域网文件分享应用,支持 macOS / Windows / Linux,以及 iPhone / iPad。

- **桌面应用**:一键共享文件夹,自动发现附近设备,浏览、下载、发送文件(支持拖拽),显示传输进度,可取消。
- **iOS App**:在手机上开启共享,电脑输入手机显示的地址即可往手机发送文件、从手机下载文件。
- **浏览器访问**:手机等没装应用的设备,用浏览器打开共享地址即可下载和上传。
- **命令行**:同一个程序带子命令运行就是命令行工具,方便脚本使用。

## 使用

1. 打开 CrossShare,在「我的共享」中选择共享目录,点「开始共享」。
2. 另一台电脑打开 CrossShare,在「附近设备」里点开本机,就能浏览和下载。点「发送文件到此处」或直接把文件拖进窗口,即可发送。
3. 手机用浏览器打开「我的共享」里显示的地址。

第一次运行时,系统会询问是否允许访问本地网络或通过防火墙,请选择允许。需要放行 TCP 8765 (被占用时自动顺延) 和 UDP 47800 (自动发现)。

## 开发运行

源码都在本仓库里。虚拟环境和构建产物放在仓库外 (上一层目录),不会混进源码:

```
CrossShare/
├── .venv/          虚拟环境
├── build/  dist/   打包中间文件和产物
└── Repository/     本仓库
```

在仓库根目录执行:

```bash
python3 -m venv ../.venv
../.venv/bin/python -m pip install -r requirements.txt   # 以可编辑方式安装本项目及界面、打包依赖
../.venv/bin/python -m crossshare                        # 启动图形界面
../.venv/bin/python -m unittest discover -s tests        # 运行测试
```

Windows 用 `..\.venv\Scripts\python`。Linux 下界面使用 Qt 后端(requirements 已包含)。只用命令行的话不需要任何第三方库,`pip install .` 即可。

## 打包

**macOS 安装包 (DMG)**:

```bash
packaging/build_macos.sh
```

生成 `../dist/CrossShare-<版本>-macOS.dmg` (仓库外层,可用 `CROSSSHARE_OUT` 改到别处),同时支持 Apple 芯片和 Intel。打开 DMG 后把 CrossShare 拖到「应用程序」即可安装。

- 最低系统版本取决于构建用的 Python。本机用的 Xcode 自带 Python 3.9 需要 macOS 14;想支持更老的系统,用 python.org 的 universal2 Python 建虚拟环境再构建,并设置 `CROSSSHARE_MIN_MACOS=11.0`。
- 应用没有用 Apple 开发者证书签名。别的 Mac 第一次打开时会被拦下:右键点应用选「打开」,或在「系统设置 → 隐私与安全性」里点「仍要打开」。

**Windows / Linux**:在仓库外层目录运行 `pyinstaller --noconfirm Repository/packaging/CrossShare.spec`,产物为 `dist/CrossShare/` 目录。PyInstaller 不能交叉编译,需在对应系统上构建;`.github/workflows/build.yml` 会在推送 `v*` 标签时在 GitHub 上自动构建三个平台。

图标由 `tools/make_icon.py` 生成 (需在 macOS 上运行),生成的 `icon.icns / icon.ico / icon.png` 已放在 `resources/icons/` 下。

Windows 依赖系统自带的 WebView2 运行时(Windows 10/11 一般已预装)。

## iOS App

iPhone / iPad 上打开 CrossShare,点「开始共享」,屏幕上会显示地址 (如 `192.168.1.8:8765`)。在电脑端「附近设备」下方的「手动输入地址」中填入,即可浏览手机上的文件、发送文件到手机或从手机下载。收到的文件在 App 的「共享的文件」里,也在「文件」App 的「我的 iPhone › CrossShare」下;在 App 里可以从相册或「文件」添加文件让电脑下载。

- 手机端不做自动发现,需要手动输入地址;手机和电脑要在同一网络 (或电脑连接手机的个人热点)。
- iOS 会挂起后台 App,共享期间请让 CrossShare 保持在前台 (共享时屏幕会保持常亮)。
- 需要 iOS 16 或更高版本。

**安装到自己的手机 (免费 Apple ID)**:

1. 安装 [XcodeGen](https://github.com/yonaskolb/XcodeGen) (`brew install xcodegen`),在 `ios/` 目录运行 `xcodegen` 生成 `CrossShare.xcodeproj`。
2. 新建 `ios/Config/Local.xcconfig` (不会提交到仓库),写入你的 Team ID 和一个唯一的 Bundle ID:
   ```
   DEVELOPMENT_TEAM = ABCDE12345
   PRODUCT_BUNDLE_IDENTIFIER = com.你的名字.crossshare
   ```
   Team ID 在 Xcode「设置 › Accounts」登录 Apple ID 后可以看到 (个人团队名为「你的名字 (Personal Team)」)。
3. 用 Xcode 打开工程,数据线连接手机,选择手机为运行目标后点运行。第一次需要在手机「设置 › 通用 › VPN 与设备管理」中信任开发者,并在「设置 › 隐私与安全性」中打开「开发者模式」。
4. 免费账号签名的 App 7 天后会失效,届时用 Xcode 重新运行一次即可。

**协议兼容性测试**:iOS 端实现了与桌面端相同的 HTTP 接口,可以用桌面端的测试用例检查。在模拟器中运行 App 并开始共享后:

```bash
xcrun simctl launch booted com.crossshare.ios -CSAutoStart YES     # 也可以在界面上点「开始共享」
CROSSSHARE_TEST_URL=http://127.0.0.1:8765 \
CROSSSHARE_TEST_ROOT="$(xcrun simctl get_app_container booted com.crossshare.ios data)/Documents" \
../.venv/bin/python -m unittest discover -s tests
```

## 命令行

```bash
python3 -m crossshare serve ~/Public --upload --password 1234
python3 -m crossshare discover
python3 -m crossshare ls  <设备名|IP:端口> [目录]
python3 -m crossshare get <设备名|IP:端口> docs -o ~/Downloads
python3 -m crossshare send <设备名|IP:端口> a.zip photos/ --to incoming
```

打包后的 macOS 程序同样支持:`CrossShare.app/Contents/MacOS/CrossShare serve ...`。

## 代码结构

```
Repository/
├── src/crossshare/          源码
│   ├── __main__.py          入口:无参数启动界面,带子命令走命令行
│   ├── constants.py         版本号、端口、传输参数
│   ├── errors.py            异常类型
│   ├── utils.py             格式化、本机地址、路径安全检查
│   ├── progress.py          进度接口、命令行进度条、任务状态
│   ├── discovery.py         UDP 局域网自动发现 (应答 + 探测)
│   ├── server/              服务端
│   │   ├── handler.py       HTTP 请求处理:列表、下载、上传
│   │   ├── tracker.py       跟踪对方发起的传输,推送进度
│   │   ├── server.py        HTTP 服务器、端口顺延、后台清理
│   │   └── web/index.html   手机浏览器页面
│   ├── client/              客户端
│   │   └── peer.py          访问远程共享,并行下载 / 上传
│   ├── cli.py               命令行子命令
│   └── desktop/             桌面应用 (pywebview)
│       ├── app.py           后端:设置、共享开关、传输任务
│       └── ui/index.html    界面
├── ios/                     iOS App (SwiftUI): 共享服务 Server/、界面 Views/、工程定义 project.yml
├── tests/                   端到端测试 (本机起共享,下载 / 上传并校验)
├── resources/icons/         应用图标
├── tools/make_icon.py       图标生成脚本 (含 iOS 图标)
├── packaging/               打包:PyInstaller 配置、入口脚本、macOS DMG 脚本
├── .github/workflows/       GitHub Actions 三平台构建
├── pyproject.toml           项目定义:版本、依赖、命令行入口
└── requirements.txt         开发 / 打包环境
```

服务端、客户端、命令行只依赖 Python 标准库;只有 `desktop/` 需要 pywebview。

## 传输性能

- **多任务**:多个下载/发送任务可同时进行,超过「同时任务数」(默认 3) 的任务排队。
- **多线程**:每个任务用多条连接并行传输 (默认 4,可调 1–16)。大量小文件时各文件同时传;大于 64MB 的文件拆成多段,上传和下载都分段并行。
- **两端都有进度**:发送方和接收方的界面都会显示进度、速度和对方设备名,任务取消或中断时两边都能看到。浏览器访问的下载/上传也会显示在共享端。
- 连接复用 (HTTP keep-alive);下载目录时一次取回整个目录树。
- macOS / Linux 发送文件时使用 `sendfile`,由内核直接从磁盘发到网络。

在「传输设置」里调整同时任务数和并行连接数;命令行用 `-j`,例如 `crossshare get <设备> big.iso -j 8`。命令行共享端 (`serve`) 会在对方开始和结束传输时打印一行。

实际速度通常受限于网络本身:千兆有线约 110 MB/s,Wi-Fi 视信号一般 20–80 MB/s。

## 安全说明

- 所有路径都限制在共享目录内,符号链接指向目录外也会被拒绝。
- 上传遇到同名文件会自动改名,不会覆盖;没传完的文件不会出现在目录里。
- 传输使用明文 HTTP,只适合可信的内网。共享密码只保存在内存中,其他设置保存在用户配置目录 (macOS: `~/Library/Application Support/CrossShare`)。
