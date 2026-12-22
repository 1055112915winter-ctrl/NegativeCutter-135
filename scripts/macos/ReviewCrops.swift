import AppKit
import CoreImage
import Foundation

struct Box {
    var l: CGFloat
    var t: CGFloat
    var r: CGFloat
    var b: CGFloat

    static let minSpan: CGFloat = 0.005

    mutating func clampEdges() {
        l = min(1, max(0, l))
        r = min(1, max(0, r))
        t = min(1, max(0, t))
        b = min(1, max(0, b))
        if r - l < Box.minSpan { r = min(1, l + Box.minSpan) }
        if l > r - Box.minSpan { l = max(0, r - Box.minSpan) }
        if b - t < Box.minSpan { b = min(1, t + Box.minSpan) }
        if t > b - Box.minSpan { t = max(0, b - Box.minSpan) }
    }

    mutating func move(dx: CGFloat, dy: CGFloat) {
        let w = r - l
        let h = b - t
        let nl = min(1 - w, max(0, l + dx))
        let nt = min(1 - h, max(0, t + dy))
        l = nl; r = nl + w
        t = nt; b = nt + h
    }

    mutating func resize(mode: String, dx: CGFloat, dy: CGFloat) {
        if mode.contains("w") { l = min(r - Box.minSpan, max(0, l + dx)) }
        if mode.contains("e") { r = max(l + Box.minSpan, min(1, r + dx)) }
        if mode.contains("n") { t = min(b - Box.minSpan, max(0, t + dy)) }
        if mode.contains("s") { b = max(t + Box.minSpan, min(1, b + dy)) }
    }
}

final class FlippedView: NSView {
    override var isFlipped: Bool { true }
}

final class CropCanvasView: NSView {
    var image: NSImage
    var boxes: [Box]
    var selected: Int = 0
    var onChange: (() -> Void)?
    var onSelect: ((Int) -> Void)?
    var onCancel: (() -> Void)?

    private var dragMode: String?
    private var dragStart = CGPoint.zero
    private var dragOrigin = Box(l: 0, t: 0, r: 1, b: 1)

