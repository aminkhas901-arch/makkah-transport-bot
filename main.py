
import os
import sqlite3
import threading
from datetime import datetime, timedelta
from flask import Flask
import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton

TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = 9191873693

BANK = "مصرف الراجحي"
ACCOUNT_NAME = "أمين بخش"
IBAN = "ضع رقم الآيبان هنا"

if not TOKEN:
    raise ValueError("BOT_TOKEN غير موجود في إعدادات Render")

bot = telebot.TeleBot(TOKEN)
app = Flask(__name__)
DB = "drivers.db"

PLANS = {
    "1": ("شهر واحد", 30, 30),
    "2": ("شهران", 80, 60),
    "3": ("ثلاثة أشهر", 150, 90)
}

def connect():
    return sqlite3.connect(DB)

def setup():
    with connect() as db:
        db.execute("""
        CREATE TABLE IF NOT EXISTS drivers (
            user_id INTEGER PRIMARY KEY,
            trial_until TEXT,
            paid_until TEXT,
            selected_plan TEXT
        )
        """)
        db.execute("""
        CREATE TABLE IF NOT EXISTS payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            plan TEXT,
            price INTEGER,
            days INTEGER,
            status TEXT DEFAULT 'pending'
        )
        """)

def get_driver(user_id):
    with connect() as db:
        row = db.execute(
            "SELECT * FROM drivers WHERE user_id=?", (user_id,)
        ).fetchone()

        if not row:
            trial = datetime.now() + timedelta(days=5)
            db.execute(
                "INSERT INTO drivers (user_id, trial_until) VALUES (?, ?)",
                (user_id, trial.isoformat())
            )
            return trial.isoformat(), None, None

        return row[1], row[2], row[3]

def active_until(user_id):
    trial, paid, _ = get_driver(user_id)
    now = datetime.now()

    for date_text in (trial, paid):
        if date_text:
            date = datetime.fromisoformat(date_text)
            if date > now:
                return date
    return None

@bot.message_handler(commands=["start"])
def start(message):
    trial, paid, _ = get_driver(message.from_user.id)
    until = active_until(message.from_user.id)

    text = "أهلاً بك في بوت توصيل المشاوير 🚗\n\n"
    if until:
        text += "اشتراكك أو تجربتك فعّالة حتى:\n"
        text += until.strftime("%Y-%m-%d") + "\n\n"
    else:
        text += "انتهت تجربتك المجانية أو اشتراكك.\n\n"

    text += "اختر من القائمة:"
    keyboard = InlineKeyboardMarkup()
    keyboard.add(InlineKeyboardButton("💰 أسعار الاشتراك", callback_data="prices"))
    keyboard.add(InlineKeyboardButton("📋 حالة اشتراكي", callback_data="status"))
    bot.reply_to(message, text, reply_markup=keyboard)

@bot.message_handler(commands=["prices"])
def prices(message):
    show_plans(message.chat.id)

def show_plans(chat_id):
    keyboard = InlineKeyboardMarkup()
    keyboard.add(InlineKeyboardButton("شهر - 30 ريال", callback_data="plan:1"))
    keyboard.add(InlineKeyboardButton("شهران - 80 ريال", callback_data="plan:2"))
    keyboard.add(InlineKeyboardButton("3 أشهر - 150 ريال", callback_data="plan:3"))
    bot.send_message(
        chat_id,
        "🎁 أول 5 أيام مجاناً\n\nاختر باقة الاشتراك:",
        reply_markup=keyboard
    )

