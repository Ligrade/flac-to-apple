// FLAC to AppleMusic — petite app macOS (SwiftUI)
// Glisser un dossier d'album (ou le choisir) : l'app lance flac_to_apple.py
// (embarqué dans l'app) et affiche la progression.

import SwiftUI
import AppKit
import UniformTypeIdentifiers

// MARK: - Moteur : lance le script Python et lit sa sortie

@MainActor
final class Moteur: ObservableObject {
    enum Etat { case attente, enCours }

    /// Résultat du dernier lancement, affiché en badge sur l'écran de départ.
    struct Resultat: Equatable {
        let ok: Bool
        let message: String
        var details = false   // quelque chose à lire : le badge reste, avec « Voir les détails »
        let id = UUID()
    }

    @Published var etat: Etat = .attente
    @Published var journal = ""
    @Published var albumEnCours = ""
    @Published var titreEnCours = ""
    @Published var progressionAlbums = (0, 0)   // (n, total)
    @Published var progressionTitres = (0, 0)   // (n, total) dans l'album en cours
    @Published var resultat: Resultat?
    @Published var reussis = 0
    @Published var echecs = 0
    @Published var ignores = 0
    @Published var attentes = 0
    /// Albums en échec ou en attente (avec la raison) et titres ignorés, tirés du résumé.
    @Published var lignesAlbums: [String] = []
    @Published var lignesIgnores: [String] = []
    @Published var dossier: URL?

    private var process: Process?
    private var reste = Data()   // bout de ligne pas encore terminé
    private var dansResume = false

    /// Avancement global de 0 à 1 : albums finis + part de l'album en cours.
    var avancement: Double {
        let (a, totalA) = progressionAlbums
        guard totalA > 0 else { return 0 }
        let (t, totalT) = progressionTitres
        let partAlbum = totalT > 0 ? Double(t) / Double(totalT) : 0
        return min(1, (Double(max(a - 1, 0)) + partAlbum) / Double(totalA))
    }

