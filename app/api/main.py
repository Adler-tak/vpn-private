"""FastAPI application entrypoint and route mounting."""
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, Request, Depends, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.ext.asyncio import AsyncSession
from app.database.session import get_db
from app.core.exceptions import VPNPrivateError
from app.core.config import settings
from app.core.logging import setup_logging
from app.api.routes import health, payments, admin, windscribe, webapp

logger = setup_logging()


async def _background_traffic_sync_loop():
    """Periodically sync real traffic stats from active panels every 60 seconds."""
    from app.workers.tasks.sync import _async_sync_all_traffic
    await asyncio.sleep(5)
    while True:
        try:
            await _async_sync_all_traffic()
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"Error in background traffic sync loop: {e}")
        await asyncio.sleep(60)


async def _background_expiration_check_loop():
    """Periodically check and process expired subscriptions every 60 seconds (ensures time expirations are handled in docker-compose)."""
    from app.workers.tasks.sync import _async_check_expired
    await asyncio.sleep(10)
    while True:
        try:
            await _async_check_expired()
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"Error in background expiration check loop: {e}")
        await asyncio.sleep(60)


async def _background_inbound_sync_loop():
    """Periodically sync inbounds and metadata from active panels every 24 hours (preserving DB active states)."""
    from app.database.session import AsyncSessionLocal
    from app.database.models.panel import Panel
    from app.api.routes.admin import sync_panel_inbounds_endpoint
    from sqlalchemy import select

    # Initial delay: wait 60 seconds after startup before the first run
    await asyncio.sleep(60)
    while True:
        try:
            logger.info("Executing scheduled 24-hour 3X-UI inbound sync...")
            async with AsyncSessionLocal() as db:
                panels = (await db.execute(select(Panel).where(Panel.is_active == True))).scalars().all()
                class SystemAdmin:
                    telegram_id = 0
                    username = "system_scheduler"

                for p in panels:
                    try:
                        res = await sync_panel_inbounds_endpoint(panel_id=p.id, admin=SystemAdmin(), db=db)
                        logger.info(f"Auto-synced panel {p.name}: {res.get('synced_count', 0)} inbounds (DB active states preserved).")
                    except Exception as pe:
                        logger.error(f"Error auto-syncing panel {p.name}: {pe}")
                        try:
                            await db.rollback()
                        except Exception:
                            pass
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"Error in background 24h inbound sync loop: {e}")

        # 24 hours = 86400 seconds
        await asyncio.sleep(86400)


async def _background_usd_rate_loop():
    """In online mode, refresh the USD rate hourly and reprice USD-based plans."""
    from app.database.session import AsyncSessionLocal
    from app.services import pricing_service

    await asyncio.sleep(30)
    while True:
        try:
            if (await pricing_service.get_config())["mode"] == "auto":
                await pricing_service.refresh_auto_rate()
                async with AsyncSessionLocal() as session:
                    await pricing_service.apply_usd_prices(session)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.warning(f"USD rate refresh skipped: {e}")
        await asyncio.sleep(3600)


async def _background_winback_loop():
    """Periodically execute win-back campaign checks every 2 hours."""
    from app.services.winback_service import WinbackService
    from app.database.session import AsyncSessionLocal

    await asyncio.sleep(120)  # Initial delay 2 mins after boot
    while True:
        try:
            async with AsyncSessionLocal() as session:
                await WinbackService.process_winback_campaign(session=session)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"Error in background winback loop: {e}")

        # 2 hours = 7200 seconds
        await asyncio.sleep(7200)


async def _background_smart_maintenance_loop():
    """Periodically check smart consumption alerts and auto-renewals every 15 minutes."""
    from app.services.smart_alert_service import SmartAlertService
    from app.services.auto_renew_service import AutoRenewService
    from app.database.session import AsyncSessionLocal

    await asyncio.sleep(60)  # Initial delay 1 min after boot
    while True:
        try:
            async with AsyncSessionLocal() as session:
                await SmartAlertService.process_smart_alerts(session=session)
                await AutoRenewService.process_auto_renewals(session=session)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"Error in background smart maintenance loop: {e}")

        # 15 minutes = 900 seconds
        await asyncio.sleep(900)


