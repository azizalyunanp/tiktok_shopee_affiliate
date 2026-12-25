# Context

## Stack
- Python 3.12, PostgreSQL (driver `psycopg[binary]`)
- Playwright (Chromium), httpx, anthropic, python-dotenv
- FastAPI, Uvicorn, Jinja2, HTMX (local static), pytest

## Directories
- `data/`: `images/<product_id>/`, `videos/<product_id>/v<ver>/`, `exports/`, `logs/app.log`, `browser_profile/`, `tiktok_profile/`
- `web/`: `app.py`, `templates/`, `static/`
- `prompts/`: `video_plan_system.txt`
- `tests/`: test suite and fixtures
- `package.json`: scripts `dev`, `serve`, `test` for runners (OpenChamber)

## DB Schema
- PostgreSQL, koneksi via `DATABASE_URL` (env)
- Tables: `products` (incl. `tiktok_product_id`, `tiktok_link_title`), `images`, `video_prompts`, `checklist`, `jobs`, `kalodata_cache`, `scheduled_posts` (incl. `tiktok_video_id`, `ai_label_applied`, `retry_count`, `posted_at`), `post_metrics` (`post_id`, `views`, `fetched_at`)
- `db.py` wraps psycopg: `?` -> `%s`, `lastrowid` via `RETURNING id`
- Tests use `<db>_testing` (`tests/conftest.py`), tables truncated per test

## Key Routes (Local only: 127.0.0.1:8000)
- GET `/`: Dashboard (metrik hari ini, perlu tindakan, grafik views 7 hari, postingan hari ini)
- GET `/products`: Product list
- GET/POST `/products/new`: Scrape URLs or manual entry
- GET `/products/{id}`: Product detail, checklist, generate prompt, TikTok info, schedule batch
- GET `/products/{id}/prompts/{version}`: Prompt cards with copy buttons
- GET `/jobs/{id}`: Job status polling fragment
- GET `/images/{product_id}/{filename}`: Local image server (path validated)
- GET `/videos/{product_id}/{version}/{filename}`: Local video server (path validated)
- GET `/schedules`: TikTok Studio post queue + login status
- POST `/products/{id}/tiktok-info`: Save TikTok Product ID + link title
- POST `/products/{id}/schedule`: Create scheduled post batch
- POST `/schedules/{id}/execute` / `/cancel`: Run or cancel one scheduled post
- POST `/tiktok/login`: Interactive TikTok Studio login (background job)

## Domain Models
- `ProductData`: scraped/manual product fields (+ `tiktok_product_id`, `tiktok_link_title`)
- `VideoPlan`: validated dict (scenes, durations, hook, voiceover, flow_prompt, claims_used, disclosure)
- `scheduled_posts`: batch_id, slot_no, scheduled_time, caption, video_path, post_mode, status (`scheduled`/`uploading`/`uploaded_scheduled`/`posted`/`draft`/`failed`/`cancelled`), `tiktok_video_id`, `ai_label_applied`, `retry_count`, `posted_at`
