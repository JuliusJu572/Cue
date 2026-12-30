import AppKit
import Darwin
import Foundation
import WebKit

private let descriptions = [
    "NO_DOCKER":"没有找到 Colima 或 Docker 命令行。请通过 Homebrew 安装 colima 和 docker。",
    "NO_PROFILE":"Cue 的专用环境未安装。请使用随附的安装说明恢复环境。",
    "BUSY":"8766 端口已被占用。请先退出旧版 Cue 或占用该端口的程序，再打开 Cue。",
    "NO_IMAGE":"当前版本的本机镜像缺失。请将配套的离线镜像载入 Cue 的专用环境。",
    "NO_DATA":"找不到原来的数据卷。为保护片库，本次没有新建空白数据库。",
    "ENGINE_FAILED":"专用 Docker 环境无法启动，请检查可用磁盘空间并重试。",
    "CONTAINER_FAILED":"影视库服务启动失败。请检查数据卷、密钥和镜像是否完整。",
    "NOT_READY":"未能在本机地址连接到 Cue，请关闭占用 8766 端口的程序并重试。",
    "STOP_FAILED":"未能确认专用环境已停止。可在终端运行 colima stop --profile cue 重新关闭。",
    "SHARED":"Cue 已关闭。专用环境中还有其他容器在运行，已为它们保留该环境。",
]

