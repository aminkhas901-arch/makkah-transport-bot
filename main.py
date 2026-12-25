
import os
import re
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
    "التحويل إلى حساب الراجحي باسم أمين بخش"
)

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN غير موجود في Environment Variables")

bot = telebot.TeleBot(BOT_TOKEN)
app = Flask(__name__)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)

DB_NAME = "rides.db"
states = {}


# =========================
# قاعدة البيانات
# =========================

def db_connect():
    conn = sqlite3.connect(DB_NAME, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def setup_db():
    conn = db_connect()
    cur = conn.cursor()

    cur.execute("""
        CREATE TABLE IF NOT EXISTS drivers (
            user_id INTEGER PRIMARY KEY,
            name TEXT,
            phone TEXT,
            trial_until TEXT,
            paid_until TEXT
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS pending (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            plan_months INTEGER,
            amount INTEGER,
            status TEXT DEFAULT 'pending'
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS groups (
            chat_id INTEGER PRIMARY KEY,
            title TEXT
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS rides (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            passenger_id INTEGER NOT NULL,
            passenger_name TEXT,
            phone TEXT,
            pickup TEXT,
            destination TEXT,
            status TEXT DEFAULT 'open',
            created_at TEXT
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS ride_contacts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ride_id INTEGER NOT NULL,
            driver_id INTEGER NOT NULL,
            active INTEGER DEFAULT 1,
            created_at TEXT,
            UNIQUE(ride_id, driver_id)
        )
    """)

    conn.commit()
    conn.close()


def save_group(chat):
    if chat.type not in ("group", "supergroup"):
        return

    conn = db_connect()
    conn.execute(
        "INSERT OR REPLACE INTO groups (chat_id, title) VALUES (?, ?)",
        (chat.id, chat.title or "قروب مشاوير")
    )
    conn.commit()
    conn.close()


def active_driver(user_id):
    conn = db_connect()
    row = conn.execute(
        "SELECT * FROM drivers WHERE user_id=?",
        (user_id,)
    ).fetchone()
    conn.close()

    if not row:
        return False

    now = datetime.now()

    for field in ("trial_until", "paid_until"):
        value = row[field]

        if value:
            try:
                if datetime.fromisoformat(value) > now:
                    return True
            except ValueError:
                pass

    return False


def get_contact(contact_id):
    conn = db_connect()

    row = conn.execute("""
        SELECT
            rc.*,
            r.passenger_id,
            r.passenger_name,
            r.pickup,
            r.destination,
            r.status AS ride_status
        FROM ride_contacts rc
        JOIN rides r ON r.id = rc.ride_id
        WHERE rc.id=?
    """, (contact_id,)).fetchone()

    conn.close()
    return row


def chat_button(contact_id):
    markup = types.InlineKeyboardMarkup()

    markup.add(
        types.InlineKeyboardButton(
            "💬 فتح المحادثة / الرد",
            callback_data=f"select_chat_{contact_id}"
        ),
        types.InlineKeyboardButton(
            "🔒 إنهاء المحادثة",
            callback_data=f"endchat_{contact_id}"
        )
    )

    return markup


def driver_can_use_contact(user_id, contact):
    if user_id == contact["driver_id"]:
        return active_driver(user_id)

    return user_id == contact["passenger_id"]


def redact_phone_numbers(value):
    pattern = r"(?<!\d)(?:(?:\+?966|00966)\s?5\d{8}|05\d{8})(?!\d)"
    return re.sub(pattern, "[رقم محجوب]", value)


# =========================
# القوائم
# =========================

def main_menu():
    markup = types.InlineKeyboardMarkup(row_width=1)

    markup.add(
        types.InlineKeyboardButton(
            "🚗 التسجيل كسائق",
            callback_data="register_driver"
        ),
        types.InlineKeyboardButton(
            "📍 طلب مشوار",
            callback_data="request_ride"
        ),
        types.InlineKeyboardButton(
            "💳 أسعار الاشتراك",
            callback_data="plans"
        ),
        types.InlineKeyboardButton(
            "📋 حالة اشتراكي",
            callback_data="my_status"
        )
    )

    return markup


def plans_menu():
    markup = types.InlineKeyboardMarkup(row_width=1)

    markup.add(
        types.InlineKeyboardButton(
            "شهر واحد - 30 ريال",
            callback_data="plan_1"
        ),
        types.InlineKeyboardButton(
            "شهرين - 80 ريال",
            callback_data="plan_2"
        ),
        types.InlineKeyboardButton(
            "3 أشهر - 150 ريال",
            callback_data="plan_3"
        )
    )

    return markup


def phone_button():
    markup = types.ReplyKeyboardMarkup(
        resize_keyboard=True,
        one_time_keyboard=True
    )

    markup.add(
        types.KeyboardButton(
            "📱 مشاركة رقم الجوال",
            request_contact=True
        )
    )

    return markup


# =========================
# تشغيل البوت
# =========================
@bot.message_handler(commands=['admin'])
def admin_panel(message):
    if message.from_user.id != ADMIN_ID:
        return

    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(
        types.InlineKeyboardButton("📊 الإحصائيات", callback_data="admin_stats"),
        types.InlineKeyboardButton("👥 السائقون", callback_data="admin_drivers"),
        types.InlineKeyboardButton("💳 الاشتراكات", callback_data="admin_subscriptions"),
        types.InlineKeyboardButton("📢 القروبات", callback_data="admin_groups")
    )
@bot.callback_query_handler(func=lambda call: call.data.startswith("admin_"))
def admin_buttons(call):
    if call.from_user.id != ADMIN_ID:
        bot.answer_callback_query(call.id, "غير مصرح لك")
        return

    if call.data == "admin_stats":
        bot.answer_callback_query(call.id)
        bot.send_message(
            call.message.chat.id,
            "📊 إحصائيات مشاوير مكة\n\n"
            "سيتم ربط الإحصائيات الفعلية بقاعدة البيانات."
        )

    elif call.data == "admin_drivers":
        bot.answer_callback_query(call.id)
        bot.send_message(
            call.message.chat.id,
            "👥 قائمة السائقين\n\nسيتم ربطها بقاعدة البيانات."
        )

    elif call.data == "admin_subscriptions":
        bot.answer_callback_query(call.id)
        bot.send_message(
            call.message.chat.id,
            "💳 طلبات الاشتراك\n\nسيتم ربطها بقاعدة البيانات."
        )

    elif call.data == "admin_groups":
        bot.answer_callback_query(call.id)
        bot.send_message(
            call.message.chat.id,
            "📢 القروبات المسجلة\n\nسيتم ربطها بقاعدة البيانات."
        )
    bot.send_message(
        message.chat.id,
        "🛠 لوحة تحكم مشاوير مكة",
        reply_markup=markup
    )
@bot.message_handler(commands=["start"])
def start(message):
    if message.chat.type != "private":
        return

    states.pop(message.from_user.id, None)

    bot.send_message(
        message.chat.id,
        "أهلًا بك في بوت مشاوير مكة 🚗\n\n"
        "اختر الخدمة المطلوبة:",
        reply_markup=main_menu()
    )


# =========================
# تسجيل القروب
# =========================

@bot.message_handler(commands=["setgroup"])
def set_group_command(message):
    if message.chat.type not in ("group", "supergroup"):
        bot.reply_to(
            message,
            "استخدم هذا الأمر داخل قروب المشاوير."
        )
        return

    save_group(message.chat)

    bot.reply_to(
        message,
        "✅ تم تسجيل هذا القروب بنجاح.\n"
        "ستصل إليه طلبات المشاوير بإذن الله."
    )


@bot.message_handler(commands=["groups"])
def show_groups(message):
    if message.chat.type != "private":
        return

    if message.from_user.id != ADMIN_ID:
        return

    conn = db_connect()
    rows = conn.execute(
        "SELECT * FROM groups"
    ).fetchall()
    conn.close()

    if not rows:
        bot.send_message(
            message.chat.id,
            "لا توجد قروبات مسجلة حتى الآن."
        )
        return

    result = "📋 القروبات المسجلة:\n\n"

    for row in rows:
        result += (
            f"الاسم: {row['title']}\n"
            f"الرقم: {row['chat_id']}\n\n"
        )

    bot.send_message(message.chat.id, result)


# =========================
# أزرار البوت
# =========================

@bot.callback_query_handler(func=lambda call: True)
def callbacks(call):
    user_id = call.from_user.id
    data = call.data

    # فتح محادثة مع عميل
    if data.startswith("contact_ride_"):
        try:
            ride_id = int(data.replace("contact_ride_", ""))
        except ValueError:
            bot.answer_callback_query(call.id, "طلب غير صحيح.")
            return

        if not active_driver(user_id):
            bot.answer_callback_query(
                call.id,
                "اشتراكك أو تجربتك المجانية منتهية. جدد اشتراكك أولاً.",
                show_alert=True
            )
            return

        conn = db_connect()

        ride = conn.execute(
            "SELECT * FROM rides WHERE id=?",
            (ride_id,)
        ).fetchone()

        if not ride or ride["status"] != "open":
            conn.close()
            bot.answer_callback_query(
                call.id,
                "هذا الطلب غير متاح حالياً.",
                show_alert=True
            )
            return

        if ride["passenger_id"] == user_id:
            conn.close()
            bot.answer_callback_query(
                call.id,
                "لا يمكنك التواصل مع نفسك.",
                show_alert=True
            )
            return

        conn.execute("""
            INSERT OR IGNORE INTO ride_contacts
            (ride_id, driver_id, active, created_at)
            VALUES (?, ?, 1, ?)
        """, (
            ride_id,
            user_id,
            datetime.now().isoformat()
        ))

        conn.execute("""
            UPDATE ride_contacts
            SET active=1
            WHERE ride_id=? AND driver_id=?
        """, (ride_id, user_id))

        contact = conn.execute("""
            SELECT id FROM ride_contacts
            WHERE ride_id=? AND driver_id=?
        """, (ride_id, user_id)).fetchone()

        conn.commit()
        conn.close()

        contact_id = contact["id"]

        states[user_id] = {
            "step": "chat",
            "contact_id": contact_id
        }

        try:
            bot.send_message(
                ride["passenger_id"],
                "🚗 سائق مهتم بطلب مشوارك.\n\n"
                f"الانطلاق: {ride['pickup']}\n"
                f"الوجهة: {ride['destination']}\n\n"
                "يمكنك فتح المحادثة والرد عليه من الزر التالي:",
                reply_markup=chat_button(contact_id)
            )

            bot.send_message(
                user_id,
                "✅ تم فتح محادثتك مع العميل.\n\n"
                "اكتب رسالتك هنا وسيتم إرسالها للعميل عن طريق البوت.\n"
                "لن يظهر رقم جوالك أو رقم العميل.",
                reply_markup=chat_button(contact_id)
            )

            bot.answer_callback_query(
                call.id,
                "تم فتح المحادثة بنجاح."
            )

        except Exception:
            conn = db_connect()
            conn.execute(
                "UPDATE ride_contacts SET active=0 WHERE id=?",
                (contact_id,)
            )
            conn.commit()
            conn.close()

            bot.answer_callback_query(
                call.id,
                "تعذر الوصول للعميل. تأكد أنه بدأ البوت.",
                show_alert=True
            )

        return

    # اختيار محادثة معينة
    if data.startswith("select_chat_"):
        try:
            contact_id = int(data.replace("select_chat_", ""))
        except ValueError:
            bot.answer_callback_query(call.id, "محادثة غير صحيحة.")
            return

        contact = get_contact(contact_id)

        if not contact or not contact["active"]:
            bot.answer_callback_query(
                call.id,
                "هذه المحادثة منتهية.",
                show_alert=True
            )
            return

        if not driver_can_use_contact(user_id, contact):
            bot.answer_callback_query(
                call.id,
                "غير مسموح لك بدخول هذه المحادثة.",
                show_alert=True
            )
            return

        states[user_id] = {
            "step": "chat",
            "contact_id": contact_id
        }

        bot.answer_callback_query(
            call.id,
            "تم اختيار المحادثة. اكتب رسالتك الآن."
        )

        bot.send_message(
            user_id,
            "💬 المحادثة جاهزة. اكتب رسالتك الآن.",
            reply_markup=chat_button(contact_id)
        )
        return

    # إنهاء المحادثة
    if data.startswith("endchat_"):
        try:
            contact_id = int(data.replace("endchat_", ""))
        except ValueError:
            bot.answer_callback_query(call.id, "محادثة غير صحيحة.")
            return

        contact = get_contact(contact_id)

        if not contact:
            bot.answer_callback_query(call.id, "المحادثة غير موجودة.")
            return

        if user_id not in (
            contact["driver_id"],
            contact["passenger_id"]
        ):
            bot.answer_callback_query(
                call.id,
                "غير مسموح لك.",
                show_alert=True
            )
            return

        conn = db_connect()
        conn.execute(
            "UPDATE ride_contacts SET active=0 WHERE id=?",
            (contact_id,)
        )
        conn.commit()
        conn.close()

        for person_id in (
            contact["driver_id"],
            contact["passenger_id"]
        ):
            current = states.get(person_id, {})
            if current.get("contact_id") == contact_id:
                states.pop(person_id, None)

        other_id = (
            contact["passenger_id"]
            if user_id == contact["driver_id"]
            else contact["driver_id"]
        )

        try:
            bot.send_message(
                other_id,
                "🔒 تم إنهاء المحادثة من الطرف الآخر."
            )
        except Exception:
            logging.exception("تعذر إشعار الطرف الآخر بإنهاء المحادثة")

        bot.answer_callback_query(call.id, "تم إنهاء المحادثة.")

        try:
            bot.edit_message_reply_markup(
                call.message.chat.id,
                call.message.message_id,
                reply_markup=None
            )
        except Exception:
            pass

        bot.send_message(
            user_id,
            "🔒 انتهت المحادثة.",
            reply_markup=main_menu()
        )
        return

    # تسجيل سائق
    if data == "register_driver":
        states[user_id] = {"step": "driver_name"}

        bot.send_message(
            user_id,
            "اكتب اسمك:",
            reply_markup=types.ReplyKeyboardRemove()
        )

        bot.answer_callback_query(call.id)
        return

    # طلب مشوار
    if data == "request_ride":
        states[user_id] = {"step": "pickup"}

        bot.send_message(
            user_id,
            "📍 اكتب موقع الانطلاق:"
        )

        bot.answer_callback_query(call.id)
        return

    # الأسعار
    if data == "plans":
        bot.send_message(
            user_id,
            "💳 أسعار الاشتراك:\n\n"
            "🆓 تجربة مجانية للسائقين 5 أيام\n"
            "شهر واحد: 30 ريال\n"
            "شهران: 80 ريال\n"
            "3 أشهر: 150 ريال\n\n"
            "اختر الاشتراك:",
            reply_markup=plans_menu()
        )

        bot.answer_callback_query(call.id)
        return

    # حالة الاشتراك
    if data == "my_status":
        conn = db_connect()
        row = conn.execute(
            "SELECT * FROM drivers WHERE user_id=?",
            (user_id,)
        ).fetchone()
        conn.close()

        if not row:
            bot.send_message(
                user_id,
                "لم تسجل كسائق حتى الآن."
            )
        else:
            trial = row["trial_until"] or "غير متوفر"
            paid = row["paid_until"] or "غير متوفر"

            bot.send_message(
                user_id,
                "📋 حالة اشتراكك:\n\n"
                f"الاسم: {row['name']}\n"
                f"نهاية التجربة: {trial}\n"
                f"نهاية الاشتراك: {paid}\n"
            )

        bot.answer_callback_query(call.id)
        return

    # اختيار باقة
    if data.startswith("plan_"):
        try:
            months = int(data.split("_")[1])
        except (ValueError, IndexError):
            bot.answer_callback_query(call.id, "اختيار غير صحيح.")
            return

        amounts = {
            1: 30,
            2: 80,
            3: 150
        }

        if months not in amounts:
            bot.answer_callback_query(call.id, "الباقة غير صحيحة.")
            return

        amount = amounts[months]

        conn = db_connect()
        cur = conn.cursor()

        cur.execute(
            """
            INSERT INTO pending (user_id, plan_months, amount)
            VALUES (?, ?, ?)
            """,
            (user_id, months, amount)
        )

        request_id = cur.lastrowid
        conn.commit()
        conn.close()

        states[user_id] = {
            "step": "receipt",
            "request_id": request_id
        }

        bot.send_message(
            user_id,
            f"💳 قيمة الاشتراك: {amount} ريال\n\n"
            f"{PAYMENT_DETAILS}\n\n"
            "بعد التحويل أرسل صورة الإيصال هنا."
        )

        bot.answer_callback_query(call.id)
        return

    # موافقة أو رفض الإيصال
    if data.startswith("approve_") or data.startswith("reject_"):
        if user_id != ADMIN_ID:
            bot.answer_callback_query(
                call.id,
                "هذا الخيار للإدارة فقط.",
                show_alert=True
            )
            return

        action, request_id = data.split("_")
        request_id = int(request_id)

        conn = db_connect()
        cur = conn.cursor()

        request = cur.execute(
            "SELECT * FROM pending WHERE id=?",
            (request_id,)
        ).fetchone()

        if not request or request["status"] != "pending":
            conn.close()
            bot.answer_callback_query(
                call.id,
                "تمت معالجة هذا الطلب سابقًا."
            )
            return

        if action == "approve":
            months = request["plan_months"]
            driver_id = request["user_id"]

            driver = cur.execute(
                "SELECT * FROM drivers WHERE user_id=?",
                (driver_id,)
            ).fetchone()

            now = datetime.now()
            start_date = now

            if driver and driver["paid_until"]:
                try:
                    old_date = datetime.fromisoformat(
                        driver["paid_until"]
                    )
                    if old_date > now:
                        start_date = old_date
                except ValueError:
                    pass

            new_date = start_date + timedelta(days=30 * months)

            cur.execute(
                """
                UPDATE drivers
                SET paid_until=?
                WHERE user_id=?
                """,
                (new_date.isoformat(), driver_id)
            )

            cur.execute(
                "UPDATE pending SET status='approved' WHERE id=?",
                (request_id,)
            )

            conn.commit()
            conn.close()

            bot.send_message(
                driver_id,
                "✅ تمت الموافقة على إيصالك وتفعيل اشتراكك.\n"
                f"ينتهي الاشتراك بتاريخ: {new_date.strftime('%Y-%m-%d')}"
            )

            bot.answer_callback_query(call.id, "تمت الموافقة")

        else:
            cur.execute(
                "UPDATE pending SET status='rejected' WHERE id=?",
                (request_id,)
            )
            conn.commit()
            conn.close()

            bot.send_message(
                request["user_id"],
                "❌ لم تتم الموافقة على الإيصال.\n"
                "يرجى التواصل مع الإدارة."
            )

            bot.answer_callback_query(call.id, "تم الرفض")

        try:
            bot.edit_message_reply_markup(
                call.message.chat.id,
                call.message.message_id,
                reply_markup=None
            )
        except Exception:
            pass

        return

    bot.answer_callback_query(call.id)

# =========================
# استقبال رسائل المحادثات
# =========================

def is_selected_chat(message):
    if message.chat.type != "private":
        return False

    if message.content_type == "text":
        if message.text and message.text.startswith("/"):
            return False

    state = states.get(message.from_user.id, {})
    return state.get("step") == "chat"


@bot.message_handler(
    content_types=[
        "text",
        "photo",
        "video",
        "document",
        "audio",
        "voice",
        "sticker",
        "location",
        "contact",
        "animation",
        "video_note"
    ],
    func=is_selected_chat
)
def relay_chat_message(message):
    user_id = message.from_user.id
    state = states.get(user_id, {})
    contact_id = state.get("contact_id")

    contact = get_contact(contact_id)

    if not contact or not contact["active"]:
        states.pop(user_id, None)
        bot.send_message(
            user_id,
            "🔒 هذه المحادثة منتهية أو غير متاحة."
        )
        return

    if not driver_can_use_contact(user_id, contact):
        conn = db_connect()
        conn.execute(
            "UPDATE ride_contacts SET active=0 WHERE id=?",
            (contact_id,)
        )
        conn.commit()
        conn.close()

        states.pop(user_id, None)

        bot.send_message(
            user_id,
            "❌ انتهى اشتراك السائق أو لم يعد فعالاً.\n"
            "لا يمكن متابعة المحادثة قبل تجديد الاشتراك."
        )

        other_id = (
            contact["passenger_id"]
            if user_id == contact["driver_id"]
            else contact["driver_id"]
        )

        try:
            bot.send_message(
                other_id,
                "🔒 تم إيقاف المحادثة بسبب انتهاء صلاحية السائق."
            )
        except Exception:
            pass

        return

    if message.content_type != "text":
        bot.send_message(
            user_id,
            "⚠️ المحادثة النصية فقط حالياً.\n"
            "لا ترسل جهات اتصال أو صوراً أو ملفات."
        )
        return

    if not message.text.strip():
        return

    target_id = (
        contact["passenger_id"]
        if user_id == contact["driver_id"]
        else contact["driver_id"]
    )

    sender_label = (
        "🚗 رسالة من السائق:"
        if user_id == contact["driver_id"]
        else "👤 رسالة من العميل:"
    )

    safe_text = redact_phone_numbers(message.text)

    try:
        bot.send_message(
            target_id,
            sender_label + "\n\n" + safe_text,
            reply_markup=chat_button(contact_id)
        )

        bot.send_message(
            user_id,
            "✅ تم إرسال رسالتك.",
            reply_markup=chat_button(contact_id)
        )

    except Exception:
        logging.exception("فشل إرسال رسالة المحادثة")

        bot.send_message(
            user_id,
            "⚠️ تعذر إرسال الرسالة للطرف الآخر."
        )


# =========================
# استقبال النصوص العادية
# =========================

@bot.message_handler(
    content_types=["text"],
    func=lambda m: m.chat.type == "private"
)
def handle_text(message):
    user_id = message.from_user.id
    text_value = message.text.strip()

    if text_value.startswith("/"):
        return

    state = states.get(user_id)

    if not state:
        return

    step = state.get("step")

    # تسجيل اسم السائق
    if step == "driver_name":
        state["name"] = text_value
        state["step"] = "driver_phone"

        bot.send_message(
            user_id,
            "أرسل رقم جوالك بالضغط على زر مشاركة رقم الجوال:",
            reply_markup=phone_button()
        )

    # موقع الانطلاق للعميل
    elif step == "pickup":
        state["pickup"] = text_value
        state["step"] = "destination"

        bot.send_message(
            user_id,
            "📍 اكتب الوجهة المطلوبة:"
        )

    # الوجهة: إرسال الطلب مباشرة بدون رقم جوال
    elif step == "destination":
        pickup = state.get("pickup", "")
        destination = text_value

        finish_ride(
            message,
            pickup,
            destination
        )

        states.pop(user_id, None)

        bot.send_message(
            user_id,
            "القائمة الرئيسية:",
            reply_markup=main_menu()
        )


# =========================
# استقبال رقم جوال السائق فقط
# =========================

@bot.message_handler(content_types=["contact"])
def handle_contact(message):
    if message.chat.type != "private":
        return

    user_id = message.from_user.id
    state = states.get(user_id)

    if not state:
        return

    contact = message.contact

    if contact.user_id and contact.user_id != user_id:
        bot.send_message(
            user_id,
            "فضلاً شارك رقم جوالك أنت."
        )
        return

    phone = contact.phone_number

    if state.get("step") == "driver_phone":
        name = state.get("name", message.from_user.first_name)

        conn = db_connect()

        existing = conn.execute(
            "SELECT * FROM drivers WHERE user_id=?",
            (user_id,)
        ).fetchone()

        trial_until = (
            existing["trial_until"]
            if existing and existing["trial_until"]
            else (datetime.now() + timedelta(days=5)).isoformat()
        )

        paid_until = (
            existing["paid_until"]
            if existing and existing["paid_until"]
            else None
        )

        conn.execute("""
            INSERT INTO drivers
            (user_id, name, phone, trial_until, paid_until)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                name=excluded.name,
                phone=excluded.phone,
                trial_until=COALESCE(
                    drivers.trial_until,
                    excluded.trial_until
                ),
                paid_until=drivers.paid_until
        """, (
            user_id,
            name,
            phone,
            trial_until,
            paid_until
        ))

        conn.commit()
        conn.close()

        states.pop(user_id, None)

        bot.send_message(
            user_id,
            "✅ تم تسجيلك كسائق بنجاح!\n"
            "🎉 لديك تجربة مجانية لمدة 5 أيام.",
            reply_markup=types.ReplyKeyboardRemove()
        )

        try:
            bot.send_message(
                ADMIN_ID,
                "👤 تسجيل سائق جديد:\n\n"
                f"الاسم: {name}\n"
                f"الجوال: {phone}\n"
                f"رقم المستخدم: {user_id}"
            )
        except Exception:
            logging.exception("تعذر إرسال إشعار تسجيل السائق")

        bot.send_message(
            user_id,
            "القائمة الرئيسية:",
            reply_markup=main_menu()
        )


# =========================
# إرسال طلب المشوار بدون رقم العميل
# =========================

def finish_ride(message, pickup, destination):
    user_id = message.from_user.id

    passenger_name = (
        message.from_user.first_name or "راكب"
    )

    conn = db_connect()
    cur = conn.cursor()

    cur.execute("""
        INSERT INTO rides
        (passenger_id, passenger_name, phone, pickup, destination,
         status, created_at)
        VALUES (?, ?, NULL, ?, ?, 'open', ?)
    """, (
        user_id,
        passenger_name,
        pickup,
        destination,
        datetime.now().isoformat()
    ))

    ride_id = cur.lastrowid

    groups = conn.execute(
        "SELECT chat_id, title FROM groups"
    ).fetchall()

    drivers = conn.execute(
        "SELECT user_id FROM drivers"
    ).fetchall()

    conn.commit()
    conn.close()

    ride_text = (
        "🚗 طلب مشوار جديد - مشاوير مكة\n\n"
        f"🔢 رقم الطلب: {ride_id}\n"
        f"📍 الانطلاق: {pickup}\n"
        f"🏁 الوجهة: {destination}\n"
        f"👤 صاحب الطلب: {passenger_name}\n\n"
        "للتواصل مع العميل اضغط الزر بالأسفل."
    )

    markup = types.InlineKeyboardMarkup()

    markup.add(
        types.InlineKeyboardButton(
            "👤 دخول للعميل",
            callback_data=f"contact_ride_{ride_id}"
        )
    )

    group_sent = 0
    group_failed = 0
    driver_sent = 0
    driver_failed = 0

    # إرسال الطلب إلى القروبات
    for group in groups:
        try:
            bot.send_message(
                group["chat_id"],
                ride_text,
                reply_markup=markup
            )
            group_sent += 1

        except Exception:
            group_failed += 1
            logging.exception(
                "فشل إرسال الطلب إلى القروب %s",
                group["chat_id"]
            )

    # إرسال الطلب للسائقين أصحاب الاشتراك الفعال
    for driver in drivers:
        driver_id = driver["user_id"]

        if driver_id == user_id:
            continue

        if not active_driver(driver_id):
            continue

        try:
            bot.send_message(
                driver_id,
                ride_text,
                reply_markup=markup
            )
            driver_sent += 1

        except Exception:
            driver_failed += 1
            logging.exception(
                "فشل إرسال الطلب للسائق %s",
                driver_id
            )

    total_sent = group_sent + driver_sent

    if total_sent > 0:
        bot.send_message(
            user_id,
            "✅ تم استلام طلبك وإرساله.\n"
            "سيتمكن السائقون النشطون من التواصل معك عن طريق البوت."
        )
    else:
        bot.send_message(
            user_id,
            "⚠️ تم استلام طلبك، لكن تعذر إرساله حالياً.\n"
            "يرجى المحاولة لاحقاً أو التواصل مع الإدارة."
        )

    # تقرير الإدارة بدون رقم جوال العميل
    try:
        bot.send_message(
            ADMIN_ID,
            "📊 تقرير طلب مشوار جديد:\n\n"
            f"رقم الطلب: {ride_id}\n"
            f"الراكب: {passenger_name}\n"
            f"رقم المستخدم: {user_id}\n"
            f"الانطلاق: {pickup}\n"
            f"الوجهة: {destination}\n\n"
            f"القروبات المسجلة: {len(groups)}\n"
            f"تم الإرسال للقروبات: {group_sent}\n"
            f"فشل الإرسال للقروبات: {group_failed}\n\n"
            f"تم الإرسال للسائقين: {driver_sent}\n"
            f"فشل الإرسال للسائقين: {driver_failed}"
        )
    except Exception:
        logging.exception("تعذر إرسال تقرير الطلب للإدارة")


# =========================
# استقبال صورة الإيصال
# =========================

@bot.message_handler(
    content_types=["photo"],
    func=lambda m: m.chat.type == "private"
)
def handle_receipt(message):
    user_id = message.from_user.id
    state = states.get(user_id)

    if not state or state.get("step") != "receipt":
        return

    request_id = state.get("request_id")

    markup = types.InlineKeyboardMarkup(row_width=2)

    markup.add(
        types.InlineKeyboardButton(
            "✅ موافقة",
            callback_data=f"approve_{request_id}"
        ),
        types.InlineKeyboardButton(
            "❌ رفض",
            callback_data=f"reject_{request_id}"
        )
    )

    try:
        bot.send_photo(
            ADMIN_ID,
            message.photo[-1].file_id,
            caption=(
                "💳 إيصال اشتراك جديد\n\n"
                f"رقم المستخدم: {user_id}\n"
                f"رقم الطلب: {request_id}"
            ),
            reply_markup=markup
        )

        bot.send_message(
            user_id,
            "✅ تم استلام الإيصال وإرساله للإدارة.\n"
            "انتظر مراجعة الطلب."
        )

        states.pop(user_id, None)

    except Exception:
        logging.exception("تعذر إرسال الإيصال للإدارة")

        bot.send_message(
            user_id,
            "⚠️ حدث خطأ أثناء إرسال الإيصال.\n"
            "حاول مرة أخرى."
        )


# =========================
# مراقبة القروب والرسائل
# =========================

@bot.message_handler(
    content_types=[
        "text",
        "photo",
        "video",
        "document",
        "audio",
        "voice",
        "sticker",
        "location",
        "contact",
        "new_chat_members",
        "left_chat_member"
    ],
    func=lambda m: m.chat.type in ("group", "supergroup")
)
def monitor_group(message):
    save_group(message.chat)

    if message.from_user and message.from_user.id == bot.get_me().id:
        return

    if message.new_chat_members:
        for member in message.new_chat_members:
            try:
                bot.send_message(
                    ADMIN_ID,
                    "👋 عضو جديد انضم إلى قروب المشاوير:\n\n"
                    f"الاسم: {member.first_name}\n"
                    f"المستخدم: {member.id}\n"
                    f"القروب: {message.chat.title}"
                )
            except Exception:
                logging.exception("تعذر إشعار الإدارة بعضو جديد")

    if message.left_chat_member:
        try:
            bot.send_message(
                ADMIN_ID,
                "🚪 غادر عضو قروب المشاوير:\n"
                f"الاسم: {message.left_chat_member.first_name}\n"
                f"القروب: {message.chat.title}"
            )
        except Exception:
            logging.exception("تعذر إشعار الإدارة بمغادرة عضو")

    try:
        sender = (
            message.from_user.first_name
            if message.from_user
            else "عضو"
        )

        header = (
            "📩 رسالة جديدة من قروب مشاوير مكة\n\n"
            f"القروب: {message.chat.title}\n"
            f"المرسل: {sender}\n"
            f"رقم المستخدم: "
            f"{message.from_user.id if message.from_user else 'غير معروف'}"
        )

        if message.text:
            bot.send_message(
                ADMIN_ID,
                header + "\n\n" + message.text
            )

        elif message.caption:
            bot.send_message(
                ADMIN_ID,
                header + "\n\n" + message.caption
            )

        else:
            bot.send_message(
                ADMIN_ID,
                header
            )

        if message.content_type != "text":
            bot.copy_message(
                ADMIN_ID,
                message.chat.id,
                message.message_id
            )

    except Exception:
        logging.exception("تعذر إرسال رسالة القروب للإدارة")


# =========================
# صفحة Render
# =========================

@app.route("/")
def home():
    return "Makkah Transport Bot is Running!"


def run_web():
    port = int(os.environ.get("PORT", 10000))

    app.run(
        host="0.0.0.0",
        port=port,
        use_reloader=False
    )


# =========================
# تشغيل البرنامج
# =========================

def main():
    setup_db()

    threading.Thread(
        target=run_web,
        daemon=True
    ).start()

    logging.info("بدأ تشغيل بوت مشاوير مكة")

    lock_file = open("/tmp/makkah_bot.lock", "w")

    try:
        fcntl.flock(
            lock_file,
            fcntl.LOCK_EX | fcntl.LOCK_NB
        )
    except BlockingIOError:
        logging.error("هناك نسخة أخرى من البوت تعمل بالفعل")
        return

    bot.infinity_polling(
        skip_pending=True,
        timeout=30,
        long_polling_timeout=30
    )


if __name__ == "__main__":
    main()
