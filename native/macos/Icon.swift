// Build artwork at every pixel density from the same simple vector paths.
import AppKit
let folder = URL(fileURLWithPath: CommandLine.arguments[1])
try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
for base in [16, 32, 128, 256, 512] {
    for zoom in [1, 2] {
        let n = base * zoom
        let image = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: n, pixelsHigh: n, bitsPerSample: 8,
                         samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                         bytesPerRow: 0, bitsPerPixel: 0)!
        NSGraphicsContext.saveGraphicsState()
        let ctx = NSGraphicsContext(bitmapImageRep: image)!
        NSGraphicsContext.current = ctx
        ctx.cgContext.scaleBy(x: CGFloat(n) / 100, y: CGFloat(n) / 100)
        let box = NSBezierPath(roundedRect: NSRect(x: 8, y: 8, width: 84, height: 84), xRadius: 20, yRadius: 20)
        NSGradient(starting: NSColor(srgbRed: 0.1, green: 0.25, blue: 0.38, alpha: 1),
                   ending: NSColor(srgbRed: 0.04, green: 0.1, blue: 0.21, alpha: 1))!.draw(in: box, angle: -72)
        let mint = NSColor(srgbRed: 0.41, green: 0.95, blue: 0.82, alpha: 1)
        mint.setStroke()
        for radius: CGFloat in [18, 30] {
            let path = NSBezierPath()
            path.appendArc(withCenter: NSPoint(x: 50, y: 50), radius: radius, startAngle: 87, endAngle: 385)
            path.lineWidth = 4.7
            path.lineCapStyle = .round
            path.stroke()
        }
        let line = NSBezierPath()
        line.move(to: NSPoint(x: 50, y: 50))
        line.line(to: NSPoint(x: 71, y: 73))
        line.lineWidth = 5
        line.lineCapStyle = .round
        NSColor.white.setStroke()
        line.stroke()
        NSColor.white.setFill()
        NSBezierPath(ovalIn: NSRect(x: 44, y: 44, width: 12, height: 12)).fill()
        mint.setFill()
        NSBezierPath(ovalIn: NSRect(x: 65, y: 67, width: 12, height: 12)).fill()
        NSGraphicsContext.restoreGraphicsState()
        let name = "icon_\(base)x\(base)" + (zoom == 2 ? "@2x" : "") + ".png"
        try image.representation(using: .png, properties: [:])!.write(to: folder.appendingPathComponent(name))
    }
}
