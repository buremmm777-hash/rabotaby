# -*- coding: utf-8 -*-
import asyncio
import logging
import sqlite3
from datetime import datetime, timedelta

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (CallbackQuery, InlineKeyboardButton,
                           InlineKeyboardMarkup, Message)
from apscheduler.schedulers.asyncio import AsyncIOScheduler

# ============================ НАСТРОЙКИ ============================
BOT_TOKEN = "9018905830:AAEL7N294avY0W9NoClzPYpPOPtf2bmj6R0"
ADMIN_ID = 702060967
GROUP_ID = -1002645710826
GROUP_URL = "https://t.me/jobsminskbelaruschat"
DB_PATH = "jobs_pro.db"
CARD_NUMBER = "9112380124169477"
CARD_BANK = "Беларусбанк"

PRICE_POST = 15
PRICE_PIN = {24: 25, 72: 55, 168: 110}
PRICE_TURBO = 70
FREE_COOLDOWN_HOURS = 6

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("bot")

# ============================ ПОЛЯ КОНСТРУКТОРА ============================
VACANCY_FIELDS = [
    ("title",      "Название вакансии",      "Фасовка зелени",                              False),
    ("address",    "Адрес",                  "ул. Промышленная, 21Г",                        True),
    ("schedule",   "График",                 "Пн–Пт с 8:00 до 18:00, выходные Сб, Вс",       False),
    ("conditions", "Условия (опционально)",  "На складе прохладно (~+10 °С)",                True),
    ("pay",        "Оплата",                 "75 BYN за смену, раз в неделю",                 False),
    ("who",        "Кто нужен (опционально)","Девушки и мужчина",                             True),
    ("contacts",   "Контакты",               "+375445235629 (Viber/TG) — Александра",         False),
]
RESUME_FIELDS = [
    ("title",      "Сфера / специализация",  "Повар-кондитер",                                False),
    ("experience", "Опыт (опционально)",     "5 лет, есть медкнижка",                         True),
    ("schedule",   "Желаемый график",        "5/2, полный день",                              True),
    ("pay",        "Ожидаемая оплата",       "от 1500 BYN",                                   True),
    ("contacts",   "Контакты",               "@username / +375...",                           False),
]