async def _background_panel_health_loop():
    """Periodically monitor panel connectivity & Xray core status every 60 seconds and notify admins on errors."""
    from app.services.panel_health_service import PanelHealthService
    from app.database.session import AsyncSessionLocal

    await asyncio.sleep(15)  # Initial delay 15 seconds after startup
    while True:
        try:
            async with AsyncSessionLocal() as session:
                await PanelHealthService.check_all_panels_and_alert(db_session=session)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"Error in background panel health loop: {e}")

        # Configurable check interval (default 60 seconds)
        from app.services.settings_service import SettingsService
        interval = SettingsService.get_int("PANEL_HEALTH_CHECK_INTERVAL", 60)
        await asyncio.sleep(max(10, interval))


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting VPN Private API Service...")
    from app.core.security import validate_security_keys
    validate_security_keys()

    # Ensure all database tables exist automatically on startup
    try:
        from app.database.session import engine, Base
        from sqlalchemy import inspect, text

        def _ensure_schema_compatibility(sync_conn):
            inspector = inspect(sync_conn)
            if "panels" in inspector.get_table_names():
                cols = [c["name"] for c in inspector.get_columns("panels")]
                if "panel_type" not in cols:
                    sync_conn.execute(text("ALTER TABLE panels ADD COLUMN panel_type VARCHAR(32) DEFAULT '3x-ui'"))
                    sync_conn.execute(text("UPDATE panels SET panel_type = '3x-ui' WHERE panel_type IS NULL OR panel_type = ''"))
                if "uri_path" not in cols:
                    sync_conn.execute(text("ALTER TABLE panels ADD COLUMN uri_path VARCHAR(255)"))
            if "servers" in inspector.get_table_names():
                srv_cols = [c["name"] for c in inspector.get_columns("servers")]
                if "inbound_id" not in srv_cols:
                    sync_conn.execute(text("ALTER TABLE servers ADD COLUMN inbound_id VARCHAR(36)"))
            if "products" in inspector.get_table_names():
                try:
                    sync_conn.execute(text("ALTER TABLE products ALTER COLUMN allowed_locations TYPE TEXT"))
                except Exception:
                    pass
                prod_cols = [c["name"] for c in inspector.get_columns("products")]
                if "location_mode" not in prod_cols:
                    try:
                        sync_conn.execute(text("ALTER TABLE products ADD COLUMN location_mode VARCHAR(32) DEFAULT 'all'"))
                        sync_conn.execute(text("UPDATE products SET location_mode = CASE WHEN allowed_locations IS NULL OR allowed_locations = 'ALL' THEN 'all' ELSE 'custom' END WHERE location_mode IS NULL"))
                    except Exception:
                        pass
            if "subscriptions" in inspector.get_table_names():
                sub_cols = [c["name"] for c in inspector.get_columns("subscriptions")]
                if "last_grace_at" not in sub_cols:
                    sync_conn.execute(text("ALTER TABLE subscriptions ADD COLUMN last_grace_at DATETIME"))
                if "auto_renew" not in sub_cols:
                    sync_conn.execute(text("ALTER TABLE subscriptions ADD COLUMN auto_renew BOOLEAN DEFAULT 0"))
                if "alert_traffic_sent" not in sub_cols:
                    sync_conn.execute(text("ALTER TABLE subscriptions ADD COLUMN alert_traffic_sent BOOLEAN DEFAULT 0"))
                if "alert_time_sent" not in sub_cols:
                    sync_conn.execute(text("ALTER TABLE subscriptions ADD COLUMN alert_time_sent BOOLEAN DEFAULT 0"))
                if "last_alert_at" not in sub_cols:
                    sync_conn.execute(text("ALTER TABLE subscriptions ADD COLUMN last_alert_at DATETIME"))
                if "last_auto_renew_attempt" not in sub_cols:
                    sync_conn.execute(text("ALTER TABLE subscriptions ADD COLUMN last_auto_renew_attempt DATETIME"))
                if "allowed_locations" not in sub_cols:
                    sync_conn.execute(text("ALTER TABLE subscriptions ADD COLUMN allowed_locations TEXT"))

        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await conn.run_sync(_ensure_schema_compatibility)
        logger.info("Database schema initialized and verified successfully.")

        # Initialize and seed dynamic system settings table (3-to-97 rule)
        try:
            from app.services.settings_service import SettingsService
            await SettingsService.initialize_and_seed()
        except Exception as err:
            logger.warning(f"Could not seed system settings table: {err}")

        # Initialize and seed dynamic balancer locations table
        try:
            from app.services.balancer_location_service import BalancerLocationService
            await BalancerLocationService.initialize_and_seed()
        except Exception as err:
            logger.warning(f"Could not seed balancer locations table: {err}")

        # Synchronize existing database inbounds into Server entities on startup dynamically
        try:
            from app.database.session import AsyncSessionLocal
            from app.modules.servers.allocation import sync_inbounds_to_servers
            from app.database.models.panel import Panel, Inbound
            from sqlalchemy import select
            async with AsyncSessionLocal() as init_db:
                panels = (await init_db.execute(select(Panel))).scalars().all()
                total_init_servers = 0
                for p in panels:
                    inbs = (await init_db.execute(select(Inbound).where(Inbound.panel_id == p.id))).scalars().all()
                    if inbs:
                        synced = await sync_inbounds_to_servers(init_db, p, inbs)
                        total_init_servers += len(synced)
                await init_db.commit()
                if total_init_servers > 0:
                    logger.info(f"Startup dynamically synced {total_init_servers} inbounds to servers.")
        except Exception as err:
            logger.warning(f"Could not run initial inbound-to-server startup sync: {err}")
    except Exception as e:
        logger.error(f"Error ensuring database tables on startup: {e}")

    sync_task = asyncio.create_task(_background_traffic_sync_loop())
    expiration_task = asyncio.create_task(_background_expiration_check_loop())
    inbound_sync_task = asyncio.create_task(_background_inbound_sync_loop())
    winback_task = asyncio.create_task(_background_winback_loop())
    usd_rate_task = asyncio.create_task(_background_usd_rate_loop())
    smart_task = asyncio.create_task(_background_smart_maintenance_loop())
    panel_health_task = asyncio.create_task(_background_panel_health_loop())
    yield
    sync_task.cancel()
    expiration_task.cancel()
    inbound_sync_task.cancel()
    winback_task.cancel()
    usd_rate_task.cancel()
    smart_task.cancel()
    panel_health_task.cancel()
    try:
        await asyncio.gather(usd_rate_task, sync_task, expiration_task, inbound_sync_task, winback_task, smart_task, panel_health_task, return_exceptions=True)
    except asyncio.CancelledError:
        pass
    logger.info("Shutting down VPN Private API Service...")


