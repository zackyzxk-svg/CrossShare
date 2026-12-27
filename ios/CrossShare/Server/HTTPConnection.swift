import Foundation
import Network

/// 一条 HTTP/1.1 连接 (支持 keep-alive)。接口与桌面端 src/crossshare/server/handler.py 一一对应。
/// 所有回调都在本连接自己的串行队列上执行。
final class HTTPConnection {
    struct Request {
        let method: String
        let path: String
        let query: [String: String]
        let headers: [String: String]   // 键为小写
        let keepAlive: Bool

        var isHead: Bool { method == "HEAD" }
    }

    private enum BodyResult {
        case complete
        case disconnected
        case writeFailed(Error)
    }

    var onClose: (() -> Void)?

    private let conn: NWConnection
    private let server: ShareServer
    private let queue = DispatchQueue(label: "crossshare.connection")
    private let ip: String
    private var buffer = Data()
    private var closed = false
    private var lastActivity = Date()
    private var idleTimer: DispatchSourceTimer?

    private var root: ShareRoot { server.root }

    init(_ conn: NWConnection, server: ShareServer) {
        self.conn = conn
        self.server = server
        ip = HTTPConnection.address(of: conn.endpoint)
        queue.setSpecific(key: HTTPConnection.queueKey, value: ObjectIdentifier(self))
    }

    func start() {
        conn.stateUpdateHandler = { [weak self] state in
            switch state {
            case .failed, .cancelled:
                self?.close()
            default:
                break
            }
        }
        conn.start(queue: queue)
        let t = DispatchSource.makeTimerSource(queue: queue)
        t.schedule(deadline: .now() + 10, repeating: 10)
        t.setEventHandler { [weak self] in
            guard let self = self else { return }
            if Date().timeIntervalSince(self.lastActivity) > CS.idleTimeout {
                self.close()  // 空闲连接超时, 防止长期占用
            }
        }
        t.resume()
        idleTimer = t
        readRequest()
    }

    func close() {
        let run = { [self] in
            guard !closed else { return }
            closed = true
            idleTimer?.cancel()
            idleTimer = nil
            conn.cancel()
            onClose?()
            onClose = nil
        }
        if DispatchQueue.getSpecific(key: HTTPConnection.queueKey) == ObjectIdentifier(self) {
            run()
        } else {
            queue.async(execute: run)
        }
    }

    private static let queueKey = DispatchSpecificKey<ObjectIdentifier>()

    // MARK: - 读取请求

    private func readRequest() {
        guard !closed else { return }
        if let r = buffer.range(of: Data("\r\n\r\n".utf8)) {
            let head = buffer.subdata(in: buffer.startIndex..<r.lowerBound)
            buffer = Data(buffer[r.upperBound...])
            guard let req = parse(head) else {
                return respond(400, body: Data("Bad Request".utf8), keepAlive: false)
            }
            handle(req)
        } else if buffer.count > CS.maxHeaderBytes {
            close()
        } else {
            receive { [weak self] ok in
                if ok { self?.readRequest() } else { self?.close() }
            }
        }
    }

    /// 收一块数据追加到 buffer。ok=false 表示对方已断开。
    private func receive(_ next: @escaping (Bool) -> Void) {
        conn.receive(minimumIncompleteLength: 1, maximumLength: CS.chunk) { [weak self] data, _, isComplete, error in
            guard let self = self, !self.closed else { return }
            if let d = data, !d.isEmpty {
                self.buffer.append(d)
                self.lastActivity = Date()
                next(true)
            } else {
                next(!(isComplete || error != nil))
            }
        }
    }

