import asyncio
import json
import os
import re
import threading
import urllib.request
import urllib.error
from datetime import datetime, timezone, timedelta
from http.server import HTTPServer, BaseHTTPRequestHandler

# Android / Pydroid 3 DNS fix for MongoDB Atlas
try:
    import dns.resolver
    dns.resolver.default_resolver = dns.resolver.Resolver(configure=False)
    dns.resolver.default_resolver.nameservers = ["8.8.8.8", "8.8.4.4"]
except Exception:
    pass

# Pyrogram Event Loop Fix
loop = asyncio.new_event_loop()
asyncio.set_event_loop(loop)

from pymongo import MongoClient
import pyrogram.utils
from pyrogram import Client, filters, enums, idle
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton, Message, CallbackQuery
from pyrogram.errors import (
    FloodWait,
    UserAlreadyParticipant,
    SessionPasswordNeeded,
    PhoneCodeInvalid,
    PhoneCodeExpired,
    PasswordHashInvalid,
    PhoneNumberInvalid,
    ChannelInvalid,
    ChannelPrivate,
    ChatWriteForbidden,
    UserBannedInChannel,
    PeerIdInvalid,
)

# Fix Pyrogram Peer ID Invalid bug for new channels
pyrogram.utils.MIN_CHANNEL_ID = -1009999999999
pyrogram.utils.MIN_CHAT_ID = -999999999999

# ==========================================
#              CONFIGURATION
# ==========================================
API_ID = 32598458
API_HASH = "80a50d56d73c6e2a6d3174c7d9edadc3"

MAIN_BOT_TOKEN = "9098043967:AAG-XZheeOkDI2jhWp7zdb35CuGtZH7tN50"
HELPER_BOT_TOKEN = "9193761409:AAGUSUYN8LLpiupHglsBnaYmUh02xEySDJw"

LOG_CHANNEL_ID = -1005944561013
OWNER_IDS = [8798465416, 8686340235]  # Primary Owners (Cannot be removed)

MONGO_URI = os.getenv(
    "MONGO_URI",
    "mongodb+srv://Cricket_231:Rohit1616%40@zolmdho.mongodb.net/?appName=Cluster0"
)
# ==========================================

IST = timezone(timedelta(hours=5, minutes=30))
AD_PHOTO_PATH = "ad_photo.jpg"


# --- RENDER FAKE PORT / HEALTH CHECK SERVER ---
class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain")
        self.end_headers()
        self.wfile.write(b"Ads Bot is running smoothly.")

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, format, *args):
        pass


def start_health_server():
    port = int(os.getenv("PORT", 8080))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    print(f"Health server bound to port {port}")
    server.serve_forever()


def today_ist() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d")


# --- MONGODB SETUP ---
mongo_client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=10000)
db = mongo_client["ads_bot_db"]
config_col = db["bot_config"]

DEFAULT_DATA = {
    "_id": "main_config",
    "admins": list(OWNER_IDS),
    "sessions": [],
    "ad": {
        "text": None,
        "photo": None,
        "buttons": []
    },
    "interval": 300,
    "groups": [],
    "auto_reply": "Thank you for reaching out. We will respond shortly.",
    "is_running": False,
    "daily_stats": {
        "date": today_ist(),
        "sent": 0,
        "failed": 0,
        "floodwaits": 0,
        "joined": 0,
        "auto_replies": 0
    }
}


def load_data():
    doc = config_col.find_one({"_id": "main_config"})
    if not doc:
        doc = DEFAULT_DATA.copy()
        config_col.insert_one(doc)
    for k, v in DEFAULT_DATA.items():
        if k not in doc:
            doc[k] = v
    for oid in OWNER_IDS:
        if oid not in doc["admins"]:
            doc["admins"].append(oid)
    return doc


def _save_sync(payload: dict):
    try:
        config_col.update_one({"_id": "main_config"}, {"$set": payload}, upsert=True)
    except Exception as e:
        print(f"DB Save Error: {e}")


def save_data_bg():
    """Non-blocking background save so the bot never freezes."""
    snapshot = json.loads(json.dumps(data))
    asyncio.create_task(asyncio.to_thread(_save_sync, snapshot))


