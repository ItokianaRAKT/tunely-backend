import secrets

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import create_access_token, get_current_user, hash_password, verify_password
from app.models.user import User
from app.schemas.user import UserCreate, UserLogin, User as UserSchema, Token

router = APIRouter(prefix="/auth", tags=["auth"])


def _ensure_unique_email_and_username(db: Session, email: str, username: str) -> None:
    existing = db.scalar(
        select(User).where((User.email == email) | (User.username == username))
    )
    if existing:
        if existing.email == email:
            raise HTTPException(status_code=409, detail="Email already registered")
        raise HTTPException(status_code=409, detail="Username already taken")


@router.post("/register", response_model=UserSchema, status_code=201)
def register(data: UserCreate, db: Session = Depends(get_db)):
    _ensure_unique_email_and_username(db, str(data.email), data.username)

    user = User(
        clerk_user_id=secrets.token_urlsafe(16),
        email=str(data.email),
        username=data.username,
        hashed_password=hash_password(data.password),
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


@router.post("/login", response_model=Token)
def login(data: UserLogin, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == str(data.email)))
    if not user or not user.hashed_password:
        raise HTTPException(status_code=401, detail="Invalid email or password")
    if not verify_password(data.password, user.hashed_password):
        raise HTTPException(status_code=401, detail="Invalid email or password")

    token = create_access_token(user.clerk_user_id)
    return Token(access_token=token)


@router.get("/me", response_model=UserSchema)
def me(current_user: User = Depends(get_current_user)):
    return current_user
