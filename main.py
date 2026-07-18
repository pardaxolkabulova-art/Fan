#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================================
  EDU-LINGUA AI BOT
  Ta'lim va Til o'rganish Telegram boti
============================================================================

  Ushbu bot ikkita asosiy yo'nalishda ishlaydi:

    1) INTERAKTIV TIL O'RGATUVCHI
       - Har kuni foydalanuvchiga 5 ta yangi chet tili so'zini yuboradi
       - So'zlarni ovozli (audio) talaffuz qilishni so'raydi va tekshiradi
       - Kichik testlar (viktorina) orqali bilimni mustahkamlaydi
       - Streak (ketma-ket kunlar), ball va daraja tizimi mavjud

    2) AI REPETITOR (barcha fanlar bo'yicha)
       - Foydalanuvchi matematika, fizika, kimyo, biologiya, tarix,
         ingliz tili, ona tili va boshqa istalgan fandan misol/masala
         rasmini yuborsa -> AI bosqichma-bosqich yechim va tushuntirish beradi
       - Matn orqali savol berish ham mumkin
       - Fan avtomatik aniqlanadi yoki foydalanuvchi tanlashi mumkin

  QO'SHIMCHA IMKONIYATLAR:
    - To'liq ko'p tillilik (6 ta interfeys tili): O'zbek, Rus, Ingliz,
      Turk, Qozoq, Arab -> istalgan tugmani bosganda BUTUN interfeys
      shu tilga darhol o'zgaradi
    - To'liq Admin panel: statistika, xabar tarqatish (broadcast),
      foydalanuvchilarni boshqarish (ban/unban), so'z bazasini
      boshqarish, loglarni ko'rish, export
    - SQLite ma'lumotlar bazasi (persistent storage)
    - Streak, ball, daraja (level), reyting (leaderboard) tizimi
    - To'liq xatoliklarni boshqarish (error handling) va logging
    - JobQueue orqali avtomatik kunlik so'z yuborish

  Muallif    : Senior Python / Telegram Bot Developer (10+ yillik tajriba
               darajasidagi arxitektura va kod uslubida yozilgan)
  Framework  : python-telegram-bot v21.x  (async / await)
  AI Provider: Google Gemini (matn + rasm/vision + audio uchun bitta multimodal model)
  Baza       : SQLite3 (o'rnatishni talab qilmaydi, fayl asosida)

============================================================================
"""

from __future__ import annotations

# ============================================================================
#  1-QISM:  KUTUBXONALARNI IMPORT QILISH
# ============================================================================

import os
import re
import io
import base64
import random
import sqlite3
import logging
import asyncio
import traceback
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, date
from typing import Optional, List, Dict, Any, Tuple
from contextlib import contextmanager

from dotenv import load_dotenv

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    KeyboardButton,
    User as TgUser,
    BotCommand,
)
from telegram.constants import ChatAction, ParseMode
from telegram.error import TelegramError, Forbidden, BadRequest
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

try:
    from google import genai
    from google.genai import types as genai_types
    _GEMINI_AVAILABLE = True
except Exception:  # pragma: no cover
    _GEMINI_AVAILABLE = False


# ============================================================================
#  2-QISM:  SOZLAMALAR (CONFIG) VA MUHIT O'ZGARUVCHILARI
# ============================================================================

load_dotenv()  # .env faylidan o'zgaruvchilarni yuklaymiz


class Config:
    """Bot uchun barcha sozlamalarni bir joyda jamlovchi konfiguratsiya klassi."""

    # --- Majburiy sozlamalar ---
    BOT_TOKEN: str = os.getenv("BOT_TOKEN", "")
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")

    # --- Ixtiyoriy sozlamalar ---
    # Gemini bitta model bilan matn, rasm (vision) va audioni bir xilda tushunadi (multimodal),
    # shuning uchun barcha vazifalar uchun bitta model nomi ishlatiladi.
    GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-2.0-flash")

    DB_PATH: str = os.getenv("DB_PATH", "edulingua.db")

    # Admin telegram ID'lari vergul bilan ajratilgan holda: "12345,67890"
    _admin_raw: str = os.getenv("ADMIN_IDS", "")
    ADMIN_IDS: List[int] = [
        int(x.strip()) for x in _admin_raw.split(",") if x.strip().isdigit()
    ]

    DAILY_WORDS_COUNT: int = int(os.getenv("DAILY_WORDS_COUNT", "5"))
    DAILY_SEND_HOUR: int = int(os.getenv("DAILY_SEND_HOUR", "8"))       # 24h format, UTC+ (server vaqti)
    DAILY_SEND_MINUTE: int = int(os.getenv("DAILY_SEND_MINUTE", "0"))

    LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO")

    @classmethod
    def validate(cls) -> None:
        """Ishga tushishdan oldin muhim sozlamalarni tekshiradi."""
        if not cls.BOT_TOKEN:
            raise RuntimeError(
                "BOT_TOKEN topilmadi! .env faylida BOT_TOKEN=... ko'rsating."
            )
        if not cls.GEMINI_API_KEY:
            logging.getLogger(__name__).warning(
                "GEMINI_API_KEY berilmagan — AI Repetitor funksiyasi ishlamaydi!"
            )


# ============================================================================
#  3-QISM:  LOGGING SOZLAMALARI
# ============================================================================

logging.basicConfig(
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    level=getattr(logging, Config.LOG_LEVEL.upper(), logging.INFO),
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("telegram").setLevel(logging.WARNING)
logger = logging.getLogger("edulingua")


# ============================================================================
#  4-QISM:  KO'P TILLILIK (i18n) — TILLAR VA TARJIMALAR
# ============================================================================

# Interfeys tomonidan qo'llab-quvvatlanadigan tillar ro'yxati.
# Har bir til: kod, nomi (o'z tilida), bayroq emoji.
LANGUAGES: Dict[str, Dict[str, str]] = {
    "uz": {"name": "O'zbekcha",  "flag": "🇺🇿"},
    "ru": {"name": "Русский",    "flag": "🇷🇺"},
    "en": {"name": "English",    "flag": "🇬🇧"},
    "tr": {"name": "Türkçe",     "flag": "🇹🇷"},
    "kk": {"name": "Қазақша",    "flag": "🇰🇿"},
    "ar": {"name": "العربية",    "flag": "🇸🇦"},
}
DEFAULT_LANGUAGE = "uz"


def _t(uz, ru, en, tr, kk, ar):
    """Yordamchi funksiya: har bir tilga tarjimani qo'lda yozish o'rniga
    ixcham tarzda 6 tilli lug'at yaratadi."""
    return {"uz": uz, "ru": ru, "en": en, "tr": tr, "kk": kk, "ar": ar}


# TRANSLATIONS — barcha interfeys matnlari shu yerda saqlanadi.
# Kalit -> {til_kodi: matn}
TRANSLATIONS: Dict[str, Dict[str, str]] = {

    # --- Umumiy / start ---
    "welcome": _t(
        "👋 Assalomu alaykum, {name}!\n\n🎓 <b>EduLingua AI</b> botiga xush kelibsiz!\n\n"
        "Bu yerda siz:\n"
        "📚 Har kuni yangi chet tili so'zlarini o'rganasiz\n"
        "🧠 Istalgan fandan (matematika, fizika, kimyo, tarix va h.k.) AI repetitordan yordam olasiz\n\n"
        "Avval interfeys tilini tanlang 👇",
        "👋 Здравствуйте, {name}!\n\n🎓 Добро пожаловать в <b>EduLingua AI</b>!\n\n"
        "Здесь вы сможете:\n"
        "📚 Каждый день изучать новые иностранные слова\n"
        "🧠 Получать помощь AI-репетитора по любому предмету (математика, физика, химия, история и др.)\n\n"
        "Сначала выберите язык интерфейса 👇",
        "👋 Hello, {name}!\n\n🎓 Welcome to <b>EduLingua AI</b>!\n\n"
        "Here you can:\n"
        "📚 Learn new foreign words every day\n"
        "🧠 Get AI tutor help in any subject (math, physics, chemistry, history, etc.)\n\n"
        "First, choose your interface language 👇",
        "👋 Merhaba, {name}!\n\n🎓 <b>EduLingua AI</b> botuna hoş geldiniz!\n\n"
        "Burada siz:\n"
        "📚 Her gün yeni yabancı kelimeler öğrenebilirsiniz\n"
        "🧠 Herhangi bir dersten (matematik, fizik, kimya, tarih vb.) AI özel ders alabilirsiniz\n\n"
        "Önce arayüz dilini seçin 👇",
        "👋 Сәлеметсіз бе, {name}!\n\n🎓 <b>EduLingua AI</b> ботына қош келдіңіз!\n\n"
        "Мұнда сіз:\n"
        "📚 Күн сайын жаңа шет тілі сөздерін үйренесіз\n"
        "🧠 Кез келген пән бойынша (математика, физика, химия, тарих және т.б.) AI репетитордан көмек аласыз\n\n"
        "Алдымен интерфейс тілін таңдаңыз 👇",
        "👋 مرحباً، {name}!\n\n🎓 مرحباً بك في <b>EduLingua AI</b>!\n\n"
        "هنا يمكنك:\n"
        "📚 تعلم كلمات أجنبية جديدة كل يوم\n"
        "🧠 الحصول على مساعدة معلم خاص بالذكاء الاصطناعي في أي مادة (رياضيات، فيزياء، كيمياء، تاريخ، إلخ)\n\n"
        "أولاً، اختر لغة الواجهة 👇",
    ),
    "lang_changed": _t(
        "✅ Til muvaffaqiyatli o'zgartirildi: O'zbekcha 🇺🇿",
        "✅ Язык успешно изменён: Русский 🇷🇺",
        "✅ Language successfully changed: English 🇬🇧",
        "✅ Dil başarıyla değiştirildi: Türkçe 🇹🇷",
        "✅ Тіл сәтті өзгертілді: Қазақша 🇰🇿",
        "✅ تم تغيير اللغة بنجاح: العربية 🇸🇦",
    ),
    "main_menu_title": _t(
        "🏠 <b>Bosh menyu</b>\n\nQuyidagi bo'limlardan birini tanlang:",
        "🏠 <b>Главное меню</b>\n\nВыберите один из разделов:",
        "🏠 <b>Main menu</b>\n\nChoose one of the sections below:",
        "🏠 <b>Ana menü</b>\n\nAşağıdaki bölümlerden birini seçin:",
        "🏠 <b>Басты мәзір</b>\n\nТөмендегі бөлімдердің бірін таңдаңыз:",
        "🏠 <b>القائمة الرئيسية</b>\n\nاختر أحد الأقسام أدناه:",
    ),
    "btn_daily_words": _t("📚 Kunlik so'zlar", "📚 Слова дня", "📚 Daily words",
                           "📚 Günlük kelimeler", "📚 Күнделікті сөздер", "📚 كلمات اليوم"),
    "btn_ai_tutor": _t("🧠 AI Repetitor", "🧠 AI Репетитор", "🧠 AI Tutor",
                        "🧠 AI Özel Ders", "🧠 AI Репетитор", "🧠 المعلم الذكي"),
    "btn_test": _t("📝 Test / Viktorina", "📝 Тест / Викторина", "📝 Test / Quiz",
                    "📝 Test / Sınav", "📝 Тест / Викторина", "📝 اختبار"),
    "btn_profile": _t("👤 Mening profilim", "👤 Мой профиль", "👤 My profile",
                       "👤 Profilim", "👤 Менің профилім", "👤 ملفي الشخصي"),
    "btn_leaderboard": _t("🏆 Reyting", "🏆 Рейтинг", "🏆 Leaderboard",
                           "🏆 Sıralama", "🏆 Рейтинг", "🏆 لوحة المتصدرين"),
    "btn_settings": _t("⚙️ Sozlamalar", "⚙️ Настройки", "⚙️ Settings",
                        "⚙️ Ayarlar", "⚙️ Параметрлер", "⚙️ الإعدادات"),
    "btn_help": _t("❓ Yordam", "❓ Помощь", "❓ Help", "❓ Yardım", "❓ Көмек", "❓ مساعدة"),
    "btn_admin": _t("🛠 Admin panel", "🛠 Админ-панель", "🛠 Admin panel",
                     "🛠 Admin paneli", "🛠 Админ панель", "🛠 لوحة الإدارة"),
    "btn_back": _t("⬅️ Orqaga", "⬅️ Назад", "⬅️ Back", "⬅️ Geri", "⬅️ Артқа", "⬅️ رجوع"),
    "btn_cancel": _t("❌ Bekor qilish", "❌ Отмена", "❌ Cancel", "❌ İptal", "❌ Болдырмау", "❌ إلغاء"),
    "btn_change_lang": _t("🌐 Tilni o'zgartirish", "🌐 Изменить язык", "🌐 Change language",
                           "🌐 Dili değiştir", "🌐 Тілді өзгерту", "🌐 تغيير اللغة"),

    # --- Kunlik so'zlar ---
    "words_intro": _t(
        "📚 <b>Kunlik so'zlar</b>\n\nHar kuni sizga {n} ta yangi ingliz tili so'zi yuboriladi. "
        "So'zni o'rganib, talaffuzini ovozli xabar orqali yuboring — bot uni tekshiradi!",
        "📚 <b>Слова дня</b>\n\nКаждый день вам будут отправляться {n} новых английских слов. "
        "Изучите слово и отправьте его произношение голосовым сообщением — бот проверит!",
        "📚 <b>Daily words</b>\n\nEvery day you'll receive {n} new English words. "
        "Learn the word and send its pronunciation as a voice message — the bot will check it!",
        "📚 <b>Günlük kelimeler</b>\n\nHer gün size {n} yeni İngilizce kelime gönderilecek. "
        "Kelimeyi öğrenin ve telaffuzunu sesli mesaj olarak gönderin — bot kontrol edecek!",
        "📚 <b>Күнделікті сөздер</b>\n\nКүн сайын сізге {n} жаңа ағылшын сөзі жіберіледі. "
        "Сөзді үйреніп, дыбыстық хабар арқылы айтылымын жіберіңіз — бот тексереді!",
        "📚 <b>كلمات اليوم</b>\n\nسيتم إرسال {n} كلمات إنجليزية جديدة لك كل يوم. "
        "تعلم الكلمة وأرسل نطقها كرسالة صوتية — سيقوم البوت بالتحقق منها!",
    ),
    "get_words_now": _t("🎁 Bugungi so'zlarni olish", "🎁 Получить сегодняшние слова",
                         "🎁 Get today's words", "🎁 Bugünün kelimelerini al",
                         "🎁 Бүгінгі сөздерді алу", "🎁 احصل على كلمات اليوم"),
    "words_already_sent": _t(
        "✅ Bugungi so'zlaringizni allaqachon olgansiz! Ertaga yangilarini kutib turing 🙂",
        "✅ Вы уже получили сегодняшние слова! Ждите новые завтра 🙂",
        "✅ You've already received today's words! Come back tomorrow for more 🙂",
        "✅ Bugünün kelimelerini zaten aldınız! Yarın yenilerini bekleyin 🙂",
        "✅ Сіз бүгінгі сөздерді алдыңыз ғой! Ертең жаңаларын күтіңіз 🙂",
        "✅ لقد حصلت بالفعل على كلمات اليوم! انتظر المزيد غداً 🙂",
    ),
    "word_card": _t(
        "📖 <b>{word}</b>  <i>[{transcription}]</i>\n\n"
        "🔤 Tarjimasi: <b>{translation}</b>\n"
        "✏️ Misol: <i>{example}</i>\n"
        "📂 Mavzu: {category}",
        "📖 <b>{word}</b>  <i>[{transcription}]</i>\n\n"
        "🔤 Перевод: <b>{translation}</b>\n"
        "✏️ Пример: <i>{example}</i>\n"
        "📂 Тема: {category}",
        "📖 <b>{word}</b>  <i>[{transcription}]</i>\n\n"
        "🔤 Meaning: <b>{translation}</b>\n"
        "✏️ Example: <i>{example}</i>\n"
        "📂 Topic: {category}",
        "📖 <b>{word}</b>  <i>[{transcription}]</i>\n\n"
        "🔤 Anlamı: <b>{translation}</b>\n"
        "✏️ Örnek: <i>{example}</i>\n"
        "📂 Konu: {category}",
        "📖 <b>{word}</b>  <i>[{transcription}]</i>\n\n"
        "🔤 Аудармасы: <b>{translation}</b>\n"
        "✏️ Мысал: <i>{example}</i>\n"
        "📂 Тақырып: {category}",
        "📖 <b>{word}</b>  <i>[{transcription}]</i>\n\n"
        "🔤 الترجمة: <b>{translation}</b>\n"
        "✏️ مثال: <i>{example}</i>\n"
        "📂 الموضوع: {category}",
    ),
    "send_pronunciation": _t(
        "🎤 Endi ushbu so'zning talaffuzini ovozli xabar orqali yuboring (istasangiz o'tkazib yuborishingiz mumkin).",
        "🎤 Теперь отправьте произношение этого слова голосовым сообщением (можно пропустить).",
        "🎤 Now send the pronunciation of this word as a voice message (you may skip).",
        "🎤 Şimdi bu kelimenin telaffuzunu sesli mesaj olarak gönderin (atlayabilirsiniz).",
        "🎤 Енді осы сөздің айтылымын дауыстық хабар ретінде жіберіңіз (өткізіп жіберуге болады).",
        "🎤 الآن أرسل نطق هذه الكلمة كرسالة صوتية (يمكنك التخطي).",
    ),
    "btn_skip": _t("⏭ O'tkazib yuborish", "⏭ Пропустить", "⏭ Skip", "⏭ Atla", "⏭ Өткізу", "⏭ تخطي"),
    "analyzing_audio": _t(
        "🎧 Talaffuzingiz tekshirilmoqda, biroz kuting...",
        "🎧 Проверяем ваше произношение, подождите...",
        "🎧 Checking your pronunciation, please wait...",
        "🎧 Telaffuzunuz kontrol ediliyor, lütfen bekleyin...",
        "🎧 Айтылымыңыз тексерілуде, күте тұрыңыз...",
        "🎧 جاري التحقق من نطقك، يرجى الانتظار...",
    ),
    "pronunciation_result": _t(
        "🎧 <b>Natija</b>\n\nEshitilgani: <i>\"{heard}\"</i>\nKutilgan so'z: <b>{word}</b>\n\n{verdict}",
        "🎧 <b>Результат</b>\n\nРаспознано: <i>\"{heard}\"</i>\nОжидаемое слово: <b>{word}</b>\n\n{verdict}",
        "🎧 <b>Result</b>\n\nHeard: <i>\"{heard}\"</i>\nExpected word: <b>{word}</b>\n\n{verdict}",
        "🎧 <b>Sonuç</b>\n\nDuyulan: <i>\"{heard}\"</i>\nBeklenen kelime: <b>{word}</b>\n\n{verdict}",
        "🎧 <b>Нәтиже</b>\n\nЕстілгені: <i>\"{heard}\"</i>\nКүтілген сөз: <b>{word}</b>\n\n{verdict}",
        "🎧 <b>النتيجة</b>\n\nما تم سماعه: <i>\"{heard}\"</i>\nالكلمة المتوقعة: <b>{word}</b>\n\n{verdict}",
    ),
    "verdict_good": _t("✅ Ajoyib! Talaffuz to'g'ri, +3 ball!", "✅ Отлично! Произношение верное, +3 балла!",
                        "✅ Great! Pronunciation is correct, +3 points!", "✅ Harika! Telaffuz doğru, +3 puan!",
                        "✅ Керемет! Айтылым дұрыс, +3 ұпай!", "✅ ممتاز! النطق صحيح، +3 نقاط!"),
    "verdict_bad": _t("🔁 Yana urinib ko'ring, talaffuz biroz farq qildi.",
                       "🔁 Попробуйте ещё раз, произношение немного отличается.",
                       "🔁 Try again, the pronunciation was a bit different.",
                       "🔁 Tekrar deneyin, telaffuz biraz farklıydı.",
                       "🔁 Тағы да көріңіз, айтылым сәл өзгеше болды.",
                       "🔁 حاول مرة أخرى، كان النطق مختلفاً قليلاً."),
    "words_done": _t(
        "🎉 Barcha bugungi so'zlar bilan tanishib chiqdingiz! Jami: +{points} ball.\n"
        "Bilimingizni mustahkamlash uchun 📝 Testni yechib ko'ring!",
        "🎉 Вы прошли все сегодняшние слова! Всего: +{points} баллов.\n"
        "Закрепите знания с помощью 📝 Теста!",
        "🎉 You've gone through all today's words! Total: +{points} points.\n"
        "Reinforce your knowledge with the 📝 Test!",
        "🎉 Bugünün tüm kelimelerini tamamladınız! Toplam: +{points} puan.\n"
        "Bilginizi pekiştirmek için 📝 Testi deneyin!",
        "🎉 Сіз бүгінгі барлық сөздерді өттіңіз! Барлығы: +{points} ұпай.\n"
        "Білімді бекіту үшін 📝 Тестті шешіп көріңіз!",
        "🎉 لقد أكملت جميع كلمات اليوم! المجموع: +{points} نقاط.\n"
        "عزز معرفتك بحل 📝 الاختبار!",
    ),

    # --- Test / Viktorina ---
    "test_no_words": _t(
        "ℹ️ Test yechish uchun avval kamida bir nechta so'z o'rganishingiz kerak. Avval 📚 Kunlik so'zlar bo'limiga o'ting!",
        "ℹ️ Чтобы пройти тест, сначала изучите хотя бы несколько слов. Перейдите в раздел 📚 Слова дня!",
        "ℹ️ To take the test, first learn at least a few words. Go to 📚 Daily words first!",
        "ℹ️ Testi çözmek için önce birkaç kelime öğrenmelisiniz. Önce 📚 Günlük kelimeler bölümüne gidin!",
        "ℹ️ Тест шешу үшін алдымен бірнеше сөз үйреніңіз. Алдымен 📚 Күнделікті сөздер бөліміне өтіңіз!",
        "ℹ️ لحل الاختبار، تعلم أولاً بضع كلمات على الأقل. اذهب أولاً إلى 📚 كلمات اليوم!",
    ),
    "test_question": _t(
        "❓ <b>{i}/{total}</b>\n\n\"<b>{word}</b>\" so'zining tarjimasini tanlang:",
        "❓ <b>{i}/{total}</b>\n\nВыберите перевод слова \"<b>{word}</b>\":",
        "❓ <b>{i}/{total}</b>\n\nChoose the translation of \"<b>{word}</b>\":",
        "❓ <b>{i}/{total}</b>\n\n\"<b>{word}</b>\" kelimesinin çevirisini seçin:",
        "❓ <b>{i}/{total}</b>\n\n\"<b>{word}</b>\" сөзінің аудармасын таңдаңыз:",
        "❓ <b>{i}/{total}</b>\n\nاختر ترجمة كلمة \"<b>{word}</b>\":",
    ),
    "test_correct": _t("✅ To'g'ri!", "✅ Правильно!", "✅ Correct!", "✅ Doğru!", "✅ Дұрыс!", "✅ صحيح!"),
    "test_wrong": _t("❌ Noto'g'ri. To'g'ri javob: <b>{answer}</b>", "❌ Неправильно. Правильный ответ: <b>{answer}</b>",
                      "❌ Wrong. Correct answer: <b>{answer}</b>", "❌ Yanlış. Doğru cevap: <b>{answer}</b>",
                      "❌ Дұрыс емес. Дұрыс жауап: <b>{answer}</b>", "❌ خطأ. الإجابة الصحيحة: <b>{answer}</b>"),
    "test_finished": _t(
        "🏁 <b>Test yakunlandi!</b>\n\nNatija: {correct}/{total} to'g'ri\n⭐️ Olingan ball: +{points}",
        "🏁 <b>Тест завершён!</b>\n\nРезультат: {correct}/{total} правильно\n⭐️ Получено баллов: +{points}",
        "🏁 <b>Test finished!</b>\n\nResult: {correct}/{total} correct\n⭐️ Points earned: +{points}",
        "🏁 <b>Test tamamlandı!</b>\n\nSonuç: {correct}/{total} doğru\n⭐️ Kazanılan puan: +{points}",
        "🏁 <b>Тест аяқталды!</b>\n\nНәтиже: {correct}/{total} дұрыс\n⭐️ Алынған ұпай: +{points}",
        "🏁 <b>انتهى الاختبار!</b>\n\nالنتيجة: {correct}/{total} صحيح\n⭐️ النقاط المكتسبة: +{points}",
    ),

    # --- AI Repetitor ---
    "ai_tutor_intro": _t(
        "🧠 <b>AI Repetitor</b>\n\nIstalgan fandan (matematika, fizika, kimyo, biologiya, tarix, "
        "ingliz tili, ona tili, geografiya, informatika va h.k.) tushunmagan misol yoki masalangizni:\n\n"
        "📷 rasmga olib yuboring, YOKI\n✍️ matn ko'rinishida yozib yuboring\n\n"
        "Men uni bosqichma-bosqich, tushunarli tilda yechib beraman!",
        "🧠 <b>AI Репетитор</b>\n\nОтправьте непонятный пример или задачу по любому предмету "
        "(математика, физика, химия, биология, история, английский язык, родной язык, "
        "география, информатика и др.):\n\n📷 сфотографируйте, ИЛИ\n✍️ напишите текстом\n\n"
        "Я решу её пошагово, понятным языком!",
        "🧠 <b>AI Tutor</b>\n\nSend a problem or example you don't understand from any subject "
        "(math, physics, chemistry, biology, history, English, native language, geography, "
        "computer science, etc.):\n\n📷 take a photo, OR\n✍️ type it as text\n\n"
        "I'll solve it step by step in simple language!",
        "🧠 <b>AI Özel Ders</b>\n\nAnlamadığınız bir örnek veya problemi herhangi bir dersten "
        "(matematik, fizik, kimya, biyoloji, tarih, İngilizce, ana dil, coğrafya, bilgisayar "
        "bilimi vb.) gönderin:\n\n📷 fotoğrafını çekin, YA DA\n✍️ metin olarak yazın\n\n"
        "Adım adım, anlaşılır bir dille çözeceğim!",
        "🧠 <b>AI Репетитор</b>\n\nКез келген пән бойынша (математика, физика, химия, биология, "
        "тарих, ағылшын тілі, ана тілі, география, информатика және т.б.) түсінбеген мысал "
        "немесе есебіңізді:\n\n📷 суретке түсіріп жіберіңіз, НЕМЕСЕ\n✍️ мәтін түрінде жазыңыз\n\n"
        "Мен оны қадам-қадаммен, түсінікті тілде шешіп беремін!",
        "🧠 <b>المعلم الذكي</b>\n\nأرسل مثالاً أو مسألة لم تفهمها من أي مادة "
        "(رياضيات، فيزياء، كيمياء، أحياء، تاريخ، إنجليزي، لغتك الأم، جغرافيا، حاسوب، إلخ):\n\n"
        "📷 التقط صورة، أو\n✍️ اكتبها نصاً\n\nسأحلها خطوة بخطوة بلغة مبسطة!",
    ),
    "choose_subject": _t(
        "📂 Fanni tanlang (yoki \"Avtomatik aniqlash\"ni bosing):",
        "📂 Выберите предмет (или нажмите «Определить автоматически»):",
        "📂 Choose a subject (or tap \"Auto-detect\"):",
        "📂 Dersi seçin (veya \"Otomatik algıla\"ya dokunun):",
        "📂 Пәнді таңдаңыз (немесе «Автоматты анықтау»ды басыңыз):",
        "📂 اختر المادة (أو اضغط على \"اكتشاف تلقائي\"):",
    ),
    "btn_auto_detect": _t("🤖 Avtomatik aniqlash", "🤖 Определить автоматически", "🤖 Auto-detect",
                           "🤖 Otomatik algıla", "🤖 Автоматты анықтау", "🤖 اكتشاف تلقائي"),
    "send_problem": _t(
        "📥 Endi masalangizni yuboring — rasm (📷) yoki matn (✍️) ko'rinishida:",
        "📥 Теперь отправьте вашу задачу — в виде фото (📷) или текста (✍️):",
        "📥 Now send your problem — as a photo (📷) or text (✍️):",
        "📥 Şimdi probleminizi gönderin — fotoğraf (📷) veya metin (✍️) olarak:",
        "📥 Енді есебіңізді жіберіңіз — сурет (📷) немесе мәтін (✍️) түрінде:",
        "📥 الآن أرسل مسألتك — كصورة (📷) أو نص (✍️):",
    ),
    "thinking": _t(
        "🤔 Masala tahlil qilinmoqda, biroz kuting (10-30 soniya)...",
        "🤔 Анализируем задачу, немного подождите (10-30 секунд)...",
        "🤔 Analyzing the problem, please wait (10-30 seconds)...",
        "🤔 Problem analiz ediliyor, lütfen bekleyin (10-30 saniye)...",
        "🤔 Есеп талдануда, күте тұрыңыз (10-30 секунд)...",
        "🤔 جاري تحليل المسألة، يرجى الانتظار (10-30 ثانية)...",
    ),
    "ai_error": _t(
        "😔 Kechirasiz, javob olishda xatolik yuz berdi. Birozdan so'ng qayta urinib ko'ring.",
        "😔 Извините, произошла ошибка при получении ответа. Попробуйте позже.",
        "😔 Sorry, there was an error getting a response. Please try again later.",
        "😔 Üzgünüm, yanıt alınırken bir hata oluştu. Lütfen daha sonra tekrar deneyin.",
        "😔 Кешіріңіз, жауап алу кезінде қате орын алды. Кейінірек қайта көріңіз.",
        "😔 عذراً، حدث خطأ أثناء الحصول على الرد. يرجى المحاولة لاحقاً.",
    ),
    "ask_followup": _t(
        "💬 Agar qo'shimcha savolingiz bo'lsa, yozishingiz mumkin, yoki bosh menyuga qayting.",
        "💬 Если у вас есть дополнительный вопрос, напишите его, или вернитесь в главное меню.",
        "💬 If you have a follow-up question, feel free to ask, or return to the main menu.",
        "💬 Ek bir sorunuz varsa yazabilirsiniz, ya da ana menüye dönebilirsiniz.",
        "💬 Қосымша сұрағыңыз болса, жаза аласыз, немесе басты мәзірге қайтыңыз.",
        "💬 إذا كان لديك سؤال إضافي، يمكنك كتابته، أو العودة إلى القائمة الرئيسية.",
    ),

    # --- Profil ---
    "profile_text": _t(
        "👤 <b>Profil</b>\n\n"
        "🆔 ID: <code>{id}</code>\n"
        "📛 Ism: {name}\n"
        "🌐 Til: {lang_display}\n"
        "⭐️ Ball: <b>{points}</b>\n"
        "🔥 Streak: <b>{streak}</b> kun\n"
        "📚 O'rganilgan so'zlar: <b>{words_learned}</b>\n"
        "📝 Yechilgan testlar: <b>{tests_taken}</b>\n"
        "🧠 AI so'rovlari: <b>{ai_requests}</b>\n"
        "📅 Ro'yxatdan o'tgan: {joined}",
        "👤 <b>Профиль</b>\n\n"
        "🆔 ID: <code>{id}</code>\n"
        "📛 Имя: {name}\n"
        "🌐 Язык: {lang_display}\n"
        "⭐️ Баллы: <b>{points}</b>\n"
        "🔥 Стрик: <b>{streak}</b> дн.\n"
        "📚 Изучено слов: <b>{words_learned}</b>\n"
        "📝 Пройдено тестов: <b>{tests_taken}</b>\n"
        "🧠 Запросов к AI: <b>{ai_requests}</b>\n"
        "📅 Дата регистрации: {joined}",
        "👤 <b>Profile</b>\n\n"
        "🆔 ID: <code>{id}</code>\n"
        "📛 Name: {name}\n"
        "🌐 Language: {lang_display}\n"
        "⭐️ Points: <b>{points}</b>\n"
        "🔥 Streak: <b>{streak}</b> days\n"
        "📚 Words learned: <b>{words_learned}</b>\n"
        "📝 Tests taken: <b>{tests_taken}</b>\n"
        "🧠 AI requests: <b>{ai_requests}</b>\n"
        "📅 Joined: {joined}",
        "👤 <b>Profil</b>\n\n"
        "🆔 ID: <code>{id}</code>\n"
        "📛 İsim: {name}\n"
        "🌐 Dil: {lang_display}\n"
        "⭐️ Puan: <b>{points}</b>\n"
        "🔥 Seri: <b>{streak}</b> gün\n"
        "📚 Öğrenilen kelimeler: <b>{words_learned}</b>\n"
        "📝 Çözülen testler: <b>{tests_taken}</b>\n"
        "🧠 AI istekleri: <b>{ai_requests}</b>\n"
        "📅 Katılma tarihi: {joined}",
        "👤 <b>Профиль</b>\n\n"
        "🆔 ID: <code>{id}</code>\n"
        "📛 Аты: {name}\n"
        "🌐 Тіл: {lang_display}\n"
        "⭐️ Ұпай: <b>{points}</b>\n"
        "🔥 Streak: <b>{streak}</b> күн\n"
        "📚 Үйренілген сөздер: <b>{words_learned}</b>\n"
        "📝 Тапсырылған тесттер: <b>{tests_taken}</b>\n"
        "🧠 AI сұраулары: <b>{ai_requests}</b>\n"
        "📅 Тіркелген күні: {joined}",
        "👤 <b>الملف الشخصي</b>\n\n"
        "🆔 المعرف: <code>{id}</code>\n"
        "📛 الاسم: {name}\n"
        "🌐 اللغة: {lang_display}\n"
        "⭐️ النقاط: <b>{points}</b>\n"
        "🔥 التتابع: <b>{streak}</b> يوم\n"
        "📚 الكلمات المتعلمة: <b>{words_learned}</b>\n"
        "📝 الاختبارات: <b>{tests_taken}</b>\n"
        "🧠 طلبات الذكاء الاصطناعي: <b>{ai_requests}</b>\n"
        "📅 تاريخ الانضمام: {joined}",
    ),

    # --- Leaderboard ---
    "leaderboard_title": _t(
        "🏆 <b>TOP-10 reyting</b>\n\n",
        "🏆 <b>ТОП-10 рейтинг</b>\n\n",
        "🏆 <b>TOP-10 leaderboard</b>\n\n",
        "🏆 <b>TOP-10 sıralama</b>\n\n",
        "🏆 <b>ТОП-10 рейтинг</b>\n\n",
        "🏆 <b>أفضل 10</b>\n\n",
    ),
    "leaderboard_row": _t(
        "{medal} {name} — {points} ball\n",
        "{medal} {name} — {points} баллов\n",
        "{medal} {name} — {points} points\n",
        "{medal} {name} — {points} puan\n",
        "{medal} {name} — {points} ұпай\n",
        "{medal} {name} — {points} نقطة\n",
    ),

    # --- Yordam ---
    "help_text": _t(
        "❓ <b>Yordam</b>\n\n"
        "/start — Botni qayta ishga tushirish\n"
        "/menu — Bosh menyuni ko'rsatish\n"
        "/lang — Interfeys tilini o'zgartirish\n"
        "/profile — Profilingizni ko'rish\n"
        "/help — Ushbu yordam matni\n\n"
        "Savol yoki muammo bo'lsa, botni ishlab chiquvchiga murojaat qiling.",
        "❓ <b>Помощь</b>\n\n"
        "/start — Перезапустить бота\n"
        "/menu — Показать главное меню\n"
        "/lang — Изменить язык интерфейса\n"
        "/profile — Посмотреть профиль\n"
        "/help — Этот текст помощи\n\n"
        "Если есть вопросы или проблемы, обратитесь к разработчику бота.",
        "❓ <b>Help</b>\n\n"
        "/start — Restart the bot\n"
        "/menu — Show main menu\n"
        "/lang — Change interface language\n"
        "/profile — View your profile\n"
        "/help — This help text\n\n"
        "If you have questions or issues, contact the bot developer.",
        "❓ <b>Yardım</b>\n\n"
        "/start — Botu yeniden başlat\n"
        "/menu — Ana menüyü göster\n"
        "/lang — Arayüz dilini değiştir\n"
        "/profile — Profilinizi görüntüleyin\n"
        "/help — Bu yardım metni\n\n"
        "Sorularınız veya sorunlarınız varsa bot geliştiricisiyle iletişime geçin.",
        "❓ <b>Көмек</b>\n\n"
        "/start — Ботты қайта іске қосу\n"
        "/menu — Басты мәзірді көрсету\n"
        "/lang — Интерфейс тілін өзгерту\n"
        "/profile — Профиліңізді көру\n"
        "/help — Осы көмек мәтіні\n\n"
        "Сұрақ немесе мәселе болса, бот әзірлеушісіне хабарласыңыз.",
        "❓ <b>مساعدة</b>\n\n"
        "/start — إعادة تشغيل البوت\n"
        "/menu — عرض القائمة الرئيسية\n"
        "/lang — تغيير لغة الواجهة\n"
        "/profile — عرض ملفك الشخصي\n"
        "/help — نص المساعدة هذا\n\n"
        "إذا كانت لديك أسئلة أو مشاكل، تواصل مع مطور البوت.",
    ),

    # --- Admin panel ---
    "admin_not_allowed": _t(
        "⛔️ Sizda admin panelga kirish huquqi yo'q.",
        "⛔️ У вас нет доступа к панели администратора.",
        "⛔️ You don't have access to the admin panel.",
        "⛔️ Yönetici paneline erişim yetkiniz yok.",
        "⛔️ Сізде админ панельге кіру құқығы жоқ.",
        "⛔️ ليس لديك حق الوصول إلى لوحة الإدارة.",
    ),
    "admin_menu_title": _t(
        "🛠 <b>Admin panel</b>\n\nKerakli bo'limni tanlang:",
        "🛠 <b>Панель администратора</b>\n\nВыберите нужный раздел:",
        "🛠 <b>Admin panel</b>\n\nChoose a section:",
        "🛠 <b>Yönetici paneli</b>\n\nİlgili bölümü seçin:",
        "🛠 <b>Админ панель</b>\n\nКеректі бөлімді таңдаңыз:",
        "🛠 <b>لوحة الإدارة</b>\n\nاختر القسم المطلوب:",
    ),
    "btn_admin_stats": _t("📊 Statistika", "📊 Статистика", "📊 Statistics", "📊 İstatistikler", "📊 Статистика", "📊 الإحصائيات"),
    "btn_admin_broadcast": _t("📢 Xabar tarqatish", "📢 Рассылка", "📢 Broadcast", "📢 Duyuru gönder", "📢 Хабарлама тарату", "📢 بث رسالة"),
    "btn_admin_users": _t("👥 Foydalanuvchilar", "👥 Пользователи", "👥 Users", "👥 Kullanıcılar", "👥 Пайдаланушылар", "👥 المستخدمون"),
    "btn_admin_words": _t("📖 So'zlar bazasi", "📖 База слов", "📖 Word bank", "📖 Kelime bankası", "📖 Сөздер базасы", "📖 بنك الكلمات"),
    "btn_admin_logs": _t("📄 AI so'rovlar logi", "📄 Лог AI-запросов", "📄 AI requests log", "📄 AI istek günlüğü", "📄 AI сұраулар журналы", "📄 سجل طلبات الذكاء الاصطناعي"),
    "btn_admin_back": _t("🔙 Admin panelga qaytish", "🔙 Вернуться в панель", "🔙 Back to admin panel",
                          "🔙 Panele geri dön", "🔙 Панельге қайту", "🔙 العودة إلى اللوحة"),
    "btn_admin_refresh": _t("🔄 Yangilash", "🔄 Обновить", "🔄 Refresh", "🔄 Yenile", "🔄 Жаңарту", "🔄 تحديث"),
    "btn_admin_close": _t("❌ Yopish", "❌ Закрыть", "❌ Close", "❌ Kapat", "❌ Жабу", "❌ إغلاق"),
    "admin_panel_header": _t(
        "🛠 <b>EduLingua Admin Panel</b>\n〰️〰️〰️〰️〰️〰️〰️〰️〰️〰️\n\nKerakli bo'limni tanlang 👇",
        "🛠 <b>Панель администратора EduLingua</b>\n〰️〰️〰️〰️〰️〰️〰️〰️〰️〰️\n\nВыберите нужный раздел 👇",
        "🛠 <b>EduLingua Admin Panel</b>\n〰️〰️〰️〰️〰️〰️〰️〰️〰️〰️\n\nChoose a section below 👇",
        "🛠 <b>EduLingua Yönetici Paneli</b>\n〰️〰️〰️〰️〰️〰️〰️〰️〰️〰️\n\nAşağıdan bir bölüm seçin 👇",
        "🛠 <b>EduLingua Админ Панелі</b>\n〰️〰️〰️〰️〰️〰️〰️〰️〰️〰️\n\nТөмендегі бөлімнің бірін таңдаңыз 👇",
        "🛠 <b>لوحة إدارة EduLingua</b>\n〰️〰️〰️〰️〰️〰️〰️〰️〰️〰️\n\nاختر قسماً أدناه 👇",
    ),
    "admin_stats_text": _t(
        "📊 <b>Bot statistikasi</b>\n〰️〰️〰️〰️〰️〰️〰️〰️〰️〰️\n\n"
        "👥 <b>Foydalanuvchilar</b>\n"
        "   • Jami: <b>{total_users}</b>\n"
        "   • Bugun faol: <b>{active_today}</b> ({active_pct}%)\n"
        "   • Bloklangan: <b>{banned}</b>\n\n"
        "📚 <b>Ta'lim faoliyati</b>\n"
        "   • Yuborilgan so'zlar: <b>{total_words_sent}</b>\n"
        "   • Yechilgan testlar: <b>{total_tests}</b>\n"
        "   • AI so'rovlari: <b>{total_ai_requests}</b>\n\n"
        "⭐️ Jami to'plangan ballar: <b>{total_points}</b>\n\n"
        "🕐 Yangilangan: {updated_at}",
        "📊 <b>Статистика бота</b>\n〰️〰️〰️〰️〰️〰️〰️〰️〰️〰️\n\n"
        "👥 <b>Пользователи</b>\n"
        "   • Всего: <b>{total_users}</b>\n"
        "   • Активны сегодня: <b>{active_today}</b> ({active_pct}%)\n"
        "   • Заблокированы: <b>{banned}</b>\n\n"
        "📚 <b>Учебная активность</b>\n"
        "   • Отправлено слов: <b>{total_words_sent}</b>\n"
        "   • Пройдено тестов: <b>{total_tests}</b>\n"
        "   • AI-запросов: <b>{total_ai_requests}</b>\n\n"
        "⭐️ Всего набрано баллов: <b>{total_points}</b>\n\n"
        "🕐 Обновлено: {updated_at}",
        "📊 <b>Bot statistics</b>\n〰️〰️〰️〰️〰️〰️〰️〰️〰️〰️\n\n"
        "👥 <b>Users</b>\n"
        "   • Total: <b>{total_users}</b>\n"
        "   • Active today: <b>{active_today}</b> ({active_pct}%)\n"
        "   • Banned: <b>{banned}</b>\n\n"
        "📚 <b>Learning activity</b>\n"
        "   • Words sent: <b>{total_words_sent}</b>\n"
        "   • Tests taken: <b>{total_tests}</b>\n"
        "   • AI requests: <b>{total_ai_requests}</b>\n\n"
        "⭐️ Total points earned: <b>{total_points}</b>\n\n"
        "🕐 Updated: {updated_at}",
        "📊 <b>Bot istatistikleri</b>\n〰️〰️〰️〰️〰️〰️〰️〰️〰️〰️\n\n"
        "👥 <b>Kullanıcılar</b>\n"
        "   • Toplam: <b>{total_users}</b>\n"
        "   • Bugün aktif: <b>{active_today}</b> ({active_pct}%)\n"
        "   • Engellenen: <b>{banned}</b>\n\n"
        "📚 <b>Öğrenme etkinliği</b>\n"
        "   • Gönderilen kelime: <b>{total_words_sent}</b>\n"
        "   • Çözülen test: <b>{total_tests}</b>\n"
        "   • AI isteği: <b>{total_ai_requests}</b>\n\n"
        "⭐️ Toplam kazanılan puan: <b>{total_points}</b>\n\n"
        "🕐 Güncellendi: {updated_at}",
        "📊 <b>Бот статистикасы</b>\n〰️〰️〰️〰️〰️〰️〰️〰️〰️〰️\n\n"
        "👥 <b>Пайдаланушылар</b>\n"
        "   • Барлығы: <b>{total_users}</b>\n"
        "   • Бүгін белсенді: <b>{active_today}</b> ({active_pct}%)\n"
        "   • Бұғатталған: <b>{banned}</b>\n\n"
        "📚 <b>Оқу белсенділігі</b>\n"
        "   • Жіберілген сөздер: <b>{total_words_sent}</b>\n"
        "   • Тапсырылған тесттер: <b>{total_tests}</b>\n"
        "   • AI сұраулары: <b>{total_ai_requests}</b>\n\n"
        "⭐️ Барлық жиналған ұпайлар: <b>{total_points}</b>\n\n"
        "🕐 Жаңартылды: {updated_at}",
        "📊 <b>إحصائيات البوت</b>\n〰️〰️〰️〰️〰️〰️〰️〰️〰️〰️\n\n"
        "👥 <b>المستخدمون</b>\n"
        "   • الإجمالي: <b>{total_users}</b>\n"
        "   • نشط اليوم: <b>{active_today}</b> ({active_pct}%)\n"
        "   • محظورون: <b>{banned}</b>\n\n"
        "📚 <b>النشاط التعليمي</b>\n"
        "   • الكلمات المرسلة: <b>{total_words_sent}</b>\n"
        "   • الاختبارات: <b>{total_tests}</b>\n"
        "   • طلبات الذكاء الاصطناعي: <b>{total_ai_requests}</b>\n\n"
        "⭐️ إجمالي النقاط: <b>{total_points}</b>\n\n"
        "🕐 آخر تحديث: {updated_at}",
    ),
    "admin_broadcast_prompt": _t(
        "📢 Barcha foydalanuvchilarga yuboriladigan xabar matnini kiriting:",
        "📢 Введите текст сообщения для рассылки всем пользователям:",
        "📢 Enter the message text to broadcast to all users:",
        "📢 Tüm kullanıcılara gönderilecek mesaj metnini girin:",
        "📢 Барлық пайдаланушыларға жіберілетін хабарлама мәтінін енгізіңіз:",
        "📢 أدخل نص الرسالة لبثها لجميع المستخدمين:",
    ),
    "admin_broadcast_confirm": _t(
        "📢 Quyidagi xabar <b>{count}</b> ta foydalanuvchiga yuboriladi:\n\n{text}\n\nTasdiqlaysizmi?",
        "📢 Следующее сообщение будет отправлено <b>{count}</b> пользователям:\n\n{text}\n\nПодтверждаете?",
        "📢 The following message will be sent to <b>{count}</b> users:\n\n{text}\n\nConfirm?",
        "📢 Aşağıdaki mesaj <b>{count}</b> kullanıcıya gönderilecek:\n\n{text}\n\nOnaylıyor musunuz?",
        "📢 Келесі хабарлама <b>{count}</b> пайдаланушыға жіберіледі:\n\n{text}\n\nРастайсыз ба?",
        "📢 سيتم إرسال الرسالة التالية إلى <b>{count}</b> مستخدم:\n\n{text}\n\nهل تؤكد؟",
    ),
    "btn_confirm": _t("✅ Tasdiqlash", "✅ Подтвердить", "✅ Confirm", "✅ Onayla", "✅ Растау", "✅ تأكيد"),
    "admin_broadcast_done": _t(
        "✅ Xabar {sent} ta foydalanuvchiga yuborildi ({failed} ta xatolik).",
        "✅ Сообщение отправлено {sent} пользователям ({failed} ошибок).",
        "✅ Message sent to {sent} users ({failed} failed).",
        "✅ Mesaj {sent} kullanıcıya gönderildi ({failed} hata).",
        "✅ Хабарлама {sent} пайдаланушыға жіберілді ({failed} қате).",
        "✅ تم إرسال الرسالة إلى {sent} مستخدم (فشل {failed}).",
    ),
    "admin_broadcast_cancelled": _t(
        "❌ Xabar tarqatish bekor qilindi.", "❌ Рассылка отменена.", "❌ Broadcast cancelled.",
        "❌ Duyuru iptal edildi.", "❌ Хабарлама тарату болдырылмады.", "❌ تم إلغاء البث.",
    ),
    "admin_users_prompt": _t(
        "🔎 Foydalanuvchi ID yoki username'ini kiriting:",
        "🔎 Введите ID или username пользователя:",
        "🔎 Enter user ID or username:",
        "🔎 Kullanıcı ID veya kullanıcı adını girin:",
        "🔎 Пайдаланушы ID немесе username енгізіңіз:",
        "🔎 أدخل معرف المستخدم أو اسم المستخدم:",
    ),
    "admin_user_not_found": _t(
        "❌ Foydalanuvchi topilmadi.", "❌ Пользователь не найден.", "❌ User not found.",
        "❌ Kullanıcı bulunamadı.", "❌ Пайдаланушы табылмады.", "❌ لم يتم العثور على المستخدم.",
    ),
    "admin_user_card": _t(
        "👤 <b>Foydalanuvchi</b>\n\nID: <code>{id}</code>\nIsm: {name}\nUsername: @{username}\n"
        "Til: {lang_display}\nBall: {points}\nStreak: {streak}\nHolat: {status}\nRo'yxatdan o'tgan: {joined}",
        "👤 <b>Пользователь</b>\n\nID: <code>{id}</code>\nИмя: {name}\nUsername: @{username}\n"
        "Язык: {lang_display}\nБаллы: {points}\nСтрик: {streak}\nСтатус: {status}\nРегистрация: {joined}",
        "👤 <b>User</b>\n\nID: <code>{id}</code>\nName: {name}\nUsername: @{username}\n"
        "Language: {lang_display}\nPoints: {points}\nStreak: {streak}\nStatus: {status}\nJoined: {joined}",
        "👤 <b>Kullanıcı</b>\n\nID: <code>{id}</code>\nİsim: {name}\nKullanıcı adı: @{username}\n"
        "Dil: {lang_display}\nPuan: {points}\nSeri: {streak}\nDurum: {status}\nKatılma: {joined}",
        "👤 <b>Пайдаланушы</b>\n\nID: <code>{id}</code>\nАты: {name}\nUsername: @{username}\n"
        "Тіл: {lang_display}\nҰпай: {points}\nStreak: {streak}\nМәртебе: {status}\nТіркелген: {joined}",
        "👤 <b>المستخدم</b>\n\nID: <code>{id}</code>\nالاسم: {name}\nاسم المستخدم: @{username}\n"
        "اللغة: {lang_display}\nالنقاط: {points}\nالتتابع: {streak}\nالحالة: {status}\nالانضمام: {joined}",
    ),
    "status_active": _t("🟢 Faol", "🟢 Активен", "🟢 Active", "🟢 Aktif", "🟢 Белсенді", "🟢 نشط"),
    "status_banned": _t("🔴 Bloklangan", "🔴 Заблокирован", "🔴 Banned", "🔴 Engellendi", "🔴 Бұғатталған", "🔴 محظور"),
    "btn_ban": _t("🚫 Bloklash", "🚫 Заблокировать", "🚫 Ban", "🚫 Engelle", "🚫 Бұғаттау", "🚫 حظر"),
    "btn_unban": _t("✅ Blokdan chiqarish", "✅ Разблокировать", "✅ Unban", "✅ Engeli kaldır", "✅ Бұғаттан босату", "✅ إلغاء الحظر"),
    "user_banned_msg": _t("🚫 Foydalanuvchi bloklandi.", "🚫 Пользователь заблокирован.", "🚫 User banned.",
                           "🚫 Kullanıcı engellendi.", "🚫 Пайдаланушы бұғатталды.", "🚫 تم حظر المستخدم."),
    "user_unbanned_msg": _t("✅ Foydalanuvchi blokdan chiqarildi.", "✅ Пользователь разблокирован.", "✅ User unbanned.",
                             "✅ Kullanıcının engeli kaldırıldı.", "✅ Пайдаланушы бұғаттан босатылды.", "✅ تم إلغاء حظر المستخدم."),
    "you_are_banned": _t(
        "🚫 Siz botdan foydalanish huquqidan mahrum qilingansiz.",
        "🚫 Вы заблокированы и не можете пользоваться ботом.",
        "🚫 You have been banned from using this bot.",
        "🚫 Bu botu kullanma yetkiniz engellendi.",
        "🚫 Сіз ботты пайдалану құқығынан айырылдыңыз.",
        "🚫 تم حظرك من استخدام هذا البوت.",
    ),
    "admin_words_stats": _t(
        "📖 <b>So'zlar bazasi</b>\n\nJami so'zlar soni: <b>{count}</b>\nKategoriyalar: {categories}",
        "📖 <b>База слов</b>\n\nВсего слов: <b>{count}</b>\nКатегории: {categories}",
        "📖 <b>Word bank</b>\n\nTotal words: <b>{count}</b>\nCategories: {categories}",
        "📖 <b>Kelime bankası</b>\n\nToplam kelime: <b>{count}</b>\nKategoriler: {categories}",
        "📖 <b>Сөздер базасы</b>\n\nБарлық сөздер: <b>{count}</b>\nСанаттар: {categories}",
        "📖 <b>بنك الكلمات</b>\n\nإجمالي الكلمات: <b>{count}</b>\nالفئات: {categories}",
    ),
    "no_logs": _t("ℹ️ Hozircha loglar mavjud emas.", "ℹ️ Логов пока нет.", "ℹ️ No logs yet.",
                   "ℹ️ Henüz günlük yok.", "ℹ️ Әзірге журналдар жоқ.", "ℹ️ لا توجد سجلات حتى الآن."),

    # --- Xatoliklar / umumiy ---
    "generic_error": _t(
        "⚠️ Nimadir noto'g'ri ketdi. Iltimos, /start buyrug'ini qayta yuboring.",
        "⚠️ Что-то пошло не так. Пожалуйста, отправьте /start заново.",
        "⚠️ Something went wrong. Please send /start again.",
        "⚠️ Bir şeyler ters gitti. Lütfen /start komutunu tekrar gönderin.",
        "⚠️ Бірдеңе дұрыс болмады. /start пәрменін қайта жіберіңіз.",
        "⚠️ حدث خطأ ما. يرجى إرسال /start مرة أخرى.",
    ),
    "cancelled": _t("❌ Bekor qilindi.", "❌ Отменено.", "❌ Cancelled.", "❌ İptal edildi.", "❌ Болдырылды.", "❌ تم الإلغاء."),
    "not_registered": _t(
        "ℹ️ Iltimos, avval /start buyrug'ini yuboring.",
        "ℹ️ Пожалуйста, сначала отправьте /start.",
        "ℹ️ Please send /start first.",
        "ℹ️ Lütfen önce /start komutunu gönderin.",
        "ℹ️ Алдымен /start пәрменін жіберіңіз.",
        "ℹ️ يرجى إرسال /start أولاً.",
    ),
}


def tr(key: str, lang: str, **kwargs) -> str:
    """Berilgan kalit va til bo'yicha tarjima qilingan matnni qaytaradi.
    Agar kalit yoki til topilmasa, xavfsiz fallback (uz yoki xato matni) ishlatiladi."""
    entry = TRANSLATIONS.get(key)
    if entry is None:
        logger.warning("Tarjima kaliti topilmadi: %s", key)
        return key
    text = entry.get(lang) or entry.get(DEFAULT_LANGUAGE) or list(entry.values())[0]
    try:
        return text.format(**kwargs)
    except (KeyError, IndexError):
        return text


# ============================================================================
#  5-QISM:  FANLAR RO'YXATI (AI Repetitor uchun) — endi FAQAT matematika emas,
#           BALKI barcha fanlar qo'llab-quvvatlanadi
# ============================================================================

@dataclass(frozen=True)
class Subject:
    code: str
    icon: str
    names: Dict[str, str]  # til_kodi -> nomi


SUBJECTS: List[Subject] = [
    Subject("math", "➗", _t("Matematika", "Математика", "Mathematics", "Matematik", "Математика", "الرياضيات")),
    Subject("physics", "🧲", _t("Fizika", "Физика", "Physics", "Fizik", "Физика", "الفيزياء")),
    Subject("chemistry", "⚗️", _t("Kimyo", "Химия", "Chemistry", "Kimya", "Химия", "الكيمياء")),
    Subject("biology", "🧬", _t("Biologiya", "Биология", "Biology", "Biyoloji", "Биология", "الأحياء")),
    Subject("history", "🏛", _t("Tarix", "История", "History", "Tarih", "Тарих", "التاريخ")),
    Subject("geography", "🌍", _t("Geografiya", "География", "Geography", "Coğrafya", "География", "الجغرافيا")),
    Subject("literature", "📖", _t("Adabiyot / Ona tili", "Литература / Родной язык", "Literature / Native language",
                                    "Edebiyat / Ana dil", "Әдебиет / Ана тілі", "الأدب / اللغة الأم")),
    Subject("english", "🇬🇧", _t("Ingliz tili", "Английский язык", "English language",
                                  "İngilizce", "Ағылшын тілі", "اللغة الإنجليزية")),
    Subject("cs", "💻", _t("Informatika / Dasturlash", "Информатика / Программирование",
                           "Computer science / Programming", "Bilgisayar bilimi / Programlama",
                           "Информатика / Бағдарламалау", "علوم الحاسوب / البرمجة")),
    Subject("economics", "📈", _t("Iqtisodiyot", "Экономика", "Economics", "Ekonomi", "Экономика", "الاقتصاد")),
    Subject("other", "📚", _t("Boshqa fan", "Другой предмет", "Other subject", "Diğer ders", "Басқа пән", "مادة أخرى")),
]

SUBJECTS_BY_CODE: Dict[str, Subject] = {s.code: s for s in SUBJECTS}


# ============================================================================
#  6-QISM:  SO'Z BAZASI (Kunlik so'zlar uchun) — Ingliz tili so'zlari,
#           turli kategoriyalar va darajalar bo'yicha, 6 tilga tarjima bilan
# ============================================================================

@dataclass(frozen=True)
class Word:
    en: str
    transcription: str
    example: str
    category_key: str
    level: str  # beginner / intermediate / advanced
    translations: Dict[str, str]  # til_kodi -> tarjima


CATEGORY_NAMES: Dict[str, Dict[str, str]] = {
    "daily_life": _t("Kundalik hayot", "Повседневная жизнь", "Daily life", "Günlük hayat", "Күнделікті өмір", "الحياة اليومية"),
    "travel": _t("Sayohat", "Путешествия", "Travel", "Seyahat", "Саяхат", "السفر"),
    "food": _t("Ovqatlanish", "Еда", "Food", "Yemek", "Тамақ", "الطعام"),
    "work": _t("Ish va martaba", "Работа и карьера", "Work & career", "İş ve kariyer", "Жұмыс және мансап", "العمل والمهنة"),
    "technology": _t("Texnologiya", "Технологии", "Technology", "Teknoloji", "Технология", "التكنولوجيا"),
    "nature": _t("Tabiat", "Природа", "Nature", "Doğa", "Табиғат", "الطبيعة"),
    "emotions": _t("His-tuyg'ular", "Эмоции", "Emotions", "Duygular", "Эмоциялар", "المشاعر"),
    "education": _t("Ta'lim", "Образование", "Education", "Eğitim", "Білім", "التعليم"),
}


def W(en, transcription, example, category_key, level, uz, ru, en_tr, tr_, kk, ar):
    return Word(en, transcription, example, category_key, level,
                {"uz": uz, "ru": ru, "en": en_tr, "tr": tr_, "kk": kk, "ar": ar})


WORD_BANK: List[Word] = [
    # ---- daily_life ----
    W("household", "/ˈhaʊshoʊld/", "We share household chores every weekend.", "daily_life", "intermediate",
      "uy xo'jaligi", "домашнее хозяйство", "household", "ev işleri", "үй шаруашылығы", "الأسرة المعيشية"),
    W("routine", "/ruːˈtiːn/", "My morning routine starts at 6 AM.", "daily_life", "beginner",
      "kundalik tartib", "распорядок дня", "routine", "rutin", "күнделікті тәртіп", "روتين"),
    W("errand", "/ˈerənd/", "I need to run a few errands after work.", "daily_life", "intermediate",
      "mayda ish", "поручение", "errand", "ayak işi", "тапсырма", "مهمة"),
    W("neighbor", "/ˈneɪbər/", "Our neighbor helped us move the furniture.", "daily_life", "beginner",
      "qo'shni", "сосед", "neighbor", "komşu", "көрші", "جار"),
    W("laundry", "/ˈlɔːndri/", "I do laundry every Sunday morning.", "daily_life", "beginner",
      "kir yuvish", "стирка", "laundry", "çamaşır", "кір жуу", "الغسيل"),
    W("appliance", "/əˈplaɪəns/", "This kitchen appliance saves a lot of time.", "daily_life", "intermediate",
      "maishiy texnika", "бытовой прибор", "appliance", "cihaz", "тұрмыстық техника", "جهاز منزلي"),
    W("grocery", "/ˈɡroʊsəri/", "I buy groceries once a week.", "daily_life", "beginner",
      "oziq-ovqat mahsulotlari", "продукты", "grocery", "market alışverişi", "азық-түлік", "بقالة"),

    # ---- travel ----
    W("itinerary", "/aɪˈtɪnəreri/", "Our travel itinerary includes three cities.", "travel", "advanced",
      "sayohat rejasi", "маршрут", "itinerary", "seyahat planı", "саяхат жоспары", "خط سير الرحلة"),
    W("departure", "/dɪˈpɑːrtʃər/", "The departure time was delayed by an hour.", "travel", "intermediate",
      "jo'nab ketish", "отправление", "departure", "kalkış", "аттану", "المغادرة"),
    W("luggage", "/ˈlʌɡɪdʒ/", "Please keep an eye on your luggage.", "travel", "beginner",
      "yuk-tosh", "багаж", "luggage", "bagaj", "жүк-теңдер", "الأمتعة"),
    W("passport", "/ˈpæspɔːrt/", "Don't forget to bring your passport.", "travel", "beginner",
      "pasport", "паспорт", "passport", "pasaport", "паспорт", "جواز السفر"),
    W("destination", "/ˌdestɪˈneɪʃən/", "Paris is our final destination.", "travel", "intermediate",
      "manzil", "пункт назначения", "destination", "varış noktası", "межелі жер", "الوجهة"),
    W("layover", "/ˈleɪoʊvər/", "We have a five-hour layover in Dubai.", "travel", "advanced",
      "oraliq to'xtash", "пересадка", "layover", "aktarma", "аралық аялдама", "توقف مؤقت"),
    W("accommodation", "/əˌkɒməˈdeɪʃən/", "We booked our accommodation online.", "travel", "advanced",
      "turar joy", "жилье / размещение", "accommodation", "konaklama", "тұрғын үй", "الإقامة"),

    # ---- food ----
    W("appetizer", "/ˈæpɪtaɪzər/", "We ordered an appetizer before the main course.", "food", "intermediate",
      "salat/tansiq taom", "закуска", "appetizer", "meze", "тағамалды", "المقبلات"),
    W("ingredient", "/ɪnˈɡriːdiənt/", "Flour is the main ingredient in bread.", "food", "intermediate",
      "tarkibiy qism", "ингредиент", "ingredient", "malzeme", "құрам бөлігі", "مكون"),
    W("delicious", "/dɪˈlɪʃəs/", "This soup is absolutely delicious.", "food", "beginner",
      "mazali", "вкусный", "delicious", "lezzetli", "дәмді", "لذيذ"),
    W("recipe", "/ˈresəpi/", "She shared her grandmother's recipe.", "food", "beginner",
      "retsept", "рецепт", "recipe", "tarif", "рецепт", "وصفة"),
    W("nutritious", "/nuˈtrɪʃəs/", "Vegetables are nutritious and healthy.", "food", "advanced",
      "to'yimli", "питательный", "nutritious", "besleyici", "құнарлы", "مغذي"),
    W("beverage", "/ˈbevərɪdʒ/", "Would you like a hot or cold beverage?", "food", "intermediate",
      "ichimlik", "напиток", "beverage", "içecek", "сусын", "مشروب"),
    W("leftovers", "/ˈleftoʊvərz/", "We had leftovers for dinner tonight.", "food", "intermediate",
      "qolgan ovqat", "остатки еды", "leftovers", "artan yemek", "қалған тамақ", "بقايا الطعام"),

    # ---- work ----
    W("deadline", "/ˈdedlaɪn/", "We must finish the report before the deadline.", "work", "intermediate",
      "muddat", "срок сдачи", "deadline", "son teslim tarihi", "мерзім", "الموعد النهائي"),
    W("colleague", "/ˈkɒliːɡ/", "My colleague helped me with the project.", "work", "intermediate",
      "hamkasb", "коллега", "colleague", "iş arkadaşı", "әріптес", "زميل"),
    W("promotion", "/prəˈmoʊʃən/", "She received a promotion last month.", "work", "intermediate",
      "lavozim ko'tarilishi", "повышение", "promotion", "terfi", "жоғарылату", "ترقية"),
    W("resume", "/ˈrezəmeɪ/", "Please attach your resume to the email.", "work", "beginner",
      "rezyume", "резюме", "resume", "özgeçmiş", "түйіндеме", "السيرة الذاتية"),
    W("negotiate", "/nɪˈɡoʊʃieɪt/", "They negotiated a better salary.", "work", "advanced",
      "muzokara olib bormoq", "вести переговоры", "negotiate", "müzakere etmek", "келіссөз жүргізу", "التفاوض"),
    W("supervisor", "/ˈsuːpərvaɪzər/", "My supervisor reviewed my performance.", "work", "intermediate",
      "nazoratchi", "руководитель", "supervisor", "amir", "бақылаушы", "المشرف"),
    W("workload", "/ˈwɜːrkloʊd/", "Our workload increased this quarter.", "work", "advanced",
      "ish yuki", "рабочая нагрузка", "workload", "iş yükü", "жұмыс жүктемесі", "عبء العمل"),

    # ---- technology ----
    W("device", "/dɪˈvaɪs/", "This device connects to Wi-Fi automatically.", "technology", "beginner",
      "qurilma", "устройство", "device", "cihaz", "құрылғы", "جهاز"),
    W("software", "/ˈsɔːftwer/", "We need to update the software.", "technology", "beginner",
      "dasturiy ta'minot", "программное обеспечение", "software", "yazılım", "бағдарламалық қамтама", "برمجيات"),
    W("artificial", "/ˌɑːrtɪˈfɪʃəl/", "Artificial intelligence is changing the world.", "technology", "intermediate",
      "sun'iy", "искусственный", "artificial", "yapay", "жасанды", "اصطناعي"),
    W("network", "/ˈnetwɜːrk/", "The network connection is unstable.", "technology", "beginner",
      "tarmoq", "сеть", "network", "ağ", "желі", "شبكة"),
    W("encryption", "/ɪnˈkrɪpʃən/", "Encryption keeps your data safe.", "technology", "advanced",
      "shifrlash", "шифрование", "encryption", "şifreleme", "шифрлау", "التشفير"),
    W("algorithm", "/ˈælɡərɪðəm/", "The algorithm sorts the list quickly.", "technology", "advanced",
      "algoritm", "алгоритм", "algorithm", "algoritma", "алгоритм", "خوارزمية"),
    W("upgrade", "/ˈʌpɡreɪd/", "I need to upgrade my phone soon.", "technology", "intermediate",
      "yangilash", "обновление", "upgrade", "yükseltme", "жаңарту", "ترقية"),

    # ---- nature ----
    W("environment", "/ɪnˈvaɪrənmənt/", "We should protect the environment.", "nature", "intermediate",
      "atrof-muhit", "окружающая среда", "environment", "çevre", "қоршаған орта", "البيئة"),
    W("wildlife", "/ˈwaɪldlaɪf/", "This forest is home to diverse wildlife.", "nature", "intermediate",
      "yovvoyi tabiat", "дикая природа", "wildlife", "vahşi yaşam", "жабайы табиғат", "الحياة البرية"),
    W("drought", "/draʊt/", "The region suffered a severe drought.", "nature", "advanced",
      "qurg'oqchilik", "засуха", "drought", "kuraklık", "құрғақшылық", "الجفاف"),
    W("ecosystem", "/ˈiːkoʊsɪstəm/", "Coral reefs are a fragile ecosystem.", "nature", "advanced",
      "ekotizim", "экосистема", "ecosystem", "ekosistem", "экожүйе", "النظام البيئي"),
    W("sustainable", "/səˈsteɪnəbəl/", "We need sustainable energy sources.", "nature", "advanced",
      "barqaror", "устойчивый", "sustainable", "sürdürülebilir", "тұрақты", "مستدام"),
    W("breeze", "/briːz/", "A cool breeze blew through the valley.", "nature", "beginner",
      "shabada", "лёгкий ветер", "breeze", "esinti", "жеңіл жел", "نسيم"),
    W("wilderness", "/ˈwɪldərnəs/", "They camped in the wilderness for a week.", "nature", "advanced",
      "cho'l-biyobon", "дикая местность", "wilderness", "vahşi doğa", "иен дала", "البرية"),

    # ---- emotions ----
    W("excited", "/ɪkˈsaɪtɪd/", "I'm so excited about the trip!", "emotions", "beginner",
      "hayajonlangan", "взволнованный", "excited", "heyecanlı", "толқыған", "متحمس"),
    W("anxious", "/ˈæŋkʃəs/", "She felt anxious before the exam.", "emotions", "intermediate",
      "hovliqqan", "тревожный", "anxious", "endişeli", "мазасызданған", "قلق"),
    W("grateful", "/ˈɡreɪtfəl/", "I'm grateful for your help.", "emotions", "intermediate",
      "minnatdor", "благодарный", "grateful", "minnettar", "ризашылық білдірген", "ممتن"),
    W("frustrated", "/frʌˈstreɪtɪd/", "He was frustrated by the delay.", "emotions", "intermediate",
      "asabiylashgan", "разочарованный", "frustrated", "hayal kırıklığına uğramış", "ашуланған", "محبط"),
    W("confident", "/ˈkɒnfɪdənt/", "She spoke with great confidence.", "emotions", "beginner",
      "ishonchli", "уверенный", "confident", "kendinden emin", "сенімді", "واثق"),
    W("overwhelmed", "/ˌoʊvərˈwelmd/", "I felt overwhelmed by all the tasks.", "emotions", "advanced",
      "bosim ostida qolgan", "подавленный", "overwhelmed", "bunalmış", "қысымға түскен", "مرهق"),
    W("relieved", "/rɪˈliːvd/", "We were relieved to hear the good news.", "emotions", "intermediate",
      "yengil tortgan", "испытавший облегчение", "relieved", "rahatlamış", "жеңілдеген", "مرتاح"),

    # ---- education ----
    W("curriculum", "/kəˈrɪkjələm/", "The school updated its curriculum.", "education", "advanced",
      "o'quv dasturi", "учебная программа", "curriculum", "müfredat", "оқу бағдарламасы", "المنهج الدراسي"),
    W("lecture", "/ˈlektʃər/", "The professor gave an interesting lecture.", "education", "beginner",
      "ma'ruza", "лекция", "lecture", "ders", "дәріс", "محاضرة"),
    W("scholarship", "/ˈskɒlərʃɪp/", "She won a full scholarship.", "education", "intermediate",
      "stipendiya", "стипендия", "scholarship", "burs", "стипендия", "منحة دراسية"),
    W("assignment", "/əˈsaɪnmənt/", "Submit your assignment by Friday.", "education", "beginner",
      "topshiriq", "задание", "assignment", "ödev", "тапсырма", "واجب"),
    W("graduate", "/ˈɡrædʒueɪt/", "He will graduate next spring.", "education", "beginner",
      "bitiruvchi bo'lmoq", "выпускник / оканчивать", "graduate", "mezun olmak", "түлек болу", "التخرج"),
    W("literacy", "/ˈlɪtərəsi/", "Improving literacy is a national goal.", "education", "advanced",
      "savodxonlik", "грамотность", "literacy", "okuryazarlık", "сауаттылық", "محو الأمية"),
    W("comprehension", "/ˌkɒmprɪˈhenʃən/", "Reading comprehension improves with practice.", "education", "advanced",
      "tushunish", "понимание", "comprehension", "kavrama", "түсіну", "الفهم"),
]

WORDS_BY_ID: Dict[int, Word] = {i: w for i, w in enumerate(WORD_BANK)}
CATEGORY_KEYS: List[str] = sorted({w.category_key for w in WORD_BANK})


# ============================================================================
#  7-QISM:  MA'LUMOTLAR BAZASI (SQLite) BILAN ISHLASH
# ============================================================================

class Database:
    """SQLite ma'lumotlar bazasi bilan ishlovchi klass.

    Barcha SQL so'rovlar shu yerda markazlashtirilgan — bu boshqa qismlarni
    ma'lumotlar bazasi tafsilotlaridan ajratib turadi (separation of concerns).
    Thread-safe bo'lishi uchun har bir operatsiyada yangi connection ochiladi
    (SQLite fayl darajasida yengil bo'lgani uchun bu yondashuv xavfsiz).
    """

    def __init__(self, path: str):
        self.path = path
        self._init_schema()

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    telegram_id     INTEGER PRIMARY KEY,
                    username        TEXT,
                    first_name      TEXT,
                    language        TEXT DEFAULT 'uz',
                    points          INTEGER DEFAULT 0,
                    streak          INTEGER DEFAULT 0,
                    last_word_date  TEXT,
                    last_active     TEXT,
                    words_learned   INTEGER DEFAULT 0,
                    tests_taken     INTEGER DEFAULT 0,
                    ai_requests     INTEGER DEFAULT 0,
                    is_admin        INTEGER DEFAULT 0,
                    is_banned       INTEGER DEFAULT 0,
                    joined_at       TEXT
                );

                CREATE TABLE IF NOT EXISTS word_progress (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    telegram_id     INTEGER NOT NULL,
                    word_en         TEXT NOT NULL,
                    sent_date       TEXT NOT NULL,
                    pronounced_ok   INTEGER DEFAULT 0,
                    FOREIGN KEY (telegram_id) REFERENCES users(telegram_id)
                );

                CREATE TABLE IF NOT EXISTS test_results (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    telegram_id     INTEGER NOT NULL,
                    correct_count   INTEGER NOT NULL,
                    total_count     INTEGER NOT NULL,
                    created_at      TEXT NOT NULL,
                    FOREIGN KEY (telegram_id) REFERENCES users(telegram_id)
                );

                CREATE TABLE IF NOT EXISTS ai_logs (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    telegram_id     INTEGER NOT NULL,
                    subject         TEXT,
                    question_type   TEXT,
                    question_text   TEXT,
                    created_at      TEXT NOT NULL,
                    FOREIGN KEY (telegram_id) REFERENCES users(telegram_id)
                );

                CREATE TABLE IF NOT EXISTS broadcasts (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    admin_id        INTEGER NOT NULL,
                    message_text    TEXT NOT NULL,
                    sent_count      INTEGER DEFAULT 0,
                    failed_count    INTEGER DEFAULT 0,
                    created_at      TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_word_progress_user
                    ON word_progress(telegram_id, sent_date);
                CREATE INDEX IF NOT EXISTS idx_ai_logs_user
                    ON ai_logs(telegram_id);
                """
            )
        logger.info("Ma'lumotlar bazasi tayyor: %s", self.path)

    # ------------------------------------------------------------------
    # Foydalanuvchilar bilan ishlash
    # ------------------------------------------------------------------

    def get_or_create_user(self, tg_user: TgUser) -> sqlite3.Row:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE telegram_id = ?", (tg_user.id,)
            ).fetchone()
            if row is not None:
                conn.execute(
                    "UPDATE users SET username = ?, first_name = ?, last_active = ? "
                    "WHERE telegram_id = ?",
                    (tg_user.username, tg_user.first_name, _now_iso(), tg_user.id),
                )
                row = conn.execute(
                    "SELECT * FROM users WHERE telegram_id = ?", (tg_user.id,)
                ).fetchone()
                return row

            is_admin = 1 if tg_user.id in Config.ADMIN_IDS else 0
            conn.execute(
                "INSERT INTO users (telegram_id, username, first_name, language, "
                "points, streak, last_active, is_admin, is_banned, joined_at) "
                "VALUES (?, ?, ?, ?, 0, 0, ?, ?, 0, ?)",
                (
                    tg_user.id, tg_user.username, tg_user.first_name,
                    DEFAULT_LANGUAGE, _now_iso(), is_admin, _now_iso(),
                ),
            )
            row = conn.execute(
                "SELECT * FROM users WHERE telegram_id = ?", (tg_user.id,)
            ).fetchone()
            logger.info("Yangi foydalanuvchi ro'yxatdan o'tdi: %s (%s)", tg_user.id, tg_user.username)
            return row

    def get_user(self, telegram_id: int) -> Optional[sqlite3.Row]:
        with self._conn() as conn:
            return conn.execute(
                "SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)
            ).fetchone()

    def find_user(self, identifier: str) -> Optional[sqlite3.Row]:
        """ID yoki username bo'yicha foydalanuvchini topadi."""
        identifier = identifier.strip().lstrip("@")
        with self._conn() as conn:
            if identifier.isdigit():
                row = conn.execute(
                    "SELECT * FROM users WHERE telegram_id = ?", (int(identifier),)
                ).fetchone()
                if row:
                    return row
            return conn.execute(
                "SELECT * FROM users WHERE username = ? COLLATE NOCASE", (identifier,)
            ).fetchone()

    def set_language(self, telegram_id: int, language: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE users SET language = ? WHERE telegram_id = ?",
                (language, telegram_id),
            )

    def set_banned(self, telegram_id: int, banned: bool) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE users SET is_banned = ? WHERE telegram_id = ?",
                (1 if banned else 0, telegram_id),
            )

    def add_points(self, telegram_id: int, points: int) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE users SET points = points + ? WHERE telegram_id = ?",
                (points, telegram_id),
            )

    def touch_active(self, telegram_id: int) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE users SET last_active = ? WHERE telegram_id = ?",
                (_now_iso(), telegram_id),
            )

    def update_streak_if_new_day(self, telegram_id: int) -> int:
        """Agar foydalanuvchi bugun birinchi marta so'z olayotgan bo'lsa,
        streak'ni yangilaydi (ketma-ket kunlarni hisoblaydi) va yangi streak qiymatini qaytaradi."""
        today = date.today().isoformat()
        with self._conn() as conn:
            row = conn.execute(
                "SELECT streak, last_word_date FROM users WHERE telegram_id = ?",
                (telegram_id,),
            ).fetchone()
            if row is None:
                return 0
            last_date = row["last_word_date"]
            streak = row["streak"] or 0
            if last_date == today:
                return streak  # bugun allaqachon yangilangan
            yesterday = (date.today() - timedelta(days=1)).isoformat()
            new_streak = streak + 1 if last_date == yesterday else 1
            conn.execute(
                "UPDATE users SET streak = ?, last_word_date = ? WHERE telegram_id = ?",
                (new_streak, today, telegram_id),
            )
            return new_streak

    def has_received_words_today(self, telegram_id: int) -> bool:
        today = date.today().isoformat()
        with self._conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) as c FROM word_progress WHERE telegram_id = ? AND sent_date = ?",
                (telegram_id, today),
            ).fetchone()
            return row["c"] > 0

    def all_active_users(self) -> List[sqlite3.Row]:
        with self._conn() as conn:
            return conn.execute(
                "SELECT * FROM users WHERE is_banned = 0"
            ).fetchall()

    def all_users(self) -> List[sqlite3.Row]:
        with self._conn() as conn:
            return conn.execute("SELECT * FROM users ORDER BY joined_at DESC").fetchall()

    # ------------------------------------------------------------------
    # So'zlar bilan ishlash
    # ------------------------------------------------------------------

    def record_word_sent(self, telegram_id: int, word_en: str, pronounced_ok: bool = False) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO word_progress (telegram_id, word_en, sent_date, pronounced_ok) "
                "VALUES (?, ?, ?, ?)",
                (telegram_id, word_en, date.today().isoformat(), int(pronounced_ok)),
            )
            conn.execute(
                "UPDATE users SET words_learned = words_learned + 1 WHERE telegram_id = ?",
                (telegram_id,),
            )

    def mark_pronunciation(self, telegram_id: int, word_en: str, ok: bool) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE word_progress SET pronounced_ok = ? "
                "WHERE id = (SELECT id FROM word_progress WHERE telegram_id = ? AND word_en = ? "
                "ORDER BY id DESC LIMIT 1)",
                (int(ok), telegram_id, word_en),
            )

    def get_learned_words(self, telegram_id: int, limit: int = 200) -> List[str]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT DISTINCT word_en FROM word_progress WHERE telegram_id = ? "
                "ORDER BY id DESC LIMIT ?",
                (telegram_id, limit),
            ).fetchall()
            return [r["word_en"] for r in rows]

    def total_words_sent(self) -> int:
        with self._conn() as conn:
            row = conn.execute("SELECT COUNT(*) as c FROM word_progress").fetchone()
            return row["c"]

    # ------------------------------------------------------------------
    # Test natijalari
    # ------------------------------------------------------------------

    def record_test_result(self, telegram_id: int, correct: int, total: int) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO test_results (telegram_id, correct_count, total_count, created_at) "
                "VALUES (?, ?, ?, ?)",
                (telegram_id, correct, total, _now_iso()),
            )
            conn.execute(
                "UPDATE users SET tests_taken = tests_taken + 1 WHERE telegram_id = ?",
                (telegram_id,),
            )

    def total_tests(self) -> int:
        with self._conn() as conn:
            row = conn.execute("SELECT COUNT(*) as c FROM test_results").fetchone()
            return row["c"]

    # ------------------------------------------------------------------
    # AI so'rovlari logi
    # ------------------------------------------------------------------

    def log_ai_request(self, telegram_id: int, subject: str, qtype: str, text_preview: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO ai_logs (telegram_id, subject, question_type, question_text, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (telegram_id, subject, qtype, text_preview[:500], _now_iso()),
            )
            conn.execute(
                "UPDATE users SET ai_requests = ai_requests + 1 WHERE telegram_id = ?",
                (telegram_id,),
            )

    def total_ai_requests(self) -> int:
        with self._conn() as conn:
            row = conn.execute("SELECT COUNT(*) as c FROM ai_logs").fetchone()
            return row["c"]

    def recent_ai_logs(self, limit: int = 15) -> List[sqlite3.Row]:
        with self._conn() as conn:
            return conn.execute(
                "SELECT ai_logs.*, users.username, users.first_name FROM ai_logs "
                "JOIN users ON users.telegram_id = ai_logs.telegram_id "
                "ORDER BY ai_logs.id DESC LIMIT ?",
                (limit,),
            ).fetchall()

    # ------------------------------------------------------------------
    # Statistika
    # ------------------------------------------------------------------

    def get_stats(self) -> Dict[str, Any]:
        with self._conn() as conn:
            total_users = conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]
            banned = conn.execute("SELECT COUNT(*) c FROM users WHERE is_banned = 1").fetchone()["c"]
            today = date.today().isoformat()
            active_today = conn.execute(
                "SELECT COUNT(*) c FROM users WHERE substr(last_active, 1, 10) = ?", (today,)
            ).fetchone()["c"]
            total_points = conn.execute("SELECT COALESCE(SUM(points),0) s FROM users").fetchone()["s"]
        return {
            "total_users": total_users,
            "banned": banned,
            "active_today": active_today,
            "total_words_sent": self.total_words_sent(),
            "total_tests": self.total_tests(),
            "total_ai_requests": self.total_ai_requests(),
            "total_points": total_points,
        }

    def leaderboard(self, limit: int = 10) -> List[sqlite3.Row]:
        with self._conn() as conn:
            return conn.execute(
                "SELECT * FROM users WHERE is_banned = 0 ORDER BY points DESC LIMIT ?",
                (limit,),
            ).fetchall()

    def record_broadcast(self, admin_id: int, text: str, sent: int, failed: int) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO broadcasts (admin_id, message_text, sent_count, failed_count, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (admin_id, text, sent, failed, _now_iso()),
            )


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# Global database instansi (bot ishga tushganda yaratiladi)
db: Optional[Database] = None


