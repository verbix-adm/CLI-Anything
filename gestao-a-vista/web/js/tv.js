// Painel da TV: recebe o painel em tempo real e se redesenha sozinho.
(() => {
  const $ = (id) => document.getElementById(id);
  const { esc, dur } = GAV;
  let dados = null;
  let versao = null;
  const paginas = { atrasadas: 0, "sem-inicio": 0, cliente: 0 };

  // ── topo ───────────────────────────────────────────────────────────
  function relogio() {
    $("relogio").textContent = GAV.relogioTexto();
    $("data").textContent = GAV.dataTexto();
    if (!dados) return;
    const s = dados.sync || {};
    const fonte = s.fonte === "simpllis" ? "Simpllis" : "Demonstração";
    let html;
    if (s.ok === false) {
      const ult = s.ultimo_ok ? `último dado ${GAV.hora(s.ultimo_ok)}` : "ainda sem dados";
      html = `<span class="pill critical">Sem conexão com o ${fonte} · ${ult}</span>`;
    } else if (s.ultimo_ok) {
      html = `<span class="pill good">${fonte} · atualizado há ${dur(GAV.desde(s.ultimo_ok))}</span>`;
      if (GAV.desde(s.ultimo_ok) < 60) html = `<span class="pill good">${fonte} · atualizado agora</span>`;
    } else {
      html = `<span class="pill idle">Sincronizando com o ${fonte}…</span>`;
    }
    $("sync").innerHTML = html;
    document.querySelectorAll("[data-desde]").forEach((el) => {
      el.textContent = GAV.cronometro(GAV.desde(el.dataset.desde));
    });
  }

  // ── meta ───────────────────────────────────────────────────────────
  function meta(m) {
    const card = $("meta");
    card.classList.toggle("batida", m.ritmo === "batida");
    if (!m.disponivel) {
      $("meta-valor").textContent = "—";
      $("meta-de").textContent = "vendas ainda não sincronizadas";
      $("meta-pct").textContent = "";
      $("meta-ritmo").innerHTML = "";
      $("meta-extra").textContent = "";
      return;
    }
    $("meta-valor").textContent = GAV.moeda0.format(m.vendido);
    $("meta-de").textContent = m.meta ? `de ${GAV.moeda0.format(m.meta)}` : "sem meta para hoje";
    $("meta-pct").textContent = m.meta ? `${Math.round(m.pct * 100)}%` : "";
    $("meta-fill").style.width = `${Math.min(100, m.pct * 100)}%`;
    $("meta-tick").style.left = `${Math.min(100, m.esperado_pct * 100)}%`;
    $("meta-tick").hidden = !m.meta || m.ritmo === "batida";
    const ritmos = {
      batida: '<span class="pill good">✓ Meta batida</span>',
      no_ritmo: '<span class="pill good">▲ No ritmo</span>',
      abaixo: '<span class="pill serious">▼ Abaixo do ritmo</span>',
      sem_meta: "",
    };
    $("meta-ritmo").innerHTML = ritmos[m.ritmo] || "";
    const partes = [];
    if (m.ritmo !== "batida" && m.meta) partes.push(`faltam ${GAV.moeda0.format(m.falta)}`);
    if (m.quantidade != null) partes.push(`${m.quantidade} ${m.quantidade === 1 ? "venda" : "vendas"}`);
    if (m.ticket_medio) partes.push(`ticket médio ${GAV.moeda0.format(m.ticket_medio)}`);
    $("meta-extra").textContent = partes.join(" · ");
    $("meta-meter").setAttribute("aria-label", `Vendido ${Math.round(m.pct * 100)}% da meta`);
  }

  function numeros(n) {
    $("n-entraram").textContent = n.entraram_hoje;
    $("n-finalizadas").textContent = n.finalizadas_hoje;
    $("n-meta-os").textContent = n.meta_os ? `/ ${n.meta_os}` : "";
    $("os-fill").style.width = n.meta_os ? `${Math.min(100, (100 * n.finalizadas_hoje) / n.meta_os)}%` : "0";
    $("n-bancada").textContent = n.na_bancada;
    $("n-aberto").textContent = `${n.em_aberto} OS em aberto no total`;
    $("n-peca").textContent = n.aguardando_peca;
    $("n-aguardando-cliente").textContent = `+ ${n.aguardando_cliente} aguardando aprovação`;
  }

  // ── listas com paginação automática ────────────────────────────────
  const ALTURA_LINHA_REM = 4.7;

  function porPagina(ol) {
    const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
    return Math.max(1, Math.floor((ol.clientHeight - 6) / (ALTURA_LINHA_REM * rem)));
  }

  function lista(chave, itens, linhaHtml, vazioHtml) {
    const card = $(`lista-${chave}`);
    const ol = card.querySelector(".linhas");
    const pag = card.querySelector(".paginas");
    $(`c-${chave}`).textContent = itens.length;
    card.classList.toggle("zero", itens.length === 0);
    if (!itens.length) {
      ol.innerHTML = `<li class="vazio"><div>${vazioHtml}</div></li>`;
      pag.innerHTML = "";
      return;
    }
    const n = porPagina(ol);
    const total = Math.ceil(itens.length / n);
    if (paginas[chave] >= total) paginas[chave] = 0;
    const p = paginas[chave];
    ol.innerHTML = itens.slice(p * n, p * n + n).map(linhaHtml).join("");
    pag.innerHTML = total > 1 ? Array.from({ length: total }, (_, i) => `<i class="${i === p ? "on" : ""}"></i>`).join("") : "";
  }

  const linhaAtrasada = (o) => `
    <li class="linha">
      <span class="os">#${esc(o.numero)}</span>
      <div class="info">
        <div class="t1">${esc(o.aparelho || "—")}${o.defeito ? ` <span class="faint">· ${esc(o.defeito)}</span>` : ""}</div>
        <div class="t2">${esc(o.cliente_curto)}${o.tecnico ? ` · ${esc(o.tecnico)}` : ""} · ${esc(o.fase_nome)}</div>
      </div>
      <div class="tempo forte"><b>${dur(o.atraso_segundos, { curto: true })}</b><small>de atraso</small></div>
    </li>`;

  const linhaSemInicio = (o) => {
    const espera = GAV.desde(o.entrada);
    return `
    <li class="linha">
      <span class="os">#${esc(o.numero)}</span>
      <div class="info">
        <div class="t1">${esc(o.aparelho || "—")}${o.defeito ? ` <span class="faint">· ${esc(o.defeito)}</span>` : ""}</div>
        <div class="t2">${esc(o.cliente_curto)} · prazo ${esc(GAV.quando(o.prazo))}</div>
      </div>
      <div class="tempo ${espera > 4 * 3600 ? "forte" : ""}"><b>${dur(espera, { curto: true })}</b><small>esperando</small></div>
    </li>`;
  };

  const linhaCliente = (o) => `
    <li class="linha">
      <span class="os">#${esc(o.numero)}</span>
      <div class="info">
        <div class="t1"><span class="motivo">${esc(o.cliente_motivo)}</span>${esc(o.cliente_curto || "")}</div>
        <div class="t2">${esc(o.aparelho || "—")}${o.telefone ? ` · ${esc(o.telefone)}` : ""}</div>
      </div>
      <div class="tempo ${o.espera_segundos > 3 * 3600 ? "forte" : ""}"><b>${dur(o.espera_segundos, { curto: true })}</b><small>aguardando</small></div>
    </li>`;

  function listas(d) {
    lista("atrasadas", d.atrasadas, linhaAtrasada, "<span>✓</span>Nada atrasado");
    lista("sem-inicio", d.sem_inicio, linhaSemInicio, "<span>✓</span>Tudo já foi começado");
    lista("cliente", d.cliente, linhaCliente, "<span>✓</span>Nenhum cliente esperando resposta");
  }

  // ── bancada ────────────────────────────────────────────────────────
  function bancada(tecs) {
    const el = $("bancada");
    if (!tecs.length) {
      el.innerHTML = '<div class="tec"><div class="muted">Cadastre os técnicos no config.json</div></div>';
      return;
    }
    el.innerHTML = tecs.map((t) => {
      const trabalhando = !!t.os_atual;
      const deixadas = (t.pausadas_comigo || []).filter((p) => p.motivo === "troca");
      const estado = trabalhando ? "trabalhando" : "livre";
      const pill = trabalhando
        ? '<span class="pill good">Trabalhando</span>'
        : '<span class="pill warning">Sem OS iniciada</span>';
      const os = trabalhando
        ? `<b>#${esc(t.os_atual)}</b> · ${esc(t.aparelho || "")}${t.cliente ? ` · ${esc(t.cliente)}` : ""}${t.os_atual_atrasada ? '<span class="atrasada-tag">● atrasada</span>' : ""}`
        : `<span class="muted">${t.pausadas_comigo.length ? `${t.pausadas_comigo.length} OS pausada(s) com ele` : "Livre"}</span>`;
      const timer = trabalhando ? `<div class="tec-timer" data-desde="${esc(t.desde)}">${GAV.cronometro(GAV.desde(t.desde))}</div>`
        : '<div class="tec-timer">—</div>';
      const alerta = deixadas.length
        ? `<span class="pill serious">⇄ largou ${deixadas.map((p) => "#" + esc(p.os)).join(", ")} pela metade</span>` : "";
      return `
        <div class="tec ${estado}">
          <div class="tec-top"><span class="nome">${esc(t.nome)}</span>${pill}${alerta}</div>
          ${timer}
          <div class="tec-os">${os}</div>
          <div class="tec-hoje">
            <span>Hoje: <b>${t.iniciadas}</b> iniciadas</span>
            <span><b>${t.finalizadas}</b> prontas</span>
            <span><b>${dur(t.segundos)}</b> de bancada</span>
            ${t.pausas ? `<span><b>${t.pausas}</b> ${t.pausas === 1 ? "pausa" : "pausas"}</span>` : ""}
          </div>
        </div>`;
    }).join("");
  }

  // ── ciclo ──────────────────────────────────────────────────────────
  function render(d) {
    if (versao && d.versao !== versao) { location.reload(); return; }
    versao = d.versao;
    dados = d;
    GAV.sincronizarRelogio(d.agora);
    GAV.definirFuso(d.fuso);
    $("loja").textContent = d.loja;
    document.title = `${d.loja} — Gestão à Vista`;
    $("demo").hidden = (d.sync || {}).fonte !== "demo";
    meta(d.meta);
    numeros(d.numeros);
    listas(d);
    bancada(d.bancada);
    relogio();
  }

  GAV.aoVivo(render, { aoMudarConexao: (ok) => { $("offline").hidden = ok; } });
  setInterval(relogio, 1000);
  setInterval(() => {
    if (!dados) return;
    Object.keys(paginas).forEach((k) => { paginas[k] += 1; });
    listas(dados);
  }, 9000);
  window.addEventListener("resize", () => dados && listas(dados));
  // Recarrega a página a cada 6 h para a TV nunca acumular memória.
  setTimeout(() => location.reload(), 6 * 3600 * 1000);
  relogio();
})();
