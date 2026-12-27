from concurrent.futures import ThreadPoolExecutor, wait
import os
import unicodedata
from itertools import islice
import io
import time
import json
import shutil
import random
import asyncio
import requests
import threading
import re
import subprocess
import traceback
import hashlib
import logging
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, quote_plus, urlparse, unquote, parse_qs
import functools
import imageio_ffmpeg
from PIL import Image, ImageDraw, ImageFont
from collections import defaultdict

print = functools.partial(print, flush=True)

_RAW_FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
_FFMPEG_DIR = os.path.dirname(_RAW_FFMPEG)
_STD_FFMPEG_NAME = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
FFMPEG_PATH = os.path.join(_FFMPEG_DIR, _STD_FFMPEG_NAME)

if not os.path.exists(FFMPEG_PATH):
    try:
        shutil.copyfile(_RAW_FFMPEG, FFMPEG_PATH)
        if os.name != "nt":
            os.chmod(FFMPEG_PATH, 0o755)
    except Exception:
        FFMPEG_PATH = _RAW_FFMPEG

os.environ["PATH"] = _FFMPEG_DIR + os.pathsep + os.environ.get("PATH", "")

from telebot import TeleBot, types, apihelper
from yt_dlp import YoutubeDL
from shazamio import Shazam

logging.getLogger("asyncio").setLevel(logging.CRITICAL)

apihelper.READ_TIMEOUT = 120
apihelper.CONNECT_TIMEOUT = 30
apihelper.ENABLE_MIDDLEWARE = True

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
if not BOT_TOKEN:
    raise SystemExit("BOT_TOKEN не задан: добавь его в переменные окружения панели")


class PollingBot(TeleBot):
    def __init__(self, *args, **kwargs):
        self.shutdown_event = threading.Event()
        super().__init__(*args, **kwargs)

    def stop_polling(self):
        self.shutdown_event.set()
        super().stop_polling()

    def telegram_request(self, operation, *args, **kwargs):
        delay = 1
        failures = 0
        while not self.shutdown_event.is_set():
            retry_after = 0
            try:
                result = operation(*args, **kwargs)
            except requests.exceptions.SSLError:
                raise
            except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError) as exc:
                reason = type(exc).__name__
                apihelper._get_req_session().close()
                apihelper._get_req_session(reset=True)
            except (apihelper.ApiTelegramException, apihelper.ApiHTTPException) as exc:
                code = getattr(exc, "error_code", None) or exc.result.status_code
                if code == 429:
                    retry_after = getattr(exc, "result_json", {}).get("parameters", {}).get("retry_after", 0)
                elif not 500 <= code < 600:
                    raise
                reason = str(code)
            else:
                if failures:
                    logging.warning("Telegram %s recovered after %d retries", operation.__name__, failures)
                return result
            failures += 1
            pause = max(delay, retry_after)
            logging.warning("Telegram %s %s, retry in %ss", operation.__name__, reason, pause)
            if self.shutdown_event.wait(pause):
                break
            delay = min(delay * 2, 30)
        return []

    def get_updates(self, *args, **kwargs):
        return self.telegram_request(super().get_updates, *args, **kwargs)


bot = PollingBot(BOT_TOKEN, num_threads=16)

chat_history_cache = defaultdict(list)


@bot.middleware_handler(update_types=['message'])
def cache_messages(bot_instance, message):
    try:
        remember_group(message)
    except sqlite3.Error:
        logging.exception("Не удалось сохранить группу")
    chat_history_cache[message.chat.id].append(message)
    if len(chat_history_cache[message.chat.id]) > 100:
        chat_history_cache[message.chat.id].pop(0)


DATA_DIR = os.environ.get("DATA_DIR", "/app/data" if os.path.exists("/app") else "data")
os.makedirs(DATA_DIR, exist_ok=True)

DOWNLOAD_DIR = os.path.join(DATA_DIR, "downloads")
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

FONTS_DIR = os.path.join(DATA_DIR, "fonts")
os.makedirs(FONTS_DIR, exist_ok=True)

COOKIES_FILE = os.path.join(DATA_DIR, "cookies.txt")
if not os.path.exists(COOKIES_FILE):
    COOKIES_FILE = "cookies.txt"


def _is_valid_netscape_cookies(path):
    if not os.path.exists(path) or os.path.getsize(path) < 50:
        return False
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read(1000)
            if "Netscape" in content or "\t" in content:
                return True
    except Exception:
        pass
    return False


def _restore_youtube_cookies():
    import base64
    import tempfile

    encoded = os.environ.pop("YOUTUBE_COOKIES_B64", None)
    if not encoded:
        return None

    path = os.path.join(DATA_DIR, "cookies.txt")
    temporary_path = None
    try:
        cookie_data = base64.b64decode(encoded, validate=True)
        with tempfile.NamedTemporaryFile(dir=DATA_DIR, delete=False) as temporary_file:
            temporary_path = temporary_file.name
            temporary_file.write(cookie_data)
        if not _is_valid_netscape_cookies(temporary_path):
            print("[YouTube] Invalid cookie file format", flush=True)
            return None
        os.replace(temporary_path, path)
        print("[YouTube] Cookie file restored from environment", flush=True)
        return path
    except (ValueError, OSError):
        print("[YouTube] Could not restore cookie file from environment", flush=True)
        return None
    finally:
        if temporary_path and os.path.exists(temporary_path):
            os.remove(temporary_path)


COOKIES_FILE = _restore_youtube_cookies() or COOKIES_FILE


video_cache = {}
text_search_cache = {}
search_session_cache = {}
shazam_video_cache = {}
tg_file_shazam_cache = {}
group_media_prompt_cache = {}
desc_copy_cache = {}
desc_cooldown_cache = {}

STORAGE_FILE = os.path.join(DATA_DIR, "storage_chat_id.txt")
USERS_FILE = os.path.join(DATA_DIR, "users_db.json")

ADMIN_USER_ID = 6668784806

NEWS_CHANNEL_URL = "https://t.me/vk_only_News"
NEWS_CHANNEL_USERNAME = "@vk_only_News"
NEWS_CHANNEL_ID = -1004218500440

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
}

http_session = requests.Session()
http_session.headers.update(HEADERS)

AUDD_API_TOKEN = os.environ.get("AUDD_API_TOKEN", "").strip()

E_DL      = '<tg-emoji emoji-id="6039802767931871481">\U00002b07\U0000fe0f</tg-emoji>'
E_SEND    = '<tg-emoji emoji-id="5377811534384768829">\U0001f4e4</tg-emoji>'
E_WAVE    = '<tg-emoji emoji-id="5260607902716036593">\U0001f44b</tg-emoji>'
E_LOCK    = '<tg-emoji emoji-id="5465522218337332957">\U0001f512</tg-emoji>'
E_CHECK   = '<tg-emoji emoji-id="5895514131896733546">\U00002705</tg-emoji>'
E_OWNER   = '<tg-emoji emoji-id="5244484741515732344">\U0001f451</tg-emoji>'
E_SEARCH  = '<tg-emoji emoji-id="5377641135852265679">\U0001f50e</tg-emoji>'
E_MUSIC   = '<tg-emoji emoji-id="5938473438468378529">\U0001f3b5</tg-emoji>'
E_CROSS   = '<tg-emoji emoji-id="5893163582194978381">\U0000274c</tg-emoji>'
E_FOUND_1 = '<tg-emoji emoji-id="5235588696014615368">\U00002728</tg-emoji>'
E_FOUND_2 = '<tg-emoji emoji-id="5341424597222825364">\U0001f3a7</tg-emoji>'
E_CHAT_Q  = '<tg-emoji emoji-id="6034831751308644168">\U0001f4ac</tg-emoji>'
E_DESC    = '<tg-emoji emoji-id="5406631276042002796">\U0001f4cb</tg-emoji>'

TRACK_CAPTION_HTML = f'{E_FOUND_1} вот ваш найденный трек! Приятного прослушивания {E_FOUND_2}'

import sqlite3
from contextlib import closing

BOT_ID = int(BOT_TOKEN.split(":", 1)[0])
GROUP_DB = os.path.join(DATA_DIR, f"groups_{BOT_ID}.sqlite3")
ASSETS = os.path.dirname(os.path.abspath(__file__))
with closing(sqlite3.connect(GROUP_DB)) as db, db:
    db.execute("""CREATE TABLE IF NOT EXISTS groups(
        id INTEGER PRIMARY KEY, role TEXT, checked INTEGER, event_time INTEGER)""")


def remember_group(message):
    chat = message.chat
    if chat.type not in ("group", "supergroup"):
        return
    old = getattr(message, "migrate_from_chat_id", None)
    new = getattr(message, "migrate_to_chat_id", None)
    with closing(sqlite3.connect(GROUP_DB)) as db, db:
        if old or new:
            db.execute("DELETE FROM groups WHERE id=?", (old or chat.id,))
        db.execute("INSERT OR IGNORE INTO groups VALUES(?, 'pending', 0, 0)", (new or chat.id,))


def group_role(member):
    if member.status == "restricted" and not getattr(member, "is_member", False):
        return "left"
    return member.status


@bot.my_chat_member_handler(func=lambda event: event.chat.type in ("group", "supergroup"))
def track_group(event):
    with closing(sqlite3.connect(GROUP_DB)) as db, db:
        db.execute("""INSERT INTO groups VALUES(?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET role=excluded.role, checked=excluded.checked,
            event_time=excluded.event_time WHERE excluded.event_time>=groups.event_time""",
            (event.chat.id, group_role(event.new_chat_member), int(time.time()), event.date))


def check_one_group():
    now = int(time.time())
    with closing(sqlite3.connect(GROUP_DB)) as db:
        row = db.execute("""SELECT id,checked,event_time FROM groups
            WHERE role NOT IN ('left','kicked') AND checked<=?
            ORDER BY checked LIMIT 1""", (now-86400,)).fetchone()
        if not row:
            return False
        try:
            role = group_role(bot.get_chat_member(row[0], BOT_ID))
        except Exception as exc:
            if getattr(exc, "error_code", None) == 429:
                time.sleep(getattr(exc, "result_json", {}).get("parameters", {}).get("retry_after", 30))
                return True
            role = "pending"
            now -= 86400-600
        with db:
            db.execute("UPDATE groups SET role=?,checked=? WHERE id=? AND checked=? AND event_time=?",
                       (role, now, *row))
        return True


def monitor_groups():
    while True:
        try:
            time.sleep(0.5 if check_one_group() else 4)
        except Exception:
            logging.exception("Ошибка проверки групп")
            time.sleep(15)


def group_counts():
    with closing(sqlite3.connect(GROUP_DB)) as db:
        return db.execute("""SELECT count(*) FILTER(WHERE role IN ('administrator','creator')),
            count(*) FILTER(WHERE role IN ('administrator','creator','member','restricted')),
            count(*) FILTER(WHERE role='pending') FROM groups""").fetchone()


WELCOME_TEXT_HTML = (
    f'{E_WAVE} <b>Привет!</b>\n\n'
    f'• {E_DL} Скинь ссылку (TikTok, YouTube, Instagram, Pinterest, Tenor, Giphy, Imgur и др.), и я скачаю видео, фото, GIF или музыку!\n'
    f'• {E_CHAT_Q} Напиши <code>/q</code> в ответ на сообщение в чате, чтобы создать стикер-цитату.'
)


GUIDE_TEXT = (
    "<b>Как пользоваться ботом</b>\n\n"
    "Пришли ссылку на публикацию, чтобы скачать видео или фото.\n\n"
    "Для поиска напиши название трека. В группе добавь «найди» перед названием.\n\n"
    "Чтобы узнать песню, отправь в личку видео, аудио или голосовое сообщение.\n\n"
    "Ответь командой <code>/q</code> для стикера или <code>/q 3</code> для трёх сообщений."
)


GROUP_HELP = (
    "<b>Как пользоваться в группе</b>\n\n"
    "Скачать видео или фото — пришли ссылку или напиши <code>/download ссылка</code>.\n"
    "Найти трек — <code>найди название</code> или <code>/find название</code>.\n"
    "Узнать песню — ответь на видео, аудио или голосовое командой <code>/shazam</code>.\n"
    "Сделать стикер — ответь на сообщение командой <code>/q</code>."
)


def addressed_to_us(text):
    first = (text or "").strip().split(maxsplit=1)
    if not first or not first[0].startswith("/"):
        return True
    _, sep, name = first[0].partition("@")
    return not sep or name.casefold() == bot.user.username.casefold()


def send_screen(chat_id, guide=False):
    if not guide:
        return bot.send_message(chat_id, WELCOME_TEXT_HTML, parse_mode="HTML")
    if chat_id < 0:
        return bot.send_message(chat_id, GROUP_HELP, parse_mode="HTML")
    try:
        with open(os.path.join(ASSETS, "guide.png"), "rb") as photo:
            return bot.send_photo(chat_id, photo)
    except Exception:
        return bot.send_message(chat_id, GUIDE_TEXT, parse_mode="HTML")


@bot.callback_query_handler(func=lambda call: call.data in ("home", "guide"))
def switch_screen(call):
    bot.answer_callback_query(call.id)
    if not call.message:
        return
    chat_id = call.message.chat.id
    if call.message.chat.type == "private" and not check_user_subscription(call.from_user.id):
        return send_subscription_required(chat_id)
    send_screen(chat_id, call.data == "guide")


def _get_base_ytdlp_opts():
    opts = {
        'quiet': True,
        'no_warnings': True,
        'socket_timeout': 15,
    }
    if _is_valid_netscape_cookies(COOKIES_FILE):
        opts['cookiefile'] = COOKIES_FILE
    return opts




def load_users():
    for path in (USERS_FILE, "users_db.json"):
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, list):
                        return set(int(u) for u in data if int(u) > 0)
            except Exception:
                pass
    return set()


users_lock = threading.Lock()


def save_user(user_id):
    if not user_id or int(user_id) <= 0 or int(user_id) == BOT_ID:
        return
    with users_lock:
        users = load_users()
        if int(user_id) not in users:
            users.add(int(user_id))
            try:
                with open(USERS_FILE + ".tmp", "w", encoding="utf-8") as f:
                    json.dump(sorted(users), f)
                os.replace(USERS_FILE + ".tmp", USERS_FILE)
            except OSError:
                logging.exception("Не удалось сохранить пользователя")


def safe_reply(message, text, **kwargs):
    if "parse_mode" not in kwargs and "<tg-emoji" in str(text):
        kwargs["parse_mode"] = "HTML"
    try:
        return bot.reply_to(message, text, **kwargs)
    except Exception:
        return None


def safe_edit(text, chat_id, message_id, **kwargs):
    if not message_id:
        return
    if "parse_mode" not in kwargs and ("<tg-emoji" in str(text) or "<b>" in str(text) or "<i>" in str(text)):
        kwargs["parse_mode"] = "HTML"
    try:
        bot.edit_message_text(text, chat_id, message_id, **kwargs)
    except Exception:
        pass


PROMPT_TTL = 15


def schedule_delete(chat_id, message_id, delay=PROMPT_TTL):
    def _del():
        try:
            bot.delete_message(chat_id, message_id)
        except Exception:
            pass
    t = threading.Timer(delay, _del)
    t.daemon = True
    t.start()
    return t


def get_storage_chat_id():
    if os.path.exists(STORAGE_FILE):
        try:
            with open(STORAGE_FILE, "r") as f:
                return int(f.read().strip())
        except Exception:
            pass
    return None


def save_storage_chat_id(chat_id):
    try:
        with open(STORAGE_FILE, "w") as f:
            f.write(str(chat_id))
    except Exception:
        pass


def check_user_subscription(user_id):
    if not user_id:
        return False
    if int(user_id) == ADMIN_USER_ID:
        return True

    for channel_target in (NEWS_CHANNEL_USERNAME, NEWS_CHANNEL_ID):
        try:
            member = bot.get_chat_member(channel_target, user_id)
            if member.status in ('member', 'administrator', 'creator'):
                return True
            if member.status == 'restricted' and getattr(member, 'is_member', False):
                return True
            if member.status in ('left', 'kicked'):
                return False
        except Exception as e:
            print(f"[Sub Check Warning] {channel_target}: {e}")
            continue

    return False


