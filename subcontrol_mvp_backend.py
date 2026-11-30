"""
SubControl MVP — Backend API (FastAPI + SQLite)
Синхронизирован с актуальным фронтендом в папке www/ (index.html, style.css, script.js).

Запуск локально:
    pip install -r requirements.txt
    uvicorn subcontrol_mvp_backend:app --reload --port 8000

Документация Swagger UI:
    http://127.0.0.1:8000/docs
"""

from datetime import datetime, timedelta
import os
import re
import sqlite3
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WWW_DIR = os.path.join(BASE_DIR, "www")
DB_PATH = os.environ.get("SUBCONTROL_DB_PATH", os.path.join(BASE_DIR, "subcontrol_mvp.db"))

app = FastAPI(
    title="SubControl MVP API",
    description="Бэкенд сервиса учёта подписок, контроля Free Trials и защиты бюджета",
    version="1.1.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# =====================================================================
# 1. СХЕМЫ ДАННЫХ (Pydantic Models)
# =====================================================================

class LoginRequest(BaseModel):
    email: str = Field(..., example="olga@student.dstu.ru")
    password: str = Field(..., example="subcontrol2026")


class RegisterRequest(BaseModel):
    email: str = Field(..., example="olga@student.dstu.ru")
    password: str = Field(..., example="subcontrol2026")
    confirm_password: str = Field(..., example="subcontrol2026")
    phone: str = Field("+7 (999) 123-45-67", example="+7 (999) 123-45-67")
    full_name: str = Field("Ольга Работнова", example="Ольга Работнова")


class SubscriptionCreate(BaseModel):
    name: str = Field(..., example="Яндекс Плюс")
    category: str = Field("Развлечения", example="Кино и музыка")
    price: int = Field(..., gt=0, example=399)
    card_name: str = Field("Сбер *9012", example="Сбер *9012")
    connected_date: str = Field("2026-11-18", example="2026-11-18")
    next_payment_date: str = Field("2026-12-18", example="2026-12-18")
    billing_day: Optional[int] = Field(None, ge=1, le=31)
    is_trial: bool = Field(False)
    trial_hours_left: Optional[int] = Field(None)
    inactive_days: int = Field(0)
    cancel_deeplink: str = Field("https://subcontrol.ru")
    icon_code: str = Field("SC")
    color_hex: str = Field("#059669")


class CardCreate(BaseModel):
    bank: str = Field(..., example="Т-Банк")
    last4: str = Field(..., min_length=4, max_length=4, example="4821")
    note: str = Field("", example="Для подписок")


class SMSParseRequest(BaseModel):
    sms_text: str = Field(
        ...,
        example="СберБанк: Списание 399р Карта *9012 YANDEX PLUS. Следующий платеж через 30 дней.",
    )


class UserSettingsUpdate(BaseModel):
    push_enabled: Optional[bool] = None
    trial_timer_enabled: Optional[bool] = None
    limit_control_enabled: Optional[bool] = None
    zombie_detector_enabled: Optional[bool] = None
    notify_hours_before: Optional[int] = Field(None, ge=12, le=72)
    monthly_limit_rub: Optional[int] = Field(None, ge=500, le=50000)
    zombie_days_threshold: Optional[int] = Field(None, ge=7, le=60)


# =====================================================================
# 2. БАЗА ДАННЫХ И МИГРАЦИИ (синхронизировано с www/script.js)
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
            phone TEXT,
            full_name TEXT NOT NULL,
            initials TEXT NOT NULL,
            is_premium INTEGER DEFAULT 0,
            saved_month INTEGER DEFAULT 5886,
            saved_year INTEGER DEFAULT 4350,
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
            connected_date TEXT DEFAULT '2026-11-18',
            next_payment_date TEXT NOT NULL,
            billing_day INTEGER DEFAULT 18,
            is_trial INTEGER DEFAULT 0,
            trial_hours_left INTEGER,
            inactive_days INTEGER DEFAULT 0,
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

    # Мягкая миграция, если осталась старая subcontrol_mvp.db
    _ensure_column(cur, "users", "limit_control_enabled", "INTEGER DEFAULT 1")
    _ensure_column(cur, "users", "monthly_limit_rub", "INTEGER DEFAULT 3000")
    _ensure_column(cur, "bank_cards", "note", "TEXT DEFAULT ''")
    _ensure_column(cur, "subscriptions", "connected_date", "TEXT DEFAULT '2026-11-18'")
    _ensure_column(cur, "subscriptions", "billing_day", "INTEGER DEFAULT 18")

    cur.execute("SELECT COUNT(*) FROM users")
    if cur.fetchone()[0] == 0:
        cur.execute("""
            INSERT INTO users (
                email, password, phone, full_name, initials,
                is_premium, saved_month, saved_year,
                push_enabled, trial_timer_enabled, limit_control_enabled,
                zombie_detector_enabled, notify_hours_before, monthly_limit_rub, zombie_days_threshold
            ) VALUES (?, ?, ?, ?, ?, 0, 5886, 4350, 1, 1, 1, 1, 48, 3000, 14)
        """, ("olga@student.dstu.ru", "subcontrol2026", "+7 (999) 123-45-67", "Ольга Работнова", "ОР"))
        user_id = cur.lastrowid

        cards = [
            (user_id, "Сбер", "*9012", "Сбер *9012", "Основная"),
            (user_id, "Т-Банк", "*4821", "Т-Банк *4821", "Для подписок"),
            (user_id, "Альфа", "*1104", "Альфа *1104", "Запасная"),
        ]
        cur.executemany(
            "INSERT INTO bank_cards (user_id, bank_name, card_mask, label, note) VALUES (?, ?, ?, ?, ?)",
            cards,
        )

        # 5 подписок (1 886 ₽/мес) — совпадают с www/script.js
        demo_subs = [
            (user_id, "ВК Музыка", "Кино и музыка", 199, "Альфа *1104", "2026-09-17", "2026-11-17", 17,
             0, None, 26, 1, "https://id.vk.com/account/#/services", "VK", "#2563EB"),
            (user_id, "ИВИ Trial", "Кино и музыка", 399, "Т-Банк *4821", "2026-11-11", "2026-11-18", 18,
             1, 28, 0, 1, "https://www.ivi.ru/profile/subscriptions", "И", "#EF4444"),
            (user_id, "МТС Premium", "Связь и софт", 590, "Сбер *9012", "2026-09-19", "2026-11-19", 19,
             0, None, 5, 1, "https://premium.mts.ru/", "МТС", "#E11D48"),
            (user_id, "Telegram Premium", "Связь и софт", 299, "Т-Банк *4821", "2026-10-21", "2026-11-21", 21,
             0, None, 0, 1, "https://t.me/PremiumBot", "TG", "#38BDF8"),
            (user_id, "Яндекс Плюс", "Экосистемы", 399, "Сбер *9012", "2026-09-25", "2026-11-25", 25,
             0, None, 2, 1, "https://plus.yandex.ru/my", "Я", "#EF4444"),
        ]
        cur.executemany("""
            INSERT INTO subscriptions (
                user_id, name, category, price, card_name, connected_date, next_payment_date, billing_day,
                is_trial, trial_hours_left, inactive_days, is_active,
                cancel_deeplink, icon_code, color_hex
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, demo_subs)

        demo_history = [
            (user_id, "ВК Музыка", 199, "Альфа *1104", "2026-11-17", "paid"),
            (user_id, "ВК Музыка", 199, "Альфа *1104", "2026-10-17", "paid"),
            (user_id, "МТС Premium", 590, "Сбер *9012", "2026-10-19", "paid"),
            (user_id, "Telegram Premium", 299, "Т-Банк *4821", "2026-10-21", "paid"),
            (user_id, "Яндекс Плюс", 399, "Сбер *9012", "2026-10-25", "paid"),
            (user_id, "ВК Музыка", 199, "Альфа *1104", "2026-09-17", "paid"),
            (user_id, "МТС Premium", 590, "Сбер *9012", "2026-09-19", "paid"),
            (user_id, "Яндекс Плюс", 399, "Сбер *9012", "2026-09-25", "paid"),
        ]
        cur.executemany(
            "INSERT INTO payment_history (user_id, name, price, card_name, date, status) VALUES (?, ?, ?, ?, ?, ?)",
            demo_history,
        )

        demo_templates = [
            ("Яндекс Плюс", "Популярные", 399, 0, "Кинопоиск, Музыка, кэшбэк баллами", "https://plus.yandex.ru/my", "Я", "#EF4444"),
            ("Telegram Premium", "Популярные", 299, 0, "Расшифровка ГС, быстрая загрузка", "https://t.me/PremiumBot", "TG", "#38BDF8"),
            ("ВК Музыка", "Студентам (-50%)", 99, 1, "Спецтариф по студ. билету (-50%)", "https://id.vk.com/account/#/services", "VK", "#2563EB"),
            ("СберПрайм", "Студентам (-50%)", 149, 1, "Окко, Звук и доставка для 18–25 лет", "https://www.sberbank.com/sberprime", "СБ", "#00E676"),
            ("Иви", "Кино и музыка", 399, 0, "Фильмы и сериалы • Триал 30 дней", "https://www.ivi.ru/profile/subscriptions", "ivi", "#EA003D"),
            ("МТС Premium", "Связь и софт", 249, 0, "50 ГБ интернета, кинотеатр KION", "https://premium.mts.ru/", "МТС", "#E11D48"),
        ]
        cur.executemany("""
            INSERT INTO templates (
                name, category, price, is_student_offer, description,
                cancel_deeplink, icon_code, color_hex
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, demo_templates)

    conn.commit()
    conn.close()


init_db()


# =====================================================================
# 3. АВТОРИЗАЦИЯ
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
        "token": f"subcontrol-jwt-token-user-{user['id']}",
        "user": {
            "id": user["id"],
            "email": user["email"],
            "full_name": user["full_name"],
            "initials": user["initials"],
            "is_premium": bool(user["is_premium"]),
        },
    }


@app.post("/api/auth/register", tags=["Авторизация"])
def register(payload: RegisterRequest, db: sqlite3.Connection = Depends(get_db)):
    if payload.password != payload.confirm_password:
        raise HTTPException(status_code=400, detail="Пароли не совпадают")

    parts = payload.full_name.strip().split()
    initials = "".join([p[0].upper() for p in parts[:2]]) if parts else "SC"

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
        "token": f"subcontrol-jwt-token-user-{new_id}",
        "user_id": new_id,
    }