# ============================================================================
#  8-QISM:  AI REPETITOR — Google Gemini orqali barcha fanlar bo'yicha yordam
# ============================================================================

class AITutor:
    """Barcha fanlar (matematika, fizika, kimyo, biologiya, tarix, adabiyot,
    ingliz tili, informatika va boshqalar) bo'yicha savollarga bosqichma-bosqich
    javob beruvchi AI modul. Google Gemini (multimodal) orqali ishlaydi va
    matn, rasm (vision) hamda ovozli xabar (audio) kirishlarini bevosita
    qo'llab-quvvatlaydi — buning uchun alohida "vision" yoki "audio" modeli
    kerak emas, bitta Gemini modeli barchasini tushunadi.
    """

    def __init__(self, api_key: str):
        self.client = None
        if api_key and _GEMINI_AVAILABLE:
            try:
                self.client = genai.Client(api_key=api_key)
            except Exception as e:
                logger.exception("AITutor: Gemini mijozini ishga tushirishda xatolik: %s", e)
                self.client = None
        else:
            logger.warning(
                "AITutor: Gemini mijozi ishga tushmadi (GEMINI_API_KEY yo'q yoki "
                "'google-genai' kutubxonasi o'rnatilmagan)."
            )

    @staticmethod
    def _lang_name(lang: str) -> str:
        return {
            "uz": "Uzbek", "ru": "Russian", "en": "English",
            "tr": "Turkish", "kk": "Kazakh", "ar": "Arabic",
        }.get(lang, "Uzbek")

    def _system_prompt(self, lang: str, subject: Optional[str]) -> str:
        subject_hint = ""
        if subject and subject != "auto":
            subj = SUBJECTS_BY_CODE.get(subject)
            if subj:
                subject_hint = f"The subject is: {subj.names.get('en', subject)}. "
        return (
            "You are an excellent, patient, and encouraging private tutor who helps school "
            "and university students understand ANY academic subject — mathematics, physics, "
            "chemistry, biology, history, geography, literature, native language grammar, "
            "English language, computer science, economics, and any other subject. "
            f"{subject_hint}"
            "The student will send you a problem, exercise, or question (sometimes as a photo of "
            "handwriting or a textbook page, sometimes as typed text). "
            "Your job: \n"
            "1. Briefly restate what the problem/question is asking (1-2 sentences).\n"
            "2. Solve or explain it in clear, numbered, step-by-step form. Show all reasoning, "
            "formulas, and intermediate results — never skip steps.\n"
            "3. Give the final answer clearly marked at the end.\n"
            "4. Keep the tone warm, supportive, and simple — as if explaining to a student who is "
            "struggling with the topic. Avoid unnecessary jargon; define any technical term you use.\n"
            f"Respond ENTIRELY in {self._lang_name(lang)} language, regardless of what language the "
            "problem is written in, unless the subject itself is a foreign-language-learning exercise "
            "(e.g. English grammar) in which case keep the target-language examples in that language "
            f"but explanations in {self._lang_name(lang)}.\n"
            "Use Telegram HTML formatting only: <b>bold</b>, <i>italic</i>, <code>code</code> — do NOT "
            "use Markdown asterisks or headers. Keep the whole response under 3500 characters."
        )

    @staticmethod
    def _extract_text(response) -> str:
        """Gemini javobidan matnni xavfsiz tarzda ajratib oladi
        (ba'zan .text bo'sh bo'lishi mumkin, shu holatda candidates orqali tekshiradi)."""
        try:
            text = (response.text or "").strip()
            if text:
                return text
        except Exception:
            pass
        try:
            for cand in response.candidates:
                for part in cand.content.parts:
                    if getattr(part, "text", ""):
                        return part.text.strip()
        except Exception:
            pass
        return ""

    async def solve_text(self, question: str, lang: str, subject: Optional[str]) -> str:
        if not self.client:
            return tr("ai_error", lang)
        try:
            prompt = f"{self._system_prompt(lang, subject)}\n\n---\n\nStudent's question:\n{question}"
            response = await asyncio.to_thread(
                self.client.models.generate_content,
                model=Config.GEMINI_MODEL,
                contents=[prompt],
                config=genai_types.GenerateContentConfig(temperature=0.4, max_output_tokens=1500),
            )
            text = self._extract_text(response)
            return text or tr("ai_error", lang)
        except Exception as e:
            logger.exception("AITutor.solve_text xatolik: %s", e)
            return tr("ai_error", lang)

    async def solve_image(self, image_bytes: bytes, lang: str, subject: Optional[str],
                           caption: str = "") -> str:
        if not self.client:
            return tr("ai_error", lang)
        try:
            user_text = caption.strip() or (
                "Please look at the photo and solve/explain the problem shown in it, "
                "step by step."
            )
            prompt = f"{self._system_prompt(lang, subject)}\n\n---\n\nStudent's message:\n{user_text}"
            image_part = genai_types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg")
            response = await asyncio.to_thread(
                self.client.models.generate_content,
                model=Config.GEMINI_MODEL,
                contents=[prompt, image_part],
                config=genai_types.GenerateContentConfig(temperature=0.4, max_output_tokens=1600),
            )
            text = self._extract_text(response)
            return text or tr("ai_error", lang)
        except Exception as e:
            logger.exception("AITutor.solve_image xatolik: %s", e)
            return tr("ai_error", lang)

    async def transcribe_audio(self, audio_bytes: bytes, filename: str = "voice.ogg") -> Optional[str]:
        """Ovozli xabarni Gemini orqali bevosita tinglab, unda aytilgan yagona
        so'zni matn ko'rinishida qaytaradi (talaffuzni tekshirish uchun)."""
        if not self.client:
            return None
        try:
            prompt = (
                "Listen carefully to this audio recording. The speaker is pronouncing a single "
                "English word. Reply with ONLY that word, in lowercase English letters, with no "
                "punctuation, no explanation, and nothing else. If you cannot understand any word, "
                "reply with an empty response."
            )
            audio_part = genai_types.Part.from_bytes(data=audio_bytes, mime_type="audio/ogg")
            response = await asyncio.to_thread(
                self.client.models.generate_content,
                model=Config.GEMINI_MODEL,
                contents=[prompt, audio_part],
                config=genai_types.GenerateContentConfig(temperature=0.0, max_output_tokens=20),
            )
            return self._extract_text(response)
        except Exception as e:
            logger.exception("AITutor.transcribe_audio xatolik: %s", e)
            return None