def check_daily_reset():
    today = today_ist()
    if data["daily_stats"].get("date") != today:
        data["daily_stats"] = {
            "date": today,
            "sent": 0,
            "failed": 0,
            "floodwaits": 0,
            "joined": 0,
            "auto_replies": 0
        }
        save_data_bg()


def inc_stat(key: str, amount: int = 1):
    check_daily_reset()
    data["daily_stats"][key] = data["daily_stats"].get(key, 0) + amount
    save_data_bg()


data = load_data()
check_daily_reset()

user_states = {}
login_temp = {}
active_userbots = []
ad_task = None
log_queue = asyncio.Queue()

# --- MAIN BOT INITIALIZE ---
main_bot = Client("main_bot", api_id=API_ID, api_hash=API_HASH, bot_token=MAIN_BOT_TOKEN)


# --- DIRECT BOT API HELPER (Colored Buttons + Non-Blocking Logs) ---
def _bot_api_sync(token: str, method: str, payload: dict):
    url = f"https://api.telegram.org/bot{token}/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        return {"ok": False, "description": err_body}
    except Exception as e:
        return {"ok": False, "description": str(e)}


async def bot_api(token: str, method: str, payload: dict):
    return await asyncio.to_thread(_bot_api_sync, token, method, payload)


async def send_ui(chat_id: int, text: str, keyboard: list = None):
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if keyboard:
        payload["reply_markup"] = {"inline_keyboard": keyboard}
    return await bot_api(MAIN_BOT_TOKEN, "sendMessage", payload)


async def edit_ui(chat_id: int, message_id: int, text: str, keyboard: list = None):
    payload = {"chat_id": chat_id, "message_id": message_id, "text": text, "parse_mode": "HTML"}
    if keyboard:
        payload["reply_markup"] = {"inline_keyboard": keyboard}
    return await bot_api(MAIN_BOT_TOKEN, "editMessageText", payload)


async def send_log(text: str):
    """Pushes log to background queue — instant return, zero lag."""
    await log_queue.put(text)


async def log_worker():
    """Dedicated background worker for Helper Bot logs."""
    while True:
        text = await log_queue.get()
        try:
            res = await bot_api(HELPER_BOT_TOKEN, "sendMessage", {
                "chat_id": LOG_CHANNEL_ID,
                "text": text,
                "parse_mode": "HTML"
            })
            if not res.get("ok"):
                print(f"Log Error: {res.get('description')}")
            await asyncio.sleep(0.4)
        except Exception as e:
            print(f"Log Worker Error: {e}")
        finally:
            log_queue.task_done()


# --- ADMIN FILTER ---
def is_admin(_, __, update):
    user_id = update.from_user.id if update.from_user else None
    return user_id in data["admins"] or user_id in OWNER_IDS


admin_only = filters.create(is_admin)


# --- COLORED INLINE KEYBOARDS ---
def btn(text: str, callback_data: str = None, url: str = None, style: str = None):
    b = {"text": text}
    if callback_data:
        b["callback_data"] = callback_data
    if url:
        b["url"] = url
    if style:
        b["style"] = style  # "primary" (Blue), "success" (Green), "danger" (Red)
    return b


def dashboard_text():
    check_daily_reset()
    status = "RUNNING" if data["is_running"] else "STOPPED"
    return (
        "<b>ADS BOT CONTROL PANEL</b>\n\n"
        f"<b>Active Accounts:</b> <code>{len(active_userbots)}</code>\n"
        f"<b>Target Groups:</b> <code>{len(data['groups'])}</code>\n"
        f"<b>Broadcast Delay:</b> <code>{data['interval']}s</code>\n"
        f"<b>Today Sent:</b> <code>{data['daily_stats']['sent']}</code>\n"
        f"<b>Status:</b> <code>{status}</code>"
    )


def main_menu_kb():
    run_btn = (
        btn("Stop Ads", callback_data="toggle_ads", style="danger")
        if data["is_running"]
        else btn("Run Ads", callback_data="toggle_ads", style="success")
    )
    return [
        [btn("Account Login", callback_data="login_menu", style="primary")],
        [
            btn("Set Ads", callback_data="set_ads"),
            btn(f"Delay ({data['interval']}s)", callback_data="set_delay")
        ],
        [run_btn],
        [
            btn("Join Groups", callback_data="join_groups"),
            btn("Auto Reply", callback_data="set_autoreply")
        ]
    ]


