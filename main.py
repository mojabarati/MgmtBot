import json
import telebot
import requests
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from telebot import types
import os
from dotenv import load_dotenv, find_dotenv

load_dotenv(find_dotenv())

API_KEY = os.getenv("API_KEY")
LATEST_RONAGH_FILE_ID_1 = os.getenv("LATEST_RONAGH_FILE_ID_1")
LATEST_RONAGH_FILE_ID_2 = os.getenv("LATEST_RONAGH_FILE_ID_2")

# چک اجباری بودن متغیرها
missing = [k for k, v in {
    "API_KEY": API_KEY,
    "LATEST_RONAGH_FILE_ID_1": LATEST_RONAGH_FILE_ID_1,
    "LATEST_RONAGH_FILE_ID_2": LATEST_RONAGH_FILE_ID_2,
}.items() if not v]
if missing:
    raise RuntimeError(f"Environment variables missing: {', '.join(missing)}")

bot = telebot.TeleBot(API_KEY)
BASE_URL = os.getenv("BASE_URL")
INIT_URL = f"{BASE_URL}/v1/auth/init"  # send OTP
CRED_URL = f"{BASE_URL}/v1/auth/credential"  # verify OTP
# VENDOR_CREATE_URL برای ساخت وندور جدید
# VENDOR_DELETE_URL برای حذف وندور (دمو)
# RESOLVE_USER_URL برای شناسایی کاربر بر اساس شماره موبایل
# STAFFS_URL برای ساخت staff جدید (مدیر وندور)
VENDOR_CREATE_URL = f"{BASE_URL}/v1/stores"
RESOLVE_USER_URL = f"{BASE_URL}/v1/users/resolve"
STAFFS_URL = f"{BASE_URL}/v1/staffs"

# states[chat_id] = {
#   "phone": str|None,
#   "stage": one of:
#       "menu"|"awaiting_code"|
#       "vendor_menu"|
#       "awaiting_vendor_create_name"|"awaiting_vendor_create_slug"|"awaiting_vendor_delete_id"|
#       "owner_menu"|"awaiting_owner_phone"|"owner_resolved"|
#       "owner_confirm_connect"|"awaiting_owner_name"|"finish",
#   "token": str|None,
#   "tmp_vendor_title": str|None,
#   "last_vendor_id": str|None,
#   "owner_phone": str|None,
#   "owner_user_id": str|None,
#   "owner_roles": list|None
# }
states = {}

USERS = json.loads(os.getenv("USERS", "{}"))


# ---------- Keyboards
def kb_main():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.add(types.KeyboardButton("🔙"))
    for name in USERS.keys():
        kb.add(types.KeyboardButton(name))
    return kb


def kb_back_only():
    return types.ReplyKeyboardMarkup(resize_keyboard=True).add(types.KeyboardButton("🔙"))


def kb_vendor_menu():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.add(types.KeyboardButton("ساخت وندور"), types.KeyboardButton("حذف وندور"))
    kb.add(types.KeyboardButton("دریافت آخرین نسخه رونق"))
    kb.add(types.KeyboardButton("🔙"))
    return kb


def kb_owner_menu():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.add(types.KeyboardButton("تعریف اطلاعات مدیر"))
    kb.add(types.KeyboardButton("🔙"))
    return kb


def kb_yes_no():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.add(types.KeyboardButton("بله"), types.KeyboardButton("خیر"))
    return kb


def kb_finish():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.add(types.KeyboardButton("پایان"))
    return kb


# ---------- Navigation helpers
def go_initial(chat_id):
    states.pop(chat_id, None)
    bot.send_message(chat_id, "🔄 به حالت اولیه برگشتید. برای شروع دوباره /start را بزنید.",
                     reply_markup=types.ReplyKeyboardRemove())


def go_menu(chat_id):
    st = states.get(chat_id, {})
    states[chat_id] = {
        "phone": None, "stage": "menu", "token": st.get("token"),
        "tmp_vendor_title": None, "last_vendor_id": st.get("last_vendor_id"),
        "owner_phone": None, "owner_user_id": None, "owner_roles": None
    }
    bot.send_message(chat_id, "یکی از موارد زیر را انتخاب کنید:", reply_markup=kb_main())


def go_vendor_menu(chat_id):
    st = states.get(chat_id, {})
    states[chat_id] = {
        "phone": None, "stage": "vendor_menu", "token": st.get("token"),
        "tmp_vendor_title": None, "last_vendor_id": st.get("last_vendor_id"),
        "owner_phone": None, "owner_user_id": None, "owner_roles": None
    }
    bot.send_message(chat_id, "منوی مدیریت وندور:", reply_markup=kb_vendor_menu())