ai_tutor: Optional[AITutor] = None


def _normalize_word(w: str) -> str:
    return re.sub(r"[^a-z]", "", w.lower())


def check_pronunciation(expected_word: str, heard_text: str) -> bool:
    """Eshitilgan matnni kutilgan so'z bilan taqqoslaydi (soddalashtirilgan, lekin
    amaliy jihatdan ishonchli usul: normalizatsiya + qisman moslik)."""
    if not heard_text:
        return False
    expected = _normalize_word(expected_word)
    heard_words = [_normalize_word(w) for w in heard_text.split()]
    if expected in heard_words:
        return True
    # Yaqin moslikni tekshirish (masalan, kichik talaffuz xatolari uchun)
    for hw in heard_words:
        if not hw:
            continue
        common = len(set(hw) & set(expected))
        if hw == expected or (len(expected) > 3 and common >= len(expected) - 1):
            return True
    return False


# ============================================================================
#  9-QISM:  KLAVIATURALAR (Inline va Reply)
# ============================================================================

def kb_language_select(prefix: str = "setlang") -> InlineKeyboardMarkup:
    """Til tanlash klaviaturasi. `prefix` callback_data boshlanishini belgilaydi
    (masalan, ro'yxatdan o'tishda va sozlamalarda turlicha ishlatiladi)."""
    buttons = []
    row = []
    for code, meta in LANGUAGES.items():
        row.append(InlineKeyboardButton(f"{meta['flag']} {meta['name']}", callback_data=f"{prefix}:{code}"))
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    return InlineKeyboardMarkup(buttons)


