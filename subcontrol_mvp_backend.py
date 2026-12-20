"""
SubControl — Backend API (FastAPI + SQLite)
v2.2:
- Автоматическая загрузка .env (python-dotenv)
- Хэширование паролей (bcrypt) и JWT Bearer-авторизация
- Реальный вход через Google (проверка Google ID Token через google-auth)
- Регистрация с 6-значным кодом подтверждения через Gmail SMTP (SSL 465 / TLS 587)
- Редактирование активных подписок (PATCH /api/subscriptions/{sub_id})
- Строгий CORS из переменных окружения

Запуск локально:
    pip install -r requirements.txt
    uvicorn subcontrol_mvp_backend:app --reload --port 8000
"""

import calendar
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
import hashlib
import hmac
import os
import re
import secrets
import smtplib
import sqlite3
from typing import Any, Dict, Optional

import bcrypt
import jwt
from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

try:
    from google.auth.transport import requests as google_requests
    from google.oauth2 import id_token as google_id_token
except ImportError:
    google_id_token = None
    google_requests = None

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WWW_DIR = os.path.join(BASE_DIR, "www")
DB_PATH = os.environ.get("SUBCONTROL_DB_PATH", os.path.join(BASE_DIR, "subcontrol_mvp.db"))

# =====================================================================
# НАСТРОЙКИ БЕЗОПАСНОСТИ, GOOGLE OAUTH И GMAIL SMTP (из .env)
# =====================================================================

JWT_SECRET = os.environ.get("JWT_SECRET", "dev-only-change-me-in-production-subcontrol-2026")
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_HOURS = int(os.environ.get("JWT_EXPIRE_HOURS", "168"))

GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
ALLOW_DEV_GOOGLE_LINK = os.environ.get("ALLOW_DEV_GOOGLE_LINK", "false").lower() == "true"

SMTP_HOST = os.environ.get("SMTP_HOST", "smtp.gmail.com").strip()
SMTP_PORT = int(os.environ.get("SMTP_PORT", "465"))
SMTP_USER = os.environ.get("SMTP_USER", "").strip()
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "").replace(" ", "").strip()
SMTP_FROM_NAME = os.environ.get("SMTP_FROM_NAME", "SubControl").strip() or "SubControl"
ALLOW_DEV_CONSOLE_CODE = os.environ.get("ALLOW_DEV_CONSOLE_CODE", "true").lower() == "true"

CODE_EXPIRE_MINUTES = 10
CODE_RESEND_COOLDOWN_SEC = 60
CODE_MAX_ATTEMPTS = 5

_raw_origins = os.environ.get(
    "ALLOWED_ORIGINS",
    "http://localhost:8000,http://127.0.0.1:8000,https://l-ereek.github.io",
)
ALLOWED_ORIGINS = [origin.strip() for origin in _raw_origins.split(",") if origin.strip()]

security = HTTPBearer(auto_error=True)
optional_security = HTTPBearer(auto_error=False)

app = FastAPI(
    title="SubControl API",
    description="Бэкенд сервиса учёта подписок, контроля триалов и напоминаний о списаниях",
    version="2.2.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)


# =====================================================================
# УТИЛИТЫ ДАТ, ХЭШИРОВАНИЯ, JWT И GMAIL SMTP
# =====================================================================

def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def today_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def add_one_month_iso(iso_date: str) -> str:
    dt = datetime.strptime(iso_date, "%Y-%m-%d")
    year = dt.year + (dt.month // 12)
    month = (dt.month % 12) + 1
    max_day = calendar.monthrange(year, month)[1]
    return f"{year:04d}-{month:02d}-{min(dt.day, max_day):02d}"


def compute_initials(name: str) -> str:
    parts = [p for p in (name or "").strip().split() if p]
    if not parts:
        return "Г"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[1][0]).upper()


def is_valid_email(email: str) -> bool:
    return bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email or ""))


def hash_password(plain_password: str) -> str:
    raw = plain_password.encode("utf-8")
    if len(raw) > 72:
        raise HTTPException(status_code=400, detail="Пароль не должен превышать 72 байта")
    return bcrypt.hashpw(raw, bcrypt.gensalt()).decode("utf-8")


def verify_password(plain_password: str, stored_hash: str) -> bool:
    if not stored_hash or not stored_hash.startswith("$2"):
        return False
    try:
        return bcrypt.checkpw(plain_password.encode("utf-8"), stored_hash.encode("utf-8"))
    except ValueError:
        return False