# ============================ БАЗА ============================
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS users(
            user_id INTEGER PRIMARY KEY, name TEXT,
            consents INTEGER DEFAULT 0, free_left INTEGER DEFAULT 1,
            banned INTEGER DEFAULT 0, consent_msg_id INTEGER,
            next_free_at TEXT, created_at TEXT)""")
        try:
            conn.execute("ALTER TABLE users ADD COLUMN next_free_at TEXT")
        except sqlite3.OperationalError:
            pass
        conn.execute("""CREATE TABLE IF NOT EXISTS ads(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, text TEXT,
            status TEXT DEFAULT 'new', published_msg_id INTEGER, tariff TEXT,
            autopost INTEGER DEFAULT 0, raises_left INTEGER DEFAULT 0,
            next_raise TEXT, created_at TEXT)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS payments(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, ad_id INTEGER,
            tariff TEXT, amount REAL, status TEXT DEFAULT 'wait',
            check_file_id TEXT, created_at TEXT)""")

def get_user(conn, uid):
    conn.execute("INSERT OR IGNORE INTO users(user_id, created_at) VALUES(?,?)",
                 (uid, datetime.now().isoformat()))
    return conn.execute("SELECT * FROM users WHERE user_id=?", (uid,)).fetchone()

def set_consent_msg(conn, uid, msg_id):
    conn.execute("UPDATE users SET consent_msg_id=? WHERE user_id=?", (msg_id, uid))
    conn.commit()

def can_post_free(conn, uid):
    u = get_user(conn, uid)
    nf = u["next_free_at"] if "next_free_at" in u.keys() else None
    if not nf:
        return True
    try:
        return datetime.now() >= datetime.fromisoformat(nf)
    except Exception:
        return True

def consume_free(conn, uid):
    nxt = (datetime.now() + timedelta(hours=FREE_COOLDOWN_HOURS)).isoformat()
    conn.execute("UPDATE users SET next_free_at=? WHERE user_id=?", (nxt, uid))
    conn.commit()

def restore_free(conn, uid):
    """Вернуть право на бесплатное (если заявку отклонили)."""
    conn.execute("UPDATE users SET next_free_at=NULL WHERE user_id=?", (uid,))
    conn.commit()

def cancel_pending_ads(conn, uid, restore=True):
    """Закрыть старые заявки пользователя (new / wait_pay), чтобы не блокировали новую."""
    rows = conn.execute(
        "SELECT id, tariff FROM ads WHERE user_id=? AND status IN ('new','wait_pay')",
        (uid,)).fetchall()
    had_free = False
    for r in rows:
        if (r["tariff"] or "") == "free":
            had_free = True
        conn.execute("UPDATE ads SET status='cancelled' WHERE id=?", (r["id"],))
    # Неоплаченные платежи тоже закрываем
    conn.execute(
        "UPDATE payments SET status='cancelled' WHERE user_id=? AND status='wait'",
        (uid,))
    if restore and had_free:
        restore_free(conn, uid)
    else:
        conn.commit()

def free_status_text(u):
    nf = u["next_free_at"] if "next_free_at" in u.keys() else None
    if not nf:
        return "🆓 Бесплатное размещение доступно."
    try:
        nf_dt = datetime.fromisoformat(nf)
    except Exception:
        return "🆓 Бесплатное размещение доступно."
    now = datetime.now()
    if nf_dt <= now:
        return "🆓 Бесплатное размещение доступно."
    total = int((nf_dt - now).total_seconds())
    h, rem = divmod(total, 3600); m = rem // 60
    return f"⏳ Следующее бесплатное через {h} ч {m} мин."

def user_has_active_payment(conn, uid):
    now = datetime.now()
    rows = conn.execute(
        "SELECT tariff, created_at FROM payments WHERE user_id=? AND status='paid' ORDER BY id DESC",
        (uid,)).fetchall()
    for r in rows:
        try:
            created = datetime.fromisoformat(r["created_at"])
        except Exception:
            continue
        window = {"post": timedelta(hours=24), "free": timedelta(hours=24),
                  "pin24": timedelta(hours=24), "pin72": timedelta(hours=72),
                  "pin168": timedelta(hours=168), "turbo": timedelta(hours=48)}.get(
                  r["tariff"] or "", timedelta(hours=24))
        if now - created <= window:
            return True
    return False

# ============================ СБОРКА КРАСИВЫХ ПОСТОВ ============================
def esc(s):
    if not isinstance(s, str): return s or ""
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

def build_vacancy_html(d):
    title = esc(d.get("title", "—"))
    parts = [f"💼 <b>#Вакансия: {title}</b>"]
    if d.get("address"):    parts.append(f"📍 <b>Адрес:</b> {esc(d['address'])}")
    if d.get("schedule"):   parts.append(f"⏰ <b>График:</b> {esc(d['schedule'])}")
    if d.get("conditions"): parts.append(f"❗️ <b>Условия:</b> {esc(d['conditions'])}")
    if d.get("pay"):        parts.append(f"💰 <b>Оплата:</b> {esc(d['pay'])}")
    if d.get("who"):        parts.append(f"🔎 <b>Кто нужен:</b> {esc(d['who'])}")
    if d.get("contacts"):   parts.append(f"📲 <b>Контакты:</b>\n{esc(d['contacts'])}")
    return "\n\n".join(parts)

def build_resume_html(d):
    title = esc(d.get("title", "—"))
    parts = [f"🙋 <b>#Резюме: {title}</b>"]
    if d.get("experience"): parts.append(f"💼 <b>Опыт:</b> {esc(d['experience'])}")
    if d.get("schedule"):   parts.append(f"⏰ <b>График:</b> {esc(d['schedule'])}")
    if d.get("pay"):        parts.append(f"💰 <b>Ожидание:</b> {esc(d['pay'])}")
    if d.get("contacts"):   parts.append(f"📲 <b>Контакты:</b>\n{esc(d['contacts'])}")
    return "\n\n".join(parts)

# ============================ КЛАВИАТУРЫ ============================
def consents_kb(c):
    marks = ["✅" if c & (1 << i) else "▫️" for i in range(3)]
    titles = ["Правила чата", "Условия использования бота", "Обработку данных"]
    rows = [[InlineKeyboardButton(text=f"{marks[i]} {titles[i]}", callback_data=f"cons:{i}")]
            for i in range(3)]
    rows.append([InlineKeyboardButton(text="▶️ Продолжить", callback_data="cons:go")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def sub_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔗 Перейти в чат", url=GROUP_URL)],
        [InlineKeyboardButton(text="Я подписался ✅", callback_data="sub:check")]])

def main_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📢 Опубликовать объявление", callback_data="menu:publish")],
        [InlineKeyboardButton(text="💰 Тарифы", callback_data="menu:prices")],
        [InlineKeyboardButton(text="ℹ️ Как это работает", callback_data="menu:info")]])

def type_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💼 Вакансия", callback_data="type:vacancy")],
        [InlineKeyboardButton(text="🙋 Резюме", callback_data="type:resume")]])

def tariffs_kb(show_free=False):
    rows = []
    if show_free:
        rows.append([InlineKeyboardButton(
            text="🆓 Бесплатная публикация (1 раз / 6 ч)", callback_data="tar:free")])
    rows += [
        [InlineKeyboardButton(text=f"📢 Публикация вакансии — {PRICE_POST} BYN", callback_data="tar:post")],
        [InlineKeyboardButton(text=f"📌 Закреп 24 ч — {PRICE_PIN[24]} BYN", callback_data="tar:pin24")],
        [InlineKeyboardButton(text=f"📌 Закреп 3 дня — {PRICE_PIN[72]} BYN", callback_data="tar:pin72")],
        [InlineKeyboardButton(text=f"📌 Закреп неделя — {PRICE_PIN[168]} BYN", callback_data="tar:pin168")],
        [InlineKeyboardButton(text=f"🔥 Пакет «Турбо» — {PRICE_TURBO} BYN", callback_data="tar:turbo")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)

def pay_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💳 Я оплатил — прислать чек", callback_data="pay:send")]])

def claim_kb(pid):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Подтвердить", callback_data=f"cl:ok:{pid}"),
         InlineKeyboardButton(text="❌ Отклонить", callback_data=f"cl:no:{pid}")]])

def free_claim_kb(aid):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Опубликовать", callback_data=f"fc:ok:{aid}"),
         InlineKeyboardButton(text="❌ Отклонить", callback_data=f"fc:no:{aid}")]])

def admin_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📝 Пост-вакансия (конструктор)", callback_data="adm:post_vac")],
        [InlineKeyboardButton(text="📣 Произвольный пост в чат", callback_data="adm:post")],
        [InlineKeyboardButton(text="📣 Рассылка", callback_data="adm:bcast")],
        [InlineKeyboardButton(text="📊 Статистика", callback_data="adm:stats")]])

def field_kb(can_skip):
    rows = []
    if can_skip:
        rows.append([InlineKeyboardButton(text="⏭ Пропустить", callback_data="field:skip")])
    rows.append([
        InlineKeyboardButton(text="◀️ Отмена", callback_data="field:cancel"),
        InlineKeyboardButton(text="🏠 В меню", callback_data="field:home"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)

# ============================ ХЕЛПЕРЫ ============================
async def safe_edit(msg, text=None, reply_markup=None):
    try:
        if text is not None:
            await msg.edit_text(text, reply_markup=reply_markup)
        else:
            await msg.edit_reply_markup(reply_markup=reply_markup)
    except Exception:
        pass

async def safe_delete(chat_id, msg_id):
    try:
        await bot.delete_message(chat_id, msg_id)
    except Exception:
        pass

def post_link(msg_id):
    gid = str(GROUP_ID).replace("-100", "")
    return f"https://t.me/c/{gid}/{msg_id}"

def ad_footer():
    return f"\n\n—\n💬 Чат: {GROUP_URL}\n🤖 Разместить объявление: @jobsminsk_post_bot"

def post_kb():
    """Кнопка под опубликованным объявлением → переход в бота."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="📢 Разместить объявление",
            url="https://t.me/jobsminsk_post_bot?start=post")],
    ])

