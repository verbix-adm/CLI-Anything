# cli-anything-simpllis

CLI-Anything harness for **Simpllis** (`https://simpllis.app`), the ERP used for
sales and service orders (ordens de serviço). Simpllis has **no public API**, so
this harness drives the real web app:

1. `auth login` opens the real login page in Chromium (Playwright), signs in and
   saves cookies + the auth headers the front-end sends to its JSON backend.
2. `discover` visits the app's screens and records every XHR/fetch call
   (method, URL, query params, response shape) into `~/.cli-anything-simpllis/discovery/`.
3. The discovered endpoints go into the endpoint map (`endpoints.json`), and
   `os list`, `os show`, `vendas resumo` read data over plain HTTP, replaying
   the session (and logging in again automatically when it expires).

```bash
pip install -e ".[browser]"
python -m playwright install chromium

export SIMPLLIS_EMAIL=... SIMPLLIS_PASSWORD=...
cli-anything-simpllis auth login
cli-anything-simpllis discover            # writes ENDPOINTS.md with what the app calls
cli-anything-simpllis --json os list --abertas
cli-anything-simpllis --json vendas resumo
cli-anything-simpllis --json raw GET /some/internal/endpoint -p page=1
```

See `SIMPLLIS.md` for the architecture and the endpoint map.

## Como o Simpllis guarda as OS (mapeado em dez/2026)

| O quê | Chamada interna | Observação |
|---|---|---|
| Lista de movimentos | `POST /v2/movimento/lista` | datas `dd/mm/aaaa`, 20 por página, cursor em `data.next_page_url` |
| Itens de um movimento | `POST /v1/movimento/operacoesComMercadoriasDetalhe` `{"tipo":"venda","id":<id_movimento>}` | devolve a tela (HTML); cada item vem em `adicionaItemCarrinho({...})` |
| Aparelhos do cliente | `POST /v1/pessoa/buscarItensPessoa` `{"id_pessoa":N}` | cadastro "dispositivo" (modelo, IMEI, cor, avarias…) |
| Telefone do cliente | `POST /v1/pessoa/buscaPessoaDados` `{"id_pessoa":N}` | `celulares` é uma lista JSON |

- **Regra da loja:** todo orçamento ou venda com pelo menos um item de **serviço** (`tipo` 1; produto é `tipo` 0) é uma OS.
- A OS é aberta como **orçamento** (`status` 0) e vira **venda** (`status` 1) quando o cliente paga e retira. O número é `codigo_movimento`; `data_hora_cadastro` é a entrada e `data_hora_venda` (na venda) é a retirada.
- Orçamento a R$ 0,00 = ainda sem orçamento; com valor = orçado.
- O Simpllis não registra técnico dessas OS, e a loja não preenche a data de entrega: o técnico vem da Bancada do Preço Certo e, sem data de entrega, o prazo é o padrão do Preço Certo (fechamento do dia de loja seguinte à entrada). O pipeline do Simpllis não é usado.
- Os dados cadastrados com o aparelho (IMEI, avarias e a senha) vão ao Preço Certo só na OS aberta (orçamento), no campo `dispositivo`, para o “i” da Bancada (escolha do dono, 22/12/2026). A senha nunca é gravada no arquivo de cache da ponte (`ponte-cache.json`), nem quando uma leitura falha no meio: fica só na memória enquanto a ponte roda, e a ponte reaberta lê de novo o detalhe das OS abertas. Na memória, ela sai quando a OS deixa de estar aberta.
- **Sessão:** o login tem reCAPTCHA. Basta o cookie `_bsid` de um navegador logado (`auth import-cookies`).

## Ponte para o Preço Certo (assistência técnica)

`ponte` runs on the store PC (Windows) and sends the service orders to the
Preço Certo app every minute, authorised by the key the admin generates there
(Operação → Ponte do Simpllis). Contract `simpllis.assistencia.v1`: Preço Certo
`docs/ASSISTENCIA.md`. It never changes the OS in Simpllis, except for what
comes from the Preço Certo Bancada: the photos and the technician's comments.

