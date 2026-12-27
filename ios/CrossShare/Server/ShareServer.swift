import Foundation
import Network

/// 共享设置。密码只保存在内存里, 不写入磁盘。
struct ShareSettings {
    var name: String
    var password: String?
    var allowUpload: Bool
}

enum ServerEvent {
    case transfer(TransferSnapshot)
    case received(path: String, size: Int64, from: String)
    case stopped(Error)   // 运行中的监听意外中止 (例如 App 在后台被系统挂起后网络失效)
}

/// 分段上传中的文件: 多个连接按偏移写入同一个临时文件, 收齐后改名。
final class PendingUpload {
    let tmp: URL
    let target: URL
    let size: Int64
    var parts: [Int64: Int64] = [:]   // offset -> length
    var received: Int64 = 0
    var writers = 0
    var failed = false
    var last = Date()

    init(tmp: URL, target: URL, size: Int64) {
        self.tmp = tmp
        self.target = target
        self.size = size
    }
}

/// 局域网文件共享服务。HTTP 接口与桌面端 (src/crossshare/server) 完全一致, 桌面端客户端和浏览器都能直接访问。
final class ShareServer {
    let root: ShareRoot
    let settings: ShareSettings
    let id = UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
    let indexPage: Data
    private(set) var port: UInt16 = 0

    /// 保护 uploads, 以及最终改名 (避免并发时同名覆盖)。
    let lock = NSLock()
    var uploads: [String: PendingUpload] = [:]
    private(set) var tracker: TransferTracker!

    private let onEvent: (ServerEvent) -> Void
    private let queue = DispatchQueue(label: "crossshare.server")
    private var listener: NWListener?
    private var connections: [ObjectIdentifier: HTTPConnection] = [:]
    private var housekeeping: DispatchSourceTimer?

    init(root: URL, settings: ShareSettings, onEvent: @escaping (ServerEvent) -> Void) {
        self.root = ShareRoot(root)
        self.settings = settings
        self.onEvent = onEvent
        if let url = Bundle.main.url(forResource: "index", withExtension: "html"),
           let data = try? Data(contentsOf: url) {
            indexPage = data
        } else {
            indexPage = Data("<!doctype html><title>CrossShare</title>".utf8)
        }
        tracker = TransferTracker { [weak self] snap in self?.emit(.transfer(snap)) }
    }

    func info() -> [String: Any] {
        ["app": "crossshare", "version": CS.version, "id": id, "name": settings.name,
         "port": Int(port), "auth": !(settings.password ?? "").isEmpty, "upload": settings.allowUpload]
    }

    func emit(_ event: ServerEvent) {
        onEvent(event)
    }

    // MARK: - 启动 / 停止

    /// 从 preferredPort 开始监听, 被占用时依次尝试后面的端口。completion 在任意线程回调。
    func start(preferredPort: UInt16, completion: @escaping (Result<UInt16, Error>) -> Void) {
        queue.async {
            self.listen(on: preferredPort, attemptsLeft: CS.portAttempts, completion: completion)
        }
    }

    private func listen(on port: UInt16, attemptsLeft: Int, completion: @escaping (Result<UInt16, Error>) -> Void) {
        let params = NWParameters.tcp
        params.allowLocalEndpointReuse = true   // 与桌面端一致: 重启共享时不被 TIME_WAIT 挡住
        params.includePeerToPeer = false
        let listener: NWListener
        do {
            listener = try NWListener(using: params, on: NWEndpoint.Port(rawValue: port) ?? .any)
        } catch {
            return completion(.failure(error))
        }
        var reported = false
        listener.newConnectionHandler = { [weak self] conn in self?.accept(conn) }
        listener.stateUpdateHandler = { [weak self] state in
            guard let self = self else { return }
            switch state {
            case .ready:
                if !reported {
                    reported = true
                    self.port = listener.port?.rawValue ?? port
                    self.startHousekeeping()
                    completion(.success(self.port))
                }
            case .failed(let error):
                listener.cancel()
                if reported {
                    self.emit(.stopped(error))
                    return
                }
                reported = true
                if case .posix(.EADDRINUSE) = error, attemptsLeft > 1, port < UInt16.max {
                    self.listen(on: port + 1, attemptsLeft: attemptsLeft - 1, completion: completion)
                } else {
                    completion(.failure(error))
                }
            default:
                break
            }
        }
        self.listener = listener
        listener.start(queue: queue)
    }

    func stop() {
        queue.sync {
            listener?.cancel()
            listener = nil
            housekeeping?.cancel()
            housekeeping = nil
        }
        lock.lock()
        let conns = Array(connections.values)
        connections.removeAll()
        lock.unlock()
        conns.forEach { $0.close() }
        cleanupUploads(maxIdle: 0)
    }

    private func accept(_ nw: NWConnection) {
        let c = HTTPConnection(nw, server: self)
        let key = ObjectIdentifier(c)
        c.onClose = { [weak self] in
            guard let self = self else { return }
            self.lock.lock()
            self.connections.removeValue(forKey: key)
            self.lock.unlock()
        }
        lock.lock()
        connections[key] = c
        lock.unlock()
        c.start()
    }

    // MARK: - 后台清理

    private func startHousekeeping() {
        let t = DispatchSource.makeTimerSource(queue: queue)
        t.schedule(deadline: .now() + 2, repeating: 2)
        t.setEventHandler { [weak self] in
            self?.tracker.sweep()
            self?.cleanupUploads(maxIdle: 120)
        }
        t.resume()
        housekeeping = t
    }

    /// 删除没人在写、且长时间没有动静的分段上传临时文件。maxIdle=0 时全部清理。
    func cleanupUploads(maxIdle: TimeInterval) {
        let now = Date()
        lock.lock()
        for (uid, up) in uploads where up.writers == 0 && (up.failed || now.timeIntervalSince(up.last) >= maxIdle) {
            try? FileManager.default.removeItem(at: up.tmp)
            uploads.removeValue(forKey: uid)
        }
        lock.unlock()
    }
}
