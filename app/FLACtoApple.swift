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

    /// Un album, tel que le script le décrit.
    struct Album: Codable, Equatable {
        var titre = "", artiste = "", genre = "", titres = 0
        var pochette: String?
        var sousTitre: String {
            [titres > 1 ? "\(titres) titres" : "1 titre", genre].filter { !$0.isEmpty }.joined(separator: ", ")
        }
    }

    /// Le script demande un genre et attend la réponse.
    struct Question: Equatable {
        let album, artiste: String
        let genres: [String]
        let absent: Bool        // aucun genre dans les fichiers : ce sont des propositions
        let pochette: String?
    }

    @Published var etat: Etat = .attente
    @Published var album: Album?
    @Published var question: Question?
    /// Les 2 derniers albums importés, le plus récent d'abord.
    @Published var recents: [Album] = []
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
    private var entree: Pipe?   // pour répondre au script
    private var reste = Data()   // bout de ligne pas encore terminé
    private var dansResume = false

    /// Vignettes des pochettes, dans les caches de l'app.
    private let vignettes = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0]
        .appendingPathComponent(Bundle.main.bundleIdentifier ?? "flac-to-apple").appendingPathComponent("pochettes")

    init() {
        signal(SIGPIPE, SIG_IGN)   // répondre à un script déjà arrêté ne doit pas fermer l'app
        if let d = UserDefaults.standard.data(forKey: "recents"),
           let r = try? JSONDecoder().decode([Album].self, from: d) { recents = r }
        // Ne garde que les vignettes encore affichées
        let gardees = Set(recents.compactMap(\.pochette).map { ($0 as NSString).lastPathComponent })
        for f in (try? FileManager.default.contentsOfDirectory(at: vignettes, includingPropertiesForKeys: nil)) ?? []
        where !gardees.contains(f.lastPathComponent) { try? FileManager.default.removeItem(at: f) }
    }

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
        resultat = nil; album = nil; question = nil
        reussis = 0; echecs = 0; ignores = 0; attentes = 0
        lignesAlbums = []; lignesIgnores = []; dansResume = false
        etat = .enCours

        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        p.arguments = ["-u", script, "--app", vignettes.path] + urls.map(\.path)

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
        let entree = Pipe()
        p.standardInput = entree
        self.entree = entree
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
                question = nil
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

    /// Réponse à la question du genre. nil : garder les fichiers tels quels.
    func repondre(_ genre: String?) {
        guard question != nil else { return }
        let reponse: [String: Any] = ["genre": genre ?? NSNull()]
        if let d = try? JSONSerialization.data(withJSONObject: reponse) {
            try? entree?.fileHandleForWriting.write(contentsOf: d + Data("\n".utf8))
        }
        withAnimation(.easeOut(duration: 0.2)) { question = nil }
    }

    /// Lignes « @@{json} » du script : album en cours, question, album importé.
    private func evenement(_ json: Substring) {
        guard let o = try? JSONSerialization.jsonObject(with: Data(json.utf8)) as? [String: Any],
              let type = o["type"] as? String else { return }
        func texte(_ cle: String) -> String { o[cle] as? String ?? "" }
        if type == "genre" {
            withAnimation(.easeOut(duration: 0.2)) {
                question = Question(album: texte("album"), artiste: texte("artiste"),
                                    genres: o["genres"] as? [String] ?? [], absent: o["absent"] as? Bool ?? false,
                                    pochette: o["pochette"] as? String)
            }
            NSApp.requestUserAttention(.informationalRequest)
            return
        }
        let a = Album(titre: texte("titre"), artiste: texte("artiste"), genre: texte("genre"),
                      titres: o["titres"] as? Int ?? 0, pochette: o["pochette"] as? String)
        if type == "album" {
            album = a
        } else if type == "importe" {
            let autres = recents.filter { $0.titre != a.titre || $0.artiste != a.artiste }
            withAnimation(.easeOut(duration: 0.25)) { recents = Array(([a] + autres).prefix(2)) }
            garderRecents()
        }
    }

    /// Retire un album de « Derniers ajouts ». Rien ne change dans Musique.
    func oublier(_ a: Album) {
        withAnimation(.easeOut(duration: 0.2)) { recents.removeAll { $0.cle == a.cle } }
        garderRecents()
    }

    private func garderRecents() {
        UserDefaults.standard.set(try? JSONEncoder().encode(recents), forKey: "recents")
    }


    /// Décode par lignes entières : une lecture peut s'arrêter au milieu d'un accent.
    private func recevoir(_ octets: Data) {
        reste.append(octets)
        guard let fin = reste.lastIndex(of: UInt8(ascii: "\n")) else { return }
        let texte = String(decoding: reste[...fin], as: UTF8.self)
        reste = Data(reste[reste.index(after: fin)...])
        for ligne in texte.components(separatedBy: "\n").dropLast() {
            if ligne.hasPrefix("@@") { evenement(ligne.dropFirst(2)); continue }
            journal += ligne + "\n"
            analyser(ligne)
        }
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
    @State private var voirJournal = false
    @State private var genre = ""

    var body: some View {
        VStack(spacing: 0) {
            ZStack {
                switch moteur.etat {
                case .attente: zoneDepot.transition(.opacity)
                case .enCours: enCours.transition(.opacity)
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .padding(20)
            if !moteur.recents.isEmpty { derniersAjouts }
        }
        .frame(minWidth: 500, minHeight: 440)
        .background(.background)
        // On peut lâcher les dossiers n'importe où dans la fenêtre
        .onDrop(of: [.fileURL], isTargeted: $survol, perform: deposer)
        .sheet(isPresented: $voirDetails) { vueDetails }
    }

    // MARK: Accueil

    private var zoneDepot: some View {
        let actif = survol
        return VStack(spacing: 0) {
            OndeFleche(descend: actif)
                .frame(width: 76, height: 76)
                .padding(.bottom, 14)
            Text("Glissez un album ici")
                .font(.system(size: 22, weight: .semibold))
                .padding(.bottom, 5)
            Text("FLAC, M4A ou MP3. Un album, plusieurs, ou quelques titres.")
                .font(.system(size: 13))
                .foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
                .padding(.bottom, 18)
            Button("Choisir un dossier…", action: choisir)
                .buttonStyle(.borderedProminent)
                .tint(.rougeApp)
                .controlSize(.large)
                .keyboardShortcut("o")
            if let r = moteur.resultat {
                HStack(spacing: 12) {
                    BadgeResultat(resultat: r)
                    if r.details {
                        Button("Voir les détails") { voirDetails = true }.buttonStyle(.link)
                    }
                }
                .padding(.top, 18)
                .transition(.opacity)
            }
        }
        .padding(20)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background {
            RoundedRectangle(cornerRadius: 18, style: .continuous)
                .fill(actif ? Color.rougeApp.opacity(0.10) : Color.primary.opacity(0.03))
            RoundedRectangle(cornerRadius: 18, style: .continuous)
                .strokeBorder(actif ? Color.rougeApp : Color.primary.opacity(0.18),
                              style: StrokeStyle(lineWidth: 1.5, dash: actif ? [] : [7, 6]))
        }
        .animation(.easeOut(duration: 0.2), value: actif)
    }

    // MARK: Conversion

    private var enCours: some View {
        let q = moteur.question
        return HStack(spacing: 28) {
            Pochette(chemin: q != nil ? q?.pochette : moteur.album?.pochette, rayon: 12)
                .frame(minWidth: 130, maxWidth: 210)
                .shadow(color: .black.opacity((q != nil ? q?.pochette : moteur.album?.pochette) == nil ? 0 : 0.25), radius: 14, y: 8)
            VStack(alignment: .leading, spacing: 0) {
                Text(q?.album ?? moteur.album?.titre ?? "Lecture des titres…")
                    .font(.system(size: 22, weight: .semibold))
                    .lineLimit(2)
                Text(q?.artiste ?? moteur.album?.artiste ?? " ")
                    .font(.system(size: 14))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .padding(.top, 3)
                if let q { choixGenre(q) } else { progression }
            }
            .frame(minWidth: 260, maxWidth: 380, alignment: .leading)
            .layoutPriority(1)   // en fenêtre étroite, c'est la pochette qui rétrécit
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .animation(.easeOut(duration: 0.25), value: moteur.album)
    }

    private var progression: some View {
        let (n, total) = moteur.progressionAlbums
        let (t, titres) = moteur.progressionTitres
        let importe = titres > 0 && t == titres
        return VStack(alignment: .leading, spacing: 0) {
            Group {
                if importe || total == 0 { ProgressView().progressViewStyle(.linear).tint(.rougeApp) } else {
                    ProgressView(value: moteur.avancement)
                        .tint(.rougeApp)
                        .animation(.easeOut(duration: 0.3), value: moteur.avancement)
                }
            }
            .padding(.top, 20)
            HStack {
                Text(total == 0 ? "Préparation" : importe ? "Import dans Musique" : "Titre \(min(t + 1, max(titres, 1))) sur \(max(titres, 1))")
                Spacer()
                if total > 1 { Text("Album \(n) sur \(total)") }
            }
            .font(.system(size: 12, weight: .medium))
            .monospacedDigit()
            .padding(.top, 8)
            Text(importe || moteur.titreEnCours.isEmpty ? " " : nomTitre(moteur.titreEnCours))
                .font(.system(size: 12))
                .foregroundStyle(.secondary)
                .lineLimit(1)
                .truncationMode(.middle)
                .padding(.top, 2)
            HStack(spacing: 10) {
                Button("Arrêter", role: .cancel) { moteur.arreter() }
                Button("Journal") { voirJournal.toggle() }
                    .popover(isPresented: $voirJournal, arrowEdge: .bottom) {
                        journalView.frame(width: 420, height: 240).padding(12)
                    }
            }
            .padding(.top, 18)
        }
    }

    /// Question du genre, posée dans la fenêtre : propositions à cliquer, ou texte libre.
    private func choixGenre(_ q: Moteur.Question) -> some View {
        let choisi = genre.trimmingCharacters(in: .whitespaces)
        return VStack(alignment: .leading, spacing: 0) {
            Text(q.absent ? "Ces fichiers n'ont pas de genre. Lequel leur donner ?"
                          : "Ces fichiers ont plusieurs genres. Lequel garder ?")
                .font(.system(size: 13))
                .fixedSize(horizontal: false, vertical: true)
                .padding(.top, 18)
            if !q.genres.isEmpty {
                EnLigne(espace: 7) {
                    ForEach(q.genres, id: \.self) { g in
                        Button(g) { genre = g }
                            .buttonStyle(Puce(active: g.caseInsensitiveCompare(choisi) == .orderedSame))
                    }
                }
                .padding(.top, 11)
            }
            TextField("Autre genre", text: $genre)
                .textFieldStyle(.roundedBorder)
                .controlSize(.large)
                .padding(.top, 11)
                .onSubmit { if !choisi.isEmpty { moteur.repondre(choisi) } }
            // En fenêtre étroite, « Arrêter » passe dessous au lieu de couper les textes.
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 10) {
                    reponses(q, choisi)
                    Spacer()
                    Button("Arrêter", role: .cancel) { moteur.arreter() }
                }
                VStack(alignment: .leading, spacing: 8) {
                    HStack(spacing: 10) { reponses(q, choisi) }
                    Button("Arrêter", role: .cancel) { moteur.arreter() }
                }
            }
            .padding(.top, 16)
        }
        .onAppear { genre = q.genres.first ?? "" }
        .onChange(of: q) { genre = q.genres.first ?? "" }
    }

    @ViewBuilder private func reponses(_ q: Moteur.Question, _ choisi: String) -> some View {
        Button("Garder ce genre") { moteur.repondre(choisi) }
            .buttonStyle(.borderedProminent)
            .tint(.rougeApp)
            .keyboardShortcut(.defaultAction)
            .disabled(choisi.isEmpty)
        Button(q.absent ? "Sans genre" : "Garder tous") { moteur.repondre(nil) }
    }

    // MARK: Derniers ajouts

    private var derniersAjouts: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Derniers ajouts").font(.system(size: 13, weight: .semibold))
            HStack(spacing: 20) {
                ForEach(moteur.recents, id: \.self.cle) { a in
                    AjoutRecent(album: a) { moteur.oublier(a) }
                }
                if moteur.recents.count == 1 { Color.clear.frame(maxWidth: .infinity, maxHeight: 1) }
            }
        }
        .padding(.horizontal, 20)
        .padding(.top, 14)
        .padding(.bottom, 18)
        .background(Color.primary.opacity(0.04))
        .overlay(alignment: .top) { Divider() }
    }

    // MARK: Détails et journal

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
                            Text("Titres ignorés").fontWeight(.semibold)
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

    // MARK: Ouvrir et déposer

    private func choisir() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = true
        panel.allowsMultipleSelection = true
        panel.allowedContentTypes = [.folder, .mp3, .mpeg4Audio] + [UTType(filenameExtension: "flac")].compactMap { $0 }
        // Toujours le même dossier de départ, s'il est réglé :
        // defaults write fr.dynamicpage.flac-to-apple DossierImport "~/chemin"
        if let d = UserDefaults.standard.string(forKey: "DossierImport") {
            panel.directoryURL = URL(fileURLWithPath: (d as NSString).expandingTildeInPath, isDirectory: true)
        }
        panel.prompt = "Importer"
        panel.message = "Choisissez un ou plusieurs albums"
        if panel.runModal() == .OK { moteur.lancer(panel.urls) }
    }

    private func deposer(_ fournisseurs: [NSItemProvider]) -> Bool {
        let elements = fournisseurs.filter { $0.canLoadObject(ofClass: URL.self) }
        guard moteur.etat == .attente, !elements.isEmpty else { return false }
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

    /// « CD1/01 - Titre.flac » → « 01 - Titre »
    private func nomTitre(_ chemin: String) -> String {
        ((chemin as NSString).lastPathComponent as NSString).deletingPathExtension
    }
}

