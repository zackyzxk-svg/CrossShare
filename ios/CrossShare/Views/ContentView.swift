import SwiftUI

struct ContentView: View {
    @EnvironmentObject private var model: AppModel

    var body: some View {
        NavigationStack {
            List {
                shareSection
                settingsSection
                if !model.transfers.isEmpty {
                    transfersSection
                }
                Section {
                    NavigationLink {
                        FolderView(folder: AppModel.shareDir, title: "共享的文件")
                    } label: {
                        Label("共享的文件", systemImage: "folder")
                    }
                } footer: {
                    Text("收到的文件也可以在「文件」App 的「我的 iPhone › CrossShare」中找到。")
                }
            }
            .navigationTitle("CrossShare")
            .alert("提示", isPresented: Binding(get: { model.message != nil }, set: { if !$0 { model.message = nil } })) {
                Button("好", role: .cancel) {}
            } message: {
                Text(model.message ?? "")
            }
        }
    }

    // MARK: - 共享

    private var shareSection: some View {
        Section {
            Button {
                model.sharing ? model.stop() : model.start()
            } label: {
                HStack {
                    Label(model.sharing ? "停止共享" : "开始共享",
                          systemImage: model.sharing ? "stop.circle.fill" : "play.circle.fill")
                        .font(.headline)
                    Spacer()
                    if model.starting {
                        ProgressView()
                    }
                }
            }
            .foregroundStyle(model.sharing ? Color.red : Color.accentColor)
            .disabled(model.starting)

            if model.sharing {
                if let addr = model.displayAddress {
                    HStack {
                        Text(addr)
                            .font(.system(.title2, design: .monospaced).weight(.semibold))
                            .textSelection(.enabled)
                            .minimumScaleFactor(0.6)
                            .lineLimit(1)
                        Spacer()
                        Button {
                            UIPasteboard.general.string = addr
                        } label: {
                            Image(systemName: "doc.on.doc")
                        }
                        .buttonStyle(.borderless)
                        .accessibilityLabel("复制地址")
                    }
                    if model.addresses.count > 1 {
                        Picker("网络", selection: Binding(
                            get: { model.selectedAddress?.interface ?? "" },
                            set: { model.preferredInterface = $0 })) {
                            ForEach(model.addresses) { a in
                                Text("\(a.label)  \(a.ip)").tag(a.interface)
                            }
                        }
                    } else if let a = model.selectedAddress {
                        LabeledContent("网络", value: a.label)
                    }
                } else {
                    Text("未连接 Wi-Fi。请连接与电脑相同的网络, 或打开个人热点让电脑连接。")
                        .foregroundStyle(.secondary)
                }
            }
        } header: {
            Text("共享")
        } footer: {
            if model.sharing {
                // verbatim: 避免 "http://" 被当成链接渲染
                Text(verbatim: "在电脑上的 CrossShare「附近设备」下方输入上面的地址即可连接; 没装 CrossShare 的设备可以用浏览器打开 http://\(model.displayAddress ?? "地址")。"
                     + (model.addresses.count > 1 ? "本机有多个网络连接, 请选择电脑所在网络的地址。" : "")
                     + "共享期间请保持本 App 在前台。")
            } else {
                Text("开始共享后, 同一网络中的电脑可以连接本机, 发送文件到手机或从手机下载文件。")
            }
        }
    }

    private var settingsSection: some View {
        Section {
            LabeledContent("设备名称") {
                TextField("设备名称", text: $model.name)
                    .multilineTextAlignment(.trailing)
            }
            LabeledContent("访问密码") {
                SecureField("不设置", text: $model.password)
                    .multilineTextAlignment(.trailing)
            }
            Toggle("允许对方发送文件到本机", isOn: $model.allowUpload)
            LabeledContent("端口") {
                TextField("8765", value: $model.port, format: .number.grouping(.never))
                    .keyboardType(.numberPad)
                    .multilineTextAlignment(.trailing)
            }
        } header: {
            Text("设置")
        } footer: {
            Text(model.sharing ? "停止共享后才能修改设置。" : "密码只保存在内存中, 重新打开 App 后需要重新设置。")
        }
        .disabled(model.sharing || model.starting)
    }

    // MARK: - 传输

    private var transfersSection: some View {
        Section {
            ForEach(model.transfers) { t in
                TransferRow(task: t)
            }
        } header: {
            HStack {
                Text("传输")
                Spacer()
                if model.transfers.contains(where: { $0.status != .running }) {
                    Button("清除已结束") { model.clearFinishedTransfers() }
                        .font(.caption)
                        .textCase(nil)
                }
            }
        }
    }
}

struct TransferRow: View {
    let task: TransferSnapshot

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack {
                Image(systemName: task.kind == .receive ? "arrow.down.circle" : "arrow.up.circle")
                    .foregroundStyle(task.kind == .receive ? .green : .blue)
                Text(task.label)
                    .lineLimit(1)
                    .truncationMode(.middle)
                Spacer()
                Text(statusText)
                    .font(.caption)
                    .foregroundStyle(task.status == .running || task.status == .done ? Color.secondary : Color.red)
            }
            ProgressView(value: task.fraction)
                .tint(task.status == .running || task.status == .done ? nil : .red)
            HStack {
                Text(task.peer)
                Spacer()
                Text(detailText)
            }
            .font(.caption)
            .foregroundStyle(.secondary)
            .lineLimit(1)
        }
        .padding(.vertical, 2)
    }

    private var statusText: String {
        switch task.status {
        case .running: return task.kind == .receive ? "接收中" : "发送中"
        case .done: return "完成"
        case .cancelled: return "已取消"
        case .interrupted: return "中断"
        case .error: return task.error.isEmpty ? "出错" : "出错: \(task.error)"
        }
    }

    private var detailText: String {
        var s = "\(humanSize(task.bytes)) / \(humanSize(task.total))"
        if task.totalFiles > 1 {
            s += "  \(task.files)/\(task.totalFiles) 个文件"
        }
        if task.speed > 0 {
            s += "  \(humanSize(Int64(task.speed)))/s"
        }
        return s
    }
}
