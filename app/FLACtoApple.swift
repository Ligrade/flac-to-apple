// FLAC to Apple — petite app macOS (SwiftUI)
// Glisser un dossier d'album (ou le choisir) : l'app lance flac_to_apple.py
// (embarqué dans l'app) et affiche la progression.

import SwiftUI
import AppKit
import UniformTypeIdentifiers

// MARK: - Moteur : lance le script Python et lit sa sortie

@MainActor
final class Moteur: ObservableObject {
    enum Etat { case attente, enCours, termine }

    @Published var etat: Etat = .attente
    @Published var journal = ""
    @Published var albumEnCours = ""
    @Published var titreEnCours = ""
    @Published var progressionAlbums = (0, 0)   // (n, total)
    @Published var reussis = 0
    @Published var echecs = 0
    @Published var ignores = 0
    @Published var dossier: URL?

    private var process: Process?
    private var reste = ""   // bout de ligne pas encore terminé

    func lancer(_ url: URL) {
        guard etat != .enCours else { return }
        guard let script = Bundle.main.path(forResource: "flac_to_apple", ofType: "py") else {
            journal = "Script introuvable dans l'app."
            etat = .termine; return
        }
        dossier = url
        journal = ""; reste = ""
        albumEnCours = ""; titreEnCours = ""
        progressionAlbums = (0, 0)
        reussis = 0; echecs = 0; ignores = 0
        etat = .enCours

        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        p.arguments = ["-u", script, url.path]

        // Une app lancée depuis le Finder n'a pas le PATH du terminal :
        // on ajoute les emplacements habituels de ffmpeg.
        var env = ProcessInfo.processInfo.environment
        let home = NSHomeDirectory()
        env["PATH"] = ["\(home)/.local/bin", "/opt/homebrew/bin", "/usr/local/bin",
                       "/usr/bin", "/bin", env["PATH"] ?? ""].joined(separator: ":")
        env["PYTHONIOENCODING"] = "utf-8"
        p.environment = env

        let pipe = Pipe()
        p.standardOutput = pipe
        p.standardError = pipe
        pipe.fileHandleForReading.readabilityHandler = { [weak self] h in
            let data = h.availableData
            guard !data.isEmpty, let texte = String(data: data, encoding: .utf8) else { return }
            Task { @MainActor in self?.recevoir(texte) }
        }
        p.terminationHandler = { [weak self] _ in
            pipe.fileHandleForReading.readabilityHandler = nil
            let fin = pipe.fileHandleForReading.readDataToEndOfFile()
            Task { @MainActor in
                if let t = String(data: fin, encoding: .utf8), !t.isEmpty { self?.recevoir(t) }
                self?.recevoir("\n")
                self?.process = nil
                withAnimation(.spring(response: 0.45, dampingFraction: 0.8)) {
                    self?.etat = .termine
                }
            }
        }
        do {
            try p.run()
            process = p
        } catch {
            journal = "Impossible de lancer Python : \(error.localizedDescription)"
            etat = .termine
        }
    }

    /// Arrêt propre : SIGINT, pour que le script supprime son dossier temporaire.
    func arreter() { process?.interrupt() }

    func recommencer() {
        withAnimation(.easeInOut(duration: 0.35)) { etat = .attente }
        journal = ""; dossier = nil
    }

    private func recevoir(_ texte: String) {
        journal += texte
        let morceaux = (reste + texte).components(separatedBy: "\n")
        reste = morceaux.last ?? ""
        for ligne in morceaux.dropLast() { analyser(ligne) }
    }