def go_owner_menu(chat_id):
    st = states.get(chat_id, {})
    states[chat_id] = {**st, "stage": "owner_menu"}
    bot.send_message(chat_id, "منوی اطلاعات مدیر:", reply_markup=kb_owner_menu())


# ---------- Utils
def get_server_date_iso() -> str:
    """
    تاریخ روز را از سرور (هدر Date) می‌گیرد و به YYYY-MM-DD (UTC) تبدیل می‌کند.
    اگر در دسترس نبود، از تاریخ سیستم استفاده می‌کنیم.
    """
    try:
        resp = requests.head(BASE_URL, timeout=5)
        date_hdr = resp.headers.get("Date")
        if date_hdr:
            dt = parsedate_to_datetime(date_hdr).astimezone(timezone.utc)
            return dt.strftime("%Y-%m-%d")
    except Exception:
        pass
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def is_valid_slug(slug: str) -> bool:
    return re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug) is not None


def normalize_phone(raw: str) -> tuple[bool, str | None]:
    s = raw.strip()
    if " " in s:
        return False, None
    if len(s) == 10 and s.isdigit() and s.startswith("9"):
        return True, "+98" + s
    if len(s) == 11 and s.isdigit() and s.startswith("09"):
        return True, "+98" + s[1:]
    if len(s) == 13 and s.startswith("+989") and s[1:].isdigit():
        return True, s
    return False, None


# ---------- Auth APIs
def send_otp(phone, chat_id):
    try:
        r = requests.post(INIT_URL, json={"phone": phone, "channel": "SMS"},
                          headers={"Accept": "application/json", "Content-Type": "application/json"}, timeout=10)
        if 200 <= r.status_code < 300:
            states[chat_id] = {"phone": phone, "stage": "awaiting_code", "token": None,
                               "tmp_vendor_title": None, "last_vendor_id": None,
                               "owner_phone": None, "owner_user_id": None, "owner_roles": None}
            bot.send_message(chat_id, "✅ کد ارسال شد. لطفاً کد دریافتی را تایپ کنید.", reply_markup=kb_back_only())
        elif 400 <= r.status_code < 500:
            go_menu(chat_id)
            bot.send_message(chat_id, "⚠️ درخواست اشتباه بود. دوباره از دکمه‌ها انتخاب کنید.", reply_markup=kb_main())
        else:
            go_menu(chat_id)
            bot.send_message(chat_id, "❌ مشکل سرور/شبکه. بعداً تلاش کنید.", reply_markup=kb_main())
    except requests.RequestException:
        go_menu(chat_id)
        bot.send_message(chat_id, "❌ خطای شبکه. دوباره تلاش کنید.", reply_markup=kb_main())


def verify_code(phone, code, chat_id):
    try:
        r = requests.post(CRED_URL, json={"phone": phone, "code": code},
                          headers={"Accept": "application/json", "Content-Type": "application/json"}, timeout=10)
        if 200 <= r.status_code < 300:
            token = None
            try:
                token = r.json().get("token")
            except Exception:
                pass
            states[chat_id] = {"phone": None, "stage": "vendor_menu", "token": token,
                               "tmp_vendor_title": None, "last_vendor_id": None,
                               "owner_phone": None, "owner_user_id": None, "owner_roles": None}
            bot.send_message(chat_id, "✅ موفقیت‌آمیز بود؛ شما تأیید شدید.", reply_markup=kb_vendor_menu())
        elif 400 <= r.status_code < 500:
            st = states.get(chat_id, {})
            states[chat_id] = {"phone": st.get("phone"), "stage": "awaiting_code", "token": None,
                               "tmp_vendor_title": None, "last_vendor_id": None,
                               "owner_phone": None, "owner_user_id": None, "owner_roles": None}
            bot.send_message(chat_id, "⚠️ کد نادرست است. دوباره کد را وارد کنید یا «🔙» را بزنید.",
                             reply_markup=kb_back_only())
        else:
            bot.send_message(chat_id, "❌ مشکل سمت سرور. کمی بعد دوباره تلاش کنید یا «🔙» را بزنید.")
    except requests.RequestException:
        bot.send_message(chat_id, "❌ خطای شبکه/درخواست. دوباره تلاش کنید یا «🔙» را بزنید.")


