import AppKit
import MonitorCore

extension Level {
    var nsColor: NSColor {
        NSColor(srgbRed: rgb.red, green: rgb.green, blue: rgb.blue, alpha: 1)
    }
}

/// The menu bar item: a chip, dim while no model is loaded; while one is, the
/// chip and "12.4G 31%" in the fill colour (context fill, else model memory
/// against the GPU limit), with a red "!" when model memory spilled.
///
/// Drawn by a handler, so `labelColor` follows the menu bar's light or dark
/// appearance; not a template image, so the colours stay.
enum StatusImage {
    static func make(_ summary: StatusSummary, pulseDim: Bool) -> NSImage {
        let height: CGFloat = 18
        let iconWidth: CGFloat = 18
        let font = NSFont.monospacedDigitSystemFont(ofSize: 12, weight: .medium)
        let text = summary.text.map { attributed($0, font: font, level: summary.level, pulseDim: pulseDim) }
        let textWidth = text.map { ceil($0.size().width) + 4 } ?? 0
        let image = NSImage(size: NSSize(width: iconWidth + textWidth, height: height), flipped: false) { rect in
            let chipColor: NSColor
            if summary.active {
                chipColor = (summary.level?.nsColor ?? NSColor.controlAccentColor).withAlphaComponent(pulseDim ? 0.45 : 1)
            } else {
                chipColor = NSColor.labelColor.withAlphaComponent(0.45)
            }
            let configuration = NSImage.SymbolConfiguration(pointSize: 14, weight: .regular)
                .applying(NSImage.SymbolConfiguration(paletteColors: [chipColor]))
            if let chip = NSImage(systemSymbolName: "cpu", accessibilityDescription: nil)?
                .withSymbolConfiguration(configuration) {
                let size = chip.size
                chip.draw(in: NSRect(x: (iconWidth - size.width) / 2, y: (rect.height - size.height) / 2,
                                     width: size.width, height: size.height))
            }
            if let text {
                let size = text.size()
                text.draw(at: NSPoint(x: iconWidth + 3, y: (rect.height - size.height) / 2))
            }
            return true
        }
        image.isTemplate = false
        image.accessibilityDescription = summary.text ?? "Maprisma LLM Monitor"
        return image
    }

    private static func attributed(_ text: String, font: NSFont, level: Level?, pulseDim: Bool) -> NSAttributedString {
        let color = (level?.nsColor ?? NSColor.labelColor).withAlphaComponent(pulseDim ? 0.45 : 1)
        let result = NSMutableAttributedString(string: text, attributes: [.font: font, .foregroundColor: color])
        let mark = (text as NSString).range(of: "!")
        if mark.location != NSNotFound {
            result.addAttributes([.foregroundColor: Level.red.nsColor,
                                  .font: NSFont.monospacedDigitSystemFont(ofSize: 12, weight: .heavy)], range: mark)
        }
        return result
    }
}
