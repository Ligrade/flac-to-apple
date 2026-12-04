// Génère l'icône de l'app (PNG 1024 px) : « FLAC → ALAC » sur fond dégradé.
// Utilisation : swift icone.swift sortie.png
import AppKit

let taille: CGFloat = 1024
let image = NSImage(size: NSSize(width: taille, height: taille))
image.lockFocus()
let ctx = NSGraphicsContext.current!.cgContext

// --- Fond : carré arrondi façon macOS (grille Apple : 824 px, marge 100) ---
let cadre = NSRect(x: 100, y: 100, width: 824, height: 824)
let forme = NSBezierPath(roundedRect: cadre, xRadius: 185, yRadius: 185)

// Ombre portée douce sous l'icône
ctx.saveGState()
let ombre = NSShadow()
ombre.shadowColor = NSColor.black.withAlphaComponent(0.35)
ombre.shadowBlurRadius = 28
ombre.shadowOffset = NSSize(width: 0, height: -12)
ombre.set()
NSColor.black.setFill()
forme.fill()
ctx.restoreGState()

// Dégradé rose → rouge profond (famille de l'app Musique)
ctx.saveGState()
forme.addClip()
NSGradient(colors: [NSColor(red: 0.99, green: 0.30, blue: 0.42, alpha: 1),
                    NSColor(red: 0.96, green: 0.16, blue: 0.33, alpha: 1),
                    NSColor(red: 0.74, green: 0.06, blue: 0.27, alpha: 1)],
           atLocations: [0, 0.5, 1], colorSpace: .sRGB)!
    .draw(in: cadre, angle: -90)
// Reflet léger en haut
NSGradient(colors: [NSColor.white.withAlphaComponent(0.10),
                    NSColor.white.withAlphaComponent(0)])!
    .draw(in: NSRect(x: 100, y: 512, width: 824, height: 412), angle: -90)
ctx.restoreGState()

// Liseré intérieur très fin
NSColor.white.withAlphaComponent(0.12).setStroke()
let lisere = NSBezierPath(roundedRect: cadre.insetBy(dx: 2, dy: 2), xRadius: 183, yRadius: 183)
lisere.lineWidth = 4
lisere.stroke()

// --- Texte ---
func texte(_ s: String, taille: CGFloat, graisse: NSFont.Weight, couleur: NSColor,
           centreY: CGFloat, approche: CGFloat) {
    var police = NSFont.systemFont(ofSize: taille, weight: graisse)
    if let d = police.fontDescriptor.withDesign(.rounded),
       let p = NSFont(descriptor: d, size: taille) { police = p }
    let attrs: [NSAttributedString.Key: Any] = [.font: police, .foregroundColor: couleur,
                                                .kern: approche]
    let str = NSAttributedString(string: s, attributes: attrs)
    let t = str.size()
    // on retire l'approche du dernier caractère pour bien centrer
    let x = (1024 - (t.width - approche)) / 2
    str.draw(at: NSPoint(x: x, y: centreY - t.height / 2))
}

// « FLAC » : source, discret
texte("FLAC", taille: 128, graisse: .semibold,
      couleur: NSColor.white.withAlphaComponent(0.78), centreY: 700, approche: 22)

// Flèche vers le bas (SF Symbol)
let conf = NSImage.SymbolConfiguration(pointSize: 96, weight: .semibold)
    .applying(.init(paletteColors: [NSColor.white.withAlphaComponent(0.9)]))
if let fleche = NSImage(systemSymbolName: "arrow.down", accessibilityDescription: nil)?
    .withSymbolConfiguration(conf) {
    let s = fleche.size
    fleche.draw(in: NSRect(x: (1024 - s.width) / 2, y: 548 - s.height / 2,
                           width: s.width, height: s.height))
}

// « ALAC » : résultat, en grand
ctx.saveGState()
let ombreTexte = NSShadow()
ombreTexte.shadowColor = NSColor.black.withAlphaComponent(0.22)
ombreTexte.shadowBlurRadius = 18
ombreTexte.shadowOffset = NSSize(width: 0, height: -6)
ombreTexte.set()
texte("ALAC", taille: 205, graisse: .heavy, couleur: .white, centreY: 340, approche: 2)
ctx.restoreGState()

image.unlockFocus()
let rep = NSBitmapImageRep(data: image.tiffRepresentation!)!
try! rep.representation(using: .png, properties: [:])!
    .write(to: URL(fileURLWithPath: CommandLine.arguments[1]))
