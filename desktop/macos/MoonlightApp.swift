import Cocoa
import WebKit

final class MoonlightAppDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate, WKScriptMessageHandler {
    private var window: NSWindow!
    private var webView: WKWebView!
    private var daemonURL: URL!
    private var repoPath: String!
    private var zoomFactor: CGFloat = 1.0
    private var activeDownloads: [WKDownload: URL] = [:]

    func applicationDidFinishLaunching(_ notification: Notification) {
        let info = Bundle.main.infoDictionary
        let urlString = (info?["MoonlightDaemonURL"] as? String) ?? "http://127.0.0.1:4800"
        daemonURL = URL(string: urlString) ?? URL(string: "http://127.0.0.1:4800")!
        repoPath = (info?["MoonlightRepoPath"] as? String) ?? "/Users/chenxiang/Downloads/Git/moonlight"

        NSApp.appearance = NSAppearance(named: .darkAqua)
        setupMainMenu()
        setupWindow()
        loadSplashScreen(statusText: "Connecting to local Moonlight Daemon...")
        bootstrapDaemonAndLoad()
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if !flag {
            window.makeKeyAndOrderFront(self)
        }
        return true
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        return false
    }

    // MARK: - Window & WebView Setup

    private func setupWindow() {
        let contentRect = NSRect(x: 0, y: 0, width: 1440, height: 920)
        window = NSWindow(
            contentRect: contentRect,
            styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
            backing: .buffered,
            defer: false
        )
        window.title = "Moonlight"
        window.titlebarAppearsTransparent = true
        window.titleVisibility = .hidden
        window.isMovableByWindowBackground = true
        window.backgroundColor = NSColor(calibratedRed: 0.039, green: 0.051, blue: 0.078, alpha: 1.0)
        window.minSize = NSSize(width: 980, height: 640)
        window.center()
        window.setFrameAutosaveName("MoonlightMainWindow")

        let config = WKWebViewConfiguration()
        config.websiteDataStore = .default()
        config.preferences.setValue(true, forKey: "developerExtrasEnabled")
        config.mediaTypesRequiringUserActionForPlayback = []

        let userContent = WKUserContentController()
        userContent.add(self, name: "moonlightDesktop")
        let bridgeJS = """
        (function() {
          if (window.__moonlightDesktop) return;
          const pending = new Map();
          let seq = 0;
          window.__moonlightDesktopResolve = function(reqId, payload) {
            const fn = pending.get(reqId);
            if (fn) {
              pending.delete(reqId);
              fn(payload);
            }
          };
          window.__moonlightDesktop = {
            isDesktopApp: true,
            pickFolder: function(initialPath) {
              return new Promise(function(resolve) {
                const reqId = 'ml_pick_' + (++seq);
                pending.set(reqId, resolve);
                try {
                  window.webkit.messageHandlers.moonlightDesktop.postMessage({
                    action: 'pickFolder',
                    reqId: reqId,
                    initialPath: initialPath || ''
                  });
                } catch (e) {
                  pending.delete(reqId);
                  resolve({ ok: false, cancelled: false, error: String(e) });
                }
              });
            },
            setTheme: function(mode, bgHex) {
              try {
                window.webkit.messageHandlers.moonlightDesktop.postMessage({
                  action: 'setTheme',
                  mode: mode || 'dark',
                  bgHex: bgHex || ''
                });
              } catch (e) {}
            },
            startWindowDrag: function() {
              try {
                window.webkit.messageHandlers.moonlightDesktop.postMessage({
                  action: 'startWindowDrag'
                });
              } catch (e) {}
            },
            toggleZoom: function() {
              try {
                window.webkit.messageHandlers.moonlightDesktop.postMessage({
                  action: 'toggleZoom'
                });
              } catch (e) {}
            }
          };
        })();
        """
        userContent.addUserScript(
            WKUserScript(source: bridgeJS, injectionTime: .atDocumentStart, forMainFrameOnly: true)
        )
        config.userContentController = userContent

        webView = WKWebView(frame: window.contentView!.bounds, configuration: config)
        webView.autoresizingMask = [.width, .height]
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.allowsBackForwardNavigationGestures = true
        webView.setValue(false, forKey: "drawsBackground")
        if #available(macOS 13.3, *) {
            webView.isInspectable = true
        }