    /// Repère album, titre et résumé dans la sortie du script.
    private func analyser(_ brute: String) {
        let ligne = brute.trimmingCharacters(in: .whitespaces)
        if ligne.hasPrefix("▶ Album "), let deux = ligne.range(of: " : ") {
            let compte = ligne[ligne.index(ligne.startIndex, offsetBy: 8)..<deux.lowerBound]
            let parts = compte.split(separator: "/").compactMap { Int($0) }
            if parts.count == 2 { progressionAlbums = (parts[0], parts[1]) }
            albumEnCours = String(ligne[deux.upperBound...])
            titreEnCours = ""
        } else if ligne.hasPrefix("["), let deux = ligne.range(of: " : ") {
            titreEnCours = String(ligne[deux.upperBound...])
        } else if ligne.hasPrefix("Attente de l'import") {
            titreEnCours = "Import dans Musique…"
        } else if let n = nombre(ligne, apres: "Albums réussis") {
            reussis = n
        } else if let n = nombre(ligne, apres: "Albums en échec") {
            echecs = n
        } else if let n = nombre(ligne, apres: "Titres ignorés") {
            ignores = n
        }
    }

    private func nombre(_ ligne: String, apres cle: String) -> Int? {
        guard ligne.hasPrefix(cle), let r = ligne.range(of: ":") else { return nil }
        return Int(ligne[r.upperBound...].trimmingCharacters(in: .whitespaces))
    }
}

// MARK: - Interface

struct ContentView: View {
    @EnvironmentObject var moteur: Moteur
    @State private var survol = false

    var body: some View {
        VStack(spacing: 0) {
            ZStack {
                switch moteur.etat {
                case .attente: zoneDepot.transition(.opacity)
                case .enCours: vueProgression.transition(.opacity)
                case .termine: VueFin().transition(.opacity)
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .padding(28)
        }
        .frame(minWidth: 460, minHeight: 440)
        .background(.background)
    }

    // Zone où l'on glisse le dossier
    private var zoneDepot: some View {
        VStack(spacing: 22) {
            ZStack {
                RoundedRectangle(cornerRadius: 22, style: .continuous)
                    .fill(survol ? Color.accentColor.opacity(0.08) : Color.primary.opacity(0.03))
                RoundedRectangle(cornerRadius: 22, style: .continuous)
                    .strokeBorder(survol ? Color.accentColor : Color.primary.opacity(0.18),
                                  style: StrokeStyle(lineWidth: 1.5, dash: [7, 6]))
                VStack(spacing: 14) {
                    Image(systemName: "music.note.list")
                        .font(.system(size: 46, weight: .light))
                        .foregroundStyle(survol ? Color.accentColor : .secondary)
                    Text("Glissez un album ici")
                        .font(.system(size: 22, weight: .semibold))
                    Text("Un dossier d'album, ou un dossier qui contient plusieurs albums.")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .multilineTextAlignment(.center)
                        .frame(maxWidth: 280)
                }
            }
            .animation(.easeOut(duration: 0.15), value: survol)
            .onDrop(of: [.fileURL], isTargeted: $survol) { fournisseurs in
                guard let f = fournisseurs.first else { return false }
                _ = f.loadObject(ofClass: URL.self) { url, _ in
                    guard let url else { return }
                    Task { @MainActor in moteur.lancer(dossierDe(url)) }
                }
                return true
            }

            Button("Choisir un dossier…", action: choisir)
                .controlSize(.large)
                .keyboardShortcut("o")
        }
    }

    private var vueProgression: some View {
        VStack(alignment: .leading, spacing: 18) {
            Text("Conversion en cours…")
                .font(.system(size: 22, weight: .semibold))
            let (n, total) = moteur.progressionAlbums
            ProgressView(value: Double(max(n - 1, 0)), total: Double(max(total, 1)))
            VStack(alignment: .leading, spacing: 6) {
                Text(total > 0 ? "Album \(n) sur \(total)" : "Préparation…")
                    .font(.caption).foregroundStyle(.secondary)
                Text(moteur.albumEnCours).font(.headline).lineLimit(1)
                Text(moteur.titreEnCours).font(.callout).foregroundStyle(.secondary).lineLimit(1)
            }
            journalView.frame(maxHeight: .infinity)
            HStack {
                Spacer()
                Button("Arrêter", role: .cancel) { moteur.arreter() }
            }
        }
    }

    private var journalView: some View {
        ScrollViewReader { proxy in
            ScrollView {
                Text(moteur.journal)
                    .font(.system(size: 11, design: .monospaced))
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(10)
                    .id("bas")
            }
            .background(Color.primary.opacity(0.04), in: RoundedRectangle(cornerRadius: 10))
            .onChange(of: moteur.journal) { proxy.scrollTo("bas", anchor: .bottom) }
        }
    }

    private func choisir() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        panel.prompt = "Convertir"
        panel.message = "Choisissez un dossier d'album (ou un dossier d'albums)"
        if panel.runModal() == .OK, let url = panel.url { moteur.lancer(url) }
    }
}

// MARK: - Animation de fin, puis retour à « Glissez un album ici »

struct VueFin: View {
    @EnvironmentObject var moteur: Moteur
    @State private var cercle: CGFloat = 0
    @State private var coche = false
    @State private var texte = false

