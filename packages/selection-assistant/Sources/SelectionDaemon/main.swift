import AppKit
import ApplicationServices
import Foundation

// MARK: - Config

struct SelAction: Codable {
    let id: String
    let title: String
    let symbol: String?
    let prompt: String
    let model: String?
    let maxTokens: Int?
    let output: String?
    let urlTemplate: String?

    enum CodingKeys: String, CodingKey {
        case id, title, symbol, prompt, model, output
        case maxTokens = "max_tokens"
        case urlTemplate = "url_template"
    }
}

struct SelConfig: Codable {
    let enabled: Bool?
    let trigger: String?
    let opacity: Double?
    let blacklist: [String]?
    let copyFallback: Bool?
    let actions: [SelAction]

    enum CodingKeys: String, CodingKey {
        case enabled, trigger, opacity, blacklist, actions
        case copyFallback = "copy_fallback"
    }
}

final class ConfigStore {
    let dirURL: URL
    private(set) var config: SelConfig

    init() {
        dirURL = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".config/selection-daemon")
        config = ConfigStore.decodeDefault()
        load()
    }

    private static func decodeDefault() -> SelConfig {
        let json = """
        {"enabled":true,"trigger":"immediate","opacity":1.0,"blacklist":[],"actions":[
        {"id":"translate","title":"Translate","symbol":"character.bubble","model":"daemon","max_tokens":800,"output":"view","prompt":"Detect the language. If English, translate to German; otherwise translate to English. Reply with only the translation:\\n\\n{{selection}}"},
        {"id":"explain","title":"Explain","symbol":"lightbulb","model":"daemon","max_tokens":800,"output":"view","prompt":"Explain this clearly and concisely:\\n\\n{{selection}}"},
        {"id":"summarize","title":"Summarize","symbol":"text.alignleft","model":"daemon","max_tokens":800,"output":"view","prompt":"Summarize this in at most 3 sentences. Reply with only the summary:\\n\\n{{selection}}"},
        {"id":"search","title":"Search","symbol":"magnifyingglass","model":"daemon","max_tokens":10,"output":"openurl","url_template":"https://www.google.com/search?q={{selection}}","prompt":""},
        {"id":"copy","title":"Copy","symbol":"doc.on.doc","model":"daemon","max_tokens":10,"output":"copy","prompt":""}
        ]}
        """
        return (try? JSONDecoder().decode(SelConfig.self, from: Data(json.utf8))) ?? SelConfig(enabled: true, trigger: "immediate", opacity: 1.0, blacklist: [], copyFallback: nil, actions: [])
    }

    func load() {
        let file = dirURL.appendingPathComponent("actions.json")
        if !FileManager.default.fileExists(atPath: file.path) {
            try? FileManager.default.createDirectory(at: dirURL, withIntermediateDirectories: true)
            if let data = try? JSONEncoder().encode(config) {
                try? data.write(to: file)
            }
            return
        }
        if let data = try? Data(contentsOf: file),
           let decoded = try? JSONDecoder().decode(SelConfig.self, from: data) {
            config = decoded
        }
    }
}

// MARK: - Router streaming client

final class RouterClient: NSObject, URLSessionDataDelegate {
    var onChunk: ((String) -> Void)?
    var onDone: ((Bool, String) -> Void)?
    private var task: URLSessionDataTask?
    private var session: URLSession?
    private var buffer = ""
    private var gotAny = false
    private var lastModel = "daemon"
    private var lastPrompt = ""
    private var lastMaxTokens = 800

    func stop() {
        task?.cancel()
        task = nil
        session?.invalidateAndCancel()
        session = nil
    }

    func stream(model: String, prompt: String, maxTokens: Int) {
        stop()
        buffer = ""
        gotAny = false
        lastModel = model
        lastPrompt = prompt
        lastMaxTokens = maxTokens
        NSLog("SelectionDaemon: stream start model=%@ promptChars=%d", model, prompt.count)
        guard let url = URL(string: "http://127.0.0.1:9180/v1/chat/completions") else { return }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.timeoutInterval = 180
        let body: [String: Any] = [
            "model": model,
            "messages": [["role": "user", "content": prompt]],
            "temperature": 0.2,
            "max_tokens": maxTokens,
            "stream": true,
        ]
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        session = URLSession(configuration: .default, delegate: self, delegateQueue: OperationQueue())
        task = session?.dataTask(with: req)
        task?.resume()
    }

