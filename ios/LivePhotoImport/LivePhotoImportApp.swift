import Photos
import SwiftUI
import UniformTypeIdentifiers

@main
struct LivePhotoImportApp: App {
    var body: some Scene {
        WindowGroup {
            ImportView()
        }
    }
}

private struct ImportView: View {
    @State private var isPicking = false
    @State private var isSaving = false
    @State private var status: String?
    @State private var errorMessage: String?

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 20) {
                    Text("在「文件」解压网页下载的 ZIP，再同时选中里面的 JPG 和 MOV。")
                        .font(.title3)

                    Button {
                        isPicking = true
                    } label: {
                        Label("选择文件并存入照片", systemImage: "plus.rectangle.on.folder")
                    }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.large)
                    .disabled(isSaving)

                    if isSaving {
                        ProgressView("正在导入配对文件…")
                    }

                    if let status {
                        Label(status, systemImage: "checkmark.circle.fill")
                            .foregroundStyle(.green)
                    }

                    if let errorMessage {
                        Label(errorMessage, systemImage: "exclamationmark.circle")
                            .foregroundStyle(.red)
                    }
                }
                .frame(maxWidth: 480, alignment: .leading)
                .padding(24)
                .frame(maxWidth: .infinity, alignment: .center)
            }
            .navigationTitle("导入实况照片")
            .fileImporter(
                isPresented: $isPicking,
                allowedContentTypes: [.jpeg, .quickTimeMovie],
                allowsMultipleSelection: true
            ) { result in
                save(result)
            }
        }
    }

    private func save(_ result: Result<[URL], Error>) {
        status = nil
        errorMessage = nil
        isSaving = true
        Task { @MainActor in
            defer { isSaving = false }

            do {
                let files = try result.get()
                try await LivePhotoImporter.save(files)
                status = "已存入「照片」。打开新照片并长按，即可检查实况效果。"
            } catch {
                errorMessage = error.localizedDescription
            }
        }
    }
}

private enum LivePhotoImporter {
    static func save(_ urls: [URL]) async throws {
        guard urls.count == 2,
              let photo = urls.first(where: { ["jpg", "jpeg"].contains($0.pathExtension.lowercased()) }),
              let movie = urls.first(where: { $0.pathExtension.lowercased() == "mov" }) else {
            throw ImportError.invalidFiles
        }

        let authorization = await PHPhotoLibrary.requestAuthorization(for: .addOnly)
        guard authorization == .authorized || authorization == .limited else {
            throw ImportError.permissionDenied
        }

        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: false)
        defer { try? FileManager.default.removeItem(at: folder) }

        let pairedPhoto = try stage(photo, in: folder)
        let pairedMovie = try stage(movie, in: folder)

        do {
            try await PHPhotoLibrary.shared().performChanges {
                let asset = PHAssetCreationRequest.forAsset()
                asset.addResource(with: .photo, fileURL: pairedPhoto, options: nil)
                asset.addResource(with: .pairedVideo, fileURL: pairedMovie, options: nil)
            }
        } catch {
            throw ImportError.photoLibrary(error)
        }
    }

    private static func stage(_ file: URL, in folder: URL) throws -> URL {
        let isScoped = file.startAccessingSecurityScopedResource()
        defer {
            if isScoped {
                file.stopAccessingSecurityScopedResource()
            }
        }

        let destination = folder.appendingPathComponent(file.lastPathComponent)
        var coordinationError: NSError?
        var copyError: Error?
        NSFileCoordinator().coordinate(readingItemAt: file, error: &coordinationError) { readableURL in
            do {
                try FileManager.default.copyItem(at: readableURL, to: destination)
            } catch {
                copyError = error
            }
        }
        if let coordinationError { throw coordinationError }
        if let copyError { throw copyError }
        return destination
    }

    private enum ImportError: LocalizedError {
        case invalidFiles
        case permissionDenied
        case photoLibrary(Error)

        var errorDescription: String? {
            switch self {
            case .invalidFiles:
                return "请从同一个下载包中同时选择一个 JPG 和一个 MOV。"
            case .permissionDenied:
                return "请在 iPhone 的「设置」中允许此 App 添加照片。"
            case .photoLibrary(let error):
                return "相册导入失败。请确认两个文件来自同一个下载包。\n\(error.localizedDescription)"
            }
        }
    }
}