def hash_verification_code(email: str, code: str) -> str:
    msg = f"{email.strip().lower()}:{code.strip()}".encode("utf-8")
    return hmac.new(JWT_SECRET.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def create_access_token(user_id: int, email: str) -> str:
    now = utc_now()
    payload = {
        "sub": str(user_id),
        "email": email,
        "iat": now,
        "exp": now + timedelta(hours=JWT_EXPIRE_HOURS),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def is_smtp_configured() -> bool:
    return bool(SMTP_HOST and SMTP_USER and SMTP_PASSWORD)


def send_verification_email(to_email: str, code: str, full_name: str = "") -> str:
    """
    Отправляет 6-значный код подтверждения через Gmail SMTP (SSL 465 или STARTTLS 587).
    Если SMTP_PASSWORD не задан и включён ALLOW_DEV_CONSOLE_CODE=true, печатает код в консоль сервера.
    """
    if not is_smtp_configured():
        if ALLOW_DEV_CONSOLE_CODE:
            print("\n" + "=" * 56)
            print(f"[SubControl DEV] Код подтверждения для {to_email}: {code}")
            print("=" * 56 + "\n")
            return "console"
        raise HTTPException(
            status_code=503,
            detail="Отправка писем не настроена на сервере (заполните SMTP_USER и SMTP_PASSWORD в .env)",
        )

    greeting = f"Привет, {full_name}!" if full_name.strip() else "Привет!"
    msg = EmailMessage()
    msg["Subject"] = f"Код подтверждения SubControl: {code}"
    msg["From"] = f"{SMTP_FROM_NAME} <{SMTP_USER}>"
    msg["To"] = to_email

    plain_body = (
        f"{greeting}\n\n"
        f"Ваш код подтверждения для регистрации в SubControl: {code}\n"
        f"Код действителен {CODE_EXPIRE_MINUTES} минут.\n\n"
        f"Если вы не запрашивали этот код, просто проигнорируйте письмо."
    )
    html_body = f"""
    <div style="font-family:Inter,Arial,sans-serif;background:#0A0D14;color:#F8FAFC;padding:28px;border-radius:16px;max-width:460px;margin:0 auto;">
      <div style="font-size:22px;font-weight:800;color:#00E676;margin-bottom:8px;">SubControl</div>
      <p style="font-size:15px;color:#E2E8F0;margin:0 0 16px;">{greeting}</p>
      <p style="font-size:14px;color:#94A3B8;margin:0 0 18px;">
        Введите этот 6-значный код в приложении, чтобы подтвердить почту и завершить регистрацию:
      </p>
      <div style="background:#121824;border:1px solid #00E676;border-radius:12px;padding:16px;text-align:center;font-size:32px;font-weight:800;letter-spacing:8px;color:#FFFFFF;margin-bottom:18px;">
        {code}
      </div>
      <p style="font-size:12px;color:#64748B;margin:0;">
        Код действует {CODE_EXPIRE_MINUTES} минут. Если это были не вы, просто удалите это письмо.
      </p>
    </div>
    """
    msg.set_content(plain_body)
    msg.add_alternative(html_body, subtype="html")

    try:
        if SMTP_PORT == 465:
            with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=15) as server:
                server.login(SMTP_USER, SMTP_PASSWORD)
                server.send_message(msg)
        else:
            with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as server:
                server.ehlo()
                server.starttls()
                server.ehlo()
                server.login(SMTP_USER, SMTP_PASSWORD)
                server.send_message(msg)
        return "email"
    except smtplib.SMTPAuthenticationError:
        raise HTTPException(
            status_code=502,
            detail="Gmail отклонил логин/пароль. Проверьте, что в SMTP_PASSWORD указан 16-значный Пароль приложения Google.",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Не удалось отправить письмо через Gmail SMTP: {exc}",
        )


def serialize_user(user: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": user["id"],
        "email": user["email"],
        "phone": user["phone"] or "",
        "full_name": user["full_name"],
        "initials": user["initials"],
        "avatar_color": user["avatar_color"] or "#0E6A5A",
        "avatar_photo": user["avatar_photo"] or "",
        "email_verified": bool(user["email_verified"]),
        "google_linked": bool(user["google_linked"]),
        "google_email": user["google_email"] or "",
        "is_premium": bool(user["is_premium"]),
    }


# =====================================================================
# 1. СХЕМЫ ДАННЫХ (Pydantic Models)
# =====================================================================

class SendCodeRequest(BaseModel):
    email: str
    full_name: str = ""


class LoginRequest(BaseModel):
    email: str
    password: str = Field(..., min_length=1, max_length=72)


class RegisterRequest(BaseModel):
    email: str
    password: str = Field(..., min_length=6, max_length=72)
    confirm_password: str = Field(..., min_length=6, max_length=72)
    code: str = Field(..., min_length=6, max_length=6)
    phone: str = ""
    full_name: str = "Пользователь"


class GoogleLinkRequest(BaseModel):
    id_token: Optional[str] = None
    google_email: Optional[str] = None
    full_name: str = ""
    state_snapshot: Optional[Dict[str, Any]] = None


class ProfileUpdateRequest(BaseModel):
    full_name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    avatar_color: Optional[str] = None
    avatar_photo: Optional[str] = None


class SubscriptionCreate(BaseModel):
    name: str
    category: str = "Развлечения"
    price: int = Field(..., gt=0)
    card_name: str = "Без карты"
    connected_date: Optional[str] = None
    next_payment_date: Optional[str] = None
    billing_day: Optional[int] = Field(None, ge=1, le=31)
    is_trial: bool = False
    trial_hours_left: Optional[int] = None
    inactive_days: int = 0
    is_own_service: bool = False
    cancel_deeplink: str = "https://subcontrol.ru"
    icon_code: str = "SC"
    color_hex: str = "#059669"


class SubscriptionUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1)
    category: Optional[str] = None
    price: Optional[int] = Field(None, gt=0)
    card_name: Optional[str] = None
    connected_date: Optional[str] = None
    next_payment_date: Optional[str] = None
    billing_day: Optional[int] = Field(None, ge=1, le=31)
    is_trial: Optional[bool] = None
    trial_hours_left: Optional[int] = None
    cancel_deeplink: Optional[str] = None


class CardCreate(BaseModel):
    bank: str
    last4: str = Field(..., min_length=4, max_length=4)
    note: str = ""


class SMSParseRequest(BaseModel):
    sms_text: str


class UserSettingsUpdate(BaseModel):
    push_enabled: Optional[bool] = None
    trial_timer_enabled: Optional[bool] = None
    limit_control_enabled: Optional[bool] = None
    zombie_detector_enabled: Optional[bool] = None
    notify_hours_before: Optional[int] = Field(None, ge=12, le=72)
    monthly_limit_rub: Optional[int] = Field(None, ge=500, le=50000)
    zombie_days_threshold: Optional[int] = Field(None, ge=7, le=60)


# =====================================================================
# 2. БАЗА ДАННЫХ И ЗАВИСИМОСТИ ПОЛЬЗОВАТЕЛЯ
# =====================================================================

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
    finally:
        conn.close()


def _resolve_user_from_token(token: str, db: sqlite3.Connection) -> Optional[sqlite3.Row]:
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub", 0))
    except (jwt.ExpiredSignatureError, jwt.InvalidTokenError, ValueError):
        return None
    cur = db.cursor()
    cur.execute("SELECT * FROM users WHERE id = ?", (user_id,))
    return cur.fetchone()


def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: sqlite3.Connection = Depends(get_db),
) -> sqlite3.Row:
    user = _resolve_user_from_token(credentials.credentials, db)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Недействительный или истёкший токен авторизации",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def get_optional_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(optional_security),
    db: sqlite3.Connection = Depends(get_db),
) -> Optional[sqlite3.Row]:
    if not credentials:
        return None
    return _resolve_user_from_token(credentials.credentials, db)