# ---------- Vendor: Create flow
def vendor_create_begin(message):
    chat_id = message.chat.id
    st = states.get(chat_id, {})
    if not st.get("token"):
        bot.send_message(chat_id, "⚠️ ابتدا باید وارد شوید (OTP).", reply_markup=kb_main())
        go_menu(chat_id)
        return
    states[chat_id] = {**st, "stage": "awaiting_vendor_create_name", "tmp_vendor_title": None}
    bot.send_message(chat_id, "🆕 نام وندور را تایپ کنید:", reply_markup=kb_back_only())


def vendor_create_name_input(message):
    chat_id = message.chat.id
    st = states.get(chat_id, {})
    if st.get("stage") != "awaiting_vendor_create_name":
        return
    title = message.text.strip()
    states[chat_id] = {**st, "stage": "awaiting_vendor_create_slug", "tmp_vendor_title": title}
    bot.send_message(chat_id,
                     "لطفاً slug را هم بنویسید (فقط حروف کوچک انگلیسی/عدد و خط تیره، بدون فاصله، و با - تمام نشود).",
                     reply_markup=kb_back_only())


def vendor_create_slug_input(message):
    chat_id = message.chat.id
    st = states.get(chat_id, {})
    if st.get("stage") != "awaiting_vendor_create_slug":
        return
    slug = message.text.strip()
    title = st.get("tmp_vendor_title", "").strip()
    token = st.get("token")

    if not is_valid_slug(slug):
        bot.send_message(chat_id, "slug باید با حروف کوچک انگلیسی باشد و با و با - تمام نشود و بدون فاصله باشد",
                         reply_markup=kb_back_only())
        return

    headers = {"Accept": "application/json", "Content-Type": "application/json",
               "Authorization": f"Bearer {token}" if token else ""}
    payload = {"slug": slug, "title": title}

    try:
        r = requests.post(VENDOR_CREATE_URL, headers=headers, json=payload, timeout=10)
        status = r.status_code

        if 200 <= status < 300:
            vendor_id = None
            try:
                vendor_id = r.json().get("id")
            except Exception:
                pass
            states[chat_id] = {**st, "stage": "owner_menu", "tmp_vendor_title": None, "last_vendor_id": vendor_id}
            bot.send_message(chat_id, "✅ وندور با موفقیت ایجاد شد.", reply_markup=kb_owner_menu())
            if vendor_id is not None:
                bot.send_message(chat_id, f"ID: {vendor_id}")


        elif status == 400:
            bot.send_message(chat_id, "slug باید با حروف کوچک انگلیسی باشد و با و با - تمام نشود و بدون فاصله باشد",
                             reply_markup=kb_back_only())


        elif status == 409:
            bot.send_message(chat_id, "این وندور قبلا ثبت شده است و امکان ثبت دوباره آن وجود ندارد.",
                             reply_markup=kb_vendor_menu())
            states[chat_id] = {**st, "stage": "vendor_menu", "tmp_vendor_title": None}


        elif 400 <= status < 500:
            bot.send_message(chat_id, "خطایی صورت گرفته است لطفا دوباره تلاش کنید", reply_markup=kb_vendor_menu())
            states[chat_id] = {**st, "stage": "vendor_menu", "tmp_vendor_title": None}


        elif 500 <= status < 600:
            bot.send_message(chat_id, "❌ خطای سرور در ساخت وندور. بعداً تلاش کنید.", reply_markup=kb_vendor_menu())
            states[chat_id] = {**st, "stage": "vendor_menu", "tmp_vendor_title": None}


        else:
            bot.send_message(chat_id, "ℹ️ پاسخ غیرمنتظره در ساخت وندور.", reply_markup=kb_vendor_menu())
            states[chat_id] = {**st, "stage": "vendor_menu", "tmp_vendor_title": None}


    except requests.RequestException:
        bot.send_message(chat_id, "❌ خطای شبکه در ساخت وندور. دوباره تلاش کنید.", reply_markup=kb_vendor_menu())
        states[chat_id] = {**st, "stage": "vendor_menu", "tmp_vendor_title": None}


# ---------- Owner: Define manager info
def owner_define_begin(message):
    chat_id = message.chat.id
    st = states.get(chat_id, {})
    if st.get("stage") != "owner_menu":
        return
    states[chat_id] = {**st, "stage": "awaiting_owner_phone"}
    bot.send_message(chat_id, "📱 لطفاً شماره موبایل مدیر را وارد کنید:", reply_markup=kb_back_only())


