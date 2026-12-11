import AppKit
import Foundation

/// Keeps the app up to date from its GitHub releases. The same file ships in every app; Info.plist says where to
/// look (UpdateRepository, "owner/name") and who must have signed a release (UpdateTeamID).
///
/// `start()` checks shortly after launch and every six hours while the app runs; `checkNow()` is the menu item.
/// When a newer release exists it asks first. Installing downloads the release's zipped app, verifies it (bundle id,
/// version, Developer ID signature from the release team), stages it beside the running copy, and starts a helper
/// that waits for the app to quit, swaps the two bundles with renames (putting the old one back if the second rename
/// fails) and reopens it. The app then quits itself; if the quit is cancelled, nothing changes.
enum Updater {
    private static let interval: TimeInterval = 6 * 3600
    private static let skippedKey = "UpdaterSkippedVersion"
    private static var timer: Timer?
    private static var busy = false
    private static var progress: ProgressWindow?

    static var appName: String { Bundle.main.object(forInfoDictionaryKey: "CFBundleName") as? String ?? "App" }
    static var version: String { Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "0" }
    private static var repository: String? { Bundle.main.object(forInfoDictionaryKey: "UpdateRepository") as? String }
    private static var teamID: String? { Bundle.main.object(forInfoDictionaryKey: "UpdateTeamID") as? String }
    static var logURL: URL {
        FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/\(appName) Update.log")
    }

