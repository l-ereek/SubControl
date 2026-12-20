const STORAGE_KEY = "subcontrol_state_v5";
const NOTIFIED_LOG_KEY = "subcontrol_notified_days_v1";

const IS_NATIVE_APP = Boolean(
  (window.Capacitor && typeof window.Capacitor.isNativePlatform === "function" && window.Capacitor.isNativePlatform()) ||
  window.location.protocol === "capacitor:" ||
  window.location.protocol === "file:"
);

// В APK работаем 100% локально на телефоне; в браузере (если запущен Python/Docker) пробуем текущий origin.
const API_BASE = IS_NATIVE_APP ? "" : window.location.origin;

const IS_IOS = /iPad|iPhone|iPod/.test(navigator.userAgent) ||
  (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
const IS_STANDALONE_PWA = Boolean(
  window.matchMedia("(display-mode: standalone)").matches ||
  window.navigator.standalone === true
);
const IOS_BANNER_DISMISSED_KEY = "subcontrol_ios_banner_dismissed_v1";
let deferredInstallPrompt = null;

let isBackendOnline = false;
let authConfig = {
  backendReachable: false,
  google_client_id: "",
  google_oauth_enabled: false,
  allow_dev_google_link: false,
  smtp_configured: false,
  code_resend_cooldown_sec: 60
};
let googleGsiInitialized = false;
let regResendInterval = null;

const MONTH_NAMES = [
  "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
  "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь"
];

const MONTH_GENITIVE = [
  "января", "февраля", "марта", "апреля", "мая", "июня",
  "июля", "августа", "сентября", "октября", "ноября", "декабря"
];

const MONTH_PREP = [
  "январе", "феврале", "марте", "апреле", "мае", "июне",
  "июле", "августе", "сентябре", "октябре", "ноябре", "декабре"
];

// ==========================================================
// ДИНАМИЧЕСКАЯ ДАТА (реальное время устройства)
// ==========================================================
function pad2(n) {
  return String(n).padStart(2, "0");
}

function makeIso(year, monthIdx, day) {
  return `${year}-${pad2(monthIdx + 1)}-${pad2(day)}`;
}

function parseIso(iso) {
  const [y, m, d] = String(iso || "").split("-").map(Number);
  if (!y || !m || !d) {
    const now = new Date();
    return { year: now.getFullYear(), monthIdx: now.getMonth(), day: now.getDate() };
  }
  return { year: y, monthIdx: m - 1, day: d };
}

function getTodayIso() {
  const now = new Date();
  return makeIso(now.getFullYear(), now.getMonth(), now.getDate());
}

function daysInMonth(year, monthIdx) {
  return new Date(year, monthIdx + 1, 0).getDate();
}

function addDaysIso(iso, days) {
  const { year, monthIdx, day } = parseIso(iso);
  const dt = new Date(year, monthIdx, day + days);
  return makeIso(dt.getFullYear(), dt.getMonth(), dt.getDate());
}

function addOneMonthIso(iso) {
  const { year, monthIdx, day } = parseIso(iso);
  const nextMonthIndex = monthIdx + 1;
  const targetYear = year + Math.floor(nextMonthIndex / 12);
  const targetMonth = nextMonthIndex % 12;
  const maxDay = daysInMonth(targetYear, targetMonth);
  return makeIso(targetYear, targetMonth, Math.min(day, maxDay));
}

function computeInitials(name) {
  const parts = String(name || "").trim().split(/\s+/).filter(Boolean);
  if (!parts.length) return "Г";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return (parts[0][0] + parts[1][0]).toUpperCase();
}

// ==========================================================
// ЧИСТОЕ НАЧАЛЬНОЕ СОСТОЯНИЕ (без демо-подписок и фейковых цифр)
// ==========================================================
function createFreshState() {
  return {
    hasOnboarded: false,
    authMode: "guest", // "guest" | "google" | "email"
    authToken: "",
    user: {
      id: 1,
      email: "",
      phone: "",
      full_name: "Гость",
      initials: "Г",
      avatar_color: "#0E6A5A",
      avatar_photo: "",
      google_linked: false,
      google_email: ""
    },
    savedMonth: 0,
    savedYear: 0,
    isPremium: false,
    settings: {
      push_enabled: true,
      trial_timer_enabled: true,
      limit_control_enabled: true,
      notify_hours_before: 48,
      monthly_limit_rub: 3000
    },
    cards: [],
    subscriptions: [],
    history: []
  };
}

function loadState() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === "object") {
        const fresh = createFreshState();
        return {
          ...fresh,
          ...parsed,
          user: { ...fresh.user, ...(parsed.user || {}) },
          settings: { ...fresh.settings, ...(parsed.settings || {}) },
          cards: Array.isArray(parsed.cards) ? parsed.cards : [],
          subscriptions: Array.isArray(parsed.subscriptions) ? parsed.subscriptions : [],
          history: Array.isArray(parsed.history) ? parsed.history : []
        };
      }
    }
  } catch (e) {}
  return createFreshState();
}

function saveState() {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(localState));
  } catch (e) {}
}

async function apiFetch(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (localState.authToken) {
    headers["Authorization"] = `Bearer ${localState.authToken}`;
  }
  if (options.body && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }

  const res = await fetch(`${API_BASE}${path}`, { ...options, headers });
  if (res.status === 401 && localState.authToken) {
    localState.authToken = "";
    saveState();
  }
  return res;
}

let localState = loadState();
let lastKnownTodayIso = getTodayIso();
let selectedDateIso = lastKnownTodayIso;
let viewYear = parseIso(lastKnownTodayIso).year;
let viewMonth = parseIso(lastKnownTodayIso).monthIdx;
let modalYear = viewYear;

const COL_W = 48;
const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;

function hapticImpact() {
  if (tg && tg.HapticFeedback) {
    try { tg.HapticFeedback.impactOccurred("light"); } catch (e) {}
  }
}

function getBillingDay(sub) {
  if (sub.billing_day) return Number(sub.billing_day);
  if (sub.next_payment_date) {
    return parseIso(sub.next_payment_date).day;
  }
  return parseIso(getTodayIso()).day;
}

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

let toastTimer = null;
function showToast(msg, linkUrl = null) {
  const box = document.getElementById("toastBox");
  const txt = document.getElementById("toastText");
  const lnk = document.getElementById("toastLink");
  if (!box || !txt) return;

  txt.innerText = msg;
  if (lnk) {
    if (linkUrl && linkUrl !== "#profile") {
      lnk.href = linkUrl;
      lnk.style.display = "inline";
    } else {
      lnk.style.display = "none";
    }
  }
  box.classList.add("show");
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => box.classList.remove("show"), 4200);
}

// Автообновление, если наступил новый день
function checkDateRollover() {
  const currentToday = getTodayIso();
  const timeEl = document.getElementById("statusBarTime");
  if (timeEl) {
    const now = new Date();
    timeEl.innerText = `${pad2(now.getHours())}:${pad2(now.getMinutes())}`;
  }
  if (currentToday !== lastKnownTodayIso) {
    const wasOnOldToday = selectedDateIso === lastKnownTodayIso;
    lastKnownTodayIso = currentToday;
    if (wasOnOldToday) {
      const p = parseIso(currentToday);
      selectedDateIso = currentToday;
      viewYear = p.year;
      viewMonth = p.monthIdx;
      modalYear = p.year;
    }
    renderFromLocalState();
    rescheduleAllNotifications(false);
  }
}

// ==========================================================
// НАВИГАЦИЯ
// ==========================================================
function resetShellScroll() {
  try { window.scrollTo(0, 0); } catch (e) {}
  if (document.documentElement) document.documentElement.scrollTop = 0;
  if (document.body) document.body.scrollTop = 0;
  const frame = document.querySelector(".phone-frame");
  if (frame) frame.scrollTop = 0;
  document.querySelectorAll(".tg-cal-overlay").forEach(ov => {
    ov.scrollTop = 0;
  });
}

function switchTab(screenId, navIndex) {
  resetShellScroll();
  document.querySelectorAll(".screen").forEach(s => s.classList.remove("active"));
  const target = document.getElementById(screenId);
  if (target) {
    target.classList.add("active");
    target.scrollTop = 0;
  }

  const nav = document.getElementById("bottomNav");
  if (nav) nav.style.display = "flex";

  document.querySelectorAll(".nav-item").forEach((btn, idx) => {
    btn.classList.toggle("active", idx === navIndex);
  });

  hapticImpact();
  checkDateRollover();
  refreshData();

  if (screenId === "screen-calendar") {
    requestAnimationFrame(() => scrollRibbonToDate(selectedDateIso, false));
  }
}

function openAuthScreen(screenId) {
  document.querySelectorAll(".screen").forEach(s => s.classList.remove("active"));
  const target = document.getElementById(screenId);
  if (target) target.classList.add("active");

  const nav = document.getElementById("bottomNav");
  if (nav) nav.style.display = "none";

  if (screenId === "screen-register") {
    backToRegStep1();
  }
  if (screenId === "screen-login") {
    renderGoogleSignInButtons();
  }
}

// ==========================================================
// ГОСТЕВОЙ ВХОД И ПРИВЯЗКА GOOGLE-АККАУНТА
// ==========================================================
function enterAsGuest() {
  localState.hasOnboarded = true;
  if (!localState.user.google_linked) {
    localState.authMode = "guest";
  }
  saveState();
  hapticImpact();
  showToast("Гостевой режим • данные сохраняются локально на устройстве");
  switchTab("screen-home", 0);
}

let googleModalContext = "link"; // "login" | "link"

function buildGuestStateSnapshot() {
  return {
    savedMonth: localState.savedMonth,
    savedYear: localState.savedYear,
    isPremium: localState.isPremium,
    settings: localState.settings,
    cards: localState.cards,
    subscriptions: localState.subscriptions,
    history: localState.history
  };
}

async function loadAuthConfig() {
  if (IS_NATIVE_APP || !API_BASE) return;
  try {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 1800);
    const res = await fetch(`${API_BASE}/api/auth/config`, { signal: controller.signal });
    clearTimeout(timer);
    if (!res.ok) return;
    const cfg = await res.json();
    authConfig = {
      ...authConfig,
      ...cfg,
      backendReachable: true
    };
    initGoogleIdentityServices();
  } catch (e) {
    authConfig.backendReachable = false;
  }
}

function initGoogleIdentityServices(attempt = 0) {
  if (!authConfig.google_oauth_enabled || !authConfig.google_client_id || IS_NATIVE_APP) {
    return;
  }
  if (!window.google || !window.google.accounts || !window.google.accounts.id) {
    if (attempt < 20) {
      setTimeout(() => initGoogleIdentityServices(attempt + 1), 250);
    }
    return;
  }
  if (!googleGsiInitialized) {
    window.google.accounts.id.initialize({
      client_id: authConfig.google_client_id,
      callback: handleGoogleCredentialResponse,
      auto_select: false,
      cancel_on_tap_outside: true
    });
    googleGsiInitialized = true;
  }
  renderGoogleSignInButtons();
}

