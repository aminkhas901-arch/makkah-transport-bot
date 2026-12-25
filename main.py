import os
import re
import time
import sqlite3
import threading
import logging

from datetime import datetime, timedelta
from contextlib import contextmanager

from flask import Flask
import telebot

from telebot.types import (
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    ReplyKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardRemove
)

# =========================
# الإعدادات
# =========================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)
logger = logging.getLogger(__name__)

TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = 9191873693

BANK = "مصرف الراجحي"
ACCOUNT_NAME = "أمين بخش"
IBAN = os.getenv("BANK_IBAN", "يرجى طلب الآيبان من الإدارة")

DB = "drivers.db"

PLANS = {
    "1": ("شهر واحد", 30, 30),
    "2": ("شهران", 80, 60),
    "3": ("ثلاثة أشهر", 150, 90),
}

if not TOKEN:
    raise ValueError("BOT_TOKEN غير موجود في إعدادات Render")

bot = telebot.TeleBot(TOKEN)
app = Flask(__name__)


# =========================
# قاعدة البيانات
# =========================

@contextmanager
def db_session():
    db = sqlite3.connect(DB, timeout=20)
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def setup():
    with db_session() as db:

        db.execute("""
            CREATE TABLE IF NOT EXISTS drivers (
                user_id INTEGER PRIMARY KEY,
                trial_until TEXT,
                paid_until TEXT,
                selected_plan TEXT
            )
        """)

        columns = {
            row[1]
            for row in db.execute(
                "PRAGMA table_info(drivers)"
            ).fetchall()
        }

        new_columns = {
            "is_driver": "INTEGER DEFAULT 0",
            "phone": "TEXT",
            "full_name": "TEXT",
            "username": "TEXT"
        }

        for column, definition in new_columns.items():
            if column not in columns:
                db.execute(
                    f"ALTER TABLE drivers ADD COLUMN {column} {definition}"
                )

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

        db.execute("""
            CREATE TABLE IF NOT EXISTS user_states (
                user_id INTEGER PRIMARY KEY,
                state TEXT,
                pickup TEXT,
                destination TEXT
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS rides (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                passenger_id INTEGER,
                pickup TEXT,
                destination TEXT,
                phone TEXT,
                created_at TEXT,
                status TEXT DEFAULT 'sent'
            )
        """)

    logger.info("تم تجهيز قاعدة البيانات")


# =========================
# أدوات مساعدة
# =========================

def get_driver(user_id):
    with db_session() as db:
        return db.execute("""
            SELECT trial_until, paid_until, selected_plan,
                   is_driver, phone
            FROM drivers
            WHERE user_id=?
        """, (user_id,)).fetchone()


def active_until(user_id):
    driver = get_driver(user_id)

    if not driver or not driver[3]:
        return None

    now = datetime.now()
    dates = []

    for value in (driver[0], driver[1]):
        if value:
            try:
                date_value = datetime.fromisoformat(value)
                if date_value > now:
                    dates.append(date_value)
            except ValueError:
                logger.exception("تاريخ اشتراك غير صالح")

    return max(dates) if dates else None


def is_active(user_id):
    return active_until(user_id) is not None


def get_active_drivers():
    now = datetime.now()
    active = []

    with db_session() as db:
        rows = db.execute("""
            SELECT user_id, trial_until, paid_until
            FROM drivers
            WHERE is_driver=1
        """).fetchall()

    for user_id, trial, paid in rows:
        for value in (trial, paid):
            if value:
                try:
                    if datetime.fromisoformat(value) > now:
                        active.append(user_id)
                        break
                except ValueError:
                    pass

    return active


def set_state(user_id, state, pickup=None, destination=None):
    with db_session() as db:
        db.execute("""
            INSERT INTO user_states
                (user_id, state, pickup, destination)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                state=excluded.state,
                pickup=excluded.pickup,
                destination=excluded.destination
        """, (user_id, state, pickup, destination))


def get_state(user_id):
    with db_session() as db:
        return db.execute("""
            SELECT state, pickup, destination
            FROM user_states
            WHERE user_id=?
        """, (user_id,)).fetchone()


def clear_state(user_id):
    with db_session() as db:
        db.execute(
            "DELETE FROM user_states WHERE user_id=?",
            (user_id,)
        )