def _ensure_column(cur: sqlite3.Cursor, table: str, column: str, definition: str):
    cur.execute(f"PRAGMA table_info({table})")
    cols = {row[1] for row in cur.fetchall()}
    if column not in cols:
        cur.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def init_db():
    db_dir = os.path.dirname(DB_PATH)
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT UNIQUE NOT NULL,
            password TEXT NOT NULL,
            phone TEXT DEFAULT '',
            full_name TEXT NOT NULL,
            initials TEXT NOT NULL,
            avatar_color TEXT DEFAULT '#0E6A5A',
            avatar_photo TEXT DEFAULT '',
            email_verified INTEGER DEFAULT 0,
            google_linked INTEGER DEFAULT 0,
            google_email TEXT DEFAULT '',
            is_premium INTEGER DEFAULT 0,
            saved_month INTEGER DEFAULT 0,
            saved_year INTEGER DEFAULT 0,
            push_enabled INTEGER DEFAULT 1,
            trial_timer_enabled INTEGER DEFAULT 1,
            limit_control_enabled INTEGER DEFAULT 1,
            zombie_detector_enabled INTEGER DEFAULT 1,
            notify_hours_before INTEGER DEFAULT 48,
            monthly_limit_rub INTEGER DEFAULT 3000,
            zombie_days_threshold INTEGER DEFAULT 14
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS email_verifications (
            email TEXT PRIMARY KEY,
            code_hash TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            attempts INTEGER DEFAULT 0,
            last_sent_at TEXT NOT NULL
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS bank_cards (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            bank_name TEXT NOT NULL,
            card_mask TEXT NOT NULL,
            label TEXT NOT NULL,
            note TEXT DEFAULT '',
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            category TEXT NOT NULL,
            price INTEGER NOT NULL,
            card_name TEXT NOT NULL,
            connected_date TEXT NOT NULL,
            next_payment_date TEXT NOT NULL,
            billing_day INTEGER NOT NULL,
            is_trial INTEGER DEFAULT 0,
            trial_hours_left INTEGER,
            inactive_days INTEGER DEFAULT 0,
            is_own_service INTEGER DEFAULT 0,
            is_active INTEGER DEFAULT 1,
            cancel_deeplink TEXT NOT NULL,
            icon_code TEXT NOT NULL,
            color_hex TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS payment_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            price INTEGER NOT NULL,
            card_name TEXT NOT NULL,
            date TEXT NOT NULL,
            status TEXT DEFAULT 'paid',
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS templates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            category TEXT NOT NULL,
            price INTEGER NOT NULL,
            is_student_offer INTEGER DEFAULT 0,
            description TEXT NOT NULL,
            cancel_deeplink TEXT NOT NULL,
            icon_code TEXT NOT NULL,
            color_hex TEXT NOT NULL
        )
    """)

    _ensure_column(cur, "users", "avatar_color", "TEXT DEFAULT '#0E6A5A'")
    _ensure_column(cur, "users", "avatar_photo", "TEXT DEFAULT ''")
    _ensure_column(cur, "users", "email_verified", "INTEGER DEFAULT 0")
    _ensure_column(cur, "users", "google_linked", "INTEGER DEFAULT 0")
    _ensure_column(cur, "users", "google_email", "TEXT DEFAULT ''")
    _ensure_column(cur, "users", "limit_control_enabled", "INTEGER DEFAULT 1")
    _ensure_column(cur, "users", "monthly_limit_rub", "INTEGER DEFAULT 3000")
    _ensure_column(cur, "bank_cards", "note", "TEXT DEFAULT ''")
    _ensure_column(cur, "subscriptions", "connected_date", "TEXT DEFAULT ''")
    _ensure_column(cur, "subscriptions", "billing_day", "INTEGER DEFAULT 1")
    _ensure_column(cur, "subscriptions", "is_own_service", "INTEGER DEFAULT 0")

    cur.execute("SELECT COUNT(*) FROM templates")
    if cur.fetchone()[0] == 0:
        catalog_templates = [
            ("Яндекс Плюс", "Популярные", 449, 0, "Кинопоиск, Музыка, кэшбэк баллами", "https://plus.yandex.ru/my", "Я", "#EF4444"),
            ("Telegram Premium", "Популярные", 299, 0, "Расшифровка ГС, быстрая загрузка", "https://t.me/PremiumBot", "TG", "#38BDF8"),
            ("ВК Музыка", "Кино и музыка", 199, 0, "Музыка и подкасты без рекламы", "https://id.vk.com/account/#/services", "VK", "#2563EB"),
            ("СберПрайм", "Экосистемы", 399, 0, "Okko, Звук, кэшбэк и доставка", "https://www.sberbank.com/sberprime", "СБ", "#00E676"),
            ("Иви", "Кино и музыка", 399, 0, "Фильмы и сериалы", "https://www.ivi.ru/profile/subscriptions", "ivi", "#EA003D"),
            ("МТС Premium", "Связь и софт", 349, 0, "50 ГБ интернета, кинотеатр KION", "https://premium.mts.ru/", "МТС", "#E11D48"),
        ]
        cur.executemany("""
            INSERT INTO templates (
                name, category, price, is_student_offer, description,
                cancel_deeplink, icon_code, color_hex
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, catalog_templates)

    conn.commit()
    conn.close()


init_db()


# =====================================================================
# 3. КОНФИГ, ПОДТВЕРЖДЕНИЕ ПОЧТЫ (GMAIL), АВТОРИЗАЦИЯ И GOOGLE SIGN-IN
# =====================================================================

@app.get("/api/auth/config", tags=["Авторизация"])
def get_auth_config():
    """Публичные настройки авторизации для фронтенда (без секретов)."""
    return {
        "google_client_id": GOOGLE_CLIENT_ID,
        "google_oauth_enabled": bool(GOOGLE_CLIENT_ID),
        "allow_dev_google_link": ALLOW_DEV_GOOGLE_LINK,
        "email_verification_required": True,
        "smtp_configured": is_smtp_configured(),
        "code_resend_cooldown_sec": CODE_RESEND_COOLDOWN_SEC,
    }


@app.post("/api/auth/send-code", tags=["Авторизация"])
def send_registration_code(payload: SendCodeRequest, db: sqlite3.Connection = Depends(get_db)):
    email = payload.email.strip().lower()
    if not is_valid_email(email):
        raise HTTPException(status_code=400, detail="Введите корректный адрес электронной почты")

    cur = db.cursor()
    cur.execute("SELECT id FROM users WHERE email = ?", (email,))
    if cur.fetchone():
        raise HTTPException(status_code=400, detail="Пользователь с таким Email уже зарегистрирован")

    now = utc_now()
    cur.execute("SELECT last_sent_at FROM email_verifications WHERE email = ?", (email,))
    existing = cur.fetchone()
    if existing:
        try:
            last_sent = datetime.fromisoformat(existing["last_sent_at"])
            elapsed = (now - last_sent).total_seconds()
            if elapsed < CODE_RESEND_COOLDOWN_SEC:
                wait_sec = int(CODE_RESEND_COOLDOWN_SEC - elapsed) + 1
                raise HTTPException(
                    status_code=429,
                    detail=f"Повторно отправить код можно через {wait_sec} сек.",
                )
        except ValueError:
            pass

    code = f"{secrets.randbelow(1_000_000):06d}"
    code_hash = hash_verification_code(email, code)
    expires_at = (now + timedelta(minutes=CODE_EXPIRE_MINUTES)).isoformat()

    delivery = send_verification_email(email, code, payload.full_name)

    cur.execute("""
        INSERT INTO email_verifications (email, code_hash, expires_at, attempts, last_sent_at)
        VALUES (?, ?, ?, 0, ?)
        ON CONFLICT(email) DO UPDATE SET
            code_hash = excluded.code_hash,
            expires_at = excluded.expires_at,
            attempts = 0,
            last_sent_at = excluded.last_sent_at
    """, (email, code_hash, expires_at, now.isoformat()))
    db.commit()

    return {
        "status": "sent",
        "delivery": delivery,
        "expires_in_minutes": CODE_EXPIRE_MINUTES,
        "cooldown_sec": CODE_RESEND_COOLDOWN_SEC,
        "message": (
            f"Код отправлен на {email}"
            if delivery == "email"
            else "SMTP не настроен: 6-значный код выведен в консоль сервера"
        ),
    }


@app.post("/api/auth/register", tags=["Авторизация"])
def register(payload: RegisterRequest, db: sqlite3.Connection = Depends(get_db)):
    email = payload.email.strip().lower()
    if not is_valid_email(email):
        raise HTTPException(status_code=400, detail="Некорректный формат Email")
    if payload.password != payload.confirm_password:
        raise HTTPException(status_code=400, detail="Пароли не совпадают")

    clean_code = payload.code.strip()
    if not clean_code.isdigit() or len(clean_code) != 6:
        raise HTTPException(status_code=400, detail="Код подтверждения должен состоять из 6 цифр")

    cur = db.cursor()
    cur.execute("SELECT * FROM email_verifications WHERE email = ?", (email,))
    verif = cur.fetchone()
    if not verif:
        raise HTTPException(status_code=400, detail="Сначала запросите код подтверждения на почту")

    if verif["attempts"] >= CODE_MAX_ATTEMPTS:
        raise HTTPException(
            status_code=429,
            detail="Превышено число попыток ввода. Запросите новый код.",
        )

    now = utc_now()
    if now > datetime.fromisoformat(verif["expires_at"]):
        cur.execute("DELETE FROM email_verifications WHERE email = ?", (email,))
        db.commit()
        raise HTTPException(status_code=400, detail="Срок действия кода истёк. Запросите новый код.")

    expected_hash = hash_verification_code(email, clean_code)
    if not hmac.compare_digest(expected_hash, verif["code_hash"]):
        new_attempts = verif["attempts"] + 1
        cur.execute(
            "UPDATE email_verifications SET attempts = ? WHERE email = ?",
            (new_attempts, email),
        )
        db.commit()
        left = max(0, CODE_MAX_ATTEMPTS - new_attempts)
        raise HTTPException(
            status_code=400,
            detail=f"Неверный код подтверждения (осталось попыток: {left})",
        )

    clean_name = payload.full_name.strip() or "Пользователь"
    initials = compute_initials(clean_name)
    password_hash = hash_password(payload.password)

    try:
        cur.execute("""
            INSERT INTO users (email, password, phone, full_name, initials, email_verified)
            VALUES (?, ?, ?, ?, ?, 1)
        """, (email, password_hash, payload.phone.strip(), clean_name, initials))
        new_id = cur.lastrowid
        cur.execute("DELETE FROM email_verifications WHERE email = ?", (email,))
        db.commit()
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=400, detail="Пользователь с таким Email уже зарегистрирован")

    cur.execute("SELECT * FROM users WHERE id = ?", (new_id,))
    user = cur.fetchone()
    access_token = create_access_token(new_id, email)

    return {
        "status": "ok",
        "message": "Почта подтверждена! Аккаунт создан.",
        "access_token": access_token,
        "token_type": "bearer",
        "user": serialize_user(user),
    }


