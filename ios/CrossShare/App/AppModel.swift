import Foundation
import Network
import SwiftUI
import UIKit

/// App 状态: 共享开关、设置、传输列表。
@MainActor
final class AppModel: ObservableObject {
    /// 共享目录 = App 的文稿目录, 在「文件」App 的「我的 iPhone › CrossShare」下可见。
    static let shareDir = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]

    @AppStorage("name") var name = UIDevice.current.name
    @AppStorage("allowUpload") var allowUpload = true
    @AppStorage("port") var port = Int(CS.defaultPort)
    /// 有多个网络连接时, 显示哪块网卡的地址; 空 = 默认 (Wi-Fi 优先)
    @AppStorage("interface") var preferredInterface = ""
    /// 共享密码只保存在内存里, 不写入磁盘。
    @Published var password = ""

    @Published private(set) var sharing = false
    @Published private(set) var starting = false
    @Published private(set) var activePort: UInt16 = 0
    @Published private(set) var addresses: [LANAddress] = []
    @Published private(set) var transfers: [TransferSnapshot] = []
    @Published var message: String?
    /// 收到文件后递增, 文件列表据此刷新。
    @Published private(set) var filesVersion = 0

    private var server: ShareServer?
    private var wantSharing = false
    private var pathMonitor: NWPathMonitor?
    private var backgroundTask: UIBackgroundTaskIdentifier = .invalid

    init() {
        let monitor = NWPathMonitor()
        monitor.pathUpdateHandler = { [weak self] _ in
            Task { @MainActor in self?.refreshAddresses() }
        }
        monitor.start(queue: .main)
        pathMonitor = monitor
        refreshAddresses()
        // 供自动化测试使用: 启动参数 -CSAutoStart YES [-CSPassword xxx]
        let args = UserDefaults.standard
        if args.bool(forKey: "CSAutoStart") {
            password = args.string(forKey: "CSPassword") ?? ""
            start()
        }
    }

    /// 当前显示的地址: 用户选过的网卡还在就用它, 否则用第一个 (Wi-Fi 优先)。
    var selectedAddress: LANAddress? {
        addresses.first { $0.interface == preferredInterface } ?? addresses.first
    }

    var displayAddress: String? {
        selectedAddress.map { "\($0.ip):\(activePort)" }
    }

    var hasRunningTransfers: Bool {
        transfers.contains { $0.status == .running }
    }

    // MARK: - 共享

    func start() {
        guard !sharing && !starting else { return }
        let trimmed = name.trimmingCharacters(in: .whitespaces)
        if trimmed.isEmpty {
            name = UIDevice.current.name
        }
        guard (1024...65535).contains(port) else {
            message = "端口需在 1024-65535 之间"
            return
        }
        let settings = ShareSettings(name: String(name.prefix(64)),
                                     password: password.isEmpty ? nil : password,
                                     allowUpload: allowUpload)
        let srv = ShareServer(root: AppModel.shareDir, settings: settings) { [weak self] event in
            Task { @MainActor in self?.handle(event) }
        }
        starting = true
        wantSharing = true
        srv.start(preferredPort: UInt16(port)) { [weak self] result in
            Task { @MainActor in
                guard let self = self else { return }
                self.starting = false
                switch result {
                case .success(let p):
                    self.server = srv
                    self.activePort = p
                    self.sharing = true
                    self.refreshAddresses()
                    UIApplication.shared.isIdleTimerDisabled = true  // 共享时保持屏幕常亮, 避免锁屏后中断
                case .failure(let e):
                    srv.stop()
                    self.wantSharing = false
                    self.message = "无法开始共享: \(e.localizedDescription)"
                }
            }
        }
    }

    func stop() {
        wantSharing = false
        teardown()
    }

    private func teardown() {
        server?.stop()
        server = nil
        sharing = false
        activePort = 0
        UIApplication.shared.isIdleTimerDisabled = false
        endBackgroundTask()
    }

    private func handle(_ event: ServerEvent) {
        switch event {
        case .transfer(let snap):
            if let i = transfers.firstIndex(where: { $0.id == snap.id }) {
                transfers[i] = snap
            } else {
                transfers.insert(snap, at: 0)
            }
            if !hasRunningTransfers {
                endBackgroundTask()
            }
        case .received:
            filesVersion += 1
        case .stopped:
            // 监听被系统中止 (通常发生在后台挂起期间), 回到前台时自动重新开始
            teardown()
            if UIApplication.shared.applicationState == .active && wantSharing {
                restart()
            }
        }
    }

    private func restart() {
        wantSharing = true
        start()
    }

    func clearFinishedTransfers() {
        transfers.removeAll { $0.status != .running }
    }

    func refreshAddresses() {
        addresses = NetworkInfo.lanAddresses()
    }

    // MARK: - 前后台切换

    func scenePhaseChanged(_ phase: ScenePhase) {
        switch phase {
        case .active:
            endBackgroundTask()
            refreshAddresses()
            if wantSharing && !sharing && !starting {
                restart()
            }
        case .background:
            // 进入后台后系统很快会挂起 App; 有传输进行时申请一段额外时间让它完成
            if sharing && hasRunningTransfers && backgroundTask == .invalid {
                backgroundTask = UIApplication.shared.beginBackgroundTask(withName: "CrossShare transfer") {
                    [weak self] in
                    Task { @MainActor in self?.endBackgroundTask() }
                }
            }
        default:
            break
        }
    }

    private func endBackgroundTask() {
        if backgroundTask != .invalid {
            UIApplication.shared.endBackgroundTask(backgroundTask)
            backgroundTask = .invalid
        }
    }
}