extension Moteur.Album { var cle: String { artiste + "\n" + titre } }

extension Color {
    /// Le rouge du logo, assez foncé pour porter du texte blanc.
    static let rougeApp = Color(red: 0.86, green: 0.13, blue: 0.28)
}

// MARK: - Éléments

/// Pochette carrée, ou le symbole de l'app s'il n'y en a pas.
struct Pochette: View {
    let chemin: String?
    let rayon: CGFloat

    var body: some View {
        Color.primary.opacity(0.07)
            .aspectRatio(1, contentMode: .fit)
            .overlay {
                if let chemin, let image = NSImage(contentsOfFile: chemin) {
                    Image(nsImage: image).resizable().interpolation(.high).scaledToFill()
                } else {
                    GeometryReader { g in
                        OndeFleche(descend: false).opacity(0.55)
                            .frame(width: g.size.width * 0.5, height: g.size.width * 0.5)
                            .position(x: g.size.width / 2, y: g.size.height / 2)
                    }
                }
            }
            .clipShape(RoundedRectangle(cornerRadius: rayon, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: rayon, style: .continuous)
                .strokeBorder(Color.primary.opacity(0.10), lineWidth: 0.5))
            .accessibilityHidden(true)
    }
}

/// Le symbole du logo : une onde dont la barre centrale est une flèche. Mêmes
/// proportions que app/icone.swift. `descend` : la flèche plonge au survol.
struct OndeFleche: View {
    let descend: Bool
    @Environment(\.accessibilityReduceMotion) private var sansAnimation