def kb_main_menu(lang: str, is_admin: bool) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(tr("btn_daily_words", lang)), KeyboardButton(tr("btn_ai_tutor", lang))],
        [KeyboardButton(tr("btn_test", lang)), KeyboardButton(tr("btn_profile", lang))],
        [KeyboardButton(tr("btn_leaderboard", lang)), KeyboardButton(tr("btn_settings", lang))],
        [KeyboardButton(tr("btn_help", lang))],
    ]
    if is_admin:
        rows.append([KeyboardButton(tr("btn_admin", lang))])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def kb_settings(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(tr("btn_change_lang", lang), callback_data="settings:changelang")],
    ])


def kb_get_words(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(tr("get_words_now", lang), callback_data="words:get")],
    ])


def kb_skip(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(tr("btn_skip", lang), callback_data="words:skip_audio")],
    ])


def kb_subjects(lang: str) -> InlineKeyboardMarkup:
    buttons = []
    row = []
    for subj in SUBJECTS:
        label = f"{subj.icon} {subj.names.get(lang, subj.names['en'])}"
        row.append(InlineKeyboardButton(label, callback_data=f"subject:{subj.code}"))
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    buttons.append([InlineKeyboardButton(tr("btn_auto_detect", lang), callback_data="subject:auto")])
    return InlineKeyboardMarkup(buttons)