    init(image: NSImage, boxes: [Box]) {
        self.image = image
        self.boxes = boxes
        super.init(frame: NSRect(x: 0, y: 0, width: 720, height: 600))
        wantsLayer = true
        layer?.backgroundColor = NSColor(calibratedWhite: 0.11, alpha: 1).cgColor
        layer?.cornerRadius = 6
    }

    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }
    override var acceptsFirstResponder: Bool { true }

    private func imageRect() -> NSRect {
        let avail = bounds.insetBy(dx: 14, dy: 14)
        let s = image.size
        guard s.width > 0, s.height > 0, avail.width > 0, avail.height > 0 else { return bounds }
        let scale = min(avail.width / s.width, avail.height / s.height)
        let w = s.width * scale, h = s.height * scale
        return NSRect(x: avail.midX - w / 2, y: avail.midY - h / 2, width: w, height: h)
    }

    private func viewRect(_ b: Box) -> NSRect {
        let ir = imageRect()
        return NSRect(x: ir.minX + b.l * ir.width,
                      y: ir.maxY - b.b * ir.height,
                      width: (b.r - b.l) * ir.width,
                      height: (b.b - b.t) * ir.height)
    }

    private func handles(_ vr: NSRect) -> [(String, NSPoint)] {
        let mx = vr.midX, my = vr.midY
        return [
            ("nw", NSPoint(x: vr.minX, y: vr.maxY)),
            ("n", NSPoint(x: mx, y: vr.maxY)),
            ("ne", NSPoint(x: vr.maxX, y: vr.maxY)),
            ("e", NSPoint(x: vr.maxX, y: my)),
            ("se", NSPoint(x: vr.maxX, y: vr.minY)),
            ("s", NSPoint(x: mx, y: vr.minY)),
            ("sw", NSPoint(x: vr.minX, y: vr.minY)),
            ("w", NSPoint(x: vr.minX, y: my)),
        ]
    }

    private func normPoint(_ p: NSPoint) -> CGPoint {
        let ir = imageRect()
        guard ir.width > 0, ir.height > 0 else { return .zero }
        let nx = min(1, max(0, (p.x - ir.minX) / ir.width))
        let ny = min(1, max(0, (ir.maxY - p.y) / ir.height))
        return CGPoint(x: nx, y: ny)
    }

    override func draw(_ dirtyRect: NSRect) {
        super.draw(dirtyRect)
        NSColor(calibratedWhite: 0.11, alpha: 1).setFill()
        bounds.fill()
        let ir = imageRect()
        NSGraphicsContext.current?.imageInterpolation = .high
        image.draw(in: ir, from: NSRect.zero, operation: .sourceOver, fraction: 1.0)
        let font = NSFont.boldSystemFont(ofSize: 12)
        for (i, box) in boxes.enumerated() {
            let vr = viewRect(box)
            let color = (i == selected) ? NSColor.systemBlue : NSColor(calibratedRed: 1.0, green: 0.48, blue: 0.27, alpha: 1)
            color.withAlphaComponent(0.10).setFill()
            vr.fill()
            let path = NSBezierPath(rect: vr.insetBy(dx: 1, dy: 1))
            path.lineWidth = (i == selected) ? 3 : 1.8
            color.setStroke()
            path.stroke()

            let badge = NSRect(x: vr.minX + 2, y: vr.maxY - 22, width: 24, height: 20)
            color.setFill()
            badge.fill()
            ("\(i + 1)" as NSString).draw(at: NSPoint(x: vr.minX + 8, y: vr.maxY - 19), withAttributes: [
                .font: font, .foregroundColor: NSColor.white,
            ])
            if i == selected {
                for (_, center) in handles(vr) {
                    let hr = NSRect(x: center.x - 5, y: center.y - 5, width: 10, height: 10)
                    NSColor.white.setFill()
                    hr.fill()
                    let hp = NSBezierPath(rect: hr)
                    hp.lineWidth = 2
                    color.setStroke()
                    hp.stroke()
                }
            }
        }
    }

    override func mouseDown(with event: NSEvent) {
        window?.makeFirstResponder(self)
        let p = convert(event.locationInWindow, from: nil)
        let vr = viewRect(boxes[selected])
        for (mode, center) in handles(vr) where abs(center.x - p.x) < 9 && abs(center.y - p.y) < 9 {
            dragMode = mode
            dragStart = normPoint(p)
            dragOrigin = boxes[selected]
            return
        }
        for i in boxes.indices.reversed() {
            let br = viewRect(boxes[i])
            if br.contains(p) {
                selected = i
                onSelect?(i)
                dragMode = "move"
                dragStart = normPoint(p)
                dragOrigin = boxes[i]
                needsDisplay = true
                onChange?()
                return
            }
        }
    }

    override func mouseDragged(with event: NSEvent) {
        guard let mode = dragMode else { return }
        let cur = normPoint(convert(event.locationInWindow, from: nil))
        let dx = cur.x - dragStart.x, dy = cur.y - dragStart.y
        var box = dragOrigin
        if mode == "move" { box.move(dx: dx, dy: dy) } else { box.resize(mode: mode, dx: dx, dy: dy) }
        box.clampEdges()
        boxes[selected] = box
        needsDisplay = true
        onChange?()
    }

    override func mouseUp(with event: NSEvent) {
        dragMode = nil
    }

    override func keyDown(with event: NSEvent) {
        let step: CGFloat = event.modifierFlags.contains(.shift) ? 0.01 : 0.002
        var box = boxes[selected]
        switch event.keyCode {
        case 123: box.move(dx: -step, dy: 0)
        case 124: box.move(dx: step, dy: 0)
        case 125: box.move(dx: 0, dy: step)
        case 126: box.move(dx: 0, dy: -step)
        case 53: onCancel?(); return
        default: super.keyDown(with: event); return
        }
        boxes[selected] = box
        needsDisplay = true
        onChange?()
    }
}

final class ReviewController: NSObject, NSWindowDelegate {
    let outputURL: URL
    var sourceWidth: CGFloat
    var sourceHeight: CGFloat
    var initialBoxes: [Box]
    let baseImage: NSImage
    var invertedImage: NSImage?
    var isInverted = false
    let allowEditFrames: Bool
    let allowInvert: Bool
    var redetectSpec: (String, [String])?
    var formatPopup: NSPopUpButton?
    var framesField: NSTextField?
    var redetectButton: NSButton?
    var window: NSWindow!
    var canvas: CropCanvasView!
    var popup: NSPopUpButton!
    var fields: [NSTextField] = []
    var finished = false