def login_menu_kb():
    return [
        [
            btn("String Session", callback_data="login_session", style="primary"),
            btn("Phone Number", callback_data="login_phone", style="primary")
        ],
        [btn("Back", callback_data="back_main")]
    ]


def set_ads_kb():
    ad = data["ad"]
    text_btn = (
        btn("Remove Text", callback_data="rm_text", style="danger")
        if ad["text"]
        else btn("Add Message", callback_data="add_text", style="primary")
    )
    media_btn = (
        btn("Remove Media", callback_data="rm_media", style="danger")
        if ad["photo"]
        else btn("Add Photo", callback_data="add_media", style="primary")
    )
    btn_btn = (
        btn("Remove Buttons", callback_data="rm_btns", style="danger")
        if ad["buttons"]
        else btn("Add Buttons", callback_data="add_btns", style="primary")
    )
    return [
        [text_btn],
        [media_btn],
        [btn_btn],
        [
            btn("Preview", callback_data="preview_ad"),
            btn("Save Ad", callback_data="save_ad", style="success")
        ],
        [btn("Back", callback_data="back_main")]
    ]


def back_kb(target="back_main"):
    return [[btn("Back", callback_data=target)]]


def build_ad_markup():
    if not data["ad"]["buttons"]:
        return None
    return InlineKeyboardMarkup([[InlineKeyboardButton(b[0], url=b[1])] for b in data["ad"]["buttons"]])


def format_ad_text(ad: dict, is_premium: bool) -> str:
    """
    Prepares ad text for direct sending:
    - Keeps Premium Emojis if account is Premium.
    - Strips <emoji> wrapper to normal fallback emoji if account is NOT Premium.
    - Appends any configured buttons as clickable HTML links.
    """
    text = ad.get("text") or ""
    if not is_premium and text:
        text = re.sub(r"<emoji[^>]*>(.*?)</emoji>", r"\1", text)

    buttons = ad.get("buttons") or []
    if buttons:
        links_block = "\n".join(f'<b><a href="{b[1]}">{b[0]}</a></b>' for b in buttons)
        text = f"{text}\n\n{links_block}" if text else links_block

    return text


async def ensure_ad_photo() -> str | None:
    """Ensures ad photo exists locally for direct userbot upload."""
    file_id = data["ad"].get("photo")
    if not file_id:
        return None
    if os.path.exists(AD_PHOTO_PATH):
        return AD_PHOTO_PATH
    try:
        return await main_bot.download_media(file_id, file_name=AD_PHOTO_PATH)
    except Exception as e:
        print(f"Photo download error: {e}")
        return None


async def cleanup_temp_login(uid: int):
    info = login_temp.pop(uid, None)
    if info and info.get("client"):
        try:
            await info["client"].disconnect()
        except Exception:
            pass


# --- COMMANDS: /start, /addadmin, /removeadmin, /report ---
@main_bot.on_message(filters.command("start") & admin_only)
async def start_cmd(client, message: Message):
    uid = message.from_user.id
    user_states.pop(uid, None)
    await cleanup_temp_login(uid)
    await send_ui(message.chat.id, dashboard_text(), main_menu_kb())


@main_bot.on_message(filters.command("addadmin") & admin_only)
async def add_admin_cmd(client, message: Message):
    parts = message.text.split()
    if len(parts) < 2 or not parts[1].isdigit():
        return await send_ui(
            message.chat.id,
            "<b>Usage:</b> <code>/addadmin 123456789</code>"
        )
    new_id = int(parts[1])
    if new_id in data["admins"]:
        return await send_ui(message.chat.id, f"<b>User <code>{new_id}</code> is already an admin.</b>")

    data["admins"].append(new_id)
    save_data_bg()
    await send_ui(message.chat.id, f"<b>Admin Added:</b> <code>{new_id}</code>")
    await send_log(f"<b>Admin Added:</b> <code>{new_id}</code> by <code>{message.from_user.id}</code>")