def send_subscription_required(chat_id, reply_to_message_id=None):
    markup = types.InlineKeyboardMarkup(row_width=1)
    btn_sub = types.InlineKeyboardButton(
        text="✅ Подписаться",
        url=NEWS_CHANNEL_URL
    )
    btn_check = types.InlineKeyboardButton(
        text="🔄 Проверить подписку",
        callback_data="sub_check"
    )
    markup.add(btn_sub, btn_check)

    text = (
        f'{E_LOCK} <b>Чтобы использовать бота, подпишитесь на <a href="{NEWS_CHANNEL_URL}">НОВОСТИ</a> моих ботов</b>'
    )
    try:
        bot.send_message(
            chat_id,
            text,
            parse_mode="HTML",
            reply_markup=markup,
            reply_to_message_id=reply_to_message_id,
            allow_sending_without_reply=True,
            disable_web_page_preview=True
        )
    except Exception:
        pass


@bot.callback_query_handler(func=lambda call: call.data == "sub_check")
def handle_sub_check_callback(call):
    user_id = call.from_user.id
    chat_id = call.message.chat.id
    save_user(user_id)

    if check_user_subscription(user_id):
        bot.answer_callback_query(call.id)
        try:
            bot.delete_message(chat_id, call.message.message_id)
        except Exception:
            pass

        if call.message.chat.type == "private":
            send_screen(chat_id)

    else:
        bot.answer_callback_query(call.id, "❌ Вы еще не подписались на канал!", show_alert=True)


admin_broadcast_states = {}


def _admin_panel_markup():
    markup = types.InlineKeyboardMarkup(row_width=1)
    markup.add(
        types.InlineKeyboardButton("🔄 Обновить", callback_data="admin_refresh"),
        types.InlineKeyboardButton("📢 Сделать рассылку", callback_data="admin_start_broadcast"),
        types.InlineKeyboardButton("❌ Закрыть", callback_data="admin_close")
    )
    return markup


def _admin_panel_text():
    admins, active, pending = group_counts()
    return (
        f"{E_OWNER} <b>Панель администратора:</b>\n\n"
        f"👥 Пользователей в боте: <b>{len(load_users())}</b>\n"
        f"Групп с ботом: <b>{active}</b>\n"
        f"Из них с правами администратора: <b>{admins}</b>\n"
        f"Ожидают проверки: <b>{pending}</b>\n\n"
        f"🕒 Обновлено: {time.strftime('%H:%M:%S')}"
    )


@bot.message_handler(commands=['admin'])
def admin_panel_command(message):
    save_user(message.from_user.id)
    if message.chat.type != "private" or message.from_user.id != ADMIN_USER_ID:
        return
    bot.send_message(
        message.chat.id,
        _admin_panel_text(),
        parse_mode="HTML",
        reply_markup=_admin_panel_markup()
    )


@bot.callback_query_handler(func=lambda call: call.data.startswith("admin_"))
def handle_admin_callbacks(call):
    if call.from_user.id != ADMIN_USER_ID or not call.message or call.message.chat.type != "private":
        bot.answer_callback_query(call.id, "❌ Доступ запрещен", show_alert=True)
        return

    action = call.data

    if action == "admin_refresh":
        bot.answer_callback_query(call.id, "Обновлено")
        try:
            bot.edit_message_text(
                _admin_panel_text(),
                call.message.chat.id,
                call.message.message_id,
                parse_mode="HTML",
                reply_markup=_admin_panel_markup()
            )
        except Exception:
            pass

    elif action == "admin_start_broadcast":
        admin_broadcast_states[call.from_user.id] = True
        bot.answer_callback_query(call.id)
        bot.send_message(
            call.message.chat.id,
            f"📢 <b>Режим рассылки:</b>\n\nОтправьте сообщение (текст, фото, видео, кружочек или аудио), которое хотите разослать всем пользователям.\nВ начале автоматически добавится: <b>от владельца</b> {E_OWNER}\n\nДля отмены напишите <code>/cancel</code>",
            parse_mode="HTML"
        )
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass

    elif action == "admin_close":
        admin_broadcast_states.pop(call.from_user.id, None)
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass


@bot.message_handler(
    func=lambda m: m.chat.type == "private" and m.from_user is not None and m.from_user.id == ADMIN_USER_ID and admin_broadcast_states.get(m.from_user.id) is True,
    content_types=['text', 'photo', 'video', 'document', 'audio', 'animation', 'voice', 'video_note']
)
def process_broadcast_message(message):
    if message.text and message.text.strip().lower() in ('/cancel', 'отмена'):
        admin_broadcast_states.pop(message.from_user.id, None)
        bot.reply_to(message, f"{E_CROSS} Рассылка отменена.", parse_mode="HTML")
        return

    admin_broadcast_states.pop(message.from_user.id, None)

    users = list(load_users())
    status_msg = bot.reply_to(message, f"🚀 Начинаю рассылку ({len(users)} чел.)...")

    prefix_html = f"<b>от владельца</b> {E_OWNER}\n\n"

    def run_broadcast():
        success = 0
        unreachable = 0
        active_users = set(users)

        for uid in users:
            try:
                if message.content_type == 'text':
                    orig_html = getattr(message, 'html_text', None) or message.text or ""
                    bot.send_message(uid, prefix_html + orig_html, parse_mode="HTML")
                elif message.photo:
                    orig_cap = getattr(message, 'html_caption', None) or message.caption or ""
                    bot.send_photo(uid, message.photo[-1].file_id, caption=prefix_html + orig_cap, parse_mode="HTML")
                elif message.video:
                    orig_cap = getattr(message, 'html_caption', None) or message.caption or ""
                    bot.send_video(uid, message.video.file_id, caption=prefix_html + orig_cap, parse_mode="HTML")
                elif message.animation:
                    orig_cap = getattr(message, 'html_caption', None) or message.caption or ""
                    bot.send_animation(uid, message.animation.file_id, caption=prefix_html + orig_cap, parse_mode="HTML")
                elif message.document:
                    orig_cap = getattr(message, 'html_caption', None) or message.caption or ""
                    bot.send_document(uid, message.document.file_id, caption=prefix_html + orig_cap, parse_mode="HTML")
                elif message.audio:
                    orig_cap = getattr(message, 'html_caption', None) or message.caption or ""
                    bot.send_audio(uid, message.audio.file_id, caption=prefix_html + orig_cap, parse_mode="HTML")
                elif message.voice:
                    orig_cap = getattr(message, 'html_caption', None) or message.caption or ""
                    bot.send_voice(uid, message.voice.file_id, caption=prefix_html + orig_cap, parse_mode="HTML")
                else:
                    bot.send_message(uid, f"<b>от владельца</b> {E_OWNER}", parse_mode="HTML")
                    bot.copy_message(chat_id=uid, from_chat_id=message.chat.id, message_id=message.message_id)
                success += 1
            except Exception as e:
                err_str = str(e).lower()
                unreachable += 1
                if "chat not found" in err_str or "user is deactivated" in err_str or "bot was blocked" in err_str:
                    active_users.discard(uid)
            time.sleep(0.05)

        try:
            with open(USERS_FILE, "w", encoding="utf-8") as f:
                json.dump(list(active_users), f)
        except Exception:
            pass

        try:
            bot.edit_message_text(
                f"{E_CHECK} <b>Рассылка завершена!</b>\n\n"
                f"• Успешно доставлено в ЛС: <b>{success}</b>\n"
                f"• Не открыли ЛС с ботом / Заблокировали: <b>{unreachable}</b>",
                chat_id=message.chat.id,
                message_id=status_msg.message_id,
                parse_mode="HTML"
            )
        except Exception:
            pass

    threading.Thread(target=run_broadcast, daemon=True).start()


NAME_COLORS = [
    (210, 45, 45),
    (0, 115, 230),
    (40, 160, 60),
    (220, 130, 0),
    (140, 60, 210),
    (210, 40, 140),
]




def _get_user_avatar_image(user_id, first_name, color_rgb, size=78):
    avatar_img = None
    try:
        photos = bot.get_user_profile_photos(user_id, limit=1)
        if photos and photos.total_count > 0 and photos.photos:
            file_id = photos.photos[0][-1].file_id
            file_info = bot.get_file(file_id)
            raw_bytes = bot.download_file(file_info.file_path)
            avatar_img = Image.open(io.BytesIO(raw_bytes)).convert("RGBA")
            avatar_img = avatar_img.resize((size, size), Image.Resampling.LANCZOS)
    except Exception:
        avatar_img = None

    if avatar_img is None:
        avatar_img = Image.new("RGBA", (size, size), (*color_rgb, 255))
        draw = ImageDraw.Draw(avatar_img)
        letter = next((ch for ch in unicodedata.normalize("NFKC", first_name or "") if ch.isalnum()), "?").upper()
        font_init = _load_font(int(size * 0.46), bold=True, text_sample=letter)
        bbox = draw.textbbox((0, 0), letter, font=font_init)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        draw.text(
            ((size - tw) / 2 - bbox[0], (size - th) / 2 - bbox[1]),
            letter,
            font=font_init,
            fill=(255, 255, 255, 255)
        )

    mask = Image.new("L", (size, size), 0)
    mask_draw = ImageDraw.Draw(mask)
    mask_draw.ellipse((0, 0, size - 1, size - 1), fill=255)

    circle_avatar = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    circle_avatar.paste(avatar_img, (0, 0), mask)
    return circle_avatar




def get_user_chat_prefix(chat_id, user_id, target_msg=None):
    if target_msg and getattr(target_msg, 'author_signature', None):
        return target_msg.author_signature.strip()
    try:
        member = bot.get_chat_member(chat_id, user_id)
        if getattr(member, 'custom_title', None):
            return member.custom_title.strip()
        if member.status == 'creator':
            return "Владелец"
        if member.status == 'administrator':
            return "Админ"
    except Exception:
        pass
    return ""


QUOTE_BUBBLE_FILL = (28, 30, 36, 235)
QUOTE_BUBBLE_OUTLINE = (255, 255, 255, 30)
QUOTE_TEXT_COLOR = (235, 237, 242, 255)
QUOTE_PREFIX_COLOR = (130, 180, 255, 255)
NAME_COLORS_DARK = [
    (255, 95, 95),
    (90, 165, 255),
    (90, 210, 120),
    (255, 170, 60),
    (190, 130, 255),
    (255, 110, 190),
]


import html
import unicodedata
import regex
from fontTools.ttLib import TTFont


@functools.lru_cache(maxsize=12)
def glyphs(path):
    with TTFont(path, fontNumber=0) as font:
        return frozenset(font.getBestCmap())


def font_path(name):
    return os.path.join(ASSETS, "fonts", name)


def _load_font(size, bold=False, text_sample=""):
    font = ImageFont.truetype(font_path("NotoSans.ttf"), size)
    if bold:
        font.set_variation_by_axes([700, 100])
    return font


def styled_runs(text, size, bold=False):
    base = _load_font(size, bold)
    fonts = [base, ImageFont.truetype(font_path("NotoEmoji.ttf"), size),
             ImageFont.truetype(font_path("Math.ttf"), size)]
    for extra in ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
                  "C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/seguisym.ttf"):
        if os.path.isfile(extra):
            fonts.append(ImageFont.truetype(extra, size))
    runs = []
    for cluster in regex.findall(r"\X", text):
        cp = ord(cluster[0])
        font = next((f for f in fonts if cp in glyphs(f.path)), None)
        if font is None:
            cluster = unicodedata.normalize("NFKC", cluster)
            font = base
            if ord(cluster[0]) not in glyphs(base.path) and not cluster.isspace():
                cluster = "?"
        if runs and runs[-1][0] is font:
            runs[-1][1] += cluster
        else:
            runs.append([font, cluster])
    return runs


def quote_lines(text, size, width, bold=False, limit=40):
    lines, line, used = [], [], 0
    for font, part in styled_runs(text, size, bold):
        for token in regex.findall(r"\n|[^\S\n]+|\S+", part):
            pieces = regex.findall(r"\X", token) if limit == 1 or font.getlength(token) > width else [token]
            for piece in pieces:
                advance = font.getlength(piece)
                if piece == "\n" or used + advance > width:
                    lines.append(line)
                    if len(lines) == limit:
                        while lines[-1] and sum(item[2] for item in lines[-1]) + size > width:
                            lines[-1].pop()
                        lines[-1].append((_load_font(size), "…", size))
                        return lines
                    line, used = [], 0
                if not line and piece.isspace():
                    continue
                line.append((font, piece, advance))
                used += advance
    return lines + [line]


def paint_line(draw, line, x, y, color):
    for font, part, width in line:
        draw.text((x, y), part, font=font, anchor="ls", fill=color)
        x += width