def kb_test_options(options: List[str], correct_idx: int, i: int) -> InlineKeyboardMarkup:
    buttons = []
    for idx, opt in enumerate(options):
        buttons.append([InlineKeyboardButton(opt, callback_data=f"test:ans:{i}:{idx}:{correct_idx}")])
    return InlineKeyboardMarkup(buttons)


def kb_cancel(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(tr("btn_cancel", lang), callback_data="common:cancel")],
    ])


def kb_admin_menu(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(tr("btn_admin_stats", lang), callback_data="admin:stats"),
            InlineKeyboardButton(tr("btn_admin_broadcast", lang), callback_data="admin:broadcast"),
        ],
        [
            InlineKeyboardButton(tr("btn_admin_users", lang), callback_data="admin:users"),
            InlineKeyboardButton(tr("btn_admin_words", lang), callback_data="admin:words"),
        ],
        [
            InlineKeyboardButton(tr("btn_admin_logs", lang), callback_data="admin:logs"),
        ],
        [
            InlineKeyboardButton(tr("btn_admin_close", lang), callback_data="admin:close"),
        ],
    ])


def kb_admin_back(lang: str) -> InlineKeyboardMarkup:
    """Admin bo'lim ekranlarining pastida ko'rsatiladigan 'Admin panelga qaytish' tugmasi."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(tr("btn_admin_back", lang), callback_data="admin:menu")],
    ])


def kb_admin_stats(lang: str) -> InlineKeyboardMarkup:
    """Statistika ekrani uchun: yangilash + orqaga tugmalari."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(tr("btn_admin_refresh", lang), callback_data="admin:stats_refresh")],
        [InlineKeyboardButton(tr("btn_admin_back", lang), callback_data="admin:menu")],
    ])