@main_bot.on_message(filters.command("removeadmin") & admin_only)
async def remove_admin_cmd(client, message: Message):
    parts = message.text.split()
    if len(parts) < 2 or not parts[1].isdigit():
        return await send_ui(
            message.chat.id,
            "<b>Usage:</b> <code>/removeadmin 123456789</code>"
        )
    rem_id = int(parts[1])
    if rem_id in OWNER_IDS:
        return await send_ui(message.chat.id, "<b>Cannot remove a Primary Owner.</b>")
    if rem_id not in data["admins"]:
        return await send_ui(message.chat.id, f"<b>User <code>{rem_id}</code> is not an admin.</b>")

    data["admins"].remove(rem_id)
    save_data_bg()
    await send_ui(message.chat.id, f"<b>Admin Removed:</b> <code>{rem_id}</code>")
    await send_log(f"<b>Admin Removed:</b> <code>{rem_id}</code> by <code>{message.from_user.id}</code>")


@main_bot.on_message(filters.command("report") & admin_only)
async def report_cmd(client, message: Message):
    check_daily_reset()
    s = data["daily_stats"]
    total_attempts = s["sent"] + s["failed"]
    success_rate = f"{(s['sent'] / total_attempts * 100):.1f}%" if total_attempts > 0 else "0%"
    status = "RUNNING" if data["is_running"] else "STOPPED"

    report_text = (
        f"<b>DAILY BROADCAST REPORT</b>\n"
        f"<b>Date (IST):</b> <code>{s['date']}</code>\n\n"
        f"<b>Ads Sent Today:</b> <code>{s['sent']}</code>\n"
        f"<b>Failed Sends:</b> <code>{s['failed']}</code>\n"
        f"<b>Success Rate:</b> <code>{success_rate}</code>\n"
        f"<b>FloodWaits Hit:</b> <code>{s['floodwaits']}</code>\n"
        f"<b>Groups Joined Today:</b> <code>{s['joined']}</code>\n"
        f"<b>Auto-Replies Sent:</b> <code>{s['auto_replies']}</code>\n\n"
        f"<b>Active Accounts:</b> <code>{len(active_userbots)}</code>\n"
        f"<b>Total Target Groups:</b> <code>{len(data['groups'])}</code>\n"
        f"<b>Total Admins:</b> <code>{len(data['admins'])}</code>\n"
        f"<b>Current Status:</b> <code>{status}</code>"
    )
    await send_ui(message.chat.id, report_text, back_kb("back_main"))