    /// Automatic checks run only for an installed copy (one in an Applications folder), never for a build in a
    /// source checkout.
    static func start() {
        guard repository != nil, Bundle.main.bundleURL.deletingLastPathComponent().lastPathComponent == "Applications" else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 10) { check(userInitiated: false) }
        timer = Timer.scheduledTimer(withTimeInterval: interval, repeats: true) { _ in check(userInitiated: false) }
    }

    static func checkNow() { check(userInitiated: true) }

    // MARK: Checking

    private struct Release: Decodable {
        let tag_name: String
        let body: String?
        let html_url: URL
        let assets: [Asset]
        struct Asset: Decodable {
            let name: String
            let browser_download_url: URL
        }
    }

    private static func check(userInitiated: Bool) {
        guard !busy else {
            if userInitiated { inform("An update is already in progress.") }
            return
        }
        guard let repository, let api = URL(string: "https://api.github.com/repos/\(repository)/releases/latest") else {
            if userInitiated { inform("Update checks aren't set up for this build.") }
            return
        }
        var request = URLRequest(url: api, timeoutInterval: 15)
        request.setValue("application/vnd.github+json", forHTTPHeaderField: "Accept")
        request.setValue("\(appName)/\(version)", forHTTPHeaderField: "User-Agent")
        URLSession.shared.dataTask(with: request) { data, response, error in
            DispatchQueue.main.async {
                let status = (response as? HTTPURLResponse)?.statusCode ?? 0
                guard error == nil, status == 200, let data, let release = try? JSONDecoder().decode(Release.self, from: data) else {
                    log("check failed: \(error?.localizedDescription ?? "HTTP \(status)")")
                    if userInitiated {
                        inform("Couldn't check for updates.", detail: status == 403 || status == 429 ? "GitHub is limiting requests. Try again later." : error?.localizedDescription ?? "GitHub returned \(status).")
                    }
                    return
                }
                let latest = release.tag_name.hasPrefix("v") ? String(release.tag_name.dropFirst()) : release.tag_name
                guard isNewer(latest, than: version) else {
                    if userInitiated { inform("\(appName) is up to date.", detail: "You have version \(version), the latest.") }
                    return
                }
                if !userInitiated && UserDefaults.standard.string(forKey: skippedKey) == latest { return }
                guard let asset = release.assets.first(where: { $0.name.hasSuffix(".zip") }) else {
                    log("release \(latest) has no zip")
                    if userInitiated { inform("Version \(latest) is out, but it has no download yet.") }
                    return
                }
                offer(latest, notes: release.body ?? "", download: asset.browser_download_url, page: release.html_url, userInitiated: userInitiated)
            }
        }.resume()
    }

    private static func offer(_ latest: String, notes: String, download: URL, page: URL, userInitiated: Bool) {
        let alert = NSAlert()
        alert.messageText = "\(appName) \(latest) is available"
        var detail = "You have \(version). \(appName) will quit, install the update and reopen."
        let trimmed = notes.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmed.isEmpty {
            detail += "\n\n" + (trimmed.count > 900 ? String(trimmed.prefix(900)) + "…" : trimmed)
        }
        alert.informativeText = detail
        alert.addButton(withTitle: "Install Update")
        alert.addButton(withTitle: "Later")
        if !userInitiated { alert.addButton(withTitle: "Skip This Version") }
        NSApp.activate(ignoringOtherApps: true)
        switch alert.runModal() {
        case .alertFirstButtonReturn:
            install(latest, from: download, page: page)
        case .alertThirdButtonReturn:
            UserDefaults.standard.set(latest, forKey: skippedKey)
        default:
            break
        }
    }

    /// Numeric dotted compare ("2.10.0" > "2.9.1"); ignores any "-suffix".
    static func isNewer(_ a: String, than b: String) -> Bool {
        func parts(_ v: String) -> [Int] {
            (v.split(separator: "-").first ?? "").split(separator: ".").map { Int($0) ?? 0 }
        }
        let x = parts(a), y = parts(b)
        for i in 0..<max(x.count, y.count) {
            let l = i < x.count ? x[i] : 0, r = i < y.count ? y[i] : 0
            if l != r { return l > r }
        }
        return false
    }

    // MARK: Installing

    private static func install(_ latest: String, from url: URL, page: URL) {
        let destination = Bundle.main.bundleURL
        let folder = destination.deletingLastPathComponent()
        guard destination.pathExtension == "app", FileManager.default.isWritableFile(atPath: folder.path) else {
            fail("\(appName) can't replace itself in \(folder.path). Move it to your Applications folder, or download the update yourself.", page: page)
            return
        }
        guard isAllowed(url) else {
            fail("The update's download link isn't on GitHub.", page: page)
            return
        }
        busy = true
        let window = ProgressWindow(title: "Updating \(appName)")
        progress = window
        window.show("Downloading \(appName) \(latest)…")
        let downloader = Downloader(onProgress: { fraction in window.set(fraction) }) { result in
            switch result {
            case .failure(let error as URLError) where error.code == .cancelled:
                busy = false
                window.close()
                progress = nil
            case .failure(let error):
                finish(failure: "The download failed: \(error.localizedDescription)", page: page)
            case .success(let zip):
                window.show("Installing…")
                window.set(nil)
                DispatchQueue.global(qos: .userInitiated).async {
                    let outcome = Result { try stage(zip: zip, expected: latest, beside: destination) }
                    try? FileManager.default.removeItem(at: zip)
                    DispatchQueue.main.async {
                        switch outcome {
                        case .failure(let error):
                            finish(failure: error.localizedDescription, page: page)
                        case .success(let staged):
                            do {
                                try startSwap(staged: staged, work: staged.deletingLastPathComponent(), replacing: destination, version: latest)
                                window.close()
                                progress = nil
                                // Give the window a moment to go before quitting: AppKit ignores terminate while a sheet or modal is up.
                                DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { NSApp.terminate(nil) }
                            } catch {
                                try? FileManager.default.removeItem(at: staged.deletingLastPathComponent())
                                finish(failure: error.localizedDescription, page: page)
                            }
                        }
                    }
                }
            }
        }
        window.onCancel = { downloader.cancel() }
        downloader.start(url)
    }

    private static func finish(failure: String, page: URL) {
        busy = false
        progress?.close()
        progress = nil
        fail(failure, page: page)
    }

    private static func fail(_ message: String, page: URL) {
        log("install failed: \(message)")
        let alert = NSAlert()
        alert.messageText = "\(appName) couldn't update"
        alert.informativeText = message
        alert.addButton(withTitle: "OK")
        alert.addButton(withTitle: "Open Release Page")
        NSApp.activate(ignoringOtherApps: true)
        if alert.runModal() == .alertSecondButtonReturn { NSWorkspace.shared.open(page) }
    }

    /// Unzips the download into a hidden folder beside the installed app (same volume, so the swap is two renames)
    /// and verifies it. Returns the staged app; on failure the folder is removed.
    private static func stage(zip: URL, expected: String, beside destination: URL) throws -> URL {
        let work = destination.deletingLastPathComponent().appendingPathComponent(".\(appName)-update-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: work, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        do {
            try run("/usr/bin/ditto", ["-x", "-k", zip.path, work.path])
            guard let app = try FileManager.default.contentsOfDirectory(at: work, includingPropertiesForKeys: nil).first(where: { $0.pathExtension == "app" }) else {
                throw UpdateError("The download didn't contain an app.")
            }
            let staged = work.appendingPathComponent(destination.lastPathComponent)
            if app != staged { try FileManager.default.moveItem(at: app, to: staged) }
            try verify(staged, expected: expected)
            log("staged \(expected) at \(staged.path)")
            return staged
        } catch {
            try? FileManager.default.removeItem(at: work)
            throw error
        }
    }

    private static var requirement: String? {
        teamID.map { "anchor apple generic and certificate leaf[subject.OU] = \"\($0)\"" }
    }

    private static func verify(_ app: URL, expected: String) throws {
        guard let bundle = Bundle(url: app), bundle.bundleIdentifier == Bundle.main.bundleIdentifier else {
            throw UpdateError("The download isn't \(appName).")
        }
        let found = bundle.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? ""
        guard found == expected else {
            throw UpdateError("Expected version \(expected), but the download is \(found.isEmpty ? "unversioned" : found).")
        }
        guard let requirement else { throw UpdateError("This build doesn't know who signs releases.") }
        do {
            try run("/usr/bin/codesign", ["--verify", "--deep", "--strict", "-R=\(requirement)", app.path])
        } catch {
            throw UpdateError("The download isn't signed by the developer, so it wasn't installed.")
        }
    }

    /// Writes and starts a helper that waits up to a minute for this process to exit, re-checks the signature,
    /// swaps the bundles and reopens the app. Every step goes to `logURL`.
    private static func startSwap(staged: URL, work: URL, replacing destination: URL, version: String) throws {
        let script = work.appendingPathComponent("swap.sh")
        let body = """
        #!/bin/bash
        set -u
        APP_PID=\(ProcessInfo.processInfo.processIdentifier)
        SRC=\(quoted(staged.path))
        DEST=\(quoted(destination.path))
        WORK=\(quoted(work.path))
        OLD="$WORK/previous.app"
        LOG=\(quoted(logURL.path))
        REQ=\(quoted(requirement ?? ""))
        log() { echo "$(date '+%Y-%m-%d %H:%M:%S') [swap] $*" >> "$LOG"; }

        log "waiting for pid $APP_PID to quit"
        for _ in $(seq 1 300); do kill -0 "$APP_PID" 2>/dev/null || break; sleep 0.2; done
        if kill -0 "$APP_PID" 2>/dev/null; then
            log "still running after 60s; update cancelled, nothing changed"
            rm -rf "$WORK"; exit 1
        fi
        if ! /usr/bin/codesign --verify --deep --strict -R="$REQ" "$SRC" >>"$LOG" 2>&1; then
            log "staged app failed the signature re-check; nothing changed"
            rm -rf "$WORK"; /usr/bin/open "$DEST"; exit 1
        fi
        if ! mv "$DEST" "$OLD"; then
            log "could not move $DEST aside; nothing changed"
            rm -rf "$WORK"; /usr/bin/open "$DEST"; exit 1
        fi
        if ! mv "$SRC" "$DEST"; then
            log "could not move the new app into place; restoring the previous one"
            if mv "$OLD" "$DEST"; then rm -rf "$WORK"; else log "RESTORE FAILED: previous app left at $OLD"; fi
            /usr/bin/open "$DEST"; exit 1
        fi
        /usr/bin/xattr -dr com.apple.quarantine "$DEST" 2>/dev/null
        /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$DEST" >/dev/null 2>&1 || true
        log "installed \(version) at $DEST"
        rm -rf "$WORK"
        /usr/bin/open "$DEST"
        """
        try body.write(to: script, atomically: true, encoding: .utf8)
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/bin/bash")
        process.arguments = [script.path]
        process.standardInput = FileHandle.nullDevice
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        try process.run()
        log("helper started; \(destination.path) is replaced once \(appName) quits")
    }

    // MARK: Helpers

    /// Release downloads must come from GitHub over HTTPS; checked before the request and on every redirect.
    static func isAllowed(_ url: URL) -> Bool {
        guard url.scheme == "https", url.user == nil, url.port == nil || url.port == 443, let host = url.host?.lowercased() else { return false }
        return host == "github.com" || host.hasSuffix(".githubusercontent.com")
    }

    private struct UpdateError: LocalizedError {
        let errorDescription: String?
        init(_ message: String) { errorDescription = message }
    }

    private static func inform(_ message: String, detail: String = "") {
        let alert = NSAlert()
        alert.messageText = message
        alert.informativeText = detail
        NSApp.activate(ignoringOtherApps: true)
        alert.runModal()
    }

    private static func quoted(_ text: String) -> String {
        "'" + text.replacingOccurrences(of: "'", with: "'\\''") + "'"
    }

    /// stdout and stderr share one pipe, read before waiting, so a chatty tool can't block on a full pipe.
    private static func run(_ executable: String, _ arguments: [String]) throws {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: executable)
        process.arguments = arguments
        let pipe = Pipe()
        process.standardOutput = pipe
        process.standardError = pipe
        process.standardInput = FileHandle.nullDevice
        try process.run()
        let output = String(data: pipe.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
        process.waitUntilExit()
        guard process.terminationStatus == 0 else {
            throw UpdateError(output.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? "\(executable) failed" : output)
        }
    }

    static func log(_ message: String) {
        let line = "\(ISO8601DateFormatter().string(from: Date())) [\(version)] \(message)\n"
        if let handle = try? FileHandle(forWritingTo: logURL) {
            handle.seekToEndOfFile()
            handle.write(Data(line.utf8))
            try? handle.close()
        } else {
            try? Data(line.utf8).write(to: logURL)
        }
    }

    /// One release download: reports progress, re-checks each redirect, and hands back the finished file.
    private final class Downloader: NSObject, URLSessionDownloadDelegate {
        private let onProgress: (Double) -> Void
        private let completion: (Result<URL, Error>) -> Void
        private var session: URLSession?
        private var task: URLSessionDownloadTask?
        private var saved: URL?
        private var lastPercent = -1

        init(onProgress: @escaping (Double) -> Void, completion: @escaping (Result<URL, Error>) -> Void) {
            self.onProgress = onProgress
            self.completion = completion
        }

        func start(_ url: URL) {
            var request = URLRequest(url: url, timeoutInterval: 120)
            request.setValue("\(Updater.appName)/\(Updater.version)", forHTTPHeaderField: "User-Agent")
            let session = URLSession(configuration: .ephemeral, delegate: self, delegateQueue: .main)
            self.session = session
            task = session.downloadTask(with: request)
            task?.resume()
        }

        func cancel() { task?.cancel() }

        func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                        newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
            completionHandler(request.url.map(Updater.isAllowed) == true ? request : nil)
        }

        func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask, didWriteData bytesWritten: Int64,
                        totalBytesWritten: Int64, totalBytesExpectedToWrite: Int64) {
            guard totalBytesExpectedToWrite > 0 else { return }
            let percent = Int(totalBytesWritten * 100 / totalBytesExpectedToWrite)
            guard percent != lastPercent else { return }
            lastPercent = percent
            onProgress(Double(percent) / 100)
        }

        func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask, didFinishDownloadingTo location: URL) {
            if let http = downloadTask.response as? HTTPURLResponse, !(200...299).contains(http.statusCode) { return }
            let destination = FileManager.default.temporaryDirectory.appendingPathComponent("\(Updater.appName)-\(UUID().uuidString).zip")
            if (try? FileManager.default.moveItem(at: location, to: destination)) != nil { saved = destination }
        }

        func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
            session.finishTasksAndInvalidate()
            if let error {
                completion(.failure(error))
            } else if let saved {
                completion(.success(saved))
            } else {
                let status = (task.response as? HTTPURLResponse)?.statusCode ?? 0
                completion(.failure(UpdateError("GitHub returned \(status).")))
            }
        }
    }

    /// A small window with a progress bar and Cancel, shown while the update downloads and installs.
    private final class ProgressWindow {
        private let panel: NSPanel
        private let label = NSTextField(labelWithString: "")
        private let bar = NSProgressIndicator()
        private let cancelButton = NSButton(title: "Cancel", target: nil, action: nil)
        var onCancel: (() -> Void)?

        init(title: String) {
            panel = NSPanel(contentRect: NSRect(x: 0, y: 0, width: 380, height: 110), styleMask: [.titled], backing: .buffered, defer: false)
            panel.title = title
            panel.isReleasedWhenClosed = false
            bar.minValue = 0
            bar.maxValue = 1
            bar.isIndeterminate = true
            bar.startAnimation(nil)
            cancelButton.target = CancelTarget.shared
            cancelButton.action = #selector(CancelTarget.cancel)
            CancelTarget.shared.handler = { [weak self] in self?.onCancel?() }
            let stack = NSStackView(views: [label, bar, cancelButton])
            stack.orientation = .vertical
            stack.alignment = .leading
            stack.spacing = 10
            stack.edgeInsets = NSEdgeInsets(top: 16, left: 20, bottom: 16, right: 20)
            bar.widthAnchor.constraint(equalToConstant: 340).isActive = true
            panel.contentView = stack
        }

        func show(_ message: String) {
            label.stringValue = message
            cancelButton.isHidden = message.hasPrefix("Installing")
            panel.center()
            NSApp.activate(ignoringOtherApps: true)
            panel.makeKeyAndOrderFront(nil)
        }

        func set(_ fraction: Double?) {
            if let fraction {
                bar.isIndeterminate = false
                bar.doubleValue = fraction
            } else {
                bar.isIndeterminate = true
                bar.startAnimation(nil)
            }
        }

        func close() { panel.close() }
    }

    private final class CancelTarget: NSObject {
        static let shared = CancelTarget()
        var handler: (() -> Void)?
        @objc func cancel() { handler?() }
    }
}
