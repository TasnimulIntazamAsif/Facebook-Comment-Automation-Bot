# app/routers/pages.py
"""
HTML pages. The server decides which page someone may open; the API is
still the real security boundary. An expired access cookie sends the
browser to /login, which silently refreshes the session and comes back.
"""
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, RedirectResponse

from app.auth.deps import get_optional_user
from app.config import BASE_DIR
from app.models import User, UserStatus

PAGES_DIR = BASE_DIR / "pages"

router = APIRouter(include_in_schema=False)


def page(name: str) -> FileResponse:
    return FileResponse(PAGES_DIR / name, headers={"Cache-Control": "no-store"})


def to_login(request: Request) -> RedirectResponse:
    nxt = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    return RedirectResponse(f"/login?next={quote(nxt)}", status_code=303)


def home_for(user: User) -> str:
    if user.status != UserStatus.ACTIVE:
        return "/pending"
    return "/admin/dashboard" if user.is_admin else "/app"


@router.get("/favicon.ico")
def favicon():
    return FileResponse(BASE_DIR / "static" / "favicon.svg", media_type="image/svg+xml",
                        headers={"Cache-Control": "public, max-age=86400"})


@router.get("/")
def root(user: Optional[User] = Depends(get_optional_user)):
    return RedirectResponse(home_for(user) if user else "/login", status_code=303)


# ---- Public ----

@router.get("/login")
def login_page(user: Optional[User] = Depends(get_optional_user)):
    return RedirectResponse(home_for(user), status_code=303) if user else page("login.html")


@router.get("/signup")
def signup_page(user: Optional[User] = Depends(get_optional_user)):
    return RedirectResponse(home_for(user), status_code=303) if user else page("signup.html")


@router.get("/forgot-password")
def forgot_page():
    return page("forgot-password.html")


@router.get("/reset-password")
def reset_page():
    return page("reset-password.html")


# ---- Logged in ----

@router.get("/pending")
def pending_page(request: Request, user: Optional[User] = Depends(get_optional_user)):
    if not user:
        return to_login(request)
    if user.status == UserStatus.ACTIVE:
        return RedirectResponse(home_for(user), status_code=303)
    return page("pending.html")


@router.get("/account")
def account_page(request: Request, user: Optional[User] = Depends(get_optional_user)):
    if not user:
        return to_login(request)
    if user.status != UserStatus.ACTIVE:
        return RedirectResponse("/pending", status_code=303)
    return page("account.html")


def user_page(request: Request, user: Optional[User], name: str):
    if not user:
        return to_login(request)
    if user.status != UserStatus.ACTIVE or user.is_admin:
        return RedirectResponse(home_for(user), status_code=303)
    return page(name)


@router.get("/app")
def user_home(request: Request, user: Optional[User] = Depends(get_optional_user)):
    return user_page(request, user, "user/campaigns.html")


@router.get("/app/campaigns/new")
def user_new_campaign(request: Request, user: Optional[User] = Depends(get_optional_user)):
    return user_page(request, user, "user/campaign-form.html")


@router.get("/app/campaigns/{campaign_id}")
def user_campaign(campaign_id: int, request: Request, user: Optional[User] = Depends(get_optional_user)):
    return user_page(request, user, "user/campaign.html")


@router.get("/app/campaigns/{campaign_id}/edit")
def user_edit_campaign(campaign_id: int, request: Request, user: Optional[User] = Depends(get_optional_user)):
    return user_page(request, user, "user/campaign-form.html")


# ---- Admin ----

def admin_page(request: Request, user: Optional[User], name: str):
    if not user:
        return to_login(request)
    if user.status != UserStatus.ACTIVE or not user.is_admin:
        return RedirectResponse(home_for(user), status_code=303)
    return page(name)


@router.get("/admin")
def admin_automation(request: Request, user: Optional[User] = Depends(get_optional_user)):
    return admin_page(request, user, "admin/automation.html")


@router.get("/admin/users")
def admin_users(request: Request, user: Optional[User] = Depends(get_optional_user)):
    return admin_page(request, user, "admin/users.html")


@router.get("/admin/campaigns")
def admin_campaigns(request: Request, user: Optional[User] = Depends(get_optional_user)):
    return admin_page(request, user, "admin/campaigns.html")


@router.get("/admin/campaigns/{campaign_id}")
def admin_campaign(campaign_id: int, request: Request, user: Optional[User] = Depends(get_optional_user)):
    return admin_page(request, user, "admin/campaign.html")


@router.get("/admin/dashboard")
def admin_dashboard(request: Request, user: Optional[User] = Depends(get_optional_user)):
    return admin_page(request, user, "admin/dashboard.html")


@router.get("/admin/audit")
def admin_audit(request: Request, user: Optional[User] = Depends(get_optional_user)):
    return admin_page(request, user, "admin/audit.html")


@router.get("/admin/settings")
def admin_settings(request: Request, user: Optional[User] = Depends(get_optional_user)):
    return admin_page(request, user, "admin/settings.html")
