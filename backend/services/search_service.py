"""
SearchSphere core search service (FastAPI + SQLite FTS5).

Search is powered by SQLite's FTS5 full-text index (an inverted index) with
BM25 relevance. On top of that this service adds:
  * AND-first matching with an OR fallback
  * a custom ranking score (BM25 + phrase bonus + rating + popularity)
  * prefix autocomplete over product names
  * content-based recommendations (category + price + shared keywords)
  * an in-memory TTL cache
"""
import json
import sqlite3
import sys
import time
from collections import OrderedDict
from contextlib import closing
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware

# ─── DATABASE ─────────────────────────────────────────────────────────────────

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "search.db"


def ensure_database() -> None:
    """Build the SQLite database from products.json if it does not exist yet."""
    if not DB_PATH.exists():
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from setup_db import setup_database
        setup_database()


ensure_database()


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def row_to_dict(row) -> dict:
    d = dict(row)
    if isinstance(d.get("keywords"), str):
        d["keywords"] = d["keywords"].split()
    return d


# ─── CACHE (TTL + max size) ───────────────────────────────────────────────────

class SimpleCache:
    def __init__(self, ttl_seconds: float = 120, max_entries: int = 256):
        self._store: "OrderedDict[str, dict]" = OrderedDict()
        self.ttl = ttl_seconds
        self.max_entries = max_entries

    def get(self, key: str):
        entry = self._store.get(key)
        if entry is None:
            return None
        if time.monotonic() - entry["ts"] > self.ttl:
            del self._store[key]
            return None
        return entry["value"]

    def set(self, key: str, value) -> None:
        self._store[key] = {"value": value, "ts": time.monotonic()}
        self._store.move_to_end(key)
        while len(self._store) > self.max_entries:  # evict oldest
            self._store.popitem(last=False)

    def clear(self) -> None:
        self._store.clear()


cache = SimpleCache(ttl_seconds=120, max_entries=256)

# ─── QUERY HELPERS ────────────────────────────────────────────────────────────

SORTS = {
    "price_asc": (lambda p: p["price"], False),
    "price_desc": (lambda p: p["price"], True),
    "rating": (lambda p: p["rating"], True),
    "popularity": (lambda p: p["popularity"], True),
}


def tokenize(text: str) -> list[str]:
    """Split on anything that is not a letter/digit. Output is safe to quote in FTS5."""
    return "".join(c if c.isalnum() else " " for c in text).split()


def build_match(tokens: list[str], mode: str) -> str:
    """
    Build an FTS5 MATCH expression. Every token is quoted, so words such as
    AND / OR / NOT / NEAR are treated as plain text instead of FTS operators.
    Each token is a prefix match ("lap" matches "laptop").
    """
    terms = [f'"{t}"*' for t in tokens]
    return (" OR " if mode == "or" else " ").join(terms)


def relevance_score(p: dict, query_lower: str, bm25: Optional[float]) -> float:
    score = 0.0
    if bm25 is not None:
        score += min(max(-bm25 * 4, 0), 40)          # BM25: more negative = better
    score += (p.get("rating", 0) / 5) * 15            # rating
    score += (p.get("popularity", 0) / 100) * 10      # popularity
    if query_lower and query_lower in p["name"].lower():
        score += 30                                   # exact phrase in name
    return round(score, 1)


def run_search(conn, match: Optional[str], filters: list[str], params: list) -> list[dict]:
    sql = "SELECT p.*"
    all_params: list = []
    where = list(filters)
    if match:
        sql += ", bm25(products_fts, 10.0, 2.0, 5.0) AS bm25_score"   # name > keywords > category
        sql += " FROM products p JOIN products_fts ON products_fts.rowid = p.id"
        where.insert(0, "products_fts MATCH ?")
        all_params.append(match)
    else:
        sql += " FROM products p"
    all_params.extend(params)
    if where:
        sql += " WHERE " + " AND ".join(where)
    return [row_to_dict(r) for r in conn.execute(sql, all_params).fetchall()]


# ─── APP ──────────────────────────────────────────────────────────────────────