# --- CALLBACK HANDLER ---
@main_bot.on_callback_query(admin_only)
async def cb_handler(client, cb: CallbackQuery):
    uid = cb.from_user.id
    chat_id = cb.message.chat.id
    msg_id = cb.message.id
    action = cb.data

    try:
        await cb.answer()
    except Exception:
        pass

    if action == "back_main":
        user_states.pop(uid, None)
        await cleanup_temp_login(uid)
        await edit_ui(chat_id, msg_id, dashboard_text(), main_menu_kb())

    elif action == "login_menu":
        user_states.pop(uid, None)
        await cleanup_temp_login(uid)
        await edit_ui(
            chat_id, msg_id,
            "<b>ACCOUNT LOGIN</b>\n\nSelect your preferred login method below:",
            login_menu_kb()
        )

    elif action == "login_session":
        user_states[uid] = "WAITING_SESSION"
        await edit_ui(
            chat_id, msg_id,
            "<b>STRING SESSION LOGIN</b>\n\nSend your Pyrogram <b>String Session</b>:",
            back_kb("login_menu")
        )

    elif action == "login_phone":
        user_states[uid] = "WAITING_PHONE"
        await edit_ui(
            chat_id, msg_id,
            "<b>PHONE NUMBER LOGIN</b>\n\nSend the phone number with country code (e.g., <code>+919876543210</code>):",
            back_kb("login_menu")
        )

    elif action == "set_ads":
        user_states.pop(uid, None)
        await edit_ui(
            chat_id, msg_id,
            "<b>AD BUILDER</b>\n\nConfigure your advertisement content below:",
            set_ads_kb()
        )

    elif action == "add_text":
        user_states[uid] = "WAITING_AD_TEXT"
        await edit_ui(
            chat_id, msg_id,
            "<b>ADD MESSAGE</b>\n\nSend the ad text (Premium Emojis and formatting are supported):",
            back_kb("set_ads")
        )

    elif action == "rm_text":
        data["ad"]["text"] = None
        save_data_bg()
        await edit_ui(chat_id, msg_id, "<b>AD BUILDER</b>\n\nConfigure your advertisement content below:", set_ads_kb())

    elif action == "add_media":
        user_states[uid] = "WAITING_AD_MEDIA"
        await edit_ui(
            chat_id, msg_id,
            "<b>ADD PHOTO</b>\n\nSend the photo you want to attach to the ad:",
            back_kb("set_ads")
        )

    elif action == "rm_media":
        data["ad"]["photo"] = None
        if os.path.exists(AD_PHOTO_PATH):
            try:
                os.remove(AD_PHOTO_PATH)
            except Exception:
                pass
        save_data_bg()
        await edit_ui(chat_id, msg_id, "<b>AD BUILDER</b>\n\nConfigure your advertisement content below:", set_ads_kb())

    elif action == "add_btns":
        user_states[uid] = "WAITING_AD_BTNS"
        await edit_ui(
            chat_id, msg_id,
            "<b>ADD BUTTONS</b>\n\nSend links in the following format (one per line):\n<code>Button Name - https://example.com</code>",
            back_kb("set_ads")
        )

    elif action == "rm_btns":
        data["ad"]["buttons"] = []
        save_data_bg()
        await edit_ui(chat_id, msg_id, "<b>AD BUILDER</b>\n\nConfigure your advertisement content below:", set_ads_kb())

    elif action == "preview_ad":
        ad = data["ad"]
        if not ad["text"] and not ad["photo"]:
            return await send_ui(chat_id, "<b>Please add a message or photo first.</b>", set_ads_kb())
        preview_text = format_ad_text(ad, is_premium=True)
        if ad["photo"]:
            await client.send_photo(
                chat_id, ad["photo"], caption=preview_text,
                parse_mode=enums.ParseMode.HTML
            )
        else:
            await client.send_message(
                chat_id, preview_text,
                parse_mode=enums.ParseMode.HTML,
                disable_web_page_preview=True
            )

    elif action == "save_ad":
        ad = data["ad"]
        if not ad["text"] and not ad["photo"]:
            return await send_ui(chat_id, "<b>Please add a message or photo first.</b>", set_ads_kb())
        save_data_bg()
        await edit_ui(chat_id, msg_id, dashboard_text(), main_menu_kb())

    elif action == "set_delay":
        user_states[uid] = "WAITING_DELAY"
        await edit_ui(
            chat_id, msg_id,
            "<b>SET BROADCAST DELAY</b>\n\nSend the interval in seconds (e.g., <code>300</code> for 5 minutes):",
            back_kb("back_main")
        )

    elif action == "join_groups":
        user_states[uid] = "WAITING_GROUPS"
        await edit_ui(
            chat_id, msg_id,
            "<b>JOIN GROUPS</b>\n\nSend group invite links or usernames (space or newline separated):",
            back_kb("back_main")
        )

    elif action == "set_autoreply":
        user_states[uid] = "WAITING_AUTOREPLY"
        await edit_ui(
            chat_id, msg_id,
            f"<b>AUTO REPLY</b>\n\n<b>Current Message:</b>\n<code>{data['auto_reply']}</code>\n\nSend the new auto-reply message:",
            back_kb("back_main")
        )

    elif action == "toggle_ads":
        global ad_task
        if data["is_running"]:
            data["is_running"] = False
            if ad_task and not ad_task.done():
                ad_task.cancel()
            save_data_bg()
            await send_log("<b>BROADCAST STOPPED</b> by Admin.")
        else:
            if not active_userbots:
                return await send_ui(chat_id, "<b>Please login at least one account first.</b>", main_menu_kb())
            data["is_running"] = True
            save_data_bg()
            ad_task = asyncio.create_task(run_ads_loop())
            await send_log("<b>BROADCAST STARTED</b> by Admin.")
        await edit_ui(chat_id, msg_id, dashboard_text(), main_menu_kb())


