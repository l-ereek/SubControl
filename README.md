<div align="center">

<img src="assets/hero-banner.svg" alt="SubControl — контроль подписок" width="100%" />

<br/><br/>

[![Открыть веб-MVP](https://img.shields.io/badge/▶%20ОТКРЫТЬ%20MVP-00B87C?style=for-the-badge&logo=googlechrome&logoColor=white)](https://l-ereek.github.io/SubControl/)
[![Android APK](https://img.shields.io/badge/Android-APK%20CI%2FCD-0A6245?style=for-the-badge&logo=android&logoColor=white)](#-установка-на-android-и-iphone)
[![iPhone PWA](https://img.shields.io/badge/iPhone-PWA%20Ready-121824?style=for-the-badge&logo=apple&logoColor=white)](#-установка-на-android-и-iphone)
[![FastAPI](https://img.shields.io/badge/FastAPI-Python%203.11-157A5C?style=for-the-badge&logo=fastapi&logoColor=white)](#-быстрый-старт)
[![Docker](https://img.shields.io/badge/Docker-Compose-0F4C45?style=for-the-badge&logo=docker&logoColor=white)](#-быстрый-старт)

<br/>

**[Зачем это нужно](#-почему-subcontrol)** • **[Как работает](#-как-это-работает)** • **[Android & iPhone](#-установка-на-android-и-iphone)** • **[Фичи](#-главные-возможности)** • **[Запуск](#-быстрый-старт)** • **[Команда](#-команда-ошибка-2007)**

</div>

---

## 🎯 Почему SubControl?

> *Вам в два часа ночи приходит СМС от банка: «Списание 399 ₽ за онлайн-кинотеатр». Тот самый, который вы подключили три месяца назад «на недельку бесплатно»… и забыли.*

У студента или молодого специалиста в среднем **3–7 подписок**, разбросанных по разным картам и почтам. Мобильные банки видят только свои карты и сообщают о списании **постфактум**. По данным нашего опроса 50 человек, **80% уже теряли деньги на забытых подписках**.

**SubControl** работает как личный будильник для кошелька — собирает все регулярные траты и триалы в одном окне и предупреждает **заранее**, чтобы вы успели нажать «Отменить» раньше, чем сервис нажмёт «Списать».

---

## ⚡ Как это работает

<div align="center">
  <img src="assets/how-it-works.svg" alt="Пайплайн работы SubControl" width="100%" />
</div>

---

## ✨ Главные возможности

<table>
  <tr>
    <td width="50%" valign="top">
      <h3>📊 Живой дашборд и кольцо экономии</h3>
      <p>Показывает чек за текущий месяц, годовой прогноз трат, счётчик спасённых денег, срочные алерты по горящим триалам и контроль месячного лимита.</p>
    </td>
    <td width="50%" valign="top">
      <h3>📅 Плавный интерактивный календарь</h3>
      <p>Динамическая лента дат с неоновыми ветками списаний, просмотр по годам и месяцам, плавная выдвижная шторка (с закрытием свайпом вниз) и мгновенный переход на «Сегодня».</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h3>✏️ Полное редактирование подписок</h3>
      <p>Нажмите на любую активную подписку, чтобы изменить сумму, дату списания, карту, ссылку на отмену или статус пробного периода — календарь и пуши пересчитаются автоматически.</p>
    </td>
    <td width="50%" valign="top">
      <h3>🧩 Шаблоны в 2 клика и парсер СМС</h3>
      <p>Каталог популярных российских сервисов (<i>Яндекс Плюс, Telegram Premium, ВК Музыка, СберПрайм, МТС Premium, Иви</i>) + локальное распознавание банковских СМС.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h3>🔔 Push-напоминания заранее</h3>
      <p>Нативные локальные уведомления в Android APK и Web Notifications за <b>12–72 часа</b> до списания + отдельный таймер за 24 часа до окончания триала.</p>
    </td>
    <td width="50%" valign="top">
      <h3>🔐 Безопасная авторизация (v2.2)</h3>
      <p>Гостевой офлайн-режим, реальный вход через <b>Google Identity Services</b>, регистрация с <b>6-значным кодом через Gmail SMTP</b>, хэширование паролей <code>bcrypt</code> и защита API через <b>JWT</b>.</p>
    </td>
  </tr>
</table>

---

## 📱 Установка на Android и iPhone

SubControl работает на **Android**, **iPhone (iOS)** и в браузере ПК.

<details open>
<summary><b>🍎 Как установить на iPhone (за 15 секунд, без App Store)</b></summary>
<br/>

1. Откройте веб-версию **[SubControl](https://l-ereek.github.io/SubControl/)** в браузере **Safari** на iPhone.
2. Нажмите кнопку **«Поделиться»** (`⎋` — квадрат со стрелкой вверх внизу экрана).
3. Прокрутите меню вниз и выберите **«На экран „Домой“»**.
4. Нажмите **«Добавить»** — иконка SubControl появится на рабочем столе, а приложение будет запускаться в полноэкранном режиме с анимированным splash-экраном, зафиксированными верхними плашками и офлайн-доступом.

> Внутри проекта также подготовлена конфигурация **Capacitor iOS** (`capacitor.config.json` + `@capacitor/ios` в `package.json`) для сборки нативного iOS-проекта через Xcode (`npm run cap:add:ios && npm run cap:sync:ios`).

</details>

<details>
<summary><b>🤖 Как скачать и установить Android APK</b></summary>
<br/>

При каждом обновлении ветки `main` воркфлоу GitHub Actions (`.github/workflows/build-apk.yml`) автоматически собирает свежий `SubControl-MVP.apk`:

1. Перейдите во вкладку **[Actions](https://github.com/l-ereek/SubControl/actions)**.
2. Откройте последнюю успешную сборку **Build SubControl Android APK**.
3. Скачайте архив **`SubControl-MVP-APK`** из блока **Artifacts**, распакуйте и установите `.apk` на смартфон.

</details>

<details>
<summary><b>🔐 Как включить реальный вход через Google и коды на Gmail</b></summary>
<br/>

1. Скопируйте `.env.example` в `.env` в корне проекта (`.env` уже добавлен в `.gitignore`).
2. **Gmail SMTP:** включите двухэтапную аутентификацию в Google-аккаунте → создайте 16-значный **Пароль приложения** → впишите его в `SMTP_PASSWORD` и свою почту в `SMTP_USER`.
3. **Google Sign-In:** создайте Web OAuth Client ID в Google Cloud Console, добавьте `http://localhost:8000` в *Authorized JavaScript origins* и впишите ключ в `GOOGLE_CLIENT_ID`.
4. Перезапустите бэкенд и откройте `http://localhost:8000` — на экране входа автоматически появится официальная кнопка Google и двухшаговая регистрация с кодом на почту.

</details>

---

## 🛠 Стек технологий

| Слой | Технологии и инструменты |
| :--- | :--- |
| **Frontend & PWA** | HTML5, CSS3 (Glassmorphism + Spring Animations), Vanilla JS, Service Worker (`sw.js`), Web Manifest |
| **Mobile** | Capacitor 6 (`@capacitor/android`, `@capacitor/ios`, `@capacitor/local-notifications`), Apple PWA |
| **Backend** | Python 3.11, FastAPI, Pydantic v2, Uvicorn |
| **Безопасность** | `bcrypt` (хэш паролей), `PyJWT` (Bearer Auth), `google-auth` (ID Token), Gmail SMTP (SSL/TLS), строгий CORS |
| **Хранение данных** | SQLite (`subcontrol_mvp.db`) + `localStorage` для автономного режима |
| **DevOps & CI/CD** | Docker, Docker Compose, GitHub Actions (автосборка APK) |

---

## 📂 Структура проекта

```text
SubControl/
├── .github/workflows/
│   └── build-apk.yml              # Автосборка Android APK в GitHub Actions
├── assets/
│   ├── hero-banner.svg            # Анимированный SVG-баннер для README
│   ├── how-it-works.svg           # Анимированная схема работы сервиса
│   ├── icon-only.jpg              # Фирменная иконка для Android/iOS
│   ├── icon-foreground.jpg        # Передний слой адаптивной иконки
│   ├── icon-background.png        # Фон адаптивной иконки
│   ├── splash.jpg                 # Сплэш-экран (светлый)
│   └── splash-dark.jpg            # Сплэш-экран (тёмный)
├── www/
│   ├── icons/
│   │   ├── apple-touch-icon.png   # Иконка 180×180 для iPhone Home Screen
│   │   ├── icon-192.png           # Иконка PWA 192×192
│   │   ├── icon-512.png           # Иконка PWA 512×512
│   │   └── icon-1024.jpg          # Исходник высокого разрешения
│   ├── index.html                 # 6 экранов + анимированный splash + модалки
│   ├── style.css                  # Тёмная тема, sticky-шапки, плавные анимации, iOS safe-area
│   ├── script.js                  # Логика, календарь, СМС-парсер, пуши, JWT & Google Auth
│   ├── manifest.json              # Манифест PWA (Android + iPhone)
│   └── sw.js                      # Service Worker (офлайн-кеш)
├── subcontrol_mvp_backend.py      # FastAPI-сервер (JWT, bcrypt, Gmail SMTP, Google OAuth)
├── capacitor.config.json          # Конфигурация Capacitor (Android + iOS)
├── package.json                   # Зависимости и скрипты мобильных сборок
├── requirements.txt               # Python-зависимости
├── .env.example                   # Шаблон переменных окружения
├── Dockerfile & docker-compose.yml
└── README.md
```

---

## 🚀 Быстрый старт

### Вариант 1 — Python (локально, рекомендуется для теста Google и Gmail)

```bash
git clone https://github.com/l-ereek/SubControl.git
cd SubControl
pip install -r requirements.txt
cp .env.example .env
uvicorn subcontrol_mvp_backend:app --reload --port 8000
```

Откройте `http://localhost:8000` (интерактивная документация Swagger API — `http://localhost:8000/docs`).

### Вариант 2 — Docker Compose

```bash
git clone https://github.com/l-ereek/SubControl.git
cd SubControl
cp .env.example .env
docker compose up --build
```

---

## 🗺 Дорожная карта (Roadmap)

```text
Прогресс MVP: [██████████████████░░░░░░] 75%
```

- [x] Исследование ЦА и подтверждение гипотезы (опрос 50 респондентов: 80% теряли деньги, 76% заинтересованы)
- [x] Веб-приложение MVP с календарём, шаблонами, парсером СМС и редактированием подписок
- [x] Автосборка Android APK (Capacitor + GitHub Actions) и установка на iPhone (Apple PWA + Capacitor iOS)
- [x] Безопасность бэкенда: `bcrypt`, JWT Bearer Auth, Google Sign-In и 6-значные коды через Gmail SMTP
- [ ] Пилотный запуск среди студентов ДГТУ (Январь — Февраль 2027)
- [ ] Мягкий релиз в RuStore / Google Play и интеграция с банками по Open API (Март — Июнь 2027)

---

## 👥 Команда «Ошибка 2007»

Проект разработан в рамках дисциплины **«Техническое предпринимательство»** в **ДГТУ** (группа ВПР22, г. Ростов-на-Дону, 2026).

| Участник | Роль в команде |
| :--- | :--- |
| **Работнова Ольга** | Тимлид, разработчик (Frontend, Backend, Android/iOS сборка) |
| **Буряк Виктория** | Продакт-менеджер |
| **Жукова Дарья** | Аналитик данных |

*Преподаватель: Рудакова О.Ю.*

---

<div align="center">
  <img src="assets/icon-only.jpg" alt="SubControl" width="52" style="border-radius:12px;" /><br/>
  <sub><b>SubControl</b> — сделано с заботой о студенческой стипендии 💚</sub>
</div>
