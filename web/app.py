from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, Form, UploadFile, File, HTTPException, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response, FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

import config
import db
import jobs
from models import ValidationError
import services

from contextlib import asynccontextmanager

@asynccontextmanager
async def lifespan(app: FastAPI):
    import threading
    import time

    config.setup_logging()
    db.init_db()
    db.reset_interrupted_jobs()

    stop_event = threading.Event()

    def _periodic_verifier() -> None:
        while not stop_event.wait(600):
            try:
                services.verify_and_sync_all()
            except Exception:
                pass

    worker: threading.Thread | None = None
    if not os.getenv("PYTEST_CURRENT_TEST"):
        worker = threading.Thread(target=_periodic_verifier, daemon=True, name="tiktok-verifier")
        worker.start()

    try:
        yield
    finally:
        stop_event.set()
        if worker and worker.is_alive():
            worker.join(timeout=1.0)

app = FastAPI(title="Bot Affiliate Video Prompt", lifespan=lifespan)

BASE_DIR = Path(__file__).parent
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


@app.middleware("http")
async def host_validation_middleware(request: Request, call_next: Any) -> Response:
    host_header = request.headers.get("host", "").split(":")[0].lower()
    allowed_hosts = {"127.0.0.1", "localhost", "testserver"}
    if host_header not in allowed_hosts:
        return Response(content="Akses ditolak: host tidak diizinkan.", status_code=400)
    return await call_next(request)


@app.get("/health")
def health_check() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/v1/models")
def v1_models() -> dict[str, Any]:
    return {"object": "list", "data": []}


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request) -> HTMLResponse:
    summary = services.get_dashboard_summary()
    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context={"summary": summary},
    )


@app.get("/products", response_class=HTMLResponse)
def index(request: Request, status: str | None = None, q: str | None = None) -> HTMLResponse:
    products = services.list_products(status=status, q=q)
    return templates.TemplateResponse(
        request=request,
        name="products_list.html",
        context={
            "products": products,
            "current_status": status,
            "q": q,
        },
    )