@app.post("/api/auth/login", tags=["Авторизация"])
def login(payload: LoginRequest, db: sqlite3.Connection = Depends(get_db)):
    email = payload.email.strip().lower()
    cur = db.cursor()
    cur.execute("SELECT * FROM users WHERE email = ?", (email,))
    user = cur.fetchone()

    if not user or not verify_password(payload.password, user["password"]):
        raise HTTPException(status_code=401, detail="Неверный email или пароль")

    access_token = create_access_token(user["id"], user["email"])
    return {
        "status": "ok",
        "message": f"Добро пожаловать в SubControl, {user['full_name']}!",
        "access_token": access_token,
        "token_type": "bearer",
        "user": serialize_user(user),
    }


@app.get("/api/auth/me", tags=["Авторизация"])
def get_me(current_user: sqlite3.Row = Depends(get_current_user)):
    return {"status": "ok", "user": serialize_user(current_user)}


@app.post("/api/auth/link-google", tags=["Авторизация"])
def link_google_account(
    payload: GoogleLinkRequest,
    current_user: Optional[sqlite3.Row] = Depends(get_optional_user),
    db: sqlite3.Connection = Depends(get_db),
):
    """
    Вход или привязка Google-аккаунта с криптографической проверкой Google ID Token.
    - Если пользователь уже авторизован по JWT, привязывает Google к его аккаунту.
    - Если аккаунт новый (или в облаке ещё пусто), переносит локальный state_snapshot гостя.
    - Если в облаке уже есть подписки/карты, НЕ перезатирает их пустым снимком нового браузера.
    """
    picture_url = ""

    if GOOGLE_CLIENT_ID:
        if not payload.id_token:
            raise HTTPException(status_code=400, detail="Требуется Google ID Token")
        if google_id_token is None or google_requests is None:
            raise HTTPException(status_code=500, detail="Пакет google-auth не установлен на сервере")
        try:
            idinfo = google_id_token.verify_oauth2_token(
                payload.id_token,
                google_requests.Request(),
                GOOGLE_CLIENT_ID,
            )
        except ValueError as exc:
            raise HTTPException(status_code=401, detail=f"Недействительный Google ID Token: {exc}")

        if not idinfo.get("email_verified"):
            raise HTTPException(status_code=401, detail="Email в Google не подтверждён")

        email = str(idinfo["email"]).strip().lower()
        display_name = payload.full_name.strip() or str(idinfo.get("name") or email.split("@")[0])
        picture_url = str(idinfo.get("picture") or "")
    else:
        if not ALLOW_DEV_GOOGLE_LINK:
            raise HTTPException(
                status_code=503,
                detail="Google OAuth не настроен на сервере: укажите GOOGLE_CLIENT_ID в файле .env",
            )
        email = (payload.google_email or "").strip().lower()
        if not is_valid_email(email):
            raise HTTPException(status_code=400, detail="Некорректный Google Email")
        display_name = payload.full_name.strip() or email.split("@")[0]

    initials = compute_initials(display_name)
    cur = db.cursor()
    is_new_user = False

    if current_user is not None:
        # Привязываем Google к текущему авторизованному пользователю
        cur.execute(
            "SELECT id FROM users WHERE google_email = ? AND id != ?",
            (email, current_user["id"]),
        )
        if cur.fetchone():
            raise HTTPException(status_code=400, detail="Этот Google-аккаунт уже привязан к другому профилю")
        user_id = current_user["id"]
        new_photo = current_user["avatar_photo"] or picture_url
        cur.execute("""
            UPDATE users
            SET google_linked = 1, google_email = ?, email_verified = 1, avatar_photo = ?
            WHERE id = ?
        """, (email, new_photo, user_id))
    else:
        cur.execute("SELECT * FROM users WHERE google_email = ? OR email = ?", (email, email))
        existing = cur.fetchone()
        if existing:
            user_id = existing["id"]
            new_photo = existing["avatar_photo"] or picture_url
            new_name = existing["full_name"] if existing["full_name"] and existing["full_name"] != "Гость" else display_name
            cur.execute("""
                UPDATE users
                SET google_linked = 1, google_email = ?, email_verified = 1,
                    full_name = ?, initials = ?, avatar_photo = ?
                WHERE id = ?
            """, (email, new_name, compute_initials(new_name), new_photo, user_id))
        else:
            is_new_user = True
            cur.execute("""
                INSERT INTO users (
                    email, password, full_name, initials, avatar_photo,
                    email_verified, google_linked, google_email
                ) VALUES (?, '', ?, ?, ?, 1, 1, ?)
            """, (email, display_name, initials, picture_url, email))
            user_id = cur.lastrowid

    # Переносим гостевой snapshot, только если на сервере ещё нет данных (не затираем облачные подписки!)
    snap = payload.state_snapshot or {}
    if isinstance(snap, dict):
        cur.execute("SELECT COUNT(*) FROM subscriptions WHERE user_id = ? AND is_active = 1", (user_id,))
        cloud_subs_count = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM bank_cards WHERE user_id = ?", (user_id,))
        cloud_cards_count = cur.fetchone()[0]

        has_local_data = bool(
            (snap.get("subscriptions") and len(snap["subscriptions"]) > 0)
            or (snap.get("cards") and len(snap["cards"]) > 0)
        )

        if (is_new_user or (cloud_subs_count == 0 and cloud_cards_count == 0)) and has_local_data:
            saved_m = int(snap.get("savedMonth", 0) or 0)
            saved_y = int(snap.get("savedYear", 0) or 0)
            is_prem = 1 if snap.get("isPremium") else 0
            settings = snap.get("settings") or {}
            cur.execute("""
                UPDATE users
                SET saved_month = ?, saved_year = ?, is_premium = ?,
                    push_enabled = ?, trial_timer_enabled = ?, limit_control_enabled = ?,
                    notify_hours_before = ?, monthly_limit_rub = ?
                WHERE id = ?
            """, (
                saved_m, saved_y, is_prem,
                1 if settings.get("push_enabled", True) else 0,
                1 if settings.get("trial_timer_enabled", True) else 0,
                1 if settings.get("limit_control_enabled", True) else 0,
                int(settings.get("notify_hours_before", 48) or 48),
                int(settings.get("monthly_limit_rub", 3000) or 3000),
                user_id,
            ))

            if isinstance(snap.get("cards"), list):
                for c in snap["cards"]:
                    bank = str(c.get("bank", "Карта"))
                    last4 = str(c.get("last4", "0000"))[-4:]
                    cur.execute(
                        "INSERT INTO bank_cards (user_id, bank_name, card_mask, label, note) VALUES (?, ?, ?, ?, ?)",
                        (user_id, bank, f"*{last4}", f"{bank} *{last4}", str(c.get("note", ""))),
                    )

            if isinstance(snap.get("subscriptions"), list):
                t_iso = today_iso()
                for s in snap["subscriptions"]:
                    next_d = str(s.get("next_payment_date") or add_one_month_iso(t_iso))
                    b_day = int(s.get("billing_day") or next_d.split("-")[-1])
                    cur.execute("""
                        INSERT INTO subscriptions (
                            user_id, name, category, price, card_name, connected_date,
                            next_payment_date, billing_day, is_trial, trial_hours_left,
                            inactive_days, is_own_service, is_active, cancel_deeplink, icon_code, color_hex
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, 1, ?, ?, ?)
                    """, (
                        user_id,
                        str(s.get("name", "Подписка")),
                        str(s.get("category", "Развлечения")),
                        int(s.get("price", 0) or 0),
                        str(s.get("card_name", "Без карты")),
                        str(s.get("connected_date") or t_iso),
                        next_d,
                        b_day,
                        1 if s.get("is_trial") else 0,
                        s.get("trial_hours_left"),
                        1 if s.get("is_own_service") else 0,
                        str(s.get("cancel_deeplink", "https://subcontrol.ru")),
                        str(s.get("icon_code", "SC")),
                        str(s.get("color_hex", "#059669")),
                    ))

    db.commit()
    cur.execute("SELECT * FROM users WHERE id = ?", (user_id,))
    user = cur.fetchone()
    access_token = create_access_token(user_id, user["email"])

    return {
        "status": "linked",
        "is_new_user": is_new_user,
        "access_token": access_token,
        "token_type": "bearer",
        "user": serialize_user(user),
    }


