// Pochettes musique : stocke les pochettes des albums importés avec FLAC to AppleMusic
// pour que MusicRPC puisse les montrer dans Discord (qui n'accepte qu'une URL publique).
//   GET/HEAD /<clé>.jpg  public
//   PUT      /<clé>.jpg  avec « Authorization: Bearer <CLE_ENVOI> »
const CHEMIN = /^\/([0-9a-f]{16})\.jpg$/;
const TAILLE_MAX = 2 * 1024 * 1024;

export default {
  async fetch(request, env) {
    const m = new URL(request.url).pathname.match(CHEMIN);
    if (!m) return new Response("Introuvable", { status: 404 });
    const cle = m[1];

    if (request.method === "GET" || request.method === "HEAD") {
      const image = await env.POCHETTES.get(cle, "arrayBuffer");
      if (!image) return new Response("Introuvable", { status: 404 });
      const entetes = {
        "Content-Type": "image/jpeg",
        "Content-Length": String(image.byteLength),
        "Cache-Control": "public, max-age=86400",
      };
      return new Response(request.method === "HEAD" ? null : image, { headers: entetes });
    }

    if (request.method === "PUT") {
      const attendu = `Bearer ${env.CLE_ENVOI}`;
      const recu = request.headers.get("Authorization") || "";
      if (!env.CLE_ENVOI || !(await egal(recu, attendu))) {
        return new Response("Non autorisé", { status: 401 });
      }
      const image = await request.arrayBuffer();
      const octets = new Uint8Array(image);
      if (image.byteLength < 3 || image.byteLength > TAILLE_MAX
          || octets[0] !== 0xff || octets[1] !== 0xd8 || octets[2] !== 0xff) {
        return new Response("JPEG attendu (2 Mo max)", { status: 400 });
      }
      await env.POCHETTES.put(cle, image);
      return new Response(null, { status: 204 });
    }

    return new Response("Méthode non autorisée", { status: 405, headers: { Allow: "GET, HEAD, PUT" } });
  },
};

// Comparaison à temps constant (via les empreintes SHA-256).
async function egal(a, b) {
  const enc = new TextEncoder();
  const [ha, hb] = await Promise.all([a, b].map((s) => crypto.subtle.digest("SHA-256", enc.encode(s))));
  const x = new Uint8Array(ha), y = new Uint8Array(hb);
  let diff = 0;
  for (let i = 0; i < x.length; i++) diff |= x[i] ^ y[i];
  return diff === 0;
}