        window.contentView?.addSubview(webView)
        window.makeKeyAndOrderFront(self)
        NSApp.activate(ignoringOtherApps: true)
    }

    // MARK: - Native Menu Bar

    private func setupMainMenu() {
        let mainMenu = NSMenu()

        // 1. Moonlight App Menu
        let appMenuItem = NSMenuItem()
        mainMenu.addItem(appMenuItem)
        let appMenu = NSMenu()
        appMenuItem.submenu = appMenu

        appMenu.addItem(
            withTitle: "About Moonlight",
            action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)),
            keyEquivalent: ""
        )
        appMenu.addItem(NSMenuItem.separator())

        let restartItem = NSMenuItem(
            title: "Restart Local Daemon",
            action: #selector(restartDaemonAction),
            keyEquivalent: "R"
        )
        restartItem.keyEquivalentModifierMask = [.command, .shift]
        appMenu.addItem(restartItem)

        let openBrowserItem = NSMenuItem(
            title: "Open in Default Browser",
            action: #selector(openInBrowserAction),
            keyEquivalent: "O"
        )
        openBrowserItem.keyEquivalentModifierMask = [.command, .shift]
        appMenu.addItem(openBrowserItem)

        let openLogsItem = NSMenuItem(
            title: "Open Daemon Logs Folder",
            action: #selector(openLogsFolderAction),
            keyEquivalent: ""
        )
        appMenu.addItem(openLogsItem)

        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(
            withTitle: "Hide Moonlight",
            action: #selector(NSApplication.hide(_:)),
            keyEquivalent: "h"
        )
        let hideOthers = NSMenuItem(
            title: "Hide Others",
            action: #selector(NSApplication.hideOtherApplications(_:)),
            keyEquivalent: "h"
        )
        hideOthers.keyEquivalentModifierMask = [.command, .option]
        appMenu.addItem(hideOthers)
        appMenu.addItem(
            withTitle: "Show All",
            action: #selector(NSApplication.unhideAllApplications(_:)),
            keyEquivalent: ""
        )
        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(
            withTitle: "Quit Moonlight",
            action: #selector(NSApplication.terminate(_:)),
            keyEquivalent: "q"
        )

        // 1b. File Menu (New Session Cmd+N, Open Workspace Folder Cmd+O)
        let fileMenuItem = NSMenuItem()
        mainMenu.addItem(fileMenuItem)
        let fileMenu = NSMenu(title: "File")
        fileMenuItem.submenu = fileMenu
        fileMenu.addItem(
            withTitle: "New Session...",
            action: #selector(newSessionAction),
            keyEquivalent: "n"
        )
        fileMenu.addItem(
            withTitle: "Open Workspace Folder...",
            action: #selector(openWorkspaceFolderAction),
            keyEquivalent: "o"
        )

        // 2. Edit Menu (essential for Cmd+C / Cmd+V / Cmd+A / Cmd+Z in WKWebView)
        let editMenuItem = NSMenuItem()
        mainMenu.addItem(editMenuItem)
        let editMenu = NSMenu(title: "Edit")
        editMenuItem.submenu = editMenu
        editMenu.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        let redoItem = NSMenuItem(title: "Redo", action: Selector(("redo:")), keyEquivalent: "Z")
        redoItem.keyEquivalentModifierMask = [.command, .shift]
        editMenu.addItem(redoItem)
        editMenu.addItem(NSMenuItem.separator())
        editMenu.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")

        // 3. View Menu
        let viewMenuItem = NSMenuItem()
        mainMenu.addItem(viewMenuItem)
        let viewMenu = NSMenu(title: "View")
        viewMenuItem.submenu = viewMenu
        viewMenu.addItem(withTitle: "Reload", action: #selector(reloadAction), keyEquivalent: "r")
        viewMenu.addItem(NSMenuItem.separator())
        viewMenu.addItem(withTitle: "Zoom In", action: #selector(zoomInAction), keyEquivalent: "+")
        viewMenu.addItem(withTitle: "Zoom Out", action: #selector(zoomOutAction), keyEquivalent: "-")
        viewMenu.addItem(withTitle: "Actual Size", action: #selector(zoomResetAction), keyEquivalent: "0")
        viewMenu.addItem(NSMenuItem.separator())
        let fullScreen = NSMenuItem(
            title: "Toggle Full Screen",
            action: #selector(NSWindow.toggleFullScreen(_:)),
            keyEquivalent: "f"
        )
        fullScreen.keyEquivalentModifierMask = [.control, .command]
        viewMenu.addItem(fullScreen)

        // 4. Window Menu
        let windowMenuItem = NSMenuItem()
        mainMenu.addItem(windowMenuItem)
        let windowMenu = NSMenu(title: "Window")
        windowMenuItem.submenu = windowMenu
        windowMenu.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        windowMenu.addItem(withTitle: "Zoom", action: #selector(NSWindow.performZoom(_:)), keyEquivalent: "")
        windowMenu.addItem(NSMenuItem.separator())
        windowMenu.addItem(
            withTitle: "Bring All to Front",
            action: #selector(NSApplication.arrangeInFront(_:)),
            keyEquivalent: ""
        )
        NSApp.windowsMenu = windowMenu

        NSApp.mainMenu = mainMenu
    }

    // MARK: - Daemon Lifecycle

    private func healthURL() -> URL {
        return daemonURL.appendingPathComponent("health")
    }

    private func checkDaemonHealth(completion: @escaping (Bool) -> Void) {
        var req = URLRequest(url: healthURL())
        req.timeoutInterval = 1.5
        URLSession.shared.dataTask(with: req) { _, resp, err in
            if err == nil, let http = resp as? HTTPURLResponse, http.statusCode == 200 {
                completion(true)
            } else {
                completion(false)
            }
        }.resume()
    }

    private func runMoonlightCLI(_ args: [String]) {
        let moonlightBin = "\(repoPath!)/.venv/bin/moonlight"
        guard FileManager.default.isExecutableFile(atPath: moonlightBin) else { return }
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: moonlightBin)
        proc.arguments = args
        proc.currentDirectoryURL = URL(fileURLWithPath: repoPath)
        proc.standardInput = FileHandle.nullDevice
        proc.standardOutput = FileHandle.nullDevice
        proc.standardError = FileHandle.nullDevice
        try? proc.run()
    }

    private func loadDaemonFresh() {
        var req = URLRequest(
            url: self.daemonURL,
            cachePolicy: .reloadIgnoringLocalAndRemoteCacheData,
            timeoutInterval: 15
        )
        req.setValue("no-cache", forHTTPHeaderField: "Cache-Control")
        self.webView.load(req)
    }

    private func bootstrapDaemonAndLoad() {
        checkDaemonHealth { [weak self] healthy in
            guard let self = self else { return }
            if healthy {
                DispatchQueue.main.async {
                    self.loadDaemonFresh()
                }
                return
            }

            DispatchQueue.main.async {
                self.loadSplashScreen(statusText: "Starting local Moonlight Daemon (:4800)...")
            }
            self.runMoonlightCLI(["daemon", "start"])
            self.pollUntilReady(attemptsRemaining: 50)
        }
    }

    private func pollUntilReady(attemptsRemaining: Int) {
        if attemptsRemaining <= 0 {
            DispatchQueue.main.async {
                self.loadSplashScreen(
                    statusText: "Unable to reach Moonlight Daemon (\(self.daemonURL.absoluteString)). Try Moonlight → Restart Local Daemon.",
                    showError: true
                )
            }
            return
        }
        DispatchQueue.global().asyncAfter(deadline: .now() + 0.35) { [weak self] in
            guard let self = self else { return }
            self.checkDaemonHealth { healthy in
                if healthy {
                    DispatchQueue.main.async {
                        self.loadDaemonFresh()
                    }
                } else {
                    self.pollUntilReady(attemptsRemaining: attemptsRemaining - 1)
                }
            }
        }
    }

    private func loadSplashScreen(statusText: String, showError: Bool = false) {
        let accent = showError ? "#f43f5e" : "#6366f1"
        let spinner = showError
            ? ""
            : "<div class=\"spinner\"></div>"
        let html = """
        <!doctype html>
        <html>
        <head>
        <meta charset="utf-8" />
        <style>
          html, body {
            margin: 0; padding: 0; width: 100%; height: 100%;
            background: radial-gradient(circle at 50% 35%, #121829 0%, #090b10 70%);
            color: #e2e8f0;
            font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", sans-serif;
            display: flex; align-items: center; justify-content: center;
          }
          .card { text-align: center; max-width: 440px; padding: 32px; }
          .title { font-size: 26px; font-weight: 600; letter-spacing: -0.02em; margin-bottom: 10px; }
          .sub { font-size: 13px; color: #94a3b8; line-height: 1.6; }
          .spinner {
            width: 28px; height: 28px; margin: 22px auto 0;
            border: 2.5px solid rgba(148,163,184,0.2);
            border-top-color: \(accent);
            border-radius: 50%;
            animation: spin 0.8s linear infinite;
          }
          @keyframes spin { to { transform: rotate(360deg); } }
        </style>
        </head>
        <body>
          <div class="card">
            <div class="title">Moonlight</div>
            <div class="sub">\(statusText)</div>
            \(spinner)
          </div>
        </body>
        </html>
        """
        webView.loadHTMLString(html, baseURL: nil)
    }

    // MARK: - Menu Actions

    @objc private func reloadAction() {
        if webView.url?.host == nil {
            bootstrapDaemonAndLoad()
        } else {
            webView.reloadFromOrigin()
        }
    }

    @objc private func restartDaemonAction() {
        loadSplashScreen(statusText: "Restarting Moonlight Daemon...")
        DispatchQueue.global().async { [weak self] in
            guard let self = self else { return }
            self.runMoonlightCLI(["daemon", "stop"])
            Thread.sleep(forTimeInterval: 1.0)
            self.runMoonlightCLI(["daemon", "start"])
            self.pollUntilReady(attemptsRemaining: 50)
        }
    }

    @objc private func openInBrowserAction() {
        NSWorkspace.shared.open(webView.url ?? daemonURL)
    }

    @objc private func openLogsFolderAction() {
        let logsURL = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".moonlight/logs")
        NSWorkspace.shared.open(logsURL)
    }

    @objc private func newSessionAction() {
        let js = "window.dispatchEvent(new CustomEvent('moonlight:new-session-modal'));"
        DispatchQueue.main.async { [weak self] in
            self?.webView.evaluateJavaScript(js, completionHandler: nil)
        }
    }

    @objc private func openWorkspaceFolderAction() {
        presentWorkspaceFolderPanel(initialPath: nil) { [weak self] selectedPath in
            guard let self = self, let path = selectedPath else { return }
            self.dispatchWorkspaceSelectedEvent(path: path)
        }
    }

    private func presentWorkspaceFolderPanel(initialPath: String?, completion: @escaping (String?) -> Void) {
        DispatchQueue.main.async { [weak self] in
            guard let self = self else {
                completion(nil)
                return
            }
            let panel = NSOpenPanel()
            panel.canChooseFiles = false
            panel.canChooseDirectories = true
            panel.allowsMultipleSelection = false
            panel.canCreateDirectories = true
            panel.prompt = "Open Workspace"
            panel.message = "Choose a project folder as your Moonlight workspace"
            if let raw = initialPath, !raw.isEmpty {
                let expanded = (raw as NSString).expandingTildeInPath
                var isDir: ObjCBool = false
                if FileManager.default.fileExists(atPath: expanded, isDirectory: &isDir), isDir.boolValue {
                    panel.directoryURL = URL(fileURLWithPath: expanded, isDirectory: true)
                }
            }
            panel.beginSheetModal(for: self.window) { response in
                if response == .OK, let url = panel.url {
                    completion(url.path)
                } else {
                    completion(nil)
                }
            }
        }
    }

    private func colorFromHex(_ hex: String) -> NSColor? {
        let trimmed = hex.trimmingCharacters(in: CharacterSet(charactersIn: "# \t\n"))
        guard trimmed.count == 6, let rgb = UInt64(trimmed, radix: 16) else {
            return nil
        }
        let r = CGFloat((rgb >> 16) & 0xFF) / 255.0
        let g = CGFloat((rgb >> 8) & 0xFF) / 255.0
        let b = CGFloat(rgb & 0xFF) / 255.0
        return NSColor(calibratedRed: r, green: g, blue: b, alpha: 1.0)
    }

    private func jsonStringLiteral(_ value: Any) -> String {
        guard let data = try? JSONSerialization.data(withJSONObject: value, options: []),
              let str = String(data: data, encoding: .utf8) else {
            return "{}"
        }
        return str
    }

    private func dispatchWorkspaceSelectedEvent(path: String) {
        let detailJSON = jsonStringLiteral(["path": path])
        let js = "window.dispatchEvent(new CustomEvent('moonlight:workspace-selected', { detail: \(detailJSON) }));"
        DispatchQueue.main.async { [weak self] in
            self?.webView.evaluateJavaScript(js, completionHandler: nil)
        }
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.name == "moonlightDesktop",
              let body = message.body as? [String: Any],
              let action = body["action"] as? String else {
            return
        }
        if action == "startWindowDrag" {
            DispatchQueue.main.async { [weak self] in
                guard let self = self, let event = NSApp.currentEvent else { return }
                self.window.performDrag(with: event)
            }
            return
        }
        if action == "toggleZoom" {
            DispatchQueue.main.async { [weak self] in
                self?.window.performZoom(nil)
            }
            return
        }
        if action == "setTheme" {
            let mode = (body["mode"] as? String) ?? "dark"
            let bgHex = (body["bgHex"] as? String) ?? ""
            DispatchQueue.main.async { [weak self] in
                guard let self = self else { return }
                let targetAppearance = NSAppearance(named: mode == "light" ? .aqua : .darkAqua)
                NSApp.appearance = targetAppearance
                self.window.appearance = targetAppearance
                if let parsedColor = self.colorFromHex(bgHex) {
                    self.window.backgroundColor = parsedColor
                } else {
                    self.window.backgroundColor = mode == "light"
                        ? NSColor(calibratedRed: 0.969, green: 0.961, blue: 0.941, alpha: 1.0)
                        : NSColor(calibratedRed: 0.039, green: 0.051, blue: 0.078, alpha: 1.0)
                }
            }
            return
        }
        if action == "pickFolder" {
            let reqId = (body["reqId"] as? String) ?? ""
            let initialPath = body["initialPath"] as? String
            presentWorkspaceFolderPanel(initialPath: initialPath) { [weak self] selectedPath in
                guard let self = self else { return }
                let payload: [String: Any]
                if let path = selectedPath {
                    payload = ["ok": true, "cancelled": false, "path": path]
                } else {
                    payload = ["ok": false, "cancelled": true]
                }
                let reqJSON = self.jsonStringLiteral([reqId])
                let payloadJSON = self.jsonStringLiteral(payload)
                let js = "window.__moonlightDesktopResolve && window.__moonlightDesktopResolve((\(reqJSON))[0], \(payloadJSON));"
                DispatchQueue.main.async {
                    self.webView.evaluateJavaScript(js, completionHandler: nil)
                }
            }
        }
    }

    @objc private func zoomInAction() {
        zoomFactor = min(2.0, zoomFactor + 0.1)
        webView.pageZoom = zoomFactor
    }

    @objc private func zoomOutAction() {
        zoomFactor = max(0.6, zoomFactor - 0.1)
        webView.pageZoom = zoomFactor
    }

    @objc private func zoomResetAction() {
        zoomFactor = 1.0
        webView.pageZoom = 1.0
    }

    // MARK: - WKUIDelegate (Open Panels, target=_blank, JS Dialogs)

    func webView(
        _ webView: WKWebView,
        runOpenPanelWith parameters: WKOpenPanelParameters,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping ([URL]?) -> Void
    ) {
        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = parameters.allowsDirectories
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.beginSheetModal(for: window) { response in
            completionHandler(response == .OK ? panel.urls : nil)
        }
    }

    func webView(
        _ webView: WKWebView,
        createWebViewWith configuration: WKWebViewConfiguration,
        for navigationAction: WKNavigationAction,
        windowFeatures: WKWindowFeatures
    ) -> WKWebView? {
        if let url = navigationAction.request.url {
            NSWorkspace.shared.open(url)
        }
        return nil
    }

    func webView(
        _ webView: WKWebView,
        runJavaScriptAlertPanelWithMessage message: String,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping () -> Void
    ) {
        let alert = NSAlert()
        alert.messageText = "Moonlight"
        alert.informativeText = message
        alert.addButton(withTitle: "OK")
        alert.beginSheetModal(for: window) { _ in completionHandler() }
    }

    func webView(
        _ webView: WKWebView,
        runJavaScriptConfirmPanelWithMessage message: String,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping (Bool) -> Void
    ) {
        let alert = NSAlert()
        alert.messageText = "Moonlight"
        alert.informativeText = message
        alert.addButton(withTitle: "OK")
        alert.addButton(withTitle: "Cancel")
        alert.beginSheetModal(for: window) { resp in
            completionHandler(resp == .alertFirstButtonReturn)
        }
    }

    @available(macOS 12.0, *)
    func webView(
        _ webView: WKWebView,
        requestMediaCapturePermissionFor origin: WKSecurityOrigin,
        initiatedByFrame frame: WKFrameInfo,
        type: WKMediaCaptureType,
        decisionHandler: @escaping (WKPermissionDecision) -> Void
    ) {
        if (origin.host == "127.0.0.1" || origin.host == "localhost") && type == .microphone {
            decisionHandler(.grant)
        } else {
            decisionHandler(.prompt)
        }
    }

    // MARK: - WKNavigationDelegate & WKDownloadDelegate

    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationAction: WKNavigationAction,
        decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
    ) {
        if navigationAction.shouldPerformDownload {
            decisionHandler(.download)
            return
        }
        if let url = navigationAction.request.url,
           let host = url.host,
           host != "127.0.0.1",
           host != "localhost",
           (url.scheme == "http" || url.scheme == "https") {
            NSWorkspace.shared.open(url)
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }

    func webView(
        _ webView: WKWebView,
        navigationAction: WKNavigationAction,
        didBecome download: WKDownload
    ) {
        download.delegate = self
    }

    func webView(
        _ webView: WKWebView,
        navigationResponse: WKNavigationResponse,
        didBecome download: WKDownload
    ) {
        download.delegate = self
    }

    func download(
        _ download: WKDownload,
        decideDestinationUsing response: URLResponse,
        suggestedFilename: String,
        completionHandler: @escaping (URL?) -> Void
    ) {
        let downloadsDir = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask).first
            ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Downloads")
        var dest = downloadsDir.appendingPathComponent(suggestedFilename)
        let base = dest.deletingPathExtension().lastPathComponent
        let ext = dest.pathExtension
        var idx = 1
        while FileManager.default.fileExists(atPath: dest.path) {
            let name = ext.isEmpty ? "\(base)_\(idx)" : "\(base)_\(idx).\(ext)"
            dest = downloadsDir.appendingPathComponent(name)
            idx += 1
        }
        activeDownloads[download] = dest
        completionHandler(dest)
    }

    func downloadDidFinish(_ download: WKDownload) {
        if let dest = activeDownloads.removeValue(forKey: download) {
            NSWorkspace.shared.activateFileViewerSelecting([dest])
        }
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        activeDownloads.removeValue(forKey: download)
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.regular)
let delegate = MoonlightAppDelegate()
app.delegate = delegate
app.run()
