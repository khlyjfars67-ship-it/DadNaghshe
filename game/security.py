"""Server-side security: rate limits, response headers and the creator (admin) login.

No secret is ever stored in the source code or sent to the browser. Everything comes
from environment variables:
  CREATOR_USERNAME     the game account that is allowed to administer
  CREATOR_ADMIN_KEY    long random string (16+ characters)
  CREATOR_TOTP_SECRET  base32 secret for Google Authenticator (required)
"""
import base64
import hashlib
import hmac
import os
import secrets
import struct
import threading
import time

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

ADMIN_SECONDS = 15 * 60
MAX_BODY = 64 * 1024

_hits: dict[str, list[float]] = {}
_lock = threading.Lock()


def client_ip(request: Request) -> str:
    # Behind Render's proxy the last X-Forwarded-For entry is added by the proxy itself.
    if os.environ.get("TRUST_PROXY", "1") == "1":
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[-1].strip()
    return request.client.host if request.client else "?"


def limited(key: str, limit: int, window: int, record: bool = True):
    """Raise 429 when `key` already has `limit` hits inside `window` seconds."""
    now = time.time()
    with _lock:
        if len(_hits) > 20_000:
            for k in [k for k, v in _hits.items() if not v or now - v[-1] > 3600]:
                del _hits[k]
        recent = [t for t in _hits.get(key, []) if now - t < window]
        _hits[key] = recent
        if len(recent) >= limit:
            raise HTTPException(429, "تعداد درخواست زیاد است؛ کمی بعد دوباره امتحان کنید.")
        if record:
            recent.append(now)


def record(key: str):
    with _lock:
        _hits.setdefault(key, []).append(time.time())


HEADERS = {
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                               "img-src 'self' data:; object-src 'none'; base-uri 'none'; "
                               "form-action 'self'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Strict-Transport-Security": "max-age=31536000",
}


def install(app):
    @app.middleware("http")
    async def guard(request: Request, call_next):
        length = request.headers.get("content-length")
        if request.method in ("POST", "PUT", "PATCH"):
            if length is None or not length.isdigit():
                return JSONResponse({"detail": "طول درخواست مشخص نیست."}, status_code=411)
            if int(length) > MAX_BODY:
                return JSONResponse({"detail": "حجم درخواست بیش از حد است."}, status_code=413)
        response = await call_next(request)
        response.headers.update(HEADERS)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response


def totp(secret: str, step: int) -> str:
    clean = secret.replace(" ", "").upper()
    key = base64.b32decode(clean + "=" * (-len(clean) % 8))
    mac = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = mac[-1] & 15
    number = struct.unpack(">I", mac[offset:offset + 4])[0] & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


class Creator:
    def __init__(self, db, account_from_token):
        self.db, self.account = db, account_from_token
        self.username = os.environ.get("CREATOR_USERNAME", "").strip()
        self.key = os.environ.get("CREATOR_ADMIN_KEY", "")
        self.totp_secret = os.environ.get("CREATOR_TOTP_SECRET", "").strip()
        with db() as con:
            con.execute("""CREATE TABLE IF NOT EXISTS admin_sessions (
                token_hash TEXT PRIMARY KEY,
                account_id BIGINT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                expires_at DOUBLE PRECISION NOT NULL)""")
            con.execute("""CREATE TABLE IF NOT EXISTS admin_totp_used (step BIGINT PRIMARY KEY)""")

    def _owner(self, authorization):
        if not self.username or len(self.key) < 16 or len(self.totp_secret) < 16:
            raise HTTPException(503, "تنظیمات سازنده در سرور کامل نیست (نام کاربری، کلید و رمز Google Authenticator لازم است).")
        account = self.account(authorization)
        if account["username"].lower() != self.username.lower():
            raise HTTPException(403, "دسترسی سازنده تأیید نشد.")
        return account

    def unlock(self, request, authorization, key: str, code: str) -> str:
        account = self._owner(authorization)
        bucket = "admin:" + client_ip(request)
        limited(bucket, 5, 900, record=False)
        limited("admin:all", 30, 900, record=False)
        ok = hmac.compare_digest(key.encode(), self.key.encode())
        now = int(time.time() // 30)
        step = next((s for s in (now - 1, now, now + 1)
                     if hmac.compare_digest(totp(self.totp_secret, s).encode(), code.encode())), None)
        ok = ok and step is not None
        if ok:
            token = secrets.token_urlsafe(32)
            with self.db() as con:
                # A one-time code cannot be replayed.
                fresh = con.execute(
                    "INSERT INTO admin_totp_used(step) VALUES(%s) ON CONFLICT DO NOTHING RETURNING step",
                    (step,)).fetchone()
                if fresh:
                    con.execute("DELETE FROM admin_sessions WHERE expires_at<%s", (time.time(),))
                    con.execute("INSERT INTO admin_sessions(token_hash,account_id,expires_at) VALUES(%s,%s,%s)",
                                (hashlib.sha256(token.encode()).hexdigest(), account["id"],
                                 time.time() + ADMIN_SECONDS))
                    return token
        record(bucket)
        record("admin:all")
        raise HTTPException(403, "دسترسی سازنده تأیید نشد.")

    def require(self, authorization, admin_token):
        account = self._owner(authorization)
        if admin_token:
            with self.db() as con:
                row = con.execute(
                    "SELECT 1 FROM admin_sessions WHERE token_hash=%s AND account_id=%s AND expires_at>%s",
                    (hashlib.sha256(admin_token.encode()).hexdigest(), account["id"], time.time())).fetchone()
            if row:
                return account
        raise HTTPException(403, "ابتدا ابزار سازنده را باز کنید.")