function renderGoogleSignInButtons() {
  const loginSlot = document.getElementById("googleLoginRealBtn");
  const loginFallback = document.getElementById("googleLoginFallbackBtn");
  const modalRealWrap = document.getElementById("googleModalRealWrap");
  const modalSlot = document.getElementById("googleModalRealBtn");
  const modalDevForm = document.getElementById("googleModalDevForm");
  const modalHint = document.getElementById("googleModalStatusHint");

  if (googleGsiInitialized && authConfig.google_oauth_enabled) {
    if (loginSlot) {
      loginSlot.style.display = "flex";
      loginSlot.innerHTML = "";
      window.google.accounts.id.renderButton(loginSlot, {
        theme: "outline",
        size: "large",
        shape: "pill",
        text: "signin_with",
        locale: "ru",
        width: 316
      });
    }
    if (loginFallback) loginFallback.style.display = "none";

    if (modalRealWrap && modalSlot) {
      modalRealWrap.style.display = "block";
      modalSlot.innerHTML = "";
      window.google.accounts.id.renderButton(modalSlot, {
        theme: "filled_black",
        size: "large",
        shape: "pill",
        text: "continue_with",
        locale: "ru",
        width: 320
      });
    }
    if (modalDevForm) modalDevForm.style.display = "none";
    if (modalHint) modalHint.style.display = "none";
  } else {
    if (loginSlot) loginSlot.style.display = "none";
    if (loginFallback) loginFallback.style.display = "flex";
    if (modalRealWrap) modalRealWrap.style.display = "none";

    if (modalHint && modalDevForm) {
      if (authConfig.backendReachable && !authConfig.google_oauth_enabled) {
        modalHint.style.display = "block";
        modalHint.innerHTML = authConfig.allow_dev_google_link
          ? "Сейчас включён локальный тестовый режим Google. Чтобы открыть настоящее окно входа Google, укажите <b>GOOGLE_CLIENT_ID</b> в файле <code>.env</code>."
          : "Настоящий вход через Google ещё не настроен: добавьте <b>GOOGLE_CLIENT_ID</b> из Google Cloud Console в файл <code>.env</code> и перезапустите сервер.";
        modalDevForm.style.display = authConfig.allow_dev_google_link ? "block" : "none";
      } else {
        modalHint.style.display = "block";
        modalHint.innerHTML = "Сервер Python недоступен. Для настоящего входа через Google запустите бэкенд (<code>uvicorn subcontrol_mvp_backend:app --port 8000</code>) и откройте <code>http://localhost:8000</code>.";
        modalDevForm.style.display = "none";
      }
    }
  }
}