    var body: some View {
        GeometryReader { g in
            let u = min(g.size.width, g.size.height) / 600   // le symbole tient dans 600 unités
            ZStack {
                ForEach([-242.0, -122, 122, 242], id: \.self) { x in
                    let grande = abs(x) < 200
                    Capsule().fill(Color.rougeApp.opacity(grande ? 0.75 : 0.5))
                        .frame(width: 74 * u, height: (grande ? 262 : 160) * u)
                        .position(x: (300 + x) * u, y: (grande ? 201 : 218) * u)
                }
                Path { p in
                    p.move(to: CGPoint(x: 300 * u, y: 42 * u)); p.addLine(to: CGPoint(x: 300 * u, y: 550 * u))
                    p.move(to: CGPoint(x: 162 * u, y: 412 * u)); p.addLine(to: CGPoint(x: 300 * u, y: 550 * u))
                    p.addLine(to: CGPoint(x: 438 * u, y: 412 * u))
                }
                .stroke(Color.rougeApp, style: StrokeStyle(lineWidth: 84 * u, lineCap: .round, lineJoin: .round))
                .offset(y: descend && !sansAnimation ? 60 * u : 0)
            }
        }
        .aspectRatio(1, contentMode: .fit)
        .accessibilityHidden(true)
    }
}

