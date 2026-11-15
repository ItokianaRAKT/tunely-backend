import bcrypt

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import InvalidTokenError, PyJWTError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import get_clerk_user_id_from_token
from app.database import get_db
from app.models.user import User

bearer_scheme = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(plain: str, hashed: str) -> bool:
    return bcrypt.checkpw(plain.encode(), hashed.encode())


def create_access_token(clerk_user_id: str) -> str:
    return clerk_user_id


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

    try:
        clerk_user_id = get_clerk_user_id_from_token(credentials.credentials)
    except (RuntimeError, ValueError, InvalidTokenError, PyJWTError):
        raise credentials_exception

    user = db.scalar(select(User).where(User.clerk_user_id == clerk_user_id))
    if user is None:
        raise credentials_exception
    return user