@bot.callback_query_handler(func=lambda call: True)
def callbacks(call):
    data = call.data
    user_id = call.from_user.id

    if data == "prices":
        show_plans(call.message.chat.id)
        bot.answer_callback_query(call.id)
        return

    if data == "status":
        until = active_until(user_id)
        if until:
            answer = "اشتراكك فعّال حتى " + until.strftime("%Y-%m-%d")
        else:
            answer = "لا يوجد اشتراك فعّال حالياً."
        bot.answer_callback_query(call.id, answer, show_alert=True)
        return

    if data.startswith("plan:"):
        key = data.split(":")[1]
        if key not in PLANS:
            bot.answer_callback_query(call.id, "الباقة غير موجودة")
            return

        name, price, days = PLANS[key]
        with connect() as db:
            db.execute(
                "UPDATE drivers SET selected_plan=? WHERE user_id=?",
                (key, user_id)
            )

        text = (
            f"اخترت باقة: {name}\n"
            f"المبلغ: {price} ريال\n\n"
            f"البنك: {BANK}\n"
            f"اسم صاحب الحساب: {ACCOUNT_NAME}\n"
            f"الآيبان: {IBAN}\n\n"
            "بعد التحويل أرسل صورة الإيصال هنا.\n"
            "سيتم مراجعة التحويل قبل تفعيل الاشتراك."
        )
        bot.send_message(call.message.chat.id, text)
        bot.answer_callback_query(call.id)
        return

    if data.startswith("approve:") or data.startswith("reject:"):
        if user_id != ADMIN_ID:
            bot.answer_callback_query(call.id, "هذا الخيار للإدارة فقط")
            return

        action, payment_id = data.split(":")
        payment_id = int(payment_id)

        with connect() as db:
            payment = db.execute(
                "SELECT user_id, plan, price, days, status "
                "FROM payments WHERE id=?", (payment_id,)
            ).fetchone()

            if not payment or payment[4] != "pending":
                bot.answer_callback_query(call.id, "تمت معالجة الطلب مسبقاً")
                return

            driver_id, plan, price, days, status = payment

            if action == "approve":
                row = db.execute(
                    "SELECT paid_until FROM drivers WHERE user_id=?",
                    (driver_id,)
                ).fetchone()

                now = datetime.now()
                base = now
                if row and row[0]:
                    old = datetime.fromisoformat(row[0])
                    if old > now:
                        base = old

                new_until = base + timedelta(days=days)
                db.execute(
                    "UPDATE drivers SET paid_until=? WHERE user_id=?",
                    (new_until.isoformat(), driver_id)
                )
                db.execute(
                    "UPDATE payments SET status='approved' WHERE id=?",
                    (payment_id,)
                )
            else:
                db.execute(
                    "UPDATE payments SET status='rejected' WHERE id=?",
                    (payment_id,)
                )

        if action == "approve":
            bot.send_message(
                driver_id,
                "✅ تمت الموافقة على تحويلك وتفعيل اشتراكك.\n"
                f"ينتهي الاشتراك بتاريخ {new_until.strftime('%Y-%m-%d')}"
            )
            bot.answer_callback_query(call.id, "تم تفعيل الاشتراك")
            bot.edit_message_caption(
                "✅ تمت الموافقة على الطلب.",
                call.message.chat.id,
                call.message.message_id
            )
        else:
            bot.send_message(
                driver_id,
                "❌ لم تتم الموافقة على الإيصال. يرجى التواصل مع الإدارة."
            )
            bot.answer_callback_query(call.id, "تم رفض الطلب")
            bot.edit_message_caption(
                "❌ تم رفض الطلب.",
                call.message.chat.id,
                call.message.message_id
            )

@bot.message_handler(content_types=["photo"])
def receipt(message):
    user_id = message.from_user.id
    trial, paid, selected = get_driver(user_id)

    if not selected:
        bot.reply_to(message, "اختر الباقة أولاً من /prices")
        return

    with connect() as db:
        pending = db.execute(
            "SELECT id FROM payments WHERE user_id=? AND status='pending'",
            (user_id,)
        ).fetchone()

        if pending:
            bot.reply_to(message, "لديك إيصال قيد المراجعة، انتظر رد الإدارة.")
            return

        name, price, days = PLANS[selected]
        cursor = db.execute(
            "INSERT INTO payments (user_id, plan, price, days) "
            "VALUES (?, ?, ?, ?)",
            (user_id, name, price, days)
        )
        payment_id = cursor.lastrowid

    keyboard = InlineKeyboardMarkup()
    keyboard.add(
        InlineKeyboardButton("✅ موافقة", callback_data=f"approve:{payment_id}"),
        InlineKeyboardButton("❌ رفض", callback_data=f"reject:{payment_id}")
    )

    caption = (
        f"إيصال تحويل جديد\n"
        f"السائق: {message.from_user.full_name}\n"
        f"المعرف: {user_id}\n"
        f"الباقة: {name}\n"
        f"المبلغ: {price} ريال"
    )

    bot.send_photo(
        ADMIN_ID,
        message.photo[-1].file_id,
        caption=caption,
        reply_markup=keyboard
    )
    bot.reply_to(message, "وصل الإيصال للإدارة، انتظر مراجعة التحويل.")

@bot.message_handler(commands=["help"])
def help_command(message):
    bot.reply_to(message, "للمساعدة تواصل مع إدارة البوت.")

@app.route("/")
def home():
    return "Bot is running"
bot.remove_webhook()
def run_bot():
    bot.infinity_polling(skip_pending=True)

if __name__ == "__main__":
    setup()
    threading.Thread(target=run_bot, daemon=True).start()
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 10000)))
