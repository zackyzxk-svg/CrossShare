import Foundation

/// 推送给界面的传输状态快照。
struct TransferSnapshot: Identifiable, Equatable {
    enum Kind: String {
        case serve      // 对方从本机下载
        case receive    // 对方上传到本机
    }

    enum Status: String {
        case running, done, error, cancelled, interrupted
    }

    let id: String
    let kind: Kind
    let label: String
    let peer: String
    let status: Status
    let error: String
    let current: String
    let bytes: Int64
    let total: Int64
    let files: Int
    let totalFiles: Int
    let speed: Double   // 字节/秒

    var fraction: Double {
        total > 0 ? min(Double(bytes) / Double(total), 1) : (status == .done ? 1 : 0)
    }
}

/// 记录对方发起的传输 (对方下载 / 对方上传), 用于在本机界面显示进度。与桌面端 tracker.py 逻辑相同:
/// 对方通过请求头 X-CS-Task 等告知任务信息; 浏览器没有这些头, 每个文件单独算一个任务。
final class TransferTracker {
    static let maxItems = 200
    static let idleTimeout: TimeInterval = 15     // 运行中的任务超过这么久没有数据, 标记为中断
    static let keepFinished: TimeInterval = 120   // 已结束的任务保留多久

    final class Item {
        let id: String
        let kind: TransferSnapshot.Kind
        let label: String
        let peer: String
        var total: Int64
        var totalFiles: Int
        var status: TransferSnapshot.Status = .running
        var error = ""
        var current = ""
        var bytes: Int64 = 0
        var files = 0
        var t0 = Date()
        var lastActive = Date()
        var tEnd: Date?
        var samples: [(Date, Int64)] = []
        var speed: Double = 0
        var lastPush = Date.distantPast

        init(id: String, kind: TransferSnapshot.Kind, label: String, peer: String, total: Int64, totalFiles: Int) {
            self.id = id
            self.kind = kind
            self.label = label
            self.peer = peer
            self.total = total
            self.totalFiles = totalFiles
            samples = [(t0, 0)]
        }

        @discardableResult
        func finish(_ s: TransferSnapshot.Status, error: String = "") -> Bool {
            guard status == .running else { return false }
            status = s
            self.error = error
            tEnd = Date()
            return true
        }

        func sample() {
            let now = Date()
            samples.append((now, bytes))
            while samples.count > 2, now.timeIntervalSince(samples[0].0) > 3 {
                samples.removeFirst()
            }
            let (t, b) = samples[0]
            speed = Double(bytes - b) / max(now.timeIntervalSince(t), 1e-6)
        }

        func snapshot() -> TransferSnapshot {
            let spd = status == .running
                ? speed
                : Double(bytes) / max((tEnd ?? Date()).timeIntervalSince(t0), 1e-6)
            return TransferSnapshot(id: id, kind: kind, label: label, peer: peer, status: status, error: error,
                                    current: current, bytes: bytes, total: total, files: files,
                                    totalFiles: totalFiles, speed: spd)
        }
    }

    private let lock = NSLock()
    private var items: [String: Item] = [:]
    private let onUpdate: (TransferSnapshot) -> Void

    init(onUpdate: @escaping (TransferSnapshot) -> Void) {
        self.onUpdate = onUpdate
    }

    func get(headers: [String: String], ip: String, kind: TransferSnapshot.Kind, name: String, length: Int64) -> Item {
        let tid = (headers["x-cs-task"] ?? "").lowercased()
        let key: String, label: String, peer: String, total: Int64, files: Int
        if isTaskID(tid) {
            key = "\(tid)-\(kind.rawValue)"
            let l = String((headers["x-cs-label"]?.removingPercentEncoding ?? "").prefix(200))
            label = l.isEmpty ? name : l
            peer = String((headers["x-cs-from"]?.removingPercentEncoding ?? "").prefix(64))
            total = TransferTracker.headerInt(headers["x-cs-total"], length)
            files = Int(TransferTracker.headerInt(headers["x-cs-files"], 1))
        } else {
            key = UUID().uuidString.lowercased()
            label = name
            peer = "浏览器"
            total = length
            files = 1
        }
        lock.lock()
        let isNew: Bool
        let item: Item
        if let existing = items[key] {
            item = existing
            isNew = false
            if item.status != .running {  // 已被判定结束 (例如超时) 后又有数据, 重新打开
                item.status = .running
                item.tEnd = nil
            }
        } else {
            prune(Date())
            item = Item(id: "r-" + key, kind: kind, label: label,
                        peer: peer.isEmpty ? ip : "\(peer) (\(ip))", total: total, totalFiles: files)
            items[key] = item
            isNew = true
        }
        item.current = name
        item.lastActive = Date()
        lock.unlock()
        push(item, force: isNew)
        return item
    }

    func add(_ item: Item, _ n: Int) {
        lock.lock()
        item.bytes += Int64(n)
        item.lastActive = Date()
        if item.total > 0, item.bytes >= item.total, item.status == .running {
            item.finish(.done)
        }
        let force = item.status != .running
        lock.unlock()
        push(item, force: force)
    }

    func fileDone(_ item: Item, _ name: String) {
        lock.lock()
        item.files += 1
        item.current = name
        lock.unlock()
        push(item)
    }

    /// 对方告知任务结束 (完成 / 取消 / 出错)。
    func end(taskID: String, status: String, error: String) {
        let s: TransferSnapshot.Status
        switch status {
        case "done": s = .done
        case "cancelled": s = .cancelled
        default: s = .error
        }
        lock.lock()
        let changed = items.filter { $0.key.hasPrefix(taskID + "-") }
            .map(\.value)
            .filter { $0.finish(s, error: String(error.prefix(200))) }
        lock.unlock()
        changed.forEach { push($0, force: true) }
    }

    func sweep() {
        let now = Date()
        lock.lock()
        var stale: [Item] = []
        for item in items.values where item.status == .running
            && now.timeIntervalSince(item.lastActive) > TransferTracker.idleTimeout {
            item.finish(.interrupted)
            stale.append(item)
        }
        prune(now)
        lock.unlock()
        stale.forEach { push($0, force: true) }
    }

    /// 调用方需持有 lock。
    private func prune(_ now: Date) {
        items = items.filter { _, t in
            t.status == .running || now.timeIntervalSince(t.tEnd ?? now) <= TransferTracker.keepFinished
        }
        while items.count >= TransferTracker.maxItems,
              let oldest = items.min(by: { $0.value.lastActive < $1.value.lastActive }) {
            items.removeValue(forKey: oldest.key)
        }
    }

    private func push(_ item: Item, force: Bool = false) {
        let now = Date()
        lock.lock()
        if !force && now.timeIntervalSince(item.lastPush) < 0.25 {
            lock.unlock()
            return
        }
        item.lastPush = now
        item.sample()
        let snap = item.snapshot()
        lock.unlock()
        onUpdate(snap)
    }

    static func headerInt(_ v: String?, _ fallback: Int64) -> Int64 {
        guard let v = v, let n = Int64(v) else { return fallback }
        return max(n, 0)
    }
}