    private var ok: Bool { moteur.echecs == 0 && moteur.reussis > 0 }
    private var couleur: Color { ok ? .green : .orange }
    private var message: String {
        if ok { return moteur.reussis > 1 ? "\(moteur.reussis) albums ajoutés à Musique" : "Ajouté à Musique" }
        if moteur.reussis == 0 && moteur.echecs == 0 { return "Aucun album converti" }
        return moteur.echecs > 1 ? "\(moteur.echecs) albums en échec" : "1 album en échec"
    }

    var body: some View {
        VStack(spacing: 22) {
            ZStack {
                // anneau qui se dessine
                Circle()
                    .trim(from: 0, to: cercle)
                    .stroke(couleur, style: StrokeStyle(lineWidth: 5, lineCap: .round))
                    .rotationEffect(.degrees(-90))
                    .frame(width: 96, height: 96)
                // coche (ou alerte) qui apparaît avec un rebond
                Image(systemName: ok ? "checkmark" : "exclamationmark")
                    .font(.system(size: 42, weight: .bold))
                    .foregroundStyle(couleur)
                    .scaleEffect(coche ? 1 : 0.3)
                    .opacity(coche ? 1 : 0)
            }
            Text(message)
                .font(.system(size: 20, weight: .semibold))
                .opacity(texte ? 1 : 0)
                .offset(y: texte ? 0 : 8)
        }
        .onAppear {
            withAnimation(.easeOut(duration: 0.5)) { cercle = 1 }
            withAnimation(.spring(response: 0.35, dampingFraction: 0.55).delay(0.35)) { coche = true }
            withAnimation(.easeOut(duration: 0.3).delay(0.5)) { texte = true }
        }
        .task {
            // un échec reste un peu plus longtemps à l'écran
            try? await Task.sleep(for: .seconds(ok ? 1.8 : 3.5))
            moteur.recommencer()
        }
    }
}

/// Si on dépose un fichier, on prend le dossier qui le contient.
func dossierDe(_ url: URL) -> URL {
    var estDossier: ObjCBool = false
    FileManager.default.fileExists(atPath: url.path, isDirectory: &estDossier)
    return estDossier.boolValue ? url : url.deletingLastPathComponent()
}

// MARK: - App (accepte aussi un dossier déposé sur l'icône du Dock)

final class Delegue: NSObject, NSApplicationDelegate {
    var moteur: Moteur?
    func application(_ app: NSApplication, open urls: [URL]) {
        guard let url = urls.first else { return }
        Task { @MainActor in self.moteur?.lancer(dossierDe(url)) }
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ app: NSApplication) -> Bool { true }
}

@main
struct FLACtoAppleApp: App {
    @NSApplicationDelegateAdaptor(Delegue.self) var delegue
    @StateObject private var moteur = Moteur()

    var body: some Scene {
        Window("FLAC to Apple", id: "principal") {
            ContentView()
                .environmentObject(moteur)
                .onAppear { delegue.moteur = moteur }
        }
        .windowResizability(.contentMinSize)
    }
}