# =====================================================================
# 4. ГЛАВНАЯ СТРАНИЦА И ПОДПИСКИ (защищены JWT)
# =====================================================================

@app.get("/api/dashboard", tags=["Главная"])
def get_dashboard(
    current_user: sqlite3.Row = Depends(get_current_user),
    db: sqlite3.Connection = Depends(get_db),
):
    user_id = current_user["id"]
    cur = db.cursor()

    cur.execute("""
        SELECT * FROM subscriptions
        WHERE user_id = ? AND is_active = 1
        ORDER BY is_trial DESC, next_payment_date ASC
    """, (user_id,))
    rows = cur.fetchall()

    monthly_total = sum(r["price"] for r in rows)
    yearly_forecast = monthly_total * 12

    subscriptions_list = []
    for r in rows:
        is_zombie = bool(
            current_user["zombie_detector_enabled"]
            and r["inactive_days"] >= current_user["zombie_days_threshold"]
        )
        day_part = int(r["next_payment_date"].split("-")[-1]) if "-" in r["next_payment_date"] else datetime.now().day
        subscriptions_list.append({
            "id": r["id"],
            "name": r["name"],
            "category": r["category"],
            "price": r["price"],
            "card_name": r["card_name"],
            "connected_date": r["connected_date"] or today_iso(),
            "next_payment_date": r["next_payment_date"],
            "billing_day": r["billing_day"] or day_part,
            "is_trial": bool(r["is_trial"]),
            "trial_hours_left": r["trial_hours_left"],
            "inactive_days": r["inactive_days"],
            "is_zombie": is_zombie,
            "is_own_service": bool(r["is_own_service"]),
            "cancel_deeplink": r["cancel_deeplink"],
            "icon_code": r["icon_code"],
            "color_hex": r["color_hex"],
        })

    cur.execute("SELECT * FROM bank_cards WHERE user_id = ? ORDER BY id ASC", (user_id,))
    cards = [
        {
            "id": str(c["id"]),
            "bank": c["bank_name"],
            "last4": c["card_mask"].lstrip("*"),
            "note": c["note"] or "",
        }
        for c in cur.fetchall()
    ]

    cur.execute("SELECT * FROM payment_history WHERE user_id = ? ORDER BY date DESC", (user_id,))
    history = [
        {
            "id": f"h-{h['id']}",
            "name": h["name"],
            "price": h["price"],
            "card_name": h["card_name"],
            "date": h["date"],
            "status": h["status"],
        }
        for h in cur.fetchall()
    ]

    return {
        "monthly_total_rub": monthly_total,
        "yearly_forecast_rub": yearly_forecast,
        "saved_this_month_rub": current_user["saved_month"],
        "saved_this_year_rub": current_user["saved_year"],
        "active_count": len(subscriptions_list),
        "subscriptions": subscriptions_list,
        "cards": cards,
        "history": history,
        "show_ads": not bool(current_user["is_premium"]),
        "user": serialize_user(current_user),
        "settings": {
            "push_enabled": bool(current_user["push_enabled"]),
            "trial_timer_enabled": bool(current_user["trial_timer_enabled"]),
            "limit_control_enabled": bool(current_user["limit_control_enabled"]),
            "notify_hours_before": current_user["notify_hours_before"],
            "monthly_limit_rub": current_user["monthly_limit_rub"],
        },
    }


