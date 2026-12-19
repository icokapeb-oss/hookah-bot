import logging
import os
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# ---------- Настройки (берутся из переменных Railway) ----------
TOKEN = os.getenv("TELEGRAM_TOKEN", "")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0") or 0)
DB_PATH = os.getenv("DB_PATH", "hookah.db")
TZ = ZoneInfo(os.getenv("TIMEZONE", "Europe/Amsterdam"))

logging.basicConfig(
    format="%(asctime)s - %(levelname)s - %(message)s", level=logging.INFO
)

# ---------- Кнопки ----------
BTN_NEW = "➕ Новый вкус"
BTN_HIST = "📜 История"
BTN_ALL = "👥 Все гости"
BTN_RECENT = "🆕 Новые гости"
BTN_FIND = "🔍 Найти гостя"
ALL_BUTTONS = {BTN_NEW, BTN_HIST, BTN_ALL, BTN_RECENT, BTN_FIND}


def menu(uid: int) -> ReplyKeyboardMarkup:
    rows = [[BTN_NEW, BTN_HIST]]
    if uid == ADMIN_ID:
        rows.append([BTN_ALL, BTN_RECENT])
        rows.append([BTN_FIND])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


# ---------- База данных ----------
def run(sql, params=()):
    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.execute(sql, params)
        rows = cur.fetchall()
        conn.commit()
        return rows
    finally:
        conn.close()


def init_db():
    folder = os.path.dirname(DB_PATH)
    if folder:
        os.makedirs(folder, exist_ok=True)
    run(
        """CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER UNIQUE NOT NULL,
            name TEXT NOT NULL,
            name_key TEXT UNIQUE NOT NULL,
            username TEXT,
            registered_at TEXT NOT NULL
        )"""
    )
    run(
        """CREATE TABLE IF NOT EXISTS entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            flavor TEXT NOT NULL,
            created_at TEXT NOT NULL
        )"""
    )


def now_str() -> str:
    return datetime.now(TZ).strftime("%d.%m.%Y %H:%M")


def get_user(uid: int):
    rows = run(
        "SELECT name, username, registered_at FROM users WHERE user_id = ?", (uid,)
    )
    return rows[0] if rows else None


def register_user(uid: int, name: str, username) -> bool:
    """False, если такое имя уже занято (без учёта регистра)."""
    try:
        run(
            "INSERT INTO users (user_id, name, name_key, username, registered_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (uid, name, name.casefold(), username, now_str()),
        )
        return True
    except sqlite3.IntegrityError:
        return False


def add_entry(uid: int, flavor: str) -> str:
    date = now_str()
    run(
        "INSERT INTO entries (user_id, flavor, created_at) VALUES (?, ?, ?)",
        (uid, flavor, date),
    )
    return date


def entries_text(uid: int, limit: int = 30) -> str:
    rows = run(
        "SELECT created_at, flavor FROM entries WHERE user_id = ? "
        "ORDER BY id DESC LIMIT ?",
        (uid, limit),
    )
    return "\n".join(f"• {d} — {f}" for d, f in rows)


def count_entries(uid: int) -> int:
    return run("SELECT COUNT(*) FROM entries WHERE user_id = ?", (uid,))[0][0]


def guest_card(uid: int) -> str:
    user = get_user(uid)
    if not user:
        return "Гость не найден."
    name, username, registered = user
    head = f"👤 {name}"
    if username:
        head += f" (@{username})"
    head += f"\n📅 Регистрация: {registered}\n📊 Записей: {count_entries(uid)}"
    body = entries_text(uid)
    text = head + ("\n\n" + body if body else "\n\nЗаписей пока нет.")
    return text[:4000]


def guests_keyboard(rows) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton(f"{name} · {cnt}", callback_data=f"g:{uid}")]
            for uid, name, cnt in rows
        ]
    )


GUESTS_SQL = (
    "SELECT u.user_id, u.name, COUNT(e.id) FROM users u "
    "LEFT JOIN entries e ON e.user_id = u.user_id "
    "GROUP BY u.user_id ORDER BY {order} LIMIT 50"
)


# ---------- Обработчики ----------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    context.user_data.clear()
    user = get_user(uid)
    if user:
        await update.message.reply_text(
            f"С возвращением, {user[0]}! 😊\nЧто хочешь сделать?",
            reply_markup=menu(uid),
        )
    else:
        await update.message.reply_text(
            "Привет! 👋 Я бот для записи вкусов кальяна.\n\n"
            "Напиши своё уникальное имя. Оно закрепится за твоим аккаунтом, "
            "и другой гость не сможет его занять:",
            reply_markup=menu(uid) if uid == ADMIN_ID else None,
        )


