import bcrypt

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import get_clerk_token_payload
from app.database import get_db
from app.models.user import User

bearer_scheme = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(plain: str, hashed: str) -> bool:
    return bcrypt.checkpw(plain.encode(), hashed.encode())


def create_access_token(clerk_user_id: str) -> str:
    return clerk_user_id


def resolve_user_from_token(token: str, db: Session) -> User | None:
    """Resolve the user behind a bearer or WebSocket query token.

    Two token flavours are accepted:

    * a real Clerk session JWT — verified against the Clerk JWKS (RS256,
      issuer/audience/exp); unknown users are auto-provisioned;
    * the legacy opaque token issued by ``/auth/login`` (the raw
      ``clerk_user_id``, no dots) — honoured only for an existing user so
      the seeded dev/test accounts keep working.
    """
    try:
        payload = get_clerk_token_payload(token)
    except Exception:
        # Not a verifiable Clerk JWT. Opaque legacy tokens map directly to a
        # stored clerk_user_id; anything JWT-shaped but invalid is rejected.
        if "." in token:
            return None
        return db.scalar(select(User).where(User.clerk_user_id == token))

    clerk_user_id = str(payload.get("sub") or "")
    if not clerk_user_id:
        return None

    user = db.scalar(select(User).where(User.clerk_user_id == clerk_user_id))
    if user is None:
        user = User(
            clerk_user_id=clerk_user_id,
            username=str(payload.get("username") or f"clerk_{clerk_user_id}")[:100],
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