def kb_admin_broadcast_confirm(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(tr("btn_confirm", lang), callback_data="admin:broadcast_confirm")],
        [InlineKeyboardButton(tr("btn_cancel", lang), callback_data="admin:broadcast_cancel")],
    ])


def kb_admin_user_actions(lang: str, telegram_id: int, is_banned: bool) -> InlineKeyboardMarkup:
    action = ("unban", tr("btn_unban", lang)) if is_banned else ("ban", tr("btn_ban", lang))
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(action[1], callback_data=f"admin:{action[0]}:{telegram_id}")],
        [InlineKeyboardButton(tr("btn_admin_back", lang), callback_data="admin:menu")],
    ])


# ============================================================================
#  10-QISM:  YORDAMCHI FUNKSIYALAR (Utilities)
# ============================================================================

def get_user_lang(context: ContextTypes.DEFAULT_TYPE, telegram_id: int) -> str:
    """Foydalanuvchi tilini avval keshdan (bot_data), topilmasa DB'dan oladi."""
    cache: Dict[int, str] = context.bot_data.setdefault("lang_cache", {})
    if telegram_id in cache:
        return cache[telegram_id]
    user = db.get_user(telegram_id)
    lang = user["language"] if user else DEFAULT_LANGUAGE
    cache[telegram_id] = lang
    return lang


def set_user_lang_cache(context: ContextTypes.DEFAULT_TYPE, telegram_id: int, lang: str) -> None:
    cache: Dict[int, str] = context.bot_data.setdefault("lang_cache", {})
    cache[telegram_id] = lang


def is_admin_user(telegram_id: int) -> bool:
    if telegram_id in Config.ADMIN_IDS:
        return True
    user = db.get_user(telegram_id)
    return bool(user and user["is_admin"])


def format_datetime_human(iso_str: Optional[str], lang: str) -> str:
    if not iso_str:
        return "-"
    try:
        dt = datetime.fromisoformat(iso_str)
        return dt.strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return iso_str


def medal_for_rank(rank: int) -> str:
    return {1: "🥇", 2: "🥈", 3: "🥉"}.get(rank, f"{rank}.")


def build_word_options(correct: Word, lang: str, pool: List[Word], n: int = 4) -> Tuple[List[str], int]:
    """Test uchun n ta variant tayyorlaydi (1 ta to'g'ri + (n-1) ta noto'g'ri), aralashtiradi."""
    wrong_pool = [w for w in pool if w.en != correct.en]
    sample_size = min(n - 1, len(wrong_pool))
    wrong_choices = random.sample(wrong_pool, sample_size) if sample_size > 0 else []
    options = [w.translations.get(lang, w.translations["en"]) for w in wrong_choices]
    correct_translation = correct.translations.get(lang, correct.translations["en"])
    options.append(correct_translation)
    random.shuffle(options)
    correct_idx = options.index(correct_translation)
    return options, correct_idx


def chunk_text(text: str, limit: int = 4000) -> List[str]:
    """Uzun matnlarni Telegram xabar chegarasidan (4096) oshib ketmasligi uchun bo'laklarga bo'ladi."""
    if len(text) <= limit:
        return [text]
    parts = []
    while text:
        if len(text) <= limit:
            parts.append(text)
            break
        split_at = text.rfind("\n", 0, limit)
        if split_at == -1:
            split_at = limit
        parts.append(text[:split_at])
        text = text[split_at:]
    return parts


def safe_html(text: str) -> str:
    """Foydalanuvchi kiritgan matnni HTML rejimida yuborishdan oldin xavfsizlashtiradi."""
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


# ============================================================================
#  11-QISM:  ASOSIY MENYU TUGMALARINI ANIQLASH
# ============================================================================

MENU_KEYS = [
    "btn_daily_words", "btn_ai_tutor", "btn_test", "btn_profile",
    "btn_leaderboard", "btn_settings", "btn_help", "btn_admin",
]


def resolve_menu_action(text: str, lang: str) -> Optional[str]:
    """Kelgan matnni foydalanuvchi tilidagi menyu tugmalari bilan solishtiradi
    va mos kalitni qaytaradi (yoki hech narsa topilmasa None)."""
    for key in MENU_KEYS:
        if text == tr(key, lang):
            return key
    return None


