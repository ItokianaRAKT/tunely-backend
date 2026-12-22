from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import get_clerk_token_payload
from app.database import get_db
from app.models.user import User

bearer_scheme = HTTPBearer(auto_error=False)


def resolve_user_from_token(token: str, db: Session) -> User | None:
    """Resolve the user behind a Clerk JWT token.

    Verifies the token against Clerk JWKS, then finds or creates the user.
    """
    try:
        payload = get_clerk_token_payload(token)
    except Exception:
        return None

    clerk_user_id = str(payload.get("sub") or "")
    if not clerk_user_id:
        return None

    user = db.scalar(select(User).where(User.clerk_user_id == clerk_user_id))
    if user is not None:
        return user
    # Clerk ids are time-ordered ("user_3No…"): only their tail is random enough to be unique.
    username = str(
        payload.get("username") or payload.get("preferred_username") or f"user_{clerk_user_id[-8:]}"
    )[:100]
    email = payload.get("email") or payload.get("primary_email")
    db.add(User(clerk_user_id=clerk_user_id, username=username, email=email))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        # A parallel request created this account, or its username/email is taken.
        user = db.scalar(select(User).where(User.clerk_user_id == clerk_user_id))
        if user is not None:
            return user
        db.add(User(clerk_user_id=clerk_user_id, username=clerk_user_id[:100]))
        db.commit()
    return db.scalar(select(User).where(User.clerk_user_id == clerk_user_id))


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid Clerk token",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if credentials is None or not credentials.credentials:
        raise credentials_exception

    user = resolve_user_from_token(credentials.credentials, db)
    if user is None:
        raise credentials_exception
    return user