@app.post("/api/subscriptions", tags=["Подписки"])
def create_subscription(
    payload: SubscriptionCreate,
    current_user: sqlite3.Row = Depends(get_current_user),
    db: sqlite3.Connection = Depends(get_db),
):
    user_id = current_user["id"]
    t_iso = today_iso()
    conn_date = payload.connected_date or t_iso
    next_date = payload.next_payment_date or add_one_month_iso(conn_date)
    b_day = payload.billing_day
    if not b_day:
        try:
            b_day = int(next_date.split("-")[-1])
        except ValueError:
            b_day = datetime.now().day

    cur = db.cursor()
    cur.execute("""
        INSERT INTO subscriptions (
            user_id, name, category, price, card_name, connected_date, next_payment_date, billing_day,
            is_trial, trial_hours_left, inactive_days, is_own_service, is_active,
            cancel_deeplink, icon_code, color_hex
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
    """, (
        user_id, payload.name, payload.category, payload.price, payload.card_name,
        conn_date, next_date, b_day,
        1 if payload.is_trial else 0, payload.trial_hours_left, payload.inactive_days,
        1 if payload.is_own_service else 0,
        payload.cancel_deeplink, payload.icon_code, payload.color_hex,
    ))
    db.commit()
    return {"status": "added", "subscription_id": cur.lastrowid}


