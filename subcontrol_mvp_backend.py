"""
SubControl — Backend API (FastAPI + SQLite)
Синхронизирован с www/ (index.html, style.css, script.js):
- Чистый старт без демо-подписок и фейковых цифр
- Реальные даты (datetime.now)
- Гостевой режим + привязка к Google-аккаунту с переносом локальных данных
- Редактирование профиля
- Подписка на SubControl Без рекламы (99 ₽/мес) автоматически добавляется в список подписок

Запуск локально:
    pip install -r requirements.txt
    uvicorn subcontrol_mvp_backend:app --reload --port 8000
"""

import calendar
from datetime import datetime, timedelta
import os
import re
import sqlite3
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WWW_DIR = os.path.join(BASE_DIR, "www")
DB_PATH = os.environ.get("SUBCONTROL_DB_PATH", os.path.join(BASE_DIR, "subcontrol_mvp.db"))

app = FastAPI(
    title="SubControl API",
    description="Бэкенд сервиса учёта подписок, контроля триалов и напоминаний о списаниях",
    version="2.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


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


# =====================================================================
# 1. СХЕМЫ ДАННЫХ (Pydantic Models)
# =====================================================================

class LoginRequest(BaseModel):
    email: str
    password: str


class RegisterRequest(BaseModel):
    email: str
    password: str
    confirm_password: str
    phone: str = ""
    full_name: str = "Пользователь"


class GoogleLinkRequest(BaseModel):
    google_email: str
    full_name: str = ""
    state_snapshot: Optional[Dict[str, Any]] = None


class ProfileUpdateRequest(BaseModel):
    full_name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    avatar_color: Optional[str] = None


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
# 2. БАЗА ДАННЫХ (чистый старт без демо-подписок и фейковых цифр)
# =====================================================================

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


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
        CREATE TABLE IF NOT EXISTS bank_cards (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            bank_name TEXT NOT NULL,
            card_mask TEXT NOT NULL,
            label TEXT NOT NULL,
            note TEXT DEFAULT ''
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
            color_hex TEXT NOT NULL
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
            status TEXT DEFAULT 'paid'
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

    # Мягкая миграция, если осталась старая БД
    _ensure_column(cur, "users", "avatar_color", "TEXT DEFAULT '#0E6A5A'")
    _ensure_column(cur, "users", "google_linked", "INTEGER DEFAULT 0")
    _ensure_column(cur, "users", "google_email", "TEXT DEFAULT ''")
    _ensure_column(cur, "users", "limit_control_enabled", "INTEGER DEFAULT 1")
    _ensure_column(cur, "users", "monthly_limit_rub", "INTEGER DEFAULT 3000")
    _ensure_column(cur, "bank_cards", "note", "TEXT DEFAULT ''")
    _ensure_column(cur, "subscriptions", "connected_date", "TEXT DEFAULT ''")
    _ensure_column(cur, "subscriptions", "billing_day", "INTEGER DEFAULT 1")
    _ensure_column(cur, "subscriptions", "is_own_service", "INTEGER DEFAULT 0")

    # Создаём пустой гостевой профиль по умолчанию (0 подписок, 0 карт, 0 ₽)
    cur.execute("SELECT COUNT(*) FROM users")
    if cur.fetchone()[0] == 0:
        cur.execute("""
            INSERT INTO users (
                email, password, phone, full_name, initials, avatar_color,
                google_linked, google_email, is_premium, saved_month, saved_year,
                push_enabled, trial_timer_enabled, limit_control_enabled,
                zombie_detector_enabled, notify_hours_before, monthly_limit_rub, zombie_days_threshold
            ) VALUES ('guest@local', '', '', 'Гость', 'Г', '#0E6A5A', 0, '', 0, 0, 0, 1, 1, 1, 1, 48, 3000, 14)
        """)

    # Каталог пресетов сервисов для быстрого добавления
    cur.execute("SELECT COUNT(*) FROM templates")
    if cur.fetchone()[0] == 0:
        catalog_templates = [
            ("Яндекс Плюс", "Популярные", 399, 0, "Кинопоиск, Музыка, кэшбэк баллами", "https://plus.yandex.ru/my", "Я", "#EF4444"),
            ("Telegram Premium", "Популярные", 299, 0, "Расшифровка ГС, быстрая загрузка", "https://t.me/PremiumBot", "TG", "#38BDF8"),
            ("ВК Музыка", "Студентам (-50%)", 99, 1, "Спецтариф по студ. билету (-50%)", "https://id.vk.com/account/#/services", "VK", "#2563EB"),
            ("СберПрайм", "Студентам (-50%)", 149, 1, "Окко, Звук и доставка для 18–25 лет", "https://www.sberbank.com/sberprime", "СБ", "#00E676"),
            ("Иви", "Кино и музыка", 399, 0, "Фильмы и сериалы", "https://www.ivi.ru/profile/subscriptions", "ivi", "#EA003D"),
            ("МТС Premium", "Связь и софт", 249, 0, "50 ГБ интернета, кинотеатр KION", "https://premium.mts.ru/", "МТС", "#E11D48"),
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
# 3. АВТОРИЗАЦИЯ И ПРИВЯЗКА GOOGLE-АККАУНТА
# =====================================================================

@app.post("/api/auth/login", tags=["Авторизация"])
def login(payload: LoginRequest, db: sqlite3.Connection = Depends(get_db)):
    cur = db.cursor()
    cur.execute("SELECT * FROM users WHERE email = ? AND password = ?", (payload.email, payload.password))
    user = cur.fetchone()
    if not user:
        raise HTTPException(status_code=401, detail="Неверный email или пароль")
    return {
        "status": "ok",
        "message": f"Добро пожаловать в SubControl, {user['full_name']}!",
        "token": f"subcontrol-token-user-{user['id']}",
        "user": {
            "id": user["id"],
            "email": user["email"],
            "phone": user["phone"] or "",
            "full_name": user["full_name"],
            "initials": user["initials"],
            "avatar_color": user["avatar_color"] or "#0E6A5A",
            "google_linked": bool(user["google_linked"]),
            "google_email": user["google_email"] or "",
            "is_premium": bool(user["is_premium"]),
        },
    }


@app.post("/api/auth/register", tags=["Авторизация"])
def register(payload: RegisterRequest, db: sqlite3.Connection = Depends(get_db)):
    if payload.password != payload.confirm_password:
        raise HTTPException(status_code=400, detail="Пароли не совпадают")

    initials = compute_initials(payload.full_name)
    cur = db.cursor()
    try:
        cur.execute("""
            INSERT INTO users (email, password, phone, full_name, initials)
            VALUES (?, ?, ?, ?, ?)
        """, (payload.email, payload.password, payload.phone, payload.full_name, initials))
        db.commit()
        new_id = cur.lastrowid
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=400, detail="Пользователь с таким Email уже зарегистрирован")

    return {
        "status": "ok",
        "message": "Регистрация успешно завершена",
        "token": f"subcontrol-token-user-{new_id}",
        "user_id": new_id,
    }


@app.post("/api/auth/link-google", tags=["Авторизация"])
def link_google_account(payload: GoogleLinkRequest, db: sqlite3.Connection = Depends(get_db)):
    """Привязывает Google-аккаунт и переносит локальные данные гостя в SQLite."""
    email = payload.google_email.strip().lower()
    if not email or "@" not in email:
        raise HTTPException(status_code=400, detail="Некорректный Google Email")

    display_name = payload.full_name.strip() or email.split("@")[0]
    initials = compute_initials(display_name)
    cur = db.cursor()

    cur.execute("SELECT * FROM users WHERE google_email = ? OR email = ?", (email, email))
    existing = cur.fetchone()
    if existing:
        user_id = existing["id"]
        cur.execute("""
            UPDATE users
            SET google_linked = 1, google_email = ?, full_name = ?, initials = ?
            WHERE id = ?
        """, (email, display_name, initials, user_id))
    else:
        cur.execute("""
            INSERT INTO users (email, password, full_name, initials, google_linked, google_email)
            VALUES (?, '', ?, ?, 1, ?)
        """, (email, display_name, initials, email))
        user_id = cur.lastrowid

    # Если передан снимок локальных данных гостя — сохраняем его в БД
    snap = payload.state_snapshot or {}
    if isinstance(snap, dict):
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
            cur.execute("DELETE FROM bank_cards WHERE user_id = ?", (user_id,))
            for c in snap["cards"]:
                bank = str(c.get("bank", "Карта"))
                last4 = str(c.get("last4", "0000"))[-4:]
                cur.execute(
                    "INSERT INTO bank_cards (user_id, bank_name, card_mask, label, note) VALUES (?, ?, ?, ?, ?)",
                    (user_id, bank, f"*{last4}", f"{bank} *{last4}", str(c.get("note", ""))),
                )

        if isinstance(snap.get("subscriptions"), list):
            cur.execute("DELETE FROM subscriptions WHERE user_id = ?", (user_id,))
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
    return {
        "status": "linked",
        "user_id": user_id,
        "google_email": email,
        "full_name": display_name,
    }


# =====================================================================
# 4. ГЛАВНАЯ СТРАНИЦА И ПОДПИСКИ
# =====================================================================

@app.get("/api/dashboard", tags=["Главная"])
def get_dashboard(user_id: int = 1, db: sqlite3.Connection = Depends(get_db)):
    cur = db.cursor()
    cur.execute("SELECT * FROM users WHERE id = ?", (user_id,))
    user = cur.fetchone()
    if not user:
        raise HTTPException(status_code=404, detail="Пользователь не найден")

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
            user["zombie_detector_enabled"]
            and r["inactive_days"] >= user["zombie_days_threshold"]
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
        "saved_this_month_rub": user["saved_month"],
        "saved_this_year_rub": user["saved_year"],
        "active_count": len(subscriptions_list),
        "subscriptions": subscriptions_list,
        "cards": cards,
        "history": history,
        "show_ads": not bool(user["is_premium"]),
        "user": {
            "id": user["id"],
            "email": "" if user["email"] == "guest@local" else user["email"],
            "phone": user["phone"] or "",
            "full_name": user["full_name"],
            "initials": user["initials"],
            "avatar_color": user["avatar_color"] or "#0E6A5A",
            "google_linked": bool(user["google_linked"]),
            "google_email": user["google_email"] or "",
        },
        "settings": {
            "push_enabled": bool(user["push_enabled"]),
            "trial_timer_enabled": bool(user["trial_timer_enabled"]),
            "limit_control_enabled": bool(user["limit_control_enabled"]),
            "notify_hours_before": user["notify_hours_before"],
            "monthly_limit_rub": user["monthly_limit_rub"],
        },
    }


@app.post("/api/subscriptions", tags=["Подписки"])
def create_subscription(payload: SubscriptionCreate, user_id: int = 1, db: sqlite3.Connection = Depends(get_db)):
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


@app.post("/api/subscriptions/{sub_id}/cancel", tags=["Подписки"])
def cancel_subscription_one_click(sub_id: int, user_id: int = 1, db: sqlite3.Connection = Depends(get_db)):
    cur = db.cursor()
    cur.execute("SELECT * FROM subscriptions WHERE id = ? AND user_id = ?", (sub_id, user_id))
    sub = cur.fetchone()
    if not sub:
        raise HTTPException(status_code=404, detail="Подписка не найдена")
    if sub["is_active"] == 0:
        raise HTTPException(status_code=400, detail="Подписка уже отменена")

    cur.execute("UPDATE subscriptions SET is_active = 0 WHERE id = ?", (sub_id,))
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
def parse_bank_sms(payload: SMSParseRequest, user_id: int = 1, db: sqlite3.Connection = Depends(get_db)):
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
        (["YANDEX", "ЯНДЕКС", "ПЛЮС", "КИНОПОИСК"], "Яндекс Плюс", "Экосистемы", "https://plus.yandex.ru/my", "Я", "#EF4444"),
        (["IVI", "ИВИ"], "Иви", "Кино и музыка", "https://www.ivi.ru/profile/subscriptions", "И", "#EA003D"),
        (["TELEGRAM", "TG"], "Telegram Premium", "Связь и софт", "https://t.me/PremiumBot", "TG", "#38BDF8"),
        (["VK", "ВК МУЗЫКА"], "ВК Музыка", "Кино и музыка", "https://id.vk.com/account/#/services", "VK", "#2563EB"),
        (["MTS", "МТС", "KION"], "МТС Premium", "Связь и софт", "https://premium.mts.ru/", "МТС", "#E11D48"),
        (["SBERPRIME", "СБЕРПРАЙМ", "OKKO", "ОККО"], "СберПрайм", "Экосистемы", "https://www.sberbank.com/sberprime", "СБ", "#00E676"),
    ]

    detected_name = "Подписка (СМС)"
    category = "Развлечения"
    deeplink = "https://subcontrol.ru"
    icon_code = "SC"
    color_hex = "#059669"

    for keywords, s_name, s_cat, s_link, s_icon, s_col in known_services:
        if any(k in upper_text for k in keywords):
            detected_name, category, deeplink, icon_code, color_hex = s_name, s_cat, s_link, s_icon, s_col
            break

    is_trial = price <= 10 or ("ПРОБН" in upper_text) or ("TRIAL" in upper_text) or ("ТРИАЛ" in upper_text)
    if is_trial and price <= 10:
        price = 399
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
# 5. КАРТЫ, ПРОФИЛЬ, НАСТРОЙКИ И ПОДПИСКА НА SUBCONTROL
# =====================================================================

