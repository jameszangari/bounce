import AppKit

// Bounce app icon: anodized dark graphite squircle, macOS blue studio glow,
// and a curved 9:16 floating DAW frame with cool-neutral & blue arrangement bars.

let size = NSSize(width: 1024, height: 1024)
let image = NSImage(size: size)
image.lockFocus()

NSColor.clear.setFill()
NSRect(origin: .zero, size: size).fill()

// macOS squircle base
let bounds = NSRect(x: 72, y: 72, width: 880, height: 880)
let squircle = NSBezierPath(roundedRect: bounds, xRadius: 198, yRadius: 198)

NSGraphicsContext.saveGraphicsState()
squircle.addClip()

// Anodized graphite backdrop
NSGradient(
    starting: NSColor(calibratedRed: 0.16, green: 0.17, blue: 0.20, alpha: 1),
    ending: NSColor(calibratedRed: 0.07, green: 0.075, blue: 0.09, alpha: 1)
)!.draw(in: bounds, angle: -90)

// Soft macOS Blue studio backlight behind the floating window
let glow = NSGradient(
    colorsAndLocations:
        (NSColor(calibratedRed: 0.04, green: 0.52, blue: 1.0, alpha: 0.50), 0.0),
        (NSColor(calibratedRed: 0.04, green: 0.45, blue: 0.96, alpha: 0.18), 0.48),
        (NSColor(calibratedRed: 0.04, green: 0.40, blue: 0.90, alpha: 0.0), 1.0)
)!
glow.draw(
    fromCenter: NSPoint(x: 512, y: 540),
    radius: 20,
    toCenter: NSPoint(x: 512, y: 512),
    radius: 440,
    options: []
)

// Subtle top specular sheen
NSGradient(
    starting: NSColor.white.withAlphaComponent(0.08),
    ending: NSColor.white.withAlphaComponent(0.0)
)!.draw(in: NSRect(x: 72, y: 560, width: 880, height: 392), angle: -90)

NSGraphicsContext.restoreGraphicsState()

// Crisp outer rim
NSColor.white.withAlphaComponent(0.14).setStroke()
squircle.lineWidth = 4
squircle.stroke()

// Curved 9:16 floating DAW window
let panel = NSBezierPath()
panel.move(to: NSPoint(x: 318, y: 786))
panel.curve(to: NSPoint(x: 706, y: 786), controlPoint1: NSPoint(x: 424, y: 742), controlPoint2: NSPoint(x: 600, y: 742))
panel.curve(to: NSPoint(x: 706, y: 238), controlPoint1: NSPoint(x: 734, y: 600), controlPoint2: NSPoint(x: 734, y: 424))
panel.curve(to: NSPoint(x: 318, y: 238), controlPoint1: NSPoint(x: 600, y: 288), controlPoint2: NSPoint(x: 424, y: 288))
panel.curve(to: NSPoint(x: 318, y: 786), controlPoint1: NSPoint(x: 290, y: 424), controlPoint2: NSPoint(x: 290, y: 600))
panel.close()

// Deep ambient shadow under the floating window
NSGraphicsContext.saveGraphicsState()
let shadow = NSShadow()
shadow.shadowColor = NSColor(calibratedRed: 0.0, green: 0.02, blue: 0.08, alpha: 0.65)
shadow.shadowBlurRadius = 56
shadow.shadowOffset = NSSize(width: 0, height: -28)
shadow.set()
NSColor(calibratedRed: 0.09, green: 0.10, blue: 0.125, alpha: 1).setFill()
panel.fill()
NSGraphicsContext.restoreGraphicsState()

// Inner dark glass gradient & arrangement bars
NSGraphicsContext.saveGraphicsState()
panel.addClip()

NSGradient(
    starting: NSColor(calibratedRed: 0.13, green: 0.145, blue: 0.18, alpha: 1),
    ending: NSColor(calibratedRed: 0.075, green: 0.08, blue: 0.10, alpha: 1)
)!.draw(in: NSRect(x: 280, y: 220, width: 464, height: 580), angle: -90)

// Subtle DAW track lane dividers
NSColor.white.withAlphaComponent(0.05).setStroke()
for y in stride(from: 330, through: 690, by: 90) {
    let line = NSBezierPath()
    line.move(to: NSPoint(x: 280, y: CGFloat(y)))
    line.line(to: NSPoint(x: 744, y: CGFloat(y)))
    line.lineWidth = 2
    line.stroke()
}

// Arrangement clips in macOS blue + cool neutrals
let clips: [(CGFloat, CGFloat, CGFloat, NSColor)] = [
    (348, 636, 196, NSColor(calibratedRed: 0.04, green: 0.52, blue: 1.0, alpha: 1)),      // macOS blue
    (562, 636, 118, NSColor(calibratedRed: 0.35, green: 0.78, blue: 0.98, alpha: 0.9)),  // sky accent
    (392, 546, 256, NSColor(calibratedRed: 0.85, green: 0.87, blue: 0.90, alpha: 0.88)), // crisp neutral
    (348, 456, 148, NSColor(calibratedRed: 0.42, green: 0.45, blue: 0.52, alpha: 0.85)), // mid slate
    (514, 456, 166, NSColor(calibratedRed: 0.04, green: 0.52, blue: 1.0, alpha: 1)),     // macOS blue
    (418, 366, 212, NSColor(calibratedRed: 0.65, green: 0.68, blue: 0.74, alpha: 0.85))  // soft silver
]
for clip in clips {
    clip.3.setFill()
    NSBezierPath(roundedRect: NSRect(x: clip.0, y: clip.1, width: clip.2, height: 54), xRadius: 13, yRadius: 13).fill()
}

// Subtle playhead line through the arrangement
NSColor.white.withAlphaComponent(0.75).setFill()
NSBezierPath(roundedRect: NSRect(x: 492, y: 270, width: 4, height: 484), xRadius: 2, yRadius: 2).fill()

NSGraphicsContext.restoreGraphicsState()

// Crisp glass rim on the floating frame
NSColor(calibratedRed: 0.45, green: 0.72, blue: 1.0, alpha: 0.42).setStroke()
panel.lineWidth = 6
panel.stroke()

image.unlockFocus()
let bitmap = NSBitmapImageRep(data: image.tiffRepresentation!)!
try bitmap.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: CommandLine.arguments[1]))