_WEB_BASE_CACHE: dict = {"value": None, "ts": 0.0}


def set_cached_web_base_path(path: str) -> None:
    """Update the in-memory Web Base Path cache immediately after a DB edit."""
    import time
    cleaned = (path or "").strip().strip("/")
    _WEB_BASE_CACHE["value"] = f"/{cleaned}" if cleaned else ""
    _WEB_BASE_CACHE["ts"] = time.monotonic()


async def get_live_web_base_path(db: AsyncSession | None = None) -> str:
    """Return normalized Web Base Path from DB (5s TTL cache), falling back to settings."""
    import time
    from sqlalchemy import select
    from app.database.models.setting import SystemSetting

    now = time.monotonic()
    if _WEB_BASE_CACHE["value"] is not None and (now - _WEB_BASE_CACHE["ts"]) < 5.0:
        return _WEB_BASE_CACHE["value"]

    raw_val = settings.WEB_BASE_PATH or ""
    if db is not None:
        try:
            res = await db.execute(select(SystemSetting.value).where(SystemSetting.key == "web_base_path"))
            db_val = res.scalar_one_or_none()
            if db_val is not None:
                raw_val = str(db_val)
        except Exception:
            pass

    cleaned = raw_val.strip().strip("/")
    normalized = f"/{cleaned}" if cleaned else ""
    _WEB_BASE_CACHE["value"] = normalized
    _WEB_BASE_CACHE["ts"] = now
    return normalized