    private func plainFallback() {
        guard let url = URL(string: "http://127.0.0.1:9180/v1/chat/completions") else { return }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.timeoutInterval = 120
        let body: [String: Any] = [
            "model": lastModel,
            "messages": [["role": "user", "content": lastPrompt]],
            "temperature": 0.2,
            "max_tokens": lastMaxTokens,
        ]
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        NSLog("SelectionDaemon: stream produced no chunks, plain fallback model=%@", lastModel)
        URLSession.shared.dataTask(with: req) { [weak self] data, _, error in
            guard let self = self else { return }
            if let error = error {
                DispatchQueue.main.async { self.onDone?(false, "⚠️ \(error.localizedDescription)") }
                return
            }
            var content = ""
            if let data = data,
               let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
               let choices = obj["choices"] as? [[String: Any]],
               let message = choices.first?["message"] as? [String: Any] {
                content = message["content"] as? String ?? ""
            }
            DispatchQueue.main.async {
                if content.isEmpty {
                    self.onDone?(false, "⚠️ Empty response from router")
                } else {
                    self.onChunk?(content)
                    self.onDone?(true, "")
                }
            }
        }.resume()
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        buffer += String(data: data, encoding: .utf8) ?? ""
        while let nl = buffer.firstIndex(of: "\n") {
            let line = String(buffer[..<nl])
            buffer = String(buffer[buffer.index(after: nl)...])
            handle(line)
        }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        if let error = error {
            let msg = error.localizedDescription
            DispatchQueue.main.async { self.onDone?(false, "⚠️ \(msg)") }
        } else if !gotAny {
            DispatchQueue.main.async { self.plainFallback() }
        }
    }

    private func handle(_ line: String) {
        guard line.hasPrefix("data:") else { return }
        let payload = line.dropFirst(5).trimmingCharacters(in: .whitespaces)
        if payload == "[DONE]" {
            DispatchQueue.main.async { self.onDone?(true, "") }
            return
        }
        guard let data = payload.data(using: .utf8),
              let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              let choices = obj["choices"] as? [[String: Any]],
              let delta = choices.first?["delta"] as? [String: Any],
              let content = delta["content"] as? String, !content.isEmpty else { return }
        gotAny = true
        DispatchQueue.main.async { self.onChunk?(content) }
    }
}

// MARK: - Selection capture (Accessibility)

struct Sel {
    var text: String
    var element: AXUIElement
    var app: String
    var bundleId: String?
    var bounds: CGRect?
}

func axString(_ element: AXUIElement, _ attribute: String) -> String? {
    var value: AnyObject?
    guard AXUIElementCopyAttributeValue(element, attribute as CFString, &value) == .success else { return nil }
    return value as? String
}

func captureSelection() -> Sel? {
    guard let app = NSWorkspace.shared.frontmostApplication else { return nil }
    let appElement = AXUIElementCreateApplication(app.processIdentifier)
    var focused: AnyObject?
    guard AXUIElementCopyAttributeValue(appElement, kAXFocusedUIElementAttribute as CFString, &focused) == .success,
          let rawFocused = focused else { return nil }
    let element = rawFocused as! AXUIElement
    if axString(element, kAXRoleAttribute) == "AXSecureTextField" { return nil }
    guard let text = axString(element, kAXSelectedTextAttribute),
          !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return nil }

    let bounds = axBounds(element, text)
    return Sel(text: text, element: element, app: app.localizedName ?? "", bundleId: app.bundleIdentifier, bounds: bounds)
}

func axBounds(_ element: AXUIElement, _ text: String) -> CGRect? {
    var bounds: CGRect?
    var range = CFRange(location: 0, length: (text as NSString).length)
    if let rangeValue = AXValueCreate(.cfRange, &range) {
        var out: AnyObject?
        if AXUIElementCopyParameterizedAttributeValue(element, kAXBoundsForRangeParameterizedAttribute as CFString, rangeValue, &out) == .success,
           let axValue = out {
            var rect = CGRect.zero
            if AXValueGetValue(axv(axValue), .cgRect, &rect) {
                bounds = rect
            }
        }
    }
    return bounds
}

/// Fallback capture for apps with poor Accessibility text support (many
/// terminals): saves the clipboard, synthesizes Cmd-C, reads the copied
/// text, then restores the clipboard. Returns nil when nothing was copied.
func captureViaCopy() -> Sel? {
    guard let app = NSWorkspace.shared.frontmostApplication else { return nil }
    let pb = NSPasteboard.general
    let saved: [[NSPasteboard.PasteboardType: Data]] = pb.pasteboardItems?.map { item in
        var dict: [NSPasteboard.PasteboardType: Data] = [:]
        for type in item.types {
            if let data = item.data(forType: type) { dict[type] = data }
        }
        return dict
    } ?? []
    pb.clearContents()
    let source = CGEventSource(stateID: .hidSystemState)
    let down = CGEvent(keyboardEventSource: source, virtualKey: 8, keyDown: true)
    let up = CGEvent(keyboardEventSource: source, virtualKey: 8, keyDown: false)
    down?.flags = .maskCommand
    up?.flags = .maskCommand
    down?.post(tap: .cgSessionEventTap)
    up?.post(tap: .cgSessionEventTap)
    Thread.sleep(forTimeInterval: 0.15)
    let copied = pb.string(forType: .string)
    if !saved.isEmpty {
        pb.clearContents()
        let items: [NSPasteboardItem] = saved.map { dict in
            let item = NSPasteboardItem()
            for (type, data) in dict { item.setData(data, forType: type) }
            return item
        }
        pb.writeObjects(items)
    }
    guard let text = copied, !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return nil }
    let appElement = AXUIElementCreateApplication(app.processIdentifier)
    var focused: AnyObject?
    var element = appElement
    if AXUIElementCopyAttributeValue(appElement, kAXFocusedUIElementAttribute as CFString, &focused) == .success,
       let raw = focused {
        element = raw as! AXUIElement
    }
    return Sel(text: text, element: element, app: app.localizedName ?? "", bundleId: app.bundleIdentifier, bounds: axBounds(element, text))
}