def resolve_user(phone_norm: str, chat_id: int, token: str | None):
    headers = {"Accept": "application/json", "Content-Type": "application/json",
               "Authorization": f"Bearer {token}" if token else ""}
    try:
        r = requests.post(RESOLVE_USER_URL, headers=headers, json={"phone": phone_norm}, timeout=10)
        status = r.status_code

        if 200 <= status < 300:
            user_id = None
            roles = []
            try:
                j = r.json()
                user_id = j.get("id")
                roles = j.get("roles") or []
            except Exception:
                pass

            if roles and "ADMIN" in roles:
                msg = "ℹ️ این یوزر در سیستم به عنوان «مدیر» از قبل وجود دارد."
            elif not roles:
                msg = f"✅ یوزر ایجاد شد.\nID: {user_id}" if user_id else "✅ یوزر ایجاد شد."
            else:
                msg = "✅ یوزر به‌درستی ایجاد/شناسایی شد."

            bot.send_message(chat_id, f"{msg}\n\nآیا می‌خواهی این شماره را به وندور وصل کنم؟", reply_markup=kb_yes_no())

            st = states.get(chat_id, {})
            states[chat_id] = {**st, "stage": "owner_resolved",
                               "owner_user_id": user_id, "owner_roles": roles}


        elif 400 <= status < 500:
            bot.send_message(chat_id, "⚠️ خطایی پیش آمده دوباره تلاش کنید.\nلطفاً شماره موبایل را دوباره وارد کنید:",
                             reply_markup=kb_back_only())
            st = states.get(chat_id, {})
            states[chat_id] = {**st, "stage": "awaiting_owner_phone"}


        elif 500 <= status < 600:
            bot.send_message(chat_id, "❌ سرور در دسترس نیست؛ با مدیر سیستم تماس بگیرید.",
                             reply_markup=kb_owner_menu())
            go_owner_menu(chat_id)


        else:
            bot.send_message(chat_id, "ℹ️ پاسخ غیرمنتظره از سرویس دریافت شد.",
                             reply_markup=kb_owner_menu())
            go_owner_menu(chat_id)


    except requests.RequestException:
        bot.send_message(chat_id, "❌ خطای شبکه؛ بعداً دوباره تلاش کنید.",
                         reply_markup=kb_owner_menu())
        go_owner_menu(chat_id)


def owner_phone_input(message):
    chat_id = message.chat.id
    st = states.get(chat_id, {})
    if st.get("stage") != "awaiting_owner_phone":
        return
    ok, normalized = normalize_phone(message.text)
    if not ok:
        bot.send_message(chat_id, "❌ شماره موبایل با فرمت درست وارد نشده. لطفاً دوباره شماره موبایل را وارد کنید.",
                         reply_markup=kb_back_only())
        return
    states[chat_id] = {**st, "owner_phone": normalized}
    resolve_user(normalized, chat_id, st.get("token"))


def owner_yes_no_router(message):
    """مرحله اول: بعد از resolve (owner_resolved)"""
    chat_id = message.chat.id
    st = states.get(chat_id, {})
    if st.get("stage") != "owner_resolved":
        return

    if message.text == "خیر":
        go_vendor_menu(chat_id)
        return

    if message.text == "بله":
        # نمایش تایید نهایی: phone + vendor_id
        phone = st.get("owner_phone")
        vid = st.get("last_vendor_id")
        bot.send_message(chat_id,
                         f"شماره: {phone}\nVendor ID: {vid}\n\nتأیید می‌کنی؟",
                         reply_markup=kb_yes_no()
                         )
        states[chat_id] = {**st, "stage": "owner_confirm_connect"}


def owner_confirm_router(message):
    """مرحله دوم: تایید اتصال با نمایش phone و vendor_id"""
    chat_id = message.chat.id
    st = states.get(chat_id, {})
    if st.get("stage") != "owner_confirm_connect":
        return

    if message.text == "خیر":
        go_vendor_menu(chat_id)
        return

    if message.text == "بله":
        # درخواست نام مدیر
        states[chat_id] = {**st, "stage": "awaiting_owner_name"}
        bot.send_message(chat_id, "لطفاً نام مدیر وندور را وارد کنید:", reply_markup=kb_back_only())