app = FastAPI(title="SearchSphere Search Service", version="2.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/search")
def search(
    q: str = Query(default=""),
    category: Optional[str] = Query(default=None),
    min_price: Optional[float] = Query(default=None, alias="minPrice"),
    max_price: Optional[float] = Query(default=None, alias="maxPrice"),
    min_rating: Optional[float] = Query(default=None, alias="minRating"),
    sort: Optional[str] = Query(default=None),
):
    q = (q or "").strip()
    tokens = tokenize(q)

    cache_key = json.dumps(
        {"q": " ".join(tokens).lower() if tokens else ("<no-tokens>" if q else ""), "category": (category or "").lower(),
         "minPrice": min_price, "maxPrice": max_price,
         "minRating": min_rating, "sort": sort},
        sort_keys=True,
    )
    cached = cache.get(cache_key)
    if cached is not None:
        return {**cached, "fromCache": True}

    # A query made only of punctuation matches nothing.
    if q and not tokens:
        payload = {"success": True, "count": 0, "matchMode": "none", "results": []}
        cache.set(cache_key, payload)
        return {**payload, "fromCache": False}

    filters: list[str] = []
    params: list = []
    if category and category.lower() != "all":
        filters.append("p.category COLLATE NOCASE = ?")
        params.append(category)
    if min_price is not None:
        filters.append("p.price >= ?")
        params.append(min_price)
    if max_price is not None:
        filters.append("p.price <= ?")
        params.append(max_price)
    if min_rating is not None:
        filters.append("p.rating >= ?")
        params.append(min_rating)

    with closing(get_db()) as conn:
        if tokens:
            match_mode = "and"
            candidates = run_search(conn, build_match(tokens, "and"), filters, params)
            if not candidates and len(tokens) > 1:       # fall back to OR
                match_mode = "or"
                candidates = run_search(conn, build_match(tokens, "or"), filters, params)
        else:
            match_mode = "browse"
            candidates = run_search(conn, None, filters, params)

    q_lower = q.lower()
    for p in candidates:
        p["_score"] = relevance_score(p, q_lower, p.pop("bm25_score", None))

    if sort in SORTS:
        key, reverse = SORTS[sort]
        candidates.sort(key=key, reverse=reverse)
    else:
        candidates.sort(key=lambda p: p["_score"], reverse=True)

    payload = {"success": True, "count": len(candidates),
               "matchMode": match_mode, "results": candidates}
    cache.set(cache_key, payload)
    return {**payload, "fromCache": False}


@app.get("/autocomplete")
def autocomplete(q: str = Query(default="")):
    tokens = tokenize(q)
    if not tokens:
        return {"success": True, "suggestions": []}

    # Complete words + prefix on the last word, restricted to the product name column.
    terms = [f'"{t}"' for t in tokens[:-1]] + [f'"{tokens[-1]}"*']
    match = "name : (" + " ".join(terms) + ")"

    with closing(get_db()) as conn:
        rows = conn.execute(
            """
            SELECT p.name FROM products p
            JOIN products_fts ON products_fts.rowid = p.id
            WHERE products_fts MATCH ?
            ORDER BY p.popularity DESC
            LIMIT 20
            """,
            (match,),
        ).fetchall()

    names = [r["name"] for r in rows]
    prefix = q.strip().lower()
    names.sort(key=lambda n: not n.lower().startswith(prefix))   # names starting with the query first
    return {"success": True, "suggestions": names[:8]}


@app.get("/recommendations/{product_id}")
def recommendations(product_id: int):
    with closing(get_db()) as conn:
        base_row = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        if not base_row:
            return {"success": False, "recommendations": []}
        base = row_to_dict(base_row)

        def fetch(low: float, high: float) -> list[dict]:
            rows = conn.execute(
                "SELECT * FROM products WHERE id != ? AND category = ? AND price BETWEEN ? AND ?",
                (product_id, base["category"], low, high),
            ).fetchall()
            return [row_to_dict(r) for r in rows]

        candidates = fetch(base["price"] * 0.5, base["price"] * 1.5)
        if len(candidates) < 3:                              # widen if too few similar-priced items
            candidates = fetch(0, float("inf"))

    base_kw = set(base["keywords"])
    for c in candidates:
        c["_shared_keywords"] = len(base_kw & set(c["keywords"]))
    candidates.sort(key=lambda c: (c["_shared_keywords"], c["rating"], c["popularity"]), reverse=True)
    return {"success": True, "recommendations": candidates[:6]}


@app.get("/categories")
def categories():
    with closing(get_db()) as conn:
        rows = conn.execute("SELECT DISTINCT category FROM products ORDER BY category").fetchall()
    return {"success": True, "categories": [r["category"] for r in rows if r["category"]]}


@app.get("/health")
def health():
    with closing(get_db()) as conn:
        count = conn.execute("SELECT COUNT(*) AS c FROM products").fetchone()["c"]
    return {"status": "ok", "products": count, "engine": "sqlite-fts5"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=5001, reload=False)
