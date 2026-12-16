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
- O Simpllis não registra técnico nem prazo dessas OS: isso vem da Bancada do Preço Certo. O pipeline do Simpllis não é usado.
- Senhas de aparelho do cadastro do cliente são descartadas na leitura.
- **Sessão:** o login tem reCAPTCHA. Basta o cookie `_bsid` de um navegador logado (`auth import-cookies`).
