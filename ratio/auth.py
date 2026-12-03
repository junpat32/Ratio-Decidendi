"""Shared auth dependency: session user extraction."""

from fastapi import HTTPException, Request


def current_user_id(request: Request) -> int | None:
    return request.session.get("user_id")


def require_user(request: Request) -> int:
    user_id = current_user_id(request)
    if user_id is None:
        raise HTTPException(status_code=303, headers={"Location": "/login"})
    return user_id