async function handleGoogleCredentialResponse(response) {
  if (!response || !response.credential) {
    showToast("Google не вернул токен авторизации");
    return;
  }

  try {
    const res = await apiFetch("/api/auth/link-google", {
      method: "POST",
      body: JSON.stringify({
        id_token: response.credential,
        state_snapshot: buildGuestStateSnapshot()
      })
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      showToast(data.detail || "Не удалось войти через Google");
      return;
    }

    localState.hasOnboarded = true;
    localState.authMode = "google";
    if (data.access_token) {
      localState.authToken = data.access_token;
    }
    if (data.user) {
      localState.user = { ...localState.user, ...data.user };
    }
    saveState();

    closeGoogleLinkModal();
    applyProfileAndSettingsUI();

    const emailLabel = localState.user.google_email || localState.user.email || "Google";
    showToast(`Вход через Google выполнен (${emailLabel})!`);

    const loginActive = document.getElementById("screen-login")?.classList.contains("active");
    if (loginActive || googleModalContext === "login") {
      switchTab("screen-home", 0);
    } else {
      await refreshData();
    }
  } catch (e) {
    showToast("Ошибка соединения с сервером при входе через Google");
  }
}

function openGoogleLinkModal(context = "link") {
  googleModalContext = context;
  const modal = document.getElementById("googleLinkModal");
  if (!modal) return;
  const titleEl = document.getElementById("googleModalTitle");
  const emailInp = document.getElementById("googleEmailInput");
  const nameInp = document.getElementById("googleNameInput");

  if (titleEl) {
    titleEl.innerText = context === "login" ? "Вход через Google" : "Привязать Google-аккаунт";
  }
  if (emailInp) emailInp.value = localState.user.google_email || localState.user.email || "";
  if (nameInp) nameInp.value = localState.user.full_name === "Гость" ? "" : (localState.user.full_name || "");

  renderGoogleSignInButtons();
  modal.classList.add("open");
  hapticImpact();
}

function closeGoogleLinkModal() {
  const modal = document.getElementById("googleLinkModal");
  if (modal) modal.classList.remove("open");
}

async function submitGoogleLink() {
  const email = (document.getElementById("googleEmailInput")?.value || "").trim().toLowerCase();
  const rawName = (document.getElementById("googleNameInput")?.value || "").trim();

  if (!email || !email.includes("@")) {
    showToast("Введите корректный Google Email");
    return;
  }

  const displayName = rawName || (localState.user.full_name !== "Гость" ? localState.user.full_name : email.split("@")[0]);

  if (!API_BASE || IS_NATIVE_APP || !authConfig.backendReachable) {
    showToast("Для привязки аккаунта запустите Python-сервер");
    return;
  }

  try {
    const res = await apiFetch("/api/auth/link-google", {
      method: "POST",
      body: JSON.stringify({
        google_email: email,
        full_name: displayName,
        state_snapshot: buildGuestStateSnapshot()
      })
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      showToast(data.detail || "Не удалось привязать Google-аккаунт");
      return;
    }

    localState.hasOnboarded = true;
    localState.authMode = "google";
    if (data.access_token) {
      localState.authToken = data.access_token;
    }
    if (data.user) {
      localState.user = { ...localState.user, ...data.user };
    }
    saveState();

    closeGoogleLinkModal();
    applyProfileAndSettingsUI();
    showToast(`Google-аккаунт ${email} привязан! Данные сохранены.`);

    if (googleModalContext === "login") {
      switchTab("screen-home", 0);
    } else {
      await refreshData();
    }
  } catch (e) {
    showToast("Не удалось связаться с сервером");
  }
}

function unlinkGoogleAccount() {
  localState.authMode = "guest";
  localState.authToken = "";
  localState.user.google_linked = false;
  localState.user.google_email = "";
  saveState();
  applyProfileAndSettingsUI();
  showToast("Google-аккаунт отвязан. Данные остались локально на устройстве.");
}

function renderGoogleLinkCard() {
  const box = document.getElementById("googleLinkCard");
  if (!box) return;

  if (localState.user.google_linked && localState.user.google_email) {
    box.innerHTML = `
      <div class="google-link-info">
        <div class="google-link-title">Google привязан</div>
        <div class="google-link-desc">${escapeHtml(localState.user.google_email)}</div>
      </div>
      <button type="button" class="google-link-action linked" onclick="unlinkGoogleAccount()">Отвязать</button>
    `;
  } else {
    box.innerHTML = `
      <div class="google-link-info">
        <div class="google-link-title">Гостевой режим</div>
        <div class="google-link-desc">Привяжите Google для резервной копии</div>
      </div>
      <button type="button" class="google-link-action" onclick="openGoogleLinkModal('link')">Привязать</button>
    `;
  }
}

// ==========================================================
// РЕДАКТИРОВАНИЕ ЛОКАЛЬНОГО ПРОФИЛЯ
// ==========================================================
let draftAvatarColor = "#0E6A5A";
let draftAvatarPhoto = "";

function openEditProfileModal() {
  const modal = document.getElementById("editProfileModal");
  if (!modal) return;

  draftAvatarColor = localState.user.avatar_color || "#0E6A5A";
  draftAvatarPhoto = localState.user.avatar_photo || "";

  const nameInp = document.getElementById("editProfileNameInput");
  const emailInp = document.getElementById("editProfileEmailInput");
  const phoneInp = document.getElementById("editProfilePhoneInput");
  if (nameInp) nameInp.value = localState.user.full_name || "";
  if (emailInp) emailInp.value = localState.user.email || "";
  if (phoneInp) phoneInp.value = localState.user.phone || "";

  updateEditAvatarPreview();
  modal.classList.add("open");
  hapticImpact();
}

function closeEditProfileModal() {
  const modal = document.getElementById("editProfileModal");
  if (modal) modal.classList.remove("open");
}

function selectAvatarColor(colorHex) {
  draftAvatarColor = colorHex;
  draftAvatarPhoto = "";
  updateEditAvatarPreview();
  hapticImpact();
}

function handleProfilePhotoUpload(input) {
  const file = input && input.files ? input.files[0] : null;
  if (!file) return;

  const reader = new FileReader();
  reader.onload = (e) => {
    const img = new Image();
    img.onload = () => {
      const size = 200;
      const canvas = document.createElement("canvas");
      canvas.width = size;
      canvas.height = size;
      const ctx = canvas.getContext("2d");
      const minSide = Math.min(img.width, img.height);
      const sx = (img.width - minSide) / 2;
      const sy = (img.height - minSide) / 2;
      ctx.drawImage(img, sx, sy, minSide, minSide, 0, 0, size, size);
      draftAvatarPhoto = canvas.toDataURL("image/jpeg", 0.78);
      updateEditAvatarPreview();
    };
    img.src = e.target.result;
  };
  reader.readAsDataURL(file);
  input.value = "";
}

function removeProfilePhoto() {
  draftAvatarPhoto = "";
  updateEditAvatarPreview();
}

function updateEditAvatarPreview() {
  const preview = document.getElementById("editAvatarPreview");
  const removeBtn = document.getElementById("removePhotoBtn");
  const nameVal = (document.getElementById("editProfileNameInput")?.value || localState.user.full_name || "Гость").trim();

  if (preview) {
    if (draftAvatarPhoto) {
      preview.style.backgroundImage = `url(${draftAvatarPhoto})`;
      preview.style.backgroundColor = "transparent";
      preview.innerText = "";
    } else {
      preview.style.backgroundImage = "none";
      preview.style.backgroundColor = draftAvatarColor;
      preview.innerText = computeInitials(nameVal);
    }
  }
  if (removeBtn) {
    removeBtn.style.display = draftAvatarPhoto ? "inline-block" : "none";
  }

  document.querySelectorAll("#avatarColorSwatches .color-swatch").forEach(btn => {
    btn.classList.toggle("active", !draftAvatarPhoto && btn.dataset.color === draftAvatarColor);
  });
}

async function submitEditProfile() {
  const nameVal = (document.getElementById("editProfileNameInput")?.value || "").trim() || "Гость";
  const emailVal = (document.getElementById("editProfileEmailInput")?.value || "").trim();
  const phoneVal = (document.getElementById("editProfilePhoneInput")?.value || "").trim();

  localState.user.full_name = nameVal;
  localState.user.initials = computeInitials(nameVal);
  localState.user.email = emailVal;
  localState.user.phone = phoneVal;
  localState.user.avatar_color = draftAvatarColor;
  localState.user.avatar_photo = draftAvatarPhoto;

  saveState();
  applyProfileAndSettingsUI();
  closeEditProfileModal();
  showToast("Профиль обновлён");

  if (isBackendOnline && API_BASE) {
    apiFetch("/api/profile", {
      method: "PATCH",
      body: JSON.stringify({
        full_name: nameVal,
        email: emailVal,
        phone: phoneVal,
        avatar_color: draftAvatarColor
      })
    }).catch(() => {});
  }
}

function resetAllLocalData() {
  if (!confirm("Удалить все локальные подписки, карты и настройки на этом устройстве?")) return;
  localStorage.removeItem(STORAGE_KEY);
  localStorage.removeItem(NOTIFIED_LOG_KEY);
  localState = createFreshState();
  localState.hasOnboarded = true;
  saveState();
  closeEditProfileModal();
  applyProfileAndSettingsUI();
  renderProfileCards();
  renderFromLocalState();
  rescheduleAllNotifications(false);
  showToast("Локальные данные очищены");
}

// ==========================================================
// ПУШ-УВЕДОМЛЕНИЯ О СПИСАНИЯХ (Android Capacitor + Web API)
// ==========================================================
function getLocalNotificationsPlugin() {
  return window.Capacitor && window.Capacitor.Plugins && window.Capacitor.Plugins.LocalNotifications
    ? window.Capacitor.Plugins.LocalNotifications
    : null;
}

function hashIdToInt(val) {
  const str = String(val);
  let hash = 0;
  for (let i = 0; i < str.length; i++) {
    hash = ((hash << 5) - hash) + str.charCodeAt(i);
    hash |= 0;
  }
  return (Math.abs(hash) % 200000000) + 1000;
}

async function ensurePushPermission() {
  const localNotif = getLocalNotificationsPlugin();
  if (localNotif) {
    try {
      const check = await localNotif.checkPermissions();
      let status = check.display;
      if (status !== "granted") {
        const req = await localNotif.requestPermissions();
        status = req.display;
      }
      if (status === "granted" && typeof localNotif.createChannel === "function") {
        await localNotif.createChannel({
          id: "subcontrol_reminders",
          name: "Напоминания о списаниях",
          description: "Уведомления SubControl перед списанием подписок и окончанием триалов",
          importance: 4,
          visibility: 1,
          vibration: true
        }).catch(() => {});
      }
      return status === "granted";
    } catch (e) {
      return false;
    }
  }

  if ("Notification" in window) {
    if (Notification.permission === "granted") return true;
    if (Notification.permission !== "denied") {
      try {
        const res = await Notification.requestPermission();
        return res === "granted";
      } catch (e) {
        return false;
      }
    }
  }
  return false;
}

function getNextBillingDateTime(sub) {
  const todayIso = getTodayIso();
  const billingDay = getBillingDay(sub);
  let targetIso = sub.next_payment_date || todayIso;

  // Если дата списания уже в прошлом, переносим расчёт на ближайший будущий цикл
  if (targetIso < todayIso) {
    const t = parseIso(todayIso);
    const maxThis = daysInMonth(t.year, t.monthIdx);
    const candThis = makeIso(t.year, t.monthIdx, Math.min(billingDay, maxThis));
    targetIso = candThis >= todayIso ? candThis : addOneMonthIso(candThis);
  }

  const p = parseIso(targetIso);
  return { iso: targetIso, date: new Date(p.year, p.monthIdx, p.day, 10, 0, 0) };
}

async function rescheduleAllNotifications(showFeedback = false) {
  const localNotif = getLocalNotificationsPlugin();
  const pushOn = localState.settings?.push_enabled !== false;
  const trialOn = localState.settings?.trial_timer_enabled !== false;
  const hoursBefore = Number(localState.settings?.notify_hours_before || 48);

  if (localNotif) {
    try {
      const pending = await localNotif.getPending();
      if (pending && Array.isArray(pending.notifications) && pending.notifications.length) {
        await localNotif.cancel({ notifications: pending.notifications.map(n => ({ id: n.id })) });
      }
    } catch (e) {}

    if (!pushOn || !localState.subscriptions.length) return;

    const granted = await ensurePushPermission();
    if (!granted) return;

    const nowMs = Date.now();
    const toSchedule = [];

    localState.subscriptions.forEach(sub => {
      const { iso, date: billingDt } = getNextBillingDateTime(sub);
      let fireMs = billingDt.getTime() - hoursBefore * 3600 * 1000;

      // Если до списания осталось меньше hoursBefore, но списание ещё впереди — напомним через 15 секунд
      if (fireMs <= nowMs && billingDt.getTime() > nowMs) {
        fireMs = nowMs + 15000;
      }

      if (fireMs > nowMs) {
        toSchedule.push({
          id: hashIdToInt(`bill-${sub.id}-${iso}`),
          title: sub.is_trial ? `Заканчивается триал: ${sub.name}` : `Скоро списание: ${sub.name}`,
          body: `${sub.price} ₽ спишется ${formatDateShort(iso)} (${sub.card_name || "Без карты"}). Откройте SubControl, чтобы проверить или отменить.`,
          schedule: { at: new Date(fireMs), allowWhileIdle: true },
          channelId: "subcontrol_reminders",
          extra: { subId: sub.id }
        });
      }

      // Дополнительное напоминание за 24 ч для триалов
      if (sub.is_trial && trialOn && hoursBefore !== 24) {
        const trialFireMs = billingDt.getTime() - 24 * 3600 * 1000;
        if (trialFireMs > nowMs) {
          toSchedule.push({
            id: hashIdToInt(`trial-${sub.id}-${iso}`),
            title: `Срочно: триал ${sub.name} заканчивается завтра`,
            body: `Через 24 ч спишется ${sub.price} ₽. Успейте отменить, если сервис не нужен!`,
            schedule: { at: new Date(trialFireMs), allowWhileIdle: true },
            channelId: "subcontrol_reminders",
            extra: { subId: sub.id }
          });
        }
      }
    });

    if (toSchedule.length) {
      try {
        await localNotif.schedule({ notifications: toSchedule });
        if (showFeedback) {
          showToast(`Запланировано напоминаний: ${toSchedule.length}`);
        }
      } catch (e) {}
    }
    return;
  }

  // Веб / PWA fallback: проверяем ближайшие списания в окне notify_hours_before
  if (!pushOn || !("Notification" in window) || Notification.permission !== "granted") return;

  let notifiedMap = {};
  try {
    notifiedMap = JSON.parse(localStorage.getItem(NOTIFIED_LOG_KEY) || "{}");
  } catch (e) {}

  const nowMs = Date.now();
  const todayIso = getTodayIso();

  localState.subscriptions.forEach(sub => {
    const { iso, date: billingDt } = getNextBillingDateTime(sub);
    const diffHours = (billingDt.getTime() - nowMs) / (3600 * 1000);
    const logKey = `${sub.id}|${iso}|${todayIso}`;

    if (diffHours >= -12 && diffHours <= hoursBefore && !notifiedMap[logKey]) {
      notifiedMap[logKey] = true;
      try {
        new Notification(sub.is_trial ? `Триал заканчивается: ${sub.name}` : `Скоро списание: ${sub.name}`, {
          body: `${sub.price} ₽ спишется ${formatDateShort(iso)} (${sub.card_name || "Без карты"})`,
          icon: "icons/icon-192.png"
        });
      } catch (e) {}
    }
  });

  try {
    localStorage.setItem(NOTIFIED_LOG_KEY, JSON.stringify(notifiedMap));
  } catch (e) {}
}

async function sendTestPushNotification() {
  const granted = await ensurePushPermission();
  const hours = localState.settings?.notify_hours_before || 48;
  const nextSub = localState.subscriptions[0];
  const bodyText = nextSub
    ? `Напоминание: «${nextSub.name}» (${nextSub.price} ₽) — ${formatDateShort(nextSub.next_payment_date)}. Пуши работают!`
    : `Уведомления работают! Будем предупреждать за ${hours} ч до каждого списания.`;

  const localNotif = getLocalNotificationsPlugin();
  if (localNotif && granted) {
    try {
      await localNotif.schedule({
        notifications: [{
          id: Math.floor(Date.now() % 1000000),
          title: "SubControl: напоминание о списании",
          body: bodyText,
          schedule: { at: new Date(Date.now() + 3000), allowWhileIdle: true },
          channelId: "subcontrol_reminders"
        }]
      });
      showToast("Тестовое пуш-уведомление придёт через 3 секунды!");
      return;
    } catch (e) {}
  }

  if ("Notification" in window && granted) {
    setTimeout(() => {
      try {
        new Notification("SubControl: напоминание о списании", {
          body: bodyText,
          icon: "icons/icon-192.png"
        });
      } catch (e) {}
    }, 1500);
    showToast("Тестовое уведомление отправлено!");
  } else {
    showToast("Разрешите уведомления в настройках телефона/браузера");
  }
}

// ==========================================================
// КАЛЕНДАРЬ (полностью динамический)
// ==========================================================
function getEventsForMonth(year, monthIdx) {
  const todayIso = getTodayIso();
  const maxDay = daysInMonth(year, monthIdx);
  const events = [];
  const seenKeys = new Set();
  const prefix = `${year}-${pad2(monthIdx + 1)}-`;

  (localState.history || []).forEach(h => {
    if (h.date && h.date.startsWith(prefix)) {
      const key = `${h.date}|${h.name}`;
      if (!seenKeys.has(key)) {
        seenKeys.add(key);
        events.push({
          id: h.id,
          name: h.name,
          price: h.price,
          card_name: h.card_name || "Без карты",
          date: h.date,
          is_past: h.date < todayIso,
          is_trial: false
        });
      }
    }
  });

  (localState.subscriptions || []).forEach(sub => {
    const startIso = sub.next_payment_date || sub.connected_date || todayIso;
    const day = Math.min(getBillingDay(sub), maxDay);
    const iso = makeIso(year, monthIdx, day);
    const key = `${iso}|${sub.name}`;

    // Показываем подписку начиная с её даты первого/следующего списания и далее по месяцам
    if (iso >= startIso && !seenKeys.has(key)) {
      seenKeys.add(key);
      events.push({
        id: sub.id,
        name: sub.name,
        price: sub.price,
        card_name: sub.card_name || "Без карты",
        date: iso,
        is_past: iso < todayIso,
        is_trial: Boolean(sub.is_trial) && iso === sub.next_payment_date
      });
    }
  });

  events.sort((a, b) => a.date.localeCompare(b.date));
  return events;
}

function renderCalendarScreen(shouldCenterScroll = false) {
  const stripEl = document.getElementById("calendarStrip");
  const svgEl = document.getElementById("calendarBranchSvg");
  const trackEl = document.getElementById("calendarRibbonTrack");
  const monthLbl = document.getElementById("calendarMonthLabel");
  const listTitleEl = document.getElementById("calendarListTitle");
  const totalEl = document.getElementById("calendarTotalText");
  const bannerEl = document.getElementById("selectedDayBanner");
  const timelineEl = document.getElementById("calendarTimeline");
  const timelineLineEl = document.getElementById("calendarTimelineLine");
  const todayBtn = document.getElementById("calTodayBtn");

  if (!stripEl || !svgEl || !trackEl) return;

  const todayIso = getTodayIso();
  const totalDays = daysInMonth(viewYear, viewMonth);
  const events = getEventsForMonth(viewYear, viewMonth);
  const hasAnyEvents = events.length > 0;

  const eventsByDay = {};
  events.forEach(ev => {
    const d = parseIso(ev.date).day;
    if (!eventsByDay[d]) eventsByDay[d] = [];
    eventsByDay[d].push(ev);
  });

  if (monthLbl) monthLbl.innerText = `${MONTH_NAMES[viewMonth]} ${viewYear}`;
  if (todayBtn) {
    const todayParts = parseIso(todayIso);
    todayBtn.innerText = `Сегодня • ${todayParts.day}`;
    todayBtn.style.opacity = selectedDateIso === todayIso ? "0.55" : "1";
  }

  const totalWidth = totalDays * COL_W;
  trackEl.style.width = `${totalWidth}px`;

  let stripHtml = "";
  for (let d = 1; d <= totalDays; d++) {
    const iso = makeIso(viewYear, viewMonth, d);
    const isSelected = iso === selectedDateIso;
    const isToday = iso === todayIso;
    const isPastSelected = isSelected && iso < todayIso;
    const cls = [
      "date-num",
      isSelected ? "active" : "",
      isToday ? "is-today" : "",
      isPastSelected ? "past-selected" : ""
    ].filter(Boolean).join(" ");

    stripHtml += `
      <div class="date-cell">
        <div class="${cls}" data-iso="${iso}" onclick="selectCalendarDate('${iso}')">${d}</div>
      </div>
    `;
  }
  stripEl.innerHTML = stripHtml;

  const yBase = 42;
  const selParts = parseIso(selectedDateIso);
  const selDayInView = (selParts.year === viewYear && selParts.monthIdx === viewMonth) ? selParts.day : null;
  const selX = selDayInView ? (selDayInView - 1) * COL_W + COL_W / 2 : null;

  svgEl.setAttribute("width", totalWidth);
  svgEl.setAttribute("height", 52);
  svgEl.setAttribute("viewBox", `0 0 ${totalWidth} 52`);

  if (!hasAnyEvents) {
    svgEl.innerHTML = `<line x1="0" y1="${yBase}" x2="${totalWidth}" y2="${yBase}" stroke="#1E2738" stroke-width="1.4"/>`;
  } else {
    const greenPaths = [];
    const redPaths = [];
    const paymentDays = Object.keys(eventsByDay).map(Number).sort((a, b) => a - b);
    const nearbyFutureDays = selDayInView
      ? paymentDays.filter(d => {
          const iso = makeIso(viewYear, viewMonth, d);
          return iso >= todayIso && d > selDayInView && (d - selDayInView) <= 4;
        }).slice(0, 2)
      : [];

    paymentDays.forEach(d => {
      const iso = makeIso(viewYear, viewMonth, d);
      const x = (d - 1) * COL_W + COL_W / 2;
      const isPast = iso < todayIso;

      if (isPast) {
        const topY = (d === selDayInView) ? 0 : 4;
        redPaths.push(`<path d="M ${x} ${topY} V ${yBase - 8} Q ${x} ${yBase} ${x + 8} ${yBase}" stroke-width="2.2"/>`);
      } else {
        const nearIdx = nearbyFutureDays.indexOf(d);
        if (d === selDayInView) {
          greenPaths.push(`<path d="M ${x - 8} ${yBase} Q ${x} ${yBase} ${x} ${yBase - 8} V 0" stroke-width="2.3"/>`);
        } else if (nearIdx !== -1 && selX !== null) {
          const stemX = selX + 7 + nearIdx * 6;
          const levelY = 18 + nearIdx * 9;
          greenPaths.push(
            `<path d="M ${x} 4 V ${levelY - 7} Q ${x} ${levelY} ${x - 7} ${levelY} H ${stemX + 6} Q ${stemX} ${levelY} ${stemX} ${levelY + 6} V ${yBase}" stroke-width="2"/>`
          );
        } else {
          const dir = (selX !== null && x < selX) ? 1 : -1;
          greenPaths.push(`<path d="M ${x} 4 V ${yBase - 8} Q ${x} ${yBase} ${x + dir * 8} ${yBase}" stroke-width="2"/>`);
        }
      }
    });

    svgEl.innerHTML = `
      <defs>
        <filter id="calGreenGlow" x="-5%" y="-30%" width="110%" height="180%">
          <feGaussianBlur stdDeviation="2.1" result="blur"/>
          <feMerge><feMergeNode in="blur"/><feMergeNode in="SourceGraphic"/></feMerge>
        </filter>
        <filter id="calRedGlow" x="-20%" y="-30%" width="140%" height="180%">
          <feGaussianBlur stdDeviation="2.1" result="blur"/>
          <feMerge><feMergeNode in="blur"/><feMergeNode in="SourceGraphic"/></feMerge>
        </filter>
      </defs>
      <line x1="0" y1="${yBase}" x2="${totalWidth}" y2="${yBase}" stroke="#38F28A" stroke-width="2.2" filter="url(#calGreenGlow)"/>
      <g filter="url(#calGreenGlow)" stroke="#38F28A" stroke-linecap="round" stroke-linejoin="round" fill="none">
        ${greenPaths.join("")}
      </g>
      <g filter="url(#calRedGlow)" stroke="#EF4444" stroke-linecap="round" stroke-linejoin="round" fill="none">
        ${redPaths.join("")}
      </g>
    `;
  }

  if (bannerEl) {
    const selEvents = selDayInView ? (eventsByDay[selDayInView] || []) : [];
    const dateLabel = `${selParts.day} ${MONTH_GENITIVE[selParts.monthIdx]} ${selParts.year}`;
    const badgeText = selectedDateIso < todayIso
      ? "Прошедшая дата"
      : (selectedDateIso === todayIso ? "Сегодня" : "Запланировано");
    const badgeClass = selectedDateIso < todayIso
      ? "past"
      : (selectedDateIso === todayIso ? "today" : "future");

    const bodyHtml = selEvents.length
      ? selEvents.map(ev => `
          <div class="sdb-item">
            <span>${escapeHtml(ev.name)}</span>
            <span style="color: ${ev.is_past ? '#F87171' : '#38F28A'};">- ${ev.price} ₽</span>
          </div>
        `).join("")
      : `<div class="sdb-empty">На эту дату списаний нет</div>`;

    bannerEl.innerHTML = `
      <div class="sdb-head">
        <span>${dateLabel}</span>
        <span class="sdb-badge ${badgeClass}">${badgeText}</span>
      </div>
      ${bodyHtml}
    `;
  }

  const monthSum = events.reduce((acc, ev) => acc + ev.price, 0);
  const currentMonthKey = todayIso.slice(0, 7);
  const viewedMonthKey = `${viewYear}-${pad2(viewMonth + 1)}`;

  if (listTitleEl) {
    if (viewedMonthKey < currentMonthKey) {
      listTitleEl.innerText = `История за ${MONTH_NAMES[viewMonth].toLowerCase()}`;
    } else if (viewedMonthKey > currentMonthKey) {
      listTitleEl.innerText = `План на ${MONTH_NAMES[viewMonth].toLowerCase()}`;
    } else {
      listTitleEl.innerText = `Списания в ${MONTH_PREP[viewMonth]}`;
    }
  }
  if (totalEl) totalEl.innerText = `${monthSum.toLocaleString("ru-RU")} ₽`;

  if (timelineEl) {
    if (!events.length) {
      if (timelineLineEl) timelineLineEl.style.display = "none";
      timelineEl.innerHTML = `<div class="timeline-empty-state">В этом месяце списаний нет</div>`;
    } else {
      if (timelineLineEl) timelineLineEl.style.display = "block";
      timelineEl.innerHTML = events.map(ev => {
        const isSel = ev.date === selectedDateIso;
        const rowCls = ["timeline-node", ev.is_past ? "is-past" : "", isSel ? "is-selected" : ""].filter(Boolean).join(" ");
        const dotCls = ["node-dot", ev.is_trial || ev.is_past ? "trial" : ""].filter(Boolean).join(" ");
        const statusTxt = ev.is_past ? "Оплачено" : (ev.date === todayIso ? "Сегодня" : ev.card_name);

        return `
          <div class="${rowCls}" onclick="selectCalendarDate('${ev.date}')" style="cursor:pointer;">
            <div class="${dotCls}"></div>
            <div>
              <div class="node-title">${escapeHtml(ev.name)}</div>
              <div class="node-date">${formatDateRus(ev.date)} • ${escapeHtml(statusTxt)}</div>
            </div>
            <div class="node-price ${ev.is_trial ? 'trial' : ''}">- ${ev.price} ₽</div>
          </div>
        `;
      }).join("");
    }
  }

  if (shouldCenterScroll) {
    requestAnimationFrame(() => scrollRibbonToDate(selectedDateIso, true));
  }
}

function scrollRibbonToDate(iso, smooth = true) {
  const viewport = document.getElementById("calendarScrollViewport");
  if (!viewport) return;
  const { year, monthIdx, day } = parseIso(iso);
  if (year !== viewYear || monthIdx !== viewMonth) return;

  const targetCenter = (day - 1) * COL_W + COL_W / 2;
  const desiredLeft = Math.max(0, targetCenter - viewport.clientWidth / 2);
  viewport.scrollTo({ left: desiredLeft, behavior: smooth ? "smooth" : "auto" });
}

function selectCalendarDate(iso) {
  const { year, monthIdx } = parseIso(iso);
  const changedMonth = (year !== viewYear || monthIdx !== viewMonth);
  selectedDateIso = iso;
  viewYear = year;
  viewMonth = monthIdx;
  hapticImpact();
  renderCalendarScreen(changedMonth);
  if (!changedMonth) {
    scrollRibbonToDate(iso, true);
  }
}

function jumpToToday(fromModal = false) {
  const todayIso = getTodayIso();
  const t = parseIso(todayIso);
  selectedDateIso = todayIso;
  viewYear = t.year;
  viewMonth = t.monthIdx;
  modalYear = t.year;
  if (fromModal) closeYearCalendarModal();
  renderCalendarScreen(true);
  hapticImpact();
}

function scrollModalToMonth(year, monthIdx) {
  const container = document.getElementById("tgMonthsContainer");
  const targetMonthBlock = document.getElementById(`tg-month-${year}-${monthIdx}`);
  if (!container || !targetMonthBlock) return;
  // Скроллим СТРОГО внутренний контейнер месяцев — без scrollIntoView(),
  // иначе WebView сдвигает вверх .phone-frame / body вместе с нижней навигацией
  const targetTop = Math.max(0, targetMonthBlock.offsetTop - 12);
  container.scrollTop = targetTop;
}

function openYearCalendarModal() {
  const modal = document.getElementById("yearCalendarModal");
  if (!modal) return;
  resetShellScroll();
  modalYear = viewYear;
  renderYearCalendarModal();
  scrollModalToMonth(modalYear, viewMonth);
  modal.classList.add("open");
  hapticImpact();

  requestAnimationFrame(() => {
    scrollModalToMonth(modalYear, viewMonth);
    resetShellScroll();
  });
}

function closeYearCalendarModal() {
  const modal = document.getElementById("yearCalendarModal");
  if (modal) modal.classList.remove("open");
  resetShellScroll();
}

function shiftModalYear(delta) {
  modalYear += delta;
  renderYearCalendarModal();
  const container = document.getElementById("tgMonthsContainer");
  if (container) container.scrollTop = 0;
  hapticImpact();
}

function renderYearCalendarModal() {
  const yearTxt = document.getElementById("tgModalYearText");
  const container = document.getElementById("tgMonthsContainer");
  if (!container) return;
  if (yearTxt) yearTxt.innerText = String(modalYear);

  const todayIso = getTodayIso();
  let html = "";
  for (let m = 0; m < 12; m++) {
    const events = getEventsForMonth(modalYear, m);
    const eventsByDay = {};
    let mSum = 0;
    events.forEach(ev => {
      const d = parseIso(ev.date).day;
      if (!eventsByDay[d]) eventsByDay[d] = [];
      eventsByDay[d].push(ev);
      mSum += ev.price;
    });

    const firstWeekday = (new Date(modalYear, m, 1).getDay() + 6) % 7;
    const totalDays = daysInMonth(modalYear, m);
    const isPastMonth = `${modalYear}-${pad2(m + 1)}` < todayIso.slice(0, 7);

    let cells = "<div></div>".repeat(firstWeekday);
    for (let d = 1; d <= totalDays; d++) {
      const iso = makeIso(modalYear, m, d);
      const dayEvents = eventsByDay[d] || [];
      const btnCls = [
        "tg-day-btn",
        iso === todayIso ? "is-today" : "",
        iso === selectedDateIso ? "is-selected" : "",
        (iso === selectedDateIso && iso < todayIso) ? "is-past-sel" : ""
      ].filter(Boolean).join(" ");

      let dotsHtml = "";
      if (dayEvents.some(e => e.is_past)) dotsHtml += `<span class="tg-dot red"></span>`;
      if (dayEvents.some(e => !e.is_past)) dotsHtml += `<span class="tg-dot green"></span>`;

      cells += `
        <button class="${btnCls}" onclick="pickDateFromModal('${iso}')">
          <span>${d}</span>
          <span class="tg-day-dots">${dotsHtml}</span>
        </button>
      `;
    }

    const sumHtml = mSum > 0
      ? `<span class="tg-month-sum ${isPastMonth ? 'past' : ''}">${mSum.toLocaleString("ru-RU")} ₽</span>`
      : "";

    html += `
      <div class="tg-month-block" id="tg-month-${modalYear}-${m}">
        <div class="tg-month-name">
          <span>${MONTH_NAMES[m]} ${modalYear}</span>
          ${sumHtml}
        </div>
        <div class="tg-days-grid">${cells}</div>
      </div>
    `;
  }
  container.innerHTML = html;
}

function pickDateFromModal(iso) {
  const { year, monthIdx } = parseIso(iso);
  selectedDateIso = iso;
  viewYear = year;
  viewMonth = monthIdx;
  closeYearCalendarModal();
  renderCalendarScreen(true);
  hapticImpact();
}

function setupCalendarScrollInteractions() {
  const vp = document.getElementById("calendarScrollViewport");
  if (!vp) return;

  vp.addEventListener("wheel", (e) => {
    if (Math.abs(e.deltaY) > Math.abs(e.deltaX)) {
      e.preventDefault();
      vp.scrollLeft += e.deltaY;
    }
  }, { passive: false });

  let isDown = false;
  let startX = 0;
  let startScrollLeft = 0;

  vp.addEventListener("mousedown", (e) => {
    isDown = true;
    startX = e.pageX - vp.offsetLeft;
    startScrollLeft = vp.scrollLeft;
  });
  window.addEventListener("mouseup", () => { isDown = false; });
  vp.addEventListener("mousemove", (e) => {
    if (!isDown) return;
    const x = e.pageX - vp.offsetLeft;
    vp.scrollLeft = startScrollLeft - (x - startX);
  });
}

// ==========================================================
// ПРОФИЛЬ И НАСТРОЙКИ UI
// ==========================================================
function syncSettingsToBackend() {
  if (!isBackendOnline || !API_BASE) return;
  apiFetch("/api/profile/settings", {
    method: "PATCH",
    body: JSON.stringify(localState.settings)
  }).catch(() => {});
}

function applyProfileAndSettingsUI() {
  const s = localState.settings || createFreshState().settings;
  const setToggle = (id, on) => {
    const el = document.getElementById(id);
    if (el) el.classList.toggle("on", Boolean(on));
  };
  setToggle("togPush", s.push_enabled);
  setToggle("togTrial", s.trial_timer_enabled);
  setToggle("togLimit", s.limit_control_enabled);

  const rHours = document.getElementById("rangeHours");
  const rLimit = document.getElementById("rangeLimit");
  if (rHours) {
    rHours.value = s.notify_hours_before || 48;
    updateSliderUI(rHours, "lblHours", " ч", false, false);
  }
  if (rLimit) {
    rLimit.value = s.monthly_limit_rub || 3000;
    updateSliderUI(rLimit, "lblLimit", " ₽", true, false);
  }

  const btn = document.getElementById("premiumBtn");
  if (btn) {
    if (localState.isPremium) {
      btn.innerText = "✓ SubControl Без рекламы активен (99 ₽/мес)";
      btn.style.background = "#00E676";
    } else {
      btn.innerText = "Без рекламы за 99 ₽";
      btn.style.background = "";
    }
  }

  // Профиль (аватар, имя, статус)
  const avatarCircle = document.getElementById("profileAvatarCircle");
  const initEl = document.getElementById("profileInitials");
  const nameEl = document.getElementById("profileName");
  const subEl = document.getElementById("profileAccountSub");

  const u = localState.user || createFreshState().user;
  if (nameEl) nameEl.innerText = u.full_name || "Гость";
  if (subEl) {
    if (u.google_linked && u.google_email) {
      subEl.innerText = `Google • ${u.google_email}`;
    } else if (u.email) {
      subEl.innerText = `${u.email} • Локально на устройстве`;
    } else {
      subEl.innerText = "Гостевой профиль • Локально на устройстве";
    }
  }

  if (avatarCircle && initEl) {
    if (u.avatar_photo) {
      avatarCircle.style.backgroundImage = `url(${u.avatar_photo})`;
      avatarCircle.style.backgroundColor = "transparent";
      initEl.innerText = "";
    } else {
      avatarCircle.style.backgroundImage = "none";
      avatarCircle.style.backgroundColor = u.avatar_color || "#0E6A5A";
      initEl.innerText = u.initials || computeInitials(u.full_name);
    }
  }

  renderGoogleLinkCard();
}

function updateSliderUI(input, labelId, suffix, formatNum = false, persist = true) {
  if (!input) return;
  const min = parseFloat(input.min);
  const max = parseFloat(input.max);
  const val = parseFloat(input.value);
  const pct = ((val - min) / (max - min)) * 100;

  input.style.background = `linear-gradient(90deg, #6EE7B7 ${pct}%, #263040 ${pct}%)`;

  const lbl = document.getElementById(labelId);
  if (lbl) {
    const shownVal = formatNum ? val.toLocaleString("ru-RU") : val;
    lbl.innerText = `${shownVal}${suffix}`;
  }

  if (persist) {
    if (!localState.settings) localState.settings = createFreshState().settings;
    if (input.id === "rangeHours") {
      localState.settings.notify_hours_before = Math.round(val);
      rescheduleAllNotifications(false);
    }
    if (input.id === "rangeLimit") {
      localState.settings.monthly_limit_rub = Math.round(val);
    }
    saveState();
    syncSettingsToBackend();
    renderFromLocalState();
  }
}

// ==========================================================
// ЗАГРУЗКА И РЕНДЕР ДАШБОРДА
// ==========================================================
function renderFromLocalState() {
  const monthly = localState.subscriptions.reduce((acc, s) => acc + Number(s.price || 0), 0);
  renderDashboard(
    monthly,
    monthly * 12,
    localState.savedMonth || 0,
    localState.savedYear || 0,
    localState.subscriptions
  );
}

async function refreshData() {
  const badge = document.getElementById("apiBadge");
  const statusTxt = document.getElementById("apiStatusText");

  // В APK, гостевом режиме и без JWT-токена главная правда — localStorage устройства
  if (IS_NATIVE_APP || !API_BASE || localState.authMode === "guest" || !localState.authToken) {
    isBackendOnline = false;
    if (badge) badge.classList.add("offline");
    if (statusTxt) statusTxt.innerText = localState.authMode === "guest" ? "Гостевой режим (локально)" : "Локальный режим";
    renderFromLocalState();
    return;
  }

  try {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 1600);
    const res = await apiFetch("/api/dashboard", { signal: controller.signal });
    clearTimeout(timer);
    if (!res.ok) throw new Error("Server offline");
    const data = await res.json();

    isBackendOnline = true;
    if (badge) badge.classList.remove("offline");
    if (statusTxt) statusTxt.innerText = "Подключено к Python FastAPI";

    localState.subscriptions = (data.subscriptions || []).map(s => ({
      ...s,
      billing_day: getBillingDay(s)
    }));
    localState.savedMonth = data.saved_this_month_rub || 0;
    localState.savedYear = data.saved_this_year_rub || 0;
    localState.isPremium = !data.show_ads;
    if (Array.isArray(data.cards)) localState.cards = data.cards;
    if (Array.isArray(data.history)) localState.history = data.history;
    if (data.settings) localState.settings = { ...localState.settings, ...data.settings };
    if (data.user) localState.user = { ...localState.user, ...data.user };

    saveState();
    renderProfileCards();
    applyProfileAndSettingsUI();
    renderDashboard(
      data.monthly_total_rub || 0,
      data.yearly_forecast_rub || 0,
      localState.savedMonth,
      localState.savedYear,
      localState.subscriptions
    );
  } catch (e) {
    isBackendOnline = false;
    if (badge) badge.classList.add("offline");
    if (statusTxt) statusTxt.innerText = "Локальный режим (на устройстве)";
    renderFromLocalState();
  }
}

function getTrialHoursLeft(sub) {
  if (!sub.is_trial) return null;
  if (sub.next_payment_date) {
    const p = parseIso(sub.next_payment_date);
    const target = new Date(p.year, p.monthIdx, p.day, 10, 0, 0).getTime();
    const hrs = Math.max(1, Math.round((target - Date.now()) / 3600000));
    return hrs;
  }
  return sub.trial_hours_left || 24;
}

function renderDashboard(monthly, yearly, savedMonth, savedYear, subs) {
  const setTxt = (id, text) => {
    const el = document.getElementById(id);
    if (el) el.innerText = text;
  };

  setTxt("monthlyTotalText", `${monthly.toLocaleString("ru-RU")} ₽`);
  setTxt("yearlyForecastText", `Прогноз на год: ${yearly.toLocaleString("ru-RU")} ₽`);
  setTxt("ringSavedVal", `${savedMonth.toLocaleString("ru-RU")} ₽`);
  setTxt("profileSavedYear", `Спасено за год: ${savedYear.toLocaleString("ru-RU")} ₽`);
  setTxt("subsCountTitle", `Активные подписки (${subs.length})`);

  const arc = document.getElementById("ringProgressArc");
  if (arc) {
    const circumference = 603;
    if (savedMonth === 0 && monthly === 0) {
      arc.setAttribute("stroke-dashoffset", circumference);
    } else if (savedMonth === 0) {
      arc.setAttribute("stroke-dashoffset", Math.round(circumference * 0.92));
    } else {
      const totalPool = Math.max(savedMonth + monthly, 1);
      const ratio = Math.min(Math.max(savedMonth / totalPool, 0.12), 0.95);
      arc.setAttribute("stroke-dashoffset", Math.round(circumference * (1 - ratio)));
    }
  }

  const trialBox = document.getElementById("urgentTrialContainer");
  if (trialBox) {
    const showTrials = localState.settings?.trial_timer_enabled !== false;
    const urgent = showTrials ? subs.find(s => s.is_trial) : null;
    if (urgent) {
      const hrsLeft = getTrialHoursLeft(urgent);
      trialBox.innerHTML = `
        <div class="trial-alert-card">
          <div class="trial-left">
            <svg class="trial-tri-icon" width="16" height="16" viewBox="0 0 24 24" fill="currentColor">
              <path d="M12 3L2 20h20L12 3zm0 5.5c.6 0 1 .4 1 1v4c0 .6-.4 1-1 1s-1-.4-1-1v-4c0-.6.4-1 1-1zm0 9a1.2 1.2 0 1 1 0-2.4 1.2 1.2 0 0 1 0 2.4z"/>
            </svg>
            <div class="trial-info">${escapeHtml(urgent.name)} • ${hrsLeft} ч осталось</div>
          </div>
          <button class="cancel-btn-red" onclick="cancelSubscription(${urgent.id})">Отмена</button>
        </div>
      `;
    } else {
      trialBox.innerHTML = "";
    }
  }

  const limitBox = document.getElementById("limitWarnContainer");
  if (limitBox) {
    const limitOn = localState.settings?.limit_control_enabled !== false;
    const limitRub = localState.settings?.monthly_limit_rub || 3000;
    if (limitOn && monthly > limitRub) {
      limitBox.innerHTML = `
        <div class="limit-warn-card">
          <span>Лимит ${limitRub.toLocaleString("ru-RU")} ₽/мес превышен на ${(monthly - limitRub).toLocaleString("ru-RU")} ₽</span>
          <button class="cancel-btn-red" style="color:#FDE68A;" onclick="switchTab('screen-profile', 3)">Лимит</button>
        </div>
      `;
    } else {
      limitBox.innerHTML = "";
    }
  }

  const listEl = document.getElementById("subscriptionsList");
  if (listEl) {
    if (!subs.length) {
      listEl.innerHTML = `
        <div class="empty-subs-card">
          <p>Пока нет активных подписок.<br/>Добавьте первую вручную, из каталога или по СМС.</p>
          <button class="pill-outline-btn" onclick="switchTab('screen-templates', 2)">+ Добавить подписку</button>
        </div>
      `;
    } else {
      listEl.innerHTML = subs.map(s => `
        <div class="sub-item" onclick="openEditSubModal(${s.id})">
          <div class="sub-left">
            <div class="sub-icon" style="background: ${s.color_hex || '#2563EB'};">${escapeHtml(s.icon_code || 'SC')}</div>
            <div>
              <div class="sub-name">${escapeHtml(s.name)}</div>
              <div class="sub-meta">${escapeHtml(s.card_name || 'Без карты')} • до ${formatDateShort(s.next_payment_date)}</div>
            </div>
          </div>
          <div class="sub-right">
            <div class="sub-price">${s.price} ₽</div>
            <div class="sub-actions-row">
              <button class="sub-edit-link" onclick="event.stopPropagation(); openEditSubModal(${s.id})">Изменить</button>
              <button class="sub-action-link ${s.is_trial || s.is_zombie ? 'danger' : ''}" onclick="event.stopPropagation(); cancelSubscription(${s.id})">
                ${s.is_trial ? 'Отменить триал' : (s.is_zombie ? 'Зомби • Отвязать' : 'Отключить')}
              </button>
            </div>
          </div>
        </div>
      `).join("");
    }
  }

  renderCalendarScreen(false);
}

function formatDateRus(iso) {
  const parts = String(iso || "").split("-");
  return parts.length === 3 ? `${parts[2]}.${parts[1]}.${parts[0]}` : iso;
}

function formatDateShort(iso) {
  const parts = String(iso || "").split("-");
  return parts.length === 3 ? `${parts[2]}.${parts[1]}` : iso;
}

// ==========================================================
// ДЕЙСТВИЯ: ОТМЕНА, СМС-ПАРСЕР, ШАБЛОНЫ, КАРТЫ, ПОДПИСКА НА SUBCONTROL
// ==========================================================
async function cancelSubscription(subId) {
  if (isBackendOnline && API_BASE) {
    try {
      const res = await apiFetch(`/api/subscriptions/${subId}/cancel`, { method: "POST" });
      if (res.ok) {
        const data = await res.json();
        showToast(data.message, data.redirect_deeplink);
        await refreshData();
        rescheduleAllNotifications(false);
        return;
      }
    } catch (e) {}
  }

  const idx = localState.subscriptions.findIndex(s => s.id === subId);
  if (idx !== -1) {
    const removed = localState.subscriptions.splice(idx, 1)[0];
    localState.savedMonth += Number(removed.price || 0);
    localState.savedYear += Number(removed.price || 0);
    if (removed.is_own_service) {
      localState.isPremium = false;
      applyProfileAndSettingsUI();
    }
    saveState();
    hapticImpact();
    showToast(`«${removed.name}» отключена! Сберегли +${removed.price} ₽`, removed.cancel_deeplink);
    renderFromLocalState();
    rescheduleAllNotifications(false);
  }
}

function parseSmsLocally(text) {
  const amountMatch = text.match(/(\d{1,5})\s*(?:р|руб|₽|RUB)/i);
  let price = amountMatch ? parseInt(amountMatch[1], 10) : 299;

  const cardMatch = text.match(/\*(\d{4})/);
  const cardMask = cardMatch ? `*${cardMatch[1]}` : "";

  const upper = text.toUpperCase();
  let bankName = "Карта";
  if (upper.includes("СБЕР") || upper.includes("SBER")) bankName = "Сбер";
  else if (upper.includes("Т-БАНК") || upper.includes("TINKOFF") || upper.includes("ТИНЬКОФ")) bankName = "Т-Банк";
  else if (upper.includes("АЛЬФА") || upper.includes("ALFA")) bankName = "Альфа";
  else if (upper.includes("ВТБ") || upper.includes("VTB")) bankName = "ВТБ";
  else if (upper.includes("ОЗОН") || upper.includes("OZON")) bankName = "Озон";

  const known = [
    { keys: ["YANDEX", "ЯНДЕКС", "ПЛЮС", "КИНОПОИСК"], name: "Яндекс Плюс", defaultPrice: 449, link: "https://plus.yandex.ru/my", icon: "Я", color: "#EF4444" },
    { keys: ["IVI", "ИВИ"], name: "Иви", defaultPrice: 399, link: "https://www.ivi.ru/profile/subscriptions", icon: "И", color: "#EA003D" },
    { keys: ["TELEGRAM", "TG"], name: "Telegram Premium", defaultPrice: 299, link: "https://t.me/PremiumBot", icon: "TG", color: "#38BDF8" },
    { keys: ["VK", "ВК МУЗЫКА", "ВКОНТАКТЕ"], name: "ВК Музыка", defaultPrice: 199, link: "https://id.vk.com/account/#/services", icon: "VK", color: "#2563EB" },
    { keys: ["MTS", "МТС", "KION"], name: "МТС Premium", defaultPrice: 349, link: "https://premium.mts.ru/", icon: "МТС", color: "#E11D48" },
    { keys: ["SBERPRIME", "СБЕРПРАЙМ", "OKKO", "ОККО"], name: "СберПрайм", defaultPrice: 399, link: "https://www.sberbank.com/sberprime", icon: "СБ", color: "#00E676" },
    { keys: ["SPOTIFY", "СПОТИФАЙ"], name: "Spotify", defaultPrice: 299, link: "https://www.spotify.com/account/", icon: "SP", color: "#1DB954" }
  ];

  let matched = { name: "Подписка (СМС)", defaultPrice: 399, link: "https://subcontrol.ru", icon: "SC", color: "#059669" };
  for (const svc of known) {
    if (svc.keys.some(k => upper.includes(k))) {
      matched = svc;
      break;
    }
  }

  const isTrial = price <= 10 || upper.includes("ПРОБН") || upper.includes("TRIAL") || upper.includes("ТРИАЛ");
  if (isTrial && price <= 10) price = matched.defaultPrice || 399;

  const todayIso = getTodayIso();
  const nextIso = isTrial ? addDaysIso(todayIso, 7) : addOneMonthIso(todayIso);

  return {
    id: Date.now(),
    name: isTrial ? `${matched.name} (триал)` : matched.name,
    price,
    card_name: cardMask ? `${bankName} ${cardMask}` : (getUserCardLabels()[0] || "Без карты"),
    connected_date: todayIso,
    next_payment_date: nextIso,
    billing_day: parseIso(nextIso).day,
    is_trial: isTrial,
    trial_hours_left: isTrial ? 168 : null,
    is_zombie: false,
    cancel_deeplink: matched.link,
    icon_code: matched.icon,
    color_hex: matched.color
  };
}

async function handleParseSMS() {
  const input = document.getElementById("smsInput");
  if (!input) return;

  const text = input.value.trim();
  if (!text) {
    showToast("Вставьте текст СМС от банка, например: Списание 449р Яндекс Плюс *4821");
    return;
  }

  if (isBackendOnline && API_BASE) {
    try {
      const res = await apiFetch("/api/subscriptions/parse-sms", {
        method: "POST",
        body: JSON.stringify({ sms_text: text })
      });
      if (res.ok) {
        const data = await res.json();
        showToast(`Распознано из СМС: ${data.parsed_data.service_name} (${data.parsed_data.price_rub} ₽)`);
        input.value = "";
        await switchTab("screen-home", 0);
        rescheduleAllNotifications(false);
        return;
      }
    } catch (e) {}
  }

  const parsedSub = parseSmsLocally(text);
  localState.subscriptions.unshift(parsedSub);
  saveState();
  hapticImpact();
  showToast(`Распознано из СМС: ${parsedSub.name} (${parsedSub.price} ₽)`);
  input.value = "";
  rescheduleAllNotifications(false);
  switchTab("screen-home", 0);
}

const TEMPLATE_CATALOG = {
  1: { name: "Яндекс Плюс", price: 449, icon_code: "Я", color_hex: "#EF4444", cancel_deeplink: "https://plus.yandex.ru/my" },
  2: { name: "Telegram Premium", price: 299, icon_code: "TG", color_hex: "#38BDF8", cancel_deeplink: "https://t.me/PremiumBot" },
  3: { name: "ВК Музыка", price: 199, icon_code: "VK", color_hex: "#2563EB", cancel_deeplink: "https://id.vk.com/account/#/services" },
  4: { name: "СберПрайм", price: 399, icon_code: "СБ", color_hex: "#00E676", cancel_deeplink: "https://www.sberbank.com/sberprime" },
  5: { name: "Иви", price: 399, icon_code: "ivi", color_hex: "#EA003D", cancel_deeplink: "https://www.ivi.ru/profile/subscriptions" },
  6: { name: "МТС Premium", price: 349, icon_code: "МТС", color_hex: "#E11D48", cancel_deeplink: "https://premium.mts.ru/" }
};

let activeTemplatePreset = null;
let editingSubId = null;
let selectedModalCard = "Без карты";

function getUserCardLabels() {
  if (!Array.isArray(localState.cards) || !localState.cards.length) {
    return ["Без карты"];
  }
  return localState.cards.map(c => `${c.bank} *${c.last4}`);
}

function renderProfileCards() {
  const box = document.getElementById("profileCardsList");
  if (!box) return;

  const cards = Array.isArray(localState.cards) ? localState.cards : [];
  const cardsHtml = cards.map(c => {
    const label = `${c.bank} *${c.last4}`;
    const noteText = c.note ? `${label} — ${c.note}` : label;
    return `
      <div class="bank-pill" onclick="showToast('${noteText.replace(/'/g, "\\'")}')">
        <span>${escapeHtml(label)}</span>
        <button type="button" class="bank-pill-del" title="Удалить карту"
                onclick="event.stopPropagation(); deleteUserCard('${c.id}')">×</button>
      </div>
    `;
  }).join("");

  box.innerHTML = `<button type="button" class="bank-pill bank-pill-add" onclick="openCardModal()">+ Своя</button>${cardsHtml}`;
}

function openCardModal() {
  const modal = document.getElementById("cardFormModal");
  if (!modal) return;
  const bankInp = document.getElementById("cardBankInput");
  const last4Inp = document.getElementById("cardLast4Input");
  const noteInp = document.getElementById("cardNoteInput");
  if (bankInp) bankInp.value = "";
  if (last4Inp) last4Inp.value = "";
  if (noteInp) noteInp.value = "";
  modal.classList.add("open");
  hapticImpact();
}

function closeCardModal() {
  const modal = document.getElementById("cardFormModal");
  if (modal) modal.classList.remove("open");
}

function pickQuickBank(bankName) {
  const bankInp = document.getElementById("cardBankInput");
  if (bankInp) bankInp.value = bankName;
  hapticImpact();
}

async function submitCardModal() {
  const bank = (document.getElementById("cardBankInput")?.value || "").trim();
  const last4 = (document.getElementById("cardLast4Input")?.value || "").replace(/\D/g, "");
  const note = (document.getElementById("cardNoteInput")?.value || "").trim();

  if (!bank) {
    showToast("Укажите название банка");
    return;
  }
  if (last4.length !== 4) {
    showToast("Введите последние 4 цифры карты");
    return;
  }

  const newCard = { id: `c-${Date.now()}`, bank, last4, note };

  if (isBackendOnline && API_BASE) {
    try {
      const res = await apiFetch("/api/cards", {
        method: "POST",
        body: JSON.stringify({ bank, last4, note })
      });
      if (res.ok) {
        const created = await res.json();
        if (created.id) newCard.id = String(created.id);
      }
    } catch (e) {}
  }

  if (!Array.isArray(localState.cards)) localState.cards = [];
  localState.cards.push(newCard);

  saveState();
  closeCardModal();
  renderProfileCards();
  renderModalCardPills();
  showToast(`Карта ${bank} *${last4} добавлена`);
}

async function deleteUserCard(cardId) {
  if (!Array.isArray(localState.cards)) return;
  const idx = localState.cards.findIndex(c => String(c.id) === String(cardId));
  if (idx === -1) return;

  const removed = localState.cards.splice(idx, 1)[0];
  saveState();
  renderProfileCards();
  showToast(`Карта ${removed.bank} *${removed.last4} удалена`);

  if (isBackendOnline && API_BASE) {
    apiFetch(`/api/cards/${encodeURIComponent(cardId)}`, { method: "DELETE" }).catch(() => {});
  }
}

function renderModalCardPills() {
  const box = document.getElementById("subCardSelector");
  if (!box) return;
  const labels = [...getUserCardLabels()];

  // Если у редактируемой подписки указана карта из СМС или ранее удалённая — не теряем её
  if (selectedModalCard && !labels.includes(selectedModalCard)) {
    labels.unshift(selectedModalCard);
  }
  if (!selectedModalCard || !labels.includes(selectedModalCard)) {
    selectedModalCard = labels[0];
  }

  const pillsHtml = labels.map(card => `
    <button type="button" class="sub-card-pill ${card === selectedModalCard ? 'active' : ''}"
            onclick="selectModalCard('${card.replace(/'/g, "\\'")}')">${escapeHtml(card)}</button>
  `).join("");
  box.innerHTML = pillsHtml + `<button type="button" class="sub-card-pill" style="border-style:dashed;color:#38F28A;border-color:#38F28A;" onclick="openCardModal()">+ Карта</button>`;
}

function selectModalCard(cardName) {
  selectedModalCard = cardName;
  renderModalCardPills();
  hapticImpact();
}

function onTrialCheckboxChange() {
  syncBillingDateFromConnect();
}

function syncBillingDateFromConnect() {
  const connectEl = document.getElementById("subConnectDate");
  const billingEl = document.getElementById("subBillingDate");
  const trialEl = document.getElementById("subIsTrialInput");
  if (connectEl && billingEl && connectEl.value) {
    billingEl.value = (trialEl && trialEl.checked)
      ? addDaysIso(connectEl.value, 7)
      : addOneMonthIso(connectEl.value);
  }
}

function openSubModal(tplId = null) {
  const modal = document.getElementById("subFormModal");
  if (!modal) return;

  editingSubId = null;
  const todayIso = getTodayIso();
  const titleEl = document.getElementById("subModalTitle");
  const submitBtn = document.getElementById("subModalSubmitBtn");
  const presetBox = document.getElementById("subPresetPreview");
  const customBox = document.getElementById("subCustomFields");
  const linkField = document.getElementById("subLinkField");
  const nameInp = document.getElementById("subNameInput");
  const priceInp = document.getElementById("subPriceInput");
  const linkInp = document.getElementById("subLinkInput");
  const trialInp = document.getElementById("subIsTrialInput");
  const connectInp = document.getElementById("subConnectDate");
  const billingInp = document.getElementById("subBillingDate");

  selectedModalCard = getUserCardLabels()[0];
  renderModalCardPills();

  if (submitBtn) submitBtn.innerText = "Добавить подписку";
  if (trialInp) trialInp.checked = false;
  if (connectInp) connectInp.value = todayIso;
  if (billingInp) billingInp.value = addOneMonthIso(todayIso);

  if (tplId && TEMPLATE_CATALOG[tplId]) {
    activeTemplatePreset = TEMPLATE_CATALOG[tplId];
    if (titleEl) titleEl.innerText = "Добавить подписку";
    if (presetBox) presetBox.style.display = "flex";
    if (customBox) customBox.style.display = "none";
    if (linkField) linkField.style.display = "none";

    const pIcon = document.getElementById("subPresetIcon");
    const pName = document.getElementById("subPresetName");
    const pPrice = document.getElementById("subPresetPrice");
    if (pIcon) {
      pIcon.innerText = activeTemplatePreset.icon_code;
      pIcon.style.background = activeTemplatePreset.color_hex;
    }
    if (pName) pName.innerText = activeTemplatePreset.name;
    if (pPrice) pPrice.innerText = `${activeTemplatePreset.price} ₽ / мес`;
    if (priceInp) priceInp.value = String(activeTemplatePreset.price);
  } else {
    activeTemplatePreset = null;
    if (titleEl) titleEl.innerText = "Новая подписка";
    if (presetBox) presetBox.style.display = "none";
    if (customBox) customBox.style.display = "block";
    if (linkField) linkField.style.display = "block";
    if (nameInp) nameInp.value = "";
    if (priceInp) priceInp.value = "";
    if (linkInp) linkInp.value = "";
  }

  modal.classList.add("open");
  hapticImpact();
}

function openEditSubModal(subId) {
  const sub = localState.subscriptions.find(s => String(s.id) === String(subId));
  const modal = document.getElementById("subFormModal");
  if (!sub || !modal) return;

  editingSubId = sub.id;
  activeTemplatePreset = null;

  const titleEl = document.getElementById("subModalTitle");
  const submitBtn = document.getElementById("subModalSubmitBtn");
  const presetBox = document.getElementById("subPresetPreview");
  const customBox = document.getElementById("subCustomFields");
  const linkField = document.getElementById("subLinkField");
  const nameInp = document.getElementById("subNameInput");
  const priceInp = document.getElementById("subPriceInput");
  const linkInp = document.getElementById("subLinkInput");
  const trialInp = document.getElementById("subIsTrialInput");
  const connectInp = document.getElementById("subConnectDate");
  const billingInp = document.getElementById("subBillingDate");

  if (titleEl) titleEl.innerText = "Редактировать подписку";
  if (submitBtn) submitBtn.innerText = "Сохранить изменения";
  if (presetBox) presetBox.style.display = "none";
  if (customBox) customBox.style.display = "block";
  if (linkField) linkField.style.display = "block";

  if (nameInp) nameInp.value = sub.name || "";
  if (priceInp) priceInp.value = String(sub.price || "");
  if (linkInp) linkInp.value = sub.cancel_deeplink && sub.cancel_deeplink !== "#profile" ? sub.cancel_deeplink : "";
  if (trialInp) trialInp.checked = Boolean(sub.is_trial);
  if (connectInp) connectInp.value = sub.connected_date || getTodayIso();
  if (billingInp) billingInp.value = sub.next_payment_date || addOneMonthIso(getTodayIso());

  selectedModalCard = sub.card_name || getUserCardLabels()[0];
  renderModalCardPills();

  modal.classList.add("open");
  hapticImpact();
}

function closeSubModal() {
  editingSubId = null;
  const modal = document.getElementById("subFormModal");
  if (modal) modal.classList.remove("open");
}

async function submitSubModal() {
  const todayIso = getTodayIso();
  const connectDate = (document.getElementById("subConnectDate")?.value || todayIso).trim();
  const billingDate = (document.getElementById("subBillingDate")?.value || addOneMonthIso(connectDate)).trim();
  const isTrial = Boolean(document.getElementById("subIsTrialInput")?.checked);
  const billingDay = parseIso(billingDate).day;

  const price = parseInt(document.getElementById("subPriceInput")?.value || "0", 10);
  if (isNaN(price) || price <= 0) {
    showToast("Укажите стоимость в рублях");
    return;
  }

  // РЕЖИМ РЕДАКТИРОВАНИЯ СУЩЕСТВУЮЩЕЙ ПОДПИСКИ
  if (editingSubId !== null) {
    const sub = localState.subscriptions.find(s => String(s.id) === String(editingSubId));
    if (!sub) {
      closeSubModal();
      return;
    }

    const rawName = (document.getElementById("subNameInput")?.value || "").trim();
    if (!rawName) {
      showToast("Введите название подписки");
      return;
    }

    const rawLink = (document.getElementById("subLinkInput")?.value || "").trim();
    const updatedFields = {
      name: rawName,
      price,
      card_name: selectedModalCard,
      connected_date: connectDate,
      next_payment_date: billingDate,
      billing_day: billingDay,
      is_trial: isTrial,
      trial_hours_left: isTrial ? getTrialHoursLeft({ is_trial: true, next_payment_date: billingDate }) : null,
      cancel_deeplink: rawLink || (sub.is_own_service ? "#profile" : "https://subcontrol.ru")
    };

    Object.assign(sub, updatedFields);
    saveState();

    if (isBackendOnline && API_BASE) {
      try {
        await apiFetch(`/api/subscriptions/${sub.id}`, {
          method: "PATCH",
          body: JSON.stringify(updatedFields)
        });
      } catch (e) {}
    }

    closeSubModal();
    renderFromLocalState();
    if (localState.settings?.push_enabled) {
      rescheduleAllNotifications(false);
    }
    showToast(`Подписка «${sub.name}» обновлена`);
    return;
  }

  // РЕЖИМ СОЗДАНИЯ НОВОЙ ПОДПИСКИ
  let name, link, iconCode, colorHex;
  if (activeTemplatePreset) {
    name = isTrial ? `${activeTemplatePreset.name} (триал)` : activeTemplatePreset.name;
    link = activeTemplatePreset.cancel_deeplink;
    iconCode = activeTemplatePreset.icon_code;
    colorHex = activeTemplatePreset.color_hex;
  } else {
    const rawName = (document.getElementById("subNameInput")?.value || "").trim();
    if (!rawName) {
      showToast("Введите название подписки");
      return;
    }
    name = isTrial ? `${rawName} (триал)` : rawName;
    link = (document.getElementById("subLinkInput")?.value || "").trim() || "https://subcontrol.ru";
    iconCode = rawName.slice(0, 2).toUpperCase();
    colorHex = "#059669";
  }

  const newSub = {
    id: Date.now(),
    name,
    price,
    card_name: selectedModalCard,
    connected_date: connectDate,
    next_payment_date: billingDate,
    billing_day: billingDay,
    is_trial: isTrial,
    trial_hours_left: isTrial ? getTrialHoursLeft({ is_trial: true, next_payment_date: billingDate }) : null,
    is_zombie: false,
    is_own_service: false,
    cancel_deeplink: link,
    icon_code: iconCode,
    color_hex: colorHex
  };

  if (isBackendOnline && API_BASE) {
    try {
      const res = await apiFetch("/api/subscriptions", {
        method: "POST",
        body: JSON.stringify(newSub)
      });
      if (res.ok) {
        const created = await res.json();
        if (created.subscription_id) newSub.id = created.subscription_id;
      }
    } catch (e) {}
  }

  localState.subscriptions.push(newSub);
  saveState();
  closeSubModal();

  // Настраиваем пуш-напоминание сразу после добавления подписки
  if (localState.settings?.push_enabled) {
    rescheduleAllNotifications(false);
  }

  showToast(`Подписка «${name}» добавлена (${selectedModalCard})`);
  switchTab("screen-home", 0);
}

// Авторизация по email / регистрация
async function handleLogin() {
  const email = (document.getElementById("loginEmail")?.value || "").trim();
  const password = (document.getElementById("loginPass")?.value || "").trim();

  if (!email) {
    showToast("Введите Email или нажмите «Продолжить как гость»");
    return;
  }

  if (API_BASE && !IS_NATIVE_APP && password) {
    try {
      const res = await fetch(`${API_BASE}/api/auth/login`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email, password })
      });
      if (res.ok) {
        const data = await res.json();
        localState.hasOnboarded = true;
        localState.authMode = "email";
        if (data.access_token) {
          localState.authToken = data.access_token;
        }
        if (data.user) {
          localState.user = { ...localState.user, ...data.user };
        }
        saveState();
        applyProfileAndSettingsUI();
        showToast(data.message || "Добро пожаловать в SubControl!");
        switchTab("screen-home", 0);
        return;
      }
      if (res.status === 400 || res.status === 401) {
        const err = await res.json().catch(() => ({}));
        showToast(err.detail || "Неверный email или пароль");
        return;
      }
    } catch (e) {}
  }

  const nameFromEmail = email.split("@")[0] || "Пользователь";
  localState.hasOnboarded = true;
  localState.authMode = "email";
  localState.user.email = email;
  if (localState.user.full_name === "Гость") {
    localState.user.full_name = nameFromEmail;
    localState.user.initials = computeInitials(nameFromEmail);
  }
  saveState();
  applyProfileAndSettingsUI();
  showToast(`Добро пожаловать в SubControl, ${localState.user.full_name}!`);
  switchTab("screen-home", 0);
}

