// Utilidades compartilhadas pelas telas.
const GAV = (() => {
  let offsetMs = 0; // relógio do servidor - relógio local
  let fuso; // fuso da loja (config.json); undefined = fuso do navegador

  function definirFuso(tz) { if (tz) fuso = tz; }
  const diaChave = (d) => d.toLocaleDateString("en-CA", { timeZone: fuso });

  const moeda0 = new Intl.NumberFormat("pt-BR", { style: "currency", currency: "BRL", maximumFractionDigits: 0 });
  const moeda2 = new Intl.NumberFormat("pt-BR", { style: "currency", currency: "BRL" });
  const int = new Intl.NumberFormat("pt-BR");

  function sincronizarRelogio(isoServidor) {
    if (!isoServidor) return;
    const t = Date.parse(isoServidor);
    if (!Number.isNaN(t)) offsetMs = t - Date.now();
  }
  const agora = () => new Date(Date.now() + offsetMs);

  function dur(seg, { curto = false } = {}) {
    seg = Math.max(0, Math.round(seg || 0));
    const d = Math.floor(seg / 86400), h = Math.floor((seg % 86400) / 3600), m = Math.floor((seg % 3600) / 60);
    if (d > 0) return h ? `${d}d ${h}h` : `${d}d`;
    if (h > 0) return curto || !m ? `${h}h` : `${h}h${String(m).padStart(2, "0")}`;
    return `${m}min`;
  }

  function cronometro(seg) {
    seg = Math.max(0, Math.floor(seg || 0));
    const h = Math.floor(seg / 3600), m = Math.floor((seg % 3600) / 60), s = seg % 60;
    const mm = String(m).padStart(2, "0"), ss = String(s).padStart(2, "0");
    return h ? `${h}:${mm}:${ss}` : `${m}:${ss}`;
  }

  const desde = (iso) => (iso ? (agora() - Date.parse(iso)) / 1000 : 0);

  function hora(iso) {
    if (!iso) return "";
    return new Date(iso).toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit", timeZone: fuso });
  }

  function quando(iso) {
    if (!iso) return "";
    const d = new Date(iso), hoje = agora();
    const mesmoDia = (a, b) => diaChave(a) === diaChave(b);
    const amanha = new Date(hoje.getTime() + 86400000);
    const ontem = new Date(hoje.getTime() - 86400000);
    if (mesmoDia(d, hoje)) return `hoje ${hora(iso)}`;
    if (mesmoDia(d, amanha)) return `amanhã ${hora(iso)}`;
    if (mesmoDia(d, ontem)) return `ontem ${hora(iso)}`;
    return d.toLocaleDateString("pt-BR", { day: "2-digit", month: "2-digit", timeZone: fuso }) + " " + hora(iso);
  }

  const relogioTexto = () => agora().toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit", timeZone: fuso });
  function dataTexto(opcoes = { weekday: "long", day: "numeric", month: "long" }) {
    const t = agora().toLocaleDateString("pt-BR", { ...opcoes, timeZone: fuso });
    return t.charAt(0).toUpperCase() + t.slice(1);
  }
  const hojeISO = () => diaChave(agora());

  function esc(s) {
    return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  async function api(caminho, opcoes = {}) {
    const r = await fetch(caminho, {
      headers: { "Content-Type": "application/json" },
      ...opcoes,
      body: opcoes.body ? JSON.stringify(opcoes.body) : undefined,
    });
    let dados = null;
    try { dados = await r.json(); } catch (_) { /* sem corpo */ }
    if (!r.ok) throw new Error((dados && dados.detail) || `Erro ${r.status}`);
    return dados;
  }

  function whatsapp(telefone, texto) {
    let n = String(telefone || "").replace(/\D/g, "");
    if (!n) return null;
    if (n.length <= 11) n = "55" + n;
    return `https://wa.me/${n}?text=${encodeURIComponent(texto)}`;
  }

  /** Conecta no fluxo em tempo real com reconexão e plano B por polling. */
  function aoVivo(aoReceber, { aoMudarConexao = () => {} } = {}) {
    let ultimo = 0, es = null;
    const receber = (dados) => { ultimo = Date.now(); aoMudarConexao(true); aoReceber(dados); };
    const conectar = () => {
      if (es) es.close();
      es = new EventSource("/api/stream");
      es.addEventListener("painel", (e) => { try { receber(JSON.parse(e.data)); } catch (err) { console.error(err); } });
      es.onerror = () => aoMudarConexao(false);
    };
    conectar();
    setInterval(async () => {
      if (Date.now() - ultimo < 45000) return;
      try { receber(await api("/api/painel")); } catch (_) { aoMudarConexao(false); }
      if (Date.now() - ultimo > 90000) conectar();
    }, 20000);
  }

  return { fuso: () => fuso, definirFuso, relogioTexto, dataTexto, hojeISO, moeda0, moeda2, int, sincronizarRelogio, agora, dur, cronometro, desde, hora, quando, esc, api, whatsapp, aoVivo };
})();