def clear_flow_flags(user_data: dict) -> None:
    """Foydalanuvchi boshqa bo'limga o'tganda, oldingi jarayon (flow) bayroqlarini tozalaydi."""
    for key in (
        "awaiting_pronunciation", "awaiting_ai_input", "awaiting_broadcast",
        "awaiting_user_search", "daily_words", "word_index", "current_word_en",
        "test_questions", "test_index", "test_correct", "ai_subject",
        "broadcast_text", "found_user_id",
    ):
        user_data.pop(key, None)


# ============================================================================
#  12-QISM:  ASOSIY BUYRUQLAR (/start, /menu, /lang, /profile, /help)
# ============================================================================

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    tg_user = update.effective_user
    user = db.get_or_create_user(tg_user)
    if user["is_banned"]:
        await update.message.reply_text(tr("you_are_banned", user["language"]))
        return
    set_user_lang_cache(context, tg_user.id, user["language"])
    clear_flow_flags(context.user_data)

    # Har doim /start bosilganda tilni qayta tanlash imkoniyati beriladi (birinchi marta majburiy)
    await update.message.reply_text(
        tr("welcome", user["language"], name=tg_user.first_name or "do'st"),
        parse_mode=ParseMode.HTML,
        reply_markup=kb_language_select(prefix="setlang"),
    )


async def cmd_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    tg_user = update.effective_user
    user = db.get_user(tg_user.id)
    if user is None:
        await update.message.reply_text(tr("not_registered", DEFAULT_LANGUAGE))
        return
    if user["is_banned"]:
        await update.message.reply_text(tr("you_are_banned", user["language"]))
        return
    lang = user["language"]
    clear_flow_flags(context.user_data)
    await update.message.reply_text(
        tr("main_menu_title", lang),
        parse_mode=ParseMode.HTML,
        reply_markup=kb_main_menu(lang, is_admin_user(tg_user.id)),
    )