function backToRegStep1() {
  const step1 = document.getElementById("regStep1");
  const step2 = document.getElementById("regStep2");
  const titleEl = document.getElementById("regScreenTitle");
  const codeInp = document.getElementById("regCodeInput");
  if (step1) step1.style.display = "block";
  if (step2) step2.style.display = "none";
  if (titleEl) titleEl.innerText = "Регистрация";
  if (codeInp) codeInp.value = "";
  if (regResendInterval) {
    clearInterval(regResendInterval);
    regResendInterval = null;
  }
}

function startRegResendTimer(seconds = 60) {
  const btn = document.getElementById("regResendBtn");
  if (!btn) return;
  if (regResendInterval) clearInterval(regResendInterval);

  let left = seconds;
  btn.disabled = true;
  btn.innerText = `Отправить повторно (${left} с)`;

  regResendInterval = setInterval(() => {
    left -= 1;
    if (left <= 0) {
      clearInterval(regResendInterval);
      regResendInterval = null;
      btn.disabled = false;
      btn.innerText = "Отправить код ещё раз";
    } else {
      btn.innerText = `Отправить повторно (${left} с)`;
    }
  }, 1000);
}

async function handleSendRegCode() {
  const nameVal = (document.getElementById("regName")?.value || "").trim() || "Пользователь";
  const email = (document.getElementById("regEmail")?.value || "").trim().toLowerCase();
  const password = (document.getElementById("regPass")?.value || "").trim();
  const confirm = (document.getElementById("regConfirm")?.value || "").trim();

  if (!email || !email.includes("@")) {
    showToast("Введите корректный Email");
    return;
  }
  if (password.length < 6) {
    showToast("Пароль должен быть не короче 6 символов");
    return;
  }
  if (password !== confirm) {
    showToast("Пароли не совпадают");
    return;
  }
  if (IS_NATIVE_APP || !API_BASE) {
    showToast("Для отправки кода подтверждения нужен запущенный сервер. В APK доступен гостевой режим.");
    return;
  }

  const sendBtn = document.getElementById("regSendCodeBtn");
  if (sendBtn) {
    sendBtn.disabled = true;
    sendBtn.innerText = "Отправляем код...";
  }

  try {
    const res = await fetch(`${API_BASE}/api/auth/send-code`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email, full_name: nameVal })
    });
    const data = await res.json().catch(() => ({}));

    if (!res.ok) {
      showToast(data.detail || "Не удалось отправить код на почту");
      return;
    }

    const step1 = document.getElementById("regStep1");
    const step2 = document.getElementById("regStep2");
    const titleEl = document.getElementById("regScreenTitle");
    const emailDisp = document.getElementById("regCodeEmailDisplay");
    const hintEl = document.getElementById("regCodeDeliveryHint");
    const codeInp = document.getElementById("regCodeInput");

    if (step1) step1.style.display = "none";
    if (step2) step2.style.display = "block";
    if (titleEl) titleEl.innerText = "Подтверждение почты";
    if (emailDisp) emailDisp.innerText = email;
    if (hintEl) {
      hintEl.innerText = data.delivery === "console"
        ? "Режим разработки (SMTP_PASSWORD пустой): 6-значный код выведен в консоль сервера."
        : "Письмо отправлено через Gmail. Проверьте входящие или папку «Спам». Код действует 10 минут.";
    }
    if (codeInp) {
      codeInp.value = "";
      setTimeout(() => codeInp.focus(), 100);
    }

    startRegResendTimer(data.cooldown_sec || 60);
    showToast(data.message || `Код отправлен на ${email}`);
  } catch (e) {
    showToast("Сервер недоступен. Запустите uvicorn subcontrol_mvp_backend:app --port 8000");
  } finally {
    if (sendBtn) {
      sendBtn.disabled = false;
      sendBtn.innerText = "Получить код на почту";
    }
  }
}

