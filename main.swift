import AppKit
import WebKit

// Native shell for the local web app: prepares a Python environment on first launch,
// runs server.py for as long as the app is open, and shows the editor in its own window.

enum LaunchError: LocalizedError {
    case missing(String)
    case failed(String)
    var errorDescription: String? {
        switch self {
        case .missing(let message), .failed(let message): return message
        }
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate {
    let home = FileManager.default.homeDirectoryForCurrentUser
    lazy var support = home.appendingPathComponent("Library/Application Support/Bounce")
    lazy var venv = support.appendingPathComponent("venv")
    lazy var logURL = home.appendingPathComponent("Library/Logs/Bounce.log")
    let source = Bundle.main.resourceURL!.appendingPathComponent("app")
    let searchPaths = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin"]

    var server: Process?
    var port = 8765
    var ready = false
    var quitting = false
    var window: NSWindow!
    var webView: WKWebView?
    var statusLabel: NSTextField!
    var spinner: NSProgressIndicator!
    var downloads: [WKDownload: URL] = [:]

    var editorURL: URL { URL(string: "http://127.0.0.1:\(port)/")! }

    func applicationDidFinishLaunching(_ notification: Notification) {
        buildMenu()
        buildWindow()
        FileManager.default.createFile(atPath: logURL.path, contents: nil)
        DispatchQueue.global(qos: .userInitiated).async { self.start() }
        Updater.start()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    // Closing the window keeps the editor (and any running export) alive; the Dock icon brings it back as it was.
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        window.makeKeyAndOrderFront(nil)
        return true
    }

    // Quitting stops the server, so unsaved work and a running export are confirmed first.
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard ready, let webView, window.contentView === webView else { return .terminateNow }
        confirmLeaving(title: "Quit", doing: "quitting", stopsExport: true) { sender.reply(toApplicationShouldTerminate: $0) }
        return .terminateLater
    }

    func applicationWillTerminate(_ notification: Notification) {
        quitting = true
        guard let server, server.isRunning else { return }
        server.terminate()
        let deadline = Date().addingTimeInterval(3)
        while server.isRunning && Date() < deadline { usleep(50_000) }
        if server.isRunning { kill(server.processIdentifier, SIGKILL) }
    }

    // MARK: Startup

    func start() {
        do {
            let python = try findPython()
            _ = try findTool("ffmpeg", hint: "Install FFmpeg with: brew install ffmpeg")
            _ = try findTool("ffprobe", hint: "Install FFmpeg with: brew install ffmpeg")
            try prepareEnvironment(python: python)
            port = freePort(preferred: 8765)
            setStatus("Starting…")
            try launchServer()
            try waitUntilReady()
            DispatchQueue.main.async {
                self.ready = true
                self.showEditor()
            }
        } catch {
            log("ERROR: \(error.localizedDescription)")
            DispatchQueue.main.async { self.fail(error.localizedDescription) }
        }
    }

    func findTool(_ name: String, hint: String) throws -> String {
        for directory in searchPaths {
            let path = directory + "/" + name
            if FileManager.default.isExecutableFile(atPath: path) { return path }
        }
        throw LaunchError.missing("\(name) was not found. \(hint)")
    }

    // Pinned requirements need Python 3.12+. Apple's /usr/bin/python3 is too old, and Homebrew
    // may only provide versioned names such as python3.12.
    func findPython() throws -> String {
        let directories = ["/opt/homebrew/bin", "/usr/local/bin", "/opt/anaconda3/bin", home.appendingPathComponent("miniconda3/bin").path]
        let names = ["python3.14", "python3.13", "python3.12", "python3"]
        for directory in directories {
            for name in names {
                let path = directory + "/" + name
                guard FileManager.default.isExecutableFile(atPath: path) else { continue }
                let check = Process()
                check.executableURL = URL(fileURLWithPath: path)
                check.arguments = ["-c", "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)"]
                check.standardOutput = FileHandle.nullDevice
                check.standardError = FileHandle.nullDevice
                if (try? check.run()) != nil {
                    check.waitUntilExit()
                    if check.terminationStatus == 0 { return path }
                }
            }
        }
        throw LaunchError.missing("Python 3.12 or newer was not found. Install it with: brew install python")
    }

    func prepareEnvironment(python: String) throws {
        let requirements = try String(contentsOf: source.appendingPathComponent("requirements.txt"), encoding: .utf8)
        let stampURL = venv.appendingPathComponent("requirements.installed")
        let stamp = python + "\n" + requirements
        let venvPython = venv.appendingPathComponent("bin/python").path
        if FileManager.default.isExecutableFile(atPath: venvPython),
           (try? String(contentsOf: stampURL, encoding: .utf8)) == stamp {
            return
        }
        setStatus("Installing components (first launch, about a minute)…")
        try? FileManager.default.removeItem(at: venv)
        try FileManager.default.createDirectory(at: support, withIntermediateDirectories: true)
        try run(python, ["-m", "venv", venv.path])
        try run(venvPython, ["-m", "pip", "install", "--disable-pip-version-check", "-q", "-r",
                             source.appendingPathComponent("requirements.txt").path])
        try stamp.write(to: stampURL, atomically: true, encoding: .utf8)
    }

    func launchServer() throws {
        let process = Process()
        process.executableURL = venv.appendingPathComponent("bin/python")
        process.arguments = [source.appendingPathComponent("server.py").path]
        process.currentDirectoryURL = support
        var environment = ProcessInfo.processInfo.environment
        environment["PATH"] = (searchPaths + [environment["PATH"] ?? ""]).joined(separator: ":")
        environment["BOUNCE_PORT"] = String(port)
        environment["BOUNCE_PARENT"] = String(getpid())
        // The source lives inside the signed bundle; never write bytecode there.
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        process.environment = environment
        let handle = try appendHandle()
        process.standardOutput = handle
        process.standardError = handle
        process.terminationHandler = { [weak self] process in
            guard let self, !self.quitting else { return }
            self.log("Server exited with status \(process.terminationStatus)")
            DispatchQueue.main.async {
                self.ready = false
                self.fail("The editor stopped unexpectedly. Quit and reopen the app; details are in the log.")
            }
        }
        try process.run()
        server = process
    }

    func waitUntilReady() throws {
        let statusURL = editorURL.appendingPathComponent("api/status")
        let deadline = Date().addingTimeInterval(90)
        while Date() < deadline {
            guard server?.isRunning == true else { throw LaunchError.failed("The editor failed to start. See the log for details.") }
            let done = DispatchSemaphore(value: 0)
            var ok = false
            URLSession.shared.dataTask(with: statusURL) { _, response, _ in
                ok = (response as? HTTPURLResponse)?.statusCode == 200
                done.signal()
            }.resume()
            done.wait()
            if ok { return }
            usleep(300_000)
        }
        throw LaunchError.failed("The editor took too long to start. See the log for details.")
    }

    func run(_ executable: String, _ arguments: [String]) throws {
        log("$ \(executable) \(arguments.joined(separator: " "))")
        let process = Process()
        process.executableURL = URL(fileURLWithPath: executable)
        process.arguments = arguments
        let handle = try appendHandle()
        process.standardOutput = handle
        process.standardError = handle
        try process.run()
        process.waitUntilExit()
        guard process.terminationStatus == 0 else {
            throw LaunchError.failed("Setup failed (\(URL(fileURLWithPath: executable).lastPathComponent) exited with \(process.terminationStatus)). Check your internet connection and see the log.")
        }
    }

    func freePort(preferred: Int) -> Int {
        func bind(_ port: Int) -> Int? {
            let fd = socket(AF_INET, SOCK_STREAM, 0)
            guard fd >= 0 else { return nil }
            defer { close(fd) }
            var address = sockaddr_in()
            address.sin_family = sa_family_t(AF_INET)
            address.sin_port = in_port_t(UInt16(port).bigEndian)
            address.sin_addr.s_addr = inet_addr("127.0.0.1")
            let bound = withUnsafePointer(to: &address) {
                $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { Darwin.bind(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) }
            }
            guard bound == 0 else { return nil }
            var length = socklen_t(MemoryLayout<sockaddr_in>.size)
            _ = withUnsafeMutablePointer(to: &address) {
                $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { getsockname(fd, $0, &length) }
            }
            return Int(UInt16(bigEndian: address.sin_port))
        }
        return bind(preferred) ?? bind(0) ?? preferred
    }

    // MARK: UI

    @objc func checkForUpdates() { Updater.checkNow() }

    func buildMenu() {
        let menu = NSMenu()
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "About Bounce", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(withTitle: "Check for Updates…", action: #selector(checkForUpdates), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Open Editor in Browser", action: #selector(openInBrowser), keyEquivalent: "")
        appMenu.addItem(withTitle: "Show Log", action: #selector(showLog), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Hide Bounce", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        appMenu.addItem(withTitle: "Quit Bounce", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        // The page does the work; these items forward to window.studio.command in the editor.
        let fileMenu = NSMenu(title: "File")
        fileMenu.addItem(withTitle: "New Project", action: #selector(newProject), keyEquivalent: "n")
        fileMenu.addItem(withTitle: "Open Project…", action: #selector(openProject), keyEquivalent: "o")
        fileMenu.addItem(.separator())
        fileMenu.addItem(withTitle: "Save", action: #selector(saveProject), keyEquivalent: "s")
        fileMenu.addItem(withTitle: "Save As…", action: #selector(saveProjectAs), keyEquivalent: "S")
        fileMenu.addItem(.separator())
        fileMenu.addItem(withTitle: "Export MP4…", action: #selector(exportVideo), keyEquivalent: "e")
        fileMenu.addItem(withTitle: "Show in Finder", action: #selector(showInFinder), keyEquivalent: "E")
        fileMenu.addItem(.separator())
        fileMenu.addItem(withTitle: "Close Window", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        // Text fields in the page (e.g. the export file name) need the standard Edit commands.
        let editMenu = NSMenu(title: "Edit")
        editMenu.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        editMenu.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "Z")
        editMenu.addItem(.separator())
        editMenu.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        let viewMenu = NSMenu(title: "View")
        viewMenu.addItem(withTitle: "Reload Editor", action: #selector(reloadEditor), keyEquivalent: "r")
        let windowMenu = NSMenu(title: "Window")
        windowMenu.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        windowMenu.addItem(withTitle: "Zoom", action: #selector(NSWindow.performZoom(_:)), keyEquivalent: "")
        for submenu in [appMenu, fileMenu, editMenu, viewMenu, windowMenu] {
            let item = NSMenuItem()
            item.submenu = submenu
            menu.addItem(item)
        }
        NSApp.mainMenu = menu
        NSApp.windowsMenu = windowMenu
    }

    func buildWindow() {
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 420, height: 170), styleMask: [.titled, .closable, .miniaturizable], backing: .buffered, defer: false)
        window.title = "Bounce"
        window.isReleasedWhenClosed = false
        // Dark, borderless-looking title bar that blends into the page's toolbar colour.
        window.appearance = NSAppearance(named: .darkAqua)
        window.titlebarAppearsTransparent = true
        window.titlebarSeparatorStyle = .none
        window.backgroundColor = NSColor(srgbRed: 0x18 / 255, green: 0x18 / 255, blue: 0x1b / 255, alpha: 1)
        let icon = NSImageView(image: NSApp.applicationIconImage)
        icon.imageScaling = .scaleProportionallyUpOrDown
        let title = NSTextField(labelWithString: "Bounce")
        title.font = .systemFont(ofSize: 17, weight: .semibold)
        statusLabel = NSTextField(labelWithString: "Preparing…")
        statusLabel.textColor = .secondaryLabelColor
        statusLabel.lineBreakMode = .byWordWrapping
        statusLabel.maximumNumberOfLines = 3
        statusLabel.preferredMaxLayoutWidth = 360
        spinner = NSProgressIndicator()
        spinner.style = .spinning
        spinner.controlSize = .small
        spinner.startAnimation(nil)
        let header = NSStackView(views: [icon, title])
        header.spacing = 10
        icon.widthAnchor.constraint(equalToConstant: 44).isActive = true
        icon.heightAnchor.constraint(equalToConstant: 44).isActive = true
        let status = NSStackView(views: [spinner, statusLabel])
        status.spacing = 8
        let stack = NSStackView(views: [header, status])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 18
        stack.edgeInsets = NSEdgeInsets(top: 22, left: 24, bottom: 22, right: 24)
        window.contentView = stack
        window.center()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func showEditor() {
        let configuration = WKWebViewConfiguration()
        configuration.mediaTypesRequiringUserActionForPlayback = []
        // The page switches to native behaviour (no text selection, link cursors or context menu) when it sees this.
        configuration.applicationNameForUserAgent = "BounceApp/1.0"
        let webView = WKWebView(frame: .zero, configuration: configuration)
        webView.underPageBackgroundColor = window.backgroundColor
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.isInspectable = true
        webView.load(URLRequest(url: editorURL))
        self.webView = webView
    }

    // Swap the loading view for the editor only once it has painted, so there is no white flash.
    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        guard window.contentView !== webView else { return }
        window.titleVisibility = .hidden
        window.styleMask.insert(.resizable)
        window.contentView = webView
        // The layout fits without scrolling down to this size.
        window.contentMinSize = NSSize(width: 1100, height: 700)
        let visible = (window.screen ?? NSScreen.main)?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let size = NSSize(width: max(1100, min(1440, visible.width - 40)), height: max(700, min(940, visible.height - 40)))
        window.setFrame(NSRect(x: visible.midX - size.width / 2, y: visible.midY - size.height / 2, width: size.width, height: size.height), display: true, animate: true)
        window.setFrameAutosaveName("Editor")
        window.makeKeyAndOrderFront(nil)
    }

    func setStatus(_ text: String) {
        log(text)
        DispatchQueue.main.async { self.statusLabel.stringValue = text }
    }

    func fail(_ message: String) {
        spinner.stopAnimation(nil)
        spinner.isHidden = true
        statusLabel.stringValue = message
        let alert = NSAlert()
        alert.alertStyle = .warning
        alert.messageText = ready ? "Bounce stopped" : "Bounce couldn't start"
        alert.informativeText = message
        alert.addButton(withTitle: "OK")
        alert.addButton(withTitle: "Show Log")
        if alert.runModal() == .alertSecondButtonReturn { showLog() }
    }

    // O_APPEND so the app and its child processes can share the log without overwriting each other.
    func appendHandle() throws -> FileHandle {
        let fd = open(logURL.path, O_WRONLY | O_APPEND | O_CREAT, 0o644)
        guard fd >= 0 else { throw LaunchError.failed("Could not open \(logURL.path)") }
        return FileHandle(fileDescriptor: fd, closeOnDealloc: true)
    }

    func log(_ line: String) {
        guard let handle = try? appendHandle() else { return }
        handle.write(Data("[\(Date())] \(line)\n".utf8))
    }

    @objc func openInBrowser() {
        if ready { NSWorkspace.shared.open(editorURL) }
    }

    // Brings the editor back (closing the window keeps the session) and runs a File command in the page.
    func runCommand(_ name: String) {
        guard let webView, window.contentView === webView else { return }
        window.makeKeyAndOrderFront(nil)
        webView.evaluateJavaScript("window.studio && window.studio.command('\(name)')")
    }

    @objc func newProject() { runCommand("new") }
    @objc func openProject() { runCommand("open") }
    @objc func saveProject() { runCommand("save") }
    @objc func saveProjectAs() { runCommand("saveAs") }
    @objc func exportVideo() { runCommand("export") }

    @objc func reloadEditor() {
        confirmLeaving(title: "Reload", doing: "reloading", stopsExport: false) { if $0 { self.webView?.reload() } }
    }

    // Asks the page what leaving would lose and, if anything, asks the user. proceed(false) cancels;
    // Save… also cancels and opens the page's save dialog (closing the window loses nothing, so it never asks).
    func confirmLeaving(title: String, doing: String, stopsExport: Bool, proceed: @escaping (Bool) -> Void) {
        guard ready, let webView, window.contentView === webView else { return proceed(true) }
        webView.callAsyncJavaScript("return window.studio && window.studio.leaveCheck ? await window.studio.leaveCheck() : null", arguments: [:], in: nil, in: .page) { result in
            let state = (try? result.get()) as? [String: Any]
            let unsaved = state?["unsaved"] as? Bool ?? false
            let exporting = stopsExport && (state?["exporting"] as? Bool ?? false)
            guard unsaved || exporting else { return proceed(true) }
            let exportNote = "The export that’s running will stop and its video won’t be saved."
            let alert = NSAlert()
            alert.alertStyle = .warning
            if unsaved {
                alert.messageText = "Save this project before \(doing)?"
                alert.informativeText = "It has changes that haven’t been saved. Its clip, background and settings will be lost." + (exporting ? " " + exportNote : "")
                alert.addButton(withTitle: "Save…")
                alert.addButton(withTitle: "Cancel")
                alert.addButton(withTitle: "Don’t Save").hasDestructiveAction = true
            } else {
                alert.messageText = "\(title) while exporting?"
                alert.informativeText = exportNote
                alert.addButton(withTitle: title).hasDestructiveAction = true
                alert.addButton(withTitle: "Cancel")
            }
            self.window.makeKeyAndOrderFront(nil)
            alert.beginSheetModal(for: self.window) { response in
                if unsaved && response == .alertFirstButtonReturn { self.runCommand("save") }
                proceed(response == (unsaved ? .alertThirdButtonReturn : .alertFirstButtonReturn))
            }
        }
    }

    // The open project's folder, or the library when it is unsaved.
    @objc func showInFinder() { runCommand("reveal") }

    @objc func showLog() {
        NSWorkspace.shared.activateFileViewerSelecting([logURL])
    }

    // MARK: Web view

    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.canChooseDirectories = false
        panel.beginSheetModal(for: window) { completionHandler($0 == .OK ? panel.urls : nil) }
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if navigationAction.shouldPerformDownload {
            decisionHandler(.download)
        } else if let url = navigationAction.request.url, url.scheme == "http" || url.scheme == "https",
                  url.host != "127.0.0.1" || url.port != port {
            // Only the editor belongs in this window; other links go to the default browser.
            NSWorkspace.shared.open(url)
            decisionHandler(.cancel)
        } else {
            decisionHandler(.allow)
        }
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationResponse: WKNavigationResponse, decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        let disposition = (navigationResponse.response as? HTTPURLResponse)?.value(forHTTPHeaderField: "Content-Disposition") ?? ""
        decisionHandler(navigationResponse.canShowMIMEType && !disposition.lowercased().hasPrefix("attachment") ? .allow : .download)
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        webView.reload()
    }

    // Like a browser: save to Downloads under the name chosen in the page, never overwriting.
    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String, completionHandler: @escaping (URL?) -> Void) {
        let folder = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask)[0]
        let name = URL(fileURLWithPath: suggestedFilename)
        let stem = name.deletingPathExtension().lastPathComponent
        let ext = name.pathExtension.isEmpty ? "" : "." + name.pathExtension
        var destination = folder.appendingPathComponent(stem + ext)
        var index = 2
        while FileManager.default.fileExists(atPath: destination.path) {
            destination = folder.appendingPathComponent("\(stem) \(index)\(ext)")
            index += 1
        }
        downloads[download] = destination
        completionHandler(destination)
    }

    func downloadDidFinish(_ download: WKDownload) {
        if let destination = downloads.removeValue(forKey: download) {
            log("Saved \(destination.path)")
            NSWorkspace.shared.activateFileViewerSelecting([destination])
        }
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        downloads.removeValue(forKey: download)
        log("Download failed: \(error.localizedDescription)")
        let alert = NSAlert(error: error)
        alert.beginSheetModal(for: window)
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
