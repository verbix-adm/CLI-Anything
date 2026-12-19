"""Turn recorded browser traffic into an endpoint catalogue.

This is CLI-Anything's Phase 1 ("map GUI actions to API calls") for a closed
SaaS: every screen of the Simpllis web app is visited, the XHR/fetch calls it
makes are recorded, and this module groups them by endpoint and describes the
shape of each JSON response so the endpoint map can be filled in.
"""

from __future__ import annotations

import json
import re
from collections import OrderedDict
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlparse

_ID_SEGMENT = re.compile(r"^(\d+|[0-9a-f]{8}-[0-9a-f-]{27,}|[0-9a-f]{24})$", re.I)
STATIC_EXT = re.compile(r"\.(js|css|png|jpe?g|svg|gif|woff2?|ttf|ico|map)$", re.I)


def path_template(url: str) -> str:
    parsed = urlparse(url)
    parts = ["{id}" if _ID_SEGMENT.match(p) else p for p in parsed.path.split("/")]
    return f"{parsed.netloc}{'/'.join(parts)}"


def describe_shape(data: Any, depth: int = 0, max_depth: int = 3) -> Any:
    """Compact structural description of JSON: keys, list lengths and scalar types."""
    if depth >= max_depth:
        return type(data).__name__
    if isinstance(data, dict):
        return {k: describe_shape(v, depth + 1, max_depth) for k, v in list(data.items())[:40]}
    if isinstance(data, list):
        if not data:
            return "list[0]"
        return {f"list[{len(data)}]": describe_shape(data[0], depth + 1, max_depth)}
    if data is None:
        return "null"
    return type(data).__name__


def find_record_lists(data: Any, path: str = "", out: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Locate lists of objects inside a JSON payload (candidate ``items_path``)."""
    out = [] if out is None else out
    if isinstance(data, list) and data and isinstance(data[0], dict):
        out.append({"items_path": path or None, "count": len(data), "keys": sorted(data[0].keys())[:60]})
    elif isinstance(data, dict):
        for k, v in data.items():
            find_record_lists(v, f"{path}.{k}" if path else k, out)
    return out


def summarize(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
    for rec in records:
        url = rec.get("url", "")
        if STATIC_EXT.search(urlparse(url).path):
            continue
        key = f"{rec.get('method', 'GET')} {path_template(url)}"
        g = groups.setdefault(key, {
            "endpoint": key, "count": 0, "statuses": set(), "pages": set(), "query_params": set(),
            "example_url": url, "post_example": None, "shape": None, "record_lists": [],
        })
        g["count"] += 1
        if rec.get("status") is not None:
            g["statuses"].add(rec["status"])
        if rec.get("page"):
            g["pages"].add(rec["page"])
        for k, _ in parse_qsl(urlparse(url).query, keep_blank_values=True):
            g["query_params"].add(k)
        if rec.get("post_data") and not g["post_example"]:
            g["post_example"] = rec["post_data"][:500]
        if "json" in rec and g["shape"] is None:
            g["shape"] = describe_shape(rec["json"])
            g["record_lists"] = find_record_lists(rec["json"])[:5]
    out = []
    for g in groups.values():
        g["statuses"] = sorted(g["statuses"])
        g["pages"] = sorted(g["pages"])[:8]
        g["query_params"] = sorted(g["query_params"])
        out.append(g)
    return out


def to_markdown(summary: list[dict[str, Any]], pages: list[dict[str, Any]] | None = None) -> str:
    lines = ["# Simpllis — endpoints observados", ""]
    if pages:
        lines += ["## Páginas visitadas", ""]
        for p in pages:
            heads = ", ".join(h for h in (p.get("headings") or [])[:4] if h)
            tables = "; ".join(" | ".join(t.get("headers") or []) for t in p.get("tables") or [])
            lines.append(f"- `{p.get('url') or p.get('requested_url')}` — {p.get('title', '')} {heads}")
            if tables:
                lines.append(f"  - tabelas: {tables}")
        lines.append("")
    lines += ["## Endpoints", ""]
    for g in summary:
        lines.append(f"### `{g['endpoint']}`  ×{g['count']}  status={g['statuses']}")
        if g["query_params"]:
            lines.append(f"- query: {', '.join(g['query_params'])}")
        if g["pages"]:
            lines.append(f"- chamado em: {', '.join(g['pages'][:3])}")
        if g["post_example"]:
            lines.append(f"- body: `{g['post_example'][:200]}`")
        for rl in g["record_lists"]:
            lines.append(f"- lista em `{rl['items_path']}` ({rl['count']} itens): {', '.join(rl['keys'][:25])}")
        lines.append("")
    return "\n".join(lines)


def write_capture(directory: Path, result: dict[str, Any]) -> dict[str, str]:
    directory.mkdir(parents=True, exist_ok=True)
    records = result.get("records") or []
    with open(directory / "requests.jsonl", "w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    summary = summarize(records)
    with open(directory / "endpoints.json", "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False, default=str)
    with open(directory / "pages.json", "w", encoding="utf-8") as f:
        json.dump(result.get("pages") or [], f, indent=2, ensure_ascii=False)
    md = directory / "ENDPOINTS.md"
    md.write_text(to_markdown(summary, result.get("pages")), encoding="utf-8")
    return {"dir": str(directory), "requests": str(directory / "requests.jsonl"),
            "summary": str(directory / "endpoints.json"), "markdown": str(md),
            "endpoints": str(len(summary)), "records": str(len(records))}