# ============================ FSM ============================
class St(StatesGroup):
    ad_field = State()
    admin_post = State()
    admin_bcast = State()
    pay_check = State()

dp = Dispatcher(storage=MemoryStorage())
scheduler = AsyncIOScheduler()

# ============================ ВХОД ============================
async def send_consents(bot, uid, name):
    conn = db()
    c = get_user(conn, uid)["consents"]
    m = await bot.send_message(uid, f"👋 {name}, добро пожаловать!\n\n"
                                    "Для работы нужно принять три условия:",
                               reply_markup=consents_kb(c))
    set_consent_msg(conn, uid, m.message_id)
    conn.close()

async def send_subscribe(bot, uid):
    await bot.send_message(uid,
        "🔒 Для доступа к боту подпишитесь на наш чат и нажмите «Я подписался ✅».",
        reply_markup=sub_kb())

async def send_menu(bot, uid, name):
    conn = db()
    u = get_user(conn, uid)
    conn.close()
    await bot.send_message(uid,
        f"✅ Готово, {name}!\n\n"
        f"📢 Одно бесплатное размещение — раз в {FREE_COOLDOWN_HOURS} часов.\n"
        f"{free_status_text(u)}",
        reply_markup=main_kb())

async def check_sub(bot, uid):
    try:
        member = await bot.get_chat_member(GROUP_ID, uid)
        return member.status in ("member", "administrator", "creator", "restricted")
    except Exception as e:
        log.info(f"[ERROR SUB] {uid}: {e}")
        return False

async def enter(bot, uid, name):
    conn = db()
    u = get_user(conn, uid)
    if u["banned"]:
        conn.close(); return await bot.send_message(uid, "⛔ Доступ закрыт.")
    if not u["consents"]:
        conn.close()
        if u["consent_msg_id"]:
            await safe_delete(uid, u["consent_msg_id"])
        return await send_consents(bot, uid, name)
    conn.close()
    if not await check_sub(bot, uid):
        return await send_subscribe(bot, uid)
    await send_menu(bot, uid, name)

@dp.message(CommandStart())
async def cmd_start(m: Message, state: FSMContext):
    log.info(f"[START] {m.from_user.id} {m.from_user.full_name}")
    await state.clear()
    await enter(bot, m.from_user.id, m.from_user.full_name)

# ============================ СОГЛАСИЯ / ПОДПИСКА ============================
@dp.callback_query(F.data.startswith("cons:"))
async def cb_consent(c: CallbackQuery):
    act = c.data.split(":")[1]
    conn = db(); uid = c.from_user.id
    u = get_user(conn, uid); cur = u["consents"]
    if act == "go":
        conn.close()
        if cur != 7:
            return await c.answer("Сначала отметьте все три пункта ✅", show_alert=True)
        await safe_delete(uid, u["consent_msg_id"])
        conn = db()
        conn.execute("UPDATE users SET consent_msg_id=NULL WHERE user_id=?", (uid,))
        conn.commit(); conn.close()
        if await check_sub(bot, uid):
            return await send_menu(bot, uid, c.from_user.full_name)
        return await send_subscribe(bot, uid)
    new = cur ^ (1 << int(act))
    conn.execute("UPDATE users SET consents=? WHERE user_id=?", (new, uid))
    conn.commit(); conn.close()
    await c.answer()
    await safe_edit(c.message, reply_markup=consents_kb(new))

@dp.callback_query(F.data == "sub:check")
async def cb_sub(c: CallbackQuery):
    if await check_sub(bot, c.from_user.id):
        await safe_delete(c.from_user.id, c.message.message_id)
        return await send_menu(bot, c.from_user.id, c.from_user.full_name)
    await c.answer("Не вижу подписки — подпишитесь и повторите.", show_alert=True)