async def register_name(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str):
    tg = update.effective_user
    name = " ".join(text.split())
    if len(name) < 2 or len(name) > 30 or name.startswith("/") or name in ALL_BUTTONS:
        await update.message.reply_text(
            "Имя должно быть от 2 до 30 символов. Попробуй ещё раз:"
        )
        return
    if not register_user(tg.id, name, tg.username):
        await update.message.reply_text(
            f"Имя «{name}» уже занято 😕\n"
            "Придумай другое, например добавь фамилию или цифру:"
        )
        return
    await update.message.reply_text(
        f"Отлично, {name}! 🎉 Имя закреплено за тобой.\nЧто хочешь сделать?",
        reply_markup=menu(tg.id),
    )
    if ADMIN_ID and tg.id != ADMIN_ID:
        note = f"🆕 Новый гость: {name}"
        if tg.username:
            note += f" (@{tg.username})"
        try:
            await context.bot.send_message(ADMIN_ID, note)
        except Exception:
            logging.exception("Не удалось уведомить админа")


async def admin_buttons(update: Update, text: str, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if text == BTN_ALL:
        rows = run(GUESTS_SQL.format(order="u.name_key"))
        if not rows:
            await msg.reply_text("Гостей пока нет.")
            return
        await msg.reply_text(
            "👥 Все гости (нажми на имя, чтобы увидеть записи):",
            reply_markup=guests_keyboard(rows),
        )
    elif text == BTN_RECENT:
        rows = run(GUESTS_SQL.format(order="u.id DESC").replace("LIMIT 50", "LIMIT 15"))
        if not rows:
            await msg.reply_text("Гостей пока нет.")
            return
        await msg.reply_text(
            "🆕 Последние зарегистрированные гости:",
            reply_markup=guests_keyboard(rows),
        )
    elif text == BTN_FIND:
        context.user_data["step"] = "admin_search"
        await msg.reply_text("Напиши имя гостя (или часть имени):")


async def admin_search(update: Update, text: str):
    query = " ".join(text.split()).casefold()
    rows = run(GUESTS_SQL.format(order="u.name_key").replace("LIMIT 50", ""))
    found = [r for r in rows if query in r[1].casefold()]
    if not found:
        await update.message.reply_text("Никого не нашёл. Попробуй другое имя.")
    elif len(found) == 1:
        await update.message.reply_text(guest_card(found[0][0]))
    else:
        await update.message.reply_text(
            "Нашёл несколько гостей:", reply_markup=guests_keyboard(found[:50])
        )


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    text = (update.message.text or "").strip()
    is_admin = uid == ADMIN_ID
    step = context.user_data.get("step")

    # Кнопки админа
    if is_admin and text in (BTN_ALL, BTN_RECENT, BTN_FIND):
        context.user_data.pop("step", None)
        await admin_buttons(update, text, context)
        return
    if is_admin and step == "admin_search" and text not in (BTN_NEW, BTN_HIST):
        context.user_data.pop("step", None)
        await admin_search(update, text)
        return

    # Гость ещё не зарегистрирован: любой текст считаем именем
    user = get_user(uid)
    if user is None:
        await register_name(update, context, text)
        return

    name = user[0]

    if text == BTN_NEW:
        context.user_data["step"] = "add_flavor"
        await update.message.reply_text("Какой вкус кальяна тебе понравился? 💨")
    elif text == BTN_HIST:
        context.user_data.pop("step", None)
        body = entries_text(uid)
        if not body:
            await update.message.reply_text(
                f"📭 {name}, у тебя пока нет записей.\nНажми «{BTN_NEW}»!",
                reply_markup=menu(uid),
            )
        else:
            total = count_entries(uid)
            await update.message.reply_text(
                f"📜 История: {name}\n📊 Всего записей: {total}\n\n{body}"[:4000],
                reply_markup=menu(uid),
            )
    elif step == "add_flavor":
        flavor = " ".join(text.split())
        if len(flavor) < 2 or len(flavor) > 100:
            await update.message.reply_text(
                "Название вкуса должно быть от 2 до 100 символов. Попробуй ещё раз:"
            )
            return
        date = add_entry(uid, flavor)
        context.user_data.pop("step", None)
        await update.message.reply_text(
            "✅ Записано!\n\n"
            f"👤 Имя: {name}\n"
            f"💨 Вкус: {flavor}\n"
            f"📅 Дата: {date}",
            reply_markup=menu(uid),
        )
    else:
        await update.message.reply_text(
            "Выбери действие на клавиатуре:", reply_markup=menu(uid)
        )


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.from_user.id != ADMIN_ID:
        return
    try:
        uid = int(q.data.split(":")[1])
    except (IndexError, ValueError):
        return
    await q.message.reply_text(guest_card(uid))


def main():
    if not TOKEN:
        print("ОШИБКА: не задан TELEGRAM_TOKEN. Добавьте его в Variables на Railway.")
        return
    init_db()
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CallbackQueryHandler(on_callback, pattern=r"^g:"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    print("Бот запущен. Админ ID:", ADMIN_ID)
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
