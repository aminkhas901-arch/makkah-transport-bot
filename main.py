import os
import telebot
from datetime import datetime, timedelta

TOKEN = os.getenv("BOT_TOKEN")
bot = telebot.TeleBot(TOKEN)

drivers = {}

@bot.message_handler(commands=['start'])
def start(message):
    bot.reply_to(
        message,
        "أهلاً بك في بوت توصيل المشاوير 🚗\n\n"
        "اختر الخدمة:\n"
        "/register تسجيل سائق\n"
        "/prices أسعار الاشتراك\n"
        "/help المساعدة"
    )

@bot.message_handler(commands=['prices'])
def prices(message):
    bot.reply_to(
        message,
        "💰 أسعار الاشتراك:\n\n"
        "🎁 أول 5 أيام مجاناً\n"
        "📅 شهر واحد: 20 ريال\n"
        "📅 ثلاثة أشهر: 130 ريال"
    )

@bot.message_handler(commands=['register'])
def register(message):
    drivers[message.from_user.id] = {
        "start": datetime.now(),
        "paid": False
    }
    bot.reply_to(message, "تم تسجيلك! لديك 5 أيام مجانية 🎉")

@bot.message_handler(commands=['help'])
def help(message):
    bot.reply_to(message, "للمساعدة تواصل مع إدارة البوت.")

bot.infinity_polling()
