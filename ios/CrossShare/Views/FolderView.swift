import PhotosUI
import QuickLook
import SwiftUI
import UniformTypeIdentifiers

/// 浏览共享目录: 查看、预览、分享、删除文件, 从相册或「文件」添加文件供电脑下载。
struct FolderView: View {
    let folder: URL
    let title: String

    @EnvironmentObject private var model: AppModel
    @State private var entries: [Entry] = []
    @State private var preview: URL?
    @State private var showImporter = false
    @State private var photoItems: [PhotosPickerItem] = []
    @State private var importing = false
    @State private var errorText: String?

    struct Entry: Identifiable {
        let url: URL
        let isDir: Bool
        let size: Int64
        let modified: Date
        var id: URL { url }
        var name: String { url.lastPathComponent }
    }

    var body: some View {
        List {
            if entries.isEmpty {
                Text("还没有文件。电脑发送的文件会出现在这里, 也可以点右上角添加文件, 让电脑来下载。")
                    .foregroundStyle(.secondary)
            }
            ForEach(entries) { e in
                row(e)
            }
            .onDelete(perform: delete)
        }
        .navigationTitle(title)
        .toolbar {
            ToolbarItem(placement: .primaryAction) {
                Menu {
                    Button {
                        showImporter = true
                    } label: {
                        Label("从「文件」添加", systemImage: "folder")
                    }
                    PhotosPicker(selection: $photoItems, matching: .any(of: [.images, .videos])) {
                        Label("从相册添加", systemImage: "photo.on.rectangle")
                    }
                } label: {
                    if importing {
                        ProgressView()
                    } else {
                        Image(systemName: "plus")
                    }
                }
                .disabled(importing)
            }
        }
        .fileImporter(isPresented: $showImporter, allowedContentTypes: [.item], allowsMultipleSelection: true) {
            importFiles($0)
        }
        .onChange(of: photoItems) { items in
            guard !items.isEmpty else { return }
            importPhotos(items)
        }
        .quickLookPreview($preview)
        .refreshable { reload() }
        .onAppear(perform: reload)
        .onChange(of: model.filesVersion) { _ in reload() }
        .alert("出错了", isPresented: Binding(get: { errorText != nil }, set: { if !$0 { errorText = nil } })) {
            Button("好", role: .cancel) {}
        } message: {
            Text(errorText ?? "")
        }
    }

    @ViewBuilder
    private func row(_ e: Entry) -> some View {
        if e.isDir {
            NavigationLink {
                FolderView(folder: e.url, title: e.name)
            } label: {
                Label(e.name, systemImage: "folder.fill")
            }
        } else {
            Button {
                preview = e.url
            } label: {
                HStack {
                    Label {
                        VStack(alignment: .leading) {
                            Text(e.name).foregroundStyle(.primary).lineLimit(2)
                            Text("\(humanSize(e.size))  \(e.modified.formatted(date: .abbreviated, time: .shortened))")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                    } icon: {
                        Image(systemName: "doc")
                    }
                    Spacer()
                }
            }
            .contextMenu {
                ShareLink(item: e.url) {
                    Label("分享 / 存储到…", systemImage: "square.and.arrow.up")
                }
            }
            .swipeActions(edge: .leading) {
                ShareLink(item: e.url) {
                    Label("分享", systemImage: "square.and.arrow.up")
                }
                .tint(.blue)
            }
        }
    }

    // MARK: - 文件操作

    private func reload() {
        let fm = FileManager.default
        let keys: [URLResourceKey] = [.isDirectoryKey, .fileSizeKey, .contentModificationDateKey]
        let urls = (try? fm.contentsOfDirectory(at: folder, includingPropertiesForKeys: keys,
                                                options: [.skipsHiddenFiles])) ?? []
        entries = urls.compactMap { url in
            guard !url.lastPathComponent.hasPrefix(CS.partPrefix),
                  let v = try? url.resourceValues(forKeys: Set(keys)) else { return nil }
            return Entry(url: url, isDir: v.isDirectory ?? false, size: Int64(v.fileSize ?? 0),
                         modified: v.contentModificationDate ?? .distantPast)
        }
        .sorted { a, b in
            a.isDir != b.isDir ? a.isDir : a.name.localizedStandardCompare(b.name) == .orderedAscending
        }
    }

    private func delete(_ offsets: IndexSet) {
        for i in offsets {
            do {
                try FileManager.default.removeItem(at: entries[i].url)
            } catch {
                errorText = error.localizedDescription
            }
        }
        reload()
    }

    private func importFiles(_ result: Result<[URL], Error>) {
        switch result {
        case .failure(let e):
            errorText = e.localizedDescription
        case .success(let urls):
            for url in urls {
                let scoped = url.startAccessingSecurityScopedResource()
                defer {
                    if scoped { url.stopAccessingSecurityScopedResource() }
                }
                do {
                    try FileManager.default.copyItem(at: url, to: uniquePath(folder.appendingPathComponent(url.lastPathComponent)))
                } catch {
                    errorText = error.localizedDescription
                }
            }
            reload()
        }
    }

    private func importPhotos(_ items: [PhotosPickerItem]) {
        importing = true
        let dest = folder
        Task {
            var failed = 0
            for item in items {
                do {
                    guard let picked = try await item.loadTransferable(type: PickedFile.self) else {
                        failed += 1
                        continue
                    }
                    try FileManager.default.moveItem(at: picked.url,
                                                     to: uniquePath(dest.appendingPathComponent(picked.url.lastPathComponent)))
                    try? FileManager.default.removeItem(at: picked.url.deletingLastPathComponent())
                } catch {
                    failed += 1
                }
            }
            photoItems = []
            importing = false
            if failed > 0 {
                errorText = "\(failed) 个项目添加失败"
            }
            reload()
        }
    }
}

/// 从相册导入的文件 (保留原始格式, 如 HEIC / MOV), 先复制到临时目录。
struct PickedFile: Transferable {
    let url: URL

    static var transferRepresentation: some TransferRepresentation {
        FileRepresentation(importedContentType: .movie) { try copy($0.file) }
        FileRepresentation(importedContentType: .image) { try copy($0.file) }
    }

    private static func copy(_ src: URL) throws -> PickedFile {
        // 系统提供的文件只在回调期间有效, 需要复制出来
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let dst = dir.appendingPathComponent(src.lastPathComponent)
        try FileManager.default.copyItem(at: src, to: dst)
        return PickedFile(url: dst)
    }
}