    init(request: [String: Any], outputURL: URL) throws {
        self.outputURL = outputURL
        let imagePath = request["imagePath"] as? String ?? ""
        guard let img = NSImage(contentsOfFile: imagePath), img.size.width > 0 else {
            throw NSError(domain: "ReviewCrops", code: 1, userInfo: [NSLocalizedDescriptionKey: "无法读取缩略图"])
        }
        self.baseImage = img
        self.allowEditFrames = (request["allowEditFrames"] as? Bool) ?? false
        self.allowInvert = (request["allowInvert"] as? Bool) ?? false
        if let rd = request["redetect"] as? [String: Any],
           let exe = rd["executable"] as? String,
           let args = rd["args"] as? [String] {
            self.redetectSpec = (exe, args)
        } else {
            self.redetectSpec = nil
        }
        let sw = CGFloat((request["sourceWidth"] as? NSNumber)?.doubleValue ?? 1000)
        let sh = CGFloat((request["sourceHeight"] as? NSNumber)?.doubleValue ?? 1000)
        self.sourceWidth = sw
        self.sourceHeight = sh
        var boxes: [Box] = []
        for item in request["frames"] as? [[String: Any]] ?? [] {
            let l = (item["relativeLeft"] as? NSNumber)?.doubleValue.cg ?? CGFloat((item["left"] as? NSNumber)?.doubleValue ?? 0) / max(1, sw)
            let r = (item["relativeRight"] as? NSNumber)?.doubleValue.cg ?? CGFloat((item["right"] as? NSNumber)?.doubleValue ?? Double(sw)) / max(1, sw)
            let t = (item["relativeTop"] as? NSNumber)?.doubleValue.cg ?? CGFloat((item["top"] as? NSNumber)?.doubleValue ?? 0) / max(1, sh)
            let b = (item["relativeBottom"] as? NSNumber)?.doubleValue.cg ?? CGFloat((item["bottom"] as? NSNumber)?.doubleValue ?? Double(sh)) / max(1, sh)
            var box = Box(l: l, t: t, r: r, b: b)
            box.clampEdges()
            boxes.append(box)
        }
        guard !boxes.isEmpty else {
            throw NSError(domain: "ReviewCrops", code: 2, userInfo: [NSLocalizedDescriptionKey: "没有可复核的框"])
        }
        self.initialBoxes = boxes
        super.init()

        let aspect = img.size.height / max(1, img.size.width)
        let screenW = NSScreen.main?.visibleFrame.width ?? 1512
        let canvasW = min(1200, max(760, floor(screenW * 0.70) - 260))
        let canvasH = min(820, max(220, ceil(canvasW * aspect)))
        let sidebarW: CGFloat = 224
        let totalW = canvasW + sidebarW + 48
        let provisionalH: CGFloat = 1400
        let content = FlippedView(frame: NSRect(x: 0, y: 0, width: totalW, height: provisionalH))
        let win = NSWindow(contentRect: content.frame,
                           styleMask: [.titled, .closable, .resizable],
                           backing: .buffered, defer: false)
        win.title = (request["title"] as? String) ?? "框位拖拽微调"
        win.contentView = content
        win.delegate = self

        let cv = CropCanvasView(image: img, boxes: boxes)
        cv.frame = NSRect(x: 16, y: 16, width: canvasW, height: canvasH)
        content.addSubview(cv)
        self.canvas = cv

        var y: CGFloat = 24
        let x: CGFloat = canvasW + 28
        let innerW: CGFloat = sidebarW - 12
        let labelSel = NSTextField(labelWithString: "选中帧")
        labelSel.frame = NSRect(x: x, y: y, width: innerW, height: 22)
        content.addSubview(labelSel)
        y += 28
        let pp = NSPopUpButton(frame: NSRect(x: x, y: y, width: innerW, height: 28), pullsDown: false)
        for i in boxes.indices { pp.addItem(withTitle: "第 \(i + 1) 帧") }
        pp.target = self
        pp.action = #selector(popupChanged)
        content.addSubview(pp)
        self.popup = pp
        y += 44

        let edgeTitle = NSTextField(labelWithString: "边界 · px")
        edgeTitle.frame = NSRect(x: x, y: y, width: innerW, height: 22)
        content.addSubview(edgeTitle)
        y += 28
        let names = ["上", "下", "左", "右"]
        let pxFormatter = NumberFormatter()
        pxFormatter.numberStyle = .decimal
        pxFormatter.usesGroupingSeparator = false
        pxFormatter.maximumFractionDigits = 0
        for i in 0..<4 {
            let lab = NSTextField(labelWithString: names[i])
            lab.frame = NSRect(x: x, y: y + 3, width: 24, height: 22)
            content.addSubview(lab)
            let field = NSTextField(frame: NSRect(x: x + 30, y: y, width: innerW - 30, height: 26))
            field.formatter = pxFormatter
            field.textColor = .labelColor
            field.isEditable = true
            field.isSelectable = true
            field.alignment = .right
            field.target = self
            field.action = #selector(fieldEdited)
            field.tag = i
            content.addSubview(field)
            self.fields.append(field)
            y += 34
        }
        y += 10
        let gap: CGFloat = 10
        let halfW = floor((innerW - gap) / 2)
        let reset = NSButton(title: "重置全部", target: self, action: #selector(resetAll))
        reset.bezelStyle = .rounded
        if allowInvert {
            reset.frame = NSRect(x: x, y: y, width: halfW, height: 30)
            content.addSubview(reset)
            let inv = NSButton(title: "切换正负片", target: self, action: #selector(toggleInvert))
            inv.frame = NSRect(x: x + halfW + gap, y: y, width: innerW - halfW - gap, height: 30)
            inv.bezelStyle = .rounded
            content.addSubview(inv)
        } else {
            reset.frame = NSRect(x: x, y: y, width: innerW, height: 30)
            content.addSubview(reset)
        }
        y += 40

        if allowEditFrames {
            let del = NSButton(title: "删除本帧", target: self, action: #selector(removeBox))
            del.frame = NSRect(x: x, y: y, width: halfW, height: 30)
            del.bezelStyle = .rounded
            content.addSubview(del)
            let add = NSButton(title: "新增一帧", target: self, action: #selector(addBox))
            add.frame = NSRect(x: x + halfW + gap, y: y, width: innerW - halfW - gap, height: 30)
            add.bezelStyle = .rounded
            content.addSubview(add)
            y += 40
        }

        if let spec = redetectSpec {
            let rdLabel = NSTextField(labelWithString: "画幅 · 帧数")
            rdLabel.frame = NSRect(x: x, y: y, width: innerW, height: 22)
            content.addSubview(rdLabel)
            y += 26
            let fp = NSPopUpButton(frame: NSRect(x: x, y: y, width: innerW - 118, height: 26), pullsDown: false)
            for t in ["自动", "35mm", "645", "6x6", "6x7", "6x8", "6x9"] { fp.addItem(withTitle: t) }
            content.addSubview(fp)
            self.formatPopup = fp
            let nf = NSTextField(frame: NSRect(x: x + (innerW - 118) + 6, y: y, width: 52, height: 26))
            nf.stringValue = "\(boxes.count)"
            nf.alignment = .center
            content.addSubview(nf)
            self.framesField = nf
            let rb = NSButton(title: "重测", target: self, action: #selector(redetect))
            rb.frame = NSRect(x: x + (innerW - 118) + 64, y: y - 1, width: 56, height: 28)
            rb.bezelStyle = .rounded
            content.addSubview(rb)
            self.redetectButton = rb
            _ = spec
            y += 38
        }

        let finalH = max(canvasH + 32, y + 52)
        content.frame = NSRect(x: 0, y: 0, width: totalW, height: finalH)
        win.setContentSize(NSSize(width: totalW, height: finalH))

        let cancel = NSButton(title: "取消", target: self, action: #selector(cancelAction))
        cancel.frame = NSRect(x: x, y: y, width: halfW, height: 32)
        cancel.bezelStyle = .rounded
        cancel.keyEquivalent = "\u{1b}"
        content.addSubview(cancel)

        let ok = NSButton(title: "确认框位", target: self, action: #selector(confirmAction))
        ok.frame = NSRect(x: x + halfW + gap, y: y, width: innerW - halfW - gap, height: 32)
        ok.bezelStyle = .rounded
        ok.keyEquivalent = "\r"
        content.addSubview(ok)

        self.window = win
        cv.onChange = { [weak self] in self?.refreshFields() }
        cv.onSelect = { [weak self] idx in self?.popup.selectItem(at: idx); self?.refreshFields() }
        cv.onCancel = { [weak self] in self?.cancelAction() }
        refreshFields()
    }

    private func writeResult(_ payload: [String: Any]) {
        guard !finished else { return }
        finished = true
        do {
            let data = try JSONSerialization.data(withJSONObject: payload, options: [])
            try data.write(to: outputURL, options: [.atomic])
        } catch {
            NSLog("ReviewCrops write failed: \(error)")
        }
        window.delegate = nil
        window.close()
        NSApp.terminate(nil)
    }

    func windowWillClose(_ notification: Notification) {
        if !finished { writeResult(["status": "canceled"]) }
    }

    @objc func popupChanged() {
        let idx = popup.indexOfSelectedItem
        if idx >= 0 && idx < canvas.boxes.count { canvas.selected = idx; canvas.needsDisplay = true }
        refreshFields()
    }

    @objc func fieldEdited() {
        guard canvas.selected >= 0, canvas.selected < canvas.boxes.count else { return }
        let i = canvas.selected
        var b = canvas.boxes[i]
        let w = Double(sourceWidth), h = Double(sourceHeight)
        let top = fields[0].doubleValue / h
        let bottom = fields[1].doubleValue / h
        let left = fields[2].doubleValue / w
        let right = fields[3].doubleValue / w
        b.t = CGFloat(top); b.b = CGFloat(bottom)
        b.l = CGFloat(left); b.r = CGFloat(right)
        b.clampEdges()
        canvas.boxes[i] = b
        canvas.needsDisplay = true
        refreshFields()
    }

    func refreshFields() {
        guard fields.count == 4, !canvas.boxes.isEmpty, canvas.selected >= 0, canvas.selected < canvas.boxes.count else { return }
        let b = canvas.boxes[canvas.selected]
        let values = [
            Double(b.t * CGFloat(sourceHeight)),
            Double(b.b * CGFloat(sourceHeight)),
            Double(b.l * CGFloat(sourceWidth)),
            Double(b.r * CGFloat(sourceWidth)),
        ]
        for i in 0..<4 { fields[i].stringValue = String(format: "%.0f", values[i]) }
        window.title = (window.title.components(separatedBy: " · ").first ?? window.title) + " · 第 \(canvas.selected + 1)/\(canvas.boxes.count) 帧"
    }

    @objc func resetAll() {
        canvas.boxes = initialBoxes
        canvas.selected = 0
        reloadPopup()
        canvas.needsDisplay = true
        refreshFields()
    }

    func reloadPopup() {
        guard !canvas.boxes.isEmpty else { return }
        popup.removeAllItems()
        for i in canvas.boxes.indices { popup.addItem(withTitle: "第 \(i + 1) 帧") }
        canvas.selected = min(max(0, canvas.selected), canvas.boxes.count - 1)
        popup.selectItem(at: canvas.selected)
    }

    @objc func toggleInvert() {
        if invertedImage == nil { invertedImage = ReviewController.invertedCopy(of: baseImage) }
        guard let inv = invertedImage else { return }
        isInverted.toggle()
        canvas.image = isInverted ? inv : baseImage
        canvas.needsDisplay = true
    }

    static func invertedCopy(of image: NSImage) -> NSImage? {
        guard let tiff = image.tiffRepresentation, let ci = CIImage(data: tiff),
              let filter = CIFilter(name: "CIColorInvert") else { return nil }
        filter.setValue(ci, forKey: kCIInputImageKey)
        guard let out = filter.outputImage else { return nil }
        let context = CIContext()
        guard let cg = context.createCGImage(out, from: ci.extent) else { return nil }
        return NSImage(cgImage: cg, size: image.size)
    }

    @objc func addBox() {
        guard !canvas.boxes.isEmpty else { return }
        var b = canvas.boxes[canvas.selected]
        b.move(dx: 0.03, dy: 0)
        canvas.boxes.append(b)
        canvas.selected = canvas.boxes.count - 1
        reloadPopup()
        canvas.needsDisplay = true
        refreshFields()
    }

    @objc func removeBox() {
        guard canvas.boxes.count > 1 else { return }
        canvas.boxes.remove(at: canvas.selected)
        reloadPopup()
        canvas.needsDisplay = true
        refreshFields()
    }

    @objc func redetect() {
        guard let spec = redetectSpec, let nf = framesField, let fp = formatPopup else { return }
        let n = max(0, nf.integerValue)
        let fmt = fp.indexOfSelectedItem == 0 ? "auto" : (fp.titleOfSelectedItem ?? "auto")
        redetectButton?.isEnabled = false
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let p = Process()
            p.executableURL = URL(fileURLWithPath: spec.0)
            p.arguments = spec.1 + ["--frames", String(n), "--format", fmt]
            let outPipe = Pipe()
            let errPipe = Pipe()
            p.standardOutput = outPipe
            p.standardError = errPipe
            var payload: [String: Any]?
            var errMsg = ""
            do {
                try p.run()
                let data = outPipe.fileHandleForReading.readDataToEndOfFile()
                _ = errPipe.fileHandleForReading.readDataToEndOfFile()
                p.waitUntilExit()
                if p.terminationStatus == 0, let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                    payload = obj
                } else if let rawObj = try? JSONSerialization.jsonObject(with: data),
                          let dict = rawObj as? [String: Any], let e = dict["error"] as? String {
                    errMsg = e
                } else {
                    errMsg = "重新检测失败"
                }
            } catch {
                errMsg = error.localizedDescription
            }
            DispatchQueue.main.async {
                guard let self = self else { return }
                self.redetectButton?.isEnabled = true
                if let obj = payload, obj["ok"] as? Bool == true,
                   let sw = (obj["sourceWidth"] as? NSNumber)?.doubleValue,
                   let sh = (obj["sourceHeight"] as? NSNumber)?.doubleValue,
                   let list = obj["frames"] as? [[String: Any]], !list.isEmpty {
                    var newBoxes: [Box] = []
                    for item in list {
                        let l = (item["relativeLeft"] as? NSNumber)?.doubleValue.cg ?? 0.05
                        let r = (item["relativeRight"] as? NSNumber)?.doubleValue.cg ?? 0.95
                        let t = (item["relativeTop"] as? NSNumber)?.doubleValue.cg ?? 0.05
                        let b = (item["relativeBottom"] as? NSNumber)?.doubleValue.cg ?? 0.95
                        var box = Box(l: l, t: t, r: r, b: b)
                        box.clampEdges()
                        newBoxes.append(box)
                    }
                    self.sourceWidth = CGFloat(sw)
                    self.sourceHeight = CGFloat(sh)
                    self.canvas.boxes = newBoxes
                    self.initialBoxes = newBoxes
                    self.canvas.selected = 0
                    self.reloadPopup()
                    self.canvas.needsDisplay = true
                    self.refreshFields()
                } else {
                    let alert = NSAlert()
                    alert.messageText = "重测失败"
                    alert.informativeText = errMsg
                    alert.runModal()
                }
            }
        }
    }

    @objc func cancelAction() {
        writeResult(["status": "canceled"])
    }

    @objc func confirmAction() {
        let frames: [[String: Any]] = canvas.boxes.enumerated().map { (idx, b) in
            [
                "position": idx,
                "relativeLeft": Double(b.l),
                "relativeRight": Double(b.r),
                "relativeTop": Double(b.t),
                "relativeBottom": Double(b.b),
            ]
        }
        writeResult(["status": "confirmed", "frames": frames])
    }

    func run() {
        window.level = .floating
        window.center()
        window.makeKeyAndOrderFront(nil)
        window.makeFirstResponder(canvas)
        NSApp.activate(ignoringOtherApps: true)
        NSApp.run()
    }
}

extension Double {
    var cg: CGFloat { CGFloat(self) }
}

func runSelfTest() -> Bool {
    var b = Box(l: 0.1, t: 0.1, r: 0.3, b: 0.4)
    b.move(dx: 0.05, dy: -0.05)
    guard abs(b.l - 0.15) < 1e-6 && abs(b.t - 0.05) < 1e-6 && abs((b.r - b.l) - 0.2) < 1e-6 else { return false }
    b.move(dx: 1.0, dy: 0)
    guard abs(b.r - 1.0) < 1e-6 && abs(b.l - 0.8) < 1e-6 else { return false }
    b.resize(mode: "e", dx: -0.95, dy: 0)
    guard b.r - b.l >= Box.minSpan - 1e-6 else { return false }
    return true
}

let args = CommandLine.arguments
if args.contains("--self-test") {
    if runSelfTest() {
        print("ReviewCrops self-test: PASS")
        exit(0)
    } else {
        fputs("ReviewCrops self-test: FAIL\n", stderr)
        exit(1)
    }
}

func argValue(_ flag: String) -> String? {
    guard let i = args.firstIndex(of: flag), i + 1 < args.count else { return nil }
    return args[i + 1]
}

guard let reqPath = argValue("--request"), let outPath = argValue("--output"),
      let data = try? Data(contentsOf: URL(fileURLWithPath: reqPath)),
      let req = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
    fputs("Usage: NegativeCutterReview --request req.json --output res.json\n", stderr)
    exit(2)
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
do {
    let controller = try ReviewController(request: req, outputURL: URL(fileURLWithPath: outPath))
    controller.run()
} catch {
    fputs("ReviewCrops error: \(error.localizedDescription)\n", stderr)
    exit(1)
}