    func lancer(_ urls: [URL]) {
        guard etat != .enCours, !urls.isEmpty else { return }
        guard let script = Bundle.main.path(forResource: "flac_to_apple", ofType: "py") else {
            resultat = Resultat(ok: false, message: "Script introuvable dans l'app.")
            return
        }
        dossier = urls.first
        journal = ""; reste = Data()
        albumEnCours = ""; titreEnCours = ""
        progressionAlbums = (0, 0); progressionTitres = (0, 0)
        resultat = nil
        reussis = 0; echecs = 0; ignores = 0; attentes = 0
        lignesAlbums = []; lignesIgnores = []; dansResume = false
        etat = .enCours

        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        p.arguments = ["-u", script] + urls.map(\.path)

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
            guard !data.isEmpty else { return }
            Task { @MainActor in self?.recevoir(data) }
        }
        p.terminationHandler = { [weak self] _ in
            // Pas de readDataToEndOfFile ici : il attend que plus personne ne tienne le tube
            // ouvert, et peut bloquer pour toujours la fenêtre sur « Conversion en cours ».
            // On laisse le lecteur ci-dessus livrer les dernières lignes, puis on termine.
            Task { @MainActor in self?.finir(apres: 0.4) }
        }
        do {
            try p.run()
            process = p
            surveiller(p)
        } catch {
            etat = .attente
            resultat = Resultat(ok: false, message: "Impossible de lancer Python : \(error.localizedDescription)")
        }
    }

    /// Filet de sécurité : si macOS ne signale pas la fin du script, on la voit quand même.
    private func surveiller(_ p: Process) {
        Task { @MainActor [weak self] in
            while let self, self.etat == .enCours, self.process === p {
                try? await Task.sleep(nanoseconds: 1_000_000_000)
                if !p.isRunning { self.finir(apres: 0.4); return }
            }
        }
    }

    /// Fin du script : on laisse arriver les dernières lignes, puis retour à l'écran de départ
    /// avec le résultat en badge. Sans effet si c'est déjà fait.
    private func finir(apres delai: Double) {
        guard etat == .enCours, process != nil else { return }
        let p = process
        process = nil
        Task { @MainActor in
            try? await Task.sleep(nanoseconds: UInt64(delai * 1_000_000_000))
            (p?.standardOutput as? Pipe)?.fileHandleForReading.readabilityHandler = nil
            recevoir(Data("\n".utf8))
            // Le code de sortie fait foi : 0 = tout est passé, 130 = arrêté, sinon échec.
            let code = (p?.isRunning == false) ? p?.terminationStatus : nil
            let ok = (code == 0 || code == nil) && echecs == 0 && attentes == 0 && reussis > 0
            var message: String
            if code == 130 {
                message = "Conversion arrêtée"
            } else if ok {
                message = reussis > 1 ? "\(reussis) albums ajoutés à Musique" : "C'est ajouté à Musique"
            } else if attentes > 0 && echecs == 0 {
                message = attentes > 1 ? "\(attentes) albums en attente d'import dans Musique"
                                       : "1 album en attente d'import dans Musique"
            } else if reussis == 0 && echecs == 0 && code != 0 && code != nil && code != 1 {
                message = "La conversion a échoué"
            } else if reussis == 0 && echecs == 0 {
                message = "Aucun album converti"
            } else {
                message = echecs > 1 ? "\(echecs) albums en échec" : "1 album en échec"
            }
            if ignores > 0 { message += ignores > 1 ? " · \(ignores) titres ignorés" : " · 1 titre ignoré" }
            let r = Resultat(ok: ok, message: message, details: code != 130 && (!ok || ignores > 0))
            withAnimation(.spring(response: 0.45, dampingFraction: 0.8)) {
                resultat = r
                etat = .attente
            }
            // Le badge disparaît au bout de 5 s (sauf si un autre album a été lancé entre-temps).
            // S'il y a des détails à lire, il reste jusqu'au prochain lancement.
            if r.details { return }
            try? await Task.sleep(nanoseconds: 5_000_000_000)
            if resultat == r {
                withAnimation(.easeInOut(duration: 0.4)) { resultat = nil }
            }
        }
    }

    /// Arrêt propre : SIGINT, pour que le script supprime son dossier temporaire.
    func arreter() { process?.interrupt() }


    /// Décode par lignes entières : une lecture peut s'arrêter au milieu d'un accent.
    private func recevoir(_ octets: Data) {
        reste.append(octets)
        guard let fin = reste.lastIndex(of: UInt8(ascii: "\n")) else { return }
        let texte = String(decoding: reste[...fin], as: UTF8.self)
        reste = Data(reste[reste.index(after: fin)...])
        journal += texte
        for ligne in texte.components(separatedBy: "\n").dropLast() { analyser(ligne) }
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
            progressionTitres = (0, 0)
        } else if ligne.hasPrefix("["), let fin = ligne.firstIndex(of: "]"), let deux = ligne.range(of: " : ") {
            // « [3/9] Conversion : titre » : le titre 3 commence, donc 2 sont finis
            let parts = ligne[ligne.index(after: ligne.startIndex)..<fin].split(separator: "/").compactMap { Int($0) }
            if parts.count == 2 { progressionTitres = (parts[0] - 1, parts[1]) }
            titreEnCours = String(ligne[deux.upperBound...])
        } else if ligne.hasPrefix("Attente de l'import") {
            progressionTitres = (progressionTitres.1, progressionTitres.1)
            titreEnCours = "Import dans Musique…"
        } else if let n = nombre(ligne, apres: "Albums réussis") {
            reussis = n
            dansResume = true
        } else if let n = nombre(ligne, apres: "Albums en attente") {
            attentes = n
        } else if let n = nombre(ligne, apres: "Albums en échec") {
            echecs = n
        } else if let n = nombre(ligne, apres: "Titres ignorés") {
            ignores = n
        } else if dansResume, ligne.hasPrefix("✗ ") || ligne.hasPrefix("… ") {
            lignesAlbums.append(String(ligne.dropFirst(2)))
        } else if dansResume, ligne.hasPrefix("– ") {
            lignesIgnores.append(String(ligne.dropFirst(2)))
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
    @State private var voirDetails = false

    var body: some View {
        VStack(spacing: 0) {
            ZStack {
                switch moteur.etat {
                case .attente: zoneDepot.transition(.opacity)
                case .enCours: vueProgression.transition(.opacity)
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
                let elements = fournisseurs.filter { $0.canLoadObject(ofClass: URL.self) }
                guard !elements.isEmpty else { return false }
                // Le chargement doit démarrer ici, avant de rendre la main au système.
                // Tous les dossiers déposés partent ensuite ensemble, dans un seul lancement.
                let groupe = DispatchGroup()
                var dossiers = [URL?](repeating: nil, count: elements.count)
                for (i, element) in elements.enumerated() {
                    groupe.enter()
                    _ = element.loadObject(ofClass: URL.self) { url, _ in
                        DispatchQueue.main.async {
                            dossiers[i] = url
                            groupe.leave()
                        }
                    }
                }
                groupe.notify(queue: .main) {
                    let prets = dossiers.compactMap { $0 }
                    Task { @MainActor in moteur.lancer(prets) }
                }
                return true
            }

            Button("Choisir un dossier…", action: choisir)
                .controlSize(.large)
                .keyboardShortcut("o")

            if let r = moteur.resultat {
                VStack(spacing: 10) {
                    BadgeResultat(resultat: r)
                    if r.details {
                        Button("Voir les détails") { voirDetails = true }
                            .buttonStyle(.link)
                    }
                }
                .transition(.scale(scale: 0.85).combined(with: .opacity))
            }
        }
        .sheet(isPresented: $voirDetails) { vueDetails }
    }

    private var vueProgression: some View {
        VStack(alignment: .leading, spacing: 18) {
            Text("Conversion en cours…")
                .font(.system(size: 22, weight: .semibold))
            let (n, total) = moteur.progressionAlbums
            ProgressView(value: moteur.avancement)
                .animation(.easeOut(duration: 0.3), value: moteur.avancement)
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

    /// Ce qui n'est pas passé, avec la raison, puis le journal complet.
    private var vueDetails: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text(moteur.resultat?.message ?? "Détails")
                .font(.system(size: 17, weight: .semibold))
            if !moteur.lignesAlbums.isEmpty || !moteur.lignesIgnores.isEmpty {
                ScrollView {
                    VStack(alignment: .leading, spacing: 6) {
                        ForEach(Array(moteur.lignesAlbums.enumerated()), id: \.offset) { Text($1) }
                        if !moteur.lignesIgnores.isEmpty {
                            Text("Titres ignorés (format non pris en charge)").fontWeight(.semibold)
                            ForEach(Array(moteur.lignesIgnores.enumerated()), id: \.offset) { Text($1) }
                        }
                    }
                    .font(.callout)
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .frame(maxHeight: 130)
            }
            journalView.frame(maxHeight: .infinity)
            HStack {
                Spacer()
                Button("Fermer") { voirDetails = false }.keyboardShortcut(.defaultAction)
            }
        }
        .padding(20)
        .frame(width: 440, height: 400)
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
        if panel.runModal() == .OK, let url = panel.url { moteur.lancer([url]) }
    }
}

// MARK: - Badge de fin, sur l'écran de départ

struct BadgeResultat: View {
    let resultat: Moteur.Resultat
    @State private var coche = false

    private var couleur: Color { resultat.ok ? .green : .orange }

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: resultat.ok ? "checkmark.circle.fill" : "exclamationmark.triangle.fill")
                .font(.system(size: 20, weight: .semibold))
                .foregroundStyle(couleur)
                .scaleEffect(coche ? 1 : 0.3)
                .opacity(coche ? 1 : 0)
            Text(resultat.message)
                .font(.system(size: 14, weight: .semibold))
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 10)
        .background(couleur.opacity(0.12), in: Capsule())
        .overlay(Capsule().strokeBorder(couleur.opacity(0.35), lineWidth: 1))
        .onAppear {
            withAnimation(.spring(response: 0.35, dampingFraction: 0.55).delay(0.15)) { coche = true }
        }
    }
}

// MARK: - App (accepte aussi un dossier déposé sur l'icône du Dock)

final class Delegue: NSObject, NSApplicationDelegate {
    var moteur: Moteur?
    func application(_ app: NSApplication, open urls: [URL]) {
        Task { @MainActor in self.moteur?.lancer(urls) }
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ app: NSApplication) -> Bool { true }
}

@main
struct FLACtoAppleApp: App {
    @NSApplicationDelegateAdaptor(Delegue.self) var delegue
    @StateObject private var moteur = Moteur()

    var body: some Scene {
        Window("FLAC to AppleMusic", id: "principal") {
            ContentView()
                .environmentObject(moteur)
                .onAppear { delegue.moteur = moteur }
        }
        .windowResizability(.contentMinSize)
    }
}