def main_menu():
    keyboard = InlineKeyboardMarkup()

    keyboard.add(
        InlineKeyboardButton(
            "🚗 التسجيل كسائق",
            callback_data="register_driver"
        )
    )

    keyboard.add(
        InlineKeyboardButton(
            "📍 طلب مشوار",
            callback_data="request_ride"
        )
    )

    keyboard.add(
        InlineKeyboardButton(
            "💰 أسعار الاشتراك",
            callback_data="prices"
        )
    )

    keyboard.add(
        InlineKeyboardButton(
            "📋 حالة اشتراكي",
            callback_data="status"
        )
    )

    return keyboard


def show_menu(chat_id):
    bot.send_message(
        chat_id,
        "أهلاً بك في بوت توصيل المشاوير 🚗\n\n"
        "اختر الخدمة التي تريدها:",
        reply_markup=main_menu()
    )


def contact_keyboard():
    keyboard = ReplyKeyboardMarkup(
        resize_keyboard=True,
        one_time_keyboard=True
    )
    keyboard.add(
        KeyboardButton(
            "📱 مشاركة رقم جوالي",
            request_contact=True
        )
    )
    return keyboard


def valid_phone(phone):
    phone = phone.replace(" ", "").replace("-", "")
    return bool(
        re.fullmatch(
            r"(?:\+?9665\d{8}|05\d{8}|5\d{8})",
            phone
        )
    )


# =========================
# تسجيل السائق
# =========================

def register_driver(message):
    user_id = message.from_user.id
    phone = message.contact.phone_number

    old = get_driver(user_id)

    if old and old[3]:
        trial_until = old[0]
    else:
        trial_until = (
            datetime.now() + timedelta(days=5)
        ).isoformat()

    with db_session() as db:
        db.execute("""
            INSERT INTO drivers (
                user_id, trial_until, is_driver,
                phone, full_name, username
            )
            VALUES (?, ?, 1, ?, ?, ?)

            ON CONFLICT(user_id) DO UPDATE SET
                trial_until=excluded.trial_until,
                is_driver=1,
                phone=excluded.phone,
                full_name=excluded.full_name,
                username=excluded.username
        """, (
            user_id,
            trial_until,
            phone,
            message.from_user.full_name,
            message.from_user.username
        ))

    clear_state(user_id)

    bot.send_message(
        message.chat.id,
        "🎉 تم تسجيلك كسائق بنجاح!\n\n"
        "🎁 حصلت على تجربة مجانية لمدة 5 أيام.\n"
        "تبدأ التجربة من وقت تسجيلك.\n\n"
        "بعد انتهاء التجربة تحتاج إلى اشتراك مدفوع "
        "حتى تصلك طلبات المشاوير.",
        reply_markup=ReplyKeyboardRemove()
    )

    show_menu(message.chat.id)


# =========================
# طلب المشاوير
# =========================

def begin_ride(message):
    set_state(
        message.from_user.id,
        "waiting_ride_pickup"
    )

    bot.send_message(
        message.chat.id,
        "📍 اكتب موقع الانطلاق:"
    )


def ask_ride_phone(chat_id):
    bot.send_message(
        chat_id,
        "📱 أرسل رقم جوالك بالضغط على زر مشاركة رقم جوالي.\n\n"
        "تنبيه: سيتم مشاركة رقمك ومعلومات المشوار "
        "مع السائقين الذين لديهم تجربة أو اشتراك فعّال.",
        reply_markup=contact_keyboard()
    )


def complete_ride(message, phone):
    user_id = message.from_user.id
    state = get_state(user_id)

    if not state:
        return

    pickup = state[1]
    destination = state[2]

    drivers = get_active_drivers()

    if not drivers:
        clear_state(user_id)

        bot.send_message(
            message.chat.id,
            "عذراً، لا يوجد حالياً سائقون لديهم اشتراك "
            "أو تجربة مجانية فعّالة.\n\n"
            "حاول مرة أخرى لاحقاً.",
            reply_markup=ReplyKeyboardRemove()
        )
        show_menu(message.chat.id)
        return

    with db_session() as db:
        cursor = db.execute("""
            INSERT INTO rides (
                passenger_id, pickup, destination,
                phone, created_at
            )
            VALUES (?, ?, ?, ?, ?)
        """, (
            user_id,
            pickup,
            destination,
            phone,
            datetime.now().isoformat()
        ))

        ride_id = cursor.lastrowid

    clear_state(user_id)

    ride_text = (
        "🚗 طلب مشوار جديد\n\n"
        f"رقم الطلب: {ride_id}\n"
        f"📍 الانطلاق: {pickup}\n"
        f"🏁 الوجهة: {destination}\n"
        f"📱 رقم الراكب: {phone}\n\n"
        "يمكنك التواصل مع الراكب مباشرة."
    )

    sent = 0

    for driver_id in drivers:
        try:
            bot.send_message(driver_id, ride_text)
            sent += 1
        except Exception:
            logger.exception(
                "تعذر إرسال الطلب للسائق %s",
                driver_id
            )

    bot.send_message(
        message.chat.id,
        "✅ تم إرسال طلب مشوارك للسائقين المؤهلين.\n"
        f"عدد السائقين الذين وصلهم الطلب: {sent}\n\n"
        "سيتواصل معك السائق مباشرة.",
        reply_markup=ReplyKeyboardRemove()
    )

    show_menu(message.chat.id)