def _sanitize_domain_error_message(raw_msg: str) -> str:
    """Strip internal/upstream URLs, httpx boilerplate, and tokens from domain error responses."""
    import re
    msg = str(raw_msg or "خطا در پردازش درخواست.")
    msg = re.sub(r"bot\d+:[A-Za-z0-9_-]+", "bot[REDACTED]", msg)
    msg = re.sub(r"\s*For more information check:\s*https?://\S+", "", msg)
    msg = re.sub(r"https?://[^\s'\"<>)\]]+", "[redacted-url]", msg)
    return msg.strip()


def _inline_admin_ui(admin_html: Path) -> str:
    """Return the admin panel with its theme and FA/EN layer inlined at the marker.

    Inlining keeps the assets behind the same (possibly hidden) web base path as the page.
    """
    html = admin_html.read_text(encoding="utf-8")
    static_dir = admin_html.parent
    css = (static_dir / "admin_theme.css").read_text(encoding="utf-8")
    script = chr(10).join(
        (static_dir / name).read_text(encoding="utf-8") for name in ("admin_ui.js", "admin_extra.js")
    )
    dictionary = (static_dir / "admin_i18n_en.json").read_text(encoding="utf-8").replace("</", "<\\/")
    bundle = (
        f"<style>\n{css}</style>\n"
        f"<script>window.ADMIN_I18N_EN = {dictionary};</script>\n"
        f"<script>\n{script}</script>\n"
    )
    html = html.replace("<!--ADMIN_UI-->", bundle, 1)
    admin_js = static_dir / "admin.js"
    if admin_js.exists() and "<!--ADMIN_JS-->" in html:
        admin_js_text = admin_js.read_text(encoding="utf-8").replace("</script>", "<\\/script>")
        html = html.replace("<!--ADMIN_JS-->", f"<script>\n{admin_js_text}\n</script>", 1)
    return html


