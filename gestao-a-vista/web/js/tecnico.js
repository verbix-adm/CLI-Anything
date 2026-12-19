// Tela do técnico: registrar início/pausa/fim em 1–2 toques, ver a fila e o balcão.
(() => {
  const $ = (id) => document.getElementById(id);
  const { esc, dur } = GAV;
  const CHAVE = "gav-tecnico";
  const MOTIVOS_MANUAIS = ["peca", "orcamento", "cliente", "prioridade", "intervalo"];

  let cfg = null;
  let eu = localStorage.getItem(CHAVE);
  let painel = null;
  let detalhe = null;
  let filtro = "minhas";
  let abaAtual = "registrar";
  let pausarOS = null;
  let avisoTimer = null;

  // ── utilidades ─────────────────────────────────────────────────────
  function aviso(html, tipo = "ok", acao = null, ms = 7000) {
    const el = $("aviso");
    el.className = `aviso ${tipo}`;
    el.innerHTML = `<div class="txt">${html}</div>`;
    if (acao) {
      const b = document.createElement("button");
      b.className = "link";
      b.textContent = acao.texto;
      b.onclick = () => { el.hidden = true; acao.fn(); };
      el.appendChild(b);
    }
    el.hidden = false;
    clearTimeout(avisoTimer);
    avisoTimer = setTimeout(() => { el.hidden = true; }, ms);
  }

  const vibrar = () => { try { navigator.vibrate && navigator.vibrate(35); } catch (_) { /* ok */ } };

  // ── quem sou eu ────────────────────────────────────────────────────
  function telaQuem() {
    $("app").hidden = true;
    $("quem").hidden = false;
    $("lista-tecnicos").innerHTML = (cfg.tecnicos || []).map((n) => `<button data-nome="${esc(n)}">${esc(n)}</button>`).join("");
    $("lista-tecnicos").querySelectorAll("button").forEach((b) => {
      b.onclick = () => { eu = b.dataset.nome; localStorage.setItem(CHAVE, eu); entrar(); };
    });
  }

  function entrar() {
    $("quem").hidden = true;
    $("app").hidden = false;
    $("eu-nome").textContent = eu;
    if (painel) aoPainel(painel);
    carregarFila();
    if (matchMedia("(pointer: fine)").matches) $("numero").focus();
  }

  // ── OS atual do técnico ────────────────────────────────────────────
  function minhaBancada() {
    return painel && (painel.bancada || []).find((b) => b.nome === eu);
  }

  function renderAtual() {
    const b = minhaBancada();
    const box = $("atual");
    if (!b || !b.os_atual) { box.hidden = true; return; }
    box.hidden = false;
    $("atual-num").textContent = `OS ${b.os_atual}`;
    $("atual-aparelho").textContent = b.aparelho ? `· ${b.aparelho}` : "";
    $("atual-timer").dataset.desde = b.desde;
    $("atual-timer").textContent = GAV.cronometro(GAV.desde(b.desde));
  }

  // ── prévia da OS digitada ──────────────────────────────────────────
  let buscaTimer = null;
  function aoDigitar() {
    const n = $("numero").value.replace(/\D/g, "");
    if ($("numero").value !== n) $("numero").value = n;
    detalhe = null;
    renderBotoes();
    clearTimeout(buscaTimer);
    if (!n) { $("previa").hidden = true; return; }
    buscaTimer = setTimeout(() => carregarDetalhe(n), 220);
  }

  async function carregarDetalhe(n) {
    try {
      const d = await GAV.api(`/api/os/${encodeURIComponent(n)}`);
      if ($("numero").value !== n) return;
      detalhe = d;
      renderPrevia();
      renderBotoes();
    } catch (_) { /* offline: deixa registrar mesmo assim */ }
  }

  function renderPrevia() {
    const el = $("previa");
    const d = detalhe;
    if (!d) { el.hidden = true; return; }
    el.hidden = false;
    el.classList.toggle("nao-achou", !d.encontrada);
    const pills = [];
    if (d.local === "andamento") pills.push(`<span class="pill good">Em andamento com ${esc(d.tecnico)}</span>`);
    else if (d.local === "pausada") pills.push(`<span class="pill warning">Pausada${d.motivo_nome ? ` · ${esc(d.motivo_nome)}` : ""}</span>`);
    else if (d.local === "finalizada") pills.push('<span class="pill accent">Já terminada</span>');
    if (d.atrasada) pills.push(`<span class="pill critical">Atrasada ${dur(d.atraso_segundos, { curto: true })}</span>`);
    if (d.segundos_trabalhados) pills.push(`<span class="pill idle">${dur(d.segundos_trabalhados)} de bancada</span>`);
    if (!d.encontrada) {
      el.innerHTML = `<div class="p1">OS ${esc(d.numero)}</div>
        <div class="p2">Ainda não apareceu no Simpllis. Confira o número — dá para registrar mesmo assim.</div>
        <div class="p3">${pills.join("")}</div>`;
      return;
    }
    el.innerHTML = `
      <div class="p1">OS ${esc(d.numero)} · ${esc(d.aparelho || "—")}</div>
      <div class="p2">${esc(d.defeito || "")}${d.defeito ? "<br>" : ""}${esc(d.cliente || "")} · ${esc(d.status || d.fase_nome)}
        ${d.prazo ? ` · prazo ${esc(GAV.quando(d.prazo))}` : ""}</div>
      ${pills.length ? `<div class="p3">${pills.join("")}</div>` : ""}`;
  }

  function renderBotoes() {
    const n = $("numero").value;
    const iniciar = $("btn-iniciar"), pausar = $("btn-pausar"), fin = $("btn-finalizar");
    iniciar.disabled = !n;
    iniciar.hidden = false;
    pausar.hidden = true;
    fin.hidden = !n;
    iniciar.textContent = "▶ Começar";
    const d = detalhe;
    if (!d) return;
    if (d.local === "andamento" && d.tecnico === eu) {
      iniciar.hidden = true;
      pausar.hidden = false;
    } else if (d.local === "andamento") {
      iniciar.textContent = `▶ Assumir (está com ${d.tecnico})`;
    } else if (d.local === "pausada") {
      iniciar.textContent = "▶ Continuar";
    } else if (d.local === "finalizada") {
      iniciar.textContent = "▶ Começar de novo (retorno)";
      fin.hidden = true;
    }
  }

  // ── ações ──────────────────────────────────────────────────────────
  const VERBO = { iniciar: "▶ Começou", pausar: "Pausou", finalizar: "✓ Terminou" };

  async function registrar(acao, numero, motivo = null) {
    if (!numero) return;
    try {
      const r = await GAV.api("/api/eventos", { method: "POST", body: { tecnico: eu, os: numero, acao, motivo } });
      vibrar();
      const extra = (r.avisos || []).map((a) => `<small>${esc(a)}</small>`).join("");
      aviso(`<b>${VERBO[acao]} a OS ${esc(r.os)}</b>${extra}`, "ok", { texto: "Desfazer", fn: () => desfazer(r.grupo) }, 9000);
      ultimo(r, acao);
      $("numero").value = "";
      detalhe = null;
      $("previa").hidden = true;
      renderBotoes();
      carregarFila();
    } catch (e) {
      aviso(esc(e.message), "erro");
    }
  }

  function ultimo(r, acao) {
    const el = $("ultimo");
    el.hidden = false;
    el.innerHTML = `<span>Último: ${VERBO[acao]} a OS <b>${esc(r.os)}</b> às ${GAV.hora(new Date().toISOString())}</span>`;
    const b = document.createElement("button");
    b.className = "link";
    b.textContent = "Desfazer";
    b.onclick = () => desfazer(r.grupo);
    el.appendChild(b);
  }

  async function desfazer(grupo) {
    try {
      await GAV.api(`/api/eventos/${grupo}/desfazer`, { method: "POST", body: { tecnico: eu } });
      $("ultimo").hidden = true;
      aviso("Desfeito.", "ok", null, 3000);
      carregarFila();
    } catch (e) {
      aviso(esc(e.message), "erro");
    }
  }

  function abrirMotivos(numero) {
    pausarOS = numero;
    $("folha-os").textContent = `OS ${numero}`;
    const motivos = cfg.motivos || {};
    $("motivos").innerHTML = MOTIVOS_MANUAIS.map((m) =>
      `<button data-motivo="${m}" class="${m === "orcamento" || m === "cliente" ? "destaque" : ""}">${esc(motivos[m] || m)}</button>`,
    ).join("") + '<button data-motivo="">Só pausar</button>';
    $("motivos").querySelectorAll("button").forEach((b) => {
      b.onclick = () => { $("folha").hidden = true; registrar("pausar", pausarOS, b.dataset.motivo || null); };
    });
    $("aviso").hidden = true;
    $("folha").hidden = false;
  }

  // ── fila ───────────────────────────────────────────────────────────
  let filaDados = null;
  let filaPedido = null;
  async function carregarFila() {
    if (!eu) return;
    clearTimeout(filaPedido);
    filaPedido = setTimeout(async () => {
      try {
        filaDados = await GAV.api(`/api/fila?tecnico=${encodeURIComponent(eu)}`);
        renderFila();
      } catch (_) { /* tenta na próxima */ }
    }, 150);
  }

  function cartao(v, { ordem = "", lado = "", ladoClasse = "" } = {}) {
    const cls = ["cartao", v.atrasada ? "atrasada" : "", v.minha ? "minha" : ""].join(" ");
    const sub = [v.defeito, v.cliente_curto, v.tecnico && !v.minha ? v.tecnico : ""].filter(Boolean).map(esc).join(" · ");
    return `<div class="${cls}" data-os="${esc(v.numero)}">
      <span class="ordem">${ordem}</span>
      <span class="c1"><span class="c-num">${esc(v.numero)}</span> · ${esc(v.aparelho || "—")}</span>
      <span class="lado ${ladoClasse}" ${ladoClasse === "bom" && v.desde ? `data-desde="${esc(v.desde)}"` : ""}>${lado}</span>
      <span class="c2">${sub || "&nbsp;"}</span>
    </div>`;
  }

  function secao(titulo, itens, fn, vazio) {
    return `<div class="secao">${titulo} <b>${itens.length}</b></div>` +
      (itens.length ? itens.map(fn).join("") : `<div class="vazio-fila">${vazio}</div>`);
  }

  function renderFila() {
    const f = filaDados;
    if (!f) return;
    const minha = (v) => filtro === "todas" || v.minha;
    const andamento = f.andamento.filter(minha);
    const pausadas = f.pausadas.filter(minha);
    const prontas = f.prontas_hoje.filter(minha);
    const atrasadasFila = f.a_fazer.filter((v) => v.atrasada).length;
    $("badge-fila").textContent = f.a_fazer.length || "";
    $("badge-fila").classList.toggle("quente", atrasadasFila > 0);
    $("fila").innerHTML =
      secao("Em andamento", andamento,
        (v) => cartao(v, { lado: GAV.cronometro(GAV.desde(v.desde)), ladoClasse: "bom" }), "Nada em andamento.") +
      secao(filtro === "minhas" ? "Paradas comigo" : "Paradas / esperando", pausadas,
        (v) => cartao(v, { lado: esc(v.motivo_nome || v.fase_nome) }), "Nada parado.") +
      secao("Próximas da fila", f.a_fazer,
        (v, i) => cartao(v, {
          ordem: i + 1,
          lado: v.atrasada ? `${dur(v.atraso_segundos, { curto: true })} atrasada` : (v.prazo ? `prazo ${esc(GAV.quando(v.prazo))}` : ""),
          ladoClasse: v.atrasada ? "critico" : "",
        }), "Fila vazia. 🎉") +
      secao("Prontas hoje", prontas, (v) => cartao(v, { lado: GAV.hora(v.finalizada_em) }), "Nenhuma ainda.");
    $("fila").querySelectorAll(".cartao").forEach((c) => {
      c.onclick = () => {
        trocarAba("registrar");
        $("numero").value = c.dataset.os;
        aoDigitar();
        window.scrollTo({ top: 0, behavior: "smooth" });
      };
    });
  }

  // ── cliente (balcão) ───────────────────────────────────────────────
  const MENSAGENS = {
    "Avisar que está pronto": (o, loja) => `Olá, ${o.cliente_curto}! Aqui é da ${loja}. Seu ${o.aparelho} (OS ${o.numero}) já está pronto para retirada.`,
    "Enviar orçamento": (o, loja) => `Olá, ${o.cliente_curto}! Aqui é da ${loja}. O orçamento do seu ${o.aparelho} (OS ${o.numero}) ficou pronto: `,
    "Cobrar aprovação": (o, loja) => `Olá, ${o.cliente_curto}! Aqui é da ${loja}. Conseguiu ver o orçamento do seu ${o.aparelho} (OS ${o.numero})? Podemos seguir com o conserto?`,
    "Técnico precisa falar": (o, loja) => `Olá, ${o.cliente_curto}! Aqui é da ${loja}, sobre o seu ${o.aparelho} (OS ${o.numero}): `,
  };

  function renderCliente() {
    const itens = (painel && painel.cliente) || [];
    $("badge-cliente").textContent = itens.length || "";
    $("badge-cliente").classList.toggle("quente", itens.length > 0);
    if (!itens.length) { $("cliente").innerHTML = '<div class="vazio-fila">Nenhum cliente esperando resposta. ✓</div>'; return; }
    $("cliente").innerHTML = itens.map((o) => {
      const msg = (MENSAGENS[o.cliente_motivo] || MENSAGENS["Técnico precisa falar"])(o, painel.loja);
      const wa = GAV.whatsapp(o.telefone, msg);
      return `<div class="cli">
        <div class="cli-topo"><span class="cli-motivo">${esc(o.cliente_motivo)}</span><span class="muted">há ${dur(o.espera_segundos)}</span></div>
        <div><b>OS ${esc(o.numero)}</b> · ${esc(o.aparelho || "—")}<br><span class="muted">${esc(o.cliente)}${o.telefone ? ` · ${esc(o.telefone)}` : ""}</span></div>
        <div class="cli-acoes">
          ${wa ? `<a href="${wa}" target="_blank" rel="noopener">WhatsApp</a>` : '<span class="muted" style="align-self:center;text-align:center">sem telefone</span>'}
          <button data-feito="${esc(o.numero)}">✓ Feito</button>
        </div>
      </div>`;
    }).join("");
    $("cliente").querySelectorAll("[data-feito]").forEach((b) => {
      b.onclick = async () => {
        b.disabled = true;
        try {
          await GAV.api(`/api/cliente/${encodeURIComponent(b.dataset.feito)}/feito`, { method: "POST", body: { quem: eu } });
          vibrar();
          aviso(`Cliente da OS ${esc(b.dataset.feito)} marcado como atendido.`, "ok", null, 3000);
        } catch (e) { b.disabled = false; aviso(esc(e.message), "erro"); }
      };
    });
  }

  // ── abas ───────────────────────────────────────────────────────────
  function trocarAba(nome) {
    abaAtual = nome;
    document.querySelectorAll(".abas button").forEach((b) => b.classList.toggle("on", b.dataset.aba === nome));
    ["registrar", "fila", "cliente"].forEach((a) => { $(`aba-${a}`).hidden = a !== nome; });
    if (nome === "fila") carregarFila();
  }

  // ── tempo real ─────────────────────────────────────────────────────
  function aoPainel(p) {
    painel = p;
    GAV.sincronizarRelogio(p.agora);
    GAV.definirFuso(p.fuso);
    if (!eu) return;
    renderAtual();
    renderCliente();
    carregarFila();
    if (detalhe) carregarDetalhe(detalhe.numero);
  }

  function tick() {
    document.querySelectorAll("[data-desde]").forEach((el) => { el.textContent = GAV.cronometro(GAV.desde(el.dataset.desde)); });
  }

  // ── início ─────────────────────────────────────────────────────────
  async function iniciar() {
    try {
      cfg = await GAV.api("/api/config");
    } catch (e) {
      document.body.innerHTML = `<p style="padding:24px">Não consegui falar com o servidor (${esc(e.message)}).</p>`;
      return;
    }
    document.title = `Bancada — ${cfg.loja}`;
    $("numero").addEventListener("input", aoDigitar);
    $("form").addEventListener("submit", (e) => {
      e.preventDefault();
      const n = $("numero").value;
      if (!n) return;
      if (detalhe && detalhe.local === "andamento" && detalhe.tecnico === eu) return;
      registrar("iniciar", n);
    });
    $("btn-pausar").onclick = () => abrirMotivos($("numero").value);
    $("btn-finalizar").onclick = () => registrar("finalizar", $("numero").value);
    document.querySelectorAll("[data-acao-atual]").forEach((b) => {
      b.onclick = () => {
        const atual = minhaBancada();
        if (!atual || !atual.os_atual) return;
        if (b.dataset.acaoAtual === "pausar") abrirMotivos(atual.os_atual);
        else registrar("finalizar", atual.os_atual);
      };
    });
    $("folha-cancelar").onclick = () => { $("folha").hidden = true; };
    $("folha").onclick = (e) => { if (e.target.id === "folha") $("folha").hidden = true; };
    $("eu").onclick = () => { localStorage.removeItem(CHAVE); eu = null; telaQuem(); };
    document.querySelectorAll(".abas button").forEach((b) => { b.onclick = () => trocarAba(b.dataset.aba); });
    document.querySelectorAll(".filtro button").forEach((b) => {
      b.onclick = () => {
        filtro = b.dataset.filtro;
        document.querySelectorAll(".filtro button").forEach((x) => x.classList.toggle("on", x === b));
        renderFila();
      };
    });

    if (!eu || !(cfg.tecnicos || []).includes(eu)) telaQuem();
    else entrar();

    GAV.aoVivo(aoPainel);
    setInterval(tick, 1000);
    setInterval(carregarFila, 60000);
  }

  iniciar();
})();