# =========================
# بدء البوت
# =========================

@bot.message_handler(commands=["start"])
def start(message):
    try:
        show_menu(message.chat.id)
    except Exception:
        logger.exception("خطأ في /start")


@bot.message_handler(commands=["prices"])
def prices_command(message):
    show_plans(message.chat.id)


@bot.message_handler(commands=["help"])
def help_command(message):
    bot.reply_to(
        message,
        "اختر الخدمة من القائمة الرئيسية."
    )
    show_menu(message.chat.id)


# =========================
# الاشتراكات
# =========================

def show_plans(chat_id):
    keyboard = InlineKeyboardMarkup()

    keyboard.add(
        InlineKeyboardButton(
            "شهر واحد - 30 ريال",
            callback_data="plan:1"
        )
    )

    keyboard.add(
        InlineKeyboardButton(
            "شهران - 80 ريال",
            callback_data="plan:2"
        )
    )

    keyboard.add(
        InlineKeyboardButton(
            "3 أشهر - 150 ريال",
            callback_data="plan:3"
        )
    )

    bot.send_message(
        chat_id,
        "🎁 تجربة السائق المجانية: 5 أيام\n\n"
        "اختر باقة الاشتراك:",
        reply_markup=keyboard
    )


# =========================
# الأزرار
# =========================

