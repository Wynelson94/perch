// Safari's engine for tests/webkit.py, without Safari. Every order is a line of JSON, and so is every
// answer. Nothing shows on the screen, and nothing is stored.
import AppKit
import WebKit

/// A page asks its window whether anybody can see it. This one says yes, and is never shown.
final class Unseen: NSWindow {
    override var isVisible: Bool { true }
    override var isKeyWindow: Bool { true }
    override var isOnActiveSpace: Bool { true }
    override var occlusionState: NSWindow.OcclusionState { .visible }
}

final class Pages {
    private var views: [Int: WKWebView] = [:]
    private var windows: [Int: Unseen] = [:]
    private var people: [String: WKWebsiteDataStore] = [:]

    func obey(_ order: [String: Any]) {
        let id = order["id"] as! Int
        let page = order["page"] as! Int
        let say = { (value: Any?, error: String?) in
            let answer: [String: Any] = ["id": id, "value": value ?? NSNull(), "error": error ?? NSNull()]
            let line = try! JSONSerialization.data(withJSONObject: answer)
            FileHandle.standardOutput.write(line + Data("\n".utf8))
        }
        if order["do"] as! String == "open" {
            open(page, order)
            return say(nil, nil)
        }
        let view = views[page]!, window = windows[page]!
        switch order["do"] as! String {
        case "go":
            view.load(URLRequest(url: URL(string: order["url"] as! String)!))
        case "size":
            window.setContentSize(size(order))
        case "look":
            window.appearance = look(order)
        case "mouse":
            click(at: NSPoint(x: order["x"] as! Int, y: order["y"] as! Int), in: view, window)
        case "key":
            press(order, in: view, window)
        case "close":
            view.stopLoading()
            views[page] = nil
            windows[page] = nil
        case "shot":
            return view.takeSnapshot(with: nil) { picture, error in
                let bits = picture?.tiffRepresentation.flatMap { NSBitmapImageRep(data: $0) }
                let png = bits?.representation(using: .png, properties: [:])
                say(png?.base64EncodedString(), error?.localizedDescription)
            }
        default:
            let code = "return await (\(order["code"] as! String))"
            return view.callAsyncJavaScript(code, arguments: [:], in: nil, in: .page) { result in
                switch result {
                case .success(let value):
                    say(value, nil)
                case .failure(let error):
                    let why = (error as NSError).userInfo["WKJavaScriptExceptionMessage"] as? String
                    say(nil, why ?? error.localizedDescription)
                }
            }
        }
        say(nil, nil)
    }

    private func size(_ order: [String: Any]) -> NSSize {
        NSSize(width: order["width"] as! Int, height: order["height"] as! Int)
    }

    /// Without this the pages would look like the Mac they run on: dark on one, light on the next.
    private func look(_ order: [String: Any]) -> NSAppearance? {
        NSAppearance(named: order["dark"] as! Bool ? .darkAqua : .aqua)
    }

    private func open(_ page: Int, _ order: [String: Any]) {
        let setup = WKWebViewConfiguration()
        let person = order["person"] as! String
        people[person] = people[person] ?? .nonPersistent()
        setup.websiteDataStore = people[person]!
        setup.preferences.inactiveSchedulingPolicy = .none
        setup.preferences.tabFocusesLinks = true  // Safari: "Press Tab to highlight each item"
        if order["forgetful"] as! Bool {  // Safari: "Block all cookies"
            setup.preferences.setValue(2, forKey: "storageBlockingPolicy")
        }
        for script in order["before"] as! [String] {
            setup.userContentController.addUserScript(
                WKUserScript(source: script, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        }
        let place = NSRect(origin: .zero, size: size(order))
        let window = Unseen(contentRect: place, styleMask: [], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.appearance = look(order)
        window.contentView = WKWebView(frame: place, configuration: setup)
        window.makeFirstResponder(window.contentView)
        windows[page] = window
        views[page] = window.contentView as? WKWebView
    }

    private func click(at spot: NSPoint, in view: WKWebView, _ window: Unseen) {
        for kind in [NSEvent.EventType.mouseMoved, .leftMouseDown, .leftMouseUp] {
            let event = NSEvent.mouseEvent(
                with: kind, location: NSPoint(x: spot.x, y: view.frame.height - spot.y), modifierFlags: [],
                timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: window.windowNumber,
                context: nil, eventNumber: 0, clickCount: 1, pressure: 1)!
            switch kind {
            case .mouseMoved: view.mouseMoved(with: event)
            case .leftMouseDown: view.mouseDown(with: event)
            default: view.mouseUp(with: event)
            }
        }
    }

    private func press(_ order: [String: Any], in view: WKWebView, _ window: Unseen) {
        let text = order["text"] as! String
        for kind in [NSEvent.EventType.keyDown, .keyUp] {
            let event = NSEvent.keyEvent(
                with: kind, location: .zero, modifierFlags: order["shift"] as! Bool ? .shift : [],
                timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: window.windowNumber,
                context: nil, characters: text, charactersIgnoringModifiers: text, isARepeat: false,
                keyCode: UInt16(order["code"] as! Int))!
            if kind == .keyDown { view.keyDown(with: event) } else { view.keyUp(with: event) }
        }
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.prohibited)  // no icon in the Dock, never in front
let pages = Pages()
Thread.detachNewThread {
    while let line = readLine() {
        let order = try! JSONSerialization.jsonObject(with: Data(line.utf8)) as! [String: Any]
        DispatchQueue.main.async { pages.obey(order) }
    }
    exit(0)
}
app.run()