- **Photos of the OS** (owner's request, 17/12/2026): after each reading the
  bridge asks Preço Certo for the photos taken on the Bancada
  (`GET /api/assistencia/ponte/fotos`), uploads each one to the OS like the
  "Imagens da venda" window does (`POST /v1/movimento/insereFotoMovimento`,
  multipart `id_movimento` + `file`; 422 `limite_tamanho` = the 10 MB of the
  venda are full) and reports back. Photos deleted in Preço Certo are removed
  with `POST /v1/movimento/removeFotoMovimento` (`id_movimento`, `foto`).
  `ponte-fotos.json` in the bridge folder remembers uploads until Preço Certo
  hears about them, so none goes twice (`core/fotos.py`). Before each upload it
  also keeps the names of the photos the sale already had: when Simpllis gives
  no clear answer (timeout, a 5xx, no photo name), the bridge lists the sale
  again and adopts the one new photo of the same size instead of uploading it
  again; until it can look, that photo is not uploaded again. A slow upload can
  show up later, so a photo not found keeps being looked for over ten minutes
  before it goes again (at once when the upload never connected, when
  Simpllis answered without the photo name, since a saved photo would already
  be listed, or when two new photos of that size make it impossible to tell
  which one it is), and no other photo goes to that sale meanwhile.
- **One bridge per computer**: `ponte rodar` holds `ponte.lock` in the bridge
  folder and writes its process (and its window's) to `ponte.pid`; a second one
  waits for the first to close (two would upload the same photo twice).
  `ponte parar` closes the running one by that note (the Windows installer runs
  it, and closes the old window by title, before opening the new one). The
  running bridge reads its key again every round, so `ponte ligar` with a new
  key takes effect without restarting it.
- **Saving its files**: the key, the cache, the login and the photo and
  comment journals are each written to a new file in the same folder, flushed
  to the disk and only then put in place of the old one, so a crash or power
  cut in the middle leaves the old file or the new one, never a cut one (a
  save that died can leave a `.<name>.….tmp` file behind, safe to delete).
  When Windows refuses that swap because another program has the file open
  (the CLI, an antivirus), the bridge tries again for a moment and then writes
  over the file as before. `ponte-fotos.json` and `ponte-comentarios.json`
  also keep the previous good version as `.bak`, read when the file itself is
  damaged, so a cut journal does not forget a locked OS or send a photo twice.
- **Technician's comments** (owner's request, 17/12/2026): the bridge asks
  Preço Certo which OS have comments that changed
  (`GET /api/assistencia/ponte/comentarios`), reads the OS notes on the edit
  screen, swaps only its own block at the end of them ("Comentários do
  técnico:" and one line per comment, `17/12 14:32 Pedro: texto`), saves the
  notes like the Simpllis page does on a saved quote or sale
  (`POST /v1/movimento/atualizaObsMovimento`, form `id_movimento` +
  `obs_movimento`), reads them back (they must be exactly what was sent) and
  reports. The rest of the notes stays as the seller wrote it; the notes print
  on the customer's quote. Only lines the bridge wrote count as the block,
  wherever they are (a line the seller types in the same shape stays, and one
  typed between two comment lines stays too, right after the block; so do
  words the seller types after a whole comment line, with no Enter at the end
  of the notes, which go on their own line right after the block, and a
  comment line the seller changed some other way, the comment going again in
  the block; this needs the comment's full text, which the bridge has for the
  live and deleted comments Preço Certo sends, kept in `ponte-comentarios.json`
  so the reading decides the same way; comment lines the seller joined to each
  other, with a Backspace at the start of one, are each still the bridge's,
  while one joined onto a seller's line makes that line theirs). It never writes when the
  edit screen did not bring the notes field, when the notes came back empty
  but should have text, or when the seller's text has `<`, `>` or an emoji
  outside the basic Unicode plane, like 👍 (a save could cut it there; the
  error says so, `motivo: texto_do_vendedor`; symbols like ✅ stay fine).
  If a save changed the seller's text, it stops writing on that OS until
  someone edits the notes there (`motivo: texto_mudou`, sent every time
  Preço Certo asks and the notes can be read, even when they already have
  the block; a failed read sends a plain error, which does not clear the
  warning in Preço Certo, and a locked OS Preço Certo still sends stays in
  `ponte-comentarios.json` past its 45 days; otherwise notes that already
  have the right block need no write and count as written). Before each
  save, `ponte-comentarios.json` notes what to check if the save is never
  read back (any failure after it, even the program closing; not a save
  Simpllis surely refused, with a login or a 4xx answer): when the next
  reading finds the seller's text neither the one before nor the one sent
  (Simpllis may have cut or escaped it, taking the bridge's lines along),
  the OS stops the same way, unless the notes still have the block from
  before, not empty and not the one sent, and are not a cut of the notes
  sent (the save did not go: the change is someone else's, and the bridge
  just writes). A failed write
  also reports which of its lines the notes had (`linhas`; a live comment's
  line Simpllis cut short, after its start `17/12 14:32 Pedro: `, or changed,
  like a quote saved as `&quot;`, does not count, so it is sent again; the
  edit screen shows the line as stored, so it must be exactly the one sent,
  while the sales list may bring entities, undone before comparing; a cut
  inside that start or inside the header
  leaves a piece the bridge cannot tell from the seller's text, so it stays
  and the OS stops, `texto_mudou`, until someone fixes the notes; a deleted
  comment's counts as long as anything of it is there, since it still has to
  come out, and so does one the reading finds, even while the block last
  written still has it as live: `ponte-comentarios.json` keeps the deleted
  comments Preço Certo sends), but only when the
  notes were read after the save (or nothing was saved).
  `ponte-comentarios.json` keeps the last block written on each OS (on a
  first save not yet confirmed, the one being sent, left out of what
  follows until it is, and dropped when Simpllis surely refused it; the
  lines being sent count as the bridge's from before the save): when the
  reading shows it erased or different (a save from an old page), the bridge
  tells Preço Certo which of its lines are there (`resultado: conferida`, at
  most every 30 minutes per OS, even after a write in between, and once per
  change in the notes, noted only once Preço Certo got it; not while Preço
  Certo has a newer block that failed to go without the notes being read,
  since Preço Certo sends that one again; a failure that reported `linhas`
  leaves the reading watching, since Preço Certo follows those lines and may
  send nothing more; a locked OS is told too, and
  the write again brings back the reason, though Preço Certo changes
  nothing on it until a write goes), and Preço Certo sends the missing
  comments again. The block is left out of the `defeito` sent to Preço Certo
  (`core/comentarios.py`). These two are the only things the bridge writes in
  Simpllis.

- **Install on Windows:** download this folder and double-click
  `windows/instalar-ponte.bat`. It installs Python (winget) and this package,
  asks for the key, and puts the bridge in the Windows Startup folder. On
  Windows the login window uses the store PC's Google Chrome, or the Edge that
  ships with Windows when Chrome is not installed (no browser download).
- **TV on the same PC:** `windows/instalar-tv.bat` asks for the TV link
  (Preço Certo, Operação → TV da assistência → Gerar link da TV) and puts a
  shortcut in the Windows Startup folder that opens it in Edge kiosk mode
  (full screen, its own profile in `%LOCALAPPDATA%\TV-Assistencia`), 20 s
  after Windows starts. Alt+F4 leaves it.
- **Login:** the Simpllis login has reCAPTCHA, so a person logs in. When
  Simpllis asks for a login, the bridge tells Preço Certo (`situacao: "login"`,
  shown in Operação) and opens Simpllis in a browser window; whoever is at the
  PC logs in with the assistência's account (it goes straight into company
  2313; an account with more companies picks 2313). On Windows the window is
  the store's Google Chrome (the Edge that ships with Windows when Chrome is
  missing), and it already allows the location the login page asks for, for
  the Simpllis only. The browser profile lives in
  `~/.cli-anything-simpllis/navegador-chrome` (`navegador` for Edge, other
  systems and `SIMPLLIS_CHROMIUM_PATH`).
- **Login before it runs out** (owner's request of 18/12/2026): the Simpllis
  login lasts 24 h (the `auth_bearer_token` cookie is a JWT with `iat`/`exp`).
  Each reading sends `loginDesde`/`loginVence`, so the TV and the Bancada warn
  12 h before it runs out. When the technician taps **Entrar no Simpllis** on
  the Bancada, Preço Certo answers the next reading with `entrar`, and the
  bridge opens the login window (once per tap, one window at a time, logged out
  of Simpllis first so a new 24 h login starts; it closes after 10 minutes
  without a login, and a new tap opens a new one) while it keeps reading with
  the login that still works; the new login is saved between rounds and read
  right away, but only if it is newer than the saved one and in the store's
  company (2313, or `SIMPLLIS_EMPRESA`; a login in another company is refused,
  also by `ponte entrar`, and a saved one counts as no login, so the bridge
  never reads another store's OS). When
  the login has already run out, the bridge opens the same window by itself
  (any login in the store's company will do) and keeps telling Preço Certo
  "login" every minute until someone logs in. The e-mail and password typed in that window are kept in
  `~/.cli-anything-simpllis/login.json` and filled in the next time
  (`SIMPLLIS_EMAIL` and `SIMPLLIS_PASSWORD`, when both are set, come first), so the next
  login is: tick "Não sou um robô", Entrar.
- Each round lists the last 30 days (`tipo` tudo) plus today's sales, opens the
  detail of each movimento once (cache in `ponte-cache.json`, reopened only
  when Simpllis reports a change), keeps the ones with a service item and
  sends them. First round ~1 min; then ~6 s.

```bash
cli-anything-simpllis ponte ligar pcs1.xxxx   # key from Preço Certo (checked with a GET)
cli-anything-simpllis ponte entrar            # opens Simpllis for a person to log in
cli-anything-simpllis ponte rodar             # loop, every 60 s (Ctrl+C stops)
cli-anything-simpllis ponte rodar --uma-vez --sem-navegador
cli-anything-simpllis --json ponte leitura    # what would be sent, without sending
cli-anything-simpllis ponte status
cli-anything-simpllis ponte parar             # closes the bridge running on this computer
```