async function handleResendRegCode() {
  const nameVal = (document.getElementById("regName")?.value || "").trim() || "Пользователь";
  const email = (document.getElementById("regEmail")?.value || "").trim().toLowerCase();
  const btn = document.getElementById("regResendBtn");
  if (!email) return;

  if (btn) {
    btn.disabled = true;
    btn.innerText = "Отправляем...";
  }

  try {
    const res = await fetch(`${API_BASE}/api/auth/send-code`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email, full_name: nameVal })
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      showToast(data.detail || "Подождите немного перед повторной отправкой");
      if (btn) {
        btn.disabled = false;
        btn.innerText = "Отправить код ещё раз";
      }
      return;
    }
    startRegResendTimer(data.cooldown_sec || 60);
    showToast(data.message || "Новый код отправлен на почту");
  } catch (e) {
    showToast("Ошибка соединения с сервером");
    if (btn) {
      btn.disabled = false;
      btn.innerText = "Отправить код ещё раз";
    }
  }
}

async function handleConfirmRegister() {
  const nameVal = (document.getElementById("regName")?.value || "").trim() || "Пользователь";
  const email = (document.getElementById("regEmail")?.value || "").trim().toLowerCase();
  const password = (document.getElementById("regPass")?.value || "").trim();
  const confirm = (document.getElementById("regConfirm")?.value || "").trim();
  const code = (document.getElementById("regCodeInput")?.value || "").replace(/\D/g, "");

  if (code.length !== 6) {
    showToast("Введите 6-значный код из письма");
    return;
  }

  const confirmBtn = document.getElementById("regConfirmBtn");
  if (confirmBtn) {
    confirmBtn.disabled = true;
    confirmBtn.innerText = "Проверяем код...";
  }

  try {
    const res = await fetch(`${API_BASE}/api/auth/register`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        email,
        phone: "",
        password,
        confirm_password: confirm,
        full_name: nameVal,
        code
      })
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const detail = typeof data.detail === "string"
        ? data.detail
        : "Неверный код или некорректные данные";
      showToast(detail);
      return;
    }

    localState.hasOnboarded = true;
    localState.authMode = "email";
    if (data.access_token) {
      localState.authToken = data.access_token;
    }
    if (data.user) {
      localState.user = { ...localState.user, ...data.user };
    } else {
      localState.user.full_name = nameVal;
      localState.user.initials = computeInitials(nameVal);
      localState.user.email = email;
    }
    saveState();
    backToRegStep1();
    applyProfileAndSettingsUI();
    showToast(data.message || "Почта подтверждена! Аккаунт создан.");
    switchTab("screen-home", 0);
  } catch (e) {
    showToast("Ошибка соединения с сервером");
  } finally {
    if (confirmBtn) {
      confirmBtn.disabled = false;
      confirmBtn.innerText = "Подтвердить и создать аккаунт";
    }
  }
}

