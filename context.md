# Context

## Stack
- Python 3.12, SQLite (`sqlite3` stdlib)
- Playwright (Chromium), httpx, anthropic, python-dotenv
- FastAPI, Uvicorn, Jinja2, HTMX (local static), pytest

## Directories
- `data/`: `app.db`, `images/<product_id>/`, `exports/`, `logs/app.log`, `browser_profile/`
- `web/`: `app.py`, `templates/`, `static/`
- `prompts/`: `video_plan_system.txt`
- `tests/`: test suite and fixtures
- `package.json`: scripts `dev`, `serve`, `test` for runners (OpenChamber)

## DB Schema
- SQLite with `PRAGMA foreign_keys = ON`
- Tables: `products`, `images`, `video_prompts`, `checklist`, `jobs`

## Key Routes (Local only: 127.0.0.1:8000)
- GET `/`: Product list
- GET/POST `/products/new`: Scrape URLs or manual entry
- GET `/products/{id}`: Product detail, checklist, generate prompt
- GET `/products/{id}/prompts/{version}`: Prompt cards with copy buttons
- GET `/jobs/{id}`: Job status polling fragment
- GET `/images/{product_id}/{filename}`: Local image server (path validated)

## Domain Models
- `ProductData`: scraped/manual product fields
- `VideoPlan`: validated dict (scenes, durations, hook, voiceover, flow_prompt, claims_used, disclosure)