# =====================================================================
# 4. ГЛАВНАЯ СТРАНИЦА, ПОДПИСКИ И КАЛЕНДАРЬ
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
        day_part = int(r["next_payment_date"].split("-")[-1]) if "-" in r["next_payment_date"] else 18
        subscriptions_list.append({
            "id": r["id"],
            "name": r["name"],
            "category": r["category"],
            "price": r["price"],
            "card_name": r["card_name"],
            "connected_date": r["connected_date"] or "2026-11-18",
            "next_payment_date": r["next_payment_date"],
            "billing_day": r["billing_day"] or day_part,
            "is_trial": bool(r["is_trial"]),
            "trial_hours_left": r["trial_hours_left"],
            "inactive_days": r["inactive_days"],
            "is_zombie": is_zombie,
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
    b_day = payload.billing_day
    if not b_day:
        try:
            b_day = int(payload.next_payment_date.split("-")[-1])
        except ValueError:
            b_day = 18

    cur = db.cursor()
    cur.execute("""
        INSERT INTO subscriptions (
            user_id, name, category, price, card_name, connected_date, next_payment_date, billing_day,
            is_trial, trial_hours_left, inactive_days, is_active,
            cancel_deeplink, icon_code, color_hex
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
    """, (
        user_id, payload.name, payload.category, payload.price, payload.card_name,
        payload.connected_date, payload.next_payment_date, b_day,
        1 if payload.is_trial else 0, payload.trial_hours_left, payload.inactive_days,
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
    card_mask = f"*{card_match.group(1)}" if card_match else "*9012"

    upper_text = text.upper()
    bank_name = "Сбер"
    if any(k in upper_text for k in ["Т-БАНК", "TINKOFF", "ТИНЬКОФ"]) or "4821" in card_mask:
        bank_name = "Т-Банк"
    elif any(k in upper_text for k in ["АЛЬФА", "ALFA"]) or "1104" in card_mask:
        bank_name = "Альфа"
    elif "ВТБ" in upper_text or "VTB" in upper_text:
        bank_name = "ВТБ"
    elif "ОЗОН" in upper_text or "OZON" in upper_text:
        bank_name = "Озон"

    known_services = [
        (["YANDEX", "ЯНДЕКС", "ПЛЮС", "КИНОПОИСК"], "Яндекс Плюс", "Экосистемы", "https://plus.yandex.ru/my", "Я", "#EF4444"),
        (["IVI", "ИВИ"], "ИВИ Trial", "Кино и музыка", "https://www.ivi.ru/profile/subscriptions", "И", "#EA003D"),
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

    next_dt = datetime(2026, 11, 18) + timedelta(days=7 if is_trial else 30)
    next_date = next_dt.strftime("%Y-%m-%d")

    cur = db.cursor()
    cur.execute("""
        INSERT INTO subscriptions (
            user_id, name, category, price, card_name, connected_date, next_payment_date, billing_day,
            is_trial, trial_hours_left, inactive_days, is_active,
            cancel_deeplink, icon_code, color_hex
        ) VALUES (?, ?, ?, ?, ?, '2026-11-18', ?, ?, ?, ?, 0, 1, ?, ?, ?)
    """, (
        user_id, detected_name, category, price, f"{bank_name} {card_mask}", next_date, next_dt.day,
        1 if is_trial else 0, 72 if is_trial else None, deeplink, icon_code, color_hex,
    ))
    db.commit()

    return {
        "status": "parsed_and_added",
        "parsed_data": {
            "service_name": detected_name,
            "price_rub": price,
            "card": f"{bank_name} {card_mask}",
            "is_trial_detected": is_trial,
            "next_payment_date": next_date,
            "cancel_deeplink": deeplink,
        },
    }


# =====================================================================
# 5. КАРТЫ, ПРОФИЛЬ И НАСТРОЙКИ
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
    cur = db.cursor()
    cur.execute("UPDATE users SET is_premium = 1 WHERE id = ?", (user_id,))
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