async function toggleSwitch(el) {
  el.classList.toggle("on");
  const isOn = el.classList.contains("on");
  if (!localState.settings) localState.settings = createFreshState().settings;

  if (el.id === "togPush") {
    localState.settings.push_enabled = isOn;
    if (isOn) {
      await ensurePushPermission();
    }
    rescheduleAllNotifications(isOn);
  }
  if (el.id === "togTrial") {
    localState.settings.trial_timer_enabled = isOn;
    rescheduleAllNotifications(false);
  }
  if (el.id === "togLimit") {
    localState.settings.limit_control_enabled = isOn;
  }

  saveState();
  syncSettingsToBackend();
  renderFromLocalState();
  hapticImpact();
  showToast("Настройки сохранены");
}

// Подписка на наш собственный сервис SubControl — сразу добавляется в список подписок!
async function upgradePremium() {
  if (localState.isPremium) {
    showToast("Тариф «SubControl Без рекламы» уже активен и отображается в ваших подписках");
    return;
  }

  const todayIso = getTodayIso();
  const nextIso = addOneMonthIso(todayIso);
  localState.isPremium = true;

  const alreadyHasOwn = localState.subscriptions.some(s => s.is_own_service || s.name === "SubControl Без рекламы");
  if (!alreadyHasOwn) {
    localState.subscriptions.unshift({
      id: Date.now(),
      name: "SubControl Без рекламы",
      price: 99,
      card_name: getUserCardLabels()[0] || "Без карты",
      connected_date: todayIso,
      next_payment_date: nextIso,
      billing_day: parseIso(nextIso).day,
      is_trial: false,
      is_zombie: false,
      is_own_service: true,
      cancel_deeplink: "#profile",
      icon_code: "SC",
      color_hex: "#00B87C"
    });
  }

  saveState();
  applyProfileAndSettingsUI();
  renderFromLocalState();
  rescheduleAllNotifications(false);

  if (isBackendOnline && API_BASE) {
    apiFetch("/api/profile/upgrade-premium", { method: "POST" }).catch(() => {});
  }

  showToast("SubControl Без рекламы (99 ₽/мес) подключён и добавлен в список подписок!");
}


