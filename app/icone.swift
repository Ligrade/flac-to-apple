// Génère l'icône de l'app (PNG 1024 px) : une onde sonore dont la barre
// centrale est une flèche vers le bas (le son arrive dans Musique). Sans texte, pour
// rester lisible en 16 px.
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

// --- Symbole ---
/// Barre verticale de l'onde, aux bouts ronds.
func barre(x: CGFloat, bas: CGFloat, haut: CGFloat, opacite: CGFloat) {
    let largeur: CGFloat = 74
    NSColor.white.withAlphaComponent(opacite).setFill()
    NSBezierPath(roundedRect: NSRect(x: x - largeur / 2, y: bas, width: largeur, height: haut - bas),
                 xRadius: largeur / 2, yRadius: largeur / 2).fill()
}
for cote: CGFloat in [-1, 1] {
    barre(x: 512 + cote * 242, bas: 520, haut: 680, opacite: 0.72)
    barre(x: 512 + cote * 122, bas: 486, haut: 748, opacite: 0.88)
}

// Barre centrale : la flèche, d'un seul tracé
let fleche = NSBezierPath()
fleche.lineWidth = 84
fleche.lineCapStyle = .round
fleche.lineJoinStyle = .round
fleche.move(to: NSPoint(x: 512, y: 776))
fleche.line(to: NSPoint(x: 512, y: 268))
fleche.move(to: NSPoint(x: 374, y: 406))
fleche.line(to: NSPoint(x: 512, y: 268))
fleche.line(to: NSPoint(x: 650, y: 406))
NSColor.white.setStroke()
fleche.stroke()

image.unlockFocus()
let rep = NSBitmapImageRep(data: image.tiffRepresentation!)!
try! rep.representation(using: .png, properties: [:])!
    .write(to: URL(fileURLWithPath: CommandLine.arguments[1]))