def create_quote_sticker_webp(user_id, display_name, quote_text, user_prefix=""):
    color = NAME_COLORS_DARK[abs(int(user_id or 0)) % len(NAME_COLORS_DARK)]
    prefix = quote_lines(user_prefix[:32], 29, 230, limit=1)[0]
    pw = sum(t[2] for t in prefix)
    name = quote_lines(display_name[:128], 48, 750-pw, True, 1)[0]
    body = quote_lines(quote_text.replace("\r", ""), 46, 770)
    width = int(max(300, sum(t[2] for t in name)+pw+20,
                    max(sum(t[2] for t in line) for line in body))) + 68
    height = 106 + 62 * len(body)
    canvas = Image.new("RGBA", (width+175, height+12))
    draw = ImageDraw.Draw(canvas)
    avatar = _get_user_avatar_image(user_id, display_name, color, size=138)
    canvas.alpha_composite(avatar, (3, height-134))
    draw.rounded_rectangle((166, 5, 166+width, height+5), 43, fill=(31,33,39,255))
    paint_line(draw, name, 199, 64, color)
    paint_line(draw, prefix, 132+width-pw, 60, QUOTE_PREFIX_COLOR)
    for i, line in enumerate(body):
        paint_line(draw, line, 199, 127+i*62, QUOTE_TEXT_COLOR)
    scale = 512 / max(canvas.size)
    canvas = canvas.resize(tuple(round(d*scale) for d in canvas.size), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    buf.name = "quote.webp"
    canvas.save(buf, "WEBP", quality=96, method=5)
    buf.seek(0)
    return buf


@bot.message_handler(commands=['q', 'quote'])
def handle_quote_command(message):
    if not addressed_to_us(message.text):
        return
    is_private = message.chat.type == 'private'
    if is_private:
        save_user(message.from_user.id)
        if not check_user_subscription(message.from_user.id):
            send_subscription_required(message.chat.id, reply_to_message_id=message.message_id)
            return

    cmd_text = message.text or ""
    m = re.match(r'^/(?:q|quote)(?:@\S+)?\s*(\d+)?', cmd_text, flags=re.IGNORECASE)
    count = int(m.group(1)) if m and m.group(1) else None

    if count and count > 10:
        count = 10

    target = message.reply_to_message
    custom_text = re.sub(r'^/(?:q|quote)(?:@\S+)?\s*(\d+)?\s*', '', cmd_text, flags=re.IGNORECASE).strip()

    if count:
        history = sorted(chat_history_cache.get(message.chat.id, []), key=lambda m: m.message_id)
        history = [msg for msg in history if msg.message_id != message.message_id]
        if target:
            history = [msg for msg in history if msg.message_id >= target.message_id]
            if not any(msg.message_id == target.message_id for msg in history):
                history.insert(0, target)
            valid_msgs = history[:count]
        else:
            valid_msgs = history[-count:]

        if not valid_msgs:
            safe_reply(message, f"{E_CROSS} Нет сообщений для цитирования", parse_mode="HTML")
            return

        quote_parts = []
        for msg in valid_msgs:
            txt = msg.text or msg.caption or ""
            if not txt:
                if msg.sticker:
                    txt = f"[Стикер {msg.sticker.emoji or ''}]"
                elif msg.photo:
                    txt = "[Фотография]"
                elif msg.video:
                    txt = "[Видео]"
                elif msg.voice:
                    txt = "[Голосовое]"
                elif msg.video_note:
                    txt = "[Кружок]"
                elif msg.audio:
                    txt = f"[Аудио: {msg.audio.title or 'Трек'}]"
                else:
                    txt = "[Медиа]"
            quote_parts.append(txt)

        quote_text = "\n\n".join(quote_parts)
        user = valid_msgs[-1].from_user or message.from_user
    else:
        if target:
            user = target.from_user
            if getattr(target, 'forward_from', None):
                user = target.forward_from
            selection = getattr(message, "quote", None)
            selected = selection.get("text") if isinstance(selection, dict) else getattr(selection, "text", None)
            quote_text = custom_text or selected or target.text or target.caption or ""
            if not quote_text:
                if target.sticker:
                    quote_text = f"[Стикер {target.sticker.emoji or ''}]"
                elif target.photo:
                    quote_text = "[Фотография]"
                elif target.video:
                    quote_text = "[Видео]"
                elif target.voice:
                    quote_text = "[Голосовое сообщение]"
                elif target.video_note:
                    quote_text = "[Видеосообщение]"
                elif target.audio:
                    quote_text = f"[Аудио: {target.audio.title or 'Трек'}]"
                else:
                    quote_text = "[Медиафайл]"
        else:
            if not custom_text:
                return
            user = message.from_user
            quote_text = custom_text

    user = user or getattr(target, "sender_chat", None) or message.from_user
    first = (getattr(user, "first_name", None) or getattr(user, "title", None) or "").strip()
    last = (getattr(user, "last_name", None) or "").strip()
    display_name = f"{first} {last}".strip() or user.username or "Пользователь"

    try:
        bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    def worker():
        try:
            user_prefix = ""
            if message.chat.type != 'private':
                user_prefix = get_user_chat_prefix(message.chat.id, user.id, target_msg=target or message)
            webp_io = create_quote_sticker_webp(user.id, display_name, quote_text[:1000], user_prefix=user_prefix)
            reply_id = target.message_id if target else None
            bot.send_sticker(
                message.chat.id,
                webp_io,
                reply_to_message_id=reply_id,
                allow_sending_without_reply=True
            )
        except Exception:
            traceback.print_exc()

    threading.Thread(target=worker, daemon=True).start()


def get_video_duration(video_path):
    try:
        result = subprocess.run(
            [FFMPEG_PATH, "-i", video_path],
            capture_output=True, text=True, timeout=8
        )
        for line in result.stderr.split('\n'):
            if 'Duration' in line:
                m = re.search(r'Duration:\s*(\d+):(\d+):(\d+)(?:\.(\d+))?', line)
                if m:
                    h, mi, s = int(m.group(1)), int(m.group(2)), int(m.group(3))
                    ms = int(m.group(4)[:2]) / 100.0 if m.group(4) else 0.0
                    return h * 3600 + mi * 60 + s + ms
    except Exception:
        pass
    return 0.0


def extract_pcm_window(video_path, out_wav, ss=0.0, t=5.0, af_filter=None, loop_input=False):
    cmd = [FFMPEG_PATH, "-y"]
    if loop_input:
        cmd += ["-stream_loop", "2"]
    if ss > 0:
        cmd += ["-ss", f"{ss:.2f}"]
    cmd += ["-i", video_path, "-t", f"{t:.2f}"]
    if af_filter:
        cmd += ["-af", af_filter]
    cmd += [
        "-vn",
        "-acodec", "pcm_s16le",
        "-ar", "16000",
        "-ac", "1",
        out_wav
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        if r.returncode == 0 and os.path.exists(out_wav) and os.path.getsize(out_wav) > 16000:
            return True
    except Exception as e:
        print(f"[FFmpeg Error]: {e}")
    return False


def extract_mp3_for_audd(video_path, out_mp3, ss=0.0, t=12.0):
    cmd = [
        FFMPEG_PATH, "-y",
        "-ss", f"{ss:.2f}",
        "-i", video_path,
        "-t", f"{t:.2f}",
        "-vn",
        "-acodec", "libmp3lame",
        "-b:a", "128k",
        "-ar", "44100",
        "-ac", "1",
        out_mp3
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        if r.returncode == 0 and os.path.exists(out_mp3) and os.path.getsize(out_mp3) > 4000:
            return True
    except Exception:
        pass
    return False


_async_loop = asyncio.new_event_loop()
threading.Thread(target=_async_loop.run_forever, daemon=True).start()


class RecognitionUnavailable(Exception):
    pass


_shazam_lock = asyncio.Lock()
_shazam_next = 0.0


async def _recognize_wave_batch(samples):
    global _shazam_next
    async with _shazam_lock:
        if _shazam_next - time.monotonic() > 2:
            raise RecognitionUnavailable("Shazam ограничил запросы. Попробуй через минуту.")
        shazam = Shazam()
        try:
            for sample in samples:
                await asyncio.sleep(max(0, _shazam_next - time.monotonic()))
                try:
                    res = await asyncio.wait_for(shazam.recognize(sample), timeout=15)
                except Exception as exc:
                    reason = (type(exc).__name__ + str(exc)).lower()
                    if any(k in reason for k in ("ratelimited", "rate limited", "429")):
                        _shazam_next = time.monotonic() + 60
                        raise RecognitionUnavailable("Shazam ограничил запросы. Попробуй через минуту.") from None
                    logging.warning("Shazam: %s", type(exc).__name__)
                    raise RecognitionUnavailable("Shazam временно недоступен. Попробуй позже.") from None
                finally:
                    _shazam_next = max(_shazam_next, time.monotonic()+1.5)
                track = res.get("track") if isinstance(res, dict) else None
                if track and track.get("title"):
                    return dict(title=track["title"], artist=track.get("subtitle") or "",
                                artwork=(track.get("images") or {}).get("coverarthq", ""),
                                url=track.get("url", ""), source="shazam")
        finally:
            client = getattr(shazam, "http_client", None)
            close = getattr(client, "close", None) or getattr(getattr(client, "client", None), "close", None)
            if close:
                try:
                    result = close()
                    if asyncio.iscoroutine(result):
                        await result
                except Exception:
                    logging.warning("Shazam client cleanup failed")


def run_shazam_batch(samples):
    fut = asyncio.run_coroutine_threadsafe(_recognize_wave_batch(samples), _async_loop)
    try:
        return fut.result(timeout=40)
    except TimeoutError:
        fut.cancel()
        raise RecognitionUnavailable("Распознавание заняло слишком много времени. Попробуй позже.") from None


def audd_recognize(mp3_path):
    if not AUDD_API_TOKEN or not os.path.exists(mp3_path):
        return None
    try:
        with open(mp3_path, "rb") as f:
            r = requests.post(
                "https://api.audd.io/",
                data={"api_token": AUDD_API_TOKEN, "return": "apple_music,spotify"},
                files={"file": ("sample.mp3", f, "audio/mpeg")},
                timeout=30,
            )
        data = r.json()
        status = data.get("status")
        res = data.get("result")
        print(f"[AudD] status={status} found={bool(res)}")
        if res and res.get("title"):
            return {
                "title": res.get("title", ""),
                "artist": res.get("artist", ""),
                "artwork": "",
                "url": res.get("song_link", ""),
                "source": "audd",
            }
    except Exception as e:
        print(f"[AudD Error]: {repr(e)}")
    return None


def build_sliding_offsets(duration):
    if duration <= 0 or duration <= 6.5:
        return [0.0]
    offsets = []
    mid = max(0.0, duration / 2.0 - 2.5)
    offsets.append(round(mid, 2))

    step = 2.5 if duration <= 25 else 4.0
    cur = 0.5
    while cur + 4.5 <= duration and len(offsets) < 7:
        if abs(cur - mid) >= 1.8:
            offsets.append(round(cur, 2))
        cur += step

    if duration > 7.0:
        tail = round(max(0.0, duration - 5.5), 2)
        if all(abs(tail - x) >= 1.5 for x in offsets):
            offsets.append(tail)
    return offsets[:7]


def extract_and_recognize(video_path):
    import tempfile
    from pathlib import Path
    duration = get_video_duration(video_path)
    with tempfile.TemporaryDirectory(dir=DOWNLOAD_DIR, prefix="recognize_") as folder:
        samples = []
        for i, offset in enumerate(build_sliding_offsets(duration)[:2]):
            wav = os.path.join(folder, f"{i}.wav")
            if extract_pcm_window(video_path, wav, ss=offset, t=7, loop_input=0 < duration < 4.8):
                samples.append(Path(wav).read_bytes())
        if not samples:
            raise RecognitionUnavailable("Не удалось прочитать звук. Пришли фрагмент с аудиодорожкой.")
        failure = None
        try:
            match = run_shazam_batch(samples)
            if match:
                return match
        except RecognitionUnavailable as exc:
            failure = exc
        if AUDD_API_TOKEN:
            mp3 = os.path.join(folder, "sample.mp3")
            if extract_mp3_for_audd(video_path, mp3, ss=max(0, duration/2-6)):
                match = audd_recognize(mp3)
                if match:
                    return match
        if failure:
            raise failure
        return None


@bot.message_handler(commands=['start', 'help'])
def send_welcome(message):
    if not addressed_to_us(message.text):
        return
    if message.chat.type == "private":
        save_user(message.from_user.id)
        save_storage_chat_id(message.chat.id)
        if not check_user_subscription(message.from_user.id):
            return send_subscription_required(message.chat.id)
    elif message.chat.type not in ("group", "supergroup"):
        return
    if message.chat.type == "private" and message.text.split()[1:] == ["audio"]:
        return audio_help(message)
    command = message.text.split()[0].split("@")[0].lower()
    send_screen(message.chat.id, command == "/help" or message.text.split()[1:] == ["help"])


def clean_search_query(query):
    cleaned = re.sub(
        r'^/?(?:find|search|найти|найди|поиск|ищи|скачать|скачай|шазам|shazam|песня|трек|музыка|текст|слова)(?:@\S+)?\s*',
        '',
        query.strip(),
        flags=re.IGNORECASE
    ).strip()
    return cleaned


def clean_track_display_title(raw_title):
    cleaned = re.sub(
        r'(?i)\s*[\(\[](?:official\s*(?:music\s*)?(?:video|audio|lyric\s*video|visualizer)|lyrics?|текст\s*песни|клип|hd|4k|hq|audio|mv|prod\.?[^\)\]]*)[\)\]]',
        '',
        raw_title
    )
    return cleaned.strip() or raw_title.strip()


def split_artist_title(raw_title, fallback_uploader):
    cleaned_title = clean_track_display_title(raw_title)
    uploader = re.sub(r'(?i)\s*-\s*topic$', '', (fallback_uploader or '')).strip()

    for sep in [" — ", " - ", " – "]:
        if sep in cleaned_title:
            parts = cleaned_title.split(sep, 1)
            return parts[0].strip(), parts[1].strip()

    return (uploader or "Artist"), cleaned_title


STOP_WORDS = {
    "но", "что", "как", "это", "все", "всё", "так", "уже", "или", "без",
    "над", "под", "при", "про", "для", "она", "они", "оно", "мне", "меня",
    "тебя", "тебе", "мой", "моя", "мои", "твой", "твоя", "только", "когда",
    "если", "где", "там", "тут", "вот", "даже", "было", "была", "быть"
}


def get_significant_words(text):
    words = re.findall(r'[а-яёa-z0-9]+', text.lower().replace('ё', 'е'))
    return [w for w in words if len(w) >= 4 and w not in STOP_WORDS]


def is_lyrics_actually_matching(query_text, candidate_lyrics):
    if not candidate_lyrics:
        return False
    sig_q = get_significant_words(query_text)
    if not sig_q:
        return False

    norm_lyrics = candidate_lyrics.lower().replace('ё', 'е')
    matched = sum(1 for w in sig_q if w in norm_lyrics)
    ratio = matched / len(sig_q)
    return matched >= min(3, len(sig_q)) and ratio >= 0.65


def search_verified_audd_lyrics(lyrics_text):
    if not AUDD_API_TOKEN:
        return []
    verified = []
    try:
        r = http_session.post(
            "https://api.audd.io/findLyrics/",
            data={"api_token": AUDD_API_TOKEN, "q": lyrics_text},
            timeout=5
        )
        data = r.json()
        for item in (data.get("result") or [])[:5]:
            artist = (item.get("artist") or "").strip()
            title = (item.get("title") or "").strip()
            lyrics_body = item.get("lyrics") or ""
            if artist and title and is_lyrics_actually_matching(lyrics_text, lyrics_body):
                q = f"{artist} - {title}"
                if q not in verified:
                    verified.append(q)
    except Exception as e:
        print(f"[AudD Lyrics Error]: {e}")
    return verified


def _lyric_chunks(text):
    words = re.findall(r'[а-яёa-z0-9]+', text.lower().replace('ё', 'е'))
    if len(words) < 4:
        return [' '.join(words)] if words else []
    mid = len(words) // 2
    chunks = [
        ' '.join(words[:4]),
        ' '.join(words[mid - 2:mid + 2]),
        ' '.join(words[-4:]),
    ]
    return list(dict.fromkeys(chunks))


def search_web_for_song(lyrics_chunk):
    song_queries = []
    search_variants = [
        f'"{lyrics_chunk}" песня',
        f'"{lyrics_chunk}" текст песни',
        f'{lyrics_chunk} песня исполнитель',
    ]
    noise = re.compile(
        r'(?i)\s*(?:[-—|:]\s*)?(?:текст\s+песни|слова\s+песни|lyrics|скачать|слушать|аккорды|перевод|mp3|genius|muzofond).*$'
    )
    for sq in search_variants:
        try:
            r = http_session.get(
                f"https://html.duckduckgo.com/html/?q={quote_plus(sq)}",
                timeout=6
            )
            if r.status_code != 200:
                continue
            titles = re.findall(r'<a[^>]*class="result__a"[^>]*>(.*?)</a>', r.text, flags=re.DOTALL)
            for raw_t in titles[:8]:
                clean_t = re.sub(r'<[^>]+>', '', raw_t).strip()
                clean_t = re.sub(r'\s*-\s*YouTube.*$', '', clean_t, flags=re.IGNORECASE).strip()
                clean_t = noise.sub('', clean_t).strip()
                if any(sep in clean_t for sep in [" - ", " — ", " – "]) and 5 < len(clean_t) < 75:
                    if clean_t not in song_queries:
                        song_queries.append(clean_t)
        except Exception as e:
            print(f"[Web Search Error]: {e}")
    print(f"[Lyrics web] chunk={lyrics_chunk!r} -> {song_queries[:4]}")
    return song_queries[:4]


def is_junk_non_music_video(raw_title, uploader=""):
    combined = f"{raw_title} {uploader}".lower()
    junk_patterns = [
        r'\bcs\s*2\b', r'\bcs:?go\b', r'\bкс\s*2\b', r'\bкс\s*го\b',
        r'\bdota\s*2?\b', r'\bдota\b', r'\bminecraft\b', r'\bмайнкрафт\b',
        r'\broblox\b', r'\bроблокс\b', r'\bvalorant\b', r'\bвалорант\b',
        r'\bstandoff\b', r'\bстандофф\b', r'\bpubg\b', r'\bgta\b', r'\bгта\b',
        r'\bbrawl\s*stars\b', r'\bбравл\b', r'\bfortnite\b', r'\bфортнайт\b',
        r'\bафк\b', r'\bafk\b', r'\blvl\b', r'\bлвл\b',
        r'\bвзломал\b', r'\bскачал\s+всю\b', r'\bмастерскую\b',
        r'\bглавный\s+секрет\b', r'\bпрохождение\b', r'\bлетсплей\b',
        r'\bгайд\b', r'\bтуториал\b', r'\bобзор\b', r'\bстрим\b',
        r'\bkaspi\b', r'\bкаспи\b', r'\bнакопительный\b',
        r'\bbank\s+deposit\b', r'\bsavings\s+account\b', r'\bterm\s+deposit\b',
        r'\bинвестиц\w*\b', r'\bзаработ\w*\b', r'\bмиллиард\w*\b',
        r'\bвысказал(?:ся|ась)\b', r'\bинтервью\b', r'\bновости\b',
        r'\bподкаст\b', r'\bразоблачение\b', r'\bреакция\b',
        r'\bbefore\s+his\s+death\b', r'\breply\s+to\b',
        r'\bpreview\b', r'\bsnippet\b', r'\bdemo\b', r'\bдемо\b',
    ]
    return any(re.search(p, combined) for p in junk_patterns)


def is_music_like_entry(raw_title, uploader, duration):
    if is_junk_non_music_video(raw_title, uploader):
        return False
    if duration > 480 or (0 < duration < 30):
        return False
    return True


def score_music_relevance(track_obj, query_words):
    score = 0
    title_l = track_obj['title'].lower()
    artist_l = track_obj['artist'].lower()
    full_l = f"{artist_l} {title_l}"
    for w in query_words:
        if len(w) >= 2 and w in full_l:
            score += 15
    if any(m in artist_l for m in ["music", "muzic", "records", "official", "prod", "beats", "sound", "topic", "vevo"]):
        score += 14
    dur = track_obj.get('duration') or 0
    if 70 <= dur <= 270:
        score += 8
    elif dur > 330:
        score -= 5
    return score


_lyric_pool = ThreadPoolExecutor(max_workers=8)
_search_outer_pool = ThreadPoolExecutor(max_workers=4)
LYRIC_BUDGET = 12


def build_smart_search_plan(raw_query):
    clean_q = clean_search_query(raw_query) or raw_query.strip()
    words = clean_q.split()
    queries = []

    def add(q):
        if q and q not in queries:
            queries.append(q)

    if len(words) >= 5:
        chunks = _lyric_chunks(clean_q)
        audd_futs = [_lyric_pool.submit(search_verified_audd_lyrics, c) for c in chunks]
        web_futs = [_lyric_pool.submit(search_web_for_song, c) for c in chunks]
        deadline = time.time() + LYRIC_BUDGET

        for f in audd_futs + web_futs:
            try:
                for s in f.result(timeout=max(0.1, deadline - time.time())):
                    add(s)
            except Exception as e:
                print(f"[Lyrics timeout/err]: {e}")

        for chunk in chunks:
            add(chunk)
        add(clean_q)
    else:
        add(clean_q)
        if not any(w in clean_q.lower() for w in ["песня", "трек", "audio"]):
            add(f"{clean_q} песня")

    print(f"[Search plan] {queries[:5]}")
    return queries[:5]


def _append_entry_to_tracks(entry, seen_labels, tracks, *, remember=True):
    if not entry:
        return
    raw_title = (entry.get('title') or '').strip()
    uploader = (entry.get('uploader') or entry.get('channel') or '').strip()
    duration = int(entry.get('duration') or 0)

    if not raw_title or not is_music_like_entry(raw_title, uploader, duration):
        return

    url = entry.get('url') or entry.get('webpage_url') or entry.get('id') or ''
    if url and not url.startswith('http'):
        if "soundcloud" in url:
            pass
        else:
            url = f"https://soundcloud.com/{url}"

    thumbs = entry.get('thumbnails') or []
    thumbnail = thumbs[-1].get('url', '') if thumbs else (entry.get('thumbnail') or '')

    if raw_title and url:
        artist, title = split_artist_title(raw_title, uploader)
        display_label = f"{artist} — {title}" if artist.lower() not in title.lower() else title
        norm_key = display_label.lower()
        if norm_key in seen_labels:
            return
        seen_labels.add(norm_key)

        t_id = hashlib.md5(f"{url}_{time.time()}_{len(tracks)}".encode()).hexdigest()[:12]
        track_obj = {
            'id': t_id,
            'title': title,
            'artist': artist,
            'display': display_label,
            'url': url,
            'artwork': thumbnail,
            'duration': duration
        }
        if remember:
            text_search_cache[t_id] = track_obj
        tracks.append(track_obj)


def search_soundcloud_tracks(query, limit=25, *, inline=False):
    tracks = []
    seen_labels = set()
    clean_q = clean_search_query(query) or query.strip()
    query_words = re.findall(r'[а-яёa-z0-9]+', clean_q.lower())
    search_queries = [clean_q] if inline else build_smart_search_plan(clean_q)

    ydl_opts = {
        'extract_flat': 'in_playlist',
        'noplaylist': True,
        'quiet': True,
        'no_warnings': True,
    }

    if inline:
        ydl_opts.update(socket_timeout=2, retries=0, extractor_retries=0, ignoreerrors=False)

    with YoutubeDL(ydl_opts) as ydl:
        for sq in search_queries:
            try:
                info = ydl.extract_info(f"scsearch10:{sq}", download=False, process=not inline)
                entries = info.get('entries', []) if info else []
                for entry in islice(entries, 10):
                    _append_entry_to_tracks(entry, seen_labels, tracks, remember=not inline)
            except Exception as e:
                if inline:
                    raise
                print(f"[SoundCloud Search Error]: {e}")
            if len(tracks) >= limit:
                break

    tracks.sort(key=lambda t: score_music_relevance(t, query_words), reverse=True)
    return tracks[:limit]


with closing(sqlite3.connect(GROUP_DB)) as db, db:
    db.execute("""CREATE TABLE IF NOT EXISTS tracks(
        uid TEXT PRIMARY KEY, audio TEXT NOT NULL, label TEXT NOT NULL, search TEXT NOT NULL)""")


def search_key(text):
    return " ".join(regex.findall(r"[\p{L}\p{N}]+", unicodedata.normalize("NFC", text).casefold().replace("ё", "е")))


with closing(sqlite3.connect(GROUP_DB)) as db, db:
    db.execute("""CREATE TABLE IF NOT EXISTS personal_tracks(
        owner INTEGER NOT NULL, uid TEXT NOT NULL, audio TEXT NOT NULL,
        label TEXT NOT NULL, search TEXT NOT NULL, PRIMARY KEY(owner,uid))""")


    db.execute("""CREATE TABLE IF NOT EXISTS open_downloads(
        url TEXT PRIMARY KEY, uid TEXT NOT NULL)""")


    db.create_function("normalized_label", 1, search_key)
    for table in ("personal_tracks", "tracks"):
        db.execute(f"""UPDATE {table} SET search=search || ' ' || normalized_label(label)
                       WHERE instr(search,normalized_label(label))=0""")


    db.execute("CREATE TABLE IF NOT EXISTS music_channel (slot INTEGER PRIMARY KEY CHECK(slot=1), chat INTEGER NOT NULL)")
    db.execute("""CREATE TABLE IF NOT EXISTS channel_files(
        chat INTEGER NOT NULL, uid TEXT NOT NULL, audio TEXT NOT NULL,
        PRIMARY KEY(chat,uid))""")


DEFAULT_MUSIC_CHANNEL = -1005746132019
channel_lock = threading.Lock()


active_music_channel = None


def music_channel():
    return active_music_channel


def check_music_channel(chat_id):
    try:
        channel = bot.get_chat(chat_id)
        admin = bot.get_chat_member(chat_id, ADMIN_USER_ID)
        member = bot.get_chat_member(chat_id, BOT_ID)
    except Exception as exc:
        logging.warning("Music channel check failed: %s", type(exc).__name__)
        return "Не удалось проверить канал. Добавь бота администратором и повтори команду."
    if channel.type != "channel" or channel.username or channel.has_protected_content:
        return "Нужен закрытый канал без защиты контента."
    if admin.status not in ("creator", "administrator") or not getattr(member, "can_post_messages", False):
        return "Нужны права администратора канала у тебя и право публикации у бота."
    return None


def setup_music_channel():
    global active_music_channel
    active_music_channel = None
    with closing(sqlite3.connect(GROUP_DB)) as db:
        row = db.execute("SELECT chat FROM music_channel WHERE slot=1").fetchone()
    chat_id = row[0] if row else DEFAULT_MUSIC_CHANNEL
    if not chat_id:
        print("[music] disabled")
        return
    error = check_music_channel(chat_id)
    if error:
        logging.warning("[music] %s /musicchannel on", error)
        return
    with channel_lock, closing(sqlite3.connect(GROUP_DB)) as db, db:
        db.execute("INSERT OR IGNORE INTO music_channel VALUES(1,?)", (chat_id,))
    active_music_channel = chat_id
    print("[music] channel ready")


@bot.message_handler(commands=["musicchannel"])
def configure_music_channel(message):
    global active_music_channel
    if message.chat.type != "private" or message.from_user.id != ADMIN_USER_ID or not addressed_to_us(message.text):
        return
    args = message.text.split()
    if args[1:] == ["off"]:
        with channel_lock, closing(sqlite3.connect(GROUP_DB)) as db, db:
            db.execute("INSERT OR REPLACE INTO music_channel VALUES(1,0)")
            active_music_channel = None
        return bot.reply_to(message, "Канал отключён. Ранее добавленные треки остались в поиске.")
    if args[1:] == ["on"]:
        chat_id = DEFAULT_MUSIC_CHANNEL
    else:
        origin = getattr(message.reply_to_message, "forward_origin", None)
        if getattr(origin, "type", None) != "channel":
            current = music_channel()
            status = f"Подключён канал {current}." if current else "Канал не подключён."
            return bot.reply_to(message, status + " Подключить настроенный канал — /musicchannel on. "
                "Чтобы сменить канал, ответь /musicchannel на пересланный пост. "
                "Все новые аудиопосты доступны через @. Отключение — /musicchannel off.")
        chat_id = origin.chat.id
    error = check_music_channel(chat_id)
    if error:
        return bot.reply_to(message, error)
    with channel_lock, closing(sqlite3.connect(GROUP_DB)) as db, db:
        db.execute("INSERT OR REPLACE INTO music_channel VALUES(1,?)", (chat_id,))
        active_music_channel = chat_id
    bot.reply_to(message, "Канал подключён. Все новые аудиопосты доступны пользователям через @. "
                 "Для удаления из общего поиска перешли трек и ответь /deltrack.")


def store_channel_audio(audio):
    with channel_lock:
        chat_id = music_channel()
        if chat_id is None:
            return audio.file_id
        with closing(sqlite3.connect(GROUP_DB)) as db:
            row = db.execute("SELECT audio FROM channel_files WHERE chat=? AND uid=?",
                             (chat_id, audio.file_unique_id)).fetchone()
        if row:
            return row[0]
        post = bot.send_audio(chat_id, audio.file_id, disable_notification=True, timeout=30)
        if not post.audio or post.audio.file_unique_id != audio.file_unique_id:
            raise ValueError("Unexpected channel audio")
        with closing(sqlite3.connect(GROUP_DB)) as db, db:
            db.execute("INSERT OR REPLACE INTO channel_files VALUES(?,?,?)",
                       (chat_id, audio.file_unique_id, post.audio.file_id))
        return post.audio.file_id


@bot.edited_channel_post_handler(content_types=["audio"])
@bot.channel_post_handler(content_types=["audio"])
def index_channel_post(message):
    if getattr(message, "has_protected_content", False):
        return
    audio = message.audio
    tags = " — ".join(filter(None, (audio.performer, audio.title)))
    filename = os.path.splitext(audio.file_name or "")[0]
    caption = (getattr(message, "caption", None) or "").strip()[:300]
    label = (tags or filename or caption)[:300]
    if not search_key(label):
        return
    with channel_lock:
        if message.chat.id != music_channel():
            return
        with closing(sqlite3.connect(GROUP_DB)) as db, db:
            db.execute("INSERT OR REPLACE INTO channel_files VALUES(?,?,?)",
                       (message.chat.id, audio.file_unique_id, audio.file_id))
            db.execute("""INSERT INTO tracks VALUES(?,?,?,?) ON CONFLICT(uid)
                         DO UPDATE SET audio=excluded.audio, label=excluded.label, search=excluded.search""",
                       (audio.file_unique_id, audio.file_id, label, search_key(" ".join((label, filename, caption)))))


def index_sent_audio(sent, artist="", title="", open_url=None):
    try:
        chat = getattr(sent, "chat", None)
        audio = getattr(sent, "audio", None)
        if not chat or chat.type != "private" or not audio or getattr(sent, "has_protected_content", False):
            return
        artist = artist or audio.performer or ""
        title = title or audio.title or os.path.splitext(getattr(audio, "file_name", "") or "")[0]
        label = " — ".join(filter(None, (artist, title)))[:300]
        if not search_key(label) or not audio.file_id or not audio.file_unique_id:
            return
        uid = audio.file_unique_id
        file_id = audio.file_id
        if open_url:
            try:
                file_id = store_channel_audio(audio)
            except Exception as exc:
                logging.warning("Open audio channel copy failed: %s", type(exc).__name__)
        values = (uid, file_id, label, search_key(label))
        with closing(sqlite3.connect(GROUP_DB)) as db, db:
            if open_url:
                db.execute("""INSERT INTO tracks VALUES(?,?,?,?) ON CONFLICT(uid)
                            DO UPDATE SET audio=excluded.audio""", values)
                db.execute("INSERT OR REPLACE INTO open_downloads VALUES(?,?)", (open_url, uid))
            else:
                db.execute("""INSERT INTO personal_tracks VALUES(?,?,?,?,?) ON CONFLICT(owner,uid)
                            DO UPDATE SET audio=excluded.audio""", (chat.id, *values))
    except Exception:
        logging.exception("Could not index delivered audio")


def audio_help(message):
    return bot.send_message(message.chat.id,
        f"Введи @{bot.user.username} и название или исполнителя. "
        "Выбери запись, чтобы отправить её в чат как аудио. "
        "Скачанные в личке треки сохраняются в твоём поиске. Чтобы убрать трек, ответь на него /unsave. "
        "Записи из открытого каталога доступны всем. "
        "Если песни нет, попробуй другое написание.",
        reply_markup=types.InlineKeyboardMarkup().add(
            types.InlineKeyboardButton("Выбрать чат", switch_inline_query="")))


@bot.message_handler(commands=["addtrack", "deltrack", "save", "unsave"])
def manage_track(message):
    if message.chat.type != "private" or not addressed_to_us(message.text):
        return
    owner = message.from_user.id
    parts = message.text.split(maxsplit=1)
    command = parts[0].split("@")[0].lower()
    shared = command in ("/addtrack", "/deltrack")
    if shared and owner != ADMIN_USER_ID:
        return bot.reply_to(message, "Общий каталог доступен владельцу. Для личной коллекции используй /save.")
    audio = getattr(message.reply_to_message, "audio", None)
    if not audio:
        return bot.reply_to(message, "Ответь командой на трек, отправленный как музыка.")
    uid = audio.file_unique_id
    markup = None
    with closing(sqlite3.connect(GROUP_DB)) as db, db:
        if command in ("/deltrack", "/unsave"):
            if shared:
                cursor = db.execute("DELETE FROM tracks WHERE uid=?", (uid,))
                db.execute("DELETE FROM open_downloads WHERE uid=?", (uid,))
            else:
                cursor = db.execute("DELETE FROM personal_tracks WHERE owner=? AND uid=?", (owner,uid))
            reply = "Трек удалён из коллекции." if cursor.rowcount else "В этой коллекции трека нет."
        else:
            tags = " — ".join(filter(None, (audio.performer, audio.title)))
            filename = os.path.splitext(getattr(audio, "file_name", None) or "")[0]
            label = (parts[1] if len(parts)>1 else tags or filename).strip()[:300]
            if not search_key(label):
                return bot.reply_to(message, f"Укажи название после {command}.")
            file_id = audio.file_id
            if shared:
                if getattr(message.reply_to_message, "has_protected_content", False):
                    return bot.reply_to(message, "У этой записи включена защита контента.")
                try:
                    file_id = store_channel_audio(audio)
                except Exception as exc:
                    logging.warning("Music channel upload failed: %s", type(exc).__name__)
                    return bot.reply_to(message, "Не удалось сохранить трек в канале. Проверь права бота.")
            values = (uid, file_id, label, search_key(" ".join((label, tags, filename))))
            if shared:
                db.execute("INSERT OR REPLACE INTO tracks VALUES(?,?,?,?)", values)
            else:
                db.execute("INSERT OR REPLACE INTO personal_tracks VALUES(?,?,?,?,?)", (owner,*values))
            reply = ("Добавлено в общий поиск · " if shared else "Сохранено только для тебя · ") + label
            markup = types.InlineKeyboardMarkup().add(
                types.InlineKeyboardButton("Выбрать чат", switch_inline_query=label[:120]))
    bot.reply_to(message, reply, reply_markup=markup)


def matches_words(label, words):
    padded = " " + label
    return all(" " + word in padded for word in words)


def inline_tracks(query, offset, owner=0, *, channel_only=False):
    words = search_key(query).split()[:12]
    where = " AND ".join("instr(' ' || search, ' ' || ?)>0" for _ in words) or "1"
    with closing(sqlite3.connect(GROUP_DB)) as db:
        rows = db.execute("""
            WITH available AS (
                SELECT uid,audio,search,1 AS personal FROM personal_tracks WHERE owner=?
                UNION ALL
                SELECT uid,audio,search,0 FROM tracks
            ), matches AS (
                SELECT uid,audio,personal,row_number() OVER (
                    PARTITION BY uid ORDER BY personal DESC
                ) AS position FROM available WHERE """+where+"""
            ) SELECT m.uid,coalesce(c.audio,m.audio) FROM matches m
            LEFT JOIN channel_files c ON c.uid=m.uid AND c.chat=?
            WHERE m.position=1 AND (?=0 OR c.uid IS NOT NULL)
            ORDER BY (c.uid IS NOT NULL) DESC,m.personal DESC,m.uid LIMIT 21 OFFSET ?""",
            (None if channel_only else owner,*words,music_channel(),channel_only,offset)).fetchall()
    return [types.InlineQueryResultCachedAudio(hashlib.sha256(uid.encode()).hexdigest()[:32], audio)
            for uid, audio in rows[:20]], str(offset+20) if len(rows)>20 else ""


def load_open_tracks():
    path = os.path.join(ASSETS, "open_tracks.json")
    try:
        with open(path, encoding="utf-8") as file:
            catalog = json.load(file)
        root = catalog["source"] + catalog["revision"] + "/"
        tracks = []
        for name in catalog["paths"]:
            label = name.split("/", 1)[1][:-4]
            artist, sep, title = label.partition(" - ")
            if not sep or not title:
                artist, title = "", label
            url = root + quote(name, safe="/")
            tracks.append((search_key(label), search_key(title), artist, title, url))
        return tracks
    except (OSError, ValueError, KeyError, IndexError):
        logging.exception("Open audio catalog unavailable")
        return []


OPEN_TRACKS = load_open_tracks()


@functools.lru_cache(maxsize=128)
def matching_open_tracks(term):
    words = term.split()[:12]
    if not words:
        return ()
    hits = [row for row in OPEN_TRACKS if matches_words(row[0], words)]
    hits.sort(key=lambda row: (row[0]!=term and row[1]!=term,
                              not row[1].startswith(term), not row[0].startswith(term),
                              sum(w not in row[0].split() for w in words), len(row[0]), row[0]))
    return tuple(hits)


archive_pool = ThreadPoolExecutor(max_workers=6)
archive_slots = threading.BoundedSemaphore(2)
cc0_url = "https://creativecommons.org/publicdomain/zero/1.0/"


def archive_files(identifier, words):
    if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,150}", identifier):
        return []
    response = requests.get("https://archive.org/metadata/" + identifier, timeout=(1.5, 3))
    response.raise_for_status()
    item = response.json()
    meta = item["metadata"]
    if meta.get("licenseurl") != cc0_url or meta.get("access-restricted-item") or item.get("is_dark"):
        return []
    hits = []
    for file in item["files"]:
        name = file.get("name", "")
        if file.get("private") or not name.lower().endswith(".mp3") or ".." in name.split("/"):
            continue
        try:
            if not (0 < int(file["size"]) <= 19000000 and 30 <= float(file["length"]) <= 3600):
                continue
        except (KeyError, ValueError, TypeError):
            continue
        artist = file.get("artist") or file.get("creator") or meta.get("creator") or ""
        if isinstance(artist, list):
            artist = ", ".join(map(str, artist))
        title = file.get("title") or name.rsplit("/", 1)[-1][:-4]
        label = search_key(f"{artist} {title}")
        if not matches_words(label, words) or {"preview", "sample", "teaser"} & set(search_key(name+" "+label).split()):
            continue
        url = "https://archive.org/download/" + identifier + "/" + quote(name, safe="/")
        hits.append((label, search_key(title), artist, title, url))
        if len(hits) == 20:
            break
    return hits


@functools.lru_cache(maxsize=256)
def archive_matches(term, minute):
    words = term.split()[:12]
    filters = " AND ".join(f'(title:"{w}" OR creator:"{w}")' for w in words)
    query = f'mediatype:audio AND licenseurl:"{cc0_url}" AND format:"VBR MP3" AND subject:music AND {filters}'
    response = requests.get("https://archive.org/advancedsearch.php",
                            params={"q": query, "fl[]": "identifier", "rows": 3, "output": "json"},
                            timeout=(1.5, 3))
    response.raise_for_status()
    jobs = [archive_pool.submit(archive_files, row["identifier"], words)
            for row in response.json()["response"]["docs"][:3]]
    done, pending = wait(jobs, timeout=2.6)
    for job in pending:
        job.cancel()
    hits = {}
    for job in jobs:
        if job in done and not job.exception():
            for row in job.result():
                hits.setdefault(row[0], row)
    return tuple(hits.values())[:20]


def search_archive(term):
    if len(term) < 3 or not archive_slots.acquire(blocking=False):
        return ()
    try:
        return archive_matches(search_key(term), int(time.time() // 60))
    except (requests.RequestException, ValueError, TypeError, KeyError):
        logging.warning("Archive search unavailable")
        return ()
    finally:
        archive_slots.release()


inline_search_pool = ThreadPoolExecutor(max_workers=3)
inline_search_slots = threading.BoundedSemaphore(3)


@functools.lru_cache(maxsize=256)
def soundcloud_labels(term, minute):
    tracks = search_soundcloud_tracks(term, 10, inline=True)
    words = term.split()
    labels = {}
    for track in tracks:
        if not track["artist"] or not track["title"]:
            continue
        label = search_key(f"{track['artist']} {track['title']}")
        tokens = label.split()
        if all(any(token.startswith(word) or
                   (len(word) >= 5 and regex.fullmatch(f"(?:{regex.escape(word)}){{e<=1}}", token))
                   for token in tokens) for word in words):
            labels[label] = None
    return tuple(labels)


def start_inline_search(term):
    if not inline_search_slots.acquire(blocking=False):
        return None
    try:
        job = inline_search_pool.submit(soundcloud_labels, term, int(time.time() // 60))
    except RuntimeError:
        inline_search_slots.release()
        return None
    job.add_done_callback(lambda _: inline_search_slots.release())
    return job


def audio_for_labels(labels, owner):
    with closing(sqlite3.connect(GROUP_DB)) as db:
        rows = db.execute("""
            SELECT uid,audio,label FROM personal_tracks WHERE owner=?
            UNION ALL SELECT uid,audio,label FROM tracks
        """, (owner,))
        available = {}
        for uid, audio, label in rows:
            key = search_key(label)
            if key in labels:
                available.setdefault(key, (uid, audio))
    results = []
    for key in labels:
        if key in available:
            uid, audio = available[key]
            results.append(types.InlineQueryResultCachedAudio(hashlib.sha256(uid.encode()).hexdigest()[:32], audio))
    return results


def inline_audio_page(term, offset, owner, *, lookup=None):
    remote_offset = offset.startswith("open_")
    start = int(offset.split("_")[-1]) if re.fullmatch(r"(?:open_)?[0-9]{1,8}", offset) else 0
    results, local_next = ([], "") if remote_offset else inline_tracks(term, start, owner)
    if local_next or not term:
        return results, local_next
    matches = matching_open_tracks(term)
    if not matches and not results and not offset:
        job = start_inline_search(term) if lookup is not None and len(term) >= 3 else None
        deadline = time.monotonic() + 6
        matches = search_archive(term)
        if job is not None and not matches:
            try:
                labels = job.result(timeout=max(0, deadline - time.monotonic()))
                lookup["found"] = bool(labels)
                results = audio_for_labels(labels, owner) if labels else []
            except TimeoutError:
                lookup["pending"] = True
            except Exception as exc:
                logging.warning("Inline metadata search: %s", type(exc).__name__)
                lookup["unavailable"] = True
        elif job is None and lookup is not None and len(term) >= 3:
            lookup["unavailable"] = True
    if matches:
        with closing(sqlite3.connect(GROUP_DB)) as db:
            cached = {row[0] for row in db.execute("SELECT url FROM open_downloads")}
        matches = [row for row in matches if row[4] not in cached]
    cursor = start if remote_offset else 0
    for _, _, artist, title, url in matches[cursor:cursor+20-len(results)]:
        results.append(types.InlineQueryResultAudio(
            id="open_"+hashlib.sha256(url.encode()).hexdigest()[:32],
            audio_url=url, title=title[:128], performer=artist[:128] or None))
        cursor += 1
    return results, f"open_{cursor}" if cursor < len(matches) else ""


@bot.inline_handler(func=lambda query: True)
def inline_music(query):
    term = search_key(query.query)[:180].strip()
    offset = query.offset or ""
    owner = query.from_user.id
    lookup = {}
    results, next_offset = inline_audio_page(term, offset, owner, lookup=lookup)
    button = None
    if results and not check_user_subscription(owner):
        results, next_offset = [], ""
        if music_channel() and (not offset or re.fullmatch(r"[0-9]{1,8}", offset)):
            results, next_offset = inline_tracks(term, int(offset or 0), channel_only=True)
        if not results and not offset:
            button = types.InlineQueryResultsButton("Проверить подписку", start_parameter="subscribe")
    elif not results and not offset:
        label = "Нет совпадений · Как искать" if term else "Введи исполнителя или название трека"
        if lookup.get("found"):
            label = "В SoundCloud есть совпадения, но аудиофайл недоступен"
        elif lookup.get("pending"):
            label = "Поиск ещё идёт · Повтори запрос через несколько секунд"
        elif lookup.get("unavailable"):
            label = "SoundCloud временно недоступен · Повтори поиск"
        button = types.InlineQueryResultsButton(label, start_parameter="audio")
    try:
        bot.answer_inline_query(query.id, results, cache_time=0, is_personal=True,
                                next_offset=next_offset, button=button)
    except apihelper.ApiTelegramException as exc:
        logging.warning("Inline audio: %s", exc.error_code)



class MoreButton(types.InlineKeyboardButton):
    def to_dict(self):
        return {**super().to_dict(), "style": "success"}


def build_search_keyboard(session_id, page=0, per_page=9):
    session = search_session_cache.get(session_id)
    if not session:
        return None

    tracks = session['tracks']
    owner_id = session.get('user_id', 0)
    start = page * per_page
    end = start + per_page
    slice_tracks = tracks[start:end]

    markup = types.InlineKeyboardMarkup(row_width=1)

    for idx, track in enumerate(slice_tracks):
        dur = track['duration']
        dur_str = f"{dur // 60}:{dur % 60:02d}" if dur > 0 else ""

        if idx == 0 and dur_str:
            btn_text = f"• {dur_str} • {track['display']}"
        elif dur_str:
            btn_text = f"{track['display']} ({dur_str})"
        else:
            btn_text = track['display']

        if len(btn_text) > 58:
            btn_text = btn_text[:55] + "..."

        markup.add(types.InlineKeyboardButton(btn_text, callback_data=f"pick:{track['id']}:{owner_id}"))

    if end < len(tracks):
        next_page = page + 1
        more_btn = MoreButton("＋ Больше треков", callback_data=f"more:{session_id}:{next_page}")

        markup.add(more_btn)

    return markup


def open_choices(query, fallback=False):
    term = search_key(query)
    rows = matching_open_tracks(term)[:9]
    if not rows and fallback:
        rows = search_archive(term)[:9]
    choices = []
    for _, _, artist, title, url in rows:
        key = "cc0_" + hashlib.sha256(url.encode()).hexdigest()[:20]
        display = " — ".join(filter(None, (artist, title)))
        choice = dict(id=key, title=title, artist=artist, display=display,
                      duration=0, open_url=url)
        text_search_cache[key] = choice
        choices.append(choice)
    return choices


def show_track_selection(message, query_text, status_msg=None, owner_id=None):
    chat_id = message.chat.id
    user_id = owner_id if owner_id is not None else (message.from_user.id if message.from_user else 0)
    if not status_msg:
        status_msg = safe_reply(message, f"{E_SEARCH}", parse_mode="HTML", reply_markup=None)
    if not status_msg:
        return

    def do_search():
        try:
            fut = _search_outer_pool.submit(search_soundcloud_tracks, query_text, 25)
            try:
                tracks = fut.result(timeout=60)
            except Exception as e:
                print(f"[Search timeout]: {e}")
                tracks = []
            if message.chat.type == "private":
                tracks = list(tracks or [])
                choices = open_choices(query_text, fallback=not tracks)
                tracks[3:3] = choices
            if not tracks:
                safe_edit(f"{E_CROSS} Ничего не найдено", chat_id, status_msg.message_id, parse_mode="HTML")
                return

            session_id = hashlib.md5(f"{chat_id}_{status_msg.message_id}_{query_text}".encode()).hexdigest()[:12]
            search_session_cache[session_id] = {
                'query': query_text,
                'tracks': tracks,
                'user_id': user_id
            }

            markup = build_search_keyboard(session_id, page=0, per_page=9)
            safe_edit(
                f"{E_MUSIC} Найдено по запросу: <b>{html.escape(query_text)}</b>",
                chat_id,
                status_msg.message_id,
                parse_mode="HTML",
                reply_markup=markup
            )
        except Exception:
            traceback.print_exc()
            safe_edit(f"{E_CROSS} Ошибка поиска", chat_id, status_msg.message_id, parse_mode="HTML")

    threading.Thread(target=do_search, daemon=True).start()


@bot.callback_query_handler(func=lambda call: call.data.startswith("more:"))
def handle_more_tracks(call):
    parts = call.data.split(":")
    session_id = parts[1]
    page = int(parts[2])
    chat_id = call.message.chat.id

    session = search_session_cache.get(session_id)
    if not session:
        bot.answer_callback_query(call.id, "❌ Поиск устарел, повтори запрос")
        return

    owner_id = session.get('user_id', 0)
    if call.message.chat.type != 'private' and owner_id and call.from_user.id != owner_id:
        bot.answer_callback_query(call.id, "❌ Это меню поиска вызвал другой пользователь!", show_alert=True)
        return

    markup = build_search_keyboard(session_id, page=page, per_page=9)
    if not markup:
        bot.answer_callback_query(call.id, "Больше треков нет")
        return

    bot.answer_callback_query(call.id)
    try:
        bot.edit_message_reply_markup(chat_id, call.message.message_id, reply_markup=markup)
    except Exception:
        pass


@bot.callback_query_handler(func=lambda call: call.data.startswith("pick:"))
def handle_picked_track(call):
    parts = call.data.split(":")
    track_id = parts[1]
    owner_id = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0

    if call.message.chat.type != 'private' and owner_id and call.from_user.id != owner_id:
        bot.answer_callback_query(call.id, "❌ Вы не можете выбрать трек из чужого поиска!", show_alert=True)
        return

    if call.message.chat.type == 'private' and not check_user_subscription(call.from_user.id):
        bot.answer_callback_query(call.id, "❌ Требуется подписка на новости!", show_alert=True)
        send_subscription_required(call.message.chat.id)
        return

    track_info = text_search_cache.get(track_id)
    if not track_info:
        bot.answer_callback_query(call.id, "❌ Поиск устарел, введи запрос заново")
        return

    bot.answer_callback_query(call.id, f"⏳ Скачиваю: {track_info['title']}")

    chat_id = call.message.chat.id
    reply_target = call.message.reply_to_message.message_id if call.message.reply_to_message else None

    try:
        bot.delete_message(chat_id, call.message.message_id)
    except Exception:
        pass

    def do_download():
        song_path = None
        try:
            if "open_url" in track_info:
                sent = bot.send_audio(chat_id, track_info["open_url"], title=track_info["title"],
                                      performer=track_info["artist"] or None, timeout=60,
                                      reply_to_message_id=reply_target, allow_sending_without_reply=True)
                index_sent_audio(sent, track_info["artist"], track_info["title"], track_info["open_url"])
                return
            dl_res = download_song_ytdlp(track_info['url'])
            if not dl_res or not os.path.exists(dl_res['path']):
                bot.send_message(chat_id, f"{E_CROSS} Не удалось скачать трек", parse_mode="HTML", reply_to_message_id=reply_target)
                return

            song_path = dl_res['path']
            send_downloaded_song(
                chat_id,
                reply_target,
                dl_res,
                override_title=track_info['title'],
                override_artist=track_info['artist'],
                override_art=track_info.get('artwork')
            )
        except Exception as exc:
            try:
                bot.send_message(chat_id, f"{E_CROSS} {audio_reason(exc)}", parse_mode="HTML")
            except Exception:
                pass
        finally:
            if song_path and os.path.exists(song_path):
                try:
                    os.remove(song_path)
                except Exception:
                    pass

    threading.Thread(target=do_download, daemon=True).start()


class AudioError(Exception):
    pass


def audio_reason(exc):
    if isinstance(exc, AudioError):
        return str(exc)
    text = str(exc).casefold()
    if "drm" in text:
        return "Трек защищён DRM. Скачать его нельзя. Открой исходную ссылку для прослушивания."
    if "403" in text or "401" in text or "private" in text or "login" in text:
        return "Источник ограничил доступ к треку."
    if "429" in text or "too many requests" in text:
        return "Слишком много запросов. Повтори позже."
    if "404" in text or "not available" in text or "unavailable" in text:
        return "Трек недоступен по этой ссылке."
    if "format" in text:
        return "Источник не предоставил подходящий аудиоформат."
    if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)) or "timed out" in text:
        return "Время ожидания истекло. Попробуй позже."
    if "ffmpeg" in text or isinstance(exc, FileNotFoundError):
        return "Не удалось обработать файл. Проверь FFmpeg и доступ к папке загрузок."
    if "413" in text or "too large" in text:
        return "Аудиофайл слишком большой для отправки."
    return "Не удалось обработать аудио. Проверь ссылку или пришли свой файл."


def _finalize_downloaded_audio(ydl, info):
    if info and "entries" in info:
        info = next((e for e in (info["entries"] or []) if e), None)
    if not info:
        raise AudioError("Источник не вернул данные трека.")
    filename = ydl.prepare_filename(info)
    base = os.path.splitext(filename)[0]
    paths = [info.get("filepath")]
    paths.extend(item.get("filepath") for item in info.get("requested_downloads") or [] if item)
    paths += [filename] + [base+ext for ext in (".mp3",".m4a",".ogg",".opus",".webm",".wav",".aac",".flac",".mp4")]
    root = os.path.realpath(DOWNLOAD_DIR)
    final_path = next((p for p in paths if p and os.path.dirname(os.path.realpath(p)) == root
                       and not p.endswith((".part", ".tmp")) and os.path.isfile(p) and os.path.getsize(p)>0), None)
    if not final_path:
        raise AudioError("Загрузка не завершилась. Аудиофайл отсутствует или пуст.")
    raw_title = (info.get('title') or '').strip()
    uploader = (info.get('artist') or info.get('uploader') or info.get('channel') or '').strip()
    artist, title = split_artist_title(raw_title, uploader)
    if info.get('track') and info.get('artist'):
        title = info.get('track')
        artist = info.get('artist')

    thumbs = info.get('thumbnails') or []
    thumb = info.get('thumbnail') or (thumbs[-1].get('url', '') if thumbs else '')
    return {
        'path': final_path,
        'title': title,
        'artist': artist,
        'thumbnail': thumb
    }



def download_song_ytdlp(query_or_url):
    h = hashlib.md5(f"{query_or_url}_{time.time()}".encode()).hexdigest()[:10]
    out_path = os.path.join(DOWNLOAD_DIR, f"song_{h}.%(ext)s")

    target = query_or_url
    if not target.startswith('http'):
        target = f"scsearch1:{query_or_url}"

    ydl_opts = {
        'format': 'bestaudio[ext=m4a]/bestaudio[ext=mp3]/bestaudio/best',
        'outtmpl': out_path,
        'noplaylist': True,
        'quiet': True,
        'no_warnings': True,
        'noprogress': True,
        'ffmpeg_location': FFMPEG_PATH,
        'socket_timeout': 15,
        'retries': 2,
    }

    try:
        with YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(target, download=True)
            return _finalize_downloaded_audio(ydl, info)
    except Exception as exc:
        reason = audio_reason(exc)
        logging.warning("Audio source: %s (%s)", reason, type(exc).__name__)
        raise AudioError(reason) from None


def _normalize_to_mp3(src: str) -> str:
    dst = os.path.splitext(src)[0] + "_clean.mp3"
    cmd = [
        FFMPEG_PATH, "-y", "-i", src,
        "-vn", "-map_metadata", "-1",
        "-c:a", "libmp3lame", "-b:a", "192k",
        "-ar", "44100", "-ac", "2",
        dst
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=120)
        if r.returncode or not os.path.isfile(dst) or not os.path.getsize(dst):
            raise AudioError("FFmpeg не смог прочитать аудиодорожку.")
        if os.path.getsize(dst)>50_000_000:
            raise AudioError("После обработки файл превышает 50 МБ.")
        return dst
    except Exception:
        if os.path.isfile(dst):
            os.remove(dst)
        raise


def _make_thumb_jpeg(raw: bytes):
    try:
        img = Image.open(io.BytesIO(raw)).convert("RGB")
        img.thumbnail((320, 320), Image.Resampling.LANCZOS)
        for q in (90, 80, 70, 60):
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=q, optimize=True)
            if buf.tell() < 200 * 1024:
                return buf.getvalue()
    except Exception as e:
        print(f"[Thumb Error]: {e}")
    return None


def _probe(path: str) -> str:
    try:
        r = subprocess.run(
            [FFMPEG_PATH, "-hide_banner", "-i", path],
            capture_output=True, text=True, timeout=15
        )
        lines = [l.strip() for l in r.stderr.splitlines() if "Duration" in l or "Stream #" in l]
        return f"size={os.path.getsize(path)} | " + " | ".join(lines)
    except Exception as e:
        return f"probe failed: {e}"


def send_downloaded_song(chat_id, reply_to_message_id, dl_res, override_title=None, override_artist=None, override_art=None):
    clean_path = None
    try:
        clean_path = _normalize_to_mp3(dl_res['path'])
        print(f"[send probe] {_probe(clean_path)}")

        thumb_bytes = None
        art_url = override_art or dl_res.get('thumbnail')
        if art_url:
            try:
                r = http_session.get(art_url, timeout=5)
                if r.status_code == 200 and r.content:
                    thumb_bytes = _make_thumb_jpeg(r.content)
            except Exception:
                pass

        title = override_title or dl_res.get('title') or "Track"
        performer = override_artist or dl_res.get('artist') or "Artist"
        fname = f"{performer} - {title}"[:116] + ".mp3"

        def _try(label, fn):
            try:
                sent = fn()
                if label != "document":
                    index_sent_audio(sent, performer if performer != "Artist" else "", title)
                print(f"[send ok] {label}")
                return True
            except Exception as e:
                print(f"[send fail] {label}: {e}")
                return False

        def v_full():
            with open(clean_path, "rb") as f:
                return bot.send_audio(chat_id, types.InputFile(f, file_name=fname),
                               title=title, performer=performer,
                               caption=f"вот ваш найденный трек! Приятного прослушивания {E_WAVE}",
                               parse_mode="HTML",
                               thumbnail=types.InputFile(io.BytesIO(thumb_bytes), file_name="thumb.jpg") if thumb_bytes else None,
                               reply_to_message_id=reply_to_message_id,
                               allow_sending_without_reply=True, timeout=120)

        def v_no_caption():
            with open(clean_path, "rb") as f:
                return bot.send_audio(chat_id, types.InputFile(f, file_name=fname),
                               title=title, performer=performer,
                               reply_to_message_id=reply_to_message_id,
                               allow_sending_without_reply=True, timeout=120)

        def v_bare():
            with open(clean_path, "rb") as f:
                return bot.send_audio(chat_id, types.InputFile(f, file_name=fname),
                               reply_to_message_id=reply_to_message_id,
                               allow_sending_without_reply=True, timeout=120)

        def v_document():
            with open(clean_path, "rb") as f:
                bot.send_document(chat_id, types.InputFile(f, file_name=fname),
                                  caption=TRACK_CAPTION_HTML, parse_mode="HTML",
                                  reply_to_message_id=reply_to_message_id,
                                  allow_sending_without_reply=True, timeout=120)

        for label, fn in [
            ("audio full", v_full),
            ("audio no_caption", v_no_caption),
            ("audio bare", v_bare),
            ("document", v_document),
        ]:
            if _try(label, fn):
                return

        raise RuntimeError("все варианты отправки не прошли, см. [send fail] в логе")
    finally:
        if clean_path and os.path.exists(clean_path):
            try:
                os.remove(clean_path)
            except Exception:
                pass


def recognize_and_show_options(message, status_msg, media_path, delete_source=False, owner_id=None):
    chat_id = message.chat.id
    msg_id = status_msg.message_id if status_msg else None
    try:
        result = extract_and_recognize(media_path)
        if not result or not result.get("title"):
            safe_edit(f"{E_CROSS} Не удалось определить музыку", chat_id, msg_id, parse_mode="HTML")
            return

        query = f"{result['artist']} — {result['title']}"
        show_track_selection(message, query, status_msg=status_msg, owner_id=owner_id)
    except RecognitionUnavailable as exc:
        safe_edit(f"{E_CROSS} {exc}", chat_id, msg_id, parse_mode="HTML")
    except Exception:
        traceback.print_exc()
        safe_edit(f"{E_CROSS} Ошибка при определении музыки", chat_id, msg_id, parse_mode="HTML")
    finally:
        if delete_source and media_path and os.path.exists(media_path):
            try:
                os.remove(media_path)
            except Exception:
                pass


@bot.callback_query_handler(func=lambda call: call.data.startswith("shazam:"))
def handle_shazam(call):
    if call.message.chat.type == 'private' and not check_user_subscription(call.from_user.id):
        bot.answer_callback_query(call.id, "❌ Требуется подписка на новости!", show_alert=True)
        send_subscription_required(call.message.chat.id)
        return

    video_id = call.data.split(":", 1)[1]
    chat_id = call.message.chat.id
    video_path = shazam_video_cache.get(video_id)

    if not video_path or not os.path.exists(video_path):
        bot.answer_callback_query(call.id, "❌ Видео уже удалено, скачай заново")
        return

    bot.answer_callback_query(call.id, "🎵 Определяю музыку...")

    try:
        bot.edit_message_reply_markup(chat_id, call.message.message_id, reply_markup=None)
    except Exception:
        pass

    try:
        status_msg = bot.send_message(
            chat_id,
            f"{E_SEARCH}",
            parse_mode="HTML",
            reply_to_message_id=call.message.reply_to_message.message_id if call.message.reply_to_message else call.message.message_id
        )
    except Exception:
        return

    threading.Thread(
        target=recognize_and_show_options,
        args=(call.message, status_msg, video_path, False, call.from_user.id),
        daemon=True
    ).start()


def extract_telegram_media_file_id(msg):
    if not msg:
        return None
    if msg.video:
        return msg.video.file_id
    if msg.video_note:
        return msg.video_note.file_id
    if msg.voice:
        return msg.voice.file_id
    if msg.audio:
        return msg.audio.file_id
    if msg.document and msg.document.mime_type and (
        msg.document.mime_type.startswith("video/") or msg.document.mime_type.startswith("audio/")
    ):
        return msg.document.file_id
    return None


def handle_telegram_media_shazam(message, target_msg, existing_status_msg=None, requester_id=None):
    chat_id = message.chat.id
    req_id = requester_id if requester_id is not None else (message.from_user.id if message.from_user else 0)
    file_id = extract_telegram_media_file_id(target_msg)
    if not file_id:
        return

    status_msg = existing_status_msg or safe_reply(target_msg, f"{E_SEARCH}", parse_mode="HTML")
    if not status_msg:
        return

    def worker():
        local_path = os.path.join(DOWNLOAD_DIR, f"tg_media_{chat_id}_{target_msg.message_id}_{int(time.time())}.mp4")
        try:
            file_info = bot.get_file(file_id)
            downloaded = bot.download_file(file_info.file_path)
            with open(local_path, "wb") as f:
                f.write(downloaded)
            recognize_and_show_options(target_msg, status_msg, local_path, delete_source=True, owner_id=req_id)
        except Exception:
            traceback.print_exc()
            safe_edit(f"{E_CROSS} Не удалось обработать файл", chat_id, status_msg.message_id, parse_mode="HTML")
            if os.path.exists(local_path):
                try:
                    os.remove(local_path)
                except Exception:
                    pass

    threading.Thread(target=worker, daemon=True).start()


def _prompt_button(text, callback_data, icon_id):
    try:
        return types.InlineKeyboardButton(text, callback_data=callback_data, icon_custom_emoji_id=icon_id)
    except TypeError:
        return types.InlineKeyboardButton(text, callback_data=callback_data)


def ask_group_shazam_confirmation(message):
    file_id = extract_telegram_media_file_id(message)
    if not file_id:
        return

    prompt_key = hashlib.md5(f"{message.chat.id}_{message.message_id}_{time.time()}".encode()).hexdigest()[:12]
    group_media_prompt_cache[prompt_key] = {
        "target_msg": message,
        "owner_id": message.from_user.id if message.from_user else 0
    }

    markup = types.InlineKeyboardMarkup(row_width=2)
    btn_yes = _prompt_button("Определить", f"grp_shz_y:{prompt_key}", "5895514131896733546")
    btn_no = _prompt_button("Не нужно", f"grp_shz_n:{prompt_key}", "5893163582194978381")
    markup.add(btn_yes, btn_no)

    sent = safe_reply(
        message,
        f"{E_MUSIC} <b>Нужно ли определить музыку у данного файла?</b>",
        parse_mode="HTML",
        reply_markup=markup
    )
    if sent and prompt_key in group_media_prompt_cache:
        group_media_prompt_cache[prompt_key]["timer"] = schedule_delete(sent.chat.id, sent.message_id)


@bot.callback_query_handler(func=lambda call: call.data.startswith(("grp_shz_y:", "grp_shz_n:")))
def handle_group_shazam_prompt(call):
    action, prompt_key = call.data.split(":", 1)
    data = group_media_prompt_cache.get(prompt_key)

    if not data:
        bot.answer_callback_query(call.id, "❌ Запрос устарел")
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
        return

    timer = data.get("timer")
    if timer:
        timer.cancel()

    if action == "grp_shz_n":
        owner_id = data.get("owner_id", 0)
        if owner_id and call.from_user.id != owner_id and call.from_user.id != ADMIN_USER_ID:
            bot.answer_callback_query(call.id, "❌ Отклонить может только отправитель сообщения!", show_alert=True)
            return
        group_media_prompt_cache.pop(prompt_key, None)
        bot.answer_callback_query(call.id, "Скрыто")
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
        return

    group_media_prompt_cache.pop(prompt_key, None)
    bot.answer_callback_query(call.id, "🔎 Запускаю распознавание...")
    target_msg = data["target_msg"]
    safe_edit(f"{E_SEARCH}", call.message.chat.id, call.message.message_id, parse_mode="HTML", reply_markup=None)
    handle_telegram_media_shazam(
        target_msg,
        target_msg,
        existing_status_msg=call.message,
        requester_id=call.from_user.id
    )


@bot.message_handler(content_types=['video', 'video_note', 'voice', 'audio', 'document'])
def handle_direct_media(message):
    file_id = extract_telegram_media_file_id(message)
    if not file_id:
        return

    is_private = message.chat.type == 'private'
    caption_command = ((message.caption or "").split() or [""])[0].split("@")[0].lower()
    if is_private and message.audio and caption_command in ("/save", "/unsave", "/addtrack", "/deltrack"):
        import copy
        command = copy.copy(message)
        command.text = message.caption
        command.reply_to_message = message
        return manage_track(command)
    if is_private:
        save_user(message.from_user.id)
        if not check_user_subscription(message.from_user.id):
            send_subscription_required(message.chat.id, reply_to_message_id=message.message_id)
            return
        handle_telegram_media_shazam(message, message)
        return

    caption = (message.caption or '').strip()
    if not addressed_to_us(caption):
        return
    is_trigger = bool(re.match(r'^/?(?:найти|найди|шазам|shazam|трек|песня|музыка)\b', caption, flags=re.IGNORECASE))

    if is_trigger:
        handle_telegram_media_shazam(message, message)
    else:
        ask_group_shazam_confirmation(message)


def unwrap_redirect_url(raw_url):
    url = raw_url.strip()
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if any(g in host for g in ("google.", "yandex.", "vk.com", "l.instagram.com", "t.umblr.com")):
            qs = parse_qs(parsed.query)
            for key in ("url", "q", "u", "to", "target"):
                if key in qs and qs[key]:
                    cand = unquote(qs[key][0]).strip()
                    if cand.startswith("http"):
                        return cand
    except Exception:
        pass
    return url


def download_tiktok_media(url, unique_id):
    real_url = url
    try:
        r_head = http_session.head(url, allow_redirects=True, timeout=6)
        if r_head.url:
            real_url = r_head.url
    except Exception:
        try:
            r_get = http_session.get(url, allow_redirects=True, timeout=6, stream=True)
            if r_get.url:
                real_url = r_get.url
            r_get.close()
        except Exception:
            pass

    for target_u in (real_url, url):
        try:
            res = http_session.post(
                "https://www.tikwm.com/api/",
                data={"url": target_u, "hd": 1},
                timeout=10
            ).json()
            if res.get("code") == 0 and res.get("data"):
                data = res["data"]
                title = data.get("title") or ""

                images = data.get("images")
                if isinstance(images, list) and len(images) > 0:
                    photo_paths = []
                    for idx, img_url in enumerate(images[:10]):
                        try:
                            ir = http_session.get(img_url, timeout=12)
                            if ir.status_code == 200 and len(ir.content) > 1000:
                                p_path = os.path.join(DOWNLOAD_DIR, f"{unique_id}_tt_img_{idx}.jpg")
                                with open(p_path, "wb") as f:
                                    f.write(ir.content)
                                photo_paths.append(p_path)
                        except Exception:
                            pass
                    if photo_paths:
                        return {
                            "type": "photos",
                            "paths": photo_paths,
                            "title": title,
                        }

                video_url = data.get("hdplay") or data.get("play") or data.get("wmplay")
                if video_url:
                    if video_url.startswith("/"):
                        video_url = "https://www.tikwm.com" + video_url
                    r = http_session.get(video_url, timeout=20)
                    if r.status_code == 200 and len(r.content) > 10000:
                        out_p = os.path.join(DOWNLOAD_DIR, f"{unique_id}_tiktok.mp4")
                        with open(out_p, "wb") as f:
                            f.write(r.content)
                        return {
                            "type": "video",
                            "path": out_p,
                            "title": title,
                        }
        except Exception as e:
            print(f"[TikWM Error]: {e}")

    vid_match = re.search(r'/(?:video|photo)/(\d+)', real_url) or re.search(r'(\d{17,20})', real_url)
    if vid_match:
        vid_id = vid_match.group(1)
        direct_mirrors = [
            f"https://d.tnktok.com/video/{vid_id}.mp4",
            f"https://tikwm.com/video/media/play/{vid_id}.mp4",
            f"https://tikwm.com/video/media/hdplay/{vid_id}.mp4",
        ]
        for mirror_url in direct_mirrors:
            try:
                r = http_session.get(mirror_url, allow_redirects=True, timeout=15)
                ctype = (r.headers.get("Content-Type") or "").lower()
                if r.status_code == 200 and len(r.content) > 20000 and ("video" in ctype or "octet-stream" in ctype):
                    out_p = os.path.join(DOWNLOAD_DIR, f"{unique_id}_tiktok.mp4")
                    with open(out_p, "wb") as f:
                        f.write(r.content)
                    return {
                        "type": "video",
                        "path": out_p,
                        "title": "",
                    }
            except Exception:
                pass

    return None


def download_instagram_fallback(url, unique_id):
    clean_u = url.split("?")[0].rstrip("/")
    m = re.search(r'instagram\.com/(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)', clean_u)
    if m:
        shortcode = m.group(1)
        dd_url = f"https://www.ddinstagram.com/p/{shortcode}/"
        try:
            r = http_session.get(dd_url, headers=HEADERS, timeout=12)
            html = r.text
            vid_m = re.search(r'<meta\s+[^>]*property=["\']og:video(?::secure_url)?["\'][^>]*content=["\']([^"\']+)["\']', html, re.I)
            if vid_m:
                v_url = vid_m.group(1).replace("&amp;", "&")
                if v_url.startswith("/"):
                    v_url = "https://www.ddinstagram.com" + v_url
                vr = http_session.get(v_url, timeout=15)
                if vr.status_code == 200 and len(vr.content) > 5000:
                    out_p = os.path.join(DOWNLOAD_DIR, f"{unique_id}_ig.mp4")
                    with open(out_p, "wb") as f:
                        f.write(vr.content)
                    return {"path": out_p, "title": "", "thumbnail": "", "ext": "mp4"}

            img_m = re.search(r'<meta\s+[^>]*property=["\']og:image["\'][^>]*content=["\']([^"\']+)["\']', html, re.I)
            if img_m:
                i_url = img_m.group(1).replace("&amp;", "&")
                if i_url.startswith("/"):
                    i_url = "https://www.ddinstagram.com" + i_url
                ir = http_session.get(i_url, timeout=12)
                if ir.status_code == 200 and len(ir.content) > 2000:
                    out_p = os.path.join(DOWNLOAD_DIR, f"{unique_id}_ig.jpg")
                    with open(out_p, "wb") as f:
                        f.write(ir.content)
                    return {"path": out_p, "title": "", "thumbnail": "", "ext": "jpg"}
        except Exception:
            pass
    return None


def download_universal_web_media(url, unique_id):
    if "instagram.com" in url.lower():
        ig_res = download_instagram_fallback(url, unique_id)
        if ig_res:
            return ig_res

    try:
        r = http_session.get(url, allow_redirects=True, timeout=15, stream=True)
        if r.status_code != 200:
            return None

        ctype = (r.headers.get("Content-Type") or "").lower()

        if any(k in ctype for k in ["image/gif", "image/jpeg", "image/png", "image/webp", "video/mp4", "video/webm"]):
            raw_data = r.content
            if len(raw_data) < 500:
                return None
            if "gif" in ctype:
                ext = "gif"
            elif "png" in ctype:
                ext = "png"
            elif "webp" in ctype:
                ext = "webp"
            elif "mp4" in ctype:
                ext = "mp4"
            elif "webm" in ctype:
                ext = "webm"
            else:
                ext = "jpg"

            out_path = os.path.join(DOWNLOAD_DIR, f"{unique_id}_direct.{ext}")
            with open(out_path, "wb") as f:
                f.write(raw_data)
            return {"path": out_path, "title": "", "thumbnail": "", "ext": ext}

        html = r.text

        mp4_matches = (
            re.findall(r'https://v1\.pinimg\.com/videos/[^\s"\'<>]+\.mp4', html) +
            re.findall(r'https://media\.tenor\.com/[^\s"\'<>]+\.mp4', html) +
            re.findall(r'https://i\.imgur\.com/[^\s"\'<>]+\.mp4', html)
        )
        if mp4_matches:
            video_url = mp4_matches[0].replace("\\u002F", "/")
            vr = http_session.get(video_url, timeout=15)
            if vr.status_code == 200 and len(vr.content) > 2000:
                is_gif_host = any(h in url.lower() for h in ("tenor.com", "giphy.com", "imgur.com"))
                out_path = os.path.join(DOWNLOAD_DIR, f"{unique_id}_web.mp4")
                with open(out_path, "wb") as f:
                    f.write(vr.content)
                return {"path": out_path, "title": "", "thumbnail": "", "ext": "gif" if is_gif_host else "mp4"}

        gif_matches = (
            re.findall(r'https://media\d*\.giphy\.com/media/[^\s"\'<>]+\.gif', html) +
            re.findall(r'https://c\.tenor\.com/[^\s"\'<>]+\.gif', html) +
            re.findall(r'https://media\.tenor\.com/[^\s"\'<>]+\.gif', html)
        )
        if gif_matches:
            gif_url = gif_matches[0].replace("\\u002F", "/")
            gr = http_session.get(gif_url, timeout=15)
            if gr.status_code == 200 and len(gr.content) > 2000:
                out_path = os.path.join(DOWNLOAD_DIR, f"{unique_id}_anim.gif")
                with open(out_path, "wb") as f:
                    f.write(gr.content)
                return {"path": out_path, "title": "", "thumbnail": "", "ext": "gif"}

        og_video = (
            re.search(r'<meta\s+[^>]*property=["\']og:video(?::secure_url|:url)?["\'][^>]*content=["\']([^"\']+)["\']', html, re.I) or
            re.search(r'<meta\s+[^>]*content=["\']([^"\']+)["\'][^>]*property=["\']og:video(?::secure_url|:url)?["\']', html, re.I)
        )
        if og_video:
            v_url = og_video.group(1).replace("&amp;", "&")
            if v_url.startswith("http") and any(ext in v_url.lower() for ext in (".mp4", ".gif", ".webm")):
                vr = http_session.get(v_url, timeout=15)
                if vr.status_code == 200 and len(vr.content) > 4000:
                    is_gif = ".gif" in v_url.lower() or "tenor" in v_url.lower() or "giphy" in v_url.lower()
                    out_path = os.path.join(DOWNLOAD_DIR, f"{unique_id}_og.{'gif' if is_gif else 'mp4'}")
                    with open(out_path, "wb") as f:
                        f.write(vr.content)
                    return {"path": out_path, "title": "", "thumbnail": "", "ext": "gif" if is_gif else "mp4"}

        img_match = (
            re.search(r'https://i\.pinimg\.com/originals/[^\s"\'<>]+\.(?:jpg|png|gif|webp)', html) or
            re.search(r'<meta\s+[^>]*property=["\']og:image["\'][^>]*content=["\']([^"\']+)["\']', html, re.I) or
            re.search(r'<meta\s+[^>]*content=["\']([^"\']+)["\'][^>]*property=["\']og:image["\']', html, re.I) or
            re.search(r'<meta\s+[^>]*name=["\']twitter:image["\'][^>]*content=["\']([^"\']+)["\']', html, re.I)
        )
        if img_match:
            img_url = (img_match.group(1) if img_match.lastindex else img_match.group(0)).replace("&amp;", "&")
            ir = http_session.get(img_url, timeout=12)
            if ir.status_code == 200 and len(ir.content) > 2000:
                ct = (ir.headers.get("Content-Type") or "").lower()
                ext = img_url.split("?")[0].split(".")[-1].lower()
                if "gif" in ct or ext == "gif":
                    ext = "gif"
                elif ext not in ["jpg", "jpeg", "png", "gif", "webp"]:
                    ext = "jpg"
                out_path = os.path.join(DOWNLOAD_DIR, f"{unique_id}_img.{ext}")
                with open(out_path, "wb") as f:
                    f.write(ir.content)
                return {"path": out_path, "title": "", "thumbnail": "", "ext": ext}
    except Exception:
        traceback.print_exc()
    return None


def download_via_ytdlp(url, output_template):
    if "pinterest." in url:
        url = re.sub(r'https?://([a-z]{2}\.)?pinterest\.[a-z.]+/', 'https://www.pinterest.com/', url)

    ydl_opts = {
        'format': 'bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[height<=1080][ext=mp4]/bestvideo*+bestaudio/best',
        'outtmpl': output_template,
        'merge_output_format': 'mp4',
        'noplaylist': True,
        'quiet': True,
        'no_warnings': True,
        'noprogress': True,
        'ffmpeg_location': FFMPEG_PATH,
        'concurrent_fragment_downloads': 8,
        'buffersize': 1024 * 64,
        'socket_timeout': 15,
        'retries': 3,
        'http_headers': HEADERS,
        'geo_bypass': True,
        **_get_base_ytdlp_opts(),
    }

    with YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        if 'entries' in info and info['entries']:
            info = info['entries'][0]

        filename = ydl.prepare_filename(info)
        if not os.path.exists(filename):
            base, _ = os.path.splitext(filename)
            for ext_cand in [".mp4", ".mkv", ".webm", ".gif", ".jpg", ".png", ".webp", ".m4a", ".mp3"]:
                if os.path.exists(base + ext_cand):
                    filename = base + ext_cand
                    break

        actual_ext = os.path.splitext(filename)[1].lstrip('.').lower() or info.get("ext", "mp4")
        return {
            "path": filename,
            "title": info.get("title", ""),
            "thumbnail": info.get("thumbnail", ""),
            "ext": actual_ext,
            "duration": info.get("duration") or 0
        }


def detect_platform(url):
    u = url.lower()
    if "tiktok.com" in u:                      return "TikTok"
    if "instagram.com" in u:                   return "Instagram"
    if "pinterest" in u or "pin.it" in u:      return "Pinterest"
    if "soundcloud.com" in u or "snd.sc" in u: return "SoundCloud"
    if "youtube.com" in u or "youtu.be" in u:  return "YouTube"
    if "twitter.com" in u or "x.com" in u:     return "Twitter/X"
    if "tenor.com" in u:                       return "Tenor"
    if "giphy.com" in u:                       return "Giphy"
    if "imgur.com" in u:                       return "Imgur"
    if "reddit.com" in u or "redd.it" in u:    return "Reddit"
    if "vk.com" in u or "vkvideo.ru" in u:     return "VK"
    if "coub.com" in u:                        return "Coub"
    if "9gag.com" in u:                        return "9GAG"
    return "Источник"


SUPPORTED_DOMAINS = (
    "tiktok.com", "instagram.com", "pin.it",
    "soundcloud.com", "snd.sc", "youtube.com", "youtu.be", "twitter.com", "x.com",
    "tenor.com", "giphy.com", "gfycat.com", "imgur.com", "reddit.com", "redd.it",
    "vk.com", "vkvideo.ru", "coub.com", "9gag.com", "joyreactor.cc", "pikabu.ru",
    "twitch.tv", "dailymotion.com", "vimeo.com", "likee.video", "kwai.com",
    "threads.net", "bsky.app", "tumblr.com", "flickr.com", "deviantart.com",
    "artstation.com", "unsplash.com", "pexels.com",
)


def is_supported_url(url):
    url = unwrap_redirect_url(url)
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        path = (parsed.path or "").lower()
    except Exception:
        return False
    if not host:
        return False
    if "pinterest." in host:
        return True
    if any(path.endswith(ext) for ext in (".gif", ".mp4", ".webm", ".jpg", ".jpeg", ".png", ".webp")):
        return True
    return any(host == d or host.endswith("." + d) for d in SUPPORTED_DOMAINS)


def clean_title(title):
    if not title:
        return ""
    title = re.sub(r'(?i)pinterest\s+video\s*#?\s*\d+', '', title)
    title = re.sub(r'(?i)instagram\s+(reels?\s+)?video\s*#?\s*\d+', '', title)
    title = re.sub(r'(?i)tiktok\s+video\s*#?\s*\d+', '', title)
    title = re.sub(r'^\s*#?\d{10,}\s*$', '', title)
    return title.strip()


def make_shazam_markup(video_path):
    vid_id = hashlib.md5(video_path.encode()).hexdigest()[:16]
    shazam_video_cache[vid_id] = video_path
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton("🎵 Определить музыку", callback_data=f"shazam:{vid_id}"))
    return markup


@bot.callback_query_handler(func=lambda call: call.data.startswith("desc_copy:"))
def handle_desc_copy(call):
    user_id = call.from_user.id
    chat_id = call.message.chat.id
    is_group = call.message.chat.type != 'private'

    if is_group:
        last_time = desc_cooldown_cache.get((chat_id, user_id), 0)
        if time.time() - last_time < 300:
            remaining = int(300 - (time.time() - last_time))
            bot.answer_callback_query(call.id, f"❌ Подождите {remaining} сек. перед следующим запросом описания!", show_alert=True)
            return

    desc_id = call.data.split(":", 1)[1]
    data = desc_copy_cache.get(desc_id)

    if not data:
        bot.answer_callback_query(call.id, "❌ Описание устарело", show_alert=True)
        return

    text = data.get('text', '')
    if not text:
        bot.answer_callback_query(call.id, "❌ Описание пустое", show_alert=True)
        return

    if is_group:
        desc_cooldown_cache[(chat_id, user_id)] = time.time()

    bot.answer_callback_query(call.id, "✅ Отправляю описание...")
    try:
        bot.edit_message_reply_markup(chat_id, call.message.message_id, reply_markup=None)
    except Exception:
        pass

    reply_to_id = call.message.reply_to_message.message_id if call.message.reply_to_message else call.message.message_id
    if len(text) > 1000:
        file_name = f"desc_{desc_id}.txt"
        file_path = os.path.join(DOWNLOAD_DIR, file_name)
        try:
            with open(file_path, "w", encoding="utf-8") as f:
                f.write(text)
            with open(file_path, "rb") as f:
                bot.send_document(chat_id, f, visible_file_name="Описание.txt", reply_to_message_id=reply_to_id)
            os.remove(file_path)
        except Exception as e:
            print(f"[Desc File Error] {e}")
            bot.send_message(chat_id, f"{E_CROSS} Ошибка при отправке файла", parse_mode="HTML")
    else:
        try:
            bot.send_message(chat_id, f"📝 <b>Описание:</b>\n\n{text}", parse_mode="HTML", reply_to_message_id=reply_to_id)
        except Exception as e:
            print(f"[Desc Text Error] {e}")
            bot.send_message(chat_id, f"{E_CROSS} Ошибка при отправке текста", parse_mode="HTML")


def process_link_download(message, raw_url, auto_shazam=False):
    url = unwrap_redirect_url(raw_url)
    is_private = message.chat.type == 'private'
    if is_private and not check_user_subscription(message.from_user.id):
        send_subscription_required(message.chat.id, reply_to_message_id=message.message_id)
        return

    chat_id = message.chat.id
    requester_id = message.from_user.id if message.from_user else 0
    platform = detect_platform(url)

    if ("soundcloud.com" in url.lower() or "snd.sc" in url.lower()) and not auto_shazam:
        status_msg = safe_reply(message, f'{E_DL} <i>Скачиваю с SoundCloud...</i>', parse_mode="HTML")
        if not status_msg:
            return

        def sc_download():
            song_path = None
            try:
                dl_res = download_song_ytdlp(url)
                if not dl_res or not os.path.exists(dl_res['path']):
                    safe_edit(f"{E_CROSS} Не удалось скачать трек с SoundCloud", chat_id, status_msg.message_id, parse_mode="HTML")
                    return

                song_path = dl_res['path']
                safe_edit(f'{E_SEND} <i>Отправляю...</i>', chat_id, status_msg.message_id, parse_mode="HTML")
                send_downloaded_song(chat_id, message.message_id, dl_res)
                try:
                    bot.delete_message(chat_id, status_msg.message_id)
                except Exception:
                    pass
            except Exception as exc:
                safe_edit(f"{E_CROSS} {audio_reason(exc)}", chat_id, status_msg.message_id, parse_mode="HTML")
            finally:
                if song_path and os.path.exists(song_path):
                    try:
                        os.remove(song_path)
                    except Exception:
                        pass

        threading.Thread(target=sc_download, daemon=True).start()
        return

    status_msg = safe_reply(message, f'{E_DL} <i>Скачиваю с {platform}...</i>', parse_mode="HTML")
    if not status_msg:
        return

    unique_id = f"{chat_id}_{message.message_id}"
    out_tmpl = os.path.join(DOWNLOAD_DIR, f"{unique_id}.%(ext)s")
    file_path = None

    def process_url():
        nonlocal file_path
        try:
            if "tiktok.com" in url.lower():
                tt_res = download_tiktok_media(url, unique_id)
                if tt_res:
                    if tt_res["type"] == "photos":
                        paths = tt_res["paths"]
                        safe_edit(f'{E_SEND} <i>Отправляю...</i>', chat_id, status_msg.message_id, parse_mode="HTML")
                        clean_cap = clean_title(tt_res.get("title", ""))

                        sent_msg = None
                        if len(paths) == 1:
                            with open(paths[0], "rb") as ph:
                                sent_msg = bot.send_photo(chat_id, ph, reply_to_message_id=message.message_id, timeout=60)
                        else:
                            media_group = []
                            files_to_close = []
                            try:
                                for i, p in enumerate(paths[:10]):
                                    f_obj = open(p, "rb")
                                    files_to_close.append(f_obj)
                                    media_group.append(types.InputMediaPhoto(f_obj))
                                sent_msgs = bot.send_media_group(chat_id, media_group, reply_to_message_id=message.message_id, timeout=120)
                                if sent_msgs:
                                    sent_msg = sent_msgs[0]
                            finally:
                                for f_obj in files_to_close:
                                    try:
                                        f_obj.close()
                                    except Exception:
                                        pass

                        if clean_cap and sent_msg:
                            desc_id = hashlib.md5(f"{clean_cap}_{time.time()}".encode()).hexdigest()[:12]
                            desc_copy_cache[desc_id] = {'text': clean_cap}
                            markup = types.InlineKeyboardMarkup()
                            markup.add(types.InlineKeyboardButton("Да", callback_data=f"desc_copy:{desc_id}"))
                            bot.send_message(chat_id, f"{E_DESC} <b>Скопировать описание?</b>", parse_mode="HTML", reply_markup=markup, reply_to_message_id=sent_msg.message_id)

                        for p in paths:
                            try:
                                os.remove(p)
                            except Exception:
                                pass
                        try:
                            bot.delete_message(chat_id, status_msg.message_id)
                        except Exception:
                            pass
                        return

                    elif tt_res["type"] == "video":
                        tiktok_path = tt_res["path"]
                        if auto_shazam:
                            safe_edit(f"{E_SEARCH}", chat_id, status_msg.message_id, parse_mode="HTML")
                            recognize_and_show_options(message, status_msg, tiktok_path, delete_source=True, owner_id=requester_id)
                            return

                        safe_edit(f'{E_SEND} <i>Отправляю...</i>', chat_id, status_msg.message_id, parse_mode="HTML")
                        markup = make_shazam_markup(tiktok_path)
                        with open(tiktok_path, "rb") as video:
                            sent_msg = bot.send_video(chat_id, video, reply_markup=markup, reply_to_message_id=message.message_id, timeout=120)

                        clean_cap = clean_title(tt_res.get("title", ""))
                        if clean_cap and sent_msg:
                            desc_id = hashlib.md5(f"{clean_cap}_{time.time()}".encode()).hexdigest()[:12]
                            desc_copy_cache[desc_id] = {'text': clean_cap}
                            desc_markup = types.InlineKeyboardMarkup()
                            desc_markup.add(types.InlineKeyboardButton("Да", callback_data=f"desc_copy:{desc_id}"))
                            bot.send_message(chat_id, f"{E_DESC} <b>Скопировать описание?</b>", parse_mode="HTML", reply_markup=desc_markup, reply_to_message_id=sent_msg.message_id)

                        video_cache[unique_id] = tiktok_path
                        try:
                            bot.delete_message(chat_id, status_msg.message_id)
                        except Exception:
                            pass
                        return

            is_gif_or_img_site = any(d in url.lower() for d in ("tenor.com", "giphy.com", "imgur.com", ".gif", ".jpg", ".png", ".webp"))
            media_info = None

            if is_gif_or_img_site:
                media_info = download_universal_web_media(url, unique_id)

            if not media_info:
                try:
                    media_info = download_via_ytdlp(url, out_tmpl)
                except Exception:
                    media_info = download_universal_web_media(url, unique_id)

            if not media_info:
                media_info = download_universal_web_media(url, unique_id)

            if not media_info:
                safe_edit(f"{E_CROSS} Не получилось скачать материал по ссылке", chat_id, status_msg.message_id, parse_mode="HTML")
                return

            file_path = media_info["path"]
            thumb_url = media_info.get("thumbnail", "")

            if file_path and os.path.exists(file_path):
                if auto_shazam:
                    safe_edit(f"{E_SEARCH}", chat_id, status_msg.message_id, parse_mode="HTML")
                    recognize_and_show_options(message, status_msg, file_path, delete_source=True, owner_id=requester_id)
                    return

                ext = media_info["ext"].lower()
                clean = clean_title(media_info.get("title", ""))
                safe_edit(f'{E_SEND} <i>Отправляю...</i>', chat_id, status_msg.message_id, parse_mode="HTML")

                thumb_bytes = None
                if thumb_url:
                    try:
                        r = http_session.get(thumb_url, timeout=5)
                        if r.status_code == 200 and len(r.content) < 200 * 1024:
                            thumb_bytes = r.content
                    except Exception:
                        pass

                is_gif_host = any(h in url.lower() for h in ("tenor.com", "giphy.com", "gfycat.com"))

                sent_msg = None
                with open(file_path, "rb") as f:
                    if ext in ["jpg", "jpeg", "png", "webp"]:
                        sent_msg = bot.send_photo(chat_id, f, reply_to_message_id=message.message_id, timeout=60)
                    elif ext == "gif" or is_gif_host:
                        sent_msg = bot.send_animation(chat_id, f, reply_to_message_id=message.message_id, timeout=90)
                    elif ext in ["mp3", "m4a", "ogg", "wav", "flac"]:
                        sent_msg = bot.send_audio(
                            chat_id,
                            f,
                            title=clean or None,
                            caption=TRACK_CAPTION_HTML,
                            parse_mode="HTML",
                            thumbnail=thumb_bytes,
                            reply_to_message_id=message.message_id,
                            timeout=120
                        )
                        index_sent_audio(sent_msg)
                    elif ext in ["mp4", "mkv", "mov", "webm"]:
                        markup = make_shazam_markup(file_path)
                        sent_msg = bot.send_video(chat_id, f, reply_markup=markup, reply_to_message_id=message.message_id, timeout=120)
                    else:
                        sent_msg = bot.send_document(chat_id, f, visible_file_name=f"{clean or 'media'}.{ext}", reply_to_message_id=message.message_id, timeout=120)

                if clean and sent_msg and ext not in ["mp3", "m4a", "ogg", "wav", "flac"]:
                    desc_id = hashlib.md5(f"{clean}_{time.time()}".encode()).hexdigest()[:12]
                    desc_copy_cache[desc_id] = {'text': clean}
                    desc_markup = types.InlineKeyboardMarkup()
                    desc_markup.add(types.InlineKeyboardButton("Да", callback_data=f"desc_copy:{desc_id}"))
                    bot.send_message(chat_id, f"{E_DESC} <b>Скопировать описание?</b>", parse_mode="HTML", reply_markup=desc_markup, reply_to_message_id=sent_msg.message_id)

                try:
                    bot.delete_message(chat_id, status_msg.message_id)
                except Exception:
                    pass
            else:
                safe_edit(f"{E_CROSS} Не получилось скачать", chat_id, status_msg.message_id, parse_mode="HTML")

        except Exception:
            traceback.print_exc()
            safe_edit(f"{E_CROSS} Ошибка при скачивании по ссылке", chat_id, status_msg.message_id, parse_mode="HTML")
            if file_path and os.path.exists(file_path):
                try:
                    os.remove(file_path)
                except Exception:
                    pass

    threading.Thread(target=process_url, daemon=True).start()


@bot.message_handler(func=lambda m: m.text is not None)
def handle_all_text(message):
    if getattr(getattr(message, "via_bot", None), "id", None) == BOT_ID:
        return
    text = message.text.strip()
    if not addressed_to_us(text):
        return
    if message.chat.type != "private" and text.startswith("@") and text.split()[0].casefold() == "@" + bot.user.username.casefold():
        text = text.split(maxsplit=1)[1] if len(text.split(maxsplit=1)) > 1 else "/help"
        if text == "/help":
            return send_screen(message.chat.id, True)
        if not re.search(r"https?://", text) and not text.startswith("/"):
            text = "найди " + text
    if not text or text.startswith('/start') or text.startswith('/help') or text.startswith('/admin') or re.match(r'^/(?:q|quote)\b', text, re.I):
        return

    chat_id = message.chat.id
    is_private = message.chat.type == 'private'
    if is_private:
        save_user(message.from_user.id)
    save_storage_chat_id(chat_id)

    url_match = re.search(r'https?://\S+', text)
    has_search_prefix = bool(re.match(
        r'^/?(?:find|search|найти|найди|поиск|ищи|скачать|скачай|шазам|shazam|песня|трек|музыка|текст|слова)\b',
        text,
        flags=re.IGNORECASE
    ))

    download_cmd = re.match(r"^/?(?:download|скачай|скачать)(?:@\w+)?(?:\s|$)", text, re.I)
    if download_cmd and not url_match and message.reply_to_message:
        url_match = re.search(r"https?://\S+", message.reply_to_message.text or message.reply_to_message.caption or "")
    if download_cmd and not url_match and text.split()[0].split("@")[0].lower() == "/download":
        return safe_reply(message, "Пришли /download со ссылкой или ответь на сообщение со ссылкой.")
    if url_match:
        raw_url = url_match.group(0)
        clean_url = unwrap_redirect_url(raw_url)
        if not is_supported_url(clean_url) and not is_private and not has_search_prefix:
            return
        process_link_download(message, clean_url, auto_shazam=has_search_prefix and not download_cmd)
        return

    if re.match(r"^/shazam(?:@\w+)?$", text, re.I) and not message.reply_to_message:
        return safe_reply(message, "Ответь командой /shazam на видео, аудио или голосовое сообщение.")
    if has_search_prefix and message.reply_to_message:
        q_after_cmd = clean_search_query(text)
        if not q_after_cmd:
            if is_private and not check_user_subscription(message.from_user.id):
                send_subscription_required(chat_id, reply_to_message_id=message.message_id)
                return
            if extract_telegram_media_file_id(message.reply_to_message):
                handle_telegram_media_shazam(message, message.reply_to_message)
                return
            reply_text = message.reply_to_message.text or message.reply_to_message.caption or ""
            reply_url_match = re.search(r'https?://\S+', reply_text)
            if reply_url_match:
                process_link_download(message, unwrap_redirect_url(reply_url_match.group(0)), auto_shazam=True)
                return

    if has_search_prefix:
        if is_private and not check_user_subscription(message.from_user.id):
            send_subscription_required(chat_id, reply_to_message_id=message.message_id)
            return

        q_text = clean_search_query(text)
        if not q_text and message.reply_to_message and message.reply_to_message.text:
            q_text = message.reply_to_message.text.strip()
        if len(q_text) >= 2:
            show_track_selection(message, q_text, owner_id=message.from_user.id)
        return

    if not is_private and not text.startswith("/") and message.reply_to_message:
        sender = getattr(message.reply_to_message, "from_user", None)
        if sender and sender.id == BOT_ID and len(text) >= 2:
            return show_track_selection(message, text, owner_id=message.from_user.id)
    if is_private and not text.startswith('/'):
        if not check_user_subscription(message.from_user.id):
            send_subscription_required(chat_id, reply_to_message_id=message.message_id)
            return

        if len(text) >= 2:
            show_track_selection(message, text, owner_id=message.from_user.id)


INTRO_TEXT = (
    "Пришли ссылку на видео или фото, и я помогу его скачать.\n\n"
    "Напиши «найди» и название трека или ответь на видео командой /shazam, чтобы узнать песню. "
    "Для стикера ответь на сообщение командой /q.\n\n"
    "Работаю в группах и личных сообщениях."
)


def setup_intro():
    try:
        if not bot.get_my_description().description.strip():
            bot.set_my_description(description=INTRO_TEXT)
        print("[inline-audio-v14] groups=%s all_group_messages=%s" %
              (bot.user.can_join_groups, bot.user.can_read_all_group_messages))
    except Exception as exc:
        logging.warning("Telegram profile: %s", type(exc).__name__)


if __name__ == '__main__':
    print("Bot starting... [inline-audio-v14] banner=%s guide=%s" % tuple(os.path.isfile(os.path.join(ASSETS, name)) for name in ("banner.png", "guide.png")))
    print("[inline-audio-v14] open_tracks=%d" % len(OPEN_TRACKS))
    bot.telegram_request(bot.remove_webhook)
    setup_music_channel()
    threading.Thread(target=setup_intro, daemon=True).start()
    threading.Thread(target=monitor_groups, daemon=True).start()
    bot.infinity_polling(timeout=30, long_polling_timeout=20, allowed_updates=["message", "channel_post", "edited_channel_post", "callback_query", "my_chat_member", "inline_query"])