@bot.callback_query_handler(func=lambda call: True)
def callbacks(call):
    data = call.data or ""
    user_id = call.from_user.id

    try:

        if data == "register_driver":
            driver = get_driver(user_id)

            if driver and driver[3]:
                bot.answer_callback_query(
                    call.id,
                    "أنت مسجل كسائق بالفعل."
                )
                return

            set_state(
                user_id,
                "waiting_driver_contact"
            )

            bot.answer_callback_query(call.id)

            bot.send_message(
                call.message.chat.id,
                "لإكمال تسجيلك كسائق، شارك رقم جوالك "
                "من الزر الموجود بالأسفل.",
                reply_markup=contact_keyboard()
            )
            return

        if data == "request_ride":
            bot.answer_callback_query(call.id)
            begin_ride(call.message)
            return

        if data == "prices":
            bot.answer_callback_query(call.id)
            show_plans(call.message.chat.id)
            return

        if data == "status":
            driver = get_driver(user_id)

            if not driver or not driver[3]:
                answer = (
                    "أنت غير مسجل كسائق.\n"
                    "سجل أولاً للحصول على تجربة 5 أيام."
                )
            else:
                until = active_until(user_id)

                if until:
                    answer = (
                        "اشتراكك أو تجربتك فعّالة حتى:\n"
                        + until.strftime("%Y-%m-%d")
                    )
                else:
                    answer = "انتهت تجربتك أو اشتراكك."

            bot.answer_callback_query(
                call.id,
                answer,
                show_alert=True
            )
            return

        if data.startswith("plan:"):
            driver = get_driver(user_id)

            if not driver or not driver[3]:
                bot.answer_callback_query(
                    call.id,
                    "سجل كسائق أولاً.",
                    show_alert=True
                )
                return

            key = data.split(":", 1)[1]

            if key not in PLANS:
                bot.answer_callback_query(
                    call.id,
                    "الباقة غير موجودة.",
                    show_alert=True
                )
                return

            name, price, days = PLANS[key]

            with db_session() as db:
                db.execute("""
                    UPDATE drivers
                    SET selected_plan=?
                    WHERE user_id=?
                """, (key, user_id))

            bot.send_message(
                call.message.chat.id,
                f"اخترت باقة: {name}\n"
                f"المبلغ: {price} ريال\n\n"
                f"البنك: {BANK}\n"
                f"اسم صاحب الحساب: {ACCOUNT_NAME}\n"
                f"الآيبان: {IBAN}\n\n"
                "بعد التحويل أرسل صورة الإيصال هنا.\n"
                "سيتم مراجعة التحويل قبل تفعيل الاشتراك."
            )

            bot.answer_callback_query(call.id)
            return

        # موافقة الإدارة أو رفض الإيصال

        if data.startswith("approve:") or data.startswith("reject:"):

            if user_id != ADMIN_ID:
                bot.answer_callback_query(
                    call.id,
                    "هذا الخيار للإدارة فقط.",
                    show_alert=True
                )
                return

            action, payment_text = data.split(":", 1)
            payment_id = int(payment_text)

            with db_session() as db:
                payment = db.execute("""
                    SELECT user_id, plan, price, days, status
                    FROM payments
                    WHERE id=?
                """, (payment_id,)).fetchone()

                if not payment or payment[4] != "pending":
                    bot.answer_callback_query(
                        call.id,
                        "تمت معالجة الطلب مسبقاً.",
                        show_alert=True
                    )
                    return

                driver_id, plan_name, price, days, status = payment

                if action == "approve":

                    row = db.execute("""
                        SELECT paid_until
                        FROM drivers
                        WHERE user_id=?
                    """, (driver_id,)).fetchone()

                    now = datetime.now()
                    base = now

                    if row and row[0]:
                        old = datetime.fromisoformat(row[0])
                        if old > now:
                            base = old

                    new_until = base + timedelta(days=days)

                    db.execute("""
                        UPDATE drivers
                        SET paid_until=?
                        WHERE user_id=?
                    """, (
                        new_until.isoformat(),
                        driver_id
                    ))

                    db.execute("""
                        UPDATE payments
                        SET status='approved'
                        WHERE id=?
                    """, (payment_id,))

                else:
                    db.execute("""
                        UPDATE payments
                        SET status='rejected'
                        WHERE id=?
                    """, (payment_id,))

            if action == "approve":
                try:
                    bot.send_message(
                        driver_id,
                        "✅ تمت الموافقة على تحويلك.\n"
                        "تم تفعيل اشتراكك بنجاح.\n"
                        f"ينتهي بتاريخ: {new_until.strftime('%Y-%m-%d')}"
                    )
                except Exception:
                    logger.exception("تعذر إشعار السائق")

                bot.answer_callback_query(
                    call.id,
                    "تم تفعيل الاشتراك."
                )

                bot.edit_message_caption(
                    "✅ تمت الموافقة على الإيصال.",
                    call.message.chat.id,
                    call.message.message_id
                )

            else:
                try:
                    bot.send_message(
                        driver_id,
                        "❌ لم تتم الموافقة على الإيصال.\n"
                        "يرجى التواصل مع الإدارة."
                    )
                except Exception:
                    logger.exception("تعذر إشعار السائق")

                bot.answer_callback_query(
                    call.id,
                    "تم رفض الإيصال."
                )

                bot.edit_message_caption(
                    "❌ تم رفض الإيصال.",
                    call.message.chat.id,
                    call.message.message_id
                )

            return

        bot.answer_callback_query(call.id)

    except Exception:
        logger.exception("خطأ في الأزرار")

        try:
            bot.answer_callback_query(
                call.id,
                "حدث خطأ. حاول مرة أخرى.",
                show_alert=True
            )
        except Exception:
            pass


# =========================
# استقبال أرقام الجوال
# =========================

@bot.message_handler(content_types=["contact"])
def contact_handler(message):
    user_id = message.from_user.id
    state = get_state(user_id)

    if not state:
        bot.reply_to(
            message,
            "لا يوجد طلب تسجيل أو مشوار قيد التنفيذ."
        )
        return

    contact = message.contact

    if contact.user_id and contact.user_id != user_id:
        bot.reply_to(
            message,
            "فضلاً شارك رقم جوالك أنت، وليس رقم شخص آخر."
        )
        return

    if state[0] == "waiting_driver_contact":
        register_driver(message)
        return

    if state[0] == "waiting_ride_phone":
        complete_ride(
            message,
            contact.phone_number
        )
        return


# =========================
# استقبال الإيصالات
# =========================