def create_staff(title: str, chat_id: int):
    """POST /v1/staffs با داده‌های لازم"""
    st = states.get(chat_id, {})
    token = st.get("token")
    vendor_id = st.get("last_vendor_id")
    user_id = st.get("owner_user_id")

    started_at = get_server_date_iso()

    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}" if token else ""
    }
    payload = {
        "title": title,
        "roles": ["OWNER"],
        "startedAt": started_at,
        "store": {"id": vendor_id},
        "user": {"id": user_id}
    }

    try:
        r = requests.post(STAFFS_URL, headers=headers, json=payload, timeout=10)
        status = r.status_code

        if 200 <= status < 300:
            staff_id = None
            try:
                staff_id = r.json().get("id")
            except Exception:
                pass
            msg = "✅ عملیات با موفقیت انجام شد."
            if staff_id:
                msg += f"\nID: {staff_id}"
            bot.send_message(chat_id, msg, reply_markup=kb_finish())
            states[chat_id] = {**st, "stage": "finish"}


        elif 400 <= status < 500:
            bot.send_message(chat_id, "⚠️ اطلاعات صحیح نمی‌باشد با مدیر سیستم تماس بگیرید.", reply_markup=kb_finish())
            states[chat_id] = {**st, "stage": "finish"}


        elif 500 <= status < 600:
            bot.send_message(chat_id, "❌ با مدیر سیستم تماس بگیرید.", reply_markup=kb_finish())
            states[chat_id] = {**st, "stage": "finish"}


        else:
            bot.send_message(chat_id, "ℹ️ پاسخ غیرمنتظره از سرویس.", reply_markup=kb_finish())
            states[chat_id] = {**st, "stage": "finish"}


    except requests.RequestException:
        bot.send_message(chat_id, "❌ خطای شبکهلهف؛ بعداً تلاش کنید.", reply_markup=kb_finish())
        states[chat_id] = {**st, "stage": "finish"}


def owner_name_input(message):
    """دریافت نام مدیر و ارسال به /v1/staffs"""
    chat_id = message.chat.id
    st = states.get(chat_id, {})
    if st.get("stage") != "awaiting_owner_name":
        return
    title = message.text.strip()
    if not title:
        bot.send_message(chat_id, "نام معتبر نیست. دوباره نام مدیر را وارد کنید.", reply_markup=kb_back_only())
        return
    create_staff(title, chat_id)


# ---------- Vendor: Delete (دمو)
def vendor_delete_begin(message):
    chat_id = message.chat.id
    st = states.get(chat_id, {})
    if not st.get("token"):
        bot.send_message(chat_id, "⚠️ ابتدا باید وارد شوید (OTP).", reply_markup=kb_main())
        go_menu(chat_id)
        return
    states[chat_id] = {**st, "stage": "awaiting_vendor_delete_id"}
    bot.send_message(chat_id, "🗑 شناسه وندور را تایپ کنید برای حذف. (یا «🔙» برای برگشت)", reply_markup=kb_back_only())


def vendor_delete_input_handler(message):
    st = states.get(message.chat.id)
    if not st or st.get("stage") != "awaiting_vendor_delete_id":
        return
    bot.send_message(message.chat.id, "🧪 (دمو) حذف وندور انجام شد.", reply_markup=kb_vendor_menu())
    states[message.chat.id] = {"phone": None, "stage": "vendor_menu", "token": st.get("token"),
                               "tmp_vendor_title": None, "last_vendor_id": st.get("last_vendor_id"),
                               "owner_phone": None, "owner_user_id": None, "owner_roles": None}


# ---------- Basic handlers
def start_handler(message):
    go_menu(message.chat.id)


def pick_user_handler(message):
    if message.text in USERS:
        send_otp(USERS[message.text], message.chat.id)


def back_handler(message):
    chat_id = message.chat.id
    st = states.get(chat_id)
    stage = st.get("stage") if st else None

    if stage in ("awaiting_vendor_create_name", "awaiting_vendor_create_slug", "awaiting_vendor_delete_id"):
        go_vendor_menu(chat_id)
    elif stage == "awaiting_code":
        go_menu(chat_id)
    elif stage in ("owner_menu", "awaiting_owner_phone", "owner_resolved", "owner_confirm_connect",
                   "awaiting_owner_name"):
        # در همهٔ مراحل owner → برگشت به منوی سه‌گزینه‌ای وندور
        go_vendor_menu(chat_id)
    elif stage == "finish":
        go_initial(chat_id)
    else:
        go_initial(chat_id)


def code_input_handler(message):
    st = states.get(message.chat.id)
    if st and st.get("stage") == "awaiting_code":
        code = message.text.strip()
        phone = st.get("phone")
        if phone:
            verify_code(phone, code, message.chat.id)