// ==========================================================
// АНИМИРОВАННЫЙ SPLASH SCREEN, СВАЙП МОДАЛОК И УСТАНОВКА НА IPHONE
// ==========================================================
function hideSplashScreen() {
  const splash = document.getElementById("appSplash");
  if (!splash) return;
  setTimeout(() => {
    splash.classList.add("hidden");
    setTimeout(() => {
      if (splash.parentNode) splash.style.display = "none";
    }, 480);
  }, 1300);
}

function setupModalSwipeToClose() {
  const modalClosers = {
    yearCalendarModal: closeYearCalendarModal,
    subFormModal: closeSubModal,
    cardFormModal: closeCardModal,
    editProfileModal: closeEditProfileModal,
    googleLinkModal: closeGoogleLinkModal,
    installAppModal: closeInstallAppModal
  };

  Object.entries(modalClosers).forEach(([modalId, closeFn]) => {
    const overlay = document.getElementById(modalId);
    if (!overlay) return;
    const sheet = overlay.querySelector(".tg-cal-sheet, .sub-modal-sheet");
    if (!sheet) return;

    let startY = 0;
    let deltaY = 0;
    let armed = false;
    let dragging = false;

    sheet.addEventListener("touchstart", (e) => {
      const scrollable = sheet.querySelector(".tg-months-scroll") || sheet;
      const inHeader = Boolean(e.target.closest(".tg-cal-grabber, .tg-cal-header, .sub-modal-header"));
      if (!inHeader && scrollable.scrollTop > 1) {
        armed = false;
        return;
      }
      startY = e.touches[0].clientY;
      deltaY = 0;
      armed = true;
      dragging = false;
    }, { passive: true });

    sheet.addEventListener("touchmove", (e) => {
      if (!armed) return;
      deltaY = e.touches[0].clientY - startY;
      if (deltaY > 6) {
        if (!dragging) {
          dragging = true;
          sheet.classList.add("is-dragging");
        }
        sheet.style.transform = `translateY(${deltaY}px)`;
      } else if (deltaY < -6 && !dragging) {
        // Пользователь листает список вниз — не перехватываем жест
        armed = false;
      }
    }, { passive: true });

    const finishDrag = () => {
      if (!armed && !dragging) return;
      const shouldClose = dragging && deltaY > 85;
      armed = false;
      dragging = false;
      sheet.classList.remove("is-dragging");
      sheet.style.transform = "";
      if (shouldClose) {
        closeFn();
      }
      deltaY = 0;
    };

    sheet.addEventListener("touchend", finishDrag, { passive: true });
    sheet.addEventListener("touchcancel", finishDrag, { passive: true });
  });
}

