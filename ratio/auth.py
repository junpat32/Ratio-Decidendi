"""Shared auth dependencies: session user extraction and role guards."""

from fastapi import HTTPException, Request


def current_user_id(request: Request) -> int | None:
    return request.session.get("user_id")


def require_user(request: Request) -> int:
    user_id = current_user_id(request)
    if user_id is None:
        raise HTTPException(status_code=303, headers={"Location": "/login"})
    return user_id


def require_write_user(request: Request) -> int:
    """Students (and admins) only: role=demo is read-only."""
    user_id = require_user(request)
    if request.session.get("role") == "demo":
        raise HTTPException(
            status_code=403,
            detail="Demo mode is view-only. Students get their own private case bank.",
        )
    return user_id


def is_demo(request: Request) -> bool:
    return request.session.get("role") == "demo"