    private func parse(_ head: Data) -> Request? {
        // 请求头按 Latin-1 解码, 与 Python http.server 一致; X-CS-* 等非 ASCII 值都经过百分号编码
        guard let text = String(data: head, encoding: .isoLatin1) else { return nil }
        let lines = text.components(separatedBy: "\r\n")
        let first = lines[0].split(separator: " ")
        guard first.count == 3 else { return nil }
        var headers: [String: String] = [:]
        for line in lines.dropFirst() {
            guard let colon = line.firstIndex(of: ":") else { continue }
            let key = line[..<colon].trimmingCharacters(in: .whitespaces).lowercased()
            headers[key] = line[line.index(after: colon)...].trimmingCharacters(in: .whitespaces)
        }
        let target = first[1]
        let rawPath = target.split(separator: "?", maxSplits: 1, omittingEmptySubsequences: false)
        let path = String(rawPath[0]).removingPercentEncoding ?? String(rawPath[0])
        let query = rawPath.count > 1 ? parseQuery(rawPath[1]) : [:]
        let conn = (headers["connection"] ?? "").lowercased()
        let keepAlive = first[2] == "HTTP/1.1" ? conn != "close" : conn == "keep-alive"
        return Request(method: String(first[0]), path: path, query: query, headers: headers, keepAlive: keepAlive)
    }

    // MARK: - 响应

    private func respond(_ code: Int, body: Data = Data(), type: String = "text/plain; charset=utf-8",
                         headers: [(String, String)] = [], keepAlive: Bool, isHead: Bool = false) {
        var out = header(code, type: type, length: Int64(body.count), headers: headers, keepAlive: keepAlive)
        if !isHead {
            out.append(body)
        }
        send(out) { [weak self] ok in
            guard let self = self else { return }
            if ok && keepAlive { self.readRequest() } else { self.close() }
        }
    }

    private func header(_ code: Int, type: String, length: Int64, headers: [(String, String)], keepAlive: Bool) -> Data {
        var h = "HTTP/1.1 \(code) \(HTTPConnection.reason(code))\r\n"
        h += "Server: CrossShare/\(CS.version)\r\n"
        h += "Content-Type: \(type)\r\n"
        h += "Content-Length: \(length)\r\n"
        for (k, v) in headers {
            h += "\(k): \(v)\r\n"
        }
        if !keepAlive {
            h += "Connection: close\r\n"  // 告诉客户端别复用这条连接
        }
        h += "\r\n"
        return Data(h.utf8)
    }

    private func send(_ data: Data, _ done: @escaping (Bool) -> Void) {
        conn.send(content: data, completion: .contentProcessed { [weak self] error in
            self?.lastActivity = Date()
            done(error == nil)
        })
    }

    private func json(_ obj: [String: Any], code: Int = 200, keepAlive: Bool) {
        let data = (try? JSONSerialization.data(withJSONObject: obj)) ?? Data("{}".utf8)
        respond(code, body: data, type: "application/json; charset=utf-8", keepAlive: keepAlive)
    }

    private func error(_ code: Int, _ msg: String, keepAlive: Bool) {
        json(["error": msg], code: code, keepAlive: keepAlive)
    }

    // MARK: - 路由

    private func handle(_ req: Request) {
        switch req.method {
        case "GET", "HEAD":
            if let n = Int(req.headers["content-length"] ?? "0"), n > 0 {
                // GET 带请求体不符合本协议, 不去读它, 直接关闭连接
                return error(400, "unexpected body", keepAlive: false)
            }
            guard authorized(req, keepAlive: req.keepAlive) else { return }
            handleGet(req)
        case "POST":
            // 请求体读完之前出错就关闭连接, 否则残留的请求体会被当成下一个请求
            guard authorized(req, keepAlive: false) else { return }
            handlePost(req)
        default:
            respond(501, body: Data("Unsupported method".utf8), keepAlive: false)
        }
    }

    private func authorized(_ req: Request, keepAlive: Bool) -> Bool {
        guard let pw = server.settings.password, !pw.isEmpty else { return true }
        if let h = req.headers["authorization"], h.hasPrefix("Basic "),
           let d = Data(base64Encoded: String(h.dropFirst(6))),
           let s = String(data: d, encoding: .utf8),
           let colon = s.firstIndex(of: ":"),
           constantTimeEqual(String(s[s.index(after: colon)...]), pw) {
            return true
        }
        respond(401, body: Data("Unauthorized".utf8),
                headers: [("WWW-Authenticate", "Basic realm=\"CrossShare\", charset=\"UTF-8\"")],
                keepAlive: keepAlive, isHead: req.isHead)
        return false
    }