/// Accepts any two of Cmd/Opt/Ctrl as a hotkey chord. Users with flipped
/// left Option/Command (hidutil UserKeyMapping, see dotfiles keyremap)
/// produce either flag from either physical key, so be permissive.
func hotkeyMods(_ flags: NSEvent.ModifierFlags) -> Bool {
    let m = flags.intersection(.deviceIndependentFlagsMask)
    let c = m.contains(.command), o = m.contains(.option), t = m.contains(.control)
    return (c && o) || (c && t) || (o && t)
}

/// Session event-tap callback for the S/P hotkeys. Unlike NSEvent global
/// monitors, a tap can swallow the event (return nil) so the frontmost app
/// never sees e.g. Cmd-P as Print. Falls back to NSEvent monitors if the
/// tap cannot be created (tap creation needs Input Monitoring trust).
func selectionHotkeyTapCallback(proxy: CGEventTapProxy, type: CGEventType, event: CGEvent, refcon: UnsafeMutableRawPointer?) -> Unmanaged<CGEvent>? {
    guard let refcon = refcon else { return Unmanaged.passUnretained(event) }
    let controller = Unmanaged<Controller>.fromOpaque(refcon).takeUnretainedValue()
    if type == .tapDisabledByTimeout || type == .tapDisabledByUserInput {
        if let tap = controller.eventTap { CGEvent.tapEnable(tap: tap, enable: true) }
        return Unmanaged.passUnretained(event)
    }
    guard type == .keyDown else { return Unmanaged.passUnretained(event) }
    let keyCode = event.getIntegerValueField(.keyboardEventKeycode)
    guard keyCode == 1 || keyCode == 35 else { return Unmanaged.passUnretained(event) }
    let flags = event.flags
    let c = flags.contains(.maskCommand), o = flags.contains(.maskAlternate), t = flags.contains(.maskControl)
    let hotkey = (c && o) || (c && t) || (o && t)
    if c || o || t {
        NSLog("SelectionDaemon: tap keyDown code=\(keyCode) hotkey=\(hotkey)")
    }
    if !hotkey { return Unmanaged.passUnretained(event) }
    DispatchQueue.main.async {
        if keyCode == 1 {
            let target = controller.pending ?? captureSelection() ?? captureViaCopy()
            if let target = target {
                controller.pending = target
                controller.lastText = target.text
                controller.showToolbar(target)
            }
        } else {
            controller.openQuickWindow()
        }
    }
    return nil
}

func axv(_ value: AnyObject) -> AXValue {
    return value as! AXValue
}

// MARK: - Panels

final class FloatingPanel: NSPanel {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
}

// MARK: - Controller

final class Controller: NSObject, NSApplicationDelegate {
    let cfg = ConfigStore()
    var enabledState = true
    var timer: Timer?
    var lastText: String?
    var pending: Sel?
    var toolbar: FloatingPanel?
    var result: FloatingPanel?
    var textView: NSTextView?
    var askField: NSTextField?
    var replaceBtn: NSButton?
    var pinned = false
    var current: SelAction?
    var currentSel: Sel?
    var resultText = ""

    enum StreamTarget { case result, quick }
    var streamTarget: StreamTarget = .result
    var quickPanel: FloatingPanel?
    var quickInput: NSTextView?
    var quickOutput: NSTextView?
    var quickBar: NSStackView?
    var quickActions: [SelAction] = []

    let router = RouterClient()
    var statusItem: NSStatusItem?
    var trustItem: NSMenuItem?
    var lastTrust: Bool?
    var wasDragging = false
    var eventTap: CFMachPort?