@app.patch("/api/subscriptions/{sub_id}", tags=["Подписки"])
def update_subscription(
    sub_id: int,
    payload: SubscriptionUpdate,
    current_user: sqlite3.Row = Depends(get_current_user),
    db: sqlite3.Connection = Depends(get_db),
):
    user_id = current_user["id"]
    cur = db.cursor()
    cur.execute(
        "SELECT * FROM subscriptions WHERE id = ? AND user_id = ? AND is_active = 1",
        (sub_id, user_id),
    )
    sub = cur.fetchone()
    if not sub:
        raise HTTPException(status_code=404, detail="Активная подписка не найдена")

    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        return {"status": "unchanged", "subscription_id": sub_id}

    if "next_payment_date" in updates and "billing_day" not in updates and updates["next_payment_date"]:
        try:
            updates["billing_day"] = int(str(updates["next_payment_date"]).split("-")[-1])
        except ValueError:
            pass

    if "is_trial" in updates and not updates["is_trial"] and "trial_hours_left" not in updates:
        updates["trial_hours_left"] = None

    fields, values = [], []
    for k, v in updates.items():
        if k == "name" and isinstance(v, str):
            v = v.strip()
        if k == "is_trial":
            v = 1 if v else 0
        fields.append(f"{k} = ?")
        values.append(v)

    values.extend([sub_id, user_id])
    cur.execute(
        f"UPDATE subscriptions SET {', '.join(fields)} WHERE id = ? AND user_id = ?",
        values,
    )
    db.commit()

    cur.execute("SELECT * FROM subscriptions WHERE id = ?", (sub_id,))
    updated = cur.fetchone()
    return {
        "status": "updated",
        "subscription": {
            "id": updated["id"],
            "name": updated["name"],
            "category": updated["category"],
            "price": updated["price"],
            "card_name": updated["card_name"],
            "connected_date": updated["connected_date"],
            "next_payment_date": updated["next_payment_date"],
            "billing_day": updated["billing_day"],
            "is_trial": bool(updated["is_trial"]),
            "trial_hours_left": updated["trial_hours_left"],
            "cancel_deeplink": updated["cancel_deeplink"],
            "icon_code": updated["icon_code"],
            "color_hex": updated["color_hex"],
        },
    }


@app.post("/api/subscriptions/{sub_id}/cancel", tags=["Подписки"])
def cancel_subscription_one_click(
    sub_id: int,
    current_user: sqlite3.Row = Depends(get_current_user),
    db: sqlite3.Connection = Depends(get_db),
):
    user_id = current_user["id"]
    cur = db.cursor()
    cur.execute("SELECT * FROM subscriptions WHERE id = ? AND user_id = ?", (sub_id, user_id))
    sub = cur.fetchone()
    if not sub:
        raise HTTPException(status_code=404, detail="Подписка не найдена")
    if sub["is_active"] == 0:
        raise HTTPException(status_code=400, detail="Подписка уже отменена")

    cur.execute("UPDATE subscriptions SET is_active = 0 WHERE id = ? AND user_id = ?", (sub_id, user_id))
    if sub["is_own_service"]:
        cur.execute("UPDATE users SET is_premium = 0 WHERE id = ?", (user_id,))
    cur.execute("""
        UPDATE users
        SET saved_month = saved_month + ?,
            saved_year = saved_year + ?
        WHERE id = ?
    """, (sub["price"], sub["price"], user_id))
    db.commit()

    cur.execute("SELECT saved_month, saved_year FROM users WHERE id = ?", (user_id,))
    updated_user = cur.fetchone()
    return {
        "status": "cancelled",
        "message": f"«{sub['name']}» отключена! Сберегли +{sub['price']} ₽",
        "redirect_deeplink": sub["cancel_deeplink"],
        "new_saved_month_rub": updated_user["saved_month"],
        "new_saved_year_rub": updated_user["saved_year"],
    }


@app.post("/api/subscriptions/parse-sms", tags=["Шаблоны и СМС-парсер"])
def parse_bank_sms(
    payload: SMSParseRequest,
    current_user: sqlite3.Row = Depends(get_current_user),
    db: sqlite3.Connection = Depends(get_db),
):
    user_id = current_user["id"]
    text = payload.sms_text
    amount_match = re.search(r"(\d{1,5})\s*(?:р|руб|₽|RUB)", text, re.IGNORECASE)
    price = int(amount_match.group(1)) if amount_match else 299

    card_match = re.search(r"\*(\d{4})", text)
    card_mask = f"*{card_match.group(1)}" if card_match else ""

    upper_text = text.upper()
    bank_name = "Карта"
    if any(k in upper_text for k in ["СБЕР", "SBER"]):
        bank_name = "Сбер"
    elif any(k in upper_text for k in ["Т-БАНК", "TINKOFF", "ТИНЬКОФ"]):
        bank_name = "Т-Банк"
    elif any(k in upper_text for k in ["АЛЬФА", "ALFA"]):
        bank_name = "Альфа"
    elif "ВТБ" in upper_text or "VTB" in upper_text:
        bank_name = "ВТБ"
    elif "ОЗОН" in upper_text or "OZON" in upper_text:
        bank_name = "Озон"

    known_services = [
        (["YANDEX", "ЯНДЕКС", "ПЛЮС", "КИНОПОИСК"], "Яндекс Плюс", "Экосистемы", 449, "https://plus.yandex.ru/my", "Я", "#EF4444"),
        (["IVI", "ИВИ"], "Иви", "Кино и музыка", 399, "https://www.ivi.ru/profile/subscriptions", "И", "#EA003D"),
        (["TELEGRAM", "TG"], "Telegram Premium", "Связь и софт", 299, "https://t.me/PremiumBot", "TG", "#38BDF8"),
        (["VK", "ВК МУЗЫКА"], "ВК Музыка", "Кино и музыка", 199, "https://id.vk.com/account/#/services", "VK", "#2563EB"),
        (["MTS", "МТС", "KION"], "МТС Premium", "Связь и софт", 349, "https://premium.mts.ru/", "МТС", "#E11D48"),
        (["SBERPRIME", "СБЕРПРАЙМ", "OKKO", "ОККО"], "СберПрайм", "Экосистемы", 399, "https://www.sberbank.com/sberprime", "СБ", "#00E676"),
    ]

    detected_name = "Подписка (СМС)"
    category = "Развлечения"
    default_price = 399
    deeplink = "https://subcontrol.ru"
    icon_code = "SC"
    color_hex = "#059669"

    for keywords, s_name, s_cat, s_price, s_link, s_icon, s_col in known_services:
        if any(k in upper_text for k in keywords):
            detected_name, category, default_price, deeplink, icon_code, color_hex = (
                s_name, s_cat, s_price, s_link, s_icon, s_col
            )
            break

    is_trial = price <= 10 or ("ПРОБН" in upper_text) or ("TRIAL" in upper_text) or ("ТРИАЛ" in upper_text)
    if is_trial and price <= 10:
        price = default_price
    if is_trial:
        detected_name = f"{detected_name} (триал)"

    t_iso = today_iso()
    next_date = (datetime.now() + timedelta(days=7)).strftime("%Y-%m-%d") if is_trial else add_one_month_iso(t_iso)
    next_day = int(next_date.split("-")[-1])
    card_label = f"{bank_name} {card_mask}".strip() if card_mask else "Без карты"

    cur = db.cursor()
    cur.execute("""
        INSERT INTO subscriptions (
            user_id, name, category, price, card_name, connected_date, next_payment_date, billing_day,
            is_trial, trial_hours_left, inactive_days, is_own_service, is_active,
            cancel_deeplink, icon_code, color_hex
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 1, ?, ?, ?)
    """, (
        user_id, detected_name, category, price, card_label, t_iso, next_date, next_day,
        1 if is_trial else 0, 168 if is_trial else None, deeplink, icon_code, color_hex,
    ))
    db.commit()

    return {
        "status": "parsed_and_added",
        "parsed_data": {
            "service_name": detected_name,
            "price_rub": price,
            "card": card_label,
            "is_trial_detected": is_trial,
            "next_payment_date": next_date,
            "cancel_deeplink": deeplink,
        },
    }