final class CueDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
    var window: NSWindow!
    var splash: LaunchView!
    private var web: CueWeb?
    private var process: Process?
    private var control: FileHandle?
    private var terminating = false
    private var detached = false
    private var ready = false
    private var errorMessage: String?
    private var sources: [DispatchSourceSignal] = []
    private var lockFD: Int32 = -1
    private let logs = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent("Library/Logs/Cue", isDirectory: true)

    private func buildMenus() {
        let main = NSMenu()
        func submenu(_ name: String) -> NSMenu {
            let item = NSMenuItem()
            main.addItem(item)
            let menu = NSMenu(title: name)
            item.submenu = menu
            return menu
        }
        let cue = submenu("Cue")
        cue.addItem(withTitle: "关于 Cue", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        cue.addItem(withTitle: "显示运行日志", action: #selector(openLogs), keyEquivalent: "").target = self
        cue.addItem(.separator())
        cue.addItem(withTitle: "隐藏 Cue", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        cue.addItem(withTitle: "退出 Cue", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        let file = submenu("文件")
        file.addItem(withTitle: "在浏览器打开当前页面", action: #selector(openBrowser), keyEquivalent: "o").target = self
        file.addItem(withTitle: "重新载入", action: #selector(refresh), keyEquivalent: "r").target = self
        file.addItem(.separator())
        file.addItem(withTitle: "关闭并退出", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "w")
        let edit = submenu("编辑")
        for (name, action, key) in [("撤销","undo:","z"), ("重做","redo:","Z"), ("剪切","cut:","x"),
                                   ("复制","copy:","c"), ("粘贴","paste:","v"), ("全选","selectAll:","a")] {
            edit.addItem(withTitle: name, action: Selector(action), keyEquivalent: key)
        }
        let win = submenu("窗口")
        win.addItem(withTitle: "最小化", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        win.addItem(withTitle: "缩放", action: #selector(NSWindow.performZoom(_:)), keyEquivalent: "")
        let fs = win.addItem(withTitle: "切换全屏", action: #selector(NSWindow.toggleFullScreen(_:)), keyEquivalent: "f")
        fs.keyEquivalentModifierMask = [.command,.control]
        NSApp.windowsMenu = win
        NSApp.mainMenu = main
    }

    @objc private func openLogs() { NSWorkspace.shared.open(logs) }

    @objc private func refresh() {
        guard ready, !terminating, let view = web?.view else { return }
        if isLocal(view.url) { view.reload() } else { view.load(URLRequest(url: libraryURL)) }
    }

    @objc private func openBrowser() {
        if ready, !terminating, let url = web?.view?.url, isLocal(url), url.path == "/" {
            NSWorkspace.shared.open(url)
        }
    }

    private func acquire() -> Bool {
        let folder = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/Cue")
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true,
                                                  attributes: [.posixPermissions: 0o700])
        lockFD = open(folder.appendingPathComponent("window.lock").path, O_CREAT|O_RDWR|O_CLOEXEC|O_NOFOLLOW, 0o600)
        return lockFD >= 0 && flock(lockFD, LOCK_EX|LOCK_NB) == 0
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        guard acquire() else {
            if let id = Bundle.main.bundleIdentifier, let other = NSRunningApplication
                .runningApplications(withBundleIdentifier: id).first(where: { $0.processIdentifier != getpid() }) {
                other.activate(options: [])
            } else {
                showMessage("无法锁定本机运行目录，请检查 Cue 的应用程序支持目录。")
            }
            NSApp.terminate(nil)
            return
        }
        signal(SIGPIPE, SIG_IGN)
        for sig in [SIGTERM,SIGINT,SIGHUP] {
            signal(sig, SIG_IGN)
            let source = DispatchSource.makeSignalSource(signal: sig, queue: .main)
            source.setEventHandler { NSApp.terminate(nil) }
            source.resume()
            sources.append(source)
        }
        buildMenus()
        let size = NSScreen.main?.visibleFrame.size ?? NSSize(width: 1366, height: 900)
        let frame = NSRect(x: 0, y: 0, width: min(1260, size.width - 52), height: min(850, size.height - 44))
        window = NSWindow(contentRect: frame, styleMask: [.titled,.closable,.miniaturizable,.resizable,.fullSizeContentView],
                          backing: .buffered, defer: false)
        window.title = "Cue"
        window.delegate = self
        window.identifier = .init("main")
        window.minSize = NSSize(width: 830, height: 560)
        window.isReleasedWhenClosed = false
        window.isRestorable = false
        window.titleVisibility = .hidden
        window.titlebarAppearsTransparent = true
        window.appearance = NSAppearance(named: .darkAqua)
        window.backgroundColor = NSColor(white: 0.06, alpha: 1)
        window.center()
        window.setFrameAutosaveName("CueMovieWindow")
        splash = LaunchView(frame: window.contentView!.bounds)
        window.contentView!.addSubview(splash)
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        runEngine()
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        if window?.isMiniaturized == true { window.deminiaturize(nil) }
        window?.makeKeyAndOrderFront(nil)
        return true
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        NSApp.terminate(nil)
        return false
    }

    private func runEngine() {
        guard let script = Bundle.main.url(forResource: "runtime", withExtension: "sh") else {
            showMessage("启动组件缺失，请重新安装 Cue。")
            NSApp.terminate(nil)
            return
        }
        let task = Process()
        let output = Pipe()
        let input = Pipe()
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        task.environment = [
            "HOME":home, "USER":NSUserName(), "LOGNAME":NSUserName(), "LANG":"en_US.UTF-8",
            "LC_CTYPE":"UTF-8", "PATH":"/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            "TMPDIR":NSTemporaryDirectory(), "TZ":TimeZone.current.identifier
        ]
        task.executableURL = URL(fileURLWithPath: "/bin/zsh")
        task.currentDirectoryURL = URL(fileURLWithPath: "/")
        task.arguments = ["-f",script.path]
        task.standardInput = input
        task.standardOutput = output
        task.standardError = FileHandle.nullDevice
        do { try task.run() } catch {
            showMessage("无法启动随附的本机运行组件。")
            NSApp.terminate(nil)
            return
        }
        control = input.fileHandleForWriting
        process = task
        // Drain complete status lines outside the main thread. This reader
        // blocks while Cue is open and has no periodic Docker polling.
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            var pending = Data()
            while true {
                let part = output.fileHandleForReading.availableData
                if part.isEmpty { break }
                pending.append(part)
                while let end = pending.firstIndex(of: 10) {
                    let line = String(decoding: pending[..<end], as: UTF8.self)
                    pending.removeSubrange(...end)
                    DispatchQueue.main.async { [weak self] in self?.event(line) }
                }
            }
            task.waitUntilExit()
            let result = task.terminationStatus
            DispatchQueue.main.async { [weak self] in self?.completed(result) }
        }
    }

    private func event(_ line: String) {
        if let description = descriptions[line] {
            errorMessage = description
            return
        }
        if line == "RELEASING" {
            splash.status.stringValue = "正在释放 Docker 资源…"
            return
        }
        if line == "STOPPING" {
            splash.status.stringValue = "正在关闭影视库…"
            return
        }
        guard !terminating else { return }
        switch line {
        case "ENGINE":
            splash.status.stringValue = "正在启动专用 Docker 环境…"
        case "CONTAINER":
            splash.status.stringValue = "正在连接本机片库…"
            prepareWeb()
        case "LIBRARY":
            splash.status.stringValue = "正在读取片库和播放记录…"
        case "READY":
            ready = true
            prepareWeb()
            web?.view.load(URLRequest(url: libraryURL))
        default: break
        }
    }

    private func prepareWeb() {
        guard web == nil, !terminating else { return }
        let content = window.contentView!
        let loaded = CueWeb(window: window, frame: content.bounds)
        web = loaded
        content.addSubview(loaded.view, positioned: .below, relativeTo: splash)
        loaded.onLoad = { [weak self] in
            guard let self, !self.terminating else { return }
            self.splash.spinner.stopAnimation(nil)
            self.splash.isHidden = true
            self.window.makeFirstResponder(self.web?.view)
        }
        loaded.onFailure = { [weak self] in
            guard let self, !self.terminating else { return }
            self.showMessage("无法载入本机影视库。请退出后重新打开 Cue。")
            NSApp.terminate(nil)
        }
    }

    private func showMessage(_ text: String) {
        let alert = NSAlert()
        alert.messageText = "Cue"
        alert.informativeText = text
        alert.addButton(withTitle: "好")
        alert.addButton(withTitle: "查看日志")
        if alert.runModal() == .alertSecondButtonReturn { openLogs() }
    }

    private func completed(_ code: Int32) {
        process = nil
        control = nil
        if let message = errorMessage { showMessage(message) }
        else if code != 0 || !terminating { showMessage("运行组件意外结束，请检查运行日志。") }
        if terminating { NSApp.reply(toApplicationShouldTerminate: true) }
        else { NSApp.terminate(nil) }
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard process != nil else { return .terminateNow }
        if terminating { return .terminateLater }
        terminating = true
        splash.quit.isHidden = true
        splash.status.stringValue = ready ? "正在保存播放进度…" : "正在取消启动并关闭专用环境…"
        splash.spinner.startAnimation(nil)
        splash.isHidden = false
        // Return to the AppKit run loop before sending the termination reply.
        DispatchQueue.main.async { [weak self] in self?.saveAndStop() }
        return .terminateLater
    }

    private func saveAndStop() {
        guard ready, let w = web else { disconnect(); return }
        w.closing = true
        w.view.callAsyncJavaScript("return await window.cuePrepareToQuit?.()", arguments: [:],
                                   in: nil, in: .page) { [weak self] _ in self?.disconnect() }
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.8) { [weak self] in self?.disconnect() }
    }

    private func disconnect() {
        guard !detached else { return }
        detached = true
        web?.detach()
        web = nil
        splash.status.stringValue = "正在关闭影视库…"
        try? control?.close()
        control = nil
    }
}

let application = NSApplication.shared
let delegate = CueDelegate()
application.setActivationPolicy(.regular)
application.delegate = delegate
application.run()