    private func handleGet(_ req: Request) {
        let keep = req.keepAlive
        do {
            switch req.path {
            case "/":
                respond(200, body: server.indexPage, type: "text/html; charset=utf-8", keepAlive: keep, isHead: req.isHead)
            case "/api/info":
                json(server.info(), keepAlive: keep)
            case "/api/list":
                try list(req.query["path"] ?? "", keepAlive: keep)
            case "/api/stat":
                try stat(req.query["path"] ?? "", keepAlive: keep)
            case "/api/tree":
                try tree(req.query["path"] ?? "", keepAlive: keep)
            case let p where p.hasPrefix("/files/"):
                try sendFile(req, rel: String(p.dropFirst("/files/".count)))
            default:
                error(404, "not found", keepAlive: keep)
            }
        } catch PathError.forbidden {
            error(403, "forbidden", keepAlive: keep)
        } catch let e as NSError where e.domain == NSCocoaErrorDomain && e.code == NSFileReadNoPermissionError {
            error(403, "forbidden", keepAlive: keep)
        } catch {
            self.error(404, "not found", keepAlive: keep)
        }
    }

    private func handlePost(_ req: Request) {
        guard let s = req.headers["content-length"], let length = Int64(s), length >= 0 else {
            return error(411, "Content-Length required", keepAlive: false)
        }
        switch req.path {
        case "/api/task_end":
            taskEnd(req, length: length)
        case "/api/upload":
            upload(req, length: length)
        default:
            error(404, "not found", keepAlive: false)
        }
    }

    // MARK: - 列表 / 下载

    private struct FileInfo {
        let isDir: Bool
        let size: Int64
        let mtime: Int
    }

    /// stat(), 跟随符号链接 (与 Python os.stat 相同)。
    private static func fileInfo(_ path: String) -> FileInfo? {
        var st = Darwin.stat()
        guard posixStat(path, &st) == 0 else { return nil }
        let isDir = (st.st_mode & S_IFMT) == S_IFDIR
        return FileInfo(isDir: isDir, size: isDir ? 0 : Int64(st.st_size), mtime: Int(st.st_mtimespec.tv_sec))
    }

    private static func notFound() -> Error {
        NSError(domain: NSPOSIXErrorDomain, code: Int(ENOENT))
    }

    private func list(_ rel: String, keepAlive: Bool) throws {
        let dir = try root.resolve(rel)
        guard let info = HTTPConnection.fileInfo(dir.path), info.isDir else {
            return error(404, "not a directory", keepAlive: keepAlive)
        }
        var entries: [[String: Any]] = []
        for name in try FileManager.default.contentsOfDirectory(atPath: dir.path) where !name.hasPrefix(CS.partPrefix) {
            guard let fi = HTTPConnection.fileInfo((dir.path as NSString).appendingPathComponent(name)) else { continue }
            entries.append(["name": name, "is_dir": fi.isDir, "size": fi.size, "mtime": fi.mtime])
        }
        entries.sort { a, b in
            let da = a["is_dir"] as! Bool, db = b["is_dir"] as! Bool
            if da != db { return da }
            return (a["name"] as! String).lowercased() < (b["name"] as! String).lowercased()
        }
        json(["path": root.relative(dir), "entries": entries], keepAlive: keepAlive)
    }

    private func stat(_ rel: String, keepAlive: Bool) throws {
        let url = try root.resolve(rel)
        guard let fi = HTTPConnection.fileInfo(url.path) else { throw HTTPConnection.notFound() }
        json(["is_dir": fi.isDir, "size": fi.size, "mtime": fi.mtime], keepAlive: keepAlive)
    }

    /// 一次返回整个目录树, 客户端下载目录时不用逐级请求。
    private func tree(_ rel: String, keepAlive: Bool) throws {
        let base = try root.resolve(rel)
        guard let fi = HTTPConnection.fileInfo(base.path) else { throw HTTPConnection.notFound() }
        if !fi.isDir {
            return json(["is_dir": false, "size": fi.size], keepAlive: keepAlive)
        }
        var files: [[String: Any]] = [], dirs: [String] = []
        // enumerator 不进入符号链接指向的目录, 与 os.walk 默认行为一致
        if let walker = FileManager.default.enumerator(atPath: base.path) {
            while let sub = walker.nextObject() as? String {
                let type = walker.fileAttributes?[.type] as? FileAttributeType
                if type == .typeDirectory {
                    dirs.append(sub)
                    continue
                }
                if (sub as NSString).lastPathComponent.hasPrefix(CS.partPrefix) {
                    continue
                }
                let full = (base.path as NSString).appendingPathComponent(sub)
                // 跳过指向共享目录外的符号链接
                guard root.contains(ShareRoot.realPath(full)),
                      let info = HTTPConnection.fileInfo(full), !info.isDir else { continue }
                files.append(["path": sub, "size": info.size])
            }
        }
        json(["is_dir": true, "files": files, "dirs": dirs], keepAlive: keepAlive)
    }

