"""
Authentication utilities
"""

from datetime import datetime, timedelta, timezone
from typing import Optional
import os

from dotenv import load_dotenv
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from passlib.context import CryptContext
from sqlalchemy.orm import Session

from database import get_db
from models import User

load_dotenv()

ALLOWED_JWT_ALGORITHMS = frozenset({"HS256", "HS384", "HS512"})
INSECURE_DEV_SECRETS = frozenset({
    "",
    "dev-secret-key-change-in-production-min-32-chars",
    "changeme",
    "secret",
})


def resolve_jwt_config(env: Optional[dict] = None) -> tuple[str, str, int]:
    source = os.environ if env is None else env
    app_env = (source.get("APP_ENV") or source.get("ENV") or "development").strip().lower()
    secret = source.get("JWT_SECRET", "").strip()
    algorithm = source.get("JWT_ALGORITHM", "HS256").strip().upper()
    if algorithm not in ALLOWED_JWT_ALGORITHMS:
        raise ValueError(f"Unsupported JWT_ALGORITHM: {algorithm}")

    try:
        expiration_hours = int(source.get("JWT_EXPIRATION_HOURS", "24"))
    except ValueError as exc:
        raise ValueError("JWT_EXPIRATION_HOURS must be an integer") from exc
    if expiration_hours <= 0 or expiration_hours > 168:
        raise ValueError("JWT_EXPIRATION_HOURS must be between 1 and 168")

    is_prod = app_env in ("prod", "production")
    if is_prod and (secret in INSECURE_DEV_SECRETS or len(secret) < 32):
        raise RuntimeError(
            "JWT_SECRET must be set to a random secret of at least 32 characters in production"
        )
    if not secret:
        raise RuntimeError("JWT_SECRET environment variable is required")

    return secret, algorithm, expiration_hours


pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
security = HTTPBearer()

JWT_SECRET = os.getenv("JWT_SECRET", "").strip()
JWT_ALGORITHM = os.getenv("JWT_ALGORITHM", "HS256").strip().upper()
if JWT_ALGORITHM not in ALLOWED_JWT_ALGORITHMS:
    raise ValueError(f"Unsupported JWT_ALGORITHM: {JWT_ALGORITHM}")
JWT_EXPIRATION_HOURS = int(os.getenv("JWT_EXPIRATION_HOURS", "24"))


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a password against its hash"""
    return pwd_context.verify(plain_password, hashed_password)


def get_password_hash(password: str) -> str:
    """Hash a password"""
    return pwd_context.hash(password)


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    """Create a JWT access token (fails closed when JWT_SECRET is unconfigured)."""
    secret, algorithm, default_hours = resolve_jwt_config()
    to_encode = data.copy()
    now = datetime.now(timezone.utc)
    expire = now + (expires_delta if expires_delta else timedelta(hours=default_hours))
    to_encode.update({"iat": now, "exp": expire})
    return jwt.encode(to_encode, secret, algorithm=algorithm)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
) -> User:
    """Get the current authenticated user from JWT token"""
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )

    try:
        secret, algorithm, _ = resolve_jwt_config()
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service is misconfigured",
        ) from exc

    try:
        token = credentials.credentials
        payload = jwt.decode(token, secret, algorithms=[algorithm])
        user_id: str = payload.get("sub")
        if user_id is None:
            raise credentials_exception
    except JWTError:
        raise credentials_exception

    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise credentials_exception

    return user
