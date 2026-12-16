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
| Detalhe de uma OS | `POST /v1/movimento/operacoesComMercadoriasDetalhe` `{"tipo":"venda","id":<id_movimento>}` | devolve a tela (HTML); cada serviço vem em `adicionaItemCarrinho({...})` |
| Quadro do Simpllis | `GET /v2/pipeline/board` | colunas e cartões do pipeline deles |

- **OS = movimento.** A loja abre a OS como **orçamento** (`status` 0, serviço "avaliação e orçamento" a R$ 0,00, defeito em `observacao`). Quando o cliente paga, o mesmo número vira **venda** (`status` 1, `data_hora_venda` = hora do pagamento).
- O número que as pessoas usam é `codigo_movimento`; `data_hora_cadastro` é a entrada.
- Orçamento com R$ 0,00 = ainda sem orçamento; com valor = orçamento feito.
- Orçamentos que mantêm o texto padrão "Valor do aparelho a vista" são de venda de aparelho, não de assistência.
- O Simpllis não registra técnico nem prazo nessas OS: isso vem da Bancada do Preço Certo.
- **Sessão:** o login tem reCAPTCHA. Basta o cookie `_bsid` de um navegador logado (`auth import-cookies`); o token `auth_bearer_token` vale 24 h.
