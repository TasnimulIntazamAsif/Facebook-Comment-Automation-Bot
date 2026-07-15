# main.py
from fastapi import FastAPI, Depends, HTTPException, BackgroundTasks, status
from fastapi.middleware.cors import CORSMiddleware
from typing import List, Dict
from sqlalchemy.orm import Session
import logging
import uvicorn
from contextlib import asynccontextmanager

from database import engine, get_db, init_db
from models import Base, Device, Comment, AutomationRun
from schemas import *
from facebook_automation_enhanced import EnhancedFacebookCommentBot

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Create tables
Base.metadata.create_all(bind=engine)

# Initialize bot instance
bot = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Lifespan manager for startup/shutdown events"""
    global bot
    # Startup: Initialize bot
    logger.info("Starting up...")
    bot = EnhancedFacebookCommentBot()
    yield
    # Shutdown: Cleanup
    logger.info("Shutting down...")
    if bot and bot.is_running:
        bot.is_running = False


# Create FastAPI app
app = FastAPI(
    title="Facebook Comment Automation API",
    description="Automated Facebook comment posting with device management",
    version="2.0.0",
    lifespan=lifespan
)

# Add CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ==================== API Endpoints ====================

@app.get("/", tags=["Root"])
async def root():
    return {
        "message": "Facebook Comment Automation API",
        "version": "2.0.0",
        "docs": "/docs",
        "redoc": "/redoc"
    }


# ==================== Device Management ====================

@app.post("/devices", response_model=DeviceResponse, status_code=status.HTTP_201_CREATED)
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


@app.get("/devices", response_model=List[DeviceResponse])
async def list_devices(db: Session = Depends(get_db)):
    """List all registered devices"""
    return db.query(Device).all()


@app.get("/devices/active", response_model=List[DeviceResponse])
async def list_active_devices(db: Session = Depends(get_db)):
    """List only active devices"""
    return db.query(Device).filter(Device.status == 'active').all()


@app.put("/devices/{device_id}", response_model=DeviceResponse)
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


@app.delete("/devices/{device_id}")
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


@app.get("/devices/{device_id}/status")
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

@app.post("/comments", response_model=CommentResponse, status_code=status.HTTP_201_CREATED)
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


@app.post("/comments/batch", response_model=BatchCommentResponse)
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
        request.post_url
    )

    return {
        "message": "Batch comment processing started",
        "total_comments": len(request.comments),
        "status": "running"
    }


@app.get("/comments", response_model=List[CommentResponse])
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


@app.get("/comments/{comment_id}", response_model=CommentResponse)
async def get_comment(comment_id: int, db: Session = Depends(get_db)):
    """Get a specific comment by ID"""
    comment = db.query(Comment).filter(Comment.id == comment_id).first()
    if not comment:
        raise HTTPException(status_code=404, detail="Comment not found")
    return comment


@app.put("/comments/{comment_id}/retry")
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


# ==================== Automation Control ====================

@app.get("/automation/status", response_model=AutomationStatus)
async def get_automation_status(db: Session = Depends(get_db)):
    """Get current automation status"""
    if not bot:
        raise HTTPException(status_code=503, detail="Bot not initialized")

    status = bot.get_automation_status()

    # Get latest run stats
    latest_run = db.query(AutomationRun).order_by(AutomationRun.start_time.desc()).first()

    return AutomationStatus(
        is_running=status['is_running'],
        current_run_id=status['current_run_id'],
        total_comments=latest_run.total_comments if latest_run else 0,
        successful_comments=latest_run.successful_comments if latest_run else 0,
        failed_comments=latest_run.failed_comments if latest_run else 0,
        start_time=latest_run.start_time if latest_run else None,
        devices_active=status['devices_active']
    )


@app.get("/automation/runs", response_model=List[Dict])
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


@app.post("/automation/stop")
async def stop_automation():
    """Stop the running automation process"""
    if not bot:
        raise HTTPException(status_code=503, detail="Bot not initialized")

    if not bot.is_running:
        raise HTTPException(status_code=409, detail="No automation is currently running")

    bot.is_running = False
    return {"message": "Automation stop signal sent"}


# ==================== Health Check ====================

@app.get("/health")
async def health_check(db: Session = Depends(get_db)):
    """Health check endpoint"""
    try:
        # Test database connection
        db.execute("SELECT 1")
        db_connected = True
    except:
        db_connected = False

    return {
        "status": "healthy",
        "database": "connected" if db_connected else "disconnected",
        "timestamp": datetime.now().isoformat()
    }


# Run the application
if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=8000,
        reload=True,
        log_level="info"
    )