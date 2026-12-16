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
