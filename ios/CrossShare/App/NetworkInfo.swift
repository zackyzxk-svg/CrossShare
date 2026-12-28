import Foundation

/// 本机一个可供其他设备连接的网络地址。
struct LANAddress: Hashable, Identifiable {
    let interface: String   // BSD 网卡名, 如 en0
    let ip: String
    var id: String { interface + "/" + ip }

    /// 显示给用户的网卡名称。
    var label: String {
        if interface == "en0" { return "无线局域网" }
        if interface.hasPrefix("bridge") { return "个人热点" }
        if interface.hasPrefix("en") { return "有线网络 (\(interface))" }
        return interface
    }
}

enum NetworkInfo {
    /// 本机局域网 IPv4 地址: Wi-Fi / 有线 (en*) 和个人热点 (bridge*)。
    /// 不含蜂窝网络 (pdp_ip*)、VPN (utun*) 和 169.254.x.x 自分配地址, 这些地址局域网内的其他设备连不上。
    static func lanAddresses() -> [LANAddress] {
        var ifaddr: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&ifaddr) == 0, let first = ifaddr else { return [] }
        defer { freeifaddrs(ifaddr) }
        var found: [LANAddress] = []
        for ptr in sequence(first: first, next: { $0.pointee.ifa_next }) {
            let ifa = ptr.pointee
            let flags = Int32(ifa.ifa_flags)
            guard let sa = ifa.ifa_addr, sa.pointee.sa_family == UInt8(AF_INET),
                  flags & IFF_UP != 0, flags & IFF_LOOPBACK == 0 else { continue }
            let name = String(cString: ifa.ifa_name)
            guard name.hasPrefix("en") || name.hasPrefix("bridge") else { continue }
            var host = [CChar](repeating: 0, count: Int(NI_MAXHOST))
            guard getnameinfo(sa, socklen_t(sa.pointee.sa_len), &host, socklen_t(host.count),
                              nil, 0, NI_NUMERICHOST) == 0 else { continue }
            let ip = String(cString: host)
            if !ip.hasPrefix("169.254.") && !found.contains(where: { $0.ip == ip }) {
                found.append(LANAddress(interface: name, ip: ip))
            }
        }
        // en0 (Wi-Fi) 排在最前
        return found.sorted {
            ($0.interface == "en0" ? 0 : 1, $0.interface) < ($1.interface == "en0" ? 0 : 1, $1.interface)
        }
    }
}
