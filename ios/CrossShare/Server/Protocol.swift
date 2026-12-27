import Foundation
import UniformTypeIdentifiers

/// 与桌面端 src/crossshare/constants.py 保持一致的协议常量。
enum CS {
    static let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "0"
    static let defaultPort: UInt16 = 8765
    static let portAttempts = 20                  // 端口被占用时依次尝试后面的端口
    static let chunk = 1024 * 1024                // 单次读写块大小
    static let partPrefix = ".crossshare-part-"   // 上传中的临时文件, 列表中隐藏
    static let maxPendingUploads = 64
    static let maxHeaderBytes = 64 * 1024
    static let idleTimeout: TimeInterval = 120    // 空闲连接超时
}

enum PathError: Error {
    case forbidden
}

/// 共享根目录内的路径解析。所有对外暴露的路径都必须经过这里, 防止越界访问 (含符号链接越界)。
struct ShareRoot {
    let url: URL
    let path: String

    init(_ url: URL) {
        let real = ShareRoot.realPath(url.path)
        self.url = URL(fileURLWithPath: real, isDirectory: true)
        self.path = real
    }

    /// 把相对路径解析到根目录内。目标可以不存在 (上传时), 已存在的部分会解析符号链接。
    func resolve(_ rel: String) throws -> URL {
        let parts = rel.replacingOccurrences(of: "\\", with: "/")
            .split(separator: "/", omittingEmptySubsequences: true)
            .map(String.init)
            .filter { $0 != "." }
        if parts.contains("..") {
            throw PathError.forbidden
        }
        let joined = parts.reduce(path) { ($0 as NSString).appendingPathComponent($1) }
        let real = ShareRoot.realPath(joined)
        guard contains(real) else { throw PathError.forbidden }
        return URL(fileURLWithPath: real)
    }

    func contains(_ realPath: String) -> Bool {
        realPath == path || realPath.hasPrefix(path.hasSuffix("/") ? path : path + "/")
    }

    /// 相对根目录的路径, 用 / 分隔, 根目录本身为 ""。
    func relative(_ url: URL) -> String {
        let p = url.path
        guard p.count > path.count, p.hasPrefix(path) else { return "" }
        return String(p.dropFirst(path.count)).trimmingCharacters(in: CharacterSet(charactersIn: "/"))
    }

    /// 类似 os.path.realpath: 解析已存在部分的符号链接, 不存在的尾部原样保留。
    static func realPath(_ p: String) -> String {
        var existing = (p as NSString).standardizingPath
        var tail: [String] = []
        while !existing.isEmpty && existing != "/" {
            if let r = realpath(existing, nil) {
                defer { free(r) }
                var out = String(cString: r)
                for comp in tail.reversed() {
                    out = (out as NSString).appendingPathComponent(comp)
                }
                return out
            }
            tail.append((existing as NSString).lastPathComponent)
            existing = (existing as NSString).deletingLastPathComponent
        }
        return p
    }
}

/// 目标已存在 (或已被本批次占用) 时生成 "name (1).ext" 形式的新路径, 避免覆盖。
func uniquePath(_ url: URL) -> URL {
    let fm = FileManager.default
    if !fm.fileExists(atPath: url.path) {
        return url
    }
    let dir = url.deletingLastPathComponent()
    let ext = url.pathExtension
    let base = ext.isEmpty ? url.lastPathComponent : String(url.lastPathComponent.dropLast(ext.count + 1))
    var i = 1
    while true {
        let name = ext.isEmpty ? "\(base) (\(i))" : "\(base) (\(i)).\(ext)"
        let candidate = dir.appendingPathComponent(name)
        if !fm.fileExists(atPath: candidate.path) {
            return candidate
        }
        i += 1
    }
}

/// 解析单段 Range 头。与桌面端 parse_range 规则相同。
enum ByteRange {
    case none
    case invalid
    case range(Int64, Int64)

    init(header: String?, size: Int64) {
        guard let h = header, h.hasPrefix("bytes="), !h.contains(",") else {
            self = .none
            return
        }
        let spec = h.dropFirst(6).trimmingCharacters(in: .whitespaces)
        guard let dash = spec.firstIndex(of: "-") else {
            self = .none
            return
        }
        let a = String(spec[..<dash]), b = String(spec[spec.index(after: dash)...])
        if a.isEmpty {  // bytes=-N: 最后 N 字节
            guard let n = Int64(b) else { self = .none; return }
            if n <= 0 || size == 0 { self = .invalid; return }
            self = .range(max(size - n, 0), size - 1)
            return
        }
        guard let start = Int64(a) else { self = .none; return }
        var end = size - 1
        if !b.isEmpty {
            guard let e = Int64(b) else { self = .none; return }
            end = e
        }
        if start >= size || end < start {
            self = .invalid
            return
        }
        self = .range(start, min(end, size - 1))
    }
}

func humanSize(_ n: Int64) -> String {
    ByteCountFormatter.string(fromByteCount: n, countStyle: .binary)
}

func mimeType(for name: String) -> String {
    let ext = (name as NSString).pathExtension
    return UTType(filenameExtension: ext)?.preferredMIMEType ?? "application/octet-stream"
}

/// 与 Python urllib.parse.quote(safe="") 相同: 只保留字母数字和 -._~
func percentEncode(_ s: String) -> String {
    var allowed = CharacterSet.alphanumerics
    allowed.insert(charactersIn: "-._~")
    // alphanumerics 包含非 ASCII 字母, 这里只允许 ASCII
    return s.unicodeScalars.map { u -> String in
        if u.isASCII && allowed.contains(u) {
            return String(u)
        }
        return String(u).utf8.map { String(format: "%%%02X", $0) }.joined()
    }.joined()
}

/// 解析查询串 (同 Python parse_qs, "+" 视为空格), 重复的键取第一个值。
func parseQuery(_ query: Substring) -> [String: String] {
    var out: [String: String] = [:]
    for pair in query.split(separator: "&") {
        let kv = pair.split(separator: "=", maxSplits: 1, omittingEmptySubsequences: false)
        let decode = { (s: Substring) -> String in
            s.replacingOccurrences(of: "+", with: " ").removingPercentEncoding ?? String(s)
        }
        let key = decode(kv[0])
        if out[key] == nil {
            out[key] = kv.count > 1 ? decode(kv[1]) : ""
        }
    }
    return out
}

/// 对方提供的任务 ID / 上传 ID: 8-32 位小写十六进制。
func isTaskID(_ s: String) -> Bool {
    (8...32).contains(s.count) && s.allSatisfy { ("0"..."9").contains($0) || ("a"..."f").contains($0) }
}

/// 常量时间比较, 避免通过响应时间猜测密码。
func constantTimeEqual(_ a: String, _ b: String) -> Bool {
    let x = Array(a.utf8), y = Array(b.utf8)
    var diff = x.count ^ y.count
    for i in 0..<max(x.count, y.count) {
        diff |= Int((i < x.count ? x[i] : 0) ^ (i < y.count ? y[i] : 0))
    }
    return diff == 0
}

/// stat(2) (跟随符号链接)。单独包一层, 避免在类型内部与同名方法或 stat 结构体初始化器混淆。
func posixStat(_ path: String, _ st: inout stat) -> Int32 {
    stat(path, &st)
}