# ============================ КОНСТРУКТОР ============================
@dp.callback_query(F.data == "menu:publish")
async def cb_publish(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await safe_edit(c.message, "Что публикуем?", reply_markup=type_kb())
    await c.answer()

@dp.callback_query(F.data == "type:vacancy")
async def cb_type_vac(c: CallbackQuery, state: FSMContext):
    # Всегда сначала заполняем анкету; тарифы предлагаем ПОСЛЕ предпросмотра
    await state.update_data(kind="vacancy", field_idx=0, admin=False)
    await state.set_state(St.ad_field)
    await ask_field(c.from_user.id, state)
    await c.answer()

@dp.callback_query(F.data == "type:resume")
async def cb_type_res(c: CallbackQuery, state: FSMContext):
    await state.update_data(kind="resume", field_idx=0, admin=False)
    await state.set_state(St.ad_field)
    await ask_field(c.from_user.id, state)
    await c.answer()

async def ask_field(chat_id, state: FSMContext):
    data = await state.get_data()
    idx = data["field_idx"]
    fields = VACANCY_FIELDS if data["kind"] == "vacancy" else RESUME_FIELDS
    key, title, example, optional = fields[idx]
    text = (f"<b>Шаг {idx+1}/{len(fields)}</b> — {title}\n\n"
            f"Например: <i>{example}</i>\n\n"
            f"<i>/cancel — отменить</i>")
    await bot.send_message(chat_id, text, reply_markup=field_kb(optional))

@dp.message(St.ad_field, F.text)
async def msg_field(m: Message, state: FSMContext):
    if m.text.strip().lower() in ("/cancel", "отмена"):
        await state.clear()
        return await m.answer("❌ Отменено", reply_markup=main_kb())
    data = await state.get_data()
    idx = data["field_idx"]
    fields = VACANCY_FIELDS if data["kind"] == "vacancy" else RESUME_FIELDS
    key = fields[idx][0]
    await state.update_data({key: m.text.strip(), "field_idx": idx + 1})
    await advance(m.chat.id, state)

@dp.callback_query(F.data == "field:skip")
async def cb_field_skip(c: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    if "field_idx" not in data or "kind" not in data:
        return await c.answer("Сессия устарела, /start", show_alert=True)
    await state.update_data({"field_idx": data["field_idx"] + 1})
    await safe_edit(c.message, "⏭ Пропущено")
    await advance(c.from_user.id, state)
    await c.answer()

@dp.callback_query(F.data == "field:cancel")
async def cb_field_cancel(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await safe_edit(c.message, "❌ Отменено", reply_markup=main_kb())
    await c.answer()

@dp.callback_query(F.data == "field:home")
async def cb_field_home(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await safe_edit(c.message, "🏠 Главное меню", reply_markup=main_kb())
    await c.answer()

async def advance(chat_id, state: FSMContext):
    data = await state.get_data()
    fields = VACANCY_FIELDS if data["kind"] == "vacancy" else RESUME_FIELDS
    if data["field_idx"] >= len(fields):
        return await finalize(chat_id, state, data)
    await ask_field(chat_id, state)

async def finalize(chat_id, state: FSMContext, data):
    is_admin = data.get("admin", False)
    kind = data["kind"]
    if kind == "vacancy":
        text = build_vacancy_html(data)
    else:
        text = build_resume_html(data)
    # предпросмотр
    await bot.send_message(chat_id,
        f"👀 <b>Предпросмотр:</b>\n\n{text}\n\n—\n<i>Так пост будет выглядеть в чате.</i>")
    if kind == "resume" or is_admin:
        # резюме и админ — публикуем сразу
        msg_id = await publish_ad(chat_id if not is_admin else ADMIN_ID, text,
                                  "resume_free" if kind == "resume" else "admin_free")
        await state.clear()
        await bot.send_message(chat_id,
            f"✅ Опубликовано в группе!\n{post_link(msg_id)}",
            reply_markup=main_kb())
        return
    # Вакансия: сохраняем текст и предлагаем тарифы ПОСЛЕ анкеты
    await state.update_data(text=text, kind="vacancy")
    conn = db()
    # Старые незавершённые заявки не должны ломать новую публикацию
    cancel_pending_ads(conn, chat_id, restore=True)
    free_ok = can_post_free(conn, chat_id)
    conn.close()
    if free_ok:
        msg = ("Выберите способ публикации:\n"
               f"🆓 Бесплатно — 1 раз в {FREE_COOLDOWN_HOURS} ч (модерация)\n"
               "или платный тариф (чек → проверка → публикация):")
    else:
        msg = (f"Бесплатное размещение уже использовано.\n"
               f"Следующее — через {FREE_COOLDOWN_HOURS} ч.\n"
               "Выберите платный тариф, оплатите и пришлите чек:")
    await bot.send_message(chat_id, msg, reply_markup=tariffs_kb(show_free=free_ok))
    # state не очищаем — текст нужен для tar:* handlers

# ============================ ПЛАТНЫЕ ТАРИФЫ ============================
@dp.callback_query(F.data == "menu:prices")
async def cb_prices(c: CallbackQuery):
    await safe_edit(c.message, tariffs_text(), reply_markup=tariffs_kb())
    await c.answer()

@dp.callback_query(F.data == "menu:info")
async def cb_info(c: CallbackQuery):
    await safe_edit(c.message,
        f"ℹ️ Одно размещение бесплатно — раз в {FREE_COOLDOWN_HOURS} часов.\n"
        "Дальше публикация и закреп — платные.\n"
        "Оплата: карта Беларусбанк, после оплаты пришлите фото чека — "
        "владелец подтвердит вручную.",
        reply_markup=main_kb())
    await c.answer()

@dp.callback_query(F.data == "menu:back")
async def cb_back(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await safe_edit(c.message, "👋 Главное меню.", reply_markup=main_kb())
    await c.answer()

def tariffs_text():
    return (f"💰 Тарифы:\n\n"
            f"📢 Публикация вакансии — {PRICE_POST} BYN\n"
            f"📌 Закреп 24 ч — {PRICE_PIN[24]} BYN\n"
            f"📌 Закреп 3 дня — {PRICE_PIN[72]} BYN\n"
            f"📌 Закреп неделя — {PRICE_PIN[168]} BYN\n"
            f"🔥 «Турбо»: пост + закреп 48 ч + поднятие — {PRICE_TURBO} BYN")

@dp.callback_query(F.data.startswith("tar:"))
async def cb_tariff(c: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    text = data.get("text") or (build_vacancy_html(data) if data.get("title") else "")
    if not text:
        return await c.answer("Сначала заполните вакансию через бота", show_alert=True)
    tariff = c.data.split(":")[1]
    uid = c.from_user.id

    # Бесплатный тариф — на модерацию
    if tariff == "free":
        conn = db()
        if not can_post_free(conn, uid):
            conn.close()
            await c.answer("Бесплатное уже использовано. Выберите платный тариф.", show_alert=True)
            return
        cancel_pending_ads(conn, uid, restore=False)
        cur = conn.execute(
            "INSERT INTO ads(user_id, text, status, tariff, created_at) VALUES(?,?,'new','free',?)",
            (uid, text, datetime.now().isoformat()))
        ad_id = cur.lastrowid
        # Списываем бесплатное СРАЗУ при подаче
        consume_free(conn, uid)
        conn.commit(); conn.close()
        await state.clear()
        await safe_edit(c.message,
            "📤 Заявка на бесплатную публикацию отправлена на модерацию. "
            "Обычно проверка занимает до 10 минут.\n"
            f"Следующее бесплатное — через {FREE_COOLDOWN_HOURS} ч.")
        try:
            await bot.send_message(ADMIN_ID,
                f"🆓 Заявка на бесплатную публикацию #{ad_id}\n"
                f"От: id {uid}\n\n"
                f"📝 <b>Как будет выглядеть пост:</b>\n\n{text}",
                reply_markup=free_claim_kb(ad_id))
        except Exception as e:
            log.error(f"[ERROR FREE CLAIM] {e}")
        await c.answer()
        return

    # Платные тарифы — оплата + чек
    conn = db()
    cancel_pending_ads(conn, uid, restore=True)
    cur = conn.execute(
        "INSERT INTO ads(user_id, text, status, tariff, created_at) VALUES(?,?,'wait_pay',?,?)",
        (uid, text, tariff, datetime.now().isoformat()))
    ad = cur.lastrowid
    conn.commit(); conn.close()
    await state.update_data(ad_id=ad, text=text)
    await state.set_state(St.pay_check)
    amount = {
        "post": PRICE_POST,
        "pin24": PRICE_PIN[24],
        "pin72": PRICE_PIN[72],
        "pin168": PRICE_PIN[168],
        "turbo": PRICE_TURBO,
    }.get(tariff, PRICE_POST)
    await safe_edit(c.message,
        f"💳 Оплата тарифа «{tariff}» — <b>{amount} BYN</b>\n\n"
        f"Переведите на карту:\n<code>{CARD_NUMBER}</code> ({CARD_BANK})\n\n"
        "После оплаты нажмите кнопку и пришлите <b>фото чека</b>.",
        reply_markup=pay_kb())
    await c.answer()

@dp.callback_query(F.data == "pay:send")
async def cb_pay_send(c: CallbackQuery):
    await c.answer("Пришлите фото чека 📎")

@dp.message(St.pay_check, F.photo)
async def msg_pay_check(m: Message, state: FSMContext):
    data = await state.get_data()
    ad_id = data.get("ad_id")
    conn = db()
    cur = conn.execute(
        "INSERT INTO payments(user_id, ad_id, tariff, status, check_file_id, created_at) "
        "VALUES(?,?,?,?,?,?)",
        (m.from_user.id, ad_id, None, "wait", m.photo[-1].file_id,
         datetime.now().isoformat()))
    pay_id = cur.lastrowid
    ad = conn.execute("SELECT tariff, text FROM ads WHERE id=?", (ad_id,)).fetchone()
    tariff_name = ad["tariff"] if ad else "unknown"
    ad_text = (ad["text"] if ad and ad["text"] else None) or data.get("text") or "—"
    conn.execute("UPDATE payments SET tariff=? WHERE id=?", (tariff_name, pay_id))
    conn.commit(); conn.close()
    await state.set_state(None)
    await m.answer("✅ Чек принят! Ожидайте подтверждения.")
    caption = (
        f"🧾 Оплата #{pay_id}\n"
        f"От: id {m.from_user.id} (@{m.from_user.username or '—'})\n"
        f"Тариф: {tariff_name}\n\n"
        f"👁 Текст объявления — следующим сообщением."
    )
    try:
        await bot.send_photo(ADMIN_ID, m.photo[-1].file_id,
            caption=caption[:1024],
            reply_markup=claim_kb(pay_id))
        await bot.send_message(
            ADMIN_ID,
            f"📝 <b>Как будет выглядеть пост (оплата #{pay_id}):</b>\n\n{ad_text}")
    except Exception as e:
        log.error(f"[ERROR CLAIM] {e}")

@dp.message(St.pay_check)
async def msg_pay_other(m: Message):
    await m.answer("Пришлите именно фото чека 📎 (/start — отмена)")

# ============================ РЕШЕНИЯ ВЛАДЕЛЬЦА ============================
@dp.callback_query(F.data.startswith("cl:"))
async def cb_claim(c: CallbackQuery):
    if c.from_user.id != ADMIN_ID:
        return await c.answer("Только для владельца.", show_alert=True)
    _, act, pid_s = c.data.split(":")
    pay_id = int(pid_s)
    conn = db()
    p = conn.execute("SELECT * FROM payments WHERE id=?", (pay_id,)).fetchone()
    if not p or p["status"] != "wait":
        conn.close(); return await c.answer("Уже обработана.", show_alert=True)
    if act == "no":
        conn.execute("UPDATE payments SET status='rejected' WHERE id=?", (pay_id,))
        if p["ad_id"]:
            conn.execute("UPDATE ads SET status='rejected' WHERE id=?", (p["ad_id"],))
        conn.commit(); conn.close()
        await safe_edit(c.message, (c.message.html_text or "") + "\n\n❌ Отклонено.")
        await c.answer("Отклонено.")
        try:
            await bot.send_message(p["user_id"],
                "❌ Оплата не подтверждена. Проверьте сумму и попробуйте снова — /start.")
        except Exception: pass
        return
    conn.execute("UPDATE payments SET status='paid' WHERE id=?", (pay_id,))
    conn.commit(); conn.close()
    await apply_service(c.bot, p["user_id"], p["ad_id"], p["tariff"])
    await safe_edit(c.message, (c.message.html_text or "") + "\n\n✅ Подтверждено.")
    await c.answer("Подтверждено!")

@dp.callback_query(F.data.startswith("fc:"))
async def cb_free_claim(c: CallbackQuery):
    if c.from_user.id != ADMIN_ID:
        return await c.answer("Только для владельца.", show_alert=True)
    _, act, aid_s = c.data.split(":")
    ad_id = int(aid_s)
    conn = db()
    ad = conn.execute("SELECT * FROM ads WHERE id=?", (ad_id,)).fetchone()
    if not ad or ad["status"] != "new":
        conn.close(); return await c.answer("Уже обработана.", show_alert=True)
    if act == "no":
        conn.execute("UPDATE ads SET status='rejected' WHERE id=?", (ad_id,))
        # Вернём бесплатное — заявка не прошла
        restore_free(conn, ad["user_id"])
        conn.commit(); conn.close()
        await safe_edit(c.message, (c.message.html_text or "") + "\n\n❌ Отклонено.")
        await c.answer("Отклонено.")
        try:
            await bot.send_message(ad["user_id"],
                "❌ Объявление отклонено модератором. Бесплатное размещение снова доступно. /start")
        except Exception: pass
        return
    # Кулдаун уже поставлен при подаче заявки — повторно не списываем
    conn.close()
    msg_id = await publish_ad(ad["user_id"], ad["text"], "free", ad_id=ad_id)
    await safe_edit(c.message, (c.message.html_text or "") + "\n\n✅ Опубликовано.")
    await c.answer("Опубликовано!")
    try:
        await bot.send_message(ad["user_id"],
            f"✅ Опубликовано!\n{post_link(msg_id)}")
    except Exception: pass

async def publish_ad(uid, text, tariff, ad_id=None):
    m = await bot.send_message(GROUP_ID, text + ad_footer(), reply_markup=post_kb())
    conn = db()
    if ad_id:
        conn.execute("UPDATE ads SET status='published', published_msg_id=?, tariff=? WHERE id=?",
                     (m.message_id, tariff, ad_id))
    else:
        conn.execute(
            "INSERT INTO ads(user_id, text, status, published_msg_id, tariff, created_at) "
            "VALUES(?,?,?,?,?,?)",
            (uid, text, "published", m.message_id, tariff, datetime.now().isoformat()))
    conn.commit(); conn.close()
    await notify_owner(bot, f"📤 Опубликовано\nТариф: {tariff}\n{post_link(m.message_id)}")
    return m.message_id

async def apply_service(b, uid, ad_id, tariff):
    conn = db()
    ad = conn.execute("SELECT * FROM ads WHERE id=?", (ad_id,)).fetchone()
    if ad is None:
        conn.close()
        return await notify_owner(b, f"⚠️ ad_id={ad_id} не найден")
    msg_id = ad["published_msg_id"]
    if msg_id is None:
        msg_id = await publish_ad(uid, ad["text"], tariff, ad_id=ad_id)
        conn = db()
    hours = {"pin24": 24, "pin72": 72, "pin168": 168, "turbo": 48}.get(tariff)
    if hours and msg_id:
        try:
            await bot.pin_chat_message(GROUP_ID, msg_id)
            scheduler.add_job(unpin_job, "date",
                              run_date=datetime.now() + timedelta(hours=hours),
                              args=[msg_id])
        except Exception as e:
            log.info(f"[ERROR PIN] {e}")
    if tariff == "turbo":
        conn.execute("UPDATE ads SET autopost=1, raises_left=1, next_raise=? WHERE id=?",
                     ((datetime.now() + timedelta(hours=24)).isoformat(), ad_id))
    conn.commit(); conn.close()
    await b.send_message(uid, "✅ Оплата подтверждена! Услуга активирована.")

async def unpin_job(msg_id):
    try:
        await bot.unpin_chat_message(GROUP_ID, message_id=msg_id)
    except Exception as e:
        log.info(f"[ERROR UNPIN] {e}")

async def notify_owner(b, text):
    try:
        await b.send_message(ADMIN_ID, text)
    except Exception as e:
        log.error(f"[ERROR OWNER] {e}")

# ============================ АВТОПОСТ ============================
async def autopost_tick():
    try:
        conn = db()
        rows = conn.execute("SELECT * FROM ads WHERE autopost=1 AND raises_left>0 AND next_raise<=?",
                            (datetime.now().isoformat(),)).fetchall()
        for ad in rows:
            try:
                m = await bot.send_message(GROUP_ID, ad["text"] + ad_footer(),
                                           reply_markup=post_kb())
                conn.execute("UPDATE ads SET raises_left=raises_left-1, next_raise=?, published_msg_id=? WHERE id=?",
                             ((datetime.now() + timedelta(hours=24)).isoformat(),
                              m.message_id, ad["id"]))
                conn.commit()
                await notify_owner(bot, f"🔁 Поднятие #{ad['id']}: {post_link(m.message_id)}")
            except Exception as e:
                log.error(f"[ERROR AUTOPOST] {e}")
        conn.close()
    except Exception as e:
        log.error(f"[ERROR AUTOPOST tick] {e}")

# ============================ МОДЕРАЦИЯ ГРУППЫ ============================
# ============================ МОДЕРАЦИЯ ГРУППЫ ============================
import re as _re

VACANCY_WORDS = (
    "вакансия", "вакансии", "требуется", "требуются", "требуеться",
    "ищем сотрудника", "ищем сотрудников", "ищем людей", "ищем работника",
    "нужен работник", "нужны работники", "нужен сотрудник", "нужны сотрудники",
    "нужен ", "нужна ", "нужны ", "на работу", "в смену", "на склад",
    "фасовка", "фасовщик", "упаковщик", "грузчик", "комплектовщик",
    "search job", "найм", "нанимаем", "зп ", "зарплата", "оплата ",
    "byn", "руб/смен", "за смену", "сменн", "подработка на",
    "требуется сотрудник", "требуется работник", "набор персонала",
    "открыта вакансия", "актуальная вакансия",
)
RESUME_WORDS = (
    "ищу работу", "резюме", "ищу подработку", "рассмотрю предложения",
    "рассмотрю вакансии",
)

# Жесткий скам, крипта, закладки, казино, 18+ (без слов из обычных вакансий)
SPAM_WORDS = (
    # крипта / инвестиции / TRON
    "крипт", "crypto", "bitcoin", "биткоин", "btc", "eth ", "ethereum",
    "usdt", "tether", "nft", "токен", "майнинг", "mining",
    "tron", "trx", "энергия tron", "energy tron", "0.01 trx",
    "инвест", "пассивный доход", "форекс", "forex",
    "сигналы на", "трейдинг", "trading signal",
    # наркотики / закладки
    "наркот", "закладк", "заклад", "мефедрон", "амфетамин", "кокаин",
    "героин", "mdma", "экстази", "спайс", "соль для ванн", "гашиш",
    "марихуан", "каннабис", "weed", "cocaine", "меф ", "скорость порошок",
    "клады ", "клад ", "гидра ", "hydra ", "omgshop", "kraken market",
    # казино / мошенничество / обнал / 18+
    "казино", "casino", "ставки на спорт", "1xbet", "букмекер",
    "взлом ", "накрутка", "накрути", "продам базу", "слив базы",
    "кардинг", "скам", "обнал", "обналич", "отмыв",
    "интим ", "эскорт", "проститу", "секс за", "индивидуалка",
    # прямой спам каналов/розыгрышей
    "подпишись на канал", "переходи по ссылке", "жми сюда",
    "розыгрыш iphone", "выигрыш гарантирован",
)

_EMAIL_RE = _re.compile(r"\b[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}\b", _re.IGNORECASE)

# Ссылки: протоколы, t.me/tg, www., домены верхнего уровня (после очистки email)
_LINK_RE = _re.compile(
    r"(?:https?://|www\.|t\.me/|telegram\.me/|tg://|"
    r"(?<![a-z0-9@._-])(?:[a-z0-9-]+\s*\.\s*)+(?:com|net|org|ru|by|io|me|cc|xyz|top|shop|info|pro|biz|online|site|club|pw|su|tk)\b)",
    _re.IGNORECASE,
)

def _extract_message_text(m: Message) -> str:
    chunks = []
    if m.text:
        chunks.append(m.text)
    if m.caption:
        chunks.append(m.caption)
    # Если сообщение переслано — берем текст и из него
    fwd = getattr(m, "forward_origin", None)
    if fwd is not None:
        fwd_text = getattr(fwd, "text", None) or getattr(fwd, "caption", None)
        if fwd_text:
            chunks.append(fwd_text)
    return "\n".join(chunks)

def _looks_like_vacancy(text: str) -> bool:
    t = (text or "").lower()
    if not t.strip():
        return False
    if any(w in t for w in RESUME_WORDS):
        return False
    return any(w in t for w in VACANCY_WORDS)

def _is_spam(text: str, message: Message = None):
    """Вернуть причину спама или None если чисто."""
    raw = text or ""
    # Убираем email, чтобы домен почты не определялся как ссылка
    cleaned_for_links = _EMAIL_RE.sub(" ", raw).lower()
    t = raw.lower()

    for w in SPAM_WORDS:
        if w in t:
            return f"слово «{w.strip()}»"

    # Подозрительные связки про «быстрые/легкие деньги» только при призыве к действию
    if ("быстрые деньги" in t or "лёгкий заработок" in t or "легкий заработок" in t) and (
        "в лс" in t or "в личку" in t or "пиши" in t or "ссылк" in t or "бот" in t
    ):
        return "сомнительное предложение заработка"

    if _LINK_RE.search(cleaned_for_links):
        return "ссылка"

    # Чужие боты вида @something_bot (наш бот разрешён); обычные @ники людей не режем
    for m_name in _re.findall(r"@([a-zA-Z0-9_]{4,})", t):
        low = m_name.lower()
        if low == "jobsminsk_post_bot":
            continue
        if low.endswith("bot") or low.endswith("_bot"):
            return f"бот @{m_name}"

    if message is not None:
        ents = list(message.entities or []) + list(message.caption_entities or [])
        for e in ents:
            if e.type in ("url", "text_link"):
                return "ссылка"

    return None

async def _punish_spam(m: Message, reason: str):
    uid = m.from_user.id if m.from_user else 0
    name = m.from_user.first_name if m.from_user else "?"
    await safe_delete(m.chat.id, m.message_id)
    log.info(f"[SPAM] deleted from {uid} ({reason}): {_extract_message_text(m)[:80]!r}")
    try:
        warn = await bot.send_message(
            m.chat.id,
            f"{name}, сообщение удалено: запрещены ссылки и спам "
            f"(крипта, закладки, казино и т.п.).")
        scheduler.add_job(warn.delete, "date",
                          run_date=datetime.now() + timedelta(minutes=1))
    except Exception as e:
        log.info(f"[SPAM] group warn error: {e}")
    try:
        if uid:
            await bot.send_message(
                uid,
                "⛔ Ваше сообщение в чате удалено.\n\n"
                "Запрещено:\n"
                "• любые ссылки\n"
                "• реклама крипты / казино\n"
                "• объявления про наркотики и закладки\n"
                "• мошенничество и скамы\n\n"
                "Чат только про работу. Вакансии — через @jobsminsk_post_bot")
    except Exception as e:
        log.info(f"[SPAM DM] {uid}: {e}")

async def _moderate_group_message(m: Message, text: str):
    """Спам → удалить. Вакансии: 1 бесплатная, дальше — только через бота."""
    if m.from_user is None or m.from_user.id == ADMIN_ID or m.from_user.is_bot:
        return
    try:
        member = await bot.get_chat_member(GROUP_ID, m.from_user.id)
        if member.status in ("administrator", "creator"):
            return
    except Exception as e:
        log.info(f"[GROUP MOD] get_chat_member error: {e}")

    full_text = text or _extract_message_text(m)

    # 1) Антиспам — для всех обычных участников
    reason = _is_spam(full_text, m)
    if reason:
        await _punish_spam(m, reason)
        return

    # 2) Лимит бесплатных вакансий в группе
    if not _looks_like_vacancy(full_text):
        return

    uid = m.from_user.id
    log.info(f"[GROUP MOD] vacancy-like from {uid}: {full_text[:80]!r}")
    conn = db()
    free_ok = can_post_free(conn, uid)
    paid = user_has_active_payment(conn, uid)

    if free_ok:
        consume_free(conn, uid)
        conn.close()
        try:
            await m.reply(
                "📢 Хотите разместить объявление красиво и с закрепом?\n"
                "Оформите через бота — анкета, тарифы, модерация.",
                reply_markup=post_kb())
        except Exception as e:
            log.info(f"[GROUP MOD] reply button error: {e}")
        try:
            warn = await m.answer(
                f"{m.from_user.first_name}, размещение бесплатно ✅\n"
                f"Следующее — через {FREE_COOLDOWN_HOURS} ч или через бота @jobsminsk_post_bot.")
            scheduler.add_job(warn.delete, "date",
                              run_date=datetime.now() + timedelta(seconds=30))
        except Exception as e:
            log.info(f"[GROUP MOD] warn error: {e}")
        return

    conn.close()
    if paid:
        return

    await safe_delete(m.chat.id, m.message_id)
    log.info(f"[GROUP MOD] deleted msg from {uid}")

    try:
        warn = await bot.send_message(
            m.chat.id,
            f"{m.from_user.first_name}, повторное размещение — только через бота "
            f"@jobsminsk_post_bot (анкета → оплата → проверка).")
        scheduler.add_job(warn.delete, "date",
                          run_date=datetime.now() + timedelta(seconds=30))
    except Exception as e:
        log.info(f"[GROUP MOD] group warn error: {e}")

    try:
        await bot.send_message(
            uid,
            "⛔ Вы уже использовали бесплатное размещение в чате.\n\n"
            f"Следующее бесплатное — через {FREE_COOLDOWN_HOURS} часов.\n\n"
            "Чтобы опубликовать ещё объявление сейчас:\n"
            "1. Откройте бота @jobsminsk_post_bot и нажмите /start\n"
            "2. Заполните анкету вакансии\n"
            "3. Выберите тариф и оплатите\n"
            "4. Пришлите фото чека\n"
            "5. После проверки админ опубликует пост\n\n"
            "Без оплаты повторные сообщения в чате удаляются.")
    except Exception as e:
        log.info(f"[GROUP MOD DM] не удалось написать {uid}: {e}")

@dp.message(F.chat.type.in_({"group", "supergroup"}), F.text)
async def group_moderation_text(m: Message):
    await _moderate_group_message(m, _extract_message_text(m))

@dp.message(F.chat.type.in_({"group", "supergroup"}), F.caption)
async def group_moderation_caption(m: Message):
    await _moderate_group_message(m, _extract_message_text(m))

@dp.message(F.chat.type.in_({"group", "supergroup"}), F.entities)
async def group_moderation_entities(m: Message):
    if m.text:
        return
    await _moderate_group_message(m, _extract_message_text(m))

# ============================ АДМИНКА ============================
@dp.message(Command("admin"))
async def cmd_admin(m: Message):
    if m.from_user.id != ADMIN_ID: return
    await m.answer("⚙️ Админ-панель:", reply_markup=admin_kb())

@dp.callback_query(F.data == "adm:stats")
async def cb_stats(c: CallbackQuery):
    conn = db()
    users = conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]
    ads = conn.execute("SELECT COUNT(*) c FROM ads").fetchone()["c"]
    paid = conn.execute("SELECT COUNT(*) c FROM payments WHERE status='paid'").fetchone()["c"]
    pending = conn.execute("SELECT COUNT(*) c FROM ads WHERE status='new'").fetchone()["c"]
    conn.close()
    await safe_edit(c.message,
        f"📊 Юзеров: {users}\nОбъявлений: {ads}\nОплачено: {paid}\nНа модерации: {pending}",
        reply_markup=admin_kb())
    await c.answer()

@dp.callback_query(F.data == "adm:post_vac")
async def cb_adm_post_vac(c: CallbackQuery, state: FSMContext):
    if c.from_user.id != ADMIN_ID:
        return await c.answer("Только для владельца.", show_alert=True)
    await state.update_data(kind="vacancy", field_idx=0, admin=True)
    await state.set_state(St.ad_field)
    await ask_field(ADMIN_ID, state)
    await safe_edit(c.message, "📝 Конструктор запущен — отвечайте в личке с ботом.")
    await c.answer()

@dp.callback_query(F.data == "adm:bcast")
async def cb_bcast(c: CallbackQuery, state: FSMContext):
    await state.set_state(St.admin_bcast)
    await safe_edit(c.message, "📣 Текст рассылки (или /start — отмена):")
    await c.answer()

@dp.callback_query(F.data == "adm:post")
async def cb_apost(c: CallbackQuery, state: FSMContext):
    await state.set_state(St.admin_post)
    await safe_edit(c.message, "📢 Отправьте текст — опубликую в чате.")
    await c.answer()

@dp.message(St.admin_bcast, F.text)
async def msg_bcast(m: Message, state: FSMContext):
    await state.set_state(None)
    conn = db()
    rows = conn.execute("SELECT user_id FROM users WHERE banned=0").fetchall()
    conn.close()
    sent = 0
    for r in rows:
        try:
            await bot.send_message(r["user_id"], m.text); sent += 1
        except Exception: pass
        await asyncio.sleep(0.05)
    await m.answer(f"📣 Отправлено: {sent}/{len(rows)}")

@dp.message(St.admin_post, F.text)
async def msg_admin_post(m: Message, state: FSMContext):
    await state.set_state(None)
    msg = await bot.send_message(GROUP_ID, m.text)
    await m.answer(f"✅ Опубликовано: {post_link(msg.message_id)}")

# ============================ СТАРТ ============================
async def main():
    init_db()
    log.info("=== Старт бота ===")
    await bot.delete_webhook(drop_pending_updates=True)
    scheduler.add_job(autopost_tick, "interval", hours=1)
    scheduler.start()
    await dp.start_polling(bot)

if __name__ == "__main__":
    try:
        from aiogram.client.default import DefaultBotProperties
        bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
    except ImportError:
        bot = Bot(BOT_TOKEN, parse_mode="HTML")
    asyncio.run(main())
