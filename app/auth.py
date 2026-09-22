import logging
import os

logger = logging.getLogger(__name__)

DEFAULT_SECRET_KEY = "changeme-in-production"

SECRET_KEY = os.getenv("JWT_SECRET_KEY") or DEFAULT_SECRET_KEY

if SECRET_KEY == DEFAULT_SECRET_KEY:
    logger.warning(
        "JWT_SECRET_KEY is not set; falling back to an insecure default secret key."
    )
    if os.getenv("APP_ENV") == "production":
        raise RuntimeError("JWT_SECRET_KEY must be set when APP_ENV=production")

ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24  # 24 hours