function renderIosInstallBanner() {
  const box = document.getElementById("iosInstallBanner");
  const profileBtn = document.getElementById("installAppProfileBtn");

  if (profileBtn && (IS_NATIVE_APP || IS_STANDALONE_PWA)) {
    profileBtn.style.display = "none";
  }

  if (!box) return;
  const dismissed = localStorage.getItem(IOS_BANNER_DISMISSED_KEY) === "1";

  if (IS_IOS && !IS_STANDALONE_PWA && !IS_NATIVE_APP && !dismissed) {
    box.innerHTML = `
      <div class="ios-install-banner">
        <div class="ios-banner-text">
          <b>Установите на iPhone</b> — работает как обычное приложение без браузера
        </div>
        <div class="ios-banner-actions">
          <button type="button" class="ios-banner-btn" onclick="openInstallAppModal()">Как?</button>
          <button type="button" class="ios-banner-close" onclick="dismissIosInstallBanner()" title="Скрыть">✕</button>
        </div>
      </div>
    `;
  } else {
    box.innerHTML = "";
  }
}

function dismissIosInstallBanner() {
  try { localStorage.setItem(IOS_BANNER_DISMISSED_KEY, "1"); } catch (e) {}
  renderIosInstallBanner();
}

function openInstallAppModal() {
  const modal = document.getElementById("installAppModal");
  if (!modal) return;
  const nativeWrap = document.getElementById("installNativePromptWrap");
  if (nativeWrap) {
    nativeWrap.style.display = deferredInstallPrompt ? "block" : "none";
  }
  modal.classList.add("open");
  hapticImpact();
}

function closeInstallAppModal() {
  const modal = document.getElementById("installAppModal");
  if (modal) modal.classList.remove("open");
}

async function triggerNativeInstallPrompt() {
  if (!deferredInstallPrompt) return;
  deferredInstallPrompt.prompt();
  try {
    const choice = await deferredInstallPrompt.userChoice;
    if (choice && choice.outcome === "accepted") {
      showToast("SubControl установлен на экран «Домой»!");
      closeInstallAppModal();
    }
  } catch (e) {}
  deferredInstallPrompt = null;
}

window.addEventListener("beforeinstallprompt", (e) => {
  e.preventDefault();
  deferredInstallPrompt = e;
});

// ==========================================================
// ИНИЦИАЛИЗАЦИЯ ПРИ ЗАГРУЗКЕ
// ==========================================================
function initApp() {
  if (IS_NATIVE_APP) {
    document.body.classList.add("is-native");
  } else if (IS_STANDALONE_PWA) {
    document.body.classList.add("is-ios-standalone");
  }

  if (tg && tg.initDataUnsafe) {
    tg.ready();
    tg.expand();
    try {
      tg.setHeaderColor("#0A0D14");
      tg.setBackgroundColor("#0A0D14");
    } catch (e) {}

    if (tg.initDataUnsafe.user && localState.user.full_name === "Гость") {
      const u = tg.initDataUnsafe.user;
      const fullName = [u.first_name, u.last_name].filter(Boolean).join(" ") || "Гость";
      localState.user.full_name = fullName;
      localState.user.initials = computeInitials(fullName);
      saveState();
    }
  }

  if (!IS_NATIVE_APP && "serviceWorker" in navigator && (window.location.protocol === "https:" || window.location.hostname === "localhost")) {
    navigator.serviceWorker.register("./sw.js").catch(() => {});
  }

  checkDateRollover();
  applyProfileAndSettingsUI();
  renderProfileCards();
  renderIosInstallBanner();
  setupCalendarScrollInteractions();
  setupModalSwipeToClose();
  loadAuthConfig();
  hideSplashScreen();

  // Живое обновление имени в превью при вводе в модалке редактирования
  const editNameInp = document.getElementById("editProfileNameInput");
  if (editNameInp) {
    editNameInp.addEventListener("input", updateEditAvatarPreview);
  }

  // Автопроверка смены дня при возврате в приложение
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) checkDateRollover();
  });
  setInterval(checkDateRollover, 60000);

  // Первый запуск -> экран входа с гостевой кнопкой; повторные -> сразу Главная
  if (!localState.hasOnboarded) {
    openAuthScreen("screen-login");
    renderFromLocalState();
  } else {
    switchTab("screen-home", 0);
  }

  if (localState.subscriptions.length && localState.settings?.push_enabled) {
    rescheduleAllNotifications(false);
  }
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initApp);
} else {
  initApp();
}