async def cmd_lang(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    tg_user = update.effective_user
    user = db.get_or_create_user(tg_user)
    await update.message.reply_text(
        "🌐 " + tr("btn_change_lang", user["language"]),
        reply_markup=kb_language_select(prefix="changelang"),
    )


async def cmd_profile(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await send_profile(update.effective_chat.id, update.effective_user.id, context)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    tg_user = update.effective_user
    user = db.get_or_create_user(tg_user)
    await update.message.reply_text(tr("help_text", user["language"]), parse_mode=ParseMode.HTML)


async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    tg_user = update.effective_user
    user = db.get_or_create_user(tg_user)
    lang = user["language"]
    if not is_admin_user(tg_user.id):
        await update.message.reply_text(tr("admin_not_allowed", lang))
        return
    await update.message.reply_text(
        tr("admin_panel_header", lang), parse_mode=ParseMode.HTML, reply_markup=kb_admin_menu(lang)
    )


# ============================================================================
#  13-QISM:  TIL TANLASH CALLBACK'LARI
# ============================================================================

async def on_language_selected(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    prefix, lang_code = query.data.split(":", 1)
    tg_user = update.effective_user

    if lang_code not in LANGUAGES:
        return

    db.set_language(tg_user.id, lang_code)
    set_user_lang_cache(context, tg_user.id, lang_code)

    await query.edit_message_text(tr("lang_changed", lang_code))
    await context.bot.send_message(
        chat_id=tg_user.id,
        text=tr("main_menu_title", lang_code),
        parse_mode=ParseMode.HTML,
        reply_markup=kb_main_menu(lang_code, is_admin_user(tg_user.id)),
    )


# ============================================================================
#  14-QISM:  PROFIL VA REYTING
# ============================================================================

async def send_profile(chat_id: int, telegram_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = db.get_user(telegram_id)
    if user is None:
        return
    lang = user["language"]
    lang_display = f"{LANGUAGES[lang]['flag']} {LANGUAGES[lang]['name']}"
    text = tr(
        "profile_text", lang,
        id=user["telegram_id"],
        name=user["first_name"] or "-",
        lang_display=lang_display,
        points=user["points"],
        streak=user["streak"],
        words_learned=user["words_learned"],
        tests_taken=user["tests_taken"],
        ai_requests=user["ai_requests"],
        joined=format_datetime_human(user["joined_at"], lang),
    )
    await context.bot.send_message(chat_id=chat_id, text=text, parse_mode=ParseMode.HTML)


async def send_leaderboard(chat_id: int, lang: str, context: ContextTypes.DEFAULT_TYPE) -> None:
    top_users = db.leaderboard(10)
    text = tr("leaderboard_title", lang)
    if not top_users:
        text += "—"
    else:
        for i, u in enumerate(top_users, start=1):
            name = u["first_name"] or (f"@{u['username']}" if u["username"] else str(u["telegram_id"]))
            text += tr("leaderboard_row", lang, medal=medal_for_rank(i), name=safe_html(name), points=u["points"])
    await context.bot.send_message(chat_id=chat_id, text=text, parse_mode=ParseMode.HTML)


# ============================================================================
#  15-QISM:  KUNLIK SO'ZLAR (INTERAKTIV TIL O'RGATUVCHI) OQIMI
# ============================================================================

async def show_daily_words_intro(chat_id: int, telegram_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    lang = get_user_lang(context, telegram_id)
    if db.has_received_words_today(telegram_id):
        await context.bot.send_message(chat_id=chat_id, text=tr("words_already_sent", lang))
        return
    await context.bot.send_message(
        chat_id=chat_id,
        text=tr("words_intro", lang, n=Config.DAILY_WORDS_COUNT),
        parse_mode=ParseMode.HTML,
        reply_markup=kb_get_words(lang),
    )


def _pick_daily_words(telegram_id: int, count: int) -> List[Word]:
    """Foydalanuvchi hali o'rganmagan so'zlarni ustuvor tarzda tanlaydi;
    agar barcha so'zlar tugagan bo'lsa, tasodifiy takrorlaydi."""
    learned = set(db.get_learned_words(telegram_id, limit=1000))
    fresh = [w for w in WORD_BANK if w.en not in learned]
    pool = fresh if len(fresh) >= count else WORD_BANK
    return random.sample(pool, min(count, len(pool)))


async def start_daily_words_session(query_or_msg_chat_id: int, telegram_id: int,
                                     context: ContextTypes.DEFAULT_TYPE) -> None:
    lang = get_user_lang(context, telegram_id)
    if db.has_received_words_today(telegram_id):
        await context.bot.send_message(chat_id=query_or_msg_chat_id, text=tr("words_already_sent", lang))
        return
    words = _pick_daily_words(telegram_id, Config.DAILY_WORDS_COUNT)
    context.user_data["daily_words"] = [w.en for w in words]
    context.user_data["word_index"] = 0
    context.user_data["daily_points"] = 0
    await send_next_daily_word(query_or_msg_chat_id, telegram_id, context)


async def send_next_daily_word(chat_id: int, telegram_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    lang = get_user_lang(context, telegram_id)
    words_en: List[str] = context.user_data.get("daily_words", [])
    idx: int = context.user_data.get("word_index", 0)

    if idx >= len(words_en):
        points = context.user_data.get("daily_points", 0)
        db.update_streak_if_new_day(telegram_id)
        await context.bot.send_message(
            chat_id=chat_id, text=tr("words_done", lang, points=points), parse_mode=ParseMode.HTML
        )
        clear_flow_flags(context.user_data)
        return

    word_en = words_en[idx]
    word = next((w for w in WORD_BANK if w.en == word_en), None)
    if word is None:
        context.user_data["word_index"] = idx + 1
        await send_next_daily_word(chat_id, telegram_id, context)
        return

    context.user_data["current_word_en"] = word_en
    context.user_data["awaiting_pronunciation"] = True

    category_name = CATEGORY_NAMES.get(word.category_key, {}).get(lang, word.category_key)
    translation = word.translations.get(lang, word.translations["en"])

    card_text = tr(
        "word_card", lang, word=word.en, transcription=word.transcription,
        translation=translation, example=safe_html(word.example), category=category_name,
    )
    await context.bot.send_message(chat_id=chat_id, text=card_text, parse_mode=ParseMode.HTML)
    await context.bot.send_message(
        chat_id=chat_id, text=tr("send_pronunciation", lang), reply_markup=kb_skip(lang)
    )


async def on_words_get_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    await start_daily_words_session(query.message.chat_id, update.effective_user.id, context)


async def on_words_skip_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    telegram_id = update.effective_user.id
    word_en = context.user_data.get("current_word_en")
    if word_en:
        db.record_word_sent(telegram_id, word_en, pronounced_ok=False)
    context.user_data["awaiting_pronunciation"] = False
    context.user_data["word_index"] = context.user_data.get("word_index", 0) + 1
    await send_next_daily_word(query.message.chat_id, telegram_id, context)


async def on_voice_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Foydalanuvchi kunlik so'zning talaffuzini ovozli xabar orqali yuborganda ishlaydi."""
    telegram_id = update.effective_user.id
    lang = get_user_lang(context, telegram_id)

    if not context.user_data.get("awaiting_pronunciation"):
        return  # kutilmagan ovozli xabar — e'tiborsiz qoldiramiz

    word_en = context.user_data.get("current_word_en")
    if not word_en:
        return

    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)
    status_msg = await update.message.reply_text(tr("analyzing_audio", lang))

    voice = update.message.voice or update.message.audio
    file = await context.bot.get_file(voice.file_id)
    audio_bytes = bytes(await file.download_as_bytearray())

    heard_text = await ai_tutor.transcribe_audio(audio_bytes, filename="voice.ogg") if ai_tutor else None
    ok = check_pronunciation(word_en, heard_text or "")

    db.record_word_sent(telegram_id, word_en, pronounced_ok=ok)
    if ok:
        db.add_points(telegram_id, 3)
        context.user_data["daily_points"] = context.user_data.get("daily_points", 0) + 3

    verdict = tr("verdict_good", lang) if ok else tr("verdict_bad", lang)
    await status_msg.edit_text(
        tr("pronunciation_result", lang, heard=safe_html(heard_text or "—"), word=word_en, verdict=verdict),
        parse_mode=ParseMode.HTML,
    )

    context.user_data["awaiting_pronunciation"] = False
    context.user_data["word_index"] = context.user_data.get("word_index", 0) + 1
    await send_next_daily_word(update.effective_chat.id, telegram_id, context)


# ============================================================================
#  16-QISM:  TEST / VIKTORINA OQIMI
# ============================================================================

async def start_test_session(chat_id: int, telegram_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    lang = get_user_lang(context, telegram_id)
    learned_words = set(db.get_learned_words(telegram_id, limit=1000))
    candidates = [w for w in WORD_BANK if w.en in learned_words] or WORD_BANK

    if not candidates:
        await context.bot.send_message(chat_id=chat_id, text=tr("test_no_words", lang))
        return

    count = min(5, len(candidates))
    questions = random.sample(candidates, count)
    context.user_data["test_questions"] = [w.en for w in questions]
    context.user_data["test_index"] = 0
    context.user_data["test_correct"] = 0
    await send_next_test_question(chat_id, telegram_id, context)


async def send_next_test_question(chat_id: int, telegram_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    lang = get_user_lang(context, telegram_id)
    q_words: List[str] = context.user_data.get("test_questions", [])
    idx: int = context.user_data.get("test_index", 0)

    if idx >= len(q_words):
        correct = context.user_data.get("test_correct", 0)
        total = len(q_words)
        points = correct * 2
        db.record_test_result(telegram_id, correct, total)
        db.add_points(telegram_id, points)
        await context.bot.send_message(
            chat_id=chat_id,
            text=tr("test_finished", lang, correct=correct, total=total, points=points),
            parse_mode=ParseMode.HTML,
        )
        clear_flow_flags(context.user_data)
        return

    word_en = q_words[idx]
    word = next((w for w in WORD_BANK if w.en == word_en), None)
    if word is None:
        context.user_data["test_index"] = idx + 1
        await send_next_test_question(chat_id, telegram_id, context)
        return

    options, correct_idx = build_word_options(word, lang, WORD_BANK, n=4)
    text = tr("test_question", lang, i=idx + 1, total=len(q_words), word=word.en)
    await context.bot.send_message(
        chat_id=chat_id, text=text, parse_mode=ParseMode.HTML,
        reply_markup=kb_test_options(options, correct_idx, idx),
    )


async def on_test_answer_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    telegram_id = update.effective_user.id
    lang = get_user_lang(context, telegram_id)

    _, _, i_str, chosen_str, correct_str = query.data.split(":")
    i, chosen, correct_idx = int(i_str), int(chosen_str), int(correct_str)

    if i != context.user_data.get("test_index", -1):
        await query.answer()
        return  # eskirgan tugma bosilishi (double-click himoyasi)

    is_correct = chosen == correct_idx
    await query.answer(tr("test_correct", lang) if is_correct else tr("test_wrong", lang, answer=""))

    if is_correct:
        context.user_data["test_correct"] = context.user_data.get("test_correct", 0) + 1
        result_line = tr("test_correct", lang)
    else:
        options_markup = query.message.reply_markup
        correct_text = options_markup.inline_keyboard[correct_idx][0].text if options_markup else "-"
        result_line = tr("test_wrong", lang, answer=correct_text)

    try:
        await query.edit_message_reply_markup(reply_markup=None)
        await query.message.reply_text(result_line, parse_mode=ParseMode.HTML)
    except TelegramError:
        pass

    context.user_data["test_index"] = i + 1
    await send_next_test_question(query.message.chat_id, telegram_id, context)


# ============================================================================
#  17-QISM:  AI REPETITOR OQIMI (barcha fanlar)
# ============================================================================

async def show_ai_tutor_intro(chat_id: int, telegram_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    lang = get_user_lang(context, telegram_id)
    await context.bot.send_message(
        chat_id=chat_id, text=tr("ai_tutor_intro", lang), parse_mode=ParseMode.HTML,
    )
    await context.bot.send_message(
        chat_id=chat_id, text=tr("choose_subject", lang), reply_markup=kb_subjects(lang),
    )


async def on_subject_selected_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    telegram_id = update.effective_user.id
    lang = get_user_lang(context, telegram_id)
    subject_code = query.data.split(":", 1)[1]

    context.user_data["ai_subject"] = subject_code
    context.user_data["awaiting_ai_input"] = True

    await query.edit_message_reply_markup(reply_markup=None)
    await context.bot.send_message(chat_id=query.message.chat_id, text=tr("send_problem", lang))


async def _run_ai_and_reply(chat_id: int, telegram_id: int, context: ContextTypes.DEFAULT_TYPE,
                             *, text_question: Optional[str] = None,
                             image_bytes: Optional[bytes] = None, caption: str = "") -> None:
    lang = get_user_lang(context, telegram_id)
    subject = context.user_data.get("ai_subject", "auto")

    await context.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
    status_msg = await context.bot.send_message(chat_id=chat_id, text=tr("thinking", lang))

    if image_bytes is not None:
        answer = await ai_tutor.solve_image(image_bytes, lang, subject, caption=caption)
        preview = caption or "[image]"
        qtype = "image"
    else:
        answer = await ai_tutor.solve_text(text_question or "", lang, subject)
        preview = text_question or ""
        qtype = "text"

    db.log_ai_request(telegram_id, subject, qtype, preview)

    try:
        await status_msg.delete()
    except TelegramError:
        pass

    for chunk in chunk_text(answer):
        await context.bot.send_message(chat_id=chat_id, text=chunk, parse_mode=ParseMode.HTML)

    await context.bot.send_message(chat_id=chat_id, text=tr("ask_followup", lang))


async def on_photo_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    telegram_id = update.effective_user.id
    if not context.user_data.get("awaiting_ai_input"):
        return
    photo = update.message.photo[-1]
    file = await context.bot.get_file(photo.file_id)
    image_bytes = bytes(await file.download_as_bytearray())
    caption = update.message.caption or ""
    await _run_ai_and_reply(
        update.effective_chat.id, telegram_id, context, image_bytes=image_bytes, caption=caption
    )


async def on_document_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Agar foydalanuvchi rasmni fayl (document) sifatida yuborsa ham qo'llab-quvvatlanadi."""
    telegram_id = update.effective_user.id
    if not context.user_data.get("awaiting_ai_input"):
        return
    doc = update.message.document
    if not doc.mime_type or not doc.mime_type.startswith("image/"):
        return
    file = await context.bot.get_file(doc.file_id)
    image_bytes = bytes(await file.download_as_bytearray())
    caption = update.message.caption or ""
    await _run_ai_and_reply(
        update.effective_chat.id, telegram_id, context, image_bytes=image_bytes, caption=caption
    )


# ============================================================================
#  18-QISM:  SOZLAMALAR BO'LIMI
# ============================================================================

async def show_settings(chat_id: int, telegram_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    lang = get_user_lang(context, telegram_id)
    await context.bot.send_message(
        chat_id=chat_id, text=tr("btn_settings", lang), reply_markup=kb_settings(lang)
    )


async def on_settings_changelang_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    lang = get_user_lang(context, update.effective_user.id)
    await query.edit_message_text(tr("btn_change_lang", lang), reply_markup=kb_language_select(prefix="changelang"))


async def on_common_cancel_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    telegram_id = update.effective_user.id
    lang = get_user_lang(context, telegram_id)
    clear_flow_flags(context.user_data)
    try:
        await query.edit_message_reply_markup(reply_markup=None)
    except TelegramError:
        pass
    await context.bot.send_message(chat_id=query.message.chat_id, text=tr("cancelled", lang))


# ============================================================================
#  19-QISM:  ADMIN PANEL
# ============================================================================

async def show_admin_menu(chat_id: int, telegram_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    lang = get_user_lang(context, telegram_id)
    if not is_admin_user(telegram_id):
        await context.bot.send_message(chat_id=chat_id, text=tr("admin_not_allowed", lang))
        return
    await context.bot.send_message(
        chat_id=chat_id, text=tr("admin_panel_header", lang), parse_mode=ParseMode.HTML,
        reply_markup=kb_admin_menu(lang),
    )


def _build_admin_stats_text(lang: str) -> str:
    """Statistika matnini hisoblab, foizlar va yangilanish vaqti bilan tayyorlaydi."""
    stats = db.get_stats()
    total_users = stats["total_users"] or 0
    active_pct = round((stats["active_today"] / total_users) * 100, 1) if total_users else 0.0
    updated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return tr("admin_stats_text", lang, active_pct=active_pct, updated_at=updated_at, **stats)


async def on_admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    telegram_id = update.effective_user.id
    lang = get_user_lang(context, telegram_id)

    if not is_admin_user(telegram_id):
        await query.answer(tr("admin_not_allowed", lang), show_alert=True)
        return

    action = query.data.split(":", 1)[1]

    if action == "menu":
        await query.answer()
        try:
            await query.edit_message_text(
                tr("admin_panel_header", lang), parse_mode=ParseMode.HTML, reply_markup=kb_admin_menu(lang)
            )
        except TelegramError:
            await query.message.reply_text(
                tr("admin_panel_header", lang), parse_mode=ParseMode.HTML, reply_markup=kb_admin_menu(lang)
            )
        return

    if action == "close":
        await query.answer()
        try:
            await query.edit_message_reply_markup(reply_markup=None)
        except TelegramError:
            pass
        return

    if action == "stats":
        await query.answer()
        await query.message.reply_text(
            _build_admin_stats_text(lang), parse_mode=ParseMode.HTML, reply_markup=kb_admin_stats(lang)
        )
        return

    if action == "stats_refresh":
        try:
            await query.edit_message_text(
                _build_admin_stats_text(lang), parse_mode=ParseMode.HTML, reply_markup=kb_admin_stats(lang)
            )
            await query.answer(tr("btn_admin_refresh", lang))
        except BadRequest:
            # Matn o'zgarmagan bo'lsa Telegram xato qaytaradi — buni jimgina e'tiborsiz qoldiramiz
            await query.answer()
        return

    await query.answer()

    if action == "broadcast":
        context.user_data["awaiting_broadcast"] = True
        await query.message.reply_text(tr("admin_broadcast_prompt", lang), reply_markup=kb_cancel(lang))

    elif action == "users":
        context.user_data["awaiting_user_search"] = True
        await query.message.reply_text(tr("admin_users_prompt", lang), reply_markup=kb_cancel(lang))

    elif action == "words":
        categories = ", ".join(
            CATEGORY_NAMES.get(c, {}).get(lang, c) for c in CATEGORY_KEYS
        )
        await query.message.reply_text(
            tr("admin_words_stats", lang, count=len(WORD_BANK), categories=categories),
            parse_mode=ParseMode.HTML,
            reply_markup=kb_admin_back(lang),
        )

    elif action == "logs":
        logs = db.recent_ai_logs(15)
        if not logs:
            await query.message.reply_text(tr("no_logs", lang), reply_markup=kb_admin_back(lang))
        else:
            lines = ["📄 <b>So'nggi AI so'rovlari</b>\n〰️〰️〰️〰️〰️〰️〰️〰️〰️〰️\n"]
            for row in logs:
                name = row["first_name"] or (f"@{row['username']}" if row["username"] else str(row["telegram_id"]))
                subj = SUBJECTS_BY_CODE.get(row["subject"], None)
                subj_name = subj.names.get(lang, row["subject"]) if subj else (row["subject"] or "-")
                preview = (row["question_text"] or "")[:60]
                lines.append(
                    f"👤 <b>{safe_html(name)}</b> · {subj_name} · {row['question_type']}\n"
                    f"<i>{safe_html(preview)}</i>\n"
                )
            await query.message.reply_text(
                "\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=kb_admin_back(lang)
            )

    elif action == "broadcast_confirm":
        text = context.user_data.pop("broadcast_text", None)
        context.user_data["awaiting_broadcast"] = False
        if not text:
            await query.message.reply_text(tr("admin_broadcast_cancelled", lang), reply_markup=kb_admin_back(lang))
            return
        users = db.all_active_users()
        sent, failed = 0, 0
        for u in users:
            try:
                await context.bot.send_message(chat_id=u["telegram_id"], text=text)
                sent += 1
            except (Forbidden, BadRequest):
                failed += 1
            except TelegramError:
                failed += 1
            await asyncio.sleep(0.05)  # Telegram rate-limit'iga hurmat
        db.record_broadcast(telegram_id, text, sent, failed)
        await query.message.reply_text(
            tr("admin_broadcast_done", lang, sent=sent, failed=failed), reply_markup=kb_admin_back(lang)
        )

    elif action == "broadcast_cancel":
        context.user_data.pop("broadcast_text", None)
        context.user_data["awaiting_broadcast"] = False
        await query.message.reply_text(tr("admin_broadcast_cancelled", lang), reply_markup=kb_admin_back(lang))

    elif action.startswith("ban:") or action.startswith("unban:"):
        target_id = int(action.split(":", 1)[1])
        should_ban = action.startswith("ban:")
        db.set_banned(target_id, should_ban)
        await query.message.reply_text(
            tr("user_banned_msg", lang) if should_ban else tr("user_unbanned_msg", lang)
        )
        target_user = db.get_user(target_id)
        if target_user:
            await _send_admin_user_card(query.message.chat_id, target_user, lang, context)


async def _send_admin_user_card(chat_id: int, user_row: sqlite3.Row, lang: str,
                                 context: ContextTypes.DEFAULT_TYPE) -> None:
    lang_display = f"{LANGUAGES.get(user_row['language'], {}).get('flag', '')} {user_row['language']}"
    status = tr("status_banned", lang) if user_row["is_banned"] else tr("status_active", lang)
    text = tr(
        "admin_user_card", lang,
        id=user_row["telegram_id"],
        name=user_row["first_name"] or "-",
        username=user_row["username"] or "-",
        lang_display=lang_display,
        points=user_row["points"],
        streak=user_row["streak"],
        status=status,
        joined=format_datetime_human(user_row["joined_at"], lang),
    )
    await context.bot.send_message(
        chat_id=chat_id, text=text, parse_mode=ParseMode.HTML,
        reply_markup=kb_admin_user_actions(lang, user_row["telegram_id"], bool(user_row["is_banned"])),
    )


async def handle_admin_broadcast_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    telegram_id = update.effective_user.id
    lang = get_user_lang(context, telegram_id)
    text = update.message.text
    context.user_data["broadcast_text"] = text
    count = len(db.all_active_users())
    await update.message.reply_text(
        tr("admin_broadcast_confirm", lang, count=count, text=safe_html(text)),
        parse_mode=ParseMode.HTML,
        reply_markup=kb_admin_broadcast_confirm(lang),
    )


async def handle_admin_user_search_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    lang = get_user_lang(context, update.effective_user.id)
    context.user_data["awaiting_user_search"] = False
    query_text = update.message.text
    found = db.find_user(query_text)
    if not found:
        await update.message.reply_text(tr("admin_user_not_found", lang))
        return
    await _send_admin_user_card(update.effective_chat.id, found, lang, context)


# ============================================================================
#  20-QISM:  MARKAZIY MATN XABARLAR ROUTERI
# ============================================================================
#
#  Bot reply-klaviatura (asosiy menyu) va turli "kutish" holatlari (masalan,
#  AI javobini kutish, admin broadcast matnini kutish) asosida ishlaydi.
#  Har bir kelgan matn xabari shu funksiya orqali to'g'ri bo'limga yo'naltiriladi.
# ============================================================================

async def on_text_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    tg_user = update.effective_user
    user = db.get_or_create_user(tg_user)
    if user["is_banned"]:
        await update.message.reply_text(tr("you_are_banned", user["language"]))
        return

    db.touch_active(tg_user.id)
    lang = user["language"]
    text = (update.message.text or "").strip()
    chat_id = update.effective_chat.id

    # --- 1) Asosiy menyu tugmalari ---
    action = resolve_menu_action(text, lang)
    if action is not None:
        clear_flow_flags(context.user_data)

        if action == "btn_daily_words":
            await show_daily_words_intro(chat_id, tg_user.id, context)
        elif action == "btn_ai_tutor":
            await show_ai_tutor_intro(chat_id, tg_user.id, context)
        elif action == "btn_test":
            await start_test_session(chat_id, tg_user.id, context)
        elif action == "btn_profile":
            await send_profile(chat_id, tg_user.id, context)
        elif action == "btn_leaderboard":
            await send_leaderboard(chat_id, lang, context)
        elif action == "btn_settings":
            await show_settings(chat_id, tg_user.id, context)
        elif action == "btn_help":
            await update.message.reply_text(tr("help_text", lang), parse_mode=ParseMode.HTML)
        elif action == "btn_admin":
            await show_admin_menu(chat_id, tg_user.id, context)
        return

    # --- 2) Admin: broadcast matnini kutish ---
    if context.user_data.get("awaiting_broadcast") and is_admin_user(tg_user.id):
        await handle_admin_broadcast_text(update, context)
        return

    # --- 3) Admin: foydalanuvchi qidiruvini kutish ---
    if context.user_data.get("awaiting_user_search") and is_admin_user(tg_user.id):
        await handle_admin_user_search_text(update, context)
        return

    # --- 4) AI Repetitor: matnli savolni kutish ---
    if context.user_data.get("awaiting_ai_input"):
        await _run_ai_and_reply(chat_id, tg_user.id, context, text_question=text)
        return

    # --- 5) Hech biriga mos kelmasa — asosiy menyuni ko'rsatamiz ---
    await update.message.reply_text(
        tr("main_menu_title", lang), parse_mode=ParseMode.HTML,
        reply_markup=kb_main_menu(lang, is_admin_user(tg_user.id)),
    )


# ============================================================================
#  21-QISM:  MARKAZIY INLINE-CALLBACK ROUTERI
# ============================================================================

async def on_callback_query(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    data = update.callback_query.data or ""

    if data.startswith("setlang:") or data.startswith("changelang:"):
        await on_language_selected(update, context)
    elif data == "words:get":
        await on_words_get_callback(update, context)
    elif data == "words:skip_audio":
        await on_words_skip_callback(update, context)
    elif data.startswith("subject:"):
        await on_subject_selected_callback(update, context)
    elif data.startswith("test:ans:"):
        await on_test_answer_callback(update, context)
    elif data == "settings:changelang":
        await on_settings_changelang_callback(update, context)
    elif data == "common:cancel":
        await on_common_cancel_callback(update, context)
    elif data.startswith("admin:"):
        await on_admin_callback(update, context)
    else:
        await update.callback_query.answer()


# ============================================================================
#  22-QISM:  XATOLIKLARNI BOSHQARISH (Global Error Handler)
# ============================================================================

async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error("Xatolik yuz berdi: %s", context.error)
    tb_str = "".join(traceback.format_exception(None, context.error, context.error.__traceback__))
    logger.error(tb_str)

    if isinstance(update, Update) and update.effective_chat:
        try:
            lang = get_user_lang(context, update.effective_user.id) if update.effective_user else DEFAULT_LANGUAGE
            await context.bot.send_message(chat_id=update.effective_chat.id, text=tr("generic_error", lang))
        except TelegramError:
            pass


# ============================================================================
#  23-QISM:  KUNLIK AVTOMATIK YUBORISH (JobQueue)
# ============================================================================

async def daily_reminder_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Har kuni belgilangan vaqtda barcha faol foydalanuvchilarga eslatma yuboradi
    (so'zlarni olish uchun taklif). Bu haqiqiy so'zlarni avtomatik yubormaydi —
    foydalanuvchi tugmani bosib o'zi oladi, bu esa interaktivlikni oshiradi."""
    users = db.all_active_users()
    logger.info("Kunlik eslatma yuborilmoqda: %d foydalanuvchiga", len(users))
    for u in users:
        if db.has_received_words_today(u["telegram_id"]):
            continue
        lang = u["language"] or DEFAULT_LANGUAGE
        try:
            await context.bot.send_message(
                chat_id=u["telegram_id"],
                text=tr("words_intro", lang, n=Config.DAILY_WORDS_COUNT),
                parse_mode=ParseMode.HTML,
                reply_markup=kb_get_words(lang),
            )
        except Forbidden:
            continue
        except TelegramError as e:
            logger.warning("Eslatma yuborishda xatolik (%s): %s", u["telegram_id"], e)
        await asyncio.sleep(0.05)


# ============================================================================
#  24-QISM:  BOT BUYRUQLARI RO'YXATI (Telegram menyusi uchun)
# ============================================================================

async def _setup_bot_commands(application: Application) -> None:
    commands = [
        BotCommand("start", "🚀 Botni ishga tushirish"),
        BotCommand("menu", "🏠 Bosh menyu"),
        BotCommand("lang", "🌐 Tilni o'zgartirish"),
        BotCommand("profile", "👤 Profil"),
        BotCommand("help", "❓ Yordam"),
        BotCommand("admin", "🛠 Admin panel"),
    ]
    await application.bot.set_my_commands(commands)


async def _on_startup(application: Application) -> None:
    await _setup_bot_commands(application)
    logger.info("=" * 70)
    logger.info("  EDU-LINGUA AI BOT ISHGA TUSHDI")
    logger.info("  Admin IDs: %s", Config.ADMIN_IDS or "belgilanmagan")
    logger.info("  So'zlar bazasida: %d ta so'z, %d ta kategoriya", len(WORD_BANK), len(CATEGORY_KEYS))
    logger.info("  Qo'llab-quvvatlanadigan tillar: %s", ", ".join(LANGUAGES.keys()))
    logger.info("=" * 70)


# ============================================================================
#  25-QISM:  ASOSIY FUNKSIYA (main)
# ============================================================================

def main() -> None:
    Config.validate()

    global db, ai_tutor
    db = Database(Config.DB_PATH)
    ai_tutor = AITutor(Config.GEMINI_API_KEY)

    application = (
        ApplicationBuilder()
        .token(Config.BOT_TOKEN)
        .post_init(_on_startup)
        .build()
    )

    # --- Buyruqlar ---
    application.add_handler(CommandHandler("start", cmd_start))
    application.add_handler(CommandHandler("menu", cmd_menu))
    application.add_handler(CommandHandler("lang", cmd_lang))
    application.add_handler(CommandHandler("profile", cmd_profile))
    application.add_handler(CommandHandler("help", cmd_help))
    application.add_handler(CommandHandler("admin", cmd_admin))

    # --- Inline callback'lar (bitta markaziy router orqali) ---
    application.add_handler(CallbackQueryHandler(on_callback_query))

    # --- Media xabarlar ---
    application.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, on_voice_message))
    application.add_handler(MessageHandler(filters.PHOTO, on_photo_message))
    application.add_handler(MessageHandler(filters.Document.IMAGE, on_document_message))

    # --- Matnli xabarlar (eng oxirida, chunki eng keng filtr) ---
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text_message))

    # --- Xatoliklarni boshqarish ---
    application.add_error_handler(on_error)

    # --- Kunlik avtomatik eslatma (JobQueue) ---
    if application.job_queue is not None:
        application.job_queue.run_daily(
            daily_reminder_job,
            time=datetime.now().replace(
                hour=Config.DAILY_SEND_HOUR, minute=Config.DAILY_SEND_MINUTE, second=0, microsecond=0
            ).timetz(),
            name="daily_word_reminder",
        )

    logger.info("Bot polling rejimida ishga tushirilmoqda...")
    application.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()