@app.post("/api/cards", tags=["Профиль и Карты"])
def add_card(payload: CardCreate, user_id: int = 1, db: sqlite3.Connection = Depends(get_db)):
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
def delete_card(card_id: str, user_id: int = 1, db: sqlite3.Connection = Depends(get_db)):
    cur = db.cursor()
    if card_id.isdigit():
        cur.execute("DELETE FROM bank_cards WHERE id = ? AND user_id = ?", (int(card_id), user_id))
        db.commit()
    return {"status": "deleted"}


@app.patch("/api/profile", tags=["Профиль и Карты"])
def update_profile(payload: ProfileUpdateRequest, user_id: int = 1, db: sqlite3.Connection = Depends(get_db)):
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
    if payload.email is not None and payload.email.strip():
        fields.append("email = ?")
        values.append(payload.email.strip())

    if fields:
        values.append(user_id)
        try:
            cur.execute(f"UPDATE users SET {', '.join(fields)} WHERE id = ?", values)
            db.commit()
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=400, detail="Этот email уже занят")
    return {"status": "updated"}


@app.patch("/api/profile/settings", tags=["Профиль и Карты"])
def update_settings(payload: UserSettingsUpdate, user_id: int = 1, db: sqlite3.Connection = Depends(get_db)):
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
def upgrade_to_ad_free(user_id: int = 1, db: sqlite3.Connection = Depends(get_db)):
    """Активирует SubControl Без рекламы (99 ₽/мес) и сразу добавляет в список активных подписок."""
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