# --- INPUT HANDLER ---
@main_bot.on_message(filters.private & admin_only & ~filters.command(["start", "addadmin", "removeadmin", "report"]))
async def input_handler(client, message: Message):
    uid = message.from_user.id
    chat_id = message.chat.id
    state = user_states.get(uid)
    if not state:
        return

    if state == "WAITING_SESSION":
        session_str = message.text.strip()
        try:
            ub = await start_userbot(session_str)
            if session_str not in data["sessions"]:
                data["sessions"].append(session_str)
                save_data_bg()
            prem_tag = "Premium" if getattr(ub.me, "is_premium", False) else "Normal"
            await send_ui(
                chat_id,
                f"<b>Login Successful</b>\nAccount <b>{ub.me.first_name}</b> ({prem_tag}) is now active.",
                main_menu_kb()
            )
            await send_log(f"<b>Account Logged In:</b> {ub.me.first_name} ({prem_tag} | <code>{ub.me.id}</code>)")
        except Exception as e:
            await send_ui(chat_id, f"<b>Login Failed:</b> <code>{e}</code>", main_menu_kb())
        user_states.pop(uid, None)

    elif state == "WAITING_PHONE":
        phone = message.text.strip().replace(" ", "")
        temp_client = Client(f"temp_{uid}", api_id=API_ID, api_hash=API_HASH, in_memory=True)
        try:
            await temp_client.connect()
            sent_code = await temp_client.send_code(phone)
            login_temp[uid] = {
                "client": temp_client,
                "phone": phone,
                "hash": sent_code.phone_code_hash
            }
            user_states[uid] = "WAITING_OTP"
            await send_ui(
                chat_id,
                "<b>OTP SENT</b>\n\nEnter the login code received on Telegram.\n"
                "<i>Tip: Add spaces between digits (e.g., <code>1 2 3 4 5</code>) so Telegram does not expire the code.</i>",
                back_kb("login_menu")
            )
        except PhoneNumberInvalid:
            await temp_client.disconnect()
            await send_ui(chat_id, "<b>Invalid Phone Number.</b> Please try again with country code.", back_kb("login_menu"))
        except Exception as e:
            await temp_client.disconnect()
            user_states.pop(uid, None)
            await send_ui(chat_id, f"<b>Error:</b> <code>{e}</code>", main_menu_kb())

    elif state == "WAITING_OTP":
        info = login_temp.get(uid)
        if not info:
            user_states.pop(uid, None)
            return
        otp = message.text.strip().replace(" ", "").replace("-", "")
        temp_client = info["client"]
        try:
            await temp_client.sign_in(info["phone"], info["hash"], otp)
            session_str = await temp_client.export_session_string()
            await cleanup_temp_login(uid)
            user_states.pop(uid, None)

            ub = await start_userbot(session_str)
            if session_str not in data["sessions"]:
                data["sessions"].append(session_str)
                save_data_bg()

            prem_tag = "Premium" if getattr(ub.me, "is_premium", False) else "Normal"
            await send_ui(
                chat_id,
                f"<b>Login Successful</b>\nAccount <b>{ub.me.first_name}</b> ({prem_tag}) is now active and saved.",
                main_menu_kb()
            )
            await send_log(f"<b>Account Logged In (Phone):</b> {ub.me.first_name} ({prem_tag} | <code>{ub.me.id}</code>)")

        except SessionPasswordNeeded:
            user_states[uid] = "WAITING_2FA"
            await send_ui(
                chat_id,
                "<b>2FA PASSWORD REQUIRED</b>\n\nSend your Two-Step Verification password:",
                back_kb("login_menu")
            )
        except (PhoneCodeInvalid, PhoneCodeExpired):
            await send_ui(chat_id, "<b>Invalid or Expired OTP.</b> Please enter the code again.", back_kb("login_menu"))
        except Exception as e:
            await cleanup_temp_login(uid)
            user_states.pop(uid, None)
            await send_ui(chat_id, f"<b>Login Failed:</b> <code>{e}</code>", main_menu_kb())

    elif state == "WAITING_2FA":
        info = login_temp.get(uid)
        if not info:
            user_states.pop(uid, None)
            return
        password = message.text.strip()
        temp_client = info["client"]
        try:
            await temp_client.check_password(password)
            session_str = await temp_client.export_session_string()
            await cleanup_temp_login(uid)
            user_states.pop(uid, None)

            ub = await start_userbot(session_str)
            if session_str not in data["sessions"]:
                data["sessions"].append(session_str)
                save_data_bg()

            prem_tag = "Premium" if getattr(ub.me, "is_premium", False) else "Normal"
            await send_ui(
                chat_id,
                f"<b>Login Successful</b>\nAccount <b>{ub.me.first_name}</b> ({prem_tag}) is now active and saved.",
                main_menu_kb()
            )
            await send_log(f"<b>Account Logged In (Phone + 2FA):</b> {ub.me.first_name} ({prem_tag} | <code>{ub.me.id}</code>)")

        except PasswordHashInvalid:
            await send_ui(chat_id, "<b>Incorrect Password.</b> Please try again.", back_kb("login_menu"))
        except Exception as e:
            await cleanup_temp_login(uid)
            user_states.pop(uid, None)
            await send_ui(chat_id, f"<b>Login Failed:</b> <code>{e}</code>", main_menu_kb())

    elif state == "WAITING_AD_TEXT":
        data["ad"]["text"] = message.text.html if message.text else ""
        save_data_bg()
        user_states.pop(uid, None)
        await send_ui(chat_id, "<b>Ad Message Updated</b>", set_ads_kb())

    elif state == "WAITING_AD_MEDIA":
        if message.photo:
            data["ad"]["photo"] = message.photo.file_id
            try:
                await message.download(file_name=AD_PHOTO_PATH)
            except Exception as e:
                print(f"Download error: {e}")
            save_data_bg()
            user_states.pop(uid, None)
            await send_ui(chat_id, "<b>Ad Photo Updated</b>", set_ads_kb())
        else:
            await send_ui(chat_id, "<b>Invalid Media.</b> Please send a photo.", back_kb("set_ads"))

    elif state == "WAITING_AD_BTNS":
        btns = []
        for line in message.text.splitlines():
            if "-" in line:
                name, url = line.split("-", 1)
                btns.append([name.strip(), url.strip()])
        data["ad"]["buttons"] = btns
        save_data_bg()
        user_states.pop(uid, None)
        await send_ui(chat_id, f"<b>{len(btns)} Link(s) Added</b>", set_ads_kb())

    elif state == "WAITING_DELAY":
        if message.text.isdigit():
            data["interval"] = int(message.text)
            save_data_bg()
            user_states.pop(uid, None)
            await send_ui(chat_id, f"<b>Delay Updated:</b> <code>{data['interval']}s</code>", main_menu_kb())
        else:
            await send_ui(chat_id, "<b>Invalid Input.</b> Please send a number in seconds.", back_kb("back_main"))

    elif state == "WAITING_AUTOREPLY":
        data["auto_reply"] = message.text
        save_data_bg()
        user_states.pop(uid, None)
        await send_ui(chat_id, "<b>Auto-Reply Updated</b>", main_menu_kb())

    elif state == "WAITING_GROUPS":
        links = [link.strip().rstrip(",") for link in message.text.split() if link.strip()]
        user_states.pop(uid, None)
        await send_ui(
            chat_id,
            f"<b>Joining {len(links)} group(s)...</b>\nProgress will be logged in the log channel.",
            main_menu_kb()
        )
        asyncio.create_task(auto_join_groups(links))