@app.get("/trending", response_class=HTMLResponse)
def trending_products(
    request: Request,
    region: str = "ID",
    date_range: str = "last7Day",
    category: str = "all",
    q: str | None = None,
    page: int = 1,
    per_page: int = 15,
    refresh: bool = False,
) -> HTMLResponse:
    import kalodata

    per_page = max(5, min(per_page, 50))
    is_kalo = kalodata.is_kalodata_configured()
    credit_info = kalodata.get_credit_balance() if is_kalo else {"configured": False, "total_remain": 0}

    items: list[dict[str, Any]] = []
    total_count = 0
    error_msg: str | None = None

    if is_kalo:
        items, total_count, error_msg = kalodata.fetch_trending_products(
            region=region,
            date_range=date_range,
            category_id=category if category != "all" else None,
            keyword=q,
            page=page,
            limit=per_page,
            refresh=refresh,
        )
    else:
        error_msg = "KaloData API key belum dikonfigurasi. Silakan tambahkan file ~/.config/kalodata/config.toml atau set variabel lingkungan KALODATA_API_KEY."

    total_pages = max(1, (total_count + per_page - 1) // per_page)
    current_page = max(1, min(page, total_pages))
    has_prev = current_page > 1
    has_next = current_page < total_pages
    start_item = (current_page - 1) * per_page + 1 if total_count > 0 else 0
    end_item = min(current_page * per_page, total_count)

    return templates.TemplateResponse(
        request=request,
        name="trending.html",
        context={
            "items": items,
            "is_kalo": is_kalo,
            "credit_info": credit_info,
            "error_msg": error_msg,
            "region": region,
            "date_range": date_range,
            "supported_regions": kalodata.SUPPORTED_REGIONS,
            "date_ranges": kalodata.DATE_RANGES,
            "current_category": category,
            "q": q,
            "page": current_page,
            "per_page": per_page,
            "total_count": total_count,
            "total_pages": total_pages,
            "has_prev": has_prev,
            "has_next": has_next,
            "prev_page": current_page - 1,
            "next_page": current_page + 1,
            "start_item": start_item,
            "end_item": end_item,
        },
    )


@app.post("/trending/import", response_class=HTMLResponse)
def import_trending(request: Request, item_json: str = Form(...)) -> HTMLResponse:
    import kalodata
    import tiktok
    import services

    try:
        item = json.loads(item_json)
        source = item.get("source")
        if source == "kalodata" and kalodata.is_kalodata_configured():
            prod_id = kalodata.import_kalodata_product(item)
        else:
            prod_id = tiktok.import_trending_product(item)
        prod = services.get_product(prod_id)
        images = prod.get("images", []) if prod else []

        img_tags: list[str] = []
        if images:
            for img in images:
                loc = img.get("local_path")
                if loc:
                    fname = Path(loc).name
                    img_tags.append(
                        f'<img src="/images/{prod_id}/{fname}" style="width:48px; height:48px; object-fit:cover; border-radius:6px; border:2px solid #86efac; box-shadow:0 1px 3px rgba(0,0,0,0.08);" title="Foto produk tersimpan">'
                    )
                elif img.get("remote_url"):
                    img_tags.append(
                        f'<img src="{img["remote_url"]}" style="width:48px; height:48px; object-fit:cover; border-radius:6px; border:2px solid #86efac;" title="Foto remote">'
                    )
        elif item.get("image_urls"):
            for u in item.get("image_urls", []):
                img_tags.append(
                    f'<img src="{u}" style="width:48px; height:48px; object-fit:cover; border-radius:6px; border:2px solid #86efac;" title="Foto preview">'
                )

        images_html = ""
        if img_tags:
            images_html = f"""
            <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap; margin-top:8px;">
              {''.join(img_tags)}
              <span class="badge" style="background:#dcfce7; color:#15803d; font-size:0.75rem;">
                ✓ {len(img_tags)} foto tersedia
              </span>
            </div>
            """

        return HTMLResponse(
            f"""
            <tr style="background:#f0fdf4;">
              <td colspan="7" style="padding:14px 16px; color:#15803d;">
                <div style="font-weight:600; font-size:0.95rem;">
                  ✓ Produk <strong>{item.get('name')}</strong> berhasil diimpor ke antrean database (ID: #{prod_id})!
                </div>
                {images_html}
              </td>
              <td style="padding:14px 16px; vertical-align:middle;">
                <a href="/products/{prod_id}" class="btn btn-sm">Buka Produk &rarr;</a>
              </td>
            </tr>
            """
        )
    except Exception as e:
        return HTMLResponse(
            f"""
            <tr style="background:#fef2f2;">
              <td colspan="8" style="padding:12px; color:#b91c1c;">
                Gagal mengimpor: {e}
              </td>
            </tr>
            """
        )


@app.get("/products/new", response_class=HTMLResponse)
def new_product_form(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request=request, name="product_new.html", context={})


@app.post("/products/new/urls", response_class=HTMLResponse)
def create_scrape_jobs(request: Request, urls: str = Form(...)) -> HTMLResponse:
    url_list = [line.strip() for line in urls.splitlines() if line.strip()]
    if not url_list:
        return HTMLResponse("<div class='alert-banner' style='color:red;'>Tidak ada URL yang dimasukkan.</div>")

    rendered_jobs: list[str] = []
    for u in url_list:
        job_id = jobs.submit(
            kind="scrape",
            fn=services.ingest_url,
            payload={"url": u},
        )
        job_record = jobs.get(job_id)
        html = templates.get_template("partials/job_status.html").render(
            {"request": request, "job": job_record}
        )
        rendered_jobs.append(html)

    return HTMLResponse("\n".join(rendered_jobs))


@app.post("/products/new/manual")
async def create_manual_product(
    name: str = Form(...),
    price: int | None = Form(None),
    price_before: int | None = Form(None),
    sold: int | None = Form(None),
    rating: float | None = Form(None),
    shop_name: str | None = Form(None),
    description: str | None = Form(None),
    images: list[UploadFile] = File(default_factory=list),
) -> RedirectResponse:
    allowed_exts = {".jpg", ".jpeg", ".png", ".webp"}
    max_size = 10 * 1024 * 1024  # 10 MB

    saved_temp_paths: list[Path] = []
    temp_dir = config.DATA_DIR / "temp_uploads"
    temp_dir.mkdir(parents=True, exist_ok=True)

    for idx, img in enumerate(images):
        if not img.filename:
            continue
        ext = Path(img.filename).suffix.lower()
        if ext not in allowed_exts:
            raise HTTPException(status_code=400, detail=f"Ekstensi file {img.filename} tidak didukung.")

        content = await img.read()
        if len(content) > max_size:
            raise HTTPException(status_code=400, detail=f"Ukuran file {img.filename} melebihi batas 10MB.")

        tmp_file = temp_dir / f"upload_{idx}{ext}"
        tmp_file.write_bytes(content)
        saved_temp_paths.append(tmp_file)

    try:
        product_id = services.add_manual_product(
            data={
                "name": name,
                "price": price,
                "price_before": price_before,
                "sold": sold,
                "rating": rating,
                "shop_name": shop_name,
                "description": description,
            },
            image_paths=saved_temp_paths,
        )
    finally:
        for p in saved_temp_paths:
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass

    return RedirectResponse(url=f"/products/{product_id}", status_code=status.HTTP_303_SEE_OTHER)


@app.get("/products/{product_id}", response_class=HTMLResponse)
def product_detail(request: Request, product_id: int) -> HTMLResponse:
    prod = services.get_product(product_id)
    if not prod:
        raise HTTPException(status_code=404, detail="Produk tidak ditemukan")

    img_versions: dict[str, int] = {}
    for im in prod.get("images") or []:
        lp = Path(im["local_path"])
        try:
            img_versions[lp.name] = lp.stat().st_mtime_ns
        except OSError:
            img_versions[lp.name] = 0

    return templates.TemplateResponse(
        request=request,
        name="product_detail.html",
        context={
            "product": prod,
            "img_versions": img_versions,
            "primary_updated": request.query_params.get("primary_updated") == "1",
            "bg_removed": request.query_params.get("bg_removed") == "1",
        },
    )


@app.post("/products/{product_id}/delete")
def delete_product_endpoint(product_id: int) -> RedirectResponse:
    if not services.delete_product(product_id):
        raise HTTPException(status_code=404, detail="Produk tidak ditemukan")
    return RedirectResponse(url="/products", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/products/{product_id}/images/set-primary")
def set_primary_image_endpoint(product_id: int, filename: str = Form(...)) -> RedirectResponse:
    try:
        services.set_primary_image(product_id, filename)
    except ValidationError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return RedirectResponse(url=f"/products/{product_id}?primary_updated=1", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/products/{product_id}/images/remove-bg")
def remove_image_bg_endpoint(product_id: int, filename: str = Form(...)) -> RedirectResponse:
    try:
        services.remove_image_background(product_id, filename)
    except ValidationError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return RedirectResponse(url=f"/products/{product_id}?bg_removed=1", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/products/{product_id}/affiliate", response_class=HTMLResponse)
def save_affiliate(request: Request, product_id: int, affiliate_url: str = Form(...)) -> HTMLResponse:
    services.set_affiliate(product_id, affiliate_url)
    prod = services.get_product(product_id)
    return HTMLResponse(
        f"""
        <form hx-post="/products/{product_id}/affiliate" hx-swap="outerHTML" style="margin-top:16px;">
          <div class="form-group">
            <label for="affiliate_url">Link Affiliate Shopee <span style="color:#16a34a; font-weight:normal;">✓ Tersimpan</span></label>
            <div style="display:flex; gap:8px;">
              <input type="url" name="affiliate_url" id="affiliate_url" class="form-control"
                     value="{prod.get('affiliate_url') or ''}" placeholder="https://shope.ee/..." required>
              <button type="submit" class="btn btn-secondary">Simpan Link</button>
            </div>
          </div>
        </form>
        """
    )


@app.post("/products/{product_id}/generate", response_class=HTMLResponse)
def trigger_generate_job(
    request: Request,
    product_id: int,
    style: str = Form("santai"),
    duration: int = Form(24),
    use_vision: bool = Form(False),
    has_voiceover: bool = Form(False),
) -> HTMLResponse:
    job_id = jobs.submit(
        kind="generate",
        fn=services.generate_prompt,
        payload={
            "product_id": product_id,
            "style": style,
            "duration": duration,
            "use_vision": use_vision,
            "has_voiceover": has_voiceover,
        },
    )
    job_record = jobs.get(job_id)
    return templates.TemplateResponse(
        request=request,
        name="partials/job_status.html",
        context={"job": job_record},
    )


@app.get("/jobs", response_class=HTMLResponse)
def jobs_list_page(request: Request, status: str | None = None) -> HTMLResponse:
    items = jobs.list_jobs(status=status)
    active_count = sum(1 for j in items if j.get("status") in ("queued", "running"))
    return templates.TemplateResponse(
        request=request,
        name="jobs.html",
        context={
            "jobs_list": items,
            "current_status": status,
            "active_count": active_count,
        },
    )


@app.post("/jobs/stop-all")
def stop_all_jobs_endpoint() -> RedirectResponse:
    jobs.stop_all_active()
    return RedirectResponse(url="/jobs", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/jobs/{job_id}/stop")
def stop_job_endpoint(job_id: int) -> RedirectResponse:
    jobs.stop_job(job_id)
    return RedirectResponse(url="/jobs", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/jobs/{job_id}/delete")
def delete_job_endpoint(job_id: int) -> RedirectResponse:
    if not jobs.delete_job(job_id):
        raise HTTPException(status_code=404, detail="Job tidak ditemukan")
    return RedirectResponse(url="/jobs", status_code=status.HTTP_303_SEE_OTHER)


@app.get("/jobs/{job_id}", response_class=HTMLResponse)
def get_job_status(request: Request, job_id: int) -> Response:
    job_record = jobs.get(job_id)
    if not job_record:
        raise HTTPException(status_code=404, detail="Job tidak ditemukan")

    # If job finished successfully and it's a generate job, redirect client to the new prompt view
    if job_record.get("status") == "done" and job_record.get("kind") == "generate":
        prod_id = job_record.get("product_id")
        latest = services.get_prompt(prod_id)
        if latest:
            version = latest["version"]
            response = templates.TemplateResponse(
                request=request,
                name="partials/job_status.html",
                context={"job": job_record},
            )
            response.headers["HX-Redirect"] = f"/products/{prod_id}/prompts/{version}"
            return response

    return templates.TemplateResponse(
        request=request,
        name="partials/job_status.html",
        context={"job": job_record},
    )


@app.get("/products/{product_id}/prompts/{version}.json")
def download_prompt_json(product_id: int, version: int) -> Response:
    prompt_rec = services.get_prompt(product_id, version=version)
    if not prompt_rec:
        raise HTTPException(status_code=404, detail="Prompt tidak ditemukan")

    content = json.dumps(prompt_rec["plan"], indent=2, ensure_ascii=False)
    return Response(
        content=content,
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="product_{product_id}_v{version}.json"'},
    )


@app.get("/products/{product_id}/prompts/{version}", response_class=HTMLResponse)
def view_prompt(request: Request, product_id: int, version: int) -> HTMLResponse:
    prod = services.get_product(product_id)
    if not prod:
        raise HTTPException(status_code=404, detail="Produk tidak ditemukan")

    prompt_rec = services.get_prompt(product_id, version=version)
    if not prompt_rec:
        raise HTTPException(status_code=404, detail=f"Prompt versi {version} tidak ditemukan")

    video_dir = (config.VIDEOS_DIR / str(product_id) / f"v{version}").resolve()
    video_files = [f.name for f in sorted(video_dir.glob("*.mp4"))] if video_dir.exists() and video_dir.is_dir() else []

    import flow_runner

    voiceover_credits_est = flow_runner.estimate_voiceover_credits(prompt_rec["plan"])

    return templates.TemplateResponse(
        request=request,
        name="prompt_view.html",
        context={
            "product": prod,
            "prompt_rec": prompt_rec,
            "plan": prompt_rec["plan"],
            "has_video": len(video_files) > 0,
            "video_files": video_files,
            "voiceover_credits_est": voiceover_credits_est,
            "tts_provider": config.get_tts_provider(),
        },
    )


@app.post("/products/{product_id}/prompts/{version}/scenes/{scene_no}/reference")
def update_scene_reference_endpoint(
    product_id: int,
    version: int,
    scene_no: int,
    reference_image: str = Form(""),
) -> RedirectResponse:
    try:
        services.update_scene_reference_image(
            product_id=product_id,
            version=version,
            scene_no=scene_no,
            reference_image=reference_image.strip() or None,
        )
    except ValidationError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return RedirectResponse(
        url=f"/products/{product_id}/prompts/{version}",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@app.get("/ai-health", response_class=HTMLResponse)
def ai_health_page(request: Request) -> HTMLResponse:
    provider = config.get_llm_provider()
    if provider == "agy":
        effort = config.get_agy_effort() or "default"
        ctx = {
            "llm_provider": provider,
            "provider_label": "Antigravity CLI (agy)",
            "model_label": "AGY_MODEL",
            "model_name": config.get_agy_model() or "agy-default",
            "endpoint_label": "AGY_BIN / AGY_EFFORT",
            "base_url": f"{config.get_agy_bin()} (effort: {effort})",
        }
    else:
        ctx = {
            "llm_provider": provider,
            "provider_label": "Anthropic / Proxy API",
            "model_label": "CLAUDE_MODEL",
            "model_name": config.CLAUDE_MODEL,
            "endpoint_label": "ANTHROPIC_BASE_URL",
            "base_url": config.get_anthropic_base_url() or "https://api.anthropic.com",
        }
    return templates.TemplateResponse(
        request=request,
        name="ai_health.html",
        context=ctx,
    )


@app.get("/ai/status", response_class=HTMLResponse)
def ai_model_status(request: Request) -> HTMLResponse:
    import generator

    st = generator.check_ai_model_health(timeout_seconds=12.0)
    return templates.TemplateResponse(
        request=request,
        name="partials/ai_status.html",
        context={"status": st},
    )


@app.get("/elevenlabs/credits", response_class=HTMLResponse)
def elevenlabs_credits_status(
    request: Request,
    estimated: int = 0,
    refresh: int = 0,
) -> HTMLResponse:
    import config
    import flow_runner

    provider = config.get_tts_provider()
    if provider == "gemini":
        return templates.TemplateResponse(
            request=request,
            name="partials/elevenlabs_credits.html",
            context={
                "tts_provider": "gemini",
                "gemini_voice": config.GEMINI_TTS_VOICE,
                "gemini_model": config.GEMINI_TTS_MODEL,
                "gemini_ready": bool(os.getenv("GEMINI_API_KEY", "").strip()),
                "credits": {"ok": False},
                "estimated": estimated,
            },
        )

    info = flow_runner.get_elevenlabs_credits(force_refresh=bool(refresh))
    return templates.TemplateResponse(
        request=request,
        name="partials/elevenlabs_credits.html",
        context={
            "tts_provider": "elevenlabs",
            "credits": info,
            "estimated": estimated,
        },
    )


@app.post("/products/{product_id}/generate-captions", response_class=HTMLResponse)
def generate_captions_endpoint(
    request: Request, product_id: int, count: int = Form(3)
) -> HTMLResponse:
    captions = services.generate_captions_for_product(product_id, count=count)
    return templates.TemplateResponse(
        request=request,
        name="partials/caption_list.html",
        context={"captions": captions},
    )


@app.post("/products/{product_id}/checklist/{step}", response_class=HTMLResponse)
def toggle_checklist_step(request: Request, product_id: int, step: str) -> HTMLResponse:
    prod = services.get_product(product_id)
    if not prod:
        raise HTTPException(status_code=404, detail="Produk tidak ditemukan")

    current_done = prod.get("checklist", {}).get(step, False)
    new_state = not current_done
    res = services.toggle_checklist(product_id, step, new_state)

    return templates.TemplateResponse(
        request=request,
        name="partials/checklist.html",
        context={
            "product_id": product_id,
            "checklist": res["checklist"],
            "status": res["status"],
        },
    )


@app.get("/images/{product_id}/{filename}")
def serve_image(product_id: int, filename: str) -> FileResponse:
    base_dir = config.IMAGES_DIR.resolve()
    target_path = (config.IMAGES_DIR / str(product_id) / filename).resolve()

    try:
        # Prevent path traversal: ensure target_path is inside base_dir
        if not target_path.is_relative_to(base_dir):
            raise HTTPException(status_code=403, detail="Akses ditolak")
    except ValueError:
        raise HTTPException(status_code=403, detail="Akses ditolak")

    if not target_path.exists() or not target_path.is_file():
        raise HTTPException(status_code=404, detail="Gambar tidak ditemukan")

    return FileResponse(path=str(target_path), headers={"Cache-Control": "no-store"})


@app.get("/videos/{product_id}/{version}/{filename}")
def serve_video(product_id: int, version: int, filename: str) -> FileResponse:
    base_dir = config.VIDEOS_DIR.resolve()
    target_path = (config.VIDEOS_DIR / str(product_id) / f"v{version}" / filename).resolve()

    try:
        if not target_path.is_relative_to(base_dir):
            raise HTTPException(status_code=403, detail="Akses ditolak")
    except ValueError:
        raise HTTPException(status_code=403, detail="Akses ditolak")

    if not target_path.exists() or not target_path.is_file():
        raise HTTPException(status_code=404, detail="Video tidak ditemukan")

    return FileResponse(path=str(target_path), media_type="video/mp4")


@app.get("/flow/status", response_class=HTMLResponse)
def get_flow_status_badge(request: Request) -> HTMLResponse:
    status = services.check_flow_status()
    return templates.TemplateResponse(
        request=request,
        name="partials/flow_status_badge.html",
        context={"status": status},
    )


@app.post("/products/{product_id}/prompts/{version}/render-flow", response_class=HTMLResponse)
def trigger_render_flow_job(
    request: Request,
    product_id: int,
    version: int,
    model: str = Form("omni-flash"),
    force: bool = Form(False),
) -> HTMLResponse:
    job_id = jobs.submit(
        kind="render-flow",
        fn=services.render_flow,
        payload={"product_id": product_id, "version": version, "model": model, "force": bool(force)},
    )
    job_record = jobs.get(job_id)
    return templates.TemplateResponse(
        request=request,
        name="partials/job_status.html",
        context={"job": job_record},
    )


@app.post("/products/{product_id}/prompts/{version}/open-folder", response_class=HTMLResponse)
def open_video_folder(product_id: int, version: int) -> HTMLResponse:
    base_dir = config.VIDEOS_DIR.resolve()
    target_dir = (config.VIDEOS_DIR / str(product_id) / f"v{version}").resolve()

    try:
        if not target_dir.is_relative_to(base_dir):
            raise HTTPException(status_code=403, detail="Akses ditolak")
    except ValueError:
        raise HTTPException(status_code=403, detail="Akses ditolak")

    if not target_dir.exists():
        target_dir.mkdir(parents=True, exist_ok=True)

    ok = services.open_folder_in_os(target_dir)
    if ok:
        return HTMLResponse('<span style="color:#16a34a; font-size:0.8rem; font-weight:600;">✓ Folder dibuka di file manager</span>')
    else:
        return HTMLResponse(f'<span style="color:#6b7280; font-size:0.75rem;">Lokasi: <code>{target_dir}</code></span>')


@app.post("/products/{product_id}/tiktok-info", response_class=HTMLResponse)
def save_tiktok_info(
    request: Request,
    product_id: int,
    tiktok_product_id: str = Form(""),
    tiktok_link_title: str = Form(""),
) -> HTMLResponse:
    prod = services.get_product(product_id)
    if not prod:
        raise HTTPException(status_code=404, detail="Produk tidak ditemukan")

    pid = tiktok_product_id.strip() or None
    title = tiktok_link_title.strip() or None
    if pid and not title:
        title = prod["name"][:30]
    services.update_product_tiktok_info(product_id, pid, title)
    return templates.TemplateResponse(
        request=request,
        name="partials/tiktok_info_form.html",
        context={"product": services.get_product(product_id), "saved": True},
    )


@app.get("/schedules", response_class=HTMLResponse)
def schedules_list(
    request: Request,
    status: str | None = None,
    created: int | None = None,
    rescheduled: int | None = None,
    recovered: int | None = None,
    error: str | None = None,
) -> HTMLResponse:
    import tiktok_uploader

    posts = services.list_scheduled_posts(status=status)
    mass_products = services.list_products_for_mass_schedule()
    scheduler_data = services.list_ready_videos_for_scheduler()
    ready_videos = scheduler_data["ready_videos"]
    products_without_video = scheduler_data["products_without_video"]
    auto_selected = [v for v in ready_videos if v.get("auto_checked")]
    recommended_slots = services.build_schedule_recommendations(auto_selected, spread_days=1, min_gap_minutes=60)
    has_conflict = any(s.get("conflict") for s in recommended_slots)
    login_status = tiktok_uploader.check_tiktok_login_status()
    pending_count = sum(1 for p in posts if p.get("status") == "scheduled")
    failed_count = sum(1 for p in posts if p.get("status") == "failed")
    stale_posting_count = sum(1 for p in posts if p.get("status") == "uploading")
    default_re_dt = (datetime.now() + timedelta(hours=1)).replace(second=0, microsecond=0)
    if default_re_dt.minute % 5 != 0:
        default_re_dt += timedelta(minutes=5 - (default_re_dt.minute % 5))
    return templates.TemplateResponse(
        request=request,
        name="schedules.html",
        context={
            "posts": posts,
            "mass_products": mass_products,
            "ready_videos": ready_videos,
            "products_without_video": products_without_video,
            "recommended_slots": recommended_slots,
            "spread_days": 1,
            "min_gap_minutes": 60,
            "has_conflict": has_conflict,
            "default_start_date": datetime.now().strftime("%Y-%m-%d"),
            "default_reschedule_start": default_re_dt.strftime("%Y-%m-%dT%H:%M"),
            "current_status": status,
            "login_status": login_status,
            "checked_at": datetime.now().strftime("%H:%M:%S"),
            "created_slots": created,
            "rescheduled_count": rescheduled,
            "recovered_count": recovered,
            "mass_error": error,
            "pending_count": pending_count,
            "failed_count": failed_count,
            "stale_posting_count": stale_posting_count,
            "ai_label_enabled": config.TIKTOK_AI_LABEL,
            "ai_summary": None,
            "ai_recommendations": {},
        },
    )


@app.post("/schedules/recommend-slots", response_class=HTMLResponse)
async def schedules_recommend_slots(request: Request) -> HTMLResponse:
    form = await request.form()
    selected_keys = {str(k).strip() for k in form.getlist("video_keys") if str(k).strip()}
    spread_days = int(form.get("spread_days") or 1)
    min_gap_minutes = int(form.get("min_gap_minutes") or 60)
    mode = str(form.get("recalc_mode") or "auto").strip()

    scheduler_data = services.list_ready_videos_for_scheduler()
    by_key = {v["key"]: v for v in scheduler_data["ready_videos"]}

    if mode == "validate":
        slot_keys = [str(k).strip() for k in form.getlist("slot_key")]
        slot_dates = [str(d).strip() for d in form.getlist("slot_date")]
        slot_times = [str(t).strip() for t in form.getlist("slot_time")]
        raw_slots: list[dict[str, Any]] = []
        for idx, k in enumerate(slot_keys):
            if k not in by_key or (selected_keys and k not in selected_keys):
                continue
            v = by_key[k]
            raw_slots.append(
                {
                    "key": k,
                    "product_id": v["product_id"],
                    "product_name": v["product_name"],
                    "version": v["version"],
                    "video_path": v["video_path"],
                    "date": slot_dates[idx] if idx < len(slot_dates) else "",
                    "time": slot_times[idx] if idx < len(slot_times) else "",
                    "reason": "Jam disesuaikan manual",
                }
            )
        recommended_slots, has_conflict = services.check_slot_conflicts(
            raw_slots, min_gap_minutes=min_gap_minutes
        )
    else:
        selected_videos = [by_key[k] for k in form.getlist("video_keys") if k in by_key]
        recommended_slots = services.build_schedule_recommendations(
            selected_videos,
            spread_days=spread_days,
            min_gap_minutes=min_gap_minutes,
        )
        has_conflict = any(s.get("conflict") for s in recommended_slots)

    return templates.TemplateResponse(
        request=request,
        name="partials/schedule_slots_panel.html",
        context={
            "recommended_slots": recommended_slots,
            "spread_days": spread_days,
            "min_gap_minutes": min_gap_minutes,
            "has_conflict": has_conflict,
            "ai_label_enabled": config.TIKTOK_AI_LABEL,
        },
    )


@app.post("/schedules/create-from-slots")
async def schedules_create_from_slots(request: Request):
    from urllib.parse import quote

    form = await request.form()
    slot_keys = [str(k).strip() for k in form.getlist("slot_key")]
    slot_dates = [str(d).strip() for d in form.getlist("slot_date")]
    slot_times = [str(t).strip() for t in form.getlist("slot_time")]
    post_mode = str(form.get("post_mode") or "schedule").strip()
    min_gap_minutes = int(form.get("min_gap_minutes") or 60)

    scheduler_data = services.list_ready_videos_for_scheduler()
    by_key = {v["key"]: v for v in scheduler_data["ready_videos"]}

    slots: list[dict[str, Any]] = []
    for idx, k in enumerate(slot_keys):
        if k not in by_key:
            continue
        v = by_key[k]
        slots.append(
            {
                "product_id": v["product_id"],
                "version": v["version"],
                "video_path": v["video_path"],
                "date": slot_dates[idx] if idx < len(slot_dates) else "",
                "time": slot_times[idx] if idx < len(slot_times) else "",
            }
        )

    try:
        res = services.create_schedule_from_slots(
            slots=slots, post_mode=post_mode, min_gap_minutes=min_gap_minutes
        )
        return RedirectResponse(url=f"/schedules?created={res['total_slots']}", status_code=303)
    except Exception as e:
        return RedirectResponse(url=f"/schedules?error={quote(str(e))}", status_code=303)


@app.post("/schedules/ai-recommend", response_class=HTMLResponse)
async def schedules_ai_recommend(request: Request) -> HTMLResponse:
    form = await request.form()
    raw_ids = form.getlist("product_ids")
    product_ids = [int(x) for x in raw_ids if str(x).isdigit()]
    start_date = str(form.get("start_date") or datetime.now().strftime("%Y-%m-%d")).strip()
    slots_per_product = int(form.get("slots_per_product") or 2)
    min_gap_minutes = int(form.get("min_gap_minutes") or 60)

    mass_products = services.list_products_for_mass_schedule()
    ai_summary = None
    ai_recommendations: dict[int, dict[str, Any]] = {}
    ai_error = None

    try:
        res = services.recommend_mass_schedule(
            product_ids=product_ids,
            start_date=start_date,
            slots_per_product=slots_per_product,
            min_gap_minutes=min_gap_minutes,
        )
        ai_summary = res.get("summary")
        for rec in res.get("recommendations", []):
            ai_recommendations[int(rec["product_id"])] = rec
    except Exception as e:
        ai_error = str(e)

    return templates.TemplateResponse(
        request=request,
        name="partials/mass_schedule_table.html",
        context={
            "mass_products": mass_products,
            "selected_ids": set(product_ids),
            "slots_per_product": slots_per_product,
            "ai_summary": ai_summary,
            "ai_recommendations": ai_recommendations,
            "ai_error": ai_error,
        },
    )


@app.post("/schedules/mass-create")
async def schedules_mass_create(request: Request):
    from urllib.parse import quote

    form = await request.form()
    raw_ids = form.getlist("product_ids")
    product_ids = [int(x) for x in raw_ids if str(x).isdigit()]
    post_mode = str(form.get("post_mode") or "schedule").strip()

    if not product_ids:
        return RedirectResponse(
            url=f"/schedules?error={quote('Pilih minimal 1 produk untuk dijadwalkan.')}",
            status_code=303,
        )

    items: list[dict[str, Any]] = []
    for pid in product_ids:
        raw_times = [str(v).strip() for v in form.getlist(f"slots_{pid}") if str(v).strip()]
        times: list[str] = []
        for rt in raw_times:
            times.extend([t.strip() for t in rt.split(",") if t.strip()])
        if times:
            items.append({"product_id": pid, "times": times})

    if not items:
        return RedirectResponse(
            url=f"/schedules?error={quote('Jam tayang belum diisi. Klik Cek Rekomendasi Jam AI atau isi manual (YYYY-MM-DD HH:MM).')}",
            status_code=303,
        )

    try:
        res = services.create_mass_schedule(items=items, post_mode=post_mode)
        return RedirectResponse(url=f"/schedules?created={res['total_slots']}", status_code=303)
    except Exception as e:
        return RedirectResponse(url=f"/schedules?error={quote(str(e))}", status_code=303)


@app.post("/schedules/rolling-create")
async def schedules_rolling_create(request: Request):
    from urllib.parse import quote

    form = await request.form()
    raw_ids = form.getlist("product_ids")
    product_ids = [int(x) for x in raw_ids if str(x).isdigit()]
    post_mode = str(form.get("post_mode") or "schedule").strip()
    slots_per_product = int(form.get("slots_per_product") or 2)
    auto_match_videos = str(form.get("auto_match_videos") or "").strip().lower() in ("1", "true", "on", "yes")
    rolling_start = str(form.get("rolling_start") or "").strip() or None
    try:
        rolling_interval_hours = float(form.get("rolling_interval_hours") or 4.0)
    except ValueError:
        rolling_interval_hours = 4.0

    if not product_ids:
        return RedirectResponse(
            url=f"/schedules?error={quote('Pilih minimal 1 produk untuk dijadwalkan rolling.')}",
            status_code=303,
        )

    try:
        res = services.create_rolling_schedule(
            product_ids=product_ids,
            slots_per_product=slots_per_product,
            start_time=rolling_start,
            interval_hours=rolling_interval_hours,
            post_mode=post_mode,
            auto_match_videos=auto_match_videos,
        )
        return RedirectResponse(url=f"/schedules?created={res['total_slots']}", status_code=303)
    except Exception as e:
        return RedirectResponse(url=f"/schedules?error={quote(str(e))}", status_code=303)


@app.post("/schedules/auto-pipeline", response_class=HTMLResponse)
async def schedules_auto_pipeline(request: Request) -> HTMLResponse:
    form = await request.form()
    raw_ids = form.getlist("product_ids")
    product_ids = [int(x) for x in raw_ids if str(x).isdigit()]
    if not product_ids:
        return HTMLResponse(
            '<span class="badge" style="background:#fee2e2; color:#b91c1c;">⚠ Pilih minimal 1 produk untuk Auto-Pipeline.</span>'
        )

    slots_per_product = int(form.get("slots_per_product") or 2)
    auto_match_videos = str(form.get("auto_match_videos") or "").strip().lower() in ("1", "true", "on", "yes")
    style = str(form.get("pipeline_style") or "storytelling").strip() or "storytelling"
    duration = int(form.get("pipeline_duration") or 24)
    has_voiceover = str(form.get("pipeline_voiceover") or "").strip().lower() in ("1", "true", "on", "yes")
    flow_model = str(form.get("pipeline_flow_model") or "omni-flash").strip() or "omni-flash"
    schedule_mode = str(form.get("pipeline_schedule_mode") or "rolling").strip()
    post_mode = str(form.get("post_mode") or "schedule").strip()
    rolling_start = str(form.get("rolling_start") or "").strip() or None
    try:
        rolling_interval_hours = float(form.get("rolling_interval_hours") or 4.0)
    except ValueError:
        rolling_interval_hours = 4.0

    job_id = jobs.submit(
        kind="auto-schedule-pipeline",
        fn=services.auto_prepare_and_schedule,
        payload={
            "product_ids": product_ids,
            "slots_per_product": slots_per_product,
            "style": style,
            "duration": duration,
            "has_voiceover": has_voiceover,
            "flow_model": flow_model,
            "schedule_mode": schedule_mode,
            "start_time": rolling_start,
            "interval_hours": rolling_interval_hours,
            "post_mode": post_mode,
            "auto_match_videos": auto_match_videos,
        },
    )
    return HTMLResponse(
        f'<span class="badge" style="background:#dbeafe; color:#1e40af;" '
        f'hx-get="/schedules/pipeline-status/{job_id}" hx-trigger="load delay:4s" hx-swap="outerHTML">'
        f'⏳ Menjalankan Auto-Pipeline ({len(product_ids)} produk, Job #{job_id})...</span>'
    )


@app.get("/schedules/pipeline-status/{job_id}", response_class=HTMLResponse)
def pipeline_schedule_status(job_id: int) -> HTMLResponse:
    import html as _html

    job_record = jobs.get(job_id)
    if not job_record or job_record.get("status") in ("queued", "running"):
        return HTMLResponse(
            f'<span class="badge" style="background:#dbeafe; color:#1e40af;" '
            f'hx-get="/schedules/pipeline-status/{job_id}" hx-trigger="load delay:4s" hx-swap="outerHTML">'
            f'⏳ Memproses Auto Prompt → Flow → Schedule (Job #{job_id})...</span>'
        )
    if job_record.get("status") == "failed":
        err = _html.escape(str(job_record.get("error") or "Gagal memproses pipeline"))
        return HTMLResponse(
            f'<span class="badge" style="background:#fee2e2; color:#b91c1c;">⚠ Pipeline gagal: {err}</span>'
        )

    res = job_record.get("result") or {}
    if isinstance(res, str):
        try:
            res = json.loads(res)
        except Exception:
            res = {}
    failed_list = res.get("failed_products") or []
    summary = (
        f"✓ Selesai: {res.get('succeeded_products', 0)}/{res.get('total_products', 0)} produk, "
        f"{res.get('generated_prompts', 0)} prompt baru, {res.get('rendered_videos', 0)} video baru, "
        f"{res.get('total_slots', 0)} slot jadwal."
    )
    if failed_list:
        failed_ids = ", ".join(f"#{f.get('product_id')}" for f in failed_list)
        return HTMLResponse(
            f'<span class="badge" style="background:#fef3c7; color:#92400e;">'
            f'{_html.escape(summary)} Gagal: {_html.escape(failed_ids)} — <a href="/schedules">Muat ulang</a></span>'
        )
    return HTMLResponse(
        f'<span class="badge" style="background:#dcfce7; color:#15803d;">{_html.escape(summary)} Memuat ulang...</span>',
        headers={"HX-Refresh": "true"},
    )


@app.post("/schedules/execute-pending", response_class=HTMLResponse)
def execute_pending_schedules_endpoint() -> HTMLResponse:
    job_id = jobs.submit(
        kind="tiktok-post-batch",
        fn=services.execute_all_pending_schedules,
        payload={},
    )
    return HTMLResponse(
        f'<span class="badge" style="background:#dbeafe; color:#1e40af;" '
        f'hx-get="/schedules/batch-status/{job_id}" hx-trigger="load delay:4s" hx-swap="outerHTML">'
        f'⏳ Menjalankan semua antrean pending (Job #{job_id})...</span>'
    )


@app.post("/schedules/execute-failed", response_class=HTMLResponse)
def execute_failed_schedules_endpoint() -> HTMLResponse:
    job_id = jobs.submit(
        kind="tiktok-post-batch",
        fn=services.execute_all_failed_schedules,
        payload={},
    )
    return HTMLResponse(
        f'<span class="badge" style="background:#dbeafe; color:#1e40af;" '
        f'hx-get="/schedules/batch-status/{job_id}" hx-trigger="load delay:4s" hx-swap="outerHTML">'
        f'⏳ Menjalankan ulang semua antrean gagal (Job #{job_id})...</span>'
    )


@app.get("/schedules/batch-status/{job_id}", response_class=HTMLResponse)
def batch_schedule_status(job_id: int) -> HTMLResponse:
    job_record = jobs.get(job_id)
    if not job_record or job_record.get("status") in ("queued", "running"):
        return HTMLResponse(
            f'<span class="badge" style="background:#dbeafe; color:#1e40af;" '
            f'hx-get="/schedules/batch-status/{job_id}" hx-trigger="load delay:4s" hx-swap="outerHTML">'
            f'⏳ Menjalankan semua antrean pending (Job #{job_id})...</span>'
        )
    return HTMLResponse(
        '<span class="badge" style="background:#dcfce7; color:#15803d;">✓ Selesai, memuat ulang halaman...</span>',
        headers={"HX-Refresh": "true"},
    )


@app.post("/schedules/{post_id}/execute", response_class=HTMLResponse)
def execute_scheduled_post_endpoint(request: Request, post_id: int) -> HTMLResponse:
    post = services.get_scheduled_post(post_id)
    if not post:
        raise HTTPException(status_code=404, detail="Jadwal tidak ditemukan")

    job_id = jobs.submit(
        kind="tiktok-post",
        fn=services.execute_scheduled_post,
        payload={"post_id": post_id},
    )
    return templates.TemplateResponse(
        request=request,
        name="partials/schedule_row.html",
        context={"post": services.get_scheduled_post(post_id), "job_id": job_id},
    )


@app.post("/schedules/verify", response_class=HTMLResponse)
def verify_schedules_endpoint() -> HTMLResponse:
    job_id = jobs.submit(
        kind="tiktok-verify",
        fn=services.verify_and_sync_all,
        payload={},
    )
    return HTMLResponse(
        f'<span class="badge" style="background:#dbeafe; color:#1e40af;" '
        f'hx-get="/schedules/verify-status/{job_id}" hx-trigger="load delay:3s" hx-swap="outerHTML">'
        f'⏳ Memverifikasi status tayang di TikTok Studio (Job #{job_id})...</span>'
    )


@app.get("/schedules/verify-status/{job_id}", response_class=HTMLResponse)
def verify_schedule_status(job_id: int) -> HTMLResponse:
    import html as _html

    job_record = jobs.get(job_id)
    if not job_record or job_record.get("status") in ("queued", "running"):
        return HTMLResponse(
            f'<span class="badge" style="background:#dbeafe; color:#1e40af;" '
            f'hx-get="/schedules/verify-status/{job_id}" hx-trigger="load delay:3s" hx-swap="outerHTML">'
            f'⏳ Memverifikasi status tayang (Job #{job_id})...</span>'
        )
    if job_record.get("status") == "failed":
        err = _html.escape(str(job_record.get("error") or "Gagal verifikasi"))
        return HTMLResponse(
            f'<span class="badge" style="background:#fee2e2; color:#b91c1c;">⚠ Verifikasi gagal: {err}</span>'
        )
    res = job_record.get("result") or {}
    if isinstance(res, str):
        try:
            res = json.loads(res)
        except Exception:
            res = {}
    return HTMLResponse(
        f'<span class="badge" style="background:#dcfce7; color:#15803d;">'
        f'✓ Dicek: {res.get("checked", 0)}, Tayang: {res.get("verified_posted", 0)}, Views: {res.get("views_synced", 0)}. Memuat ulang...</span>',
        headers={"HX-Refresh": "true"},
    )


@app.post("/schedules/{post_id}/cancel", response_class=HTMLResponse)
def cancel_scheduled_post(request: Request, post_id: int) -> HTMLResponse:
    post = services.get_scheduled_post(post_id)
    if not post:
        raise HTTPException(status_code=404, detail="Jadwal tidak ditemukan")
    with db.db_session() as conn:
        conn.execute(
            "UPDATE scheduled_posts SET status = 'cancelled', result_message = 'Dibatalkan pengguna' WHERE id = ? AND status = 'scheduled'",
            (post_id,),
        )
    return templates.TemplateResponse(
        request=request,
        name="partials/schedule_row.html",
        context={"post": services.get_scheduled_post(post_id)},
    )


@app.post("/schedules/{post_id}/reschedule", response_class=HTMLResponse)
def reschedule_post_endpoint(
    request: Request,
    post_id: int,
    scheduled_time: str = Form(...),
) -> HTMLResponse:
    try:
        updated = services.reschedule_post(post_id, scheduled_time)
    except ValidationError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return templates.TemplateResponse(
        request=request,
        name="partials/schedule_row.html",
        context={"post": updated},
    )


@app.post("/schedules/{post_id}/update", response_class=HTMLResponse)
def update_post_endpoint(
    request: Request,
    post_id: int,
    scheduled_time: str = Form(...),
    caption: str = Form(...),
    video_path: str = Form(""),
) -> HTMLResponse:
    try:
        updated = services.update_scheduled_post(
            post_id=post_id,
            scheduled_time=scheduled_time,
            caption=caption,
            video_path=video_path or None,
        )
    except ValidationError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return templates.TemplateResponse(
        request=request,
        name="partials/schedule_row.html",
        context={"post": updated},
    )


@app.post("/schedules/recover-stale")
def recover_stale_schedules_endpoint() -> RedirectResponse:
    count = services.recover_stale_posting_schedules()
    return RedirectResponse(
        url=f"/schedules?recovered={count}",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@app.post("/schedules/reschedule-failed")
def reschedule_failed_schedules_endpoint(
    start_time: str = Form(""),
    interval_minutes: int = Form(60),
) -> RedirectResponse:
    from urllib.parse import quote

    try:
        res = services.reschedule_failed_posts(
            start_time=start_time or None,
            interval_minutes=interval_minutes,
        )
    except ValidationError as e:
        return RedirectResponse(
            url=f"/schedules?error={quote(str(e))}",
            status_code=status.HTTP_303_SEE_OTHER,
        )
    return RedirectResponse(
        url=f"/schedules?rescheduled={res['count']}",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@app.post("/schedules/bulk-delete")
def bulk_delete_schedules_endpoint(post_ids: list[int] = Form([])) -> RedirectResponse:
    services.bulk_delete_scheduled_posts(post_ids)
    return RedirectResponse(url="/schedules", status_code=status.HTTP_303_SEE_OTHER)


@app.get("/schedules/{post_id}/row", response_class=HTMLResponse)
def scheduled_post_row(request: Request, post_id: int, job_id: int | None = None) -> HTMLResponse:
    post = services.get_scheduled_post(post_id)
    if not post:
        raise HTTPException(status_code=404, detail="Jadwal tidak ditemukan")
    job_status = None
    if job_id:
        job_record = jobs.get(job_id)
        if job_record:
            job_status = job_record.get("status")
    resp = templates.TemplateResponse(
        request=request,
        name="partials/schedule_row.html",
        context={"post": post, "job_id": job_id, "job_status": job_status},
    )
    if post.get("status") not in ("scheduled", "uploading") and (
        job_id or job_status in ("done", "failed", "stopped")
    ):
        resp.headers["HX-Refresh"] = "true"
    elif job_status in ("done", "failed", "stopped"):
        resp.headers["HX-Refresh"] = "true"
    return resp


@app.post("/products/{product_id}/schedule", response_class=HTMLResponse)
def create_schedule_batch_endpoint(
    request: Request,
    product_id: int,
    slot_count: int = Form(3),
    start_time: str = Form(""),
    interval_hours: float = Form(4.0),
    post_mode: str = Form("schedule"),
) -> HTMLResponse:
    try:
        result = services.create_schedule_batch(
            product_id=product_id,
            slot_count=slot_count,
            start_time=start_time.strip() or None,
            interval_hours=interval_hours,
            post_mode=post_mode,
        )
        return templates.TemplateResponse(
            request=request,
            name="partials/schedule_created.html",
            context={"result": result},
        )
    except ValidationError as e:
        return HTMLResponse(
            f'<div class="alert-banner" style="color:#b91c1c; padding:10px; border-radius:6px; background:#fef2f2;">⚠️ {e}</div>'
        )


@app.post("/tiktok/login", response_class=HTMLResponse)
def trigger_tiktok_login(request: Request) -> HTMLResponse:
    job_id = jobs.submit(
        kind="tiktok-login",
        fn=services.tiktok_login,
        payload={},
    )
    job_record = jobs.get(job_id)
    return templates.TemplateResponse(
        request=request,
        name="partials/job_status.html",
        context={"job": job_record},
    )


@app.get("/schedules/login-status", response_class=HTMLResponse)
def tiktok_login_status_fragment(request: Request) -> HTMLResponse:
    import tiktok_uploader

    status = tiktok_uploader.check_tiktok_login_status()
    return templates.TemplateResponse(
        request=request,
        name="partials/tiktok_login_status.html",
        context={
            "login_status": status,
            "checked_at": datetime.now().strftime("%H:%M:%S"),
        },
    )
