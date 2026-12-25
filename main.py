
import os
import sqlite3
import threading
import logging
import fcntl
from datetime import datetime, timedelta

import telebot
from telebot import types
from flask import Flask

# =========================
# الإعدادات
# =========================

BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = 9191873693

PAYMENT_DETAILS = os.getenv(
    "PAYMENT_DETAILS",
    "التحويل إلى حساب الراجحي باسم: أمين بخش\n"
    "للحصول على بيانات التحويل تواصل مع الإدارة."
)

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN غير موجود في إعدادات Render")

bot = telebot.TeleBot(BOT_TOKEN)
app = Flask(__name__)
logging.basicConfig(level=logging.INFO)

DB = "rides.db"
states = {}

# =========================
# قاعدة البيانات
# =========================

def db():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    return conn


def setup_db():
    with db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS drivers (
                user_id INTEGER PRIMARY KEY,
                name TEXT,
                phone TEXT,
                trial_until TEXT,
                paid_until TEXT
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS pending (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                plan_months INTEGER,
                amount INTEGER,
                status TEXT DEFAULT 'pending'
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS groups (
                chat_id INTEGER PRIMARY KEY,
                title TEXT
            )
        """)


def now():
    return datetime.now()


def date_value(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def active_driver(user_id):
    with db() as conn:
        driver = conn.execute(
            "SELECT * FROM drivers WHERE user_id=?",
            (user_id,)
        ).fetchone()

    if not driver:
        return False

    trial = date_value(driver["trial_until"])
    paid = date_value(driver["paid_until"])

    return bool(
        (trial and trial > now()) or
        (paid and paid > now())
    )


def save_group(chat):
    if chat.type not in ("group", "supergroup"):
        return

    with db() as conn:
        conn.execute("""
            INSERT OR REPLACE INTO groups (chat_id, title)
            VALUES (?, ?)
        """, (chat.id, chat.title or "قروب مشاوير مكة"))


# =========================
# القوائم
# =========================

def main_menu():
    markup = types.ReplyKeyboardMarkup(
        resize_keyboard=True
    )
    markup.row("🚗 التسجيل كسائق")
    markup.row("📍 طلب مشوار")
    markup.row("💰 أسعار الاشتراك", "📋 حالة اشتراكي")
    return markup


def plans_menu():
    markup = types.InlineKeyboardMarkup()

    markup.add(types.InlineKeyboardButton(
        "شهر - 30 ريال",
        callback_data="plan_1"
    ))

    markup.add(types.InlineKeyboardButton(
        "شهران - 80 ريال",
        callback_data="plan_2"
    ))

    markup.add(types.InlineKeyboardButton(
        "3 أشهر - 150 ريال",
        callback_data="plan_3"
    ))

    return markup


# =========================
# بدء البوت
# =========================

@bot.message_handler(commands=["start"])
def start(message):
    states.pop(message.from_user.id, None)

    bot.send_message(
        message.chat.id,
        "أهلًا بك في بوت مشاوير مكة 🚗\n\n"
        "اختر الخدمة التي تريدها:",
        reply_markup=main_menu()
    )


# =========================
# مراقبة القروبات
# =========================

@bot.message_handler(
    content_types=[
        "text", "photo", "audio", "document",
        "sticker", "video", "video_note",
        "voice", "location", "contact",
        "venue", "animation", "poll", "dice",
        "new_chat_members"
    ],
    func=lambda m: m.chat.type in ("group", "supergroup")
)
def monitor_group(message):

    save_group(message.chat)

    # إشعار الإدارة عند دخول أعضاء جدد
    if message.new_chat_members:
        for member in message.new_chat_members:
            if member.is_bot:
                continue

            try:
                bot.send_message(
                    ADMIN_ID,
                    "👤 عضو جديد دخل القروب\n\n"
                    f"الاسم: {member.first_name}\n"
                    f"المعرف: @{member.username or 'غير موجود'}\n"
                    f"ID: {member.id}\n"
                    f"القروب: {message.chat.title}"
                )
            except Exception:
                logging.exception("تعذر إشعار الإدارة")

        return

    sender = message.from_user

    if not sender or sender.is_bot:
        return

    username = (
        f"@{sender.username}"
        if sender.username else "لا يوجد"
    )

    content = message.text or message.caption or "رسالة أو مرفق"

    try:
        bot.send_message(
            ADMIN_ID,
            "📩 رسالة جديدة في قروب مشاوير مكة\n\n"
            f"القروب: {message.chat.title}\n"
            f"الاسم: {sender.first_name}\n"
            f"المعرف: {username}\n"
            f"رقم العضو: {sender.id}\n\n"
            f"الرسالة:\n{content}"
        )

        # نسخ الصور والملفات والمقاطع للإدارة
        if message.content_type != "text":
            bot.copy_message(
                ADMIN_ID,
                message.chat.id,
                message.message_id
            )

    except Exception:
        logging.exception("تعذر إرسال رسالة القروب للإدارة")


# =========================
# تسجيل السائق
# =========================

@bot.message_handler(
    func=lambda m: m.text == "🚗 التسجيل كسائق"
)
def register_driver(message):

    user_id = message.from_user.id

    with db() as conn:
        driver = conn.execute(
            "SELECT * FROM drivers WHERE user_id=?",
            (user_id,)
        ).fetchone()

    if driver:
        bot.send_message(
            message.chat.id,
            "أنت مسجل كسائق بالفعل ✅",
            reply_markup=main_menu()
        )
        return

    states[user_id] = "driver_phone"

    markup = types.ReplyKeyboardMarkup(
        resize_keyboard=True,
        one_time_keyboard=True
    )

    markup.add(types.KeyboardButton(
        "📱 مشاركة رقم الجوال",
        request_contact=True
    ))

    bot.send_message(
        message.chat.id,
        "لإكمال تسجيلك كسائق، شارك رقم جوالك:",
        reply_markup=markup
    )


@bot.message_handler(content_types=["contact"])
def receive_contact(message):

    user_id = message.from_user.id

    if not message.contact:
        return

    if message.contact.user_id != user_id:
        bot.send_message(
            message.chat.id,
            "فضلاً شارك رقم جوالك أنت."
        )
        return

    phone = message.contact.phone_number

    if states.get(user_id) == "driver_phone":

        trial_until = now() + timedelta(days=5)

        with db() as conn:
            conn.execute("""
                INSERT OR REPLACE INTO drivers
                (user_id, name, phone, trial_until, paid_until)
                VALUES (?, ?, ?, ?, NULL)
            """, (
                user_id,
                message.from_user.first_name,
                phone,
                trial_until.isoformat()
            ))

        states.pop(user_id, None)

        bot.send_message(
            message.chat.id,
            "تم تسجيلك كسائق بنجاح ✅\n"
            "بدأت تجربتك المجانية لمدة 5 أيام.\n"
            "ستصلك طلبات المشاوير المتاحة.",
            reply_markup=main_menu()
        )

    elif (
        isinstance(states.get(user_id), dict)
        and states[user_id].get("step") == "phone"
    ):
        finish_ride(message, phone)


# =========================
# طلب مشوار
# =========================

@bot.message_handler(
    func=lambda m: m.text == "📍 طلب مشوار"
)
def request_ride(message):

    states[message.from_user.id] = {
        "step": "pickup"
    }

    bot.send_message(
        message.chat.id,
        "📍 اكتب موقع الانطلاق:"
    )


def finish_ride(message, phone):

    user_id = message.from_user.id
    data = states.get(user_id)

    if not isinstance(data, dict):
        return

    pickup = data["pickup"]
    destination = data["destination"]

    states.pop(user_id, None)

    ride_text = (
        "🚗 طلب مشوار جديد\n\n"
        f"📍 الانطلاق: {pickup}\n"
        f"🏁 الوجهة: {destination}\n"
        f"📞 رقم الراكب: {phone}\n"
        f"👤 الراكب: {message.from_user.first_name}"
    )

    # إرسال الطلب إلى القروبات المسجلة
    with db() as conn:
        groups = conn.execute(
            "SELECT chat_id FROM groups"
        ).fetchall()

        drivers = conn.execute(
            "SELECT user_id FROM drivers"
        ).fetchall()

    for group in groups:
        try:
            bot.send_message(
                group["chat_id"],
                ride_text
            )
        except Exception:
            logging.exception("تعذر إرسال الطلب للقروب")

    # إرسال الطلب إلى السائقين أصحاب الاشتراكات النشطة
    sent = 0

    for driver in drivers:
        if active_driver(driver["user_id"]):
            try:
                bot.send_message(
                    driver["user_id"],
                    ride_text
                )
                sent += 1
            except Exception:
                logging.exception("تعذر إرسال الطلب للسائق")

    bot.send_message(
        message.chat.id,
        "تم إرسال طلبك للسائقين والقروب ✅\n"
        f"عدد السائقين الذين وصلهم الطلب: {sent}",
        reply_markup=main_menu()
    )


@bot.message_handler(
    func=lambda m: isinstance(
        states.get(m.from_user.id), dict
    )
)
def ride_steps(message):

    user_id = message.from_user.id
    data = states.get(user_id)

    if not isinstance(data, dict):
        return

    step = data.get("step")

    if step == "pickup":

        data["pickup"] = message.text
        data["step"] = "destination"

        bot.send_message(
            message.chat.id,
            "🏁 اكتب الوجهة:"
        )

    elif step == "destination":

        data["destination"] = message.text
        data["step"] = "phone"

        states[user_id] = data

        markup = types.ReplyKeyboardMarkup(
            resize_keyboard=True,
            one_time_keyboard=True
        )

        markup.add(types.KeyboardButton(
            "📱 مشاركة رقم الجوال",
            request_contact=True
        ))

        bot.send_message(
            message.chat.id,
            "📞 شارك رقم جوالك لإرساله للسائقين:",
            reply_markup=markup
        )


# =========================
# الاشتراكات
# =========================

@bot.message_handler(
    func=lambda m: m.text == "💰 أسعار الاشتراك"
)
def show_plans(message):

    bot.send_message(
        message.chat.id,
        "💰 أسعار اشتراك السائقين:\n\n"
        "✅ أول 5 أيام مجانًا\n"
        "شهر واحد: 30 ريال\n"
        "شهران: 80 ريال\n"
        "ثلاثة أشهر: 150 ريال\n\n"
        "اختر الاشتراك:",
        reply_markup=plans_menu()
    )


@bot.message_handler(
    func=lambda m: m.text == "📋 حالة اشتراكي"
)
def subscription_status(message):

    with db() as conn:
        driver = conn.execute(
            "SELECT * FROM drivers WHERE user_id=?",
            (message.from_user.id,)
        ).fetchone()

    if not driver:
        bot.send_message(
            message.chat.id,
            "لم تسجل كسائق حتى الآن."
        )
        return

    trial = date_value(driver["trial_until"])
    paid = date_value(driver["paid_until"])

    if paid and paid > now():
        status = (
            f"اشتراكك المدفوع ساري حتى: "
            f"{paid:%Y-%m-%d}"
        )

    elif trial and trial > now():
        status = (
            f"تجربتك المجانية تنتهي في: "
            f"{trial:%Y-%m-%d}"
        )

    else:
        status = (
            "انتهت تجربتك أو اشتراكك. "
            "اختر اشتراكًا للتجديد."
        )

    bot.send_message(
        message.chat.id,
        "📋 حالة اشتراكك:\n\n" + status,
        reply_markup=main_menu()
    )


@bot.callback_query_handler(
    func=lambda call: call.data.startswith("plan_")
)
def choose_plan(call):

    months = int(call.data.split("_")[1])
    prices = {1: 30, 2: 80, 3: 150}
    amount = prices[months]

    with db() as conn:
        driver = conn.execute(
            "SELECT * FROM drivers WHERE user_id=?",
            (call.from_user.id,)
        ).fetchone()

    if not driver:
        bot.answer_callback_query(
            call.id,
            "سجل كسائق أولًا."
        )
        return

    with db() as conn:
        cursor = conn.execute("""
            INSERT INTO pending
            (user_id, plan_months, amount)
            VALUES (?, ?, ?)
        """, (call.from_user.id, months, amount))

        payment_id = cursor.lastrowid

    bot.answer_callback_query(call.id)

    bot.send_message(
        call.message.chat.id,
        f"قيمة الاشتراك: {amount} ريال\n\n"
        f"{PAYMENT_DETAILS}\n\n"
        "بعد التحويل أرسل صورة الإيصال هنا."
    )

    states[call.from_user.id] = {
        "step": "receipt",
        "payment_id": payment_id
    }


# =========================
# استلام الإيصال ومراجعته
# =========================

@bot.message_handler(content_types=["photo"])
def receive_receipt(message):

    user_id = message.from_user.id
    data = states.get(user_id)

    if (
        not isinstance(data, dict)
        or data.get("step") != "receipt"
    ):
        bot.send_message(
            message.chat.id,
            "اختر الاشتراك أولًا ثم أرسل صورة الإيصال."
        )
        return

    payment_id = data["payment_id"]
    states.pop(user_id, None)

    with db() as conn:
        payment = conn.execute(
            "SELECT * FROM pending WHERE id=? AND user_id=?",
            (payment_id, user_id)
        ).fetchone()

    if not payment:
        bot.send_message(
            message.chat.id,
            "لم أجد طلب الاشتراك."
        )
        return

    markup = types.InlineKeyboardMarkup()

    markup.row(
        types.InlineKeyboardButton(
            "✅ موافقة",
            callback_data=f"approve_{payment_id}"
        ),
        types.InlineKeyboardButton(
            "❌ رفض",
            callback_data=f"reject_{payment_id}"
        )
    )

    bot.send_photo(
        ADMIN_ID,
        message.photo[-1].file_id,
        caption=(
            f"طلب اشتراك جديد رقم {payment_id}\n"
            f"المستخدم: {user_id}\n"
            f"المدة: {payment['plan_months']} شهر\n"
            f"المبلغ: {payment['amount']} ريال\n\n"
            "تحقق من وصول المبلغ في البنك قبل الموافقة."
        ),
        reply_markup=markup
    )

    bot.send_message(
        message.chat.id,
        "وصل الإيصال للإدارة للمراجعة ✅\n"
        "سيتم تفعيل الاشتراك بعد التحقق من التحويل.",
        reply_markup=main_menu()
    )


@bot.callback_query_handler(
    func=lambda call: call.data.startswith("approve_")
)
def approve_payment(call):

    if call.from_user.id != ADMIN_ID:
        bot.answer_callback_query(
            call.id,
            "غير مصرح لك."
        )
        return

    payment_id = int(call.data.split("_")[1])

    with db() as conn:

        payment = conn.execute(
            "SELECT * FROM pending WHERE id=? AND status='pending'",
            (payment_id,)
        ).fetchone()

        if not payment:
            bot.answer_callback_query(
                call.id,
                "الطلب غير متاح."
            )
            return

        driver = conn.execute(
            "SELECT * FROM drivers WHERE user_id=?",
            (payment["user_id"],)
        ).fetchone()

        if not driver:
            bot.answer_callback_query(
                call.id,
                "السائق غير موجود."
            )
            return

        current = now()
        old_paid = date_value(driver["paid_until"])

        start_date = (
            max(current, old_paid)
            if old_paid else current
        )

        new_date = start_date + timedelta(
            days=30 * payment["plan_months"]
        )

        conn.execute(
            "UPDATE drivers SET paid_until=? WHERE user_id=?",
            (new_date.isoformat(), payment["user_id"])
        )

        conn.execute(
            "UPDATE pending SET status='approved' WHERE id=?",
            (payment_id,)
        )

    bot.answer_callback_query(call.id, "تم التفعيل.")

    bot.edit_message_caption(
        "✅ تمت الموافقة على الاشتراك وتفعيله.",
        call.message.chat.id,
        call.message.message_id
    )

    bot.send_message(
        payment["user_id"],
        f"تم تفعيل اشتراكك بنجاح ✅\n"
        f"ينتهي في: {new_date:%Y-%m-%d}"
    )


@bot.callback_query_handler(
    func=lambda call: call.data.startswith("reject_")
)
def reject_payment(call):

    if call.from_user.id != ADMIN_ID:
        bot.answer_callback_query(
            call.id,
            "غير مصرح لك."
        )
        return

    payment_id = int(call.data.split("_")[1])

    with db() as conn:

        payment = conn.execute(
            "SELECT * FROM pending WHERE id=? AND status='pending'",
            (payment_id,)
        ).fetchone()

        if not payment:
            bot.answer_callback_query(
                call.id,
                "الطلب غير متاح."
            )
            return

        conn.execute(
            "UPDATE pending SET status='rejected' WHERE id=?",
            (payment_id,)
        )

    bot.answer_callback_query(call.id, "تم الرفض.")

    bot.edit_message_caption(
        "❌ تم رفض طلب الاشتراك.",
        call.message.chat.id,
        call.message.message_id
    )

    bot.send_message(
        payment["user_id"],
        "تعذر قبول الإيصال. يرجى التواصل مع الإدارة."
    )


# =========================
# صفحة فحص Render
# =========================

@app.route("/")
def home():
    return "Makkah Rides Bot is running"


def run_web():
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 10000))
    )


# =========================
# تشغيل البوت
# =========================

if __name__ == "__main__":

    setup_db()

    lock_file = open("/tmp/makkah_bot.lock", "w")

    try:
        fcntl.flock(
            lock_file,
            fcntl.LOCK_EX | fcntl.LOCK_NB
        )
    except BlockingIOError:
        raise RuntimeError(
            "هناك نسخة أخرى من البوت تعمل بالفعل"
        )

    threading.Thread(
        target=run_web,
        daemon=True
    ).start()

    logging.info("بدأ تشغيل بوت مشاوير مكة")

    bot.infinity_polling(
        skip_pending=True,
        timeout=30,
        long_polling_timeout=30
    )