# --- USERBOT ENGINE & AUTO-REPLY ---
async def start_userbot(session_string: str):
    ub = Client(
        name=f"ub_{len(active_userbots)}",
        api_id=API_ID,
        api_hash=API_HASH,
        session_string=session_string,
        in_memory=True
    )

    @ub.on_message(filters.incoming & (filters.private | filters.reply))
    async def auto_reply_handler(c, msg: Message):
        if msg.from_user and msg.from_user.is_bot:
            return
        if msg.chat.type.name != "PRIVATE":
            if not (msg.reply_to_message and msg.reply_to_message.from_user and msg.reply_to_message.from_user.id == c.me.id):
                return
        if data["auto_reply"]:
            try:
                await msg.reply_text(data["auto_reply"])
                inc_stat("auto_replies")
            except Exception:
                pass

    await ub.start()
    try:
        async for _ in ub.get_dialogs():
            pass
    except Exception:
        pass
    active_userbots.append(ub)
    return ub


async def auto_join_groups(links: list):
    for raw_link in links:
        link = raw_link.strip().rstrip("/")
        if "t.me/" in link and "/+" not in link and "joinchat/" not in link:
            link = link.split("t.me/")[-1].split("?")[0].strip("/")

        for ub in list(active_userbots):
            try:
                chat = await asyncio.wait_for(ub.join_chat(link), timeout=20)
                if chat.id not in data["groups"]:
                    data["groups"].append(chat.id)
                    save_data_bg()
                inc_stat("joined")
                await send_log(f"<b>Joined Group:</b> {chat.title} (<code>{chat.id}</code>) via <b>{ub.me.first_name}</b>")
                await asyncio.sleep(5)
            except UserAlreadyParticipant:
                try:
                    chat = await asyncio.wait_for(ub.get_chat(link), timeout=15)
                    if chat.id not in data["groups"]:
                        data["groups"].append(chat.id)
                        save_data_bg()
                except Exception:
                    pass
            except FloodWait as e:
                inc_stat("floodwaits")
                await asyncio.sleep(min(e.value, 60))
            except Exception as e:
                await send_log(f"<b>Join Failed</b> (<code>{raw_link}</code>): <code>{e}</code>")