    private func sendFile(_ req: Request, rel: String) throws {
        let url = try root.resolve(rel)
        guard let fi = HTTPConnection.fileInfo(url.path) else { throw HTTPConnection.notFound() }
        if fi.isDir {
            return error(404, "not a file", keepAlive: req.keepAlive)
        }
        let fh = try FileHandle(forReadingFrom: url)
        let size = fi.size
        var start: Int64 = 0, end = size - 1, partial = false
        switch ByteRange(header: req.headers["range"], size: size) {
        case .invalid:
            try? fh.close()
            return respond(416, headers: [("Content-Range", "bytes */\(size)")], keepAlive: req.keepAlive)
        case .range(let s, let e):
            (start, end, partial) = (s, e, true)
        case .none:
            break
        }
        let length = end - start + 1
        let name = url.lastPathComponent
        var headers = [("Accept-Ranges", "bytes"),
                       ("Content-Disposition", "attachment; filename*=UTF-8''" + percentEncode(name))]
        if partial {
            headers.append(("Content-Range", "bytes \(start)-\(end)/\(size)"))
        }
        let head = header(partial ? 206 : 200, type: mimeType(for: name), length: length,
                          headers: headers, keepAlive: req.keepAlive)
        if req.isHead {
            try? fh.close()
            return send(head) { [weak self] ok in
                if ok && req.keepAlive { self?.readRequest() } else { self?.close() }
            }
        }
        let item = server.tracker.get(headers: req.headers, ip: ip, kind: .serve, name: name, length: length)
        try fh.seek(toOffset: UInt64(start))
        send(head) { [weak self] ok in
            guard let self = self else {
                try? fh.close()
                return
            }
            guard ok else {
                try? fh.close()
                return self.close()
            }
            self.pump(fh, sent: 0, length: length) { complete in
                try? fh.close()
                if !complete {
                    return self.close()  // 读文件出错或文件被截短: 只能断开连接让客户端发现
                }
                if start + length == size {
                    self.server.tracker.fileDone(item, name)
                }
                if req.keepAlive { self.readRequest() } else { self.close() }
            } progress: { n in
                self.server.tracker.add(item, n)
            }
        }
    }

    /// 分块读取文件并发送, 上一块交给系统后再读下一块 (自然形成背压)。
    private func pump(_ fh: FileHandle, sent: Int64, length: Int64,
                      done: @escaping (Bool) -> Void, progress: @escaping (Int) -> Void) {
        if sent >= length {
            return done(true)
        }
        let want = Int(min(Int64(CS.chunk), length - sent))
        let data: Data
        do {
            data = try autoreleasepool { try fh.read(upToCount: want) ?? Data() }
        } catch {
            return done(false)
        }
        if data.isEmpty {
            return done(false)
        }
        send(data) { [weak self] ok in
            guard ok, let self = self, !self.closed else { return done(false) }
            progress(data.count)
            self.pump(fh, sent: sent + Int64(data.count), length: length, done: done, progress: progress)
        }
    }

    // MARK: - 上传

    /// 从请求体读取 length 字节, 交给 sink 写入。sink 抛错时停止读取。
    private func readBody(_ length: Int64, sink: @escaping (Data) throws -> Void, done: @escaping (BodyResult) -> Void) {
        var remaining = length
        func step() {
            while remaining > 0 && !buffer.isEmpty {
                let take = Int(min(Int64(buffer.count), remaining))
                let piece = buffer.prefix(take)
                buffer = Data(buffer.dropFirst(take))
                remaining -= Int64(take)
                do {
                    try sink(Data(piece))
                } catch {
                    return done(.writeFailed(error))
                }
            }
            if remaining == 0 {
                return done(.complete)
            }
            receive { ok in
                if ok { step() } else { done(.disconnected) }
            }
        }
        step()
    }