# =====================================================================
# 5. КАРТЫ, ПРОФИЛЬ, НАСТРОЙКИ И ПОДПИСКА НА SUBCONTROL (защищены JWT)
# =====================================================================

@app.post("/api/cards", tags=["Профиль и Карты"])
def add_card(
    payload: CardCreate,
    current_user: sqlite3.Row = Depends(get_current_user),
    db: sqlite3.Connection = Depends(get_db),
):
    user_id = current_user["id"]
    mask = f"*{payload.last4}"
    label = f"{payload.bank} {mask}"
    cur = db.cursor()
    cur.execute(
        "INSERT INTO bank_cards (user_id, bank_name, card_mask, label, note) VALUES (?, ?, ?, ?, ?)",
        (user_id, payload.bank, mask, label, payload.note),
    )
    db.commit()
    return {"id": cur.lastrowid, "bank": payload.bank, "last4": payload.last4, "note": payload.note}


@app.delete("/api/cards/{card_id}", tags=["Профиль и Карты"])
def delete_card(
    card_id: str,
    current_user: sqlite3.Row = Depends(get_current_user),
    db: sqlite3.Connection = Depends(get_db),
):
    user_id = current_user["id"]
    cur = db.cursor()
    if card_id.isdigit():
        cur.execute("DELETE FROM bank_cards WHERE id = ? AND user_id = ?", (int(card_id), user_id))
        db.commit()
    return {"status": "deleted"}


@app.patch("/api/profile", tags=["Профиль и Карты"])
def update_profile(
    payload: ProfileUpdateRequest,
    current_user: sqlite3.Row = Depends(get_current_user),
    db: sqlite3.Connection = Depends(get_db),
):
    user_id = current_user["id"]
    cur = db.cursor()
    fields, values = [], []
    if payload.full_name is not None:
        clean_name = payload.full_name.strip() or "Гость"
        fields.extend(["full_name = ?", "initials = ?"])
        values.extend([clean_name, compute_initials(clean_name)])
    if payload.phone is not None:
        fields.append("phone = ?")
        values.append(payload.phone.strip())
    if payload.avatar_color is not None:
        fields.append("avatar_color = ?")
        values.append(payload.avatar_color.strip())
    if payload.avatar_photo is not None:
        fields.append("avatar_photo = ?")
        values.append(payload.avatar_photo.strip())
    if payload.email is not None and payload.email.strip():
        fields.append("email = ?")
        values.append(payload.email.strip().lower())

    if fields:
        values.append(user_id)
        try:
            cur.execute(f"UPDATE users SET {', '.join(fields)} WHERE id = ?", values)
            db.commit()
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=400, detail="Этот email уже занят")
    return {"status": "updated"}


@app.patch("/api/profile/settings", tags=["Профиль и Карты"])
def update_settings(
    payload: UserSettingsUpdate,
    current_user: sqlite3.Row = Depends(get_current_user),
    db: sqlite3.Connection = Depends(get_db),
):
    user_id = current_user["id"]
    cur = db.cursor()
    fields, values = [], []
    for k, v in payload.model_dump(exclude_none=True).items():
        fields.append(f"{k} = ?")
        values.append(int(v) if isinstance(v, bool) else v)

    if fields:
        values.append(user_id)
        cur.execute(f"UPDATE users SET {', '.join(fields)} WHERE id = ?", values)
        db.commit()
    return {"status": "updated"}


@app.post("/api/profile/upgrade-premium", tags=["Профиль и Карты"])
def upgrade_to_ad_free(
    current_user: sqlite3.Row = Depends(get_current_user),
    db: sqlite3.Connection = Depends(get_db),
):
    user_id = current_user["id"]
    cur = db.cursor()
    cur.execute("UPDATE users SET is_premium = 1 WHERE id = ?", (user_id,))

    cur.execute("""
        SELECT id FROM subscriptions
        WHERE user_id = ? AND is_active = 1 AND is_own_service = 1
    """, (user_id,))
    if not cur.fetchone():
        cur.execute("SELECT label FROM bank_cards WHERE user_id = ? ORDER BY id ASC LIMIT 1", (user_id,))
        card_row = cur.fetchone()
        card_label = card_row["label"] if card_row else "Без карты"
        t_iso = today_iso()
        next_d = add_one_month_iso(t_iso)
        cur.execute("""
            INSERT INTO subscriptions (
                user_id, name, category, price, card_name, connected_date, next_payment_date, billing_day,
                is_trial, trial_hours_left, inactive_days, is_own_service, is_active,
                cancel_deeplink, icon_code, color_hex
            ) VALUES (?, 'SubControl Без рекламы', 'Сервисы', 99, ?, ?, ?, ?, 0, NULL, 0, 1, 1, '#profile', 'SC', '#00B87C')
        """, (user_id, card_label, t_iso, next_d, int(next_d.split("-")[-1])))

    db.commit()
    return {"status": "upgraded", "is_premium": True}


# =====================================================================
# 6. РАЗДАЧА ФРОНТЕНДА ИЗ ПАПКИ www/
# =====================================================================

@app.get("/", include_in_schema=False)
def serve_frontend():
    index_path = os.path.join(WWW_DIR, "index.html")
    if os.path.exists(index_path):
        return FileResponse(index_path)
    return {"message": "SubControl API работает! Откройте /docs для Swagger UI."}


if os.path.isdir(WWW_DIR):
    app.mount("/", StaticFiles(directory=WWW_DIR, html=True), name="www")