# --- DIRECT COPY-PASTE ADS BROADCAST LOOP ---
async def send_ad_via_account(ub: Client, group_id: int, ad: dict, photo_path: str | None):
    is_prem = bool(getattr(ub.me, "is_premium", False))
    ad_text = format_ad_text(ad, is_premium=is_prem)

    try:
        if photo_path and os.path.exists(photo_path):
            await asyncio.wait_for(
                ub.send_photo(
                    chat_id=group_id,
                    photo=photo_path,
                    caption=ad_text,
                    parse_mode=enums.ParseMode.HTML
                ),
                timeout=25
            )
        elif ad_text:
            await asyncio.wait_for(
                ub.send_message(
                    chat_id=group_id,
                    text=ad_text,
                    parse_mode=enums.ParseMode.HTML,
                    disable_web_page_preview=True
                ),
                timeout=20
            )
        else:
            return

        inc_stat("sent")
        await send_log(f"<b>Ad Sent:</b> <code>{group_id}</code> via <b>{ub.me.first_name}</b>")
    except FloodWait as e:
        inc_stat("floodwaits")
        await send_log(f"<b>FloodWait:</b> <code>{e.value}s</code> on <b>{ub.me.first_name}</b>")
        await asyncio.sleep(min(e.value, 60))
    except (ChannelPrivate, ChatWriteForbidden, UserBannedInChannel, PeerIdInvalid, ChannelInvalid) as e:
        inc_stat("failed")
        if group_id in data["groups"]:
            data["groups"].remove(group_id)
            save_data_bg()
        await send_log(f"<b>Removed Dead Group:</b> <code>{group_id}</code> (<code>{e}</code>)")
    except Exception as e:
        inc_stat("failed")
        await send_log(f"<b>Broadcast Error</b> (<code>{group_id}</code>): <code>{e}</code>")


async def run_ads_loop():
    while data["is_running"]:
        try:
            ad = data["ad"]
            photo_path = await ensure_ad_photo()
            for group_id in list(data["groups"]):
                if not data["is_running"]:
                    break
                for ub in list(active_userbots):
                    if not data["is_running"]:
                        break
                    await send_ad_via_account(ub, group_id, ad, photo_path)
                    await asyncio.sleep(2.5)
            await asyncio.sleep(max(data["interval"], 10))
        except asyncio.CancelledError:
            break
        except Exception as e:
            print(f"Loop Error: {e}")
            await asyncio.sleep(5)


# --- MAIN RUNNER ---
async def main():
    print("Starting Main Bot...")
    asyncio.create_task(log_worker())
    await main_bot.start()

    me = await main_bot.get_me()
    print(f"Main Bot Started: @{me.username}")

    # Re-download ad photo on startup if needed
    await ensure_ad_photo()

    for sess in list(data["sessions"]):
        try:
            await start_userbot(sess)
        except Exception as e:
            print(f"Session start error: {e}")

    if data.get("is_running") and active_userbots:
        global ad_task
        ad_task = asyncio.create_task(run_ads_loop())

    await send_log("<b>Ads Bot Started Successfully.</b>")
    print("Ads Bot is running smoothly...")
    await idle()

    await main_bot.stop()


if __name__ == "__main__":
    threading.Thread(target=start_health_server, daemon=True).start()
    loop.run_until_complete(main())
