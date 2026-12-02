# SearchSphere: Product Search Engine

A full-stack product search app with ranked results, autocomplete, filters and recommendations. The search logic is a **Python (FastAPI) service on top of SQLite FTS5**, fronted by a small Node/Express gateway and a React UI.

![Search results](docs/screenshots/search-results.png)

| Autocomplete | Filters |
|---|---|
| ![Autocomplete](docs/screenshots/autocomplete.png) | ![Filters](docs/screenshots/filters.png) |

## Features

- **Full-text search** using SQLite FTS5 (which maintains an inverted index) with BM25 relevance and prefix matching ("lap" finds "laptop")
- **AND-first matching with OR fallback**: "gaming laptop" returns products containing both words; if none do, it falls back to products containing either word
- **Custom ranking**: BM25 relevance, exact-phrase bonus, product rating and popularity combined into one score
- **Autocomplete** over product names, as you type (debounced on the frontend)
- **Filters and sorting**: category, price range, minimum rating; sort by relevance, price, rating or popularity
- **Recommendations**: similar products from the same category, near the same price, ranked by shared keywords and rating
- **In-memory TTL cache** (2 minutes, max 256 entries) for repeated searches
- **Safe query handling**: user input is tokenized and quoted, so FTS operators such as `AND`, `OR` or stray punctuation can't break a query
- Dark, responsive React interface

## Architecture

```
React (Vite) :5173  ->  Express gateway :5000  ->  FastAPI + SQLite FTS5 :5001
```

| Layer | Role |
|---|---|
| **Frontend** (React + Vite) | Search UI, filters, product cards, recommendations |
| **Gateway** (Node + Express) | Receives frontend requests, forwards them to the Python service with an 8s timeout, returns a clean error if it is down |
| **Search service** (Python + FastAPI) | Query parsing, FTS5 search, ranking, autocomplete, recommendations, caching |

The database is built from `backend/data/products.json` (85 mock products across 15 categories). If `search.db` is missing, the search service creates it automatically on startup.

## How the ranking works

For every matching product the score is the sum of:

| Component | Contribution |
|---|---|
| BM25 relevance (name weighted 10x, keywords 5x, category 2x) | up to 40 |
| Exact query phrase found in the product name | +30 |
| Rating (out of 5) | up to 15 |
| Popularity (out of 100) | up to 10 |

Results are sorted by this score unless another sort is chosen.

## Getting Started

You need Python 3.10+ and Node.js 18+, and **three terminals**.

**1. Search service (Python)**
```bash
cd backend
python -m venv venv
venv\Scripts\activate            
pip install -r requirements.txt
python -m uvicorn services.search_service:app --port 5001
```

**2. Gateway (Node)**
```bash
cd backend
npm install
npm start
```

**3. Frontend (React)**
```bash
cd frontend
npm install
npm run dev
```

Open **http://localhost:5173**.

To use a different gateway address, create `frontend/.env` with `VITE_API_URL=http://your-host:5000`. To rebuild the database manually, run `python services/setup_db.py` from the `backend` folder.

## Tests

```bash
cd backend
pytest
```

The tests cover AND/OR matching, special characters and FTS operators, filters, sorting, caching and cache eviction, autocomplete and recommendations.

## API

All requests go through the gateway (`http://localhost:5000`):

| Endpoint | Description |
|---|---|
| `GET /api/search?q=&category=&minPrice=&maxPrice=&minRating=&sort=` | Ranked search. `sort` is `price_asc`, `price_desc`, `rating` or `popularity` (default: relevance) |
| `GET /api/autocomplete?q=` | Up to 8 product-name suggestions |
| `GET /api/recommendations/:id` | Up to 6 similar products |
| `GET /api/categories` | All categories |
| `GET /api/health` | Gateway and search-service status |

## Project Structure

```
├── backend/
│   ├── data/products.json         # Mock catalog (85 products)
│   ├── services/
│   │   ├── search_service.py      # FastAPI search, ranking, autocomplete, recommendations, cache
│   │   └── setup_db.py            # Builds the SQLite database and FTS5 index
│   ├── tests/test_search.py
│   ├── server.js                  # Express gateway
│   ├── requirements.txt
│   └── package.json
├── frontend/
│   ├── src/components/            # SearchBar, Filters, ProductCard, Recommendations
│   ├── src/App.jsx
│   └── package.json
└── README.md
```

## Limitations

- The catalog is 85 mock products, not real data.
- The cache lives in one process; it is not shared across workers or restarts.
- No authentication, rate limiting or analytics, since this is a demo project.
- Relevance weights are hand-tuned, not learned from user behaviour.

## Possible Improvements

- Typo tolerance (fuzzy matching or trigram index)
- Learning-to-rank from click data
- Redis for a shared cache
- Docker Compose to start all three services with one command