    var trigger: String { cfg.config.trigger ?? "immediate" }
    var opacity: CGFloat { CGFloat(cfg.config.opacity ?? 1.0) }

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)
        let bundleID = Bundle.main.bundleIdentifier ?? "com.localweave.selectiondaemon"
        let others = NSWorkspace.shared.runningApplications.filter {
            $0.bundleIdentifier == bundleID && $0.processIdentifier != ProcessInfo.processInfo.processIdentifier
        }
        if !others.isEmpty {
            NSApp.terminate(nil)
            return
        }
        enabledState = cfg.config.enabled ?? true
        router.onChunk = { [weak self] chunk in self?.appendResult(chunk) }
        router.onDone = { [weak self] ok, msg in self?.finishStream(ok: ok, msg: msg) }
        setupStatusItem()
        let options: [String: Any] = ["AXTrustedCheckOptionPrompt": true]
        _ = AXIsProcessTrustedWithOptions(options as CFDictionary)
        installMonitors()
        timer = Timer.scheduledTimer(timeInterval: 0.3, target: self, selector: #selector(poll), userInfo: nil, repeats: true)
    }

    // Status item / menu

    func setupStatusItem() {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        item.button?.image = NSImage(systemSymbolName: "text.magnifyingglass", accessibilityDescription: "Selection Daemon")
        let menu = NSMenu()
        let toggle = NSMenuItem(title: "Enabled", action: #selector(toggleEnabled(_:)), keyEquivalent: "")
        toggle.target = self
        toggle.state = enabledState ? .on : .off
        menu.addItem(toggle)
        let trust = NSMenuItem(title: "Accessibility: …", action: nil, keyEquivalent: "")
        trust.isEnabled = false
        menu.addItem(trust)
        trustItem = trust
        let reload = NSMenuItem(title: "Reload Actions", action: #selector(reloadActions), keyEquivalent: "")
        reload.target = self
        menu.addItem(reload)
        let quick = NSMenuItem(title: "Quick Paste Window", action: #selector(openQuickWindow), keyEquivalent: "p")
        quick.target = self
        quick.keyEquivalentModifierMask = [.command, .option]
        menu.addItem(quick)
        let openCfg = NSMenuItem(title: "Open Config Folder", action: #selector(openConfig), keyEquivalent: "")
        openCfg.target = self
        menu.addItem(openCfg)
        menu.addItem(.separator())
        let quit = NSMenuItem(title: "Quit Selection Daemon", action: #selector(quitApp), keyEquivalent: "q")
        quit.target = self
        menu.addItem(quit)
        item.menu = menu
        statusItem = item
    }

    @objc func toggleEnabled(_ sender: NSMenuItem) {
        enabledState.toggle()
        sender.state = enabledState ? .on : .off
        if !enabledState { hideToolbar() }
        // Persist so a restart doesn't silently re-enable.
        let file = cfg.dirURL.appendingPathComponent("actions.json")
        if var obj = (try? Data(contentsOf: file)).flatMap({ try? JSONSerialization.jsonObject(with: $0) }) as? [String: Any] {
            obj["enabled"] = enabledState
            if let data = try? JSONSerialization.data(withJSONObject: obj, options: [.prettyPrinted, .sortedKeys]) {
                try? data.write(to: file)
            }
        }
    }

    @objc func reloadActions() { cfg.load() }

    @objc func openConfig() { NSWorkspace.shared.open(cfg.dirURL) }

    @objc func quitApp() { NSApp.terminate(nil) }

    // Monitors

    func installMonitors() {
        let tapMask: CGEventMask = CGEventMask(1) << CGEventMask(CGEventType.keyDown.rawValue)
        if let tap = CGEvent.tapCreate(tap: .cgSessionEventTap, place: .headInsertEventTap, options: .defaultTap, eventsOfInterest: tapMask, callback: selectionHotkeyTapCallback, userInfo: Unmanaged.passUnretained(self).toOpaque()) {
            eventTap = tap
            let source = CFMachPortCreateRunLoopSource(kCFAllocatorDefault, tap, 0)
            CFRunLoopAddSource(CFRunLoopGetMain(), source, .commonModes)
            CGEvent.tapEnable(tap: tap, enable: true)
            NSLog("SelectionDaemon: CGEventTap installed (hotkey events swallowed before apps)")
        } else {
            NSLog("SelectionDaemon: CGEventTap unavailable; NSEvent monitor fallback (hotkeys not swallowed)")
        }
        NSEvent.addGlobalMonitorForEvents(matching: [.scrollWheel]) { [weak self] _ in
            self?.hideToolbar()
        }
        NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didActivateApplicationNotification, object: nil, queue: .main
        ) { [weak self] _ in
            self?.hideToolbar()
        }
        NSEvent.addLocalMonitorForEvents(matching: [.keyDown]) { [weak self] event in
            guard let self = self, let panel = self.quickPanel, panel.isVisible else { return event }
            let mods = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
            if event.keyCode == 53 {
                self.closeQuickWindow()
                return nil
            }
            if event.keyCode == 35, hotkeyMods(mods) {
                self.closeQuickWindow()
                return nil
            }
            return event
        }
        NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown]) { [weak self] _ in
            guard let self = self else { return }
            let point = NSEvent.mouseLocation
            if let result = self.result, result.isVisible, !self.pinned, !result.frame.contains(point) {
                self.closeResult()
            }
            if let toolbar = self.toolbar, toolbar.isVisible, !toolbar.frame.contains(point) {
                self.hideToolbar()
            }
        }
        NSEvent.addGlobalMonitorForEvents(matching: [.flagsChanged]) { [weak self] event in
            guard let self = self else { return }
            if self.trigger == "command", !event.modifierFlags.contains(.command), !event.modifierFlags.contains(.option) {
                self.hideToolbar()
            }
        }
        NSEvent.addGlobalMonitorForEvents(matching: [.keyDown]) { [weak self] event in
            guard let self = self else { return }
            if event.keyCode == 53 { // Esc
                self.hideToolbar()
                if !self.pinned { self.closeResult() }
                return
            }
            let mods = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
            if event.keyCode == 1 || event.keyCode == 35 {
                NSLog("SelectionDaemon: keyDown code=\(event.keyCode) flags=\(event.modifierFlags.rawValue) hotkey=\(hotkeyMods(mods))")
            }
            if event.keyCode == 1, hotkeyMods(mods) {
                let target = self.pending ?? captureSelection() ?? captureViaCopy()
                if let target = target {
                    self.pending = target
                    self.lastText = target.text
                    self.showToolbar(target)
                }
            }
            if event.keyCode == 35, hotkeyMods(mods) {
                self.openQuickWindow()
            }
        }
    }

    // Polling

    @objc func poll() {
        let trusted = AXIsProcessTrusted()
        if trusted != lastTrust {
            lastTrust = trusted
            NSLog("SelectionDaemon: Accessibility trusted=%@", trusted ? "YES" : "NO")
            trustItem?.title = trusted
                ? "Accessibility: Granted"
                : "Accessibility: Not Granted (remove + re-add app in Settings)"
        }
        guard enabledState else { hideToolbar(); return }
        var sel = captureSelection()
        if sel == nil {
            if NSEvent.pressedMouseButtons != 0 {
                wasDragging = true
            } else if wasDragging {
                wasDragging = false
                if cfg.config.copyFallback ?? true {
                    sel = captureViaCopy()
                }
            }
        }
        guard let sel = sel else {
            hideToolbar()
            lastText = nil
            pending = nil
            return
        }
        if let bid = sel.bundleId, (cfg.config.blacklist ?? []).contains(bid) {
            hideToolbar()
            return
        }
        // Either Cmd or Opt counts: users with swapped left modifiers
        // (hidutil) produce the opposite flag from their physical Cmd key.
        let commandDown = NSEvent.modifierFlags.contains(.command) || NSEvent.modifierFlags.contains(.option)
        if sel.text != lastText {
            lastText = sel.text
            pending = sel
            if trigger == "immediate" {
                // Defer while the mouse is still dragging: the selection is
                // changing every poll and rebuilding the panel would flicker.
                if NSEvent.pressedMouseButtons == 0 {
                    showToolbar(sel)
                }
            } else if trigger == "command" && commandDown {
                showToolbar(sel)
            }
        } else if toolbar == nil {
            if trigger == "immediate" && NSEvent.pressedMouseButtons == 0 {
                showToolbar(sel)
            } else if trigger == "command" && commandDown {
                pending = sel
                showToolbar(sel)
            }
        }
    }

    // Toolbar

    func hideToolbar() {
        toolbar?.close()
        toolbar = nil
    }

    func showToolbar(_ sel: Sel) {
        hideToolbar()
        let actions = cfg.config.actions
        guard !actions.isEmpty else { return }
        let btn: CGFloat = 34
        let height: CGFloat = 44
        let width = CGFloat(actions.count) * (btn + 4) + 16
        let panel = FloatingPanel(contentRect: NSRect(x: 0, y: 0, width: width, height: height),
                                  styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        panel.level = .popUpMenu
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true

        let content = NSView(frame: NSRect(x: 0, y: 0, width: width, height: height))
        content.wantsLayer = true
        content.layer?.cornerRadius = 10
        content.layer?.backgroundColor = NSColor.windowBackgroundColor.withAlphaComponent(opacity).cgColor
        panel.contentView = content

        let stack = NSStackView()
        stack.orientation = .horizontal
        stack.spacing = 4
        stack.translatesAutoresizingMaskIntoConstraints = false
        content.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.centerXAnchor.constraint(equalTo: content.centerXAnchor),
            stack.centerYAnchor.constraint(equalTo: content.centerYAnchor),
        ])

        for (index, action) in actions.enumerated() {
            let button = NSButton()
            button.bezelStyle = .rounded
            button.image = NSImage(systemSymbolName: action.symbol ?? "text.cursor", accessibilityDescription: action.title)
            button.imagePosition = .imageOnly
            button.toolTip = action.title
            button.tag = index
            button.target = self
            button.action = #selector(actionClicked(_:))
            button.widthAnchor.constraint(equalToConstant: btn).isActive = true
            button.heightAnchor.constraint(equalToConstant: btn).isActive = true
            stack.addArrangedSubview(button)
        }

        var x: CGFloat
        var y: CGFloat
        // AX bounds use the MAIN screen's top-left as origin (not the
        // tallest screen across displays) — mixing them strands the panel.
        let mainH = NSScreen.screens.first(where: { $0.frame.origin == .zero })?.frame.height
            ?? NSScreen.main?.frame.height ?? 900
        if let bounds = sel.bounds, bounds != .zero, bounds.width > 0, bounds.height > 0 {
            // Centered on the selection; below it unless that would leave
            // the visible frame, then above (orientation-aware placement).
            x = bounds.midX - width / 2
            let belowY = mainH - bounds.maxY - height - 6
            let probe = NSPoint(x: bounds.midX, y: mainH - bounds.midY)
            let vf = NSScreen.screens.first(where: { $0.frame.contains(probe) })?.visibleFrame
            if let vf = vf, belowY < vf.minY + 4 {
                y = mainH - bounds.minY + 6
            } else {
                y = belowY
            }
        } else {
            let mouse = NSEvent.mouseLocation
            x = mouse.x
            y = mouse.y - height - 10
        }
        let screen = NSScreen.screens.first(where: { $0.frame.contains(NSPoint(x: x, y: y)) }) ?? NSScreen.main
        if let vf = screen?.visibleFrame {
            x = min(max(x, vf.minX + 4), max(vf.minX + 4, vf.maxX - width - 4))
            y = min(max(y, vf.minY + 4), max(vf.minY + 4, vf.maxY - height - 4))
        }
        panel.setFrameOrigin(NSPoint(x: x, y: y))
        panel.orderFront(nil)
        toolbar = panel
    }

    @objc func actionClicked(_ sender: NSButton) {
        NSLog("SelectionDaemon: toolbar button clicked tag=\(sender.tag)")
        let actions = cfg.config.actions
        guard actions.indices.contains(sender.tag) else { return }
        run(actions[sender.tag])
    }

    // Actions

    func render(_ template: String, _ sel: Sel) -> String {
        template
            .replacingOccurrences(of: "{{selection}}", with: sel.text)
            .replacingOccurrences(of: "{{app}}", with: sel.app)
    }

    func run(_ action: SelAction) {
        guard let sel = pending ?? currentSel else { return }
        current = action
        currentSel = sel
        streamTarget = .result
        hideToolbar()
        let output = action.output ?? "view"
        switch output {
        case "copy":
            let pb = NSPasteboard.general
            pb.clearContents()
            pb.setString(sel.text, forType: .string)
        case "openurl":
            let tpl = action.urlTemplate ?? ""
            let query = sel.text.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? sel.text
            if let url = URL(string: tpl.replacingOccurrences(of: "{{selection}}", with: query)) {
                NSWorkspace.shared.open(url)
            }
        case "ask":
            showResultPanel(ask: true)
            resultText = ""
            textView?.string = ""
            askField?.stringValue = ""
            askField?.becomeFirstResponder()
        default:
            showResultPanel(ask: false)
            replaceBtn?.isHidden = output != "replace"
            startStream(prompt: render(action.prompt, sel))
        }
    }

    func startStream(prompt: String) {
        resultText = ""
        if streamTarget == .quick {
            quickOutput?.string = ""
        } else {
            textView?.string = ""
        }
        let model = current?.model ?? "daemon"
        let maxTokens = current?.maxTokens ?? 800
        router.stream(model: model, prompt: prompt, maxTokens: maxTokens)
    }

    func appendResult(_ chunk: String) {
        resultText += chunk
        let targetView = streamTarget == .quick ? quickOutput : textView
        guard let targetView = targetView else { return }
        targetView.string = resultText
        let len = (resultText as NSString).length
        targetView.scrollRangeToVisible(NSRange(location: max(0, len - 1), length: 0))
    }

    func finishStream(ok: Bool, msg: String) {
        if !ok && resultText.isEmpty {
            let targetView = streamTarget == .quick ? quickOutput : textView
            targetView?.string = msg
            resultText = msg
        }
    }

    // MARK: - Quick Paste Window

    func buildQuickPanel() {
        let panel = FloatingPanel(contentRect: NSRect(x: 0, y: 0, width: 720, height: 540),
                                  styleMask: [.titled, .closable, .resizable],
                                  backing: .buffered, defer: false)
        panel.title = "SelectionDaemon Quick Paste"
        panel.level = .floating
        panel.collectionBehavior = [.canJoinAllSpaces]
        panel.minSize = NSSize(width: 420, height: 320)

        let root = NSStackView()
        root.orientation = .vertical
        root.spacing = 8
        root.edgeInsets = NSEdgeInsets(top: 10, left: 10, bottom: 10, right: 10)
        root.translatesAutoresizingMaskIntoConstraints = false
        panel.contentView = root

        let inputScroll = NSScrollView()
        inputScroll.hasVerticalScroller = true
        inputScroll.borderType = .bezelBorder
        let input = NSTextView()
        input.isRichText = false
        input.font = NSFont.systemFont(ofSize: 13)
        input.textContainerInset = NSSize(width: 8, height: 8)
        inputScroll.documentView = input
        quickInput = input
        inputScroll.heightAnchor.constraint(greaterThanOrEqualToConstant: 130).isActive = true

        let bar = NSStackView()
        bar.orientation = .horizontal
        bar.spacing = 6
        quickBar = bar

        let outScroll = NSScrollView()
        outScroll.hasVerticalScroller = true
        outScroll.borderType = .bezelBorder
        let output = NSTextView()
        output.isEditable = false
        output.isRichText = false
        output.font = NSFont.systemFont(ofSize: 13)
        output.textContainerInset = NSSize(width: 8, height: 8)
        outScroll.documentView = output
        quickOutput = output
        outScroll.heightAnchor.constraint(greaterThanOrEqualToConstant: 150).isActive = true

        let bottom = NSStackView()
        bottom.orientation = .horizontal
        bottom.spacing = 8
        let copyBtn = NSButton(title: "Copy Result", target: self, action: #selector(copyResult))
        let closeBtn = NSButton(title: "Close", target: self, action: #selector(closeQuickWindow))
        bottom.addArrangedSubview(copyBtn)
        bottom.addArrangedSubview(closeBtn)

        root.addArrangedSubview(inputScroll)
        root.addArrangedSubview(bar)
        root.addArrangedSubview(outScroll)
        root.addArrangedSubview(bottom)

        NotificationCenter.default.addObserver(forName: NSWindow.willCloseNotification, object: panel, queue: .main) { _ in
            NSApp.deactivate()
        }
        quickPanel = panel
    }

    func rebuildQuickButtons() {
        guard let bar = quickBar else { return }
        for sub in bar.arrangedSubviews {
            bar.removeArrangedSubview(sub)
            sub.removeFromSuperview()
        }
        quickActions = cfg.config.actions.filter { $0.id != "ask" }
        for (index, action) in quickActions.enumerated() {
            let button = NSButton()
            button.bezelStyle = .rounded
            button.title = action.title
            button.font = NSFont.systemFont(ofSize: 11)
            button.image = NSImage(systemSymbolName: action.symbol ?? "text.cursor", accessibilityDescription: action.title)
            button.imagePosition = .imageLeading
            button.toolTip = action.title
            button.tag = index
            button.target = self
            button.action = #selector(quickActionClicked(_:))
            button.heightAnchor.constraint(equalToConstant: 30).isActive = true
            bar.addArrangedSubview(button)
        }
    }

    @objc func openQuickWindow() {
        if quickPanel?.isVisible == true {
            closeQuickWindow()
            return
        }
        cfg.load()
        if quickPanel == nil { buildQuickPanel() }
        rebuildQuickButtons()
        let captured = captureSelection()
        if let captured = captured {
            pending = captured
            currentSel = captured
            lastText = captured.text
        }
        let initial = captured?.text ?? (NSPasteboard.general.string(forType: .string) ?? "")
        quickInput?.string = initial
        quickOutput?.string = ""
        resultText = ""
        streamTarget = .quick
        guard let panel = quickPanel else { return }
        let mouse = NSEvent.mouseLocation
        var origin = NSPoint(x: mouse.x - 360, y: mouse.y - 470)
        if let screen = NSScreen.screens.first(where: { $0.frame.contains(mouse) }) ?? NSScreen.main {
            let vf = screen.visibleFrame
            origin.x = min(max(origin.x, vf.minX + 8), max(vf.minX + 8, vf.maxX - 728))
            origin.y = min(max(origin.y, vf.minY + 8), max(vf.minY + 8, vf.maxY - 548))
        }
        panel.setFrameOrigin(origin)
        NSApp.activate(ignoringOtherApps: true)
        panel.makeKeyAndOrderFront(nil)
        if let input = quickInput {
            input.becomeFirstResponder()
            input.setSelectedRange(NSRange(location: 0, length: (initial as NSString).length))
        }
        NSLog("SelectionDaemon: quick window opened, prefillChars=\(initial.count)")
    }

    @objc func closeQuickWindow() {
        if streamTarget == .quick { router.stop() }
        quickPanel?.close()
        NSApp.deactivate()
    }

    @objc func quickActionClicked(_ sender: NSButton) {
        NSLog("SelectionDaemon: quick action clicked tag=\(sender.tag)")
        guard quickActions.indices.contains(sender.tag) else { return }
        let action = quickActions[sender.tag]
        let text = quickInput?.string ?? ""
        guard !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            quickOutput?.string = "Paste or type text first, then pick an action."
            return
        }
        let output = action.output ?? "view"
        if output == "copy" {
            let pb = NSPasteboard.general
            pb.clearContents()
            pb.setString(text, forType: .string)
            return
        }
        if output == "openurl" {
            let tpl = action.urlTemplate ?? ""
            let query = text.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? text
            if let url = URL(string: tpl.replacingOccurrences(of: "{{selection}}", with: query)) {
                NSWorkspace.shared.open(url)
            }
            return
        }
        current = action
        streamTarget = .quick
        let pid = NSWorkspace.shared.frontmostApplication?.processIdentifier ?? 0
        let element = currentSel?.element ?? AXUIElementCreateApplication(pid)
        let synth = Sel(text: text, element: element, app: currentSel?.app ?? "", bundleId: currentSel?.bundleId, bounds: nil)
        startStream(prompt: render(action.prompt, synth))
    }

    // Result panel

    func showResultPanel(ask: Bool) {
        if let existing = result {
            askField?.isHidden = !ask
            existing.orderFrontRegardless()
            return
        }
        let panel = FloatingPanel(contentRect: NSRect(x: 0, y: 0, width: 560, height: 380),
                                  styleMask: [.titled, .closable, .resizable, .nonactivatingPanel],
                                  backing: .buffered, defer: false)
        panel.title = "SelectionDaemon"
        panel.level = .floating
        panel.collectionBehavior = [.canJoinAllSpaces]
        panel.alphaValue = opacity
        panel.minSize = NSSize(width: 320, height: 200)
        // No frame autosave: a stale saved frame can strand the panel
        // off-screen. Placement is clamped to the visible frame below.

        let content = NSView()
        panel.contentView = content

        let scroll = NSScrollView()
        scroll.hasVerticalScroller = true
        scroll.borderType = .noBorder
        scroll.translatesAutoresizingMaskIntoConstraints = false
        let tv = NSTextView()
        tv.isEditable = false
        tv.isRichText = false
        tv.font = NSFont.systemFont(ofSize: 13)
        tv.textContainerInset = NSSize(width: 8, height: 8)
        scroll.documentView = tv
        textView = tv

        let field = NSTextField()
        field.placeholderString = "Ask about the selection…"
        field.target = self
        field.action = #selector(askSubmitted)
        field.translatesAutoresizingMaskIntoConstraints = false
        field.isHidden = !ask
        askField = field

        let bar = NSStackView()
        bar.orientation = .horizontal
        bar.spacing = 8
        bar.translatesAutoresizingMaskIntoConstraints = false
        let copyBtn = NSButton(title: "Copy", target: self, action: #selector(copyResult))
        let replBtn = NSButton(title: "Replace", target: self, action: #selector(replaceResult))
        replBtn.isHidden = true
        replaceBtn = replBtn
        let pinBtn = NSButton(title: "Pin", target: self, action: #selector(togglePin(_:)))
        pinBtn.setButtonType(.toggle)
        let closeBtn = NSButton(title: "Close", target: self, action: #selector(closeResult))
        bar.addArrangedSubview(copyBtn)
        bar.addArrangedSubview(replBtn)
        bar.addArrangedSubview(pinBtn)
        bar.addArrangedSubview(closeBtn)

        content.addSubview(field)
        content.addSubview(scroll)
        content.addSubview(bar)
        NSLayoutConstraint.activate([
            field.topAnchor.constraint(equalTo: content.topAnchor, constant: 8),
            field.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 8),
            field.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -8),
            scroll.topAnchor.constraint(equalTo: field.bottomAnchor, constant: 8),
            scroll.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 8),
            scroll.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -8),
            scroll.bottomAnchor.constraint(equalTo: bar.topAnchor, constant: -8),
            bar.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 8),
            bar.bottomAnchor.constraint(equalTo: content.bottomAnchor, constant: -8),
        ])

        let mouse = NSEvent.mouseLocation
        var origin = NSPoint(x: mouse.x - 280, y: mouse.y - 340)
        if let screen = NSScreen.screens.first(where: { $0.frame.contains(mouse) }) ?? NSScreen.main {
            let vf = screen.visibleFrame
            origin.x = min(max(origin.x, vf.minX + 8), max(vf.minX + 8, vf.maxX - 568))
            origin.y = min(max(origin.y, vf.minY + 8), max(vf.minY + 8, vf.maxY - 388))
        }
        panel.setFrameOrigin(origin)
        panel.orderFrontRegardless()
        NSLog("SelectionDaemon: result panel shown at \(origin.x),\(origin.y)")
        result = panel
    }

    @objc func askSubmitted() {
        guard let sel = currentSel, let question = askField?.stringValue, !question.isEmpty else { return }
        let prompt = "Question: \(question)\n\nContext (selected text from \(sel.app)):\n\(sel.text)"
        startStream(prompt: prompt)
    }

    @objc func copyResult() {
        let pb = NSPasteboard.general
        pb.clearContents()
        pb.setString(resultText, forType: .string)
    }

    @objc func replaceResult() {
        guard let sel = currentSel else { return }
        let err = AXUIElementSetAttributeValue(sel.element, kAXSelectedTextAttribute as CFString, resultText as CFString)
        if err == .success {
            closeResult()
        } else {
            textView?.string = resultText + "\n\n⚠️ Replace failed in this app (AXSelectedText not writable)."
        }
    }

    @objc func togglePin(_ sender: NSButton) {
        pinned.toggle()
        sender.state = pinned ? .on : .off
    }

    @objc func closeResult() {
        router.stop()
        result?.close()
        result = nil
        textView = nil
        askField = nil
        replaceBtn = nil
        pinned = false
        resultText = ""
    }
}

// MARK: - Main

let app = NSApplication.shared
let controller = Controller()
app.delegate = controller
app.run()
