# app/main.py
from fastapi import APIRouter, FastAPI, Depends, HTTPException, BackgroundTasks, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from typing import List, Dict
from sqlalchemy import text
from sqlalchemy.orm import Session
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import logging
import json
import os
import re
import time
import subprocess
import threading
from pathlib import Path
from contextlib import asynccontextmanager

from app.config import BASE_DIR, get_settings
from app.database import get_db, get_session
from app.models import Device, Comment, AutomationRun, PostAction
from app.schemas import *
from app.automation.engine import EnhancedFacebookCommentBot
from app.services.users import ensure_first_admin
from app.services.devices import clean_groups, configured_devices, device_info, load_config, save_config
from app.services.runs import (
    Heartbeat, acquire_devices, busy_devices, describe_busy, ensure_devices, release_devices, release_stale_locks,
)
from app.services.worker_status import worker_info
from app.auth.deps import require_admin
from app.limiter import limiter
from app.routers import (
    admin_ai, admin_campaigns, admin_overview, admin_settings, admin_users, auth, campaigns, notifications, pages,
)

settings = get_settings()

# Configure logging
logging.basicConfig(
    level=settings.log_level,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Schema is managed by Alembic: run `alembic upgrade head` before starting

# Anyone who knows the JWT secret can log in as any user, so never run with a weak one
if settings.jwt_secret_problem:
    raise RuntimeError(f"{settings.jwt_secret_problem}. Generate one with: "
                       "python -c \"import secrets; print(secrets.token_urlsafe(48))\" and put it in .env")

# Initialize bot instance
bot = None

STATIC_DIR = BASE_DIR / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Lifespan manager for startup/shutdown events"""
    global bot
    # Startup: Initialize bot
    logger.info("Starting up...")
    db = get_session()
    try:
        ensure_first_admin(db)
    finally:
        db.close()
    bot = EnhancedFacebookCommentBot()
    yield
    # Shutdown: Cleanup
    logger.info("Shutting down...")
    if bot and bot.is_running:
        bot.is_running = False


# Create FastAPI app
app = FastAPI(
    title="Facebook Automation SaaS API",
    description="""
Multi-user Facebook like / comment / share automation.

**Auth:** `/auth/*` (login sets httpOnly cookies; `Authorization: Bearer <access token>` also works).
**Admin APIs:** `/api/admin/*` (admin role required).

**Admin automation flow:**
1. Configure devices (`POST /api/admin/config/devices`)
2. Check ADB connection (`GET /api/admin/adb/devices`) and FB login state (`GET /api/admin/adb/fb-login`)
3. Like / comment / share per device (`POST /api/admin/actions/batch`)
4. Track progress (`GET /api/admin/automation/status`, `GET /api/admin/actions`)

**Web UI:** `/`  |  **Swagger docs:** `/docs`  |  **ReDoc:** `/redoc`
""",
    version="4.0.0",
    lifespan=lifespan,
    docs_url="/docs" if settings.api_docs else None,
    redoc_url="/redoc" if settings.api_docs else None,
    openapi_url="/openapi.json" if settings.api_docs else None,
    contact={"name": "iBOS Limited"},
    license_info={"name": "Proprietary"},
)

# Add CORS middleware
# CORS_ORIGINS env: "*" (any origin) or comma-separated origins, e.g. "http://localhost:3000,https://myapp.example.com"
_cors_origins = settings.cors_origin_list
_cors_credentials = _cors_origins != ["*"]  # credentials not allowed with wildcard origin (browser spec)

# Pages are plain HTML with inline scripts; external code is limited to Google Fonts and Google Sign-In
CONTENT_SECURITY_POLICY = "; ".join([
    "default-src 'self'",
    "script-src 'self' 'unsafe-inline' https://accounts.google.com",
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://accounts.google.com",
    "font-src 'self' https://fonts.gstatic.com",
    "img-src 'self' data: https:",
    "connect-src 'self' https://accounts.google.com",
    "frame-src https://accounts.google.com",
    "frame-ancestors 'none'",
    "base-uri 'self'",
    "form-action 'self'",
])


@app.middleware("http")
async def security_headers(request, call_next):
    response = await call_next(request)
    h = response.headers
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("X-Frame-Options", "DENY")
    h.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if settings.cookie_secure:
        h.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    # Swagger UI loads its own scripts from a CDN, so the strict policy is for our pages only
    if h.get("content-type", "").startswith("text/html") and not request.url.path.startswith(("/docs", "/redoc")):
        h.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
    return response


app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=_cors_credentials,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["*"],
)


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
app.include_router(auth.router)
app.include_router(admin_users.router)
app.include_router(campaigns.router)
app.include_router(admin_campaigns.router)
app.include_router(admin_overview.router)
app.include_router(admin_ai.router)
app.include_router(admin_settings.router)
app.include_router(notifications.router)
app.include_router(pages.router)

# Device / automation endpoints: admin only
admin_api = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])

# ==================== API Endpoints ====================


# ==================== Config Management ====================

@admin_api.get("/config", response_model=AppConfig, tags=["Config"])
async def get_config():
    """Get current app configuration (config.json contents, plus each phone's group and display name)"""
    cfg = load_config()
    return {**cfg, "device_groups": cfg.get("device_groups") or [], "device_info": device_info(cfg)}


@admin_api.post("/config/devices", response_model=DeviceListUpdateResponse, tags=["Config"])
async def update_config_devices(payload: DeviceListUpdate):
    """Update the device list (and the device groups, if given) in config.json"""
    cfg = load_config()
    cfg["devices"] = list(dict.fromkeys(d.strip() for d in payload.devices if d.strip()))
    if payload.device_groups is not None:
        try:
            cfg["device_groups"] = clean_groups([g.model_dump() for g in payload.device_groups])
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    save_config(cfg)
    return {"devices": cfg["devices"], "device_groups": cfg.get("device_groups") or [], "device_info": device_info(cfg)}


# ==================== ADB Device Management ====================

@admin_api.get("/adb/devices", response_model=AdbDevicesResponse, tags=["ADB"])
async def list_adb_devices():
    """List devices currently connected to ADB"""
    adb_path = (bot.adb_path if bot else None) or settings.adb_path
    devices = []
    try:
        result = subprocess.run(
            [adb_path, "devices", "-l"],
            capture_output=True, text=True, timeout=20
        )
        for line in result.stdout.strip().splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2:
                serial = parts[0]
                state = parts[1]
                entry = {
                    "serial": serial,
                    "ip": serial.split(":")[0] if ":" in serial else serial,
                    "state": "online" if state == "device" else state
                }
                if ":" in serial:  # network device
                    devices.append(entry)
    except Exception as e:
        logger.error(f"ADB devices listing failed: {e}")
        return {"devices": [], "error": str(e)}
    return {"devices": devices}


@admin_api.get("/adb/fb-login", response_model=FbLoginResponse, tags=["ADB"])
async def check_fb_login():
    """Check Facebook login state on all configured devices (launches FB app on each)"""
    adb_path = (bot.adb_path if bot else None) or settings.adb_path
    cfg = load_config()
    serials = cfg.get("devices", [])

    def check_one(serial: str) -> dict:
        try:
            # Wake screen and unlock first
            subprocess.run(
                [adb_path, "-s", serial, "shell", "input", "keyevent", "224"],
                capture_output=True, timeout=20
            )
            subprocess.run(
                [adb_path, "-s", serial, "shell", "wm", "dismiss-keyguard"],
                capture_output=True, timeout=20
            )
            subprocess.run(
                [adb_path, "-s", serial, "shell", "monkey",
                 "-p", "com.facebook.katana",
                 "-c", "android.intent.category.LAUNCHER", "1"],
                capture_output=True, timeout=30
            )
            time.sleep(9)

            def dump_texts() -> list:
                subprocess.run(
                    [adb_path, "-s", serial, "shell", "uiautomator", "dump",
                     "/data/local/tmp/fbchk.xml"],
                    capture_output=True, timeout=30
                )
                out = subprocess.run(
                    [adb_path, "-s", serial, "shell", "cat", "/data/local/tmp/fbchk.xml"],
                    capture_output=True, text=True, timeout=20
                ).stdout
                return re.findall(r'text="([^"]*)"', out)

            texts = dump_texts()
            joined = " ".join(texts).lower()

            # Dismiss 'Add mobile number' interstitial if present
            if "add a mobile number" in joined:
                raw = subprocess.run(
                    [adb_path, "-s", serial, "shell", "cat", "/data/local/tmp/fbchk.xml"],
                    capture_output=True, text=True, timeout=20
                ).stdout
                for btn in ["Skip", "Not now", "Later"]:
                    m = re.search(
                        r'text="' + btn + r'"[^>]*bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', raw)
                    if m:
                        x = (int(m.group(1)) + int(m.group(3))) // 2
                        y = (int(m.group(2)) + int(m.group(4))) // 2
                        subprocess.run(
                            [adb_path, "-s", serial, "shell", "input", "tap", str(x), str(y)],
                            capture_output=True, timeout=20
                        )
                        time.sleep(4)
                        texts = dump_texts()
                        joined = " ".join(texts).lower()
                        break

            # Text-based login state detection (activity names unreliable)
            logged_in = any(h in joined for h in ["what's on your mind", "create story"])
            logged_out = any(h in joined for h in [
                "email or phone", "mobile number or email", "forgot password",
                "create new account", "choose a saved password", "sign-in options", "log in"
            ])

            out = subprocess.run(
                [adb_path, "-s", serial, "shell", "dumpsys", "window"],
                capture_output=True, text=True, timeout=20
            ).stdout
            match = re.search(r"mCurrentFocus=.*?\s([\w.]+)/([\w.]+)", out)
            act = f"{match.group(1)}/{match.group(2)}" if match else ""
            low = act.lower()

            if "loggedout" in low or "signincredential" in low:
                state = "logged_out"
            elif logged_in:
                state = "ok"
            elif logged_out:
                state = "logged_out"
            else:
                state = "unknown"
            return {"serial": serial, "state": state, "activity": act}
        except Exception as e:
            return {"serial": serial, "state": "error", "activity": str(e)}

    if not serials:
        return {"devices": []}

    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(check_one, serials))
    return {"devices": results}


@admin_api.post("/adb/connect", response_model=AdbConnectResponse, tags=["ADB"])
def connect_devices():
    """`adb connect` every configured phone, e.g. after adding a new IP range or restarting the PC"""
    if not bot:
        raise HTTPException(status_code=503, detail="Bot not initialized")
    serials = [s for s in configured_devices() if ":" in s]
    with ThreadPoolExecutor(max_workers=12) as executor:
        connected = list(executor.map(bot.connect_device, serials))
    return {"devices": [{"serial": s, "connected": ok} for s, ok in zip(serials, connected)]}


@admin_api.get("/adb/keyboard", response_model=KeyboardStatusResponse, tags=["ADB"])
def keyboard_status():
    """Which configured devices have ADBKeyBoard (needed to type Bangla / emoji)"""
    if not bot:
        raise HTTPException(status_code=503, detail="Bot not initialized")
    serials = load_config().get("devices", [])
    with ThreadPoolExecutor(max_workers=8) as executor:
        installed = list(executor.map(bot.keyboard_installed, serials))
    return {"devices": [{"serial": s, "installed": i} for s, i in zip(serials, installed)]}


@admin_api.post("/adb/keyboard/install", response_model=KeyboardStatusResponse, tags=["ADB"])
def install_keyboard(payload: KeyboardInstallRequest):
    """Install ADBKeyBoard (tools/ADBKeyboard.apk) on the given devices"""
    if not bot:
        raise HTTPException(status_code=503, detail="Bot not initialized")

    def install_one(serial: str) -> dict:
        ok, err = bot.install_keyboard(serial)
        return {"serial": serial, "installed": ok, "error": err or None}

    with ThreadPoolExecutor(max_workers=6) as executor:
        results = list(executor.map(install_one, payload.devices))
    return {"devices": results}


# ==================== Device Management ====================

@admin_api.post("/devices", response_model=DeviceResponse, status_code=status.HTTP_201_CREATED, tags=["Devices"])
async def register_device(device: DeviceCreate, db: Session = Depends(get_db)):
    """Register a new device in the system"""
    existing = db.query(Device).filter(Device.device_ip == device.device_ip).first()
    if existing:
        raise HTTPException(status_code=400, detail="Device already registered")

    new_device = Device(**device.model_dump())
    db.add(new_device)
    db.commit()
    db.refresh(new_device)
    return new_device


@admin_api.get("/devices", response_model=List[DeviceResponse], tags=["Devices"])
async def list_devices(db: Session = Depends(get_db)):
    """List all registered devices"""
    return db.query(Device).all()


@admin_api.get("/devices/active", response_model=List[DeviceResponse], tags=["Devices"])
async def list_active_devices(db: Session = Depends(get_db)):
    """List only active devices"""
    return db.query(Device).filter(Device.status == 'active').all()


@admin_api.put("/devices/{device_id}", response_model=DeviceResponse, tags=["Devices"])
async def update_device(device_id: int, device_update: DeviceBase, db: Session = Depends(get_db)):
    """Update device information"""
    device = db.query(Device).filter(Device.id == device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")

    for key, value in device_update.model_dump().items():
        setattr(device, key, value)

    db.commit()
    db.refresh(device)
    return device


@admin_api.delete("/devices/{device_id}", response_model=DeleteDeviceResponse, tags=["Devices"])
async def delete_device(device_id: int, db: Session = Depends(get_db)):
    """Remove a device from the system"""
    device = db.query(Device).filter(Device.id == device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")

    # Check if device has pending comments
    pending_comments = db.query(Comment).filter(
        Comment.device_id == device_id,
        Comment.status.in_(['pending', 'processing'])
    ).first()

    if pending_comments:
        raise HTTPException(status_code=400, detail="Device has pending comments")

    db.delete(device)
    db.commit()
    return {"message": "Device deleted successfully"}


@admin_api.get("/devices/{device_id}/status", response_model=DeviceStatusResponse, tags=["Devices"])
async def check_device_status(device_id: int, db: Session = Depends(get_db)):
    """Check if a device is ready and connected"""
    device = db.query(Device).filter(Device.id == device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")

    if not bot:
        raise HTTPException(status_code=503, detail="Bot not initialized")

    is_ready = bot.check_device_ready(device.device_ip)

    if is_ready:
        device.status = 'active'
        device.last_active = datetime.now()
        db.commit()
        db.refresh(device)

    return {
        "device_id": device.id,
        "device_ip": device.device_ip,
        "is_ready": is_ready,
        "status": device.status,
        "last_active": device.last_active
    }


# ==================== Comment Management ====================

@admin_api.post("/comments", response_model=CommentResponse, status_code=status.HTTP_201_CREATED, tags=["Comments"])
async def create_comment(comment: CommentCreate, db: Session = Depends(get_db)):
    """Create a single comment to be posted"""
    # Verify device exists
    device = db.query(Device).filter(Device.id == comment.device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")

    if device.status != 'active':
        raise HTTPException(status_code=400, detail="Device is not active")

    new_comment = Comment(**comment.model_dump())
    db.add(new_comment)
    db.commit()
    db.refresh(new_comment)
    return new_comment


@admin_api.post("/comments/batch", response_model=BatchStartResponse, tags=["Comments"])
async def post_batch_comments(
        request: BatchCommentRequest,
        background_tasks: BackgroundTasks,
        db: Session = Depends(get_db)
):
    """Post multiple comments in batch mode with background processing"""
    if not bot:
        raise HTTPException(status_code=503, detail="Bot not initialized")

    if bot.is_running:
        raise HTTPException(status_code=409, detail="Automation is already running")

    # Verify devices exist
    for device_ip in request.comments.keys():
        device = db.query(Device).filter(Device.device_ip == device_ip).first()
        if not device:
            # Auto-register device if it exists
            device = bot.register_device(device_ip)

    # Run in background
    background_tasks.add_task(
        bot.run_batch_comments,
        request.comments,
        request.post_url,
        request.comment_delay_min,
        request.comment_delay_max
    )

    return {
        "message": "Batch comment processing started",
        "total_comments": len(request.comments),
        "status": "running"
    }


@admin_api.get("/comments", response_model=List[CommentResponse], tags=["Comments"])
async def get_comments(
        status: Optional[str] = None,
        device_id: Optional[int] = None,
        limit: int = 100,
        db: Session = Depends(get_db)
):
    """Get comments with optional filters"""
    query = db.query(Comment)

    if status:
        query = query.filter(Comment.status == status)
    if device_id:
        query = query.filter(Comment.device_id == device_id)

    return query.order_by(Comment.created_at.desc()).limit(limit).all()


@admin_api.get("/comments/{comment_id}", response_model=CommentResponse, tags=["Comments"])
async def get_comment(comment_id: int, db: Session = Depends(get_db)):
    """Get a specific comment by ID"""
    comment = db.query(Comment).filter(Comment.id == comment_id).first()
    if not comment:
        raise HTTPException(status_code=404, detail="Comment not found")
    return comment


@admin_api.put("/comments/{comment_id}/retry", response_model=RetryResponse, tags=["Comments"])
async def retry_comment(comment_id: int, db: Session = Depends(get_db)):
    """Retry a failed comment"""
    comment = db.query(Comment).filter(Comment.id == comment_id).first()
    if not comment:
        raise HTTPException(status_code=404, detail="Comment not found")

    if comment.status not in ['failed']:
        raise HTTPException(status_code=400, detail="Only failed comments can be retried")

    # Reset status for retry
    comment.status = 'pending'
    comment.error_message = None
    db.commit()

    return {"message": "Comment queued for retry", "comment_id": comment_id}


# ==================== Like / Comment / Share ====================

@admin_api.post("/actions/batch", response_model=ActionBatchStartResponse, tags=["Actions"])
async def post_batch_actions(request: ActionBatchRequest, db: Session = Depends(get_db)):
    """
    Like, comment and/or share a post from multiple devices.

    Per device the actions run in order like → comment → share, waiting
    `action_delays[action]` seconds before each. Devices run one after another,
    separated by a random `device_delay_min..max` gap, or spread evenly over
    `spread_minutes`. Set `start_at` (local time) to schedule the run.
    """
    if not bot:
        raise HTTPException(status_code=503, detail="Bot not initialized")
    if bot.is_running:
        raise HTTPException(status_code=409, detail="Automation is already running or scheduled")

    actions = [a.value for a in dict.fromkeys(request.actions)]
    if "comment" in actions:
        missing = [d.device_ip for d in request.devices if not (d.comment_text or "").strip()]
        if missing:
            raise HTTPException(status_code=400, detail=f"Comment text missing for: {', '.join(missing)}")

    ips = list(dict.fromkeys(d.device_ip.strip() for d in request.devices))
    release_stale_locks(db, kinds=["manual"])  # an earlier run whose web process died
    rows = ensure_devices(db, ips)
    now = datetime.now()
    run = AutomationRun(kind="manual", status='scheduled' if request.start_at else 'running',
                        start_time=now, heartbeat_at=now)
    db.add(run)
    db.flush()
    busy = acquire_devices(db, run.id, ips)
    if busy:
        detail = f"These devices are busy: {describe_busy(db, busy)}"
        db.rollback()
        raise HTTPException(status_code=409, detail=detail)

    devices = []
    for item in request.devices:
        device = rows[item.device_ip.strip()]
        if any(d["device_id"] == device.id for d in devices):
            continue
        devices.append({"device_ip": device.device_ip, "device_id": device.id})
        for action in actions:
            text = None
            if action == "comment":
                text = item.comment_text.strip()
            elif action == "share":
                text = (request.share_text or "").strip() or None
            db.add(PostAction(run_id=run.id, device_id=device.id, action_type=action,
                              text=text, post_url=request.post_url, status='pending'))
    run.total_comments = len(devices) * len(actions)
    db.commit()

    bot.is_running = True
    bot.stop_requested = False
    bot.current_run_id = run.id
    bot.scheduled_start = request.start_at if request.start_at and request.start_at > datetime.now() else None

    threading.Thread(
        target=run_manual_with_lock,
        args=(run.id,),
        kwargs=dict(
            run_id=run.id,
            post_url=request.post_url,
            actions=actions,
            devices=devices,
            share_text=request.share_text,
            action_delays={k.value: v for k, v in request.action_delays.items()},
            device_delay_min=request.device_delay_min,
            device_delay_max=request.device_delay_max,
            spread_minutes=request.spread_minutes,
            start_at=request.start_at,
        ),
        daemon=True,
    ).start()

    return {
        "message": "Scheduled" if bot.scheduled_start else "Started",
        "run_id": run.id,
        "total_devices": len(devices),
        "total_actions": run.total_comments,
        "status": "scheduled" if bot.scheduled_start else "running",
        "start_at": bot.scheduled_start,
    }


def run_manual_with_lock(run_id: int, **kwargs) -> None:
    """Run an Automation-page batch while keeping its heartbeat, then free its devices"""
    heartbeat = Heartbeat(run_id).start()
    try:
        bot.run_post_actions(run_id=run_id, **kwargs)
    finally:
        heartbeat.stop()
        db = get_session()
        try:
            release_devices(db, run_id)
            db.commit()
        finally:
            db.close()


@admin_api.get("/device-locks", tags=["ADB"])
def device_locks(db: Session = Depends(get_db)):
    """Devices currently in use by a campaign or an Automation-page run"""
    release_stale_locks(db, kinds=["manual"])
    db.commit()
    return busy_devices(db)


@admin_api.get("/worker", tags=["Automation"])
def worker_state(db: Session = Depends(get_db)):
    """Is the background worker (python worker.py) running?"""
    return worker_info(db)


@admin_api.get("/actions", response_model=List[PostActionResponse], tags=["Actions"])
async def get_actions(
        run_id: Optional[int] = None,
        status: Optional[str] = None,
        limit: int = 500,
        db: Session = Depends(get_db)
):
    """List like/comment/share actions (latest run if run_id is omitted)"""
    if run_id is None:
        # The Automation page shows its own (manual) runs, not campaign runs
        latest = (db.query(PostAction.run_id).join(AutomationRun, PostAction.run_id == AutomationRun.id)
                  .filter(AutomationRun.kind == "manual").order_by(PostAction.id.desc()).first())
        if not latest:
            return []
        run_id = latest[0]
    query = db.query(PostAction).filter(PostAction.run_id == run_id)
    if status:
        query = query.filter(PostAction.status == status)
    rows = query.order_by(PostAction.id).limit(limit).all()
    return [
        {**{c.name: getattr(r, c.name) for c in PostAction.__table__.columns},
         "device_ip": r.device.device_ip if r.device else None}
        for r in rows
    ]


# ==================== Automation Control ====================

@admin_api.get("/automation/status", response_model=AutomationStatus, tags=["Automation"])
async def get_automation_status(db: Session = Depends(get_db)):
    """Get current automation status"""
    if not bot:
        raise HTTPException(status_code=503, detail="Bot not initialized")

    status = bot.get_automation_status()

    # Get latest run stats
    latest_run = (db.query(AutomationRun).filter(AutomationRun.kind == "manual")
                  .order_by(AutomationRun.start_time.desc()).first())

    return AutomationStatus(
        is_running=status['is_running'],
        current_run_id=status['current_run_id'],
        total_comments=latest_run.total_comments if latest_run else 0,
        successful_comments=latest_run.successful_comments if latest_run else 0,
        failed_comments=latest_run.failed_comments if latest_run else 0,
        start_time=latest_run.start_time if latest_run else None,
        devices_active=status['devices_active'],
        state=("stopping" if bot.stop_requested and bot.is_running
               else "scheduled" if bot.scheduled_start
               else "running" if bot.is_running else "idle"),
        scheduled_start=bot.scheduled_start
    )


@admin_api.get("/automation/runs", response_model=List[AutomationRunResponse], tags=["Automation"])
async def get_automation_runs(limit: int = 50, db: Session = Depends(get_db)):
    """Get historical automation runs"""
    runs = db.query(AutomationRun).order_by(
        AutomationRun.start_time.desc()
    ).limit(limit).all()

    return [
        {
            "id": run.id,
            "start_time": run.start_time,
            "end_time": run.end_time,
            "total_comments": run.total_comments,
            "successful_comments": run.successful_comments,
            "failed_comments": run.failed_comments,
            "status": run.status
        }
        for run in runs
    ]


@admin_api.post("/automation/stop", response_model=StopAutomationResponse, tags=["Automation"])
async def stop_automation():
    """Stop the running automation process"""
    if not bot:
        raise HTTPException(status_code=503, detail="Bot not initialized")

    if not bot.is_running:
        raise HTTPException(status_code=409, detail="No automation is currently running")

    bot.stop_requested = True
    return {"message": "Automation stop signal sent"}


# ==================== Health Check ====================

@app.get("/health", response_model=HealthResponse, tags=["Health"])
async def health_check(db: Session = Depends(get_db)):
    """Health check endpoint"""
    try:
        # Test database connection
        db.execute(text("SELECT 1"))
        db_connected = True
    except:
        db_connected = False

    return {
        "status": "healthy",
        "database": "connected" if db_connected else "disconnected",
        "timestamp": datetime.now().isoformat()
    }


app.include_router(admin_api)