/// Un album de « Derniers ajouts », avec une croix au survol pour le retirer de la liste.
struct AjoutRecent: View {
    let album: Moteur.Album
    let retirer: () -> Void
    @State private var survol = false
    @State private var survolCroix = false

    var body: some View {
        HStack(spacing: 12) {
            HStack(spacing: 12) {
                Pochette(chemin: album.pochette, rayon: 7).frame(width: 58, height: 58)
                VStack(alignment: .leading, spacing: 2) {
                    Text(album.titre).font(.system(size: 13, weight: .medium))
                    Text(album.artiste).font(.system(size: 12)).foregroundStyle(.secondary)
                    Text(album.sousTitre).font(.system(size: 12)).foregroundStyle(.secondary)
                }
                .lineLimit(1)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .help("\(album.titre), \(album.artiste)")
            .accessibilityElement(children: .combine)
            .accessibilityAction(named: "Retirer de la liste", retirer)
            // La place de la croix est réservée : le texte ne bouge pas au survol
            Button(action: retirer) {
                Image(systemName: "xmark")
                    .font(.system(size: 10, weight: .bold))
                    .foregroundStyle(survolCroix ? .primary : .secondary)
                    .frame(width: 22, height: 22)
                    .background(Color.primary.opacity(survolCroix ? 0.18 : 0.09), in: Circle())
                    .contentShape(Circle())
            }
            .buttonStyle(.plain)
            .onHover { survolCroix = $0 }
            .help("Retirer de la liste (l'album reste dans Musique)")
            .opacity(survol ? 1 : 0)
            .accessibilityHidden(true)
        }
        .contentShape(Rectangle())
        .onHover { survol = $0 }
        .animation(.easeOut(duration: 0.12), value: survol)
        .contextMenu { Button("Retirer de la liste", action: retirer) }
    }
}

/// Proposition de genre à cliquer.
struct Puce: ButtonStyle {
    let active: Bool
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 13, weight: .medium))
            .lineLimit(1)
            .padding(.horizontal, 12)
            .padding(.vertical, 6)
            .foregroundStyle(active ? Color.white : Color.primary)
            .background(active ? Color.rougeApp : Color.primary.opacity(configuration.isPressed ? 0.18 : 0.09), in: Capsule())
            .contentShape(Capsule())
    }
}

/// Range ses éléments à la suite, et passe à la ligne quand il n'y a plus de place.
struct EnLigne: Layout {
    let espace: CGFloat

    private func places(_ vues: Subviews, _ largeur: CGFloat) -> ([CGPoint], CGSize) {
        var points: [CGPoint] = [], x: CGFloat = 0, y: CGFloat = 0, ligne: CGFloat = 0, max: CGFloat = 0
        for v in vues {
            let t = v.sizeThatFits(ProposedViewSize(width: largeur, height: nil))
            if x > 0, x + t.width > largeur { x = 0; y += ligne + espace; ligne = 0 }
            points.append(CGPoint(x: x, y: y))
            x += t.width + espace
            ligne = Swift.max(ligne, t.height)
            max = Swift.max(max, x - espace)
        }
        return (points, CGSize(width: max, height: y + ligne))
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        places(subviews, proposal.width ?? .infinity).1
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        for (v, p) in zip(subviews, places(subviews, bounds.width).0) {
            v.place(at: CGPoint(x: bounds.minX + p.x, y: bounds.minY + p.y),
                    proposal: ProposedViewSize(width: bounds.width, height: nil))
        }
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
        .defaultSize(width: 720, height: 540)
    }
}