    private func taskEnd(_ req: Request, length: Int64) {
        if length > 4096 {
            return error(413, "too large", keepAlive: false)
        }
        readBody(length, sink: { _ in }) { [weak self] result in
            guard let self = self else { return }
            guard case .complete = result else { return self.close() }
            let tid = (req.query["id"] ?? "").lowercased()
            if isTaskID(tid) {
                self.server.tracker.end(taskID: tid, status: req.query["status"] ?? "", error: req.query["error"] ?? "")
            }
            self.json(["ok": true], keepAlive: req.keepAlive)
        }
    }

    private func upload(_ req: Request, length: Int64) {
        guard server.settings.allowUpload else {
            return error(403, "upload disabled (对方未允许上传)", keepAlive: false)
        }
        // name 可以带子路径 (上传目录时), 统一做越界检查
        let name = (req.query["name"] ?? "").replacingOccurrences(of: "\\", with: "/")
        let parts = name.split(separator: "/").map(String.init).filter { $0 != "." }
        if parts.isEmpty || parts.contains("..") {
            return error(400, "invalid name", keepAlive: false)
        }
        let target: URL
        do {
            target = try root.resolve(([req.query["path"] ?? ""] + parts).joined(separator: "/"))
        } catch {
            return self.error(403, "forbidden", keepAlive: false)
        }
        let parent = target.deletingLastPathComponent()
        do {
            try FileManager.default.createDirectory(at: parent, withIntermediateDirectories: true)
        } catch {
            return self.error(400, "cannot create directory: \(error.localizedDescription)", keepAlive: false)
        }
        if let uid = req.query["uid"], !uid.isEmpty {
            return uploadSegment(req, length: length, target: target, uid: uid.lowercased())
        }

        let item = server.tracker.get(headers: req.headers, ip: ip, kind: .receive, name: parts.last!, length: length)
        let tmp = parent.appendingPathComponent(CS.partPrefix + UUID().uuidString)
        let fh: FileHandle
        do {
            guard FileManager.default.createFile(atPath: tmp.path, contents: nil) else { throw HTTPConnection.notFound() }
            fh = try FileHandle(forWritingTo: tmp)
        } catch {
            return self.error(500, error.localizedDescription, keepAlive: false)
        }
        readBody(length, sink: { [weak self] data in
            try fh.write(contentsOf: data)
            self?.server.tracker.add(item, data.count)
        }) { [weak self] result in
            try? fh.close()
            guard let self = self else { return }
            switch result {
            case .disconnected:  // 对方中途断开, 无需响应
                try? FileManager.default.removeItem(at: tmp)
                self.close()
            case .writeFailed(let e):
                try? FileManager.default.removeItem(at: tmp)
                self.error(500, e.localizedDescription, keepAlive: false)
            case .complete:
                self.server.lock.lock()
                let final = uniquePath(target)
                let moved = Result { try FileManager.default.moveItem(at: tmp, to: final) }
                self.server.lock.unlock()
                if case .failure(let e) = moved {
                    try? FileManager.default.removeItem(at: tmp)
                    return self.error(500, e.localizedDescription, keepAlive: false)
                }
                self.finishedFile(item, final, size: length, keepAlive: req.keepAlive)
            }
        }
    }

