from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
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
    if user is None:
        # Auto-provision user from Clerk token
        # Clerk may provide username in different fields
        username = (
            payload.get("username")
            or payload.get("preferred_username")
            or f"user_{clerk_user_id[:8]}"
        )
        email = payload.get("email") or payload.get("primary_email")
        user = User(
            clerk_user_id=clerk_user_id,
            username=str(username)[:100],
            email=email,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
    return user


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