def vendor_menu_router(message):
    st = states.get(message.chat.id)
    if not st or st.get("stage") != "vendor_menu":
        return

    txt = message.text
    if txt == "ساخت وندور":
        vendor_create_begin(message)
    elif txt == "حذف وندور":
        vendor_delete_begin(message)
    elif txt == "تعریف اطلاعات مدیر":
        # این گزینه بعد از ساخت موفق وندور در owner_menu است
        pass
    elif txt == "دریافت آخرین نسخه رونق":  # 🆕 ارسال دو فایل قابل فوروارد
        try:
            bot.send_document(message.chat.id, LATEST_RONAGH_FILE_ID_1, caption="آخرین نسخه رونق برای پروداکشن")
            bot.send_document(message.chat.id, LATEST_RONAGH_FILE_ID_2, caption="آخرین نسخه رونق برای تست")
        except Exception as e:
            bot.send_message(message.chat.id, f"ارسال فایل‌ها ناموفق بود: {e}")
        # در همین منو می‌مانیم تا کاربر بتواند فایل‌ها را فوروارد کند


def owner_menu_router(message):
    st = states.get(message.chat.id)
    if not st or st.get("stage") != "owner_menu":
        return
    if message.text == "تعریف اطلاعات مدیر":
        owner_define_begin(message)


def vendor_create_inputs_router(message):
    st = states.get(message.chat.id)
    if not st:
        return
    if st.get("stage") == "awaiting_vendor_create_name":
        vendor_create_name_input(message)
    elif st.get("stage") == "awaiting_vendor_create_slug":
        vendor_create_slug_input(message)


def owner_inputs_router(message):
    st = states.get(message.chat.id)
    if not st:
        return
    if st.get("stage") == "awaiting_owner_phone":
        owner_phone_input(message)
    elif st.get("stage") == "owner_resolved":
        owner_yes_no_router(message)
    elif st.get("stage") == "owner_confirm_connect":
        owner_confirm_router(message)
    elif st.get("stage") == "awaiting_owner_name":
        owner_name_input(message)
    elif st.get("stage") == "finish" and message.text == "پایان":
        go_initial(message.chat.id)


def typed_in_menu_handler(message):
    st = states.get(message.chat.id)
    if st and st.get("stage") == "menu":
        allowed = {"🔙", *USERS.keys()}
        if message.text not in allowed:
            bot.send_message(message.chat.id, "❌ لطفاً چیزی تایپ نکن. از دکمه‌ها استفاده کن و ادمین را انتخاب کن.",
                             reply_markup=kb_main())


''' add files
def debug_doc_id(message):
   if message.document:
       print("FILE_ID:", message.document.file_id)
bot.register_message_handler(debug_doc_id, content_types=['document'])
'''

# ---------- Register (ترتیب مهم!)
bot.register_message_handler(start_handler, commands=['start'])
bot.register_message_handler(back_handler, func=lambda m: m.text == "🔙")
bot.register_message_handler(pick_user_handler, func=lambda m: m.text in USERS)

# OTP
bot.register_message_handler(code_input_handler,
                             func=lambda m: states.get(m.chat.id, {}).get("stage") == "awaiting_code")

# Vendor menu & flows
bot.register_message_handler(vendor_menu_router, func=lambda m: states.get(m.chat.id, {}).get("stage") == "vendor_menu")
bot.register_message_handler(vendor_create_inputs_router,
                             func=lambda m: states.get(m.chat.id, {}).get("stage") in ("awaiting_vendor_create_name",
                                                                                       "awaiting_vendor_create_slug"))
bot.register_message_handler(vendor_delete_input_handler,
                             func=lambda m: states.get(m.chat.id, {}).get("stage") == "awaiting_vendor_delete_id")

# Owner menu & flows
bot.register_message_handler(owner_menu_router, func=lambda m: states.get(m.chat.id, {}).get("stage") == "owner_menu")
bot.register_message_handler(owner_inputs_router,
                             func=lambda m: states.get(m.chat.id, {}).get("stage") in ("awaiting_owner_phone",
                                                                                       "owner_resolved",
                                                                                       "owner_confirm_connect",
                                                                                       "awaiting_owner_name", "finish"))

# آخر: جلوگیری از تایپ در منوی اصلی
bot.register_message_handler(typed_in_menu_handler, func=lambda m: True)

if __name__ == "__main__":
    try:
        bot.remove_webhook()
    except Exception:
        pass
    bot.infinity_polling(skip_pending=True, timeout=60, long_polling_timeout=60)
