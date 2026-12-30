import AppKit
import WebKit

let cueOrigin = URL(string: "http://127.0.0.1:8766/")!
let libraryURL = URL(string: "#library/movie", relativeTo: cueOrigin)!.absoluteURL

func isLocal(_ url: URL?) -> Bool {
    guard let u = url else { return false }
    return u.scheme == "http" && u.host == "127.0.0.1" && u.port == 8766 &&
        u.user == nil && u.password == nil
}

final class LaunchView: NSView {
    let status = NSTextField(labelWithString: "正在准备影视库…")
    let spinner = NSProgressIndicator()
    let quit = NSButton(title: "退出 Cue", target: nil, action: #selector(NSApplication.terminate(_:)))
    let stack = NSStackView()

    override var mouseDownCanMoveWindow: Bool { true }

    override init(frame: NSRect) {
        super.init(frame: frame)
        autoresizingMask = [.width, .height]
        stack.orientation = .vertical
        stack.spacing = 14
        stack.alignment = .centerX
        let mark = NSImageView(image: NSApp.applicationIconImage)
        mark.imageScaling = .scaleProportionallyUpOrDown
        mark.widthAnchor.constraint(equalToConstant: 96).isActive = true
        mark.heightAnchor.constraint(equalToConstant: 96).isActive = true
        let title = NSTextField(labelWithString: "Cue")
        title.font = .systemFont(ofSize: 28, weight: .semibold)
        title.textColor = .white
        spinner.style = .spinning
        spinner.controlSize = .small
        spinner.startAnimation(nil)
        status.font = .systemFont(ofSize: 14, weight: .regular)
        status.textColor = .secondaryLabelColor
        let row = NSStackView(views: [spinner, status])
        row.spacing = 8
        quit.bezelStyle = .rounded
        quit.toolTip = "停止本次启动并关闭专用 Docker 环境"
        stack.addArrangedSubview(mark)
        stack.addArrangedSubview(title)
        stack.addArrangedSubview(row)
        stack.addArrangedSubview(quit)
        stack.setCustomSpacing(2, after: mark)
        stack.setCustomSpacing(24, after: row)
        addSubview(stack)
        stack.translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([
            stack.centerXAnchor.constraint(equalTo: centerXAnchor),
            stack.centerYAnchor.constraint(equalTo: centerYAnchor)
        ])
    }

    required init?(coder: NSCoder) { fatalError() }

    override func draw(_ dirtyRect: NSRect) {
        let dark = NSColor(srgbRed: 0.046, green: 0.046, blue: 0.055, alpha: 1)
        let glow = NSColor(srgbRed: 0.18, green: 0.15, blue: 0.13, alpha: 1)
        NSGradient(starting: glow, ending: dark)?.draw(in: bounds, relativeCenterPosition: NSPoint(x: 0, y: 0.22))
    }
}

// The quit control lives in the original Cue header, only in the native window.
// Its isolated JS world is inaccessible to page scripts and untrusted frames.
let windowControls = #"""
(() => {
  if (location.origin !== 'http://127.0.0.1:8766' || location.pathname !== '/') return;
  const actions = document.querySelector('.topbar-actions');
  if (!actions || actions.querySelector('#cue-native-exit')) return;
  const css = document.createElement('style');
  css.textContent = '.topbar-inner{padding-top:22px!important;height:78px!important}' +
    '#cue-native-exit:hover{color:#fff;background:rgba(255,255,255,.12)}' +
    '#cue-native-exit svg{width:14px;height:14px}' +
    '.drawer-head,.dialog-head{scroll-margin-top:24px}';
  document.head.append(css);
  const exit = document.createElement('button');
  exit.className = 'top-link';
  exit.id = 'cue-native-exit';
  exit.type = 'button';
  exit.title = '关闭 Cue 和专用 Docker 环境 (⌘Q)';
  exit.innerHTML = '<svg aria-hidden="true" viewBox="0 0 24 24" stroke="currentColor" fill="none" stroke-width="1.8" stroke-linecap="round"><path d="M12 3v9m-5.6-6a9 9 0 1 0 11.2 0"/></svg>退出 Cue';
  exit.addEventListener("click", event => {
    if (event.isTrusted) window.webkit.messageHandlers.cueExit.postMessage('quit');
  });
  actions.append(exit);
  // Arm one client hand-off only from a real click in the destination sheet.
  document.addEventListener("click", event => {
    if (event.isTrusted && event.target.closest('[data-target-action="quark"]')) {
      window.webkit.messageHandlers.cueExit.postMessage('authorizeQuark');
    }
  }, true);
})();
"""#

final class CueWeb: NSObject, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate,
                     WKScriptMessageHandler, WKScriptMessageHandlerWithReply {
    private(set) var view: WKWebView!
    weak var window: NSWindow?
    let quark: URL?
    var onLoad: (() -> Void)?
    var onFailure: (() -> Void)?
    var lastHandoff: (hash: String, at: TimeInterval)?
    var closing = false
    private var authorizedUntil: TimeInterval = 0

    static func desktopClient() -> URL? {
        for base in [URL(fileURLWithPath: "/Applications"), FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Applications")] {
            let url = base.appendingPathComponent("Quark.app")
            guard let bundle = Bundle(url: url), bundle.bundleIdentifier == "com.quark.desktop",
                let handlers = bundle.object(forInfoDictionaryKey: "CFBundleURLTypes") as? [[String:Any]],
                handlers.contains(where: { ($0["CFBundleURLSchemes"] as? [String])?.contains("magnet") == true })
                else { continue }
            return url
        }
        return nil
    }

    init(window: NSWindow, frame: NSRect) {
        quark = Self.desktopClient()
        self.window = window
        super.init()
        let config = WKWebViewConfiguration()
        config.mediaTypesRequiringUserActionForPlayback = []
        config.preferences.isElementFullscreenEnabled = true
        config.preferences.javaScriptCanOpenWindowsAutomatically = false
        let scripts = config.userContentController
        scripts.addUserScript(WKUserScript(source: windowControls, injectionTime: .atDocumentEnd,
                                            forMainFrameOnly: true, in: .defaultClient))
        scripts.add(self, contentWorld: .defaultClient, name: "cueExit")
        if quark != nil {
            scripts.addScriptMessageHandler(self, contentWorld: .page, name: "cueQuark")
        }
        view = WKWebView(frame: frame, configuration: config)
        view.autoresizingMask = [.width, .height]
        view.navigationDelegate = self
        view.uiDelegate = self
        view.underPageBackgroundColor = NSColor(white: 0.075, alpha: 1)
    }

    func trusted(_ message: WKScriptMessage) -> Bool {
        let s = message.frameInfo.securityOrigin
        return !closing && message.frameInfo.isMainFrame && message.webView === view &&
            s.protocol == "http" && s.host == "127.0.0.1" && s.port == 8766 &&
            isLocal(view.url) && view.url?.path == "/"
    }

    func userContentController(_ u: WKUserContentController, didReceive message: WKScriptMessage) {
        guard trusted(message), message.name == "cueExit" else { return }
        switch message.body as? String {
        case "quit": NSApp.terminate(nil)
        case "authorizeQuark": authorizedUntil = ProcessInfo.processInfo.systemUptime + 30
        default: break
        }
    }

    func userContentController(_ u: WKUserContentController, didReceive message: WKScriptMessage,
                               replyHandler: @escaping (Any?, String?) -> Void) {
        // Fixed bundle and a canonical BTIH only. Never invoke a shell or
        // forward a URL supplied by the web view.
        let now = ProcessInfo.processInfo.systemUptime
        guard trusted(message), message.name == "cueQuark", now <= authorizedUntil,
              let app = quark, Self.desktopClient() == app,
              let hash = message.body as? String, hash.utf8.count == 40,
              hash.range(of: "^[a-f0-9]{40}$", options: .regularExpression) != nil,
              let uri = URL(string: "magnet:?xt=urn:btih:" + hash)
              else { replyHandler(nil, "无效请求"); return }
        authorizedUntil = 0
        if let last = lastHandoff, last.hash == hash && now - last.at < 30 {
            replyHandler(["status":"recent"],nil)
            return
        }
        NSWorkspace.shared.open([uri], withApplicationAt: app, configuration: .init()) { [weak self] _, error in
            DispatchQueue.main.async {
                if error == nil {
                    self?.lastHandoff = (hash, now)
                    replyHandler(["status":"opened"], nil)
                } else {
                    replyHandler(nil, "无法打开夸克")
                }
            }
        }
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url, !closing else { decisionHandler(.cancel); return }
        if isLocal(url) {
            if action.shouldPerformDownload {
                decisionHandler(.download)
            } else if url.path == "/" && action.targetFrame?.isMainFrame == true {
                decisionHandler(.allow)
            } else {
                if action.navigationType == .linkActivated { NSWorkspace.shared.open(url) }
                decisionHandler(.cancel)
            }
            return
        }
        // External links leave this privileged web view. No frames, scripts,
        // arbitrary local files or URL schemes can replace the trusted page.
        if action.navigationType == .linkActivated && ["https","http","magnet"].contains(url.scheme ?? "") {
            NSWorkspace.shared.open(url)
        }
        decisionHandler(.cancel)
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        if !closing { onLoad?() }
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!,
                 withError error: Error) {
        if !closing && (error as NSError).code != NSURLErrorCancelled { onFailure?() }
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        if !closing { webView.load(URLRequest(url: libraryURL)) }
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction,
                 didBecome download: WKDownload) { download.delegate = self }

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse,
                  suggestedFilename: String, completionHandler: @escaping (URL?) -> Void) {
        guard let w = window, !closing, isLocal(response.url) else { completionHandler(nil); return }
        let panel = NSSavePanel()
        panel.nameFieldStringValue = (suggestedFilename as NSString).lastPathComponent
        panel.beginSheetModal(for: w) { result in completionHandler(result == .OK ? panel.url : nil) }
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        if closing || (error as NSError).code == NSURLErrorCancelled { return }
        let alert = NSAlert()
        alert.messageText = "下载未完成"
        alert.informativeText = "请检查网络和目标目录后重试。"
        alert.runModal()
    }

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let alert = NSAlert()
        alert.messageText = "Cue"
        alert.informativeText = message
        alert.addButton(withTitle: "好")
        if !closing { alert.runModal() }
        completionHandler()
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let alert = NSAlert()
        alert.messageText = "Cue"
        alert.informativeText = message
        alert.addButton(withTitle: "确定")
        alert.addButton(withTitle: "取消")
        completionHandler(!closing && alert.runModal() == .alertFirstButtonReturn)
    }

    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        guard let w = window, !closing else { completionHandler(nil); return }
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.canChooseDirectories = parameters.allowsDirectories
        panel.beginSheetModal(for: w) { result in completionHandler(result == .OK ? panel.urls : nil) }
    }

    func detach() {
        closing = true
        view.stopLoading()
        view.configuration.userContentController.removeAllScriptMessageHandlers()
        view.navigationDelegate = nil
        view.uiDelegate = nil
        view.removeFromSuperview()
        view = nil
    }
}