def create_app() -> FastAPI:
    env_lower = str(getattr(settings, "ENVIRONMENT", "") or "").strip().lower()
    enable_docs = bool(getattr(settings, "DEBUG", False)) or env_lower in ("development", "local", "dev")
    docs_url = "/docs" if enable_docs else None
    redoc_url = "/redoc" if enable_docs else None
    openapi_url = "/openapi.json" if enable_docs else None

    app = FastAPI(
        title=settings.PROJECT_NAME,
        version="1.0.0",
        lifespan=lifespan,
        docs_url=docs_url,
        redoc_url=redoc_url,
        openapi_url=openapi_url,
    )

    # In production, specify explicit allowed origins for security
    is_prod_like = (not enable_docs) and env_lower not in ("test", "testing")
    allowed_origins = [settings.SERVER_HOST] if (is_prod_like and settings.SERVER_HOST) else ["*"]

    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=True if allowed_origins != ["*"] else False,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "HEAD", "PATCH"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next):
        path = request.url.path or ""
        if (
            path in ("/app", "/webapp", "/mini-app", "/static/webapp.html")
            or path.startswith(f"{settings.API_V1_STR}/webapp")
        ):
            from app.bot.keyboards.default import is_miniapp_enabled
            if not is_miniapp_enabled():
                return JSONResponse(status_code=404, content={"detail": "Mini App is disabled"})

        response = await call_next(request)

        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")

        if not path.startswith(("/app", "/webapp", "/mini-app", "/static/webapp.html")):
            response.headers.setdefault("X-Frame-Options", "DENY")

        if admin._is_https_request(request):
            response.headers.setdefault("Strict-Transport-Security", "max-age=63072000; includeSubDomains")

        if path.startswith("/api/") and "cache-control" not in response.headers:
            response.headers["Cache-Control"] = "no-store"

        return response

    @app.exception_handler(VPNPrivateError)
    async def vpn_private_exception_handler(request: Request, exc: VPNPrivateError):
        return JSONResponse(
            status_code=400,
            content={"detail": _sanitize_domain_error_message(str(exc))},
        )

    app.include_router(health.router, tags=["Health"])
    app.include_router(payments.router, prefix=f"{settings.API_V1_STR}/payments", tags=["Payments"])
    app.include_router(admin.router, prefix=f"{settings.API_V1_STR}/admin", tags=["Admin Web Panel"])
    app.include_router(admin.router, prefix="/api/admin", tags=["Admin Web Panel (Compat)"], include_in_schema=False)
    app.include_router(windscribe.router, prefix=f"{settings.API_V1_STR}/admin/windscribe", tags=["Windscribe Admin"])
    app.include_router(webapp.router, prefix=f"{settings.API_V1_STR}/webapp", tags=["Telegram Mini App"])

    # Third-party front-end libraries only (no app pages), so the panel works without public CDNs.
    app.mount(
        "/static/vendor",
        StaticFiles(directory=Path(__file__).resolve().parent.parent / "static" / "vendor"),
        name="vendor",
    )

    async def _render_admin_panel() -> HTMLResponse:
        admin_html = Path(__file__).resolve().parent.parent / "static" / "admin.html"
        if admin_html.exists():
            return HTMLResponse(content=_inline_admin_ui(admin_html))
        return HTMLResponse("<h1>Web Admin Panel Loading...</h1>")

    @app.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse, include_in_schema=False)
    @app.api_route("/admin", methods=["GET", "HEAD"], response_class=HTMLResponse, include_in_schema=False)
    @app.api_route("/dashboard", methods=["GET", "HEAD"], response_class=HTMLResponse, include_in_schema=False)
    @app.api_route("/static/admin.html", methods=["GET", "HEAD"], response_class=HTMLResponse, include_in_schema=False)
    async def serve_default_admin_routes(db: AsyncSession = Depends(get_db)):
        if await get_live_web_base_path(db):
            raise HTTPException(status_code=404, detail="Not Found")
        return await _render_admin_panel()

    @app.api_route("/app", methods=["GET", "HEAD"], response_class=HTMLResponse, include_in_schema=False)
    @app.api_route("/webapp", methods=["GET", "HEAD"], response_class=HTMLResponse, include_in_schema=False)
    @app.api_route("/mini-app", methods=["GET", "HEAD"], response_class=HTMLResponse, include_in_schema=False)
    @app.api_route("/static/webapp.html", methods=["GET", "HEAD"], response_class=HTMLResponse, include_in_schema=False)
    async def serve_telegram_webapp():
        webapp_html = Path(__file__).resolve().parent.parent / "static" / "webapp.html"
        if webapp_html.exists():
            return HTMLResponse(content=webapp_html.read_text(encoding="utf-8"))
        return HTMLResponse("<h1>Telegram Mini App Loading...</h1>")

    from app.api.auth import get_current_admin
    from app.database.models.user import User

    @app.get("/admin/2fa/setup", include_in_schema=False)
    async def direct_admin_2fa_setup(
        admin_user: User = Depends(get_current_admin),
        db: AsyncSession = Depends(get_db),
    ):
        if await get_live_web_base_path(db):
            raise HTTPException(status_code=404, detail="Not Found")
        from app.api.routes.admin import setup_admin_2fa
        return await setup_admin_2fa(regenerate=False, admin=admin_user, db=db)

    @app.api_route("/{custom_path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def serve_dynamic_web_base_path(
        custom_path: str,
        request: Request,
        db: AsyncSession = Depends(get_db),
    ):
        base = await get_live_web_base_path(db)
        if not base:
            raise HTTPException(status_code=404, detail="Not Found")
        req_path = "/" + custom_path.strip("/")
        if req_path == base:
            return await _render_admin_panel()
        if req_path == f"{base}/2fa/setup" and request.method == "GET":
            from fastapi.security import HTTPAuthorizationCredentials
            auth_val = request.headers.get("authorization", "")
            creds = None
            if auth_val.lower().startswith("bearer "):
                creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=auth_val[7:].strip())
            admin_user = await get_current_admin(request=request, auth_header=creds, db=db)
            from app.api.routes.admin import setup_admin_2fa
            return await setup_admin_2fa(regenerate=False, admin=admin_user, db=db)
        raise HTTPException(status_code=404, detail="Not Found")

    return app


app = create_app()