    /// 分段上传: 同一文件的多个分段由多条连接同时写入, 全部到齐后改名。
    private func uploadSegment(_ req: Request, length: Int64, target: URL, uid: String) {
        let size = TransferTracker.headerInt(req.query["size"], -1)
        let offset = TransferTracker.headerInt(req.query["offset"], -1)
        guard isTaskID(uid), size >= 0, offset >= 0, offset + length <= size else {
            return error(400, "invalid segment", keepAlive: false)
        }
        let server = self.server
        server.lock.lock()
        var up = server.uploads[uid]
        if up == nil {
            if server.uploads.count >= CS.maxPendingUploads {
                server.lock.unlock()
                return error(503, "too many uploads", keepAlive: false)
            }
            let tmp = target.deletingLastPathComponent().appendingPathComponent(CS.partPrefix + UUID().uuidString)
            do {
                guard FileManager.default.createFile(atPath: tmp.path, contents: nil) else { throw HTTPConnection.notFound() }
                let fh = try FileHandle(forWritingTo: tmp)
                try fh.truncate(atOffset: UInt64(size))  // 预分配, 各分段按偏移写入
                try fh.close()
            } catch {
                server.lock.unlock()
                try? FileManager.default.removeItem(at: tmp)
                return self.error(500, error.localizedDescription, keepAlive: false)
            }
            up = PendingUpload(tmp: tmp, target: target, size: size)
            server.uploads[uid] = up
        }
        let upload = up!
        if upload.failed || upload.size != size || upload.parts[offset] != nil {
            server.lock.unlock()
            return error(409, "upload failed or segment duplicated", keepAlive: false)
        }
        upload.parts[offset] = length
        upload.writers += 1
        server.lock.unlock()

        let item = server.tracker.get(headers: req.headers, ip: ip, kind: .receive,
                                      name: upload.target.lastPathComponent, length: length)
        let fh = try? FileHandle(forUpdating: upload.tmp)
        try? fh?.seek(toOffset: UInt64(offset))
        readBody(length, sink: { data in
            guard let fh = fh else { throw HTTPConnection.notFound() }
            try fh.write(contentsOf: data)
            server.tracker.add(item, data.count)
        }) { [weak self] result in
            try? fh?.close()
            guard let self = self else { return }
            server.lock.lock()
            upload.writers -= 1
            upload.last = Date()
            if case .complete = result {} else {
                upload.failed = true
            }
            if upload.failed {
                if upload.writers == 0 {  // 最后一个退出的连接负责清理
                    try? FileManager.default.removeItem(at: upload.tmp)
                    server.uploads.removeValue(forKey: uid)
                }
                server.lock.unlock()
                if case .disconnected = result {
                    return self.close()
                }
                return self.error(500, "write failed", keepAlive: false)
            }
            upload.received += length
            var final: URL?
            var moveError: Error?
            if upload.received == upload.size {
                let dest = uniquePath(upload.target)
                do {
                    try FileManager.default.moveItem(at: upload.tmp, to: dest)
                    final = dest
                } catch {
                    moveError = error
                    try? FileManager.default.removeItem(at: upload.tmp)
                }
                server.uploads.removeValue(forKey: uid)
            }
            server.lock.unlock()
            if let e = moveError {
                return self.error(500, e.localizedDescription, keepAlive: false)
            }
            if let f = final {
                self.finishedFile(item, f, size: size, keepAlive: req.keepAlive)
            } else {
                self.json(["ok": true, "complete": false], keepAlive: req.keepAlive)
            }
        }
    }

    private func finishedFile(_ item: TransferTracker.Item, _ final: URL, size: Int64, keepAlive: Bool) {
        let rel = root.relative(final)
        server.tracker.fileDone(item, final.lastPathComponent)
        server.emit(.received(path: rel, size: size, from: item.peer))
        json(["ok": true, "complete": true, "path": rel, "size": size], keepAlive: keepAlive)
    }

    // MARK: - 工具

    private static func address(of endpoint: NWEndpoint) -> String {
        guard case .hostPort(let host, _) = endpoint else { return "?" }
        var s: String
        switch host {
        case .ipv4(let a): s = "\(a)"
        case .ipv6(let a): s = "\(a)"
        case .name(let n, _): s = n
        @unknown default: s = "\(host)"
        }
        if let pct = s.firstIndex(of: "%") {
            s = String(s[..<pct])
        }
        if s.hasPrefix("::ffff:") {
            s = String(s.dropFirst(7))
        }
        return s
    }

    private static func reason(_ code: Int) -> String {
        switch code {
        case 200: return "OK"
        case 206: return "Partial Content"
        case 400: return "Bad Request"
        case 401: return "Unauthorized"
        case 403: return "Forbidden"
        case 404: return "Not Found"
        case 409: return "Conflict"
        case 411: return "Length Required"
        case 413: return "Payload Too Large"
        case 416: return "Range Not Satisfiable"
        case 500: return "Internal Server Error"
        case 501: return "Not Implemented"
        case 503: return "Service Unavailable"
        default: return "Status"
        }
    }
}