@bot.message_handler(content_types=["photo"])
def receipt(message):
    user_id = message.from_user.id

    try:
        driver = get_driver(user_id)

        if not driver or not driver[3]:
            bot.reply_to(
                message,
                "يجب التسجيل كسائق أولاً."
            )
            return

        selected = driver[2]

        if not selected or selected not in PLANS:
            bot.reply_to(
                message,
                "اختر الباقة أولاً من أسعار الاشتراك."
            )
            return

        with db_session() as db:
            pending = db.execute("""
                SELECT id
                FROM payments
                WHERE user_id=? AND status='pending'
            """, (user_id,)).fetchone()

            if pending:
                bot.reply_to(
                    message,
                    "لديك إيصال قيد المراجعة. انتظر رد الإدارة."
                )
                return

            name, price, days = PLANS[selected]

            cursor = db.execute("""
                INSERT INTO payments (
                    user_id, plan, price, days
                )
                VALUES (?, ?, ?, ?)
            """, (
                user_id,
                name,
                price,
                days
            ))

            payment_id = cursor.lastrowid

        keyboard = InlineKeyboardMarkup()

        keyboard.add(
            InlineKeyboardButton(
                "✅ موافقة",
                callback_data=f"approve:{payment_id}"
            ),
            InlineKeyboardButton(
                "❌ رفض",
                callback_data=f"reject:{payment_id}"
            )
        )

        caption = (
            "إيصال تحويل جديد\n"
            f"السائق: {message.from_user.full_name}\n"
            f"المعرف: {user_id}\n"
            f"الباقة: {name}\n"
            f"المبلغ: {price} ريال"
        )

        try:
            bot.send_photo(
                ADMIN_ID,
                message.photo[-1].file_id,
                caption=caption,
                reply_markup=keyboard
            )
        except Exception:
            with db_session() as db:
                db.execute("""
                    UPDATE payments
                    SET status='failed'
                    WHERE id=?
                """, (payment_id,))

            bot.reply_to(
                message,
                "تعذر إرسال الإيصال للإدارة. حاول مرة أخرى."
            )
            return

        bot.reply_to(
            message,
            "✅ وصل الإيصال للإدارة.\n"
            "انتظر مراجعة التحويل وتفعيل الاشتراك."
        )

    except Exception:
        logger.exception("خطأ في استقبال الإيصال")
        bot.reply_to(
            message,
            "تعذر استلام الإيصال حالياً."
        )


# =========================
# استقبال رسائل طلب المشوار
# =========================

@bot.message_handler(
    content_types=["text"],
    func=lambda message: not (message.text or "").startswith("/")
)
def text_handler(message):
    user_id = message.from_user.id
    state = get_state(user_id)

    if not state:
        return

    current_state = state[0]
    text = (message.text or "").strip()

    if current_state == "waiting_ride_pickup":

        if len(text) < 2:
            bot.reply_to(
                message,
                "اكتب موقع الانطلاق بشكل أوضح."
            )
            return

        set_state(
            user_id,
            "waiting_ride_destination",
            pickup=text
        )

        bot.reply_to(
            message,
            "🏁 اكتب الوجهة التي تريد الذهاب إليها:"
        )
        return

    if current_state == "waiting_ride_destination":

        if len(text) < 2:
            bot.reply_to(
                message,
                "اكتب الوجهة بشكل أوضح."
            )
            return

        set_state(
            user_id,
            "waiting_ride_phone",
            pickup=state[1],
            destination=text
        )

        ask_ride_phone(message.chat.id)
        return

    if current_state == "waiting_ride_phone":

        if not valid_phone(text):
            bot.reply_to(
                message,
                "رقم الجوال غير صحيح.\n"
                "أرسل رقم سعودي صحيح، أو شاركه من الزر."
            )
            return

        complete_ride(message, text)
        return


# =========================
# صفحات الخدمة
# =========================

@app.route("/")
def home():
    return "Bot service is running", 200


@app.route("/health")
def health():
    return "ok", 200


# =========================
# تشغيل البوت
# =========================

def run_bot():
    logger.info("بدء تشغيل البوت...")

    while True:
        try:
            bot.remove_webhook()

            logger.info(
                "تم حذف Webhook، بدء استقبال تحديثات تيليجرام..."
            )

            bot.infinity_polling(
                skip_pending=True,
                timeout=30,
                long_polling_timeout=30
            )

        except Exception:
            logger.exception(
                "انقطع الاتصال بالبوت. ستتم إعادة المحاولة."
            )
            time.sleep(5)


if __name__ == "__main__":
    setup()

    bot_thread = threading.Thread(
        target=run_bot,
        name="telegram-bot",
        daemon=True
    )

    bot_thread.start()

    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 10000)),
        threaded=True
    )
