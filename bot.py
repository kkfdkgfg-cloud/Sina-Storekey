import asyncio
import hashlib
import hmac
import html
import io
import json
import logging
import os
import re
import time
import urllib.parse
from datetime import datetime
from functools import wraps
from typing import Any, Dict, List, Optional, Tuple, Union

import aiohttp
from aiohttp import web
import qrcode

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BotCommand,
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    LinkPreviewOptions,
    MenuButtonWebApp,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    WebAppInfo,
)

# ====================================================================================================
# [ CONFIGURATION ]
# ====================================================================================================

BOT_TOKEN = os.environ.get("BOT_TOKEN", "8235326954:AAEt7F1Gc0n6R2eeij_mPk8ajNx5nkfBLIM")
OWNER_ID = int(os.environ.get("OWNER_ID", "8600198449"))

KHQR_API_KEY = os.environ.get("KHQR_API_KEY", "sk_bd1d9747fdafe26b68884fba29810da9c0c5b8130358022d")
KHQR_CREATE_URL = "https://khqrpay.site/api/v1/aba/create"
KHQR_CHECK_URL = "https://khqrpay.site/api/v1/payment"

# Mini App Web Server Configuration
WEB_HOST = os.environ.get("WEB_HOST", "0.0.0.0")
WEB_PORT = int(os.environ.get("PORT") or os.environ.get("SERVER_PORT") or 8080)
# Set your public HTTPS URL here (e.g. "https://sinastore.yourdomain.com") or set via Admin Panel
DEFAULT_MINI_APP_URL = os.environ.get("MINI_APP_URL", "").strip()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_JSON_PATH = os.path.join(BASE_DIR, "reach.json")
HTML_CANDIDATES = [
    os.path.join(BASE_DIR, "index.html"),
    os.path.join(BASE_DIR, "Code Sell Mod.html"),
]

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - [%(levelname)s] - %(message)s",
)
logger = logging.getLogger("SINA_STORE_MINIAPP")

bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()

background_tasks = set()


def run_bg_task(coro):
    task = asyncio.create_task(coro)
    background_tasks.add(task)
    task.add_done_callback(background_tasks.discard)
    return task


# ====================================================================================================
# [ SMOOTH CALLBACK HELPERS ]
# ====================================================================================================

async def quick_answer(call: CallbackQuery, text: Optional[str] = None, show_alert: bool = False):
    """Answer callback immediately for responsive inline buttons."""
    try:
        await bot.answer_callback_query(
            callback_query_id=call.id,
            text=text,
            show_alert=show_alert,
        )
    except TelegramBadRequest:
        pass
    except Exception:
        pass


def auto_answer(text: Optional[str] = None, alert: bool = False):
    """Decorator: answer callback immediately before handler runs."""
    def decorator(handler):
        @wraps(handler)
        async def wrapper(call: CallbackQuery, *args, **kwargs):
            await quick_answer(call, text, alert)
            return await handler(call, *args, **kwargs)
        return wrapper
    return decorator


async def safe_edit_or_send(
    call: CallbackQuery,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    disable_preview: bool = True,
):
    """Edit message when possible; fallback to delete + send."""
    try:
        await call.message.edit_text(
            text,
            reply_markup=reply_markup,
            link_preview_options=LinkPreviewOptions(is_disabled=disable_preview),
        )
        return
    except TelegramBadRequest as e:
        err = str(e).lower()
        if "message is not modified" in err:
            return
        if "message to edit not found" in err or "message can't be edited" in err:
            pass
    except Exception:
        pass

    try:
        await call.message.delete()
    except Exception:
        pass
    try:
        await bot.send_message(
            call.message.chat.id,
            text,
            reply_markup=reply_markup,
            link_preview_options=LinkPreviewOptions(is_disabled=disable_preview),
        )
    except Exception as e:
        logger.error(f"safe_edit_or_send failed: {e}")


fast_answer = quick_answer

cancelled_payments = set()
_processed_payments: Dict[str, float] = {}
_active_user_qrs: Dict[int, Tuple[int, int, str]] = {}

# Pending & completed Mini App payment sessions (payment_id -> dict)
_miniapp_sessions: Dict[str, Dict[str, Any]] = {}
_payment_lock = asyncio.Lock()

# Premium Icon IDs
ICON_CREATE_PRODUCT = "5904258298764334001"
ICON_DELETE_PRODUCT = "6039404727542747508"
ICON_ADD_PIC_VIDEO  = "6039451237743595514"
ICON_DEL_PIC_VIDEO  = "6039779802741739617"
ICON_ADD_PLAN       = "5944753741512052670"
ICON_DEL_PLAN       = "6028205772117118673"
ICON_ADD_FILE_LINK  = "6039522349517115015"
ICON_DEL_FILE_LINK  = "5983580310292402968"
ICON_BACK           = "5447506720316225765"
ICON_BUY_NOW        = "5312361253610475399"
ICON_ADMIN_PANEL    = "5445372439397691719"
ICON_HELLO          = "6179440452601647526"
ICON_STORE          = "6039451237743595514"

ICON_ADD_ADMIN      = "5985596818912712352"
ICON_DEL_ADMIN      = "5985346521103604145"
ICON_VIEW_ADMINS    = "5985346521103604145"

ICON_MAINT_TITLE    = "6021401276904905698"
ICON_MAINT_STATUS   = "6195074326832619538"
ICON_MAINT_OPEN     = "5215685881989442149"
ICON_MAINT_CLOSE    = "5215313353706057331"

ICON_STOCK_PLAN     = "6024106569430472546"
ICON_STK_PRODUCT    = "6017174676898321263"
ICON_STK_PLAN       = "5447187153274567373"
ICON_STK_PRICE      = "6030352469786105758"
ICON_STK_RESELLER   = "5886763041541853781"
ICON_STK_STOCK      = "5931472654660800739"

ICON_RES_TITLE       = "6021690418398239007"
ICON_RES_ID          = "5884366771913233289"
ICON_RES_USER        = "6008118472066732010"
ICON_RES_ORDERS      = "6024106569430472546"
ICON_RES_PRICE       = "6030352469786105758"
ICON_RES_TOTAL_MONEY = "5444960062407732826"
ICON_REFRESH         = "5447282724886839705"

ICON_CREATING_KHQR    = "5386367538735104399"
ICON_BUY_SUCCESS      = "5312361253610475399"
ICON_KEY_LIST         = "6284816251143331422"
ICON_THANK_YOU        = "5285070644864628879"
ICON_INSTALL_LINK     = "5274099962655816924"
ICON_INSTALL_BTN      = "6147890838320979470"
ICON_PAY_CANCELLED    = "5445092669522996408"
ICON_STOCK_OUT        = "5445005936953424165"
ICON_QR_EXPIRED       = "5445350406215465190"

ICON_GP_ORDER_NEW   = "5444860552310457690"
ICON_GP_PRODUCT     = "5447319442562251569"
ICON_GP_TOTAL_KEY   = "5447579253723918909"
ICON_GP_USERNAME    = "5447311106030726740"
ICON_GP_TIME_BUY    = "5445358884480916784"

ICON_CONFIRM_TITLE      = "5444860552310457690"
ICON_CONFIRM_QTY        = "5447387942995655277"

ICON_SETUP_GROUP    = "5445059250382469069"
ICON_ADD_GROUP      = "5445372439397691719"
ICON_DEL_GROUP      = "5445092669522996408"
ICON_VIEW_GROUP     = "5444869180899752137"

# ====================================================================================================
# [ HTTP SESSION ]
# ====================================================================================================

KHQR_TIMEOUT = aiohttp.ClientTimeout(total=40, connect=15, sock_read=25)
_http_session: Optional[aiohttp.ClientSession] = None


def get_http() -> aiohttp.ClientSession:
    global _http_session
    if _http_session is None or _http_session.closed:
        connector = aiohttp.TCPConnector(
            limit=100,
            limit_per_host=20,
            ttl_dns_cache=300,
            keepalive_timeout=30,
            enable_cleanup_closed=True,
        )
        _http_session = aiohttp.ClientSession(
            timeout=KHQR_TIMEOUT, connector=connector
        )
    return _http_session


async def close_http():
    global _http_session
    if _http_session and not _http_session.closed:
        await _http_session.close()
        _http_session = None


# ====================================================================================================
# [ JSON DATABASE ]
# ====================================================================================================

DEFAULT_DB = {
    "users": {},
    "categories": [],
    "items": [],
    "stock": [],
    "orders": [],
    "settings": {
        "contact_admin": "@kingSina169",
        "bot_name": "SINA STORE",
        "maintenance": "0",
        "order_group_id": "",
        "order_groups": [],
        "admin_lang": "en",
        "mini_app_url": DEFAULT_MINI_APP_URL,
        "profile_img": "",
        "banner_img": "",
        "default_product_media": None,
    },
    "counters": {"categories": 0, "items": 0, "stock": 0, "orders": 0},
}

_db_cache: Optional[dict] = None
_item_index: Dict[int, dict] = {}
_cat_index: Dict[int, dict] = {}
_stock_by_item: Dict[int, List[dict]] = {}


def _write_db_file(data: dict):
    tmp = DB_JSON_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, DB_JSON_PATH)


def _rebuild_indexes(data: dict):
    _item_index.clear()
    _cat_index.clear()
    _stock_by_item.clear()
    for c in data.get("categories", []):
        _cat_index[c["id"]] = c
    for i in data.get("items", []):
        _item_index[i["id"]] = i
        _stock_by_item[i["id"]] = []
    for s in data.get("stock", []):
        if s["item_id"] in _stock_by_item:
            _stock_by_item[s["item_id"]].append(s)


def _load_db() -> dict:
    global _db_cache
    if _db_cache is not None:
        return _db_cache

    if not os.path.exists(DB_JSON_PATH):
        logger.info(f"Creating new JSON DB: {DB_JSON_PATH}")
        data = json.loads(json.dumps(DEFAULT_DB))
        _write_db_file(data)
    else:
        try:
            with open(DB_JSON_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            logger.error(f"JSON DB corrupted: {e} — recreating")
            data = json.loads(json.dumps(DEFAULT_DB))
            _write_db_file(data)

    for k, v in DEFAULT_DB.items():
        if k not in data:
            data[k] = json.loads(json.dumps(v))

    for k, v in DEFAULT_DB["settings"].items():
        if k not in data["settings"]:
            data["settings"][k] = v

    if DEFAULT_MINI_APP_URL and not data["settings"].get("mini_app_url"):
        data["settings"]["mini_app_url"] = DEFAULT_MINI_APP_URL

    for item in data.get("items", []):
        if "reseller_price" not in item:
            item["reseller_price"] = float(item.get("price", 0.0))

    _db_cache = data
    _rebuild_indexes(data)
    return _db_cache


def _save_db(data: dict):
    global _db_cache
    _db_cache = data
    _rebuild_indexes(data)
    try:
        _write_db_file(data)
    except Exception as e:
        logger.error(f"DB save failed: {e}")


def _next_id(data: dict, table: str) -> int:
    data["counters"][table] = data["counters"].get(table, 0) + 1
    return data["counters"][table]


def init_db():
    data = _load_db()
    owner_key = str(OWNER_ID)
    if owner_key not in data["users"]:
        data["users"][owner_key] = {
            "is_admin": 1,
            "is_reseller": 0,
            "first_name": "Owner",
            "username": "",
            "total_orders": 0,
            "total_spent": 0.0,
            "balance": 0.0,
        }
    else:
        data["users"][owner_key]["is_admin"] = 1
        data["users"][owner_key].setdefault("balance", 0.0)
    _save_db(data)
    logger.info(
        f"JSON DB ready: {DB_JSON_PATH} (cats={len(data['categories'])}, items={len(data['items'])}, stock={len(data['stock'])})"
    )


def db_get_user(uid: int) -> dict:
    return _load_db()["users"].get(str(uid), {})


def db_upsert_user(uid: int, **fields):
    data = _load_db()
    key = str(uid)
    if key not in data["users"]:
        data["users"][key] = {
            "is_admin": 0,
            "is_reseller": 0,
            "first_name": "",
            "username": "",
            "total_orders": 0,
            "total_spent": 0.0,
            "balance": 0.0,
        }
    data["users"][key].update(fields)
    _save_db(data)


def db_all_users():
    return list(_load_db()["users"].keys())


def is_user_reseller(uid: int) -> bool:
    u = db_get_user(uid)
    val = u.get("is_reseller", 0)
    return bool(val) or str(val).strip().lower() in ("1", "true")


def get_user_balance(uid: int) -> float:
    u = db_get_user(uid)
    try:
        return round(float(u.get("balance", 0.0)), 2)
    except (TypeError, ValueError):
        return 0.0


def add_user_balance(uid: int, amount: float) -> float:
    data = _load_db()
    key = str(uid)
    if key not in data["users"]:
        data["users"][key] = {
            "is_admin": 0,
            "is_reseller": 0,
            "first_name": "",
            "username": "",
            "total_orders": 0,
            "total_spent": 0.0,
            "balance": 0.0,
        }
    cur = float(data["users"][key].get("balance", 0.0))
    new_bal = round(max(0.0, cur + float(amount)), 2)
    data["users"][key]["balance"] = new_bal
    _save_db(data)
    return new_bal


def get_item_price(item: dict, is_reseller: bool) -> float:
    if not item:
        return 0.0
    if is_reseller:
        res_p = item.get("reseller_price")
        if res_p is not None:
            try:
                return float(res_p)
            except (ValueError, TypeError):
                pass
    return float(item.get("price", 0.0))


def db_get_resellers():
    data = _load_db()
    resellers = []
    for uid, u in data["users"].items():
        if is_user_reseller(int(uid)):
            resellers.append({
                "id": uid,
                "first_name": u.get("first_name", "Unknown"),
                "username": u.get("username", ""),
                "total_orders": u.get("total_orders", 0),
                "total_spent": u.get("total_spent", 0.0),
            })
    resellers.sort(key=lambda x: x["total_spent"], reverse=True)
    return resellers


def db_get_admins():
    data = _load_db()
    admins = []
    for uid, u in data.get("users", {}).items():
        if int(uid) == OWNER_ID or bool(u.get("is_admin", 0)):
            admins.append({
                "id": uid,
                "first_name": u.get("first_name", "Unknown"),
                "username": u.get("username", ""),
                "is_owner": int(uid) == OWNER_ID,
            })
    return admins


def db_set_setting(key: str, value: Any):
    data = _load_db()
    data["settings"][key] = value
    _save_db(data)


def get_setting(key, default=None):
    return _load_db()["settings"].get(key, default)


def get_mini_app_url() -> str:
    url = str(get_setting("mini_app_url", "") or DEFAULT_MINI_APP_URL or "").strip()
    if url.startswith("https://"):
        return url
    return ""


def add_category(
    name: str,
    icon: Optional[str] = None,
    name_html: Optional[str] = None,
    image: str = "",
    card_bg: str = "linear-gradient(180deg, #dbeafe 0%, #ffffff 65%)",
    top_media: Optional[dict] = None,
) -> int:
    data = _load_db()
    cid = _next_id(data, "categories")
    cat = {
        "id": cid,
        "name": name,
        "name_html": name_html,
        "icon": icon,
        "media_data": None,
        "image": image or "",
        "card_bg": card_bg or "linear-gradient(180deg, #dbeafe 0%, #ffffff 65%)",
        "top_media": top_media,
    }
    data["categories"].append(cat)
    _save_db(data)
    return cid


def update_category_name(cid: int, name: str, icon: Optional[str] = None, name_html: Optional[str] = None):
    data = _load_db()
    for c in data.get("categories", []):
        if c["id"] == cid:
            c["name"] = name
            c["icon"] = icon
            c["name_html"] = name_html
            break
    _save_db(data)


def update_category_web_fields(cid: int, **fields):
    data = _load_db()
    for c in data.get("categories", []):
        if c["id"] == cid:
            for k, v in fields.items():
                c[k] = v
            break
    _save_db(data)


def get_categories():
    return [(c["id"], c["name"], c.get("icon")) for c in _load_db()["categories"]]


def get_categories_full():
    return _load_db()["categories"]


def del_category(cid: int):
    data = _load_db()
    data["categories"] = [c for c in data["categories"] if c["id"] != cid]
    item_ids = [i["id"] for i in data["items"] if i["cat_id"] == cid]
    data["items"] = [i for i in data["items"] if i["cat_id"] != cid]
    data["stock"] = [s for s in data["stock"] if s["item_id"] not in item_ids]
    _save_db(data)


def set_category_media(cid: int, media):
    data = _load_db()
    for c in data["categories"]:
        if c["id"] == cid:
            c["media_data"] = media
            break
    _save_db(data)


def get_category(cid: int):
    return _cat_index.get(cid)


def add_item(
    cat_id,
    name,
    price,
    reseller_price,
    icon,
    name_html: Optional[str] = None,
    after_buy_link: str = "",
) -> int:
    data = _load_db()
    iid = _next_id(data, "items")
    post_media = f"text:{after_buy_link.strip()}" if after_buy_link and after_buy_link.strip() else None
    item = {
        "id": iid,
        "cat_id": cat_id,
        "name": name,
        "name_html": name_html,
        "price": float(price),
        "reseller_price": float(reseller_price),
        "icon": icon,
        "post_media": post_media,
    }
    data["items"].append(item)
    _save_db(data)
    return iid


def update_item_name(
    item_id: int,
    name: str,
    name_html: Optional[str] = None,
    icon: Optional[str] = None,
    update_icon: bool = False,
):
    data = _load_db()
    for i in data.get("items", []):
        if i["id"] == item_id:
            i["name"] = name
            i["name_html"] = name_html
            if update_icon:
                i["icon"] = icon
            break
    _save_db(data)


def update_item_prices(item_id: int, price: float, reseller_price: float):
    data = _load_db()
    for i in data.get("items", []):
        if i["id"] == item_id:
            i["price"] = float(price)
            i["reseller_price"] = float(reseller_price)
            break
    _save_db(data)


def get_items(cat_id: int):
    return [i for i in _load_db()["items"] if i["cat_id"] == cat_id]


def get_all_items():
    return _load_db()["items"]


def get_item(item_id: int):
    return _item_index.get(item_id)


def del_item(item_id: int):
    data = _load_db()
    data["items"] = [i for i in data["items"] if i["id"] != item_id]
    data["stock"] = [s for s in data["stock"] if s["item_id"] != item_id]
    _save_db(data)


def set_item_post_media(item_id: int, media):
    data = _load_db()
    for i in data["items"]:
        if i["id"] == item_id:
            i["post_media"] = media
            break
    _save_db(data)


def extract_item_link(item: Optional[dict]) -> str:
    if not item or not item.get("post_media"):
        return ""
    pm = str(item["post_media"])
    if pm.startswith("text:"):
        content = pm[5:].strip()
        urls = re.findall(r'https?://[^\s<>"]+|t\.me/[^\s<>"]+', content)
        if urls:
            u = urls[0]
            return u if u.startswith("http") else f"https://{u}"
        return content
    return ""


def add_stock_row(item_id: int, key_data: str, stype: str) -> int:
    return add_stock_rows_bulk(item_id, [(key_data, stype)])


def add_stock_rows_bulk(item_id: int, rows: List[Tuple[str, str]], is_unlimited: int = 0) -> int:
    data = _load_db()
    n = 0
    for key_data, stype in rows:
        sid = _next_id(data, "stock")
        data["stock"].append({
            "id": sid,
            "item_id": item_id,
            "key_data": key_data,
            "is_sold": 0,
            "is_unlimited": is_unlimited,
            "type": stype,
            "sold_to": None,
            "sold_at": None,
        })
        n += 1
    if n:
        _save_db(data)
    return n


def set_unlimited_stock(item_id: int, key_data: str, stype: str) -> int:
    data = _load_db()
    data["stock"] = [
        s for s in data["stock"]
        if not (s["item_id"] == item_id and s.get("is_unlimited", 0) == 1)
    ]
    sid = _next_id(data, "stock")
    data["stock"].append({
        "id": sid,
        "item_id": item_id,
        "key_data": key_data,
        "is_sold": 0,
        "is_unlimited": 1,
        "type": stype,
        "sold_to": None,
        "sold_at": None,
    })
    _save_db(data)
    return sid


def clear_unlimited_stock(item_id: int):
    data = _load_db()
    data["stock"] = [
        s for s in data["stock"]
        if not (s["item_id"] == item_id and s.get("is_unlimited", 0) == 1)
    ]
    _save_db(data)


def get_unlimited_stock_row(item_id: int) -> Optional[dict]:
    bucket = _stock_by_item.get(item_id) or []
    for s in bucket:
        if s["is_sold"] == 0 and s.get("is_unlimited", 0) == 1:
            return s
    return None


def is_item_unlimited(item_id: int) -> bool:
    return get_unlimited_stock_row(item_id) is not None


def count_stock(item_id: int) -> int:
    bucket = _stock_by_item.get(item_id)
    if not bucket:
        return 0
    return sum(1 for s in bucket if s["is_sold"] == 0 and s.get("is_unlimited", 0) == 0)


def has_stock(item_id: int, qty: int = 1) -> bool:
    if is_item_unlimited(item_id):
        return True
    return count_stock(item_id) >= qty


def get_stock_list(item_id: int):
    bucket = _stock_by_item.get(item_id) or []
    rows = [s for s in bucket if s["is_sold"] == 0]
    rows.sort(key=lambda x: x["id"])
    return [(s["id"], s["key_data"], s["type"]) for s in rows]


def del_stock_row(stock_id: int):
    data = _load_db()
    target = None
    for s in data["stock"]:
        if s["id"] == stock_id and s["is_sold"] == 0:
            target = s
            break
    if target is None:
        return
    data["stock"] = [s for s in data["stock"] if s["id"] != stock_id]
    _save_db(data)


def reserve_stock(item_id: int, qty: int, sold_to: Optional[int] = None):
    u_row = get_unlimited_stock_row(item_id)
    if u_row is not None:
        return [(u_row["id"], u_row["key_data"], u_row["type"]) for _ in range(qty)]
    data = _load_db()
    bucket = _stock_by_item.get(item_id) or []
    available = [s for s in bucket if s["is_sold"] == 0 and s.get("is_unlimited", 0) == 0]
    available.sort(key=lambda x: x["id"])
    if len(available) < qty:
        return []
    picked = available[:qty]
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for s in picked:
        s["is_sold"] = 1
        s["sold_to"] = sold_to
        s["sold_at"] = now
    _save_db(data)
    return [(s["id"], s["key_data"], s["type"]) for s in picked]


def record_order(
    uid,
    item_id,
    item_name,
    qty,
    total,
    payment_id="",
    product_name="",
    delivered_keys: Optional[List[str]] = None,
    install_link: str = "",
) -> int:
    data = _load_db()
    oid = _next_id(data, "orders")
    data["orders"].append({
        "id": oid,
        "user_id": uid,
        "item_id": item_id,
        "product_name": product_name,
        "item_name": item_name,
        "qty": qty,
        "total": total,
        "payment_id": payment_id,
        "delivered_keys": delivered_keys or [],
        "install_link": install_link or "",
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    })
    key = str(uid)
    if key in data["users"]:
        data["users"][key]["total_orders"] = data["users"][key].get("total_orders", 0) + 1
        data["users"][key]["total_spent"] = data["users"][key].get("total_spent", 0.0) + total
    _save_db(data)
    return oid


def get_user_orders(uid: int, limit: int = 30):
    rows = [o for o in _load_db()["orders"] if str(o.get("user_id")) == str(uid)]
    rows.sort(key=lambda x: x["id"], reverse=True)
    return rows[:limit]


init_db()

# ====================================================================================================
# [ UI HELPERS ]
# ====================================================================================================

def _is_premium_id(s) -> bool:
    try:
        s2 = str(s).strip()
        return s2.isdigit() and len(s2) >= 15
    except Exception:
        return False


def tg_emoji(emoji_id: str, fallback: str = "✨") -> str:
    s = str(emoji_id or "").strip()
    if _is_premium_id(s):
        return f'<tg-emoji emoji-id="{s}">{fallback}</tg-emoji>'
    return s if s else fallback


_TG_EMOJI_TAG_RE = re.compile(
    r'<tg-emoji\s+emoji-id=["\'](\d{15,25})["\']>(.*?)</tg-emoji>',
    re.DOTALL,
)
_RAW_EMOJI_ID_RE = re.compile(r"(?<!\d)(\d{15,22})(?!\d)")


def _parse_raw_ids_segment(seg: str, found_ids: list) -> Tuple[str, str]:
    html_parts = []
    plain_parts = []
    pos = 0
    for m in _RAW_EMOJI_ID_RE.finditer(seg):
        before = seg[pos : m.start()]
        if before:
            html_parts.append(html.escape(before))
            plain_parts.append(before)
        cid = m.group(1)
        found_ids.append(cid)
        html_parts.append(f'<tg-emoji emoji-id="{cid}">✨</tg-emoji>')
        pos = m.end()

    tail = seg[pos:]
    if tail:
        html_parts.append(html.escape(tail))
        plain_parts.append(tail)

    return "".join(html_parts), "".join(plain_parts)


def _parse_plain_segment(seg: str, found_ids: list) -> Tuple[str, str]:
    html_parts = []
    plain_parts = []
    pos = 0

    for m in _TG_EMOJI_TAG_RE.finditer(seg):
        before = seg[pos : m.start()]
        if before:
            b_html, b_plain = _parse_raw_ids_segment(before, found_ids)
            html_parts.append(b_html)
            plain_parts.append(b_plain)

        cid = m.group(1)
        fb = m.group(2) or "✨"
        is_first_overall = len(found_ids) == 0 and pos == 0 and not before.strip()
        found_ids.append(cid)
        html_parts.append(f'<tg-emoji emoji-id="{cid}">{html.escape(fb)}</tg-emoji>')
        if not is_first_overall:
            plain_parts.append(fb)
        pos = m.end()

    tail = seg[pos:]
    if tail:
        t_html, t_plain = _parse_raw_ids_segment(tail, found_ids)
        html_parts.append(t_html)
        plain_parts.append(t_plain)

    return "".join(html_parts), "".join(plain_parts)


def parse_name_with_emojis(msg: Message) -> Tuple[str, str, Optional[str]]:
    raw_text = msg.text or ""
    if not raw_text.strip():
        return "", "", None

    entities = [
        e
        for e in (msg.entities or [])
        if e.type == "custom_emoji" and getattr(e, "custom_emoji_id", None)
    ]
    entities.sort(key=lambda e: e.offset)

    utf16_bytes = raw_text.encode("utf-16-le")
    total_u16 = len(utf16_bytes) // 2

    def u16_slice(start: int, end: int) -> str:
        return utf16_bytes[start * 2 : end * 2].decode("utf-16-le")

    html_parts = []
    plain_parts = []
    found_ids = []
    cursor = 0

    for ent in entities:
        if ent.offset < cursor:
            continue
        if ent.offset > cursor:
            seg = u16_slice(cursor, ent.offset)
            s_html, s_plain = _parse_plain_segment(seg, found_ids)
            html_parts.append(s_html)
            plain_parts.append(s_plain)

        end_off = min(ent.offset + ent.length, total_u16)
        fb = u16_slice(ent.offset, end_off)
        cid = str(ent.custom_emoji_id)

        leading_prefix = u16_slice(0, ent.offset)
        is_leading_primary = len(found_ids) == 0 and not leading_prefix.strip()

        found_ids.append(cid)
        html_parts.append(f'<tg-emoji emoji-id="{cid}">{html.escape(fb)}</tg-emoji>')
        if not is_leading_primary:
            plain_parts.append(fb)
        cursor = end_off

    if cursor < total_u16:
        seg = u16_slice(cursor, total_u16)
        s_html, s_plain = _parse_plain_segment(seg, found_ids)
        html_parts.append(s_html)
        plain_parts.append(s_plain)

    html_name = "".join(html_parts).strip()
    plain_name = re.sub(r"\s+", " ", "".join(plain_parts)).strip()
    primary_icon_id = found_ids[0] if found_ids else None

    if not plain_name:
        stripped_raw = _RAW_EMOJI_ID_RE.sub("", _TG_EMOJI_TAG_RE.sub(r"\2", raw_text)).strip()
        plain_name = stripped_raw if stripped_raw else "✨"

    return plain_name, html_name, primary_icon_id


def format_cat_html(cat: Optional[dict]) -> str:
    if not cat:
        return "ទំនិញ"
    if cat.get("name_html"):
        return cat["name_html"]
    cat_icon = str(cat.get("icon") or "").strip()
    safe_name = html.escape(str(cat.get("name", "")))
    if _is_premium_id(cat_icon):
        return f'<tg-emoji emoji-id="{cat_icon}">📦</tg-emoji> {safe_name}'
    elif cat_icon:
        return f"{html.escape(cat_icon)} {safe_name}"
    return safe_name


def format_item_html(item: Optional[dict]) -> str:
    if not item:
        return ""
    if item.get("name_html"):
        return item["name_html"]
    return html.escape(str(item.get("name", "")))


_IKB_FIELDS = None


def _ikb_has(field: str) -> bool:
    global _IKB_FIELDS
    if _IKB_FIELDS is None:
        try:
            _IKB_FIELDS = set(InlineKeyboardButton.model_fields.keys())
        except Exception:
            _IKB_FIELDS = set()
    return field in _IKB_FIELDS


def IBtn(text, callback_data=None, style=None, icon_custom_emoji_id=None, url=None, web_app=None):
    display_text = text
    real_icon = None

    if icon_custom_emoji_id:
        s = str(icon_custom_emoji_id).strip()
        if _is_premium_id(s):
            real_icon = s
        elif s:
            display_text = f"{s} {text}".strip()

    kwargs = {"text": display_text}
    if web_app:
        kwargs["web_app"] = web_app
    elif url:
        kwargs["url"] = url
    else:
        kwargs["callback_data"] = callback_data

    if real_icon and _ikb_has("icon_custom_emoji_id"):
        kwargs["icon_custom_emoji_id"] = real_icon
    if style and _ikb_has("style"):
        kwargs["style"] = style

    return InlineKeyboardButton(**kwargs)


def RBtn(text, style=None, icon_custom_emoji_id=None, web_app=None):
    display_text = text
    real_icon = None

    if icon_custom_emoji_id:
        s = str(icon_custom_emoji_id).strip()
        if _is_premium_id(s):
            real_icon = s
        elif s:
            display_text = f"{s} {text}".strip()

    kwargs = {"text": display_text}
    if web_app:
        kwargs["web_app"] = web_app
    btn = KeyboardButton(**kwargs)
    if style:
        try:
            object.__setattr__(btn, "style", style)
        except Exception:
            pass
    if real_icon:
        try:
            object.__setattr__(btn, "icon_custom_emoji_id", real_icon)
        except Exception:
            pass
    return btn


ADMIN_TEXTS = {
    "admin_panel": {"en": "ADMIN PANEL", "km": "ផ្ទាំងគ្រប់គ្រង Admin"},
    "manage_products": {"en": "Manage Products", "km": "គ្រប់គ្រងទំនិញ"},
    "view_stock": {"en": "View Stock", "km": "មើលស្តុក"},
    "manage_stock": {"en": "Manage Stock", "km": "គ្រប់គ្រងស្តុក"},
    "broadcast": {"en": "Broadcast", "km": "ផ្ញើសារទូទៅ"},
    "manage_reseller": {"en": "Manage Reseller", "km": "គ្រប់គ្រង Reseller"},
    "manage_admins": {"en": "Manage Admins", "km": "គ្រប់គ្រង Admin"},
    "set_start_media": {"en": "Set Start Media", "km": "កំណត់ Media ចាប់ផ្ដើម"},
    "setup_group": {"en": "🛒 Setup Group", "km": "🛒 កំណត់ Group"},
    "maintenance": {"en": "Maintenance", "km": "ការថែទាំ Bot"},
    "mini_app_url": {"en": "🌐 Set Mini App URL", "km": "🌐 កំណត់លីង Mini App"},
    "mini_app_settings": {"en": "🎨 Mini App Settings", "km": "🎨 ការកំណត់ Mini App"},
    "change_lang": {"en": "🌐 Change Language", "km": "🌐 ប្ដូរភាសា"},
    "back": {"en": "Back", "km": "ត្រឡប់ក្រោយ"},
    "cancel": {"en": "Cancel", "km": "បោះបង់"},
    "create_product": {"en": "Create Product", "km": "បង្កើតទំនិញ"},
    "delete_product": {"en": "Delete Product", "km": "លុបទំនិញ"},
    "add_pic_video": {"en": "Add Picture/Video", "km": "បន្ថែមរូប/វីដេអូ"},
    "del_pic_video": {"en": "Delete Picture/Video", "km": "លុបរូប/វីដេអូ"},
    "add_plan": {"en": "Add Plan", "km": "បន្ថែមផ្លង់"},
    "del_plan": {"en": "Delete Plan", "km": "លុបផ្លង់"},
    "edit_price_plan": {"en": "Edit Price Plan", "km": "កែតម្លៃផ្លង់"},
    "edit_product_name": {"en": "Edit Product Name", "km": "កែឈ្មោះផលិតផល"},
    "edit_plan_name": {"en": "Edit Plan Name", "km": "កែឈ្មោះរយៈពេល"},
    "add_file_link": {"en": "Add File/Link", "km": "បន្ថែមឯកសារ/លីង"},
    "del_file_link": {"en": "Delete File/Link", "km": "លុបឯកសារ/លីង"},
    "manage_products_title": {"en": "<b>Manage Products & Items</b>", "km": "<b>គ្រប់គ្រងទំនិញ & ផ្លង់</b>"},
    "add_stock": {"en": "Add Stock", "km": "បន្ថែមស្តុក"},
    "view_key": {"en": "View Key", "km": "មើល Key"},
    "view_resellers": {"en": "View Resellers (Total Buy)", "km": "មើល Reseller (សរុបទិញ)"},
    "add_reseller": {"en": "Add Reseller", "km": "បន្ថែម Reseller"},
    "del_reseller": {"en": "Del Reseller", "km": "លុប Reseller"},
    "refresh": {"en": "Refresh", "km": "ផ្ទុកឡើងវិញ"},
    "manage_reseller_title": {"en": "<b>Manage Reseller</b>\n\nChoose an option:", "km": "<b>គ្រប់គ្រង Reseller</b>\n\nសូមជ្រើសរើស៖"},
    "view_admins": {"en": "View Admins", "km": "មើលបញ្ជី Admin"},
    "add_admin": {"en": "Add Admin", "km": "បន្ថែម Admin"},
    "del_admin": {"en": "Del Admin", "km": "លុប Admin"},
    "manage_admins_title": {"en": "<b>MANAGE ADMINS</b>", "km": "<b>គ្រប់គ្រង ADMIN</b>"},
    "add_group": {"en": "🛒 Add Group", "km": "🛒 បន្ថែម Group"},
    "del_group": {"en": "🗑 Del Group", "km": "🗑 លុប Group"},
    "view_groups": {"en": "📋 View Groups", "km": "📋 មើល Group"},
    "open": {"en": "Open", "km": "បើក"},
    "close": {"en": "Close", "km": "បិទ"},
    "lang_switched_en": {"en": "✅ Language switched to English", "km": "✅ បានប្ដូរទៅភាសាអង់គ្លេស"},
    "lang_switched_km": {"en": "✅ Language switched to Khmer", "km": "✅ បានប្ដូរទៅភាសាខ្មែរ"},
}


def get_admin_lang() -> str:
    lang = get_setting("admin_lang", "en")
    return lang if lang in ("en", "km") else "en"


def t(key: str) -> str:
    lang = get_admin_lang()
    entry = ADMIN_TEXTS.get(key, {})
    return entry.get(lang) or entry.get("en") or key


def cancel_inline():
    return InlineKeyboardMarkup(inline_keyboard=[[
        IBtn(text=t("cancel"), callback_data="cancel_action", style="danger")
    ]])


def get_main_reply_kb(uid: int) -> Union[ReplyKeyboardMarkup, ReplyKeyboardRemove]:
    if is_admin_user(uid):
        kb = [[RBtn(text="Admin Panel", style="danger", icon_custom_emoji_id=ICON_ADMIN_PANEL)]]
        return ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True)
    return ReplyKeyboardRemove()


async def sync_bot_menu_button():
    mini_url = get_mini_app_url()
    if mini_url:
        try:
            await bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(
                    text="SINA STORE",
                    web_app=WebAppInfo(url=mini_url),
                )
            )
            logger.info(f"MenuButtonWebApp set to {mini_url}")
        except Exception as e:
            logger.warning(f"set_chat_menu_button failed: {e}")


async def cancel_and_delete_user_qr(uid: int):
    info = _active_user_qrs.pop(uid, None)
    if info:
        chat_id, msg_id, payment_id = info
        cancelled_payments.add(payment_id)
        try:
            await bot.delete_message(chat_id, msg_id)
        except Exception:
            pass


def get_order_groups():
    data = _load_db()
    settings = data.get("settings", {})
    groups = settings.get("order_groups")
    if isinstance(groups, list) and groups:
        return [str(g) for g in groups if str(g).strip()]
    old = settings.get("order_group_id") or settings.get("channel_id") or ""
    if str(old).strip():
        return [str(old).strip()]
    return []


async def alert_to_channel(text):
    groups = get_order_groups()
    if not groups:
        return
    for gid in groups:
        try:
            await bot.send_message(int(gid), text)
        except Exception as e:
            logger.warning(f"alert_to_channel failed for {gid}: {e}")
        await asyncio.sleep(0.05)


def is_admin_user(uid: int) -> bool:
    if uid == OWNER_ID:
        return True
    return bool(db_get_user(uid).get("is_admin", 0))


def admin_main_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [IBtn(text=t("manage_products"), callback_data="adm_manage_products", style="primary",
              icon_custom_emoji_id=ICON_CREATE_PRODUCT)],
        [IBtn(text=t("view_stock"), callback_data="adm_view_stock", style="primary",
              icon_custom_emoji_id=ICON_DELETE_PRODUCT),
         IBtn(text=t("manage_stock"), callback_data="adm_manage_stock", style="primary",
              icon_custom_emoji_id=ICON_ADD_PIC_VIDEO)],
        [IBtn(text=t("broadcast"), callback_data="adm_broadcast", style="primary",
              icon_custom_emoji_id=ICON_ADD_PLAN),
         IBtn(text=t("manage_reseller"), callback_data="adm_reseller", style="primary",
              icon_custom_emoji_id=ICON_DEL_PLAN)],
        [IBtn(text=t("manage_admins"), callback_data="adm_manage_admins", style="primary",
              icon_custom_emoji_id=ICON_ADD_ADMIN),
         IBtn(text=t("set_start_media"), callback_data="adm_start_media", style="primary",
              icon_custom_emoji_id=ICON_DEL_FILE_LINK)],
        [IBtn(text=t("setup_group"), callback_data="adm_setup_group", style="success",
              icon_custom_emoji_id=ICON_SETUP_GROUP),
         IBtn(text=t("maintenance"), callback_data="adm_maintenance", style="primary",
              icon_custom_emoji_id=ICON_MAINT_OPEN)],
        [IBtn(text=t("mini_app_settings"), callback_data="adm_miniapp_menu", style="success"),
         IBtn(text=t("change_lang"), callback_data="adm_change_lang", style="primary")],
    ])


def miniapp_settings_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [IBtn(text="🌐 Set Mini App URL", callback_data="adm_set_miniapp", style="success")],
        [IBtn(text="🖼️ Set Profile Logo", callback_data="adm_set_profile_img", style="primary"),
         IBtn(text="🖼️ Set Main Banner", callback_data="adm_set_banner_img", style="primary")],
        [IBtn(text="📦 Set Product Icon Image", callback_data="adm_set_prod_img", style="primary")],
        [IBtn(text="🎬 Set Product Video / Banner", callback_data="adm_set_prod_video", style="success")],
        [IBtn(text=t("back"), callback_data="back_admin", style="danger",
              icon_custom_emoji_id=ICON_BACK)],
    ])


def setup_group_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [IBtn(text=t("add_group"), callback_data="adm_add_group", style="success",
              icon_custom_emoji_id=ICON_ADD_GROUP)],
        [IBtn(text=t("del_group"), callback_data="adm_del_group", style="danger",
              icon_custom_emoji_id=ICON_DEL_GROUP),
         IBtn(text=t("view_groups"), callback_data="adm_view_group", style="success",
              icon_custom_emoji_id=ICON_VIEW_GROUP)],
        [IBtn(text=t("back"), callback_data="back_admin", style="primary",
              icon_custom_emoji_id=ICON_BACK)],
    ])


def manage_products_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [IBtn(text=t("create_product"), callback_data="adm_add_cat", style="success",
              icon_custom_emoji_id=ICON_CREATE_PRODUCT),
         IBtn(text=t("delete_product"), callback_data="adm_del_cat", style="danger",
              icon_custom_emoji_id=ICON_DELETE_PRODUCT)],
        [IBtn(text=t("edit_product_name"), callback_data="adm_edit_cat_name", style="primary",
              icon_custom_emoji_id=ICON_CREATE_PRODUCT),
         IBtn(text=t("edit_plan_name"), callback_data="adm_edit_item_name", style="primary",
              icon_custom_emoji_id=ICON_ADD_PLAN)],
        [IBtn(text=t("add_pic_video"), callback_data="adm_add_cat_media", style="success",
              icon_custom_emoji_id=ICON_ADD_PIC_VIDEO),
         IBtn(text=t("del_pic_video"), callback_data="adm_del_cat_media", style="danger",
              icon_custom_emoji_id=ICON_DEL_PIC_VIDEO)],
        [IBtn(text=t("add_plan"), callback_data="adm_add_item", style="success",
              icon_custom_emoji_id=ICON_ADD_PLAN),
         IBtn(text=t("del_plan"), callback_data="adm_del_item", style="danger",
              icon_custom_emoji_id=ICON_DEL_PLAN)],
        [IBtn(text=t("edit_price_plan"), callback_data="adm_edit_item_price", style="primary",
              icon_custom_emoji_id=ICON_ADD_PLAN)],
        [IBtn(text=t("add_file_link"), callback_data="adm_add_post_media", style="success",
              icon_custom_emoji_id=ICON_ADD_FILE_LINK),
         IBtn(text=t("del_file_link"), callback_data="adm_del_post_media", style="danger",
              icon_custom_emoji_id=ICON_DEL_FILE_LINK)],
        [IBtn(text=t("back"), callback_data="back_admin", style="primary",
              icon_custom_emoji_id=ICON_BACK)],
    ])


def manage_admins_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [IBtn(text=t("view_admins"), callback_data="adm_view_admins", style="success",
              icon_custom_emoji_id=ICON_VIEW_ADMINS)],
        [IBtn(text=t("add_admin"), callback_data="adm_add_admin", style="success",
              icon_custom_emoji_id=ICON_ADD_ADMIN),
         IBtn(text=t("del_admin"), callback_data="adm_del_admin", style="danger",
              icon_custom_emoji_id=ICON_DEL_ADMIN)],
        [IBtn(text=t("back"), callback_data="back_admin", style="primary",
              icon_custom_emoji_id=ICON_BACK)],
    ])


def maintenance_kb():
    is_closed = get_setting("maintenance", "0") == "1"
    status_label = (
        f'<tg-emoji emoji-id="{ICON_MAINT_CLOSE}">🔴</tg-emoji> <b>CLOSED (បិទ)</b>'
        if is_closed
        else f'<tg-emoji emoji-id="{ICON_MAINT_OPEN}">🟢</tg-emoji> <b>OPEN (បើកដំណើរការ)</b>'
    )

    text = (
        f'<tg-emoji emoji-id="{ICON_MAINT_TITLE}">🛠️</tg-emoji> <b>BOT MAINTENANCE</b>\n'
        f"━━━━━━━━━━━━━━━━━━━\n"
        f'<tg-emoji emoji-id="{ICON_MAINT_STATUS}">🚦</tg-emoji> ស្ថានភាពបច្ចុប្បន្ន៖ {status_label}\n\n'
        f'<tg-emoji emoji-id="{ICON_MAINT_OPEN}">🟢</tg-emoji> • <b>Open</b> : បើកឱ្យ User ទិញទំនិញធម្មតា\n'
        f'<tg-emoji emoji-id="{ICON_MAINT_CLOSE}">🔴</tg-emoji> • <b>Close</b> : បិទ Bot (ពេល User ចុច Buy Now នឹងលោត "Bot Update សូមរងចាំ")\n'
        f"━━━━━━━━━━━━━━━━━━━"
    )

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [IBtn(text="Open", callback_data="adm_maint_open", style="success",
              icon_custom_emoji_id=ICON_MAINT_OPEN),
         IBtn(text="Close", callback_data="adm_maint_close", style="danger",
              icon_custom_emoji_id=ICON_MAINT_CLOSE)],
        [IBtn(text="Back", callback_data="back_admin", style="primary",
              icon_custom_emoji_id=ICON_BACK)],
    ])
    return text, kb


MANAGE_PRODUCTS_TEXT = "<b>Manage Products & Items</b>"
ADMIN_PANEL_TEXT = "<b>ADMIN PANEL</b>"


# ====================================================================================================
# [ QR CODE GENERATION ]
# ====================================================================================================

def render_khqr_png(qr_string: str) -> Optional[io.BytesIO]:
    if not qr_string:
        return None
    try:
        qr = qrcode.QRCode(
            version=None,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=10,
            border=2,
        )
        qr.add_data(qr_string)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        buf.seek(0)
        return buf
    except Exception as e:
        logger.error(f"QRCode render failed: {e}")
        return None


# ====================================================================================================
# [ KHQR API ]
# ====================================================================================================

PAID_STATUSES = {"paid", "success", "completed", "approved", "successful"}
FAILED_STATUSES = {"expired", "failed", "underpaid", "cancelled", "canceled", "rejected"}


async def khqr_create_payment(amount: float) -> Dict[str, Any]:
    headers = {
        "Authorization": f"Bearer {KHQR_API_KEY}",
        "Content-Type": "application/json",
    }
    try:
        amt = round(float(amount), 2)
    except (TypeError, ValueError):
        return {"ok": False, "error_text": "Invalid amount"}

    if amt < 0.01:
        return {"ok": False, "error_text": "Amount too small (min $0.01)"}

    payload = {"amount": amt}

    try:
        async with get_http().post(KHQR_CREATE_URL, json=payload, headers=headers) as resp:
            raw_text = await resp.text()
            try:
                data = json.loads(raw_text)
            except Exception:
                logger.warning(f"KHQR create non-JSON [{resp.status}]: {raw_text[:200]}")
                return {"ok": False, "error_text": f"HTTP {resp.status}: invalid JSON response"}

            if not isinstance(data, dict):
                return {"ok": False, "error_text": "Malformed API response"}

            if "ok" not in data:
                data["ok"] = bool(data.get("id") or data.get("qr"))

            logger.info(f"KHQR create [{resp.status}]: ok={data.get('ok')}, id={data.get('id')}, amount=${amt}")

            if not data.get("ok"):
                data.setdefault("error_text", f"HTTP {resp.status}: {data.get('msg') or raw_text[:150]}")
            if data.get("ok") and not data.get("qr"):
                return {"ok": False, "error_text": "API returned ok but missing QR string"}
            return data

    except asyncio.TimeoutError:
        return {"ok": False, "error_text": "Gateway timeout"}
    except aiohttp.ClientError as e:
        return {"ok": False, "error_text": f"Network error: {e}"}
    except Exception as e:
        logger.error(f"KHQR Create Error: {e}", exc_info=True)
        return {"ok": False, "error_text": str(e)}


async def khqr_check_payment(payment_id: str) -> str:
    if not payment_id:
        return ""
    headers = {"Authorization": f"Bearer {KHQR_API_KEY}"}
    try:
        async with get_http().get(
            KHQR_CHECK_URL, headers=headers, params={"id": payment_id}
        ) as resp:
            if resp.status != 200:
                logger.warning(f"KHQR check HTTP {resp.status} for {payment_id}")
                return ""
            try:
                data = await resp.json(content_type=None)
            except Exception:
                return ""
            if not isinstance(data, dict):
                return ""

            payment_obj = data.get("payment") if isinstance(data.get("payment"), dict) else data
            status = str(payment_obj.get("status") or "").strip().lower()
            return status
    except asyncio.TimeoutError:
        return ""
    except Exception as e:
        logger.error(f"KHQR Check Error: {e}")
        return ""


def _mark_processed(payment_id: str) -> bool:
    if not payment_id:
        return True
    now = time.time()
    stale = [k for k, t_val in _processed_payments.items() if now - t_val > 1800]
    for k in stale:
        _processed_payments.pop(k, None)
    if payment_id in _processed_payments:
        return False
    _processed_payments[payment_id] = now
    return True


def _parse_expires_at(expires_at) -> Optional[float]:
    if expires_at is None:
        return None
    if isinstance(expires_at, (int, float)):
        v = float(expires_at)
        return v / 1000 if v > 1e12 else v
    s = str(expires_at).strip()
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except Exception:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%d-%m-%Y %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).timestamp()
        except ValueError:
            pass
    return None


# ====================================================================================================
# [ TELEGRAM MINI APP AUTH & API SERVER (aiohttp.web) ]
# ====================================================================================================

def verify_telegram_init_data(init_data: str) -> Optional[dict]:
    """Verify Telegram WebApp initData using HMAC-SHA256 with BOT_TOKEN."""
    if not init_data or not init_data.strip():
        return None
    try:
        parsed = dict(urllib.parse.parse_qsl(init_data, keep_blank_values=True))
        received_hash = parsed.pop("hash", None)
        if not received_hash:
            return None
        data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
        secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode("utf-8"), hashlib.sha256).digest()
        computed_hash = hmac.new(
            secret_key, data_check_string.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(computed_hash, received_hash):
            return None
        user_json = parsed.get("user")
        if user_json:
            return json.loads(user_json)
        return {}
    except Exception as e:
        logger.warning(f"initData verify error: {e}")
        return None


def get_request_user(request: web.Request) -> Optional[dict]:
    init_data = request.headers.get("X-Telegram-Init-Data", "")
    user = verify_telegram_init_data(init_data)
    if user and user.get("id"):
        uid = int(user["id"])
        db_upsert_user(
            uid,
            first_name=user.get("first_name", ""),
            username=user.get("username", ""),
        )
        return user
    return None


def resolve_web_media_url(val: Optional[str]) -> str:
    s = str(val or "").strip()
    if not s:
        return ""
    if s.startswith("photo:"):
        return f"/api/tgfile/{urllib.parse.quote(s[6:])}"
    if s.startswith("video:"):
        return f"/api/tgfile/{urllib.parse.quote(s[6:])}"
    return s


def detect_url_media_type(url: str) -> str:
    s = str(url or "").strip()
    if re.search(r"(youtube\.com/(watch\?v=|shorts/|embed/)|youtu\.be/)", s, re.I):
        return "youtube"
    if re.search(r"drive\.google\.com/file/d/", s, re.I):
        return "iframe"
    if re.search(r"\.(mp4|webm|mov|m4v|ogg|mkv)(\?.*)?$", s, re.I):
        return "video"
    return "image"


def resolve_web_top_media(cat: dict) -> Optional[dict]:
    tm = cat.get("top_media")
    if isinstance(tm, dict) and tm.get("src"):
        return {"type": tm.get("type", "image"), "src": resolve_web_media_url(tm["src"])}
    md = str(cat.get("media_data") or "").strip()
    if md.startswith("video:"):
        return {"type": "video", "src": f"/api/tgfile/{urllib.parse.quote(md[6:])}"}
    if md.startswith("photo:"):
        return {"type": "image", "src": f"/api/tgfile/{urllib.parse.quote(md[6:])}"}
    if md.startswith("http://") or md.startswith("https://"):
        return {"type": detect_url_media_type(md), "src": md}
    return None


async def fulfill_miniapp_order(session: Dict[str, Any]) -> Dict[str, Any]:
    """Atomically fulfill a paid Mini App order or top-up (idempotent)."""
    async with _payment_lock:
        if session.get("fulfilled"):
            return session["result"]

        payment_id = session["payment_id"]
        if not _mark_processed(payment_id):
            if session.get("result"):
                return session["result"]

        uid = session.get("user_id")
        kind = session.get("kind", "order")

        # --- Balance Top-Up ---
        if kind == "topup":
            amount = round(float(session.get("total", 0.0)), 2)
            new_bal = add_user_balance(uid, amount) if uid else amount
            session["fulfilled"] = True
            session["status"] = "paid"
            session["result"] = {
                "ok": True,
                "status": "paid",
                "kind": "topup",
                "amount": amount,
                "balance": new_bal,
            }
            if uid:
                try:
                    await bot.send_message(
                        int(uid),
                        f"✅ <b>បញ្ចូលទឹកប្រាក់ជោគជ័យ!</b>\n"
                        f"💵 ចំនួនទឹកប្រាក់៖ <b>${amount:.2f}</b>\n"
                        f"💰 សមតុល្យបច្ចុប្បន្ន៖ <b>${new_bal:.2f}</b>",
                    )
                except Exception:
                    pass
            return session["result"]

        # --- Product Order ---
        item_id = int(session["item_id"])
        qty = int(session["qty"])
        total_paid = round(float(session["total"]), 2)
        item = get_item(item_id)
        cat = get_category(item["cat_id"]) if item else None
        prod_name = cat["name"] if cat else session.get("product_name", "Product")
        plan_name = item["name"] if item else session.get("item_name", "Plan")

        stocks = reserve_stock(item_id, qty, sold_to=uid)
        if not stocks:
            session["fulfilled"] = True
            session["status"] = "out_of_stock"
            session["result"] = {
                "ok": False,
                "status": "out_of_stock",
                "error": "Stock ran out right as payment completed. Please contact admin.",
            }
            return session["result"]

        keys_list: List[str] = []
        extracted_urls: List[str] = []
        file_rows = []
        for s in stocks:
            if s[2] == "text":
                k_val = str(s[1]).strip()
                keys_list.append(k_val)
                for u in re.findall(r'https?://[^\s<>"]+|t\.me/[^\s<>"]+', k_val):
                    u_full = u if u.startswith("http") else f"https://{u}"
                    if u_full not in extracted_urls:
                        extracted_urls.append(u_full)
            else:
                file_rows.append(s)
                keys_list.append("[File sent to your Telegram chat]")

        install_link = extract_item_link(item)
        if install_link and install_link not in extracted_urls:
            extracted_urls.append(install_link)
        primary_link = extracted_urls[0] if extracted_urls else ""

        oid = record_order(
            uid or 0,
            item_id,
            plan_name,
            qty,
            total_paid,
            payment_id=payment_id,
            product_name=prod_name,
            delivered_keys=keys_list,
            install_link=primary_link,
        )

        result = {
            "ok": True,
            "status": "paid",
            "kind": "order",
            "order_id": f"INV-{oid:05d}",
            "product_name": prod_name,
            "plan_name": plan_name,
            "qty": qty,
            "total": total_paid,
            "keys": keys_list,
            "install_link": primary_link,
        }
        session["fulfilled"] = True
        session["status"] = "paid"
        session["result"] = result

        # Also send keys directly to Telegram chat + notify order group
        if uid:
            run_bg_task(
                _notify_miniapp_delivery(
                    uid=int(uid),
                    user_snapshot=session.get("user_snapshot") or {"id": uid},
                    item=item,
                    prod_name=prod_name,
                    plan_name=plan_name,
                    qty=qty,
                    total_paid=total_paid,
                    keys_list=keys_list,
                    file_rows=file_rows,
                    extracted_urls=extracted_urls,
                )
            )
        return result


async def _notify_miniapp_delivery(
    uid: int,
    user_snapshot: dict,
    item: Optional[dict],
    prod_name: str,
    plan_name: str,
    qty: int,
    total_paid: float,
    keys_list: List[str],
    file_rows: list,
    extracted_urls: List[str],
):
    # Send any attached stock files to Telegram DM
    for s in file_rows:
        try:
            m_type, m_id = s[1].split(":", 1)
            if m_type == "photo":
                await bot.send_photo(uid, m_id, caption="នេះគឺជាឯកសាររបស់អ្នក!")
            elif m_type == "video":
                await bot.send_video(uid, m_id, caption="នេះគឺជាឯកសាររបស់អ្នក!")
            elif m_type == "document":
                await bot.send_document(uid, m_id, caption="នេះគឺជាឯកសាររបស់អ្នក!")
        except Exception as e:
            logger.warning(f"MiniApp send file DM failed: {e}")

    keys_formatted = "\n".join(f"- <code>{html.escape(k)}</code>" for k in keys_list)
    link_display = (
        "\n".join(f'- 👉 <a href="{u}">{u}</a>' for u in extracted_urls)
        if extracted_urls
        else "- <i>(គ្មានលីងបន្ថែមទេ)</i>"
    )
    msg = (
        f'<tg-emoji emoji-id="{ICON_BUY_SUCCESS}">✅</tg-emoji> <b>ទំនិញបានជោគជ័យ (Mini App)</b>\n\n'
        f'📦 <b>ទំនិញ៖</b> {html.escape(prod_name)} — {html.escape(plan_name)}\n'
        f'<tg-emoji emoji-id="{ICON_KEY_LIST}">🔑</tg-emoji> <b>បញ្ជី Key របស់អ្នក [ សរុប {qty} Key ]</b>\n'
        f"{keys_formatted}\n\n"
        f'<tg-emoji emoji-id="{ICON_THANK_YOU}">🙏</tg-emoji> <b>អរគុណសម្រាប់ការទិញទំនិញ</b>\n\n'
        f'<tg-emoji emoji-id="{ICON_INSTALL_LINK}">📲</tg-emoji> <b>ចុចលីងខាងក្រោមដើម្បីដំឡើង</b>\n'
        f"{link_display}"
    )
    link_buttons = [
        [IBtn(text="ចុចទីនេះដើម្បីដំឡើង" if len(extracted_urls) == 1 else f"ចុចទីនេះដើម្បីដំឡើង {idx}",
              url=u, icon_custom_emoji_id=ICON_INSTALL_BTN)]
        for idx, u in enumerate(extracted_urls, 1)
    ]
    try:
        await bot.send_message(
            uid,
            msg,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=link_buttons) if link_buttons else None,
            link_preview_options=LinkPreviewOptions(is_disabled=False),
        )
    except Exception as e:
        logger.warning(f"MiniApp DM delivery failed for {uid}: {e}")

    if item:
        await _send_order_notifications(uid, user_snapshot, plan_name, total_paid, qty, item["id"])


async def _poll_miniapp_payment(payment_id: str):
    """Background poller so even if user closes Mini App after paying, keys still arrive in Telegram DM."""
    timeout = time.time() + 550
    while time.time() < timeout:
        session = _miniapp_sessions.get(payment_id)
        if not session or session.get("fulfilled") or payment_id in cancelled_payments:
            return
        status = await khqr_check_payment(payment_id)
        if status in PAID_STATUSES:
            await fulfill_miniapp_order(session)
            return
        if status in FAILED_STATUSES:
            session["status"] = status
            return
        await asyncio.sleep(2.0)


# ---- Web Middleware & Handlers ----

@web.middleware
async def cors_middleware(request: web.Request, handler):
    if request.method == "OPTIONS":
        resp = web.Response(status=204)
    else:
        try:
            resp = await handler(request)
        except web.HTTPException as ex:
            resp = ex
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization, X-Telegram-Init-Data"
    return resp


async def web_index(request: web.Request):
    for path in HTML_CANDIDATES:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                content = f.read()
            return web.Response(text=content, content_type="text/html", charset="utf-8")
    return web.Response(
        text="<h1>index.html not found</h1><p>Place index.html in the same folder as bot.py</p>",
        content_type="text/html",
        status=404,
    )


async def web_health(request: web.Request):
    return web.json_response({"ok": True, "service": "SINA STORE Mini App", "time": int(time.time())})


async def api_get_store(request: web.Request):
    tg_user = get_request_user(request)
    uid = int(tg_user["id"]) if tg_user and tg_user.get("id") else 0
    is_res = is_user_reseller(uid) if uid else False
    is_adm = is_admin_user(uid) if uid else False
    balance = get_user_balance(uid) if uid else 0.0

    data = _load_db()
    settings = data["settings"]
    products = []
    for c in data["categories"]:
        c_items = get_items(c["id"])
        durations = []
        for it in c_items:
            is_unlim = is_item_unlimited(it["id"])
            st_count = count_stock(it["id"])
            eff_price = get_item_price(it, is_res)
            durations.append({
                "id": str(it["id"]),
                "item_id": it["id"],
                "label": it["name"],
                "price": round(eff_price, 2),
                "regular_price": round(float(it.get("price", 0.0)), 2),
                "reseller_price": round(float(it.get("reseller_price", it.get("price", 0.0))), 2),
                "afterBuyLink": extract_item_link(it),
                "is_unlimited": is_unlim,
                "stock_count": 9999 if is_unlim else st_count,
            })
        products.append({
            "id": str(c["id"]),
            "cat_id": c["id"],
            "name": c["name"],
            "icon": "fas fa-box-open",
            "iconBg": "#1d63ff",
            "image": resolve_web_media_url(c.get("image", "")),
            "cardBg": c.get("card_bg", "linear-gradient(180deg, #dbeafe 0%, #ffffff 65%)"),
            "topMedia": resolve_web_top_media(c),
            "durations": durations,
        })

    def_media = settings.get("default_product_media")
    resolved_def_media = None
    if isinstance(def_media, dict) and def_media.get("src"):
        resolved_def_media = {"type": def_media.get("type", "image"), "src": resolve_web_media_url(def_media["src"])}

    return web.json_response({
        "ok": True,
        "store": {
            "botName": settings.get("bot_name", "SINA STORE"),
            "contactAdmin": settings.get("contact_admin", "@kingSina169"),
            "maintenance": settings.get("maintenance", "0") == "1",
            "profileImg": resolve_web_media_url(settings.get("profile_img", "")),
            "bannerImg": resolve_web_media_url(settings.get("banner_img", "")),
            "defaultProductMedia": resolved_def_media,
            "products": products,
        },
        "user": {
            "id": uid,
            "first_name": (tg_user or {}).get("first_name", "Guest"),
            "username": (tg_user or {}).get("username", ""),
            "is_admin": is_adm,
            "is_reseller": is_res,
            "balance": balance,
            "in_telegram": bool(uid),
        },
    })


async def api_get_invoices(request: web.Request):
    tg_user = get_request_user(request)
    if not tg_user or not tg_user.get("id"):
        return web.json_response({"ok": True, "invoices": []})
    uid = int(tg_user["id"])
    orders = get_user_orders(uid, limit=40)
    invoices = []
    for o in orders:
        keys = o.get("delivered_keys") or []
        invoices.append({
            "id": f"INV-{o['id']:05d}",
            "product": o.get("product_name") or "Product",
            "duration": f"{o.get('item_name', '')} (x{o.get('qty', 1)})",
            "price": round(float(o.get("total", 0.0)), 2),
            "stockData": "\n".join(keys) if keys else "(Sent to Telegram chat)",
            "link": o.get("install_link", ""),
            "date": o.get("created_at", ""),
        })
    return web.json_response({"ok": True, "invoices": invoices})


async def api_create_order(request: web.Request):
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "Invalid JSON body"}, status=400)

    tg_user = get_request_user(request)
    uid = int(tg_user["id"]) if tg_user and tg_user.get("id") else 0
    is_adm = is_admin_user(uid) if uid else False
    is_res = is_user_reseller(uid) if uid else False

    if get_setting("maintenance", "0") == "1" and not is_adm:
        return web.json_response({"ok": False, "error": "Bot Update សូមរងចាំ (Maintenance Mode)"}, status=503)

    kind = str(body.get("kind", "order")).strip().lower()
    pay_method = str(body.get("pay_method", "khqr")).strip().lower()

    if kind == "topup":
        try:
            amount = round(float(body.get("amount", 0)), 2)
        except (TypeError, ValueError):
            return web.json_response({"ok": False, "error": "Invalid top-up amount"}, status=400)
        if amount < 0.01:
            return web.json_response({"ok": False, "error": "Minimum top-up is $0.01"}, status=400)

        res = await khqr_create_payment(amount)
        if not res or not res.get("ok"):
            err = (res or {}).get("error_text") or (res or {}).get("msg") or "KHQR gateway error"
            return web.json_response({"ok": False, "error": err}, status=502)

        payment_id = str(res.get("id"))
        qr_string = str(res.get("qr") or "")
        expires_ts = _parse_expires_at(res.get("expires_at")) or (time.time() + 540)
        _miniapp_sessions[payment_id] = {
            "payment_id": payment_id,
            "kind": "topup",
            "user_id": uid,
            "user_snapshot": tg_user or {"id": uid},
            "total": amount,
            "created_at": time.time(),
            "expires_ts": expires_ts,
            "fulfilled": False,
            "status": "pending",
        }
        run_bg_task(_poll_miniapp_payment(payment_id))
        return web.json_response({
            "ok": True,
            "payment_id": payment_id,
            "qr": qr_string,
            "qr_image": f"https://api.qrserver.com/v1/create-qr-code/?size=240x240&margin=6&data={urllib.parse.quote(qr_string)}",
            "amount": amount,
            "expires_in": max(60, int(expires_ts - time.time())),
            "aba_deeplink": res.get("aba_deeplink", ""),
        })

    # --- Product Order ---
    try:
        item_id = int(body.get("item_id"))
        qty = int(body.get("qty", 1))
    except (TypeError, ValueError):
        return web.json_response({"ok": False, "error": "Invalid item_id or qty"}, status=400)

    if qty < 1 or qty > 100:
        return web.json_response({"ok": False, "error": "Quantity must be between 1 and 100"}, status=400)

    item = get_item(item_id)
    if not item:
        return web.json_response({"ok": False, "error": "Package not found"}, status=404)

    if not has_stock(item_id, qty):
        return web.json_response({"ok": False, "error": f"Not enough stock (available: {count_stock(item_id)})"}, status=400)

    cat = get_category(item["cat_id"])
    prod_name = cat["name"] if cat else "Product"
    u_price = get_item_price(item, is_res)
    total = round(u_price * qty, 2)

    # Pay with Balance (if requested and authenticated in Telegram)
    if pay_method == "balance":
        if not uid:
            return web.json_response({"ok": False, "error": "Please open inside Telegram to pay with Balance"}, status=401)
        bal = get_user_balance(uid)
        if bal < total:
            return web.json_response({"ok": False, "error": f"Insufficient balance (${bal:.2f} < ${total:.2f})"}, status=400)
        add_user_balance(uid, -total)
        pay_id = f"BAL-{uid}-{int(time.time() * 1000)}"
        session = {
            "payment_id": pay_id,
            "kind": "order",
            "user_id": uid,
            "user_snapshot": tg_user or {"id": uid},
            "item_id": item_id,
            "product_name": prod_name,
            "item_name": item["name"],
            "qty": qty,
            "total": total,
            "created_at": time.time(),
            "fulfilled": False,
            "status": "pending",
        }
        _miniapp_sessions[pay_id] = session
        result = await fulfill_miniapp_order(session)
        result["balance"] = get_user_balance(uid)
        return web.json_response(result)

    # Pay with ABA KHQR
    res = await khqr_create_payment(total)
    if not res or not res.get("ok"):
        err = (res or {}).get("error_text") or (res or {}).get("msg") or "KHQR gateway error"
        return web.json_response({"ok": False, "error": err}, status=502)

    payment_id = str(res.get("id"))
    qr_string = str(res.get("qr") or "")
    expires_ts = _parse_expires_at(res.get("expires_at")) or (time.time() + 540)

    _miniapp_sessions[payment_id] = {
        "payment_id": payment_id,
        "kind": "order",
        "user_id": uid,
        "user_snapshot": tg_user or {"id": uid},
        "item_id": item_id,
        "product_name": prod_name,
        "item_name": item["name"],
        "qty": qty,
        "total": total,
        "created_at": time.time(),
        "expires_ts": expires_ts,
        "fulfilled": False,
        "status": "pending",
    }
    run_bg_task(_poll_miniapp_payment(payment_id))

    return web.json_response({
        "ok": True,
        "payment_id": payment_id,
        "qr": qr_string,
        "qr_image": f"https://api.qrserver.com/v1/create-qr-code/?size=240x240&margin=6&data={urllib.parse.quote(qr_string)}",
        "amount": total,
        "product_name": prod_name,
        "plan_name": item["name"],
        "qty": qty,
        "expires_in": max(60, int(expires_ts - time.time())),
        "aba_deeplink": res.get("aba_deeplink", ""),
    })


async def api_order_status(request: web.Request):
    payment_id = request.query.get("id", "").strip()
    if not payment_id:
        return web.json_response({"ok": False, "error": "Missing payment id"}, status=400)

    session = _miniapp_sessions.get(payment_id)
    if not session:
        return web.json_response({"ok": False, "status": "not_found", "error": "Session not found"}, status=404)

    if session.get("fulfilled"):
        return web.json_response(session["result"])

    if payment_id in cancelled_payments:
        return web.json_response({"ok": True, "status": "cancelled"})

    status = await khqr_check_payment(payment_id)
    if status in PAID_STATUSES:
        result = await fulfill_miniapp_order(session)
        return web.json_response(result)

    if status in FAILED_STATUSES:
        session["status"] = status
        return web.json_response({"ok": True, "status": status})

    return web.json_response({"ok": True, "status": "pending"})


async def api_cancel_order(request: web.Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    payment_id = str(body.get("payment_id", "")).strip()
    if payment_id:
        cancelled_payments.add(payment_id)
    return web.json_response({"ok": True})


# ---- Telegram File Proxy (Disk-Cached + Full HTTP Range / 206 Streaming for Mobile Video) ----

TG_MEDIA_CACHE_DIR = os.path.join("/tmp", "sina_tg_media_cache")
os.makedirs(TG_MEDIA_CACHE_DIR, exist_ok=True)
_tg_file_meta: Dict[str, Tuple[str, str, float]] = {}  # file_id -> (filepath, content_type, ts)
_tg_download_locks: Dict[str, asyncio.Lock] = {}


def _cleanup_media_cache():
    try:
        entries = []
        total_size = 0
        for name in os.listdir(TG_MEDIA_CACHE_DIR):
            fp = os.path.join(TG_MEDIA_CACHE_DIR, name)
            if os.path.isfile(fp):
                st = os.stat(fp)
                total_size += st.st_size
                entries.append((st.st_mtime, st.st_size, fp))
        if len(entries) > 40 or total_size > 150 * 1024 * 1024:
            entries.sort()
            for _, sz, fp in entries[: max(1, len(entries) // 3)]:
                try:
                    os.remove(fp)
                except Exception:
                    pass
    except Exception:
        pass


def _guess_mime_and_ext(file_path: str) -> Tuple[str, str]:
    fp = (file_path or "").lower()
    if fp.endswith(".png"):
        return "image/png", ".png"
    if fp.endswith(".webp"):
        return "image/webp", ".webp"
    if fp.endswith(".gif"):
        return "image/gif", ".gif"
    if fp.endswith(".mp4") or fp.endswith(".m4v"):
        return "video/mp4", ".mp4"
    if fp.endswith(".mov"):
        return "video/mp4", ".mp4"
    if fp.endswith(".webm"):
        return "video/webm", ".webm"
    if fp.endswith(".mkv"):
        return "video/x-matroska", ".mkv"
    return "image/jpeg", ".jpg"


async def api_tg_file(request: web.Request):
    file_id = request.match_info.get("file_id", "").strip()
    if not file_id:
        return web.Response(status=404)

    safe_hash = hashlib.sha256(file_id.encode("utf-8")).hexdigest()[:32]
    now = time.time()

    meta = _tg_file_meta.get(file_id)
    if meta and os.path.exists(meta[0]) and (now - meta[2] < 86400):
        return web.FileResponse(
            path=meta[0],
            headers={
                "Content-Type": meta[1],
                "Cache-Control": "public, max-age=86400",
                "Accept-Ranges": "bytes",
            },
        )

    lock = _tg_download_locks.setdefault(safe_hash, asyncio.Lock())
    async with lock:
        meta = _tg_file_meta.get(file_id)
        if meta and os.path.exists(meta[0]) and (time.time() - meta[2] < 86400):
            return web.FileResponse(
                path=meta[0],
                headers={
                    "Content-Type": meta[1],
                    "Cache-Control": "public, max-age=86400",
                    "Accept-Ranges": "bytes",
                },
            )

        try:
            tg_file = await bot.get_file(file_id)
            if not tg_file or not tg_file.file_path:
                return web.Response(status=404)
            ctype, ext = _guess_mime_and_ext(tg_file.file_path)
            cache_path = os.path.join(TG_MEDIA_CACHE_DIR, f"{safe_hash}{ext}")
            tmp_path = cache_path + ".part"

            url = f"https://api.telegram.org/file/bot{BOT_TOKEN}/{tg_file.file_path}"
            dl_timeout = aiohttp.ClientTimeout(total=120, connect=20, sock_read=60)
            async with get_http().get(url, timeout=dl_timeout) as resp:
                if resp.status != 200:
                    return web.Response(status=404)
                with open(tmp_path, "wb") as out_f:
                    async for chunk in resp.content.iter_chunked(65536):
                        out_f.write(chunk)
            os.replace(tmp_path, cache_path)
            _tg_file_meta[file_id] = (cache_path, ctype, time.time())
            _cleanup_media_cache()

            return web.FileResponse(
                path=cache_path,
                headers={
                    "Content-Type": ctype,
                    "Cache-Control": "public, max-age=86400",
                    "Accept-Ranges": "bytes",
                },
            )
        except Exception as e:
            logger.warning(f"api_tg_file failed for {file_id}: {e}")
            return web.Response(status=404)


def create_web_app() -> web.Application:
    app = web.Application(client_max_size=15 * 1024 * 1024, middlewares=[cors_middleware])
    app.router.add_get("/", web_index)
    app.router.add_get("/health", web_health)
    app.router.add_get("/api/store", api_get_store)
    app.router.add_get("/api/invoices", api_get_invoices)
    app.router.add_post("/api/order/create", api_create_order)
    app.router.add_get("/api/order/status", api_order_status)
    app.router.add_post("/api/order/cancel", api_cancel_order)
    app.router.add_get("/api/tgfile/{file_id}", api_tg_file)
    return app


# ====================================================================================================
# [ FSM STATES ]
# ====================================================================================================

class OrderFSM(StatesGroup):
    custom_qty = State()


class AdminAddCat(StatesGroup):
    name = State()


class AdminEditCatName(StatesGroup):
    cat_id = State()
    name = State()


class AdminAddItem(StatesGroup):
    cat_id = State()
    name = State()
    price = State()
    reseller_price = State()
    icon = State()


class AdminEditItemName(StatesGroup):
    item_id = State()
    name = State()


class AdminEditItemPrice(StatesGroup):
    item_id = State()
    price = State()
    reseller_price = State()


class AdminAddStock(StatesGroup):
    item_id = State()
    mode = State()
    keys = State()


class AdminBroadcast(StatesGroup):
    msg = State()


class AdminReseller(StatesGroup):
    add_id = State()
    del_id = State()


class AdminAdmin(StatesGroup):
    add_id = State()
    del_id = State()


class AdminGroup(StatesGroup):
    add_id = State()


class AdminMiniApp(StatesGroup):
    url = State()
    profile_img = State()
    banner_img = State()
    prod_img = State()
    prod_video = State()


class AdminStartMedia(StatesGroup):
    media = State()


class AdminCatMedia(StatesGroup):
    cat_id = State()
    media = State()


class AdminPostMedia(StatesGroup):
    item_id = State()
    media = State()


# ====================================================================================================
# [ GLOBAL CANCEL ]
# ====================================================================================================

@dp.callback_query(F.data == "cancel_action")
@auto_answer()
async def cancel_action_handler(call: CallbackQuery, state: FSMContext):
    current_state = await state.get_state()
    state_data = await state.get_data()
    await state.clear()
    await cancel_and_delete_user_qr(call.from_user.id)
    try:
        await call.message.delete()
    except Exception:
        pass

    if current_state == OrderFSM.custom_qty.state:
        item_id = state_data.get("item_id")
        if item_id:
            await render_checkout(call, item_id, 1, is_edit=False)
        else:
            await send_categories(call)
        return

    if is_admin_user(call.from_user.id):
        await bot.send_message(call.message.chat.id, ADMIN_PANEL_TEXT, reply_markup=admin_main_kb())
    else:
        await send_categories(call)


@dp.callback_query(F.data.startswith("cancelpay_"))
async def cancel_payment_handler(call: CallbackQuery, state: FSMContext):
    payment_id = call.data.split("_", 1)[1]
    final_status = await khqr_check_payment(payment_id)
    if final_status and final_status.lower() in PAID_STATUSES:
        return await quick_answer(call, "⚠️ ការទូទាត់បានជោគជ័យរួចហើយ! សូមរង់ចាំទំនិញ...", show_alert=True)

    cancelled_payments.add(payment_id)
    _active_user_qrs.pop(call.from_user.id, None)
    await quick_answer(call)
    await state.clear()

    try:
        await call.message.delete()
    except Exception:
        pass

    rk = get_main_reply_kb(call.from_user.id)
    await bot.send_message(
        call.message.chat.id,
        f'<tg-emoji emoji-id="{ICON_PAY_CANCELLED}">❌</tg-emoji> <b>Payment cancelled.</b>',
        reply_markup=rk,
    )
    await send_categories(call)


@dp.message(Command("cancel"))
async def cmd_cancel(msg: Message, state: FSMContext):
    await state.clear()
    await cancel_and_delete_user_qr(msg.from_user.id)
    rk = get_main_reply_kb(msg.from_user.id)
    await msg.answer(
        f'<tg-emoji emoji-id="{ICON_PAY_CANCELLED}">❌</tg-emoji> <b>Payment cancelled.</b>',
        reply_markup=rk,
    )


# ====================================================================================================
# [ START ]
# ====================================================================================================

@dp.message(CommandStart())
async def cmd_start(msg: Message, state: FSMContext):
    await state.clear()
    await cancel_and_delete_user_qr(msg.from_user.id)
    raw_fname = msg.from_user.first_name or "Unknown"
    fname = html.escape(raw_fname)
    uname = msg.from_user.username or ""

    db_upsert_user(msg.from_user.id, first_name=raw_fname, username=uname)

    rk = get_main_reply_kb(msg.from_user.id)
    mini_url = get_mini_app_url()

    e_hello = tg_emoji(ICON_HELLO, "👋")
    e_store = tg_emoji(ICON_STORE, "🏪")

    text = (
        f"{e_hello} <b>សួស្ដី {fname}</b>\n"
        f"{e_store} ស្វាគមន៍មកកាន់ហាង <b>{html.escape(str(get_setting('bot_name', 'SINA STORE')))}</b>\n"
        f"សូមចុចប៊ូតុង <b>SINA STORE</b> ខាងក្រោមដើម្បីចូលទិញទំនិញ។"
    )

    inline_kb = None
    if mini_url:
        inline_kb = InlineKeyboardMarkup(inline_keyboard=[
            [IBtn(text="🛍 បើកហាង SINA STORE (Mini App)", web_app=WebAppInfo(url=mini_url), style="primary",
                  icon_custom_emoji_id=ICON_STORE)],
        ])

    start_media = get_setting("start_media")
    if start_media:
        try:
            m_type, m_id = start_media.split(":", 1)
            if m_type == "photo":
                await msg.answer_photo(m_id, caption=text, reply_markup=rk)
                if inline_kb:
                    await msg.answer("👇 ចុចប៊ូតុងខាងក្រោមដើម្បីបើកហាង៖", reply_markup=inline_kb)
                return
            elif m_type == "video":
                await msg.answer_video(m_id, caption=text, reply_markup=rk)
                if inline_kb:
                    await msg.answer("👇 ចុចប៊ូតុងខាងក្រោមដើម្បីបើកហាង៖", reply_markup=inline_kb)
                return
        except Exception as e:
            logger.warning(f"start_media send failed: {e}")

    await msg.answer(text, reply_markup=rk)
    if inline_kb:
        await msg.answer("👇 ចុចប៊ូតុងខាងក្រោមដើម្បីបើកហាង៖", reply_markup=inline_kb)


# ====================================================================================================
# [ SHOP FLOW ]
# ====================================================================================================

@dp.message(F.text == "ទិញឥឡូវនេះ")
@dp.message(Command("buy"))
async def shop_categories(msg: Message, state: FSMContext):
    if get_setting("maintenance", "0") == "1" and not is_admin_user(msg.from_user.id):
        return await msg.answer("Bot Update សូមរងចាំ")

    await state.clear()
    await cancel_and_delete_user_qr(msg.from_user.id)
    await send_categories(msg)


async def send_categories(event):
    cats = get_categories()
    if not cats:
        txt = "មិនទាន់បង្កើតទំនិញនោះឡើយទេ"
        if isinstance(event, CallbackQuery):
            return await safe_edit_or_send(event, txt)
        return await event.answer(txt)

    kb = []
    mini_url = get_mini_app_url()
    if mini_url:
        kb.append([IBtn(text="🛍 បើក Mini App Store", web_app=WebAppInfo(url=mini_url),
                        style="success", icon_custom_emoji_id=ICON_STORE)])
    for c in cats:
        kb.append([IBtn(text=c[1], callback_data=f"sel_cat_{c[0]}",
                        style="primary", icon_custom_emoji_id=c[2])])
    contact = get_setting("contact_admin", "") or ""
    owner_url = f"https://t.me/{contact.lstrip('@')}" if contact.startswith("@") else f"tg://user?id={OWNER_ID}"
    kb.append([IBtn(text="Contact Admin", url=owner_url, style="success",
                    icon_custom_emoji_id="5443038326535759644")])
    text = '<tg-emoji emoji-id="6284847737548578337">🛒</tg-emoji> <b>សូមជ្រើសរើសប្រភេទខាងក្រោម</b>'
    mk = InlineKeyboardMarkup(inline_keyboard=kb)

    if isinstance(event, CallbackQuery):
        await safe_edit_or_send(event, text, mk)
    else:
        await event.answer(text, reply_markup=mk)


@dp.callback_query(F.data.startswith("sel_cat_"))
async def shop_items(call: CallbackQuery):
    if get_setting("maintenance", "0") == "1" and not is_admin_user(call.from_user.id):
        return await quick_answer(call, "Bot Update សូមរងចាំ", show_alert=True)
    await quick_answer(call)

    try:
        cat_id = int(call.data.split("_")[2])
    except (ValueError, IndexError):
        return
    cat = get_category(cat_id)
    if not cat:
        return
    items = get_items(cat_id)

    uid = call.from_user.id
    is_res = is_user_reseller(uid)

    kb = []
    for i in items:
        is_unlim = is_item_unlimited(i["id"])
        stock_count = count_stock(i["id"])
        effective_price = get_item_price(i, is_res)

        price_part = f"(${effective_price:.2f} reseller)" if is_res else f"(${effective_price:.2f})"

        if is_unlim:
            stock_part = "[Stock : Unlimited]"
            btn_style = "success"
        elif stock_count > 0:
            stock_part = f"[Stock : {stock_count}]"
            btn_style = "success"
        else:
            stock_part = "[Stock : Out]"
            btn_style = "danger"

        btn_text = f"{i['name']} {price_part} {stock_part}"
        kb.append([IBtn(text=btn_text, callback_data=f"sel_item_{i['id']}",
                        style=btn_style, icon_custom_emoji_id=i.get("icon"))])

    kb.append([IBtn(text="Back", callback_data="back_to_cat",
                    style="danger", icon_custom_emoji_id="5352759161945867747")])
    mk = InlineKeyboardMarkup(inline_keyboard=kb)
    text = f"<b>{format_cat_html(cat)}</b>"

    if cat.get("media_data"):
        try:
            await call.message.delete()
        except Exception:
            pass
        try:
            m_type, m_id = cat["media_data"].split(":", 1)
            if m_type == "photo":
                await bot.send_photo(call.message.chat.id, m_id, caption=text, reply_markup=mk)
            elif m_type == "video":
                await bot.send_video(call.message.chat.id, m_id, caption=text, reply_markup=mk)
            else:
                raise ValueError
        except Exception:
            await bot.send_message(call.message.chat.id, text, reply_markup=mk)
        return

    await safe_edit_or_send(call, text, mk)


@dp.callback_query(F.data == "back_to_cat")
@auto_answer()
async def back_to_cat_handler(call: CallbackQuery):
    await send_categories(call)


@dp.callback_query(F.data.startswith("sel_item_"))
async def pre_checkout_item(call: CallbackQuery, state: FSMContext):
    if get_setting("maintenance", "0") == "1" and not is_admin_user(call.from_user.id):
        return await quick_answer(call, "Bot Update សូមរងចាំ", show_alert=True)
    await quick_answer(call)

    try:
        item_id = int(call.data.split("_")[2])
    except (ValueError, IndexError):
        return
    if not has_stock(item_id, 1):
        return await bot.send_message(
            call.message.chat.id,
            f'<tg-emoji emoji-id="{ICON_STOCK_OUT}">⚠️</tg-emoji> <b>Stock Out! Please try again later.</b>',
        )
    await render_checkout(call, item_id, 1, is_edit=True)


@dp.callback_query(F.data.startswith("setqty_"))
async def ask_custom_qty(call: CallbackQuery, state: FSMContext):
    if get_setting("maintenance", "0") == "1" and not is_admin_user(call.from_user.id):
        return await quick_answer(call, "Bot Update សូមរងចាំ", show_alert=True)
    await quick_answer(call)

    try:
        item_id = int(call.data.split("_")[1])
    except (ValueError, IndexError):
        return
    await state.update_data(item_id=item_id, msg_id=call.message.message_id)
    try:
        await call.message.edit_text("សូមវាយបញ្ចូលចំនួនដែលអ្នកចង់ទិញ (ជាលេខ):", reply_markup=cancel_inline())
    except Exception:
        pass
    await state.set_state(OrderFSM.custom_qty)


@dp.message(OrderFSM.custom_qty)
async def process_custom_qty(msg: Message, state: FSMContext):
    data = await state.get_data()
    try:
        qty = int((msg.text or "").strip())
        if qty <= 0:
            raise ValueError
    except Exception:
        return await msg.answer("❌ សូមបញ្ចូលចំនួនជាលេខត្រឹមត្រូវ!", reply_markup=cancel_inline())
    try:
        await msg.delete()
    except Exception:
        pass
    await render_checkout(msg, data["item_id"], qty, is_edit=False, old_msg_id=data.get("msg_id"))
    await state.clear()


async def render_checkout(event, item_id, qty, is_edit=True, old_msg_id=None):
    uid = event.from_user.id
    chat_id = (
        event.message.chat.id
        if isinstance(event, CallbackQuery) and event.message
        else (event.chat.id if isinstance(event, Message) else event.from_user.id)
    )

    is_res = is_user_reseller(uid)
    item = get_item(item_id)
    if not item:
        return

    cat = get_category(item.get("cat_id"))

    u_price = get_item_price(item, is_res)
    total = u_price * qty
    is_unlim = is_item_unlimited(item_id)
    stock_count = count_stock(item_id)
    stock_display = "Unlimited" if is_unlim else str(stock_count)

    pay_enabled = True if is_unlim else (stock_count >= qty and stock_count > 0)

    safe_cat_name = format_cat_html(cat)
    safe_item_name = format_item_html(item)

    text = (
        f'<tg-emoji emoji-id="{ICON_CONFIRM_TITLE}">🛒</tg-emoji> <b>សូមជ្រើសរើស វិធីទូទាត់ប្រាក់</b>\n'
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f'<tg-emoji emoji-id="5312361253610475399">📦</tg-emoji> <b>ឈ្មោះទំនិញ៖</b> {safe_cat_name}\n'
        f'<tg-emoji emoji-id="5382194935057372936">🏷</tg-emoji> <b>រយៈពេល៖</b> {safe_item_name}\n'
        f'<tg-emoji emoji-id="6228765605080605101">💵</tg-emoji> <b>តម្លៃ៖</b> ${u_price:.2f}\n'
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f'<tg-emoji emoji-id="{ICON_CONFIRM_QTY}">🔢</tg-emoji> <b>ចំនួន key កំណត់៖</b> {qty}\n'
        f'<tg-emoji emoji-id="6228765605080605101">💰</tg-emoji> <b>តម្លៃសរុប៖</b> ${total:.2f}\n'
        f'<tg-emoji emoji-id="6269366244462301331">📊</tg-emoji> <b>ចំនួនស្តុក៖</b> {stock_display}\n\n'
        f'តើអ្នកចង់ទិញទំនិញនេះមែនសូមចុច " ទូទាត់ប្រាក់ " ដើម្បីបង់ប្រាក់ !'
    )

    kb_rows = [[IBtn(text="វាយចំនួន key ផ្ទាល់ខ្លួន", callback_data=f"setqty_{item_id}",
                     style="primary", icon_custom_emoji_id="5258215635996908355")]]

    if pay_enabled:
        kb_rows.append([IBtn(text=f"ទូទាត់ប្រាក់ [${total:.2f}]", callback_data=f"abapay_{item_id}_{qty}",
                             style="success", icon_custom_emoji_id="6181304696041378504")])
    else:
        kb_rows.append([IBtn(text="ទូទាត់ប្រាក់ (Out of Stock)", callback_data="out_of_stock",
                             style="danger", icon_custom_emoji_id="6316599954026535998")])

    kb_rows.append([IBtn(text="Back", callback_data=f"sel_cat_{item['cat_id']}",
                         style="danger", icon_custom_emoji_id="5352759161945867747")])
    kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)

    if old_msg_id:
        try:
            await bot.delete_message(chat_id, old_msg_id)
        except Exception:
            pass

    if is_edit and isinstance(event, CallbackQuery) and event.message:
        await safe_edit_or_send(event, text, kb)
        return

    await bot.send_message(chat_id, text, reply_markup=kb)


@dp.callback_query(F.data == "out_of_stock")
@auto_answer("Stock Out! Please try again later.", alert=True)
async def out_of_stock_handler(call: CallbackQuery):
    pass


# ====================================================================================================
# [ ABA KHQR CHECKOUT (IN-BOT) ]
# ====================================================================================================

async def _live_qr_countdown(
    chat_id: int,
    msg_id: int,
    payment_id: str,
    expires_ts: float,
    caption_builder,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
):
    last_cap = None
    last_edit_time = 0

    while True:
        if payment_id in cancelled_payments:
            return

        remaining = int(expires_ts - time.time())
        if remaining < 0:
            remaining = 0

        cap = caption_builder(remaining)
        now = time.time()

        if cap != last_cap and (now - last_edit_time >= 1.5 or remaining <= 5):
            try:
                await bot.edit_message_caption(
                    chat_id=chat_id,
                    message_id=msg_id,
                    caption=cap,
                    reply_markup=reply_markup,
                )
                last_cap = cap
                last_edit_time = now
            except TelegramBadRequest as e:
                low = str(e).lower()
                if "message to edit not found" in low or "message can't be edited" in low:
                    return
                if "message is not modified" in low:
                    last_cap = cap
                elif "flood" in low or "retry" in low:
                    await asyncio.sleep(2.0)
            except Exception:
                pass

        if remaining <= 0:
            return

        await asyncio.sleep(1.0 if remaining > 10 else 0.5)


@dp.callback_query(F.data.startswith("abapay_"))
@auto_answer()
async def handle_aba_pay(call: CallbackQuery):
    uid = call.from_user.id

    if get_setting("maintenance", "0") == "1" and not is_admin_user(uid):
        return await bot.send_message(call.message.chat.id, "Bot Update សូមរងចាំ")

    parts = call.data.split("_")
    try:
        item_id, qty = int(parts[1]), int(parts[2])
    except (ValueError, IndexError):
        return await bot.send_message(call.message.chat.id, "❌ Invalid request.")

    if not is_item_unlimited(item_id):
        stock_qty = count_stock(item_id)
        if qty > stock_qty:
            return await bot.send_message(
                call.message.chat.id,
                f'<tg-emoji emoji-id="{ICON_STOCK_OUT}">⚠️</tg-emoji> <b>Stock Out! Please try again later.</b> (មាន {stock_qty})',
            )

    is_res = is_user_reseller(uid)
    item = get_item(item_id)
    if not item:
        return await bot.send_message(call.message.chat.id, "Item not found.")

    u_price = get_item_price(item, is_res)
    total = round(u_price * qty, 2)

    await cancel_and_delete_user_qr(uid)

    try:
        await call.message.delete()
    except Exception:
        pass

    try:
        loading_msg = await bot.send_message(
            call.message.chat.id,
            f'<tg-emoji emoji-id="{ICON_CREATING_KHQR}">⏱️</tg-emoji> <b>Creating your secure KHQR…</b>',
            reply_markup=ReplyKeyboardRemove(),
        )
    except Exception:
        loading_msg = None

    res = await khqr_create_payment(total)

    if not res or not res.get("ok"):
        err = (
            (res or {}).get("msg")
            or (res or {}).get("error_text")
            or (res or {}).get("error")
            or "Unknown error"
        )
        if loading_msg:
            try:
                await loading_msg.delete()
            except Exception:
                pass
        rk = get_main_reply_kb(uid)
        return await bot.send_message(
            call.message.chat.id,
            f"❌ Failed to create QR!\n<code>{err}</code>",
            reply_markup=rk,
        )

    payment_id = str(res.get("id"))
    qr_string = res.get("qr")
    expires_at = res.get("expires_at")
    aba_deep = res.get("aba_deeplink")

    expires_ts = _parse_expires_at(expires_at)
    if expires_ts is None or expires_ts <= time.time():
        expires_ts = time.time() + 540

    cap_template = (
        f'<tg-emoji emoji-id="6158997026747983036">🏦</tg-emoji> <b>ABA PAY WAY (KHQR)</b>\n'
        f'- <tg-emoji emoji-id="5197434882321567830">💵</tg-emoji> ចំនួនត្រូវ pay : <b>${total:.2f}</b>\n'
        f'- <tg-emoji emoji-id="5345987742276797245">📦</tg-emoji> ទំនិញ : <b>{format_item_html(item)}</b> x{qty}\n'
        f'- <tg-emoji emoji-id="5444856076954520455">🧾</tg-emoji> Ref : <code>{payment_id}</code>\n'
        f'- <tg-emoji emoji-id="5386367538735104399">⏱️</tg-emoji> <b>QR Expires in :</b> <b>{{COUNTDOWN}}</b>\n'
        f'- <tg-emoji emoji-id="6129570565125577536">⚡️</tg-emoji> ពេលផេររួច ទំនិញនឹងលូតដោយស្វ័យប្រវត្តិ'
    )

    def build_cap(remaining: int) -> str:
        mm, ss = divmod(max(0, remaining), 60)
        return cap_template.replace("{COUNTDOWN}", f"{mm:02d}:{ss:02d}")

    initial_cap = build_cap(int(expires_ts - time.time()))

    kb_arr = []
    if aba_deep:
        kb_arr.append([IBtn(text="Open ABA Mobile", url=aba_deep, style="primary",
                            icon_custom_emoji_id="6316599954026535998")])

    kb_arr.append([IBtn(text="Cancel QR / បោះបង់", callback_data=f"cancelpay_{payment_id}",
                        style="danger", icon_custom_emoji_id="6102914615107133393")])
    kb = InlineKeyboardMarkup(inline_keyboard=kb_arr)

    if loading_msg:
        try:
            await loading_msg.delete()
        except Exception:
            pass

    png_buf = await asyncio.to_thread(render_khqr_png, qr_string)

    try:
        if png_buf:
            sent_msg = await bot.send_photo(
                call.message.chat.id,
                photo=BufferedInputFile(png_buf.getvalue(), filename="aba_khqr.png"),
                caption=initial_cap,
                reply_markup=kb,
            )
        else:
            sent_msg = await bot.send_message(
                call.message.chat.id,
                initial_cap,
                reply_markup=kb,
                link_preview_options=LinkPreviewOptions(is_disabled=False),
            )
    except Exception as e:
        logger.error(f"send QR failed: {e}")
        rk = get_main_reply_kb(uid)
        return await bot.send_message(call.message.chat.id, "❌ Failed to send QR. Try again.", reply_markup=rk)

    _active_user_qrs[uid] = (call.message.chat.id, sent_msg.message_id, payment_id)

    run_bg_task(_live_qr_countdown(
        chat_id=call.message.chat.id,
        msg_id=sent_msg.message_id,
        payment_id=payment_id,
        expires_ts=expires_ts,
        caption_builder=build_cap,
        reply_markup=kb,
    ))

    run_bg_task(poll_payment(
        uid=uid,
        user_snapshot={
            "id": uid,
            "first_name": call.from_user.first_name,
            "username": call.from_user.username,
        },
        chat_id=call.message.chat.id,
        payment_id=payment_id,
        item_id=item_id,
        qty=qty,
        msg_id=sent_msg.message_id,
        total_paid=total,
        item_name=item["name"],
    ))


async def poll_payment(uid, user_snapshot, chat_id, payment_id, item_id, qty, msg_id, total_paid, item_name):
    timeout = time.time() + 550
    consecutive_errors = 0

    while time.time() < timeout:
        if payment_id in cancelled_payments:
            cancelled_payments.discard(payment_id)
            _active_user_qrs.pop(uid, None)
            return

        if payment_id in _processed_payments:
            _active_user_qrs.pop(uid, None)
            return

        status = await khqr_check_payment(payment_id)

        if not status:
            consecutive_errors += 1
            if consecutive_errors >= 10:
                await asyncio.sleep(3.0)
                continue
        else:
            consecutive_errors = 0

        if status in PAID_STATUSES:
            cancelled_payments.discard(payment_id)
            _active_user_qrs.pop(uid, None)
            await deliver_item(
                uid, user_snapshot, chat_id, item_id, qty, msg_id, total_paid, item_name, payment_id=payment_id
            )
            return

        if status in FAILED_STATUSES:
            cancelled_payments.discard(payment_id)
            _active_user_qrs.pop(uid, None)
            try:
                await bot.delete_message(chat_id, msg_id)
            except Exception:
                pass
            rk = get_main_reply_kb(uid)
            if status == "underpaid":
                await bot.send_message(
                    chat_id, "⚠️ Payment received but amount did not match. Please contact admin.", reply_markup=rk
                )
            elif status in ("cancelled", "canceled"):
                await bot.send_message(
                    chat_id,
                    f'<tg-emoji emoji-id="{ICON_PAY_CANCELLED}">❌</tg-emoji> <b>Payment cancelled.</b>',
                    reply_markup=rk,
                )
            elif status == "expired":
                await bot.send_message(
                    chat_id,
                    f'<tg-emoji emoji-id="{ICON_QR_EXPIRED}">⌛</tg-emoji> <b>QR payment expired.</b>',
                    reply_markup=rk,
                )
            else:
                await bot.send_message(chat_id, f"⌛ Payment {status}.", reply_markup=rk)
            return

        await asyncio.sleep(1.5)

    cancelled_payments.discard(payment_id)
    _active_user_qrs.pop(uid, None)
    try:
        await bot.delete_message(chat_id, msg_id)
    except Exception:
        pass
    rk = get_main_reply_kb(uid)
    await bot.send_message(
        chat_id,
        f'<tg-emoji emoji-id="{ICON_QR_EXPIRED}">⌛</tg-emoji> <b>QR payment expired.</b>',
        reply_markup=rk,
    )


# ====================================================================================================
# [ DELIVERY & KEY / LINK FORMATTING ]
# ====================================================================================================

async def deliver_item(uid, user_snapshot, chat_id, item_id, qty, msg_id, total_paid, item_name, payment_id=""):
    if payment_id and not _mark_processed(payment_id):
        logger.warning(f"deliver_item: payment {payment_id} already processed, skipping.")
        return

    _active_user_qrs.pop(uid, None)

    stocks = reserve_stock(item_id, qty, sold_to=uid)
    rk = get_main_reply_kb(uid)
    if not stocks:
        return await bot.send_message(
            chat_id,
            f'<tg-emoji emoji-id="{ICON_STOCK_OUT}">⚠️</tg-emoji> <b>Stock Out! Please try again later.</b>',
            reply_markup=rk,
        )

    item = get_item(item_id)
    cat = get_category(item["cat_id"]) if item else None
    prod_name = cat["name"] if cat else "Product"

    file_tasks = []
    key_lines = []
    plain_keys = []
    extracted_urls: List[str] = []

    for s in stocks:
        if s[2] == "text":
            k_val = str(s[1]).strip()
            plain_keys.append(k_val)
            found_urls = re.findall(r'https?://[^\s<>"]+|t\.me/[^\s<>"]+', k_val)
            for u in found_urls:
                u_full = u if u.startswith("http") else f"https://{u}"
                if u_full not in extracted_urls:
                    extracted_urls.append(u_full)
            key_lines.append(f"- <code>{html.escape(k_val)}</code>")
        else:
            plain_keys.append("[File]")
            m_type, m_id = s[1].split(":", 1)
            coro = None
            if m_type == "photo":
                coro = bot.send_photo(chat_id, m_id, caption="នេះគឺជាឯកសាររបស់អ្នក!")
            elif m_type == "video":
                coro = bot.send_video(chat_id, m_id, caption="នេះគឺជាឯកសាររបស់អ្នក!")
            elif m_type == "document":
                coro = bot.send_document(chat_id, m_id, caption="នេះគឺជាឯកសាររបស់អ្នក!")
            if coro is not None:
                file_tasks.append(coro)

    if file_tasks:
        results = await asyncio.gather(*file_tasks, return_exceptions=True)
        for r in results:
            if isinstance(r, Exception):
                logger.warning(f"send file failed: {r}")

    post_media_text = ""
    if item and item.get("post_media"):
        try:
            m_type, content = item["post_media"].split(":", 1)
            senders = {
                "photo": bot.send_photo,
                "video": bot.send_video,
                "document": bot.send_document,
                "audio": bot.send_audio,
                "voice": bot.send_voice,
            }
            if m_type == "text":
                post_media_text = content.strip()
                found_urls = re.findall(r'https?://[^\s<>"]+|t\.me/[^\s<>"]+', post_media_text)
                for u in found_urls:
                    u_full = u if u.startswith("http") else f"https://{u}"
                    if u_full not in extracted_urls:
                        extracted_urls.append(u_full)
            elif m_type in senders:
                await senders[m_type](chat_id, content)
        except Exception as e:
            logger.warning(f"post_media failed: {e}")

    record_order(
        uid,
        item_id,
        item_name,
        qty,
        total_paid,
        payment_id=payment_id,
        product_name=prod_name,
        delivered_keys=plain_keys,
        install_link=extracted_urls[0] if extracted_urls else "",
    )

    if extracted_urls:
        link_display = "\n".join([f'- 👉 <a href="{u}">{u}</a>' for u in extracted_urls])
    elif post_media_text:
        link_display = f"- {post_media_text}"
    else:
        link_display = "- <i>(គ្មានលីងបន្ថែមទេ)</i>"

    keys_formatted = "\n".join(key_lines) if key_lines else "- <code>[ឯកសារ File ត្រូវបានផ្ញើជូន]</code>"

    msg = (
        f'<tg-emoji emoji-id="{ICON_BUY_SUCCESS}">✅</tg-emoji> <b>ទំនិញបានជោគជ័យ</b>\n\n'
        f'<tg-emoji emoji-id="{ICON_KEY_LIST}">🔑</tg-emoji> <b>បញ្ជី Key របស់អ្នក [ សរុប {len(stocks)} Key ]</b>\n'
        f"{keys_formatted}\n\n"
        f'<tg-emoji emoji-id="{ICON_THANK_YOU}">🙏</tg-emoji> <b>អរគុណសម្រាប់ការទិញទំនិញ</b> <tg-emoji emoji-id="{ICON_THANK_YOU}">🙏</tg-emoji>\n\n'
        f'<tg-emoji emoji-id="{ICON_INSTALL_LINK}">📲</tg-emoji> <b>ចុចលីងខាងក្រោមដើម្បីដំឡើង</b> <tg-emoji emoji-id="{ICON_INSTALL_LINK}">📲</tg-emoji>\n'
        f"{link_display}"
    )

    try:
        await bot.delete_message(chat_id, msg_id)
    except Exception:
        pass

    link_buttons = []
    if extracted_urls:
        for idx, u in enumerate(extracted_urls, 1):
            btn_title = "ចុចទីនេះដើម្បីដំឡើង" if len(extracted_urls) == 1 else f"ចុចទីនេះដើម្បីដំឡើង {idx}"
            link_buttons.append([IBtn(text=btn_title, url=u, icon_custom_emoji_id=ICON_INSTALL_BTN)])

    continue_shopping_text = (
        f'<tg-emoji emoji-id="{ICON_BUY_NOW}">🛒</tg-emoji> '
        f"<b>អរគុណច្រើនបងដែលជួយគាំទ្រ ទិញឥឡូវនេះ</b>"
    )

    try:
        if link_buttons:
            await bot.send_message(
                chat_id,
                msg,
                reply_markup=InlineKeyboardMarkup(inline_keyboard=link_buttons),
                link_preview_options=LinkPreviewOptions(is_disabled=False),
            )
            await bot.send_message(chat_id, continue_shopping_text, reply_markup=rk)
        else:
            await bot.send_message(
                chat_id,
                msg,
                link_preview_options=LinkPreviewOptions(is_disabled=False),
            )
            await bot.send_message(chat_id, continue_shopping_text, reply_markup=rk)
    except Exception as e:
        logger.error(f"deliver_item send failed: {e}")

    run_bg_task(_send_order_notifications(uid, user_snapshot, item_name, total_paid, qty, item_id))


async def _send_order_notifications(uid, user_snapshot, item_name, total_paid, qty, item_id):
    if user_snapshot.get("username"):
        u_user = f"@{user_snapshot['username']}"
    else:
        u_user = html.escape(str(user_snapshot.get("first_name") or f"User_{uid}"))

    date_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    item = get_item(item_id)
    cat_html = "Product"
    item_html = html.escape(str(item_name))
    if item:
        item_html = format_item_html(item)
        cat = get_category(item.get("cat_id"))
        if cat:
            cat_html = format_cat_html(cat)

    group_msg = (
        f'<tg-emoji emoji-id="{ICON_GP_ORDER_NEW}">🛒</tg-emoji> <b>ORDER NEW</b>\n'
        f'<tg-emoji emoji-id="{ICON_GP_PRODUCT}">📦</tg-emoji> <b>PRODUCT :</b> {cat_html} ({item_html})\n'
        f'<tg-emoji emoji-id="{ICON_GP_TOTAL_KEY}">🔑</tg-emoji> <b>BUY TOTAL KEY :</b> {qty}\n'
        f'<tg-emoji emoji-id="{ICON_GP_USERNAME}">👤</tg-emoji> <b>USER NAME :</b> {u_user}\n'
        f'<tg-emoji emoji-id="{ICON_GP_TIME_BUY}">⏰</tg-emoji> <b>TIME BUY :</b> {date_str}'
    )

    await alert_to_channel(group_msg)

    if not is_item_unlimited(item_id):
        rem_stock = count_stock(item_id)
        if rem_stock <= 3:
            alert = (
                f'<tg-emoji emoji-id="6269366244462301331">📢</tg-emoji> '
                f"<b>ស្តុកជិតអស់ហេីយ!</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━━\n"
                f"ទំនិញ៖ <b>{cat_html}</b>\n"
                f"កញ្ចប់៖ <b>{item_html}</b>\n"
                f"ស្តុកនៅសល់៖ <b>{rem_stock}</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━━\n"
                f'<tg-emoji emoji-id="6181304696041378504">✅</tg-emoji> '
                f"<b>រួចរាល់សម្រាប់ទិញឥឡូវនេះ!</b>\n"
                f'<tg-emoji emoji-id="6071226041454564573">👉</tg-emoji> '
                f"ចុចប៊ូតុងខាងក្រោមដើម្បីទិញ៖"
            )
            if rem_stock == 0:
                alert = alert.replace("ស្តុកជិតអស់ហេីយ", "ស្តុកត្រូវបានលក់អស់ហើយ")
            kb = InlineKeyboardMarkup(inline_keyboard=[[IBtn(
                text="ទិញអីឥឡូវនេះ", callback_data="buy_now_direct",
                style="success", icon_custom_emoji_id="5312361253610475399")]])
            await broadcast_users(alert, kb)


async def broadcast_users(text: str, kb: Optional[InlineKeyboardMarkup] = None):
    users = db_all_users()
    if not users:
        return
    for uid_str in users:
        try:
            await bot.send_message(int(uid_str), text, reply_markup=kb)
            await asyncio.sleep(0.05)
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
        except TelegramForbiddenError:
            pass
        except Exception:
            pass


@dp.callback_query(F.data == "buy_now_direct")
@auto_answer()
async def buy_now_direct_btn(call: CallbackQuery):
    if get_setting("maintenance", "0") == "1" and not is_admin_user(call.from_user.id):
        return await bot.send_message(call.message.chat.id, "Bot Update សូមរងចាំ")
    await cancel_and_delete_user_qr(call.from_user.id)
    await send_categories(call)


# ====================================================================================================
# [ ADMIN PANEL ]
# ====================================================================================================

@dp.message(F.text == "Admin Panel")
@dp.message(Command("admin"))
async def open_admin(msg: Message):
    if not is_admin_user(msg.from_user.id):
        return
    await cancel_and_delete_user_qr(msg.from_user.id)
    await msg.answer(ADMIN_PANEL_TEXT, reply_markup=admin_main_kb())


@dp.callback_query(F.data == "back_admin")
@auto_answer()
async def back_to_admin(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await cancel_and_delete_user_qr(call.from_user.id)
    await safe_edit_or_send(call, ADMIN_PANEL_TEXT, admin_main_kb())


# ====================================================================================================
# [ MINI APP URL SETUP IN ADMIN PANEL ]
# ====================================================================================================

@dp.callback_query(F.data == "adm_miniapp_menu")
@auto_answer()
async def adm_miniapp_menu_handler(call: CallbackQuery, state: FSMContext):
    await state.clear()
    cur_url = get_mini_app_url() or "(មិនទាន់កំណត់)"
    has_logo = "✅ មាន" if get_setting("profile_img") else "❌ គ្មាន"
    has_banner = "✅ មាន" if get_setting("banner_img") else "❌ គ្មាន"
    has_def_vid = "✅ មាន" if get_setting("default_product_media") else "❌ គ្មាន"
    text = (
        f"🎨 <b>MINI APP SETTINGS</b>\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"🌐 URL: <code>{html.escape(cur_url)}</code>\n"
        f"🖼️ Profile Logo: {has_logo}\n"
        f"🖼️ Main Banner: {has_banner}\n"
        f"🎬 Default Video/Banner: {has_def_vid}\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"<i>គ្រប់ការកំណត់ទាំងអស់ធ្វើក្នុង Bot ផ្ទាល់ ហើយបង្ហាញលើ Mini App ភ្លាមៗ!</i>"
    )
    await safe_edit_or_send(call, text, miniapp_settings_kb())


@dp.callback_query(F.data == "adm_set_profile_img")
@auto_answer()
async def adm_set_profile_img_prompt(call: CallbackQuery, state: FSMContext):
    text = (
        "🖼️ <b>កំណត់ Profile Logo សម្រាប់ Mini App</b>\n\n"
        "👉 សូមផ្ញើ <b>រូបភាព</b> ពីទូរសព្ទ ឬបិទភ្ជាប់ <b>URL រូបភាព (https://...)</b>\n"
        "<i>ឬវាយ <code>del</code> ដើម្បីលុបចេញ</i>"
    )
    await safe_edit_or_send(call, text, cancel_inline())
    await state.set_state(AdminMiniApp.profile_img)


@dp.message(AdminMiniApp.profile_img)
async def adm_set_profile_img_save(msg: Message, state: FSMContext):
    if msg.photo:
        db_set_setting("profile_img", f"photo:{msg.photo[-1].file_id}")
        await state.clear()
        return await msg.answer("✅ បានរក្សាទុក Profile Logo ជោគជ័យ!", reply_markup=miniapp_settings_kb())
    txt = (msg.text or "").strip()
    if txt.lower() == "del":
        db_set_setting("profile_img", "")
        await state.clear()
        return await msg.answer("✅ បានលុប Profile Logo រួចរាល់!", reply_markup=miniapp_settings_kb())
    if txt.startswith("http://") or txt.startswith("https://"):
        db_set_setting("profile_img", txt)
        await state.clear()
        return await msg.answer("✅ បានរក្សាទុក Profile Logo ជោគជ័យ!", reply_markup=miniapp_settings_kb())
    await msg.answer("❌ សូមផ្ញើរូបភាព ឬលីង https:// ឬវាយ del!", reply_markup=cancel_inline())


@dp.callback_query(F.data == "adm_set_banner_img")
@auto_answer()
async def adm_set_banner_img_prompt(call: CallbackQuery, state: FSMContext):
    text = (
        "🖼️ <b>កំណត់ Main Banner ខាងលើសម្រាប់ Mini App</b>\n\n"
        "👉 សូមផ្ញើ <b>រូបភាព Banner</b> ពីទូរសព្ទ ឬបិទភ្ជាប់ <b>URL រូបភាព (https://...)</b>\n"
        "<i>ឬវាយ <code>del</code> ដើម្បីលុបចេញ</i>"
    )
    await safe_edit_or_send(call, text, cancel_inline())
    await state.set_state(AdminMiniApp.banner_img)


@dp.message(AdminMiniApp.banner_img)
async def adm_set_banner_img_save(msg: Message, state: FSMContext):
    if msg.photo:
        db_set_setting("banner_img", f"photo:{msg.photo[-1].file_id}")
        await state.clear()
        return await msg.answer("✅ បានរក្សាទុក Main Banner ជោគជ័យ!", reply_markup=miniapp_settings_kb())
    txt = (msg.text or "").strip()
    if txt.lower() == "del":
        db_set_setting("banner_img", "")
        await state.clear()
        return await msg.answer("✅ បានលុប Main Banner រួចរាល់!", reply_markup=miniapp_settings_kb())
    if txt.startswith("http://") or txt.startswith("https://"):
        db_set_setting("banner_img", txt)
        await state.clear()
        return await msg.answer("✅ បានរក្សាទុក Main Banner ជោគជ័យ!", reply_markup=miniapp_settings_kb())
    await msg.answer("❌ សូមផ្ញើរូបភាព ឬលីង https:// ឬវាយ del!", reply_markup=cancel_inline())


@dp.callback_query(F.data == "adm_set_prod_img")
@auto_answer()
async def adm_set_prod_img_pick(call: CallbackQuery):
    cats = get_categories()
    if not cats:
        return await bot.send_message(call.message.chat.id, "❌ មិនទាន់មានផលិតផលនៅឡើយទេ!")
    kb = [[IBtn(text=c[1], callback_data=f"setprodimg_{c[0]}", style="primary",
                icon_custom_emoji_id=c[2])] for c in cats]
    kb.append([IBtn(text=t("back"), callback_data="adm_miniapp_menu", style="danger",
                    icon_custom_emoji_id=ICON_BACK)])
    await safe_edit_or_send(call, "📦 <b>ជ្រើសរើសផលិតផលដែលចង់ដាក់រូបភាព (Icon) លើ Mini App៖</b>",
                            InlineKeyboardMarkup(inline_keyboard=kb))


@dp.callback_query(F.data.startswith("setprodimg_"))
@auto_answer()
async def adm_set_prod_img_prompt(call: CallbackQuery, state: FSMContext):
    try:
        cat_id = int(call.data.split("_")[1])
    except (ValueError, IndexError):
        return
    cat = get_category(cat_id)
    if not cat:
        return
    await state.update_data(cat_id=cat_id)
    text = (
        f"📦 ផលិតផល៖ <b>{format_cat_html(cat)}</b>\n\n"
        f"👉 សូមផ្ញើ <b>រូបភាព Icon</b> ពីទូរសព្ទ ឬបិទភ្ជាប់ <b>URL រូបភាព</b>\n"
        f"<i>ឬវាយ <code>del</code> ដើម្បីលុបរូបភាពចេញ</i>"
    )
    await safe_edit_or_send(call, text, cancel_inline())
    await state.set_state(AdminMiniApp.prod_img)


@dp.message(AdminMiniApp.prod_img)
async def adm_set_prod_img_save(msg: Message, state: FSMContext):
    cat_id = (await state.get_data()).get("cat_id")
    if not cat_id:
        await state.clear()
        return
    if msg.photo:
        update_category_web_fields(cat_id, image=f"photo:{msg.photo[-1].file_id}")
        await state.clear()
        return await msg.answer("✅ បានរក្សាទុករូបភាពផលិតផលជោគជ័យ!", reply_markup=miniapp_settings_kb())
    txt = (msg.text or "").strip()
    if txt.lower() == "del":
        update_category_web_fields(cat_id, image="")
        await state.clear()
        return await msg.answer("✅ បានលុបរូបភាពផលិតផលរួចរាល់!", reply_markup=miniapp_settings_kb())
    if txt.startswith("http://") or txt.startswith("https://"):
        update_category_web_fields(cat_id, image=txt)
        await state.clear()
        return await msg.answer("✅ បានរក្សាទុករូបភាពផលិតផលជោគជ័យ!", reply_markup=miniapp_settings_kb())
    await msg.answer("❌ សូមផ្ញើរូបភាព ឬលីង https:// ឬវាយ del!", reply_markup=cancel_inline())


def _extract_video_or_photo_from_msg(msg: Message) -> Tuple[Optional[dict], Optional[str]]:
    """Extract video/photo/URL media object from Telegram message. Returns (media_dict, error_msg)."""
    max_bytes = 20 * 1024 * 1024  # Telegram Bot API getFile limit = 20MB
    if msg.video:
        if msg.video.file_size and msg.video.file_size > max_bytes:
            return None, "⚠️ វីដេអូធំជាង 20MB! សូមផ្ញើវីដេអូទំហំក្រោម 20MB ឬបិទភ្ជាប់ Link វីដេអូ (.mp4 / YouTube)។"
        return {"type": "video", "src": f"video:{msg.video.file_id}"}, None
    if msg.animation:
        if msg.animation.file_size and msg.animation.file_size > max_bytes:
            return None, "⚠️ វីដេអូ/GIF ធំជាង 20MB! សូមផ្ញើទំហំក្រោម 20MB។"
        return {"type": "video", "src": f"video:{msg.animation.file_id}"}, None
    if msg.document:
        mime = (msg.document.mime_type or "").lower()
        fname = (msg.document.file_name or "").lower()
        if mime.startswith("video/") or fname.endswith((".mp4", ".mov", ".webm", ".m4v", ".mkv")):
            if msg.document.file_size and msg.document.file_size > max_bytes:
                return None, "⚠️ ឯកសារវីដេអូធំជាង 20MB! សូមផ្ញើទំហំក្រោម 20MB ឬបិទភ្ជាប់ Link។"
            return {"type": "video", "src": f"video:{msg.document.file_id}"}, None
        if mime.startswith("image/") or fname.endswith((".jpg", ".jpeg", ".png", ".webp", ".gif")):
            return {"type": "image", "src": f"photo:{msg.document.file_id}"}, None
    if msg.photo:
        return {"type": "image", "src": f"photo:{msg.photo[-1].file_id}"}, None
    txt = (msg.text or "").strip()
    if txt.startswith("http://") or txt.startswith("https://"):
        return {"type": detect_url_media_type(txt), "src": txt}, None
    return None, None


@dp.callback_query(F.data == "adm_set_prod_video")
@auto_answer()
async def adm_set_prod_video_pick(call: CallbackQuery):
    cats = get_categories()
    kb = [[IBtn(text="📌 All Products (គ្រប់ផលិតផល)", callback_data="setprodvid_ALL", style="success")]]
    for c in cats:
        kb.append([IBtn(text=f"🎬 {c[1]}", callback_data=f"setprodvid_{c[0]}", style="primary",
                        icon_custom_emoji_id=c[2])])
    kb.append([IBtn(text=t("back"), callback_data="adm_miniapp_menu", style="danger",
                    icon_custom_emoji_id=ICON_BACK)])
    await safe_edit_or_send(
        call,
        "🎬 <b>ជ្រើសរើសផលិតផលដែលចង់ដាក់វីដេអូ ឬ Banner លើ Mini App៖</b>",
        InlineKeyboardMarkup(inline_keyboard=kb),
    )


@dp.callback_query(F.data.startswith("setprodvid_"))
@auto_answer()
async def adm_set_prod_video_prompt(call: CallbackQuery, state: FSMContext):
    target = call.data.split("_", 1)[1]
    if target == "ALL":
        label = "📌 គ្រប់ផលិតផលទាំងអស់ (Default)"
    else:
        cat = get_category(int(target))
        if not cat:
            return
        label = f"📦 {format_cat_html(cat)}"
    await state.update_data(video_target=target)
    text = (
        f"🎬 <b>ដាក់វីដេអូ / Banner សម្រាប់៖</b> {label}\n\n"
        f"👉 សូមផ្ញើ <b>វីដេអូ (MP4 ក្រោម 20MB)</b> ឬ <b>រូបភាព</b> ពីទូរសព្ទ\n"
        f"👉 ឬបិទភ្ជាប់ <b>Link វីដេអូ (.mp4 / YouTube / Google Drive)</b>\n"
        f"<i>ឬវាយ <code>del</code> ដើម្បីលុបវីដេអូ/Banner ចេញ</i>"
    )
    await safe_edit_or_send(call, text, cancel_inline())
    await state.set_state(AdminMiniApp.prod_video)


@dp.message(AdminMiniApp.prod_video)
async def adm_set_prod_video_save(msg: Message, state: FSMContext):
    target = (await state.get_data()).get("video_target", "ALL")
    txt = (msg.text or "").strip()

    if txt.lower() == "del":
        if target == "ALL":
            db_set_setting("default_product_media", None)
        else:
            cid = int(target)
            update_category_web_fields(cid, top_media=None)
            set_category_media(cid, None)
        await state.clear()
        return await msg.answer("✅ បានលុបវីដេអូ/Banner រួចរាល់!", reply_markup=miniapp_settings_kb())

    media_obj, err = _extract_video_or_photo_from_msg(msg)
    if err:
        return await msg.answer(err, reply_markup=cancel_inline())
    if not media_obj:
        return await msg.answer(
            "❌ សូមផ្ញើវីដេអូ (MP4) / រូបភាព / Link (https://...) ឬវាយ <code>del</code>!",
            reply_markup=cancel_inline(),
        )

    if target == "ALL":
        db_set_setting("default_product_media", media_obj)
    else:
        cid = int(target)
        update_category_web_fields(cid, top_media=media_obj)
        # Keep Telegram bot media_data synced too if photo/video
        if media_obj["src"].startswith(("video:", "photo:")):
            set_category_media(cid, media_obj["src"])

    await state.clear()
    kind_label = "🎬 វីដេអូ" if media_obj["type"] in ("video", "youtube", "iframe") else "🖼️ រូបភាព"
    await msg.answer(
        f"✅ <b>បានរក្សាទុក {kind_label} ជោគជ័យ!</b>\n"
        f"<i>បើក Mini App ម្ដងទៀតដើម្បីមើលលទ្ធផលភ្លាមៗ។</i>",
        reply_markup=miniapp_settings_kb(),
    )


@dp.callback_query(F.data == "adm_set_miniapp")
@auto_answer()
async def adm_set_miniapp_prompt(call: CallbackQuery, state: FSMContext):
    cur_url = get_mini_app_url() or "(មិនទាន់កំណត់)"
    text = (
        f"🌐 <b>SETUP TELEGRAM MINI APP URL</b>\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"📌 URL បច្ចុប្បន្ន៖ <code>{html.escape(cur_url)}</code>\n\n"
        f"👉 សូមផ្ញើលីង <b>HTTPS</b> របស់ Mini App (ឧ. <code>https://store.yourdomain.com</code>)\n"
        f"<i>ឬវាយ <code>del</code> ដើម្បីដកចេញ</i>"
    )
    await safe_edit_or_send(call, text, cancel_inline())
    await state.set_state(AdminMiniApp.url)


@dp.message(AdminMiniApp.url)
async def adm_set_miniapp_save(msg: Message, state: FSMContext):
    val = (msg.text or "").strip()
    if val.lower() == "del":
        db_set_setting("mini_app_url", "")
        await state.clear()
        await msg.answer("✅ បានដកលីង Mini App ចេញរួចរាល់!", reply_markup=get_main_reply_kb(msg.from_user.id))
        return
    if not val.startswith("https://"):
        return await msg.answer(
            "❌ Telegram Mini App តម្រូវឱ្យប្រើលីង <b>https://</b> ប៉ុណ្ណោះ!\nឧទាហរណ៍៖ <code>https://sinastore.com</code>",
            reply_markup=cancel_inline(),
        )
    db_set_setting("mini_app_url", val.rstrip("/"))
    await sync_bot_menu_button()
    await state.clear()
    await msg.answer(
        f"✅ <b>កំណត់ Mini App URL ជោគជ័យ!</b>\n🌐 <code>{html.escape(val.rstrip('/'))}</code>",
        reply_markup=get_main_reply_kb(msg.from_user.id),
    )


# ====================================================================================================
# [ SETUP GROUP SYSTEM (FIXED) ]
# ====================================================================================================

@dp.callback_query(F.data == "adm_setup_group")
@auto_answer()
async def adm_setup_group_menu(call: CallbackQuery, state: FSMContext):
    await state.clear()
    groups = get_order_groups()
    gp_display = ", ".join(f"<code>{g}</code>" for g in groups) if groups else "<i>(មិនទាន់កំណត់)</i>"
    text = (
        f'<tg-emoji emoji-id="{ICON_SETUP_GROUP}">⚙️</tg-emoji> <b>SETUP GROUP NOTIFICATION</b>\n'
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"📌 Group ID បច្ចុប្បន្ន៖ {gp_display}\n\n"
        f"សូមជ្រើសរើសជម្រើសខាងក្រោម៖"
    )
    await safe_edit_or_send(call, text, setup_group_kb())


@dp.callback_query(F.data == "adm_add_group")
@auto_answer()
async def adm_add_group_prompt(call: CallbackQuery, state: FSMContext):
    text = (
        f'<tg-emoji emoji-id="{ICON_ADD_GROUP}">➕</tg-emoji> <b>Add Group ID:</b>\n\n'
        f"👉 សូមផ្ញើ <b>Group ID</b> ឬ <b>Channel ID</b> (ឧ. <code>-1002345678901</code>)៖"
    )
    await safe_edit_or_send(call, text, cancel_inline())
    await state.set_state(AdminGroup.add_id)


@dp.message(AdminGroup.add_id)
async def adm_add_group_save(msg: Message, state: FSMContext):
    val = (msg.text or "").strip()
    if not val.startswith("-100"):
        if val.startswith("-"):
            val = f"-100{val[1:]}"
        else:
            val = f"-100{val}"

    try:
        gid = int(val)
        db_set_setting("order_group_id", str(gid))
        db_set_setting("order_groups", [str(gid)])
        await state.clear()
        await msg.answer(
            f"✅ បានកំណត់ Group ID: <code>{gid}</code> ដោយជោគជ័យ!\n\n"
            f"<i>រាល់ពេលមានការបញ្ជាទិញជោគជ័យ បតនឹងផ្ញើសារចូល Group នេះភ្លាមៗ។</i>"
        )
    except ValueError:
        await msg.answer(
            "❌ Invalid Group ID! សូមបញ្ចូលលេខសម្គាល់ Group ជាលេខត្រឹមត្រូវ (ឧ. -100xxxxxxxxxx)៖",
            reply_markup=cancel_inline(),
        )


@dp.callback_query(F.data == "adm_del_group")
@auto_answer("✅ បានលុប Group ID រួចរាល់!", alert=True)
async def adm_del_group_handler(call: CallbackQuery):
    db_set_setting("order_group_id", "")
    db_set_setting("order_groups", [])
    text = (
        f'<tg-emoji emoji-id="{ICON_SETUP_GROUP}">⚙️</tg-emoji> <b>SETUP GROUP NOTIFICATION</b>\n'
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"📌 Group ID បច្ចុប្បន្ន៖ <i>(មិនទាន់កំណត់)</i>\n\n"
        f"សូមជ្រើសរើសជម្រើសខាងក្រោម៖"
    )
    await safe_edit_or_send(call, text, setup_group_kb())


@dp.callback_query(F.data == "adm_view_group")
@auto_answer()
async def adm_view_group_handler(call: CallbackQuery):
    groups = get_order_groups()
    gp_display = ", ".join(f"<code>{g}</code>" for g in groups) if groups else "<i>(មិនទាន់មាន Group ID នៅឡើយទេ)</i>"
    text = (
        f'<tg-emoji emoji-id="{ICON_VIEW_GROUP}">🆔</tg-emoji> <b>CURRENT GROUP ID</b>\n'
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"📢 Group ID ទទួល Order: {gp_display}\n"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [IBtn(text="Back", callback_data="adm_setup_group", style="primary",
              icon_custom_emoji_id=ICON_BACK)]
    ])
    await safe_edit_or_send(call, text, kb)


# ----- VIEW STOCK -----

@dp.callback_query(F.data == "adm_view_stock")
@auto_answer()
async def view_stock_cmd(call: CallbackQuery):
    cats = get_categories()
    if not cats:
        return await bot.send_message(call.message.chat.id, "No products yet!")

    kb_rows = []
    for cat in cats:
        for i in get_items(cat[0]):
            cnt_display = "Unlimited" if is_item_unlimited(i["id"]) else str(count_stock(i["id"]))
            p_normal = float(i.get("price", 0.0))
            p_res = float(i.get("reseller_price", p_normal))
            kb_rows.append([IBtn(
                text=f"{cat[1]} | {i['name']} (${p_normal:.2f}/R:${p_res:.2f}) : {cnt_display}",
                callback_data=f"viewkey_{i['id']}",
                style="success" if is_item_unlimited(i["id"]) else "danger",
                icon_custom_emoji_id=ICON_ADD_PLAN,
            )])

    kb_rows.append([IBtn(text="Back", callback_data="back_admin",
                         style="primary", icon_custom_emoji_id=ICON_BACK)])

    text = "📊 <b>VIEW STOCK</b>\n━━━━━━━━━━━━━━━━━━━\n<i>Tap a plan below to see its keys</i>"
    mk = InlineKeyboardMarkup(inline_keyboard=kb_rows)
    await safe_edit_or_send(call, text, mk)


# ----- MANAGE PRODUCTS -----

@dp.callback_query(F.data == "adm_manage_products")
@auto_answer()
async def adm_products(call: CallbackQuery):
    await safe_edit_or_send(call, MANAGE_PRODUCTS_TEXT, manage_products_kb())


def extract_emoji(msg: Message):
    if msg.entities:
        for ent in msg.entities:
            if ent.type == "custom_emoji":
                return ent.custom_emoji_id
    text = (msg.text or "").strip()
    if not text:
        return None
    if text.isdigit() and len(text) >= 5:
        return text
    if len(text) <= 20:
        return text
    return None


@dp.callback_query(F.data == "adm_add_cat")
@auto_answer()
async def adm_add_cat_1(call: CallbackQuery, state: FSMContext):
    text = (
        "📝 <b>បង្កើតផលិតផលថ្មី</b>\n\n"
        "សូមផ្ញើ <b>ឈ្មោះផលិតផល</b> ដោយអាចដាក់ <b>Emoji Premium</b> ឬ <b>Emoji / ID</b> ចូលគ្នាបានភ្លាមៗ (ដាក់ប៉ុន្មានក៏បាន)៖\n"
        "<i>ឧ. ✨ VYRTX iOS 🔥 ឬ 5904258298764334001 VYRTX iOS</i>"
    )
    await safe_edit_or_send(call, text, cancel_inline())
    await state.set_state(AdminAddCat.name)


@dp.message(AdminAddCat.name)
async def adm_add_cat_2(msg: Message, state: FSMContext):
    if not msg.text or not msg.text.strip():
        return await msg.answer("❌ សូមផ្ញើឈ្មោះផលិតផលជាអក្សរ ឬ Emoji!", reply_markup=cancel_inline())
    plain_name, html_name, icon_id = parse_name_with_emojis(msg)
    add_category(plain_name, icon_id, name_html=html_name)
    await msg.answer(f"✅ <b>បង្កើតផលិតផលជោគជ័យ!</b>\n\n📌 ឈ្មោះ៖ <b>{html_name}</b>")
    await state.clear()


@dp.callback_query(F.data == "adm_edit_cat_name")
@auto_answer()
async def adm_edit_cat_name_pick(call: CallbackQuery):
    cats = get_categories()
    if not cats:
        return await bot.send_message(call.message.chat.id, "❌ មិនទាន់មានផលិតផលនៅឡើយទេ!")
    kb = [[IBtn(text=c[1], callback_data=f"edtcat_{c[0]}", style="primary",
                icon_custom_emoji_id=c[2])] for c in cats]
    kb.append([IBtn(text=t("back"), callback_data="adm_manage_products",
                    style="primary", icon_custom_emoji_id=ICON_BACK)])
    await safe_edit_or_send(call, "✏️ <b>ជ្រើសរើសផលិតផលដែលអ្នកចង់កែឈ្មោះ៖</b>",
                            InlineKeyboardMarkup(inline_keyboard=kb))


@dp.callback_query(F.data.startswith("edtcat_"))
@auto_answer()
async def adm_edit_cat_name_prompt(call: CallbackQuery, state: FSMContext):
    try:
        cat_id = int(call.data.split("_")[1])
    except (ValueError, IndexError):
        return
    cat = get_category(cat_id)
    if not cat:
        return
    await state.update_data(cat_id=cat_id)
    text = (
        f"📌 ឈ្មោះផលិតផលបច្ចុប្បន្ន៖ <b>{format_cat_html(cat)}</b>\n\n"
        f"👉 សូមផ្ញើ <b>ឈ្មោះផលិតផលថ្មី</b> (អាចដាក់ Emoji Premium / ID ចូលគ្នាប៉ុន្មានក៏បាន)៖"
    )
    await safe_edit_or_send(call, text, cancel_inline())
    await state.set_state(AdminEditCatName.name)


@dp.message(AdminEditCatName.name)
async def adm_edit_cat_name_save(msg: Message, state: FSMContext):
    if not msg.text or not msg.text.strip():
        return await msg.answer("❌ សូមផ្ញើឈ្មោះផលិតផលថ្មីជាអក្សរ ឬ Emoji!", reply_markup=cancel_inline())
    data = await state.get_data()
    cat_id = data.get("cat_id")
    plain_name, html_name, icon_id = parse_name_with_emojis(msg)
    update_category_name(cat_id, plain_name, icon=icon_id, name_html=html_name)
    await state.clear()
    await msg.answer(f"✅ <b>កែឈ្មោះផលិតផលជោគជ័យ!</b>\n\n📌 ឈ្មោះថ្មី៖ <b>{html_name}</b>")


@dp.callback_query(F.data == "adm_edit_item_name")
@auto_answer()
async def adm_edit_item_name_pick(call: CallbackQuery):
    items = get_all_items()
    if not items:
        return await bot.send_message(call.message.chat.id, "❌ មិនទាន់មានរយៈពេល (Plan) នៅឡើយទេ!")
    kb = []
    for i in items:
        cat = get_category(i.get("cat_id"))
        cat_label = cat["name"] if cat else "?"
        kb.append([IBtn(
            text=f"{cat_label} | {i['name']}",
            callback_data=f"edtitem_{i['id']}",
            style="primary",
            icon_custom_emoji_id=i.get("icon") or ICON_ADD_PLAN,
        )])
    kb.append([IBtn(text=t("back"), callback_data="adm_manage_products",
                    style="primary", icon_custom_emoji_id=ICON_BACK)])
    await safe_edit_or_send(call, "✏️ <b>ជ្រើសរើសរយៈពេល (Plan) ដែលអ្នកចង់កែឈ្មោះ៖</b>",
                            InlineKeyboardMarkup(inline_keyboard=kb))


@dp.callback_query(F.data.startswith("edtitem_"))
@auto_answer()
async def adm_edit_item_name_prompt(call: CallbackQuery, state: FSMContext):
    try:
        item_id = int(call.data.split("_")[1])
    except (ValueError, IndexError):
        return
    item = get_item(item_id)
    if not item:
        return
    cat = get_category(item.get("cat_id"))
    await state.update_data(item_id=item_id)
    text = (
        f"📦 ផលិតផល៖ <b>{format_cat_html(cat)}</b>\n"
        f"📌 រយៈពេលបច្ចុប្បន្ន៖ <b>{format_item_html(item)}</b>\n\n"
        f"👉 សូមផ្ញើ <b>ឈ្មោះរយៈពេលថ្មី</b> (អាចដាក់ Emoji Premium / ID ចូលគ្នាប៉ុន្មានក៏បាន)៖"
    )
    await safe_edit_or_send(call, text, cancel_inline())
    await state.set_state(AdminEditItemName.name)


@dp.message(AdminEditItemName.name)
async def adm_edit_item_name_save(msg: Message, state: FSMContext):
    if not msg.text or not msg.text.strip():
        return await msg.answer("❌ សូមផ្ញើឈ្មោះរយៈពេលថ្មីជាអក្សរ ឬ Emoji!", reply_markup=cancel_inline())
    data = await state.get_data()
    item_id = data.get("item_id")
    plain_name, html_name, icon_id = parse_name_with_emojis(msg)
    update_item_name(item_id, plain_name, name_html=html_name, icon=icon_id, update_icon=bool(icon_id))
    await state.clear()
    await msg.answer(f"✅ <b>កែឈ្មោះរយៈពេលជោគជ័យ!</b>\n\n📌 រយៈពេលថ្មី៖ <b>{html_name}</b>")


@dp.callback_query(F.data == "adm_del_cat")
@auto_answer()
async def adm_del_cat(call: CallbackQuery):
    cats = get_categories()
    kb = [[IBtn(text=c[1], callback_data=f"docdelcat_{c[0]}", style="primary")] for c in cats]
    kb.append([IBtn(text="Back", callback_data="adm_manage_products",
                    style="primary", icon_custom_emoji_id=ICON_BACK)])
    await safe_edit_or_send(call, "Select product to delete:", InlineKeyboardMarkup(inline_keyboard=kb))


@dp.callback_query(F.data.startswith("docdelcat_"))
@auto_answer("✅ Deleted!", alert=True)
async def doc_del_cat(call: CallbackQuery):
    try:
        del_category(int(call.data.split("_")[1]))
    except (ValueError, IndexError):
        return
    try:
        await call.message.delete()
    except Exception:
        pass
    await bot.send_message(call.message.chat.id, MANAGE_PRODUCTS_TEXT, reply_markup=manage_products_kb())


@dp.callback_query(F.data == "adm_add_item")
@auto_answer()
async def adm_add_item_1(call: CallbackQuery, state: FSMContext):
    cats = get_categories()
    if not cats:
        return await bot.send_message(call.message.chat.id, "Create a Product first!")
    kb = [[IBtn(text=c[1], callback_data=f"setcat_{c[0]}", style="primary")] for c in cats]
    kb.append([IBtn(text="Back", callback_data="adm_manage_products",
                    style="primary", icon_custom_emoji_id=ICON_BACK)])
    await safe_edit_or_send(call, "📂 Select Product:", InlineKeyboardMarkup(inline_keyboard=kb))


@dp.callback_query(F.data.startswith("setcat_"))
@auto_answer()
async def adm_add_item_2(call: CallbackQuery, state: FSMContext):
    try:
        await state.update_data(cat_id=int(call.data.split("_")[1]))
    except (ValueError, IndexError):
        return
    await safe_edit_or_send(call, "📝 Enter Plan Name:", cancel_inline())
    await state.set_state(AdminAddItem.name)


@dp.message(AdminAddItem.name)
async def adm_add_item_3(msg: Message, state: FSMContext):
    if not msg.text or not msg.text.strip():
        return await msg.answer("❌ Please send text name.", reply_markup=cancel_inline())
    plain_name, html_name, icon_id = parse_name_with_emojis(msg)
    await state.update_data(name=plain_name, name_html=html_name, inline_icon=icon_id)
    await msg.answer("💵 Enter regular price (e.g. 5.5):", reply_markup=cancel_inline())
    await state.set_state(AdminAddItem.price)


@dp.message(AdminAddItem.price)
async def adm_add_item_4(msg: Message, state: FSMContext):
    try:
        await state.update_data(price=float((msg.text or "").strip().replace("$", "")))
        await msg.answer("🏷 Enter Reseller price (e.g. 4.0):", reply_markup=cancel_inline())
        await state.set_state(AdminAddItem.reseller_price)
    except Exception:
        await msg.answer("❌ Invalid number! Enter a valid price (e.g. 5.5):", reply_markup=cancel_inline())


@dp.message(AdminAddItem.reseller_price)
async def adm_add_item_5(msg: Message, state: FSMContext):
    try:
        res_price = float((msg.text or "").strip().replace("$", ""))
        await state.update_data(reseller_price=res_price)
        d = await state.get_data()
        if d.get("inline_icon"):
            add_item(d["cat_id"], d["name"], d["price"], res_price, d["inline_icon"], name_html=d.get("name_html"))
            await msg.answer(f"✅ Plan added successfully!\n\n📌 Plan: <b>{d.get('name_html') or d['name']}</b>")
            await state.clear()
            return
        await msg.answer("✨ Send Premium Emoji, Regular Emoji, or ID for this Plan:", reply_markup=cancel_inline())
        await state.set_state(AdminAddItem.icon)
    except Exception:
        await msg.answer("❌ Invalid number! Enter a valid reseller price (e.g. 4.0):", reply_markup=cancel_inline())


@dp.message(AdminAddItem.icon)
async def adm_add_item_6(msg: Message, state: FSMContext):
    icon_id = extract_emoji(msg)
    if not icon_id:
        return await msg.answer(
            "❌ Invalid! Send a Premium Emoji, Regular Emoji, or its ID number (max 20 chars):",
            reply_markup=cancel_inline(),
        )
    d = await state.get_data()
    add_item(d["cat_id"], d["name"], d["price"], d["reseller_price"], icon_id, name_html=d.get("name_html"))
    await msg.answer("✅ Plan added successfully!")
    await state.clear()


@dp.callback_query(F.data == "adm_edit_item_price")
@auto_answer()
async def adm_edit_price_pick(call: CallbackQuery):
    items = get_all_items()
    if not items:
        return await bot.send_message(call.message.chat.id, "No plans yet!")
    kb = []
    for i in items:
        p_norm = float(i.get("price", 0.0))
        p_res = float(i.get("reseller_price", p_norm))
        kb.append([IBtn(text=f"{i['name']} (${p_norm:.2f} / R:${p_res:.2f})",
                        callback_data=f"edtp_{i['id']}", style="primary",
                        icon_custom_emoji_id=ICON_ADD_PLAN)])
    kb.append([IBtn(text="Back", callback_data="adm_manage_products",
                    style="primary", icon_custom_emoji_id=ICON_BACK)])
    await safe_edit_or_send(call, "✏️ <b>ជ្រើសរើស Plan ដែលអ្នកចង់កែប្រែតម្លៃ៖</b>",
                            InlineKeyboardMarkup(inline_keyboard=kb))


@dp.callback_query(F.data.startswith("edtp_"))
@auto_answer()
async def adm_edit_price_enter_norm(call: CallbackQuery, state: FSMContext):
    try:
        item_id = int(call.data.split("_")[1])
    except (ValueError, IndexError):
        return
    item = get_item(item_id)
    if not item:
        return
    await state.update_data(item_id=item_id)
    p_norm = float(item.get("price", 0.0))
    p_res = float(item.get("reseller_price", p_norm))
    text = (
        f"📌 Plan: <b>{format_item_html(item)}</b>\n"
        f"💵 តម្លៃធម្មតាបច្ចុប្បន្ន: <b>${p_norm:.2f}</b>\n"
        f"🏷 តម្លៃ Reseller បច្ចុប្បន្ន: <b>${p_res:.2f}</b>\n\n"
        f"👉 <b>សូមបញ្ចូលតម្លៃធម្មតាថ្មី ($) (ឧ. 5.5):</b>"
    )
    await safe_edit_or_send(call, text, cancel_inline())
    await state.set_state(AdminEditItemPrice.price)


@dp.message(AdminEditItemPrice.price)
async def adm_edit_price_enter_res(msg: Message, state: FSMContext):
    try:
        val = float((msg.text or "").strip().replace("$", ""))
        if val < 0:
            raise ValueError
        await state.update_data(price=val)
        await msg.answer("🏷 <b>សូមបញ្ចូលតម្លៃ Reseller ថ្មី ($) (ឧ. 4.0):</b>", reply_markup=cancel_inline())
        await state.set_state(AdminEditItemPrice.reseller_price)
    except Exception:
        await msg.answer("❌ សូមបញ្ចូលតម្លៃជាលេខត្រឹមត្រូវ (ឧ. 5.5):", reply_markup=cancel_inline())


@dp.message(AdminEditItemPrice.reseller_price)
async def adm_edit_price_save(msg: Message, state: FSMContext):
    try:
        res_val = float((msg.text or "").strip().replace("$", ""))
        if res_val < 0:
            raise ValueError
        data = await state.get_data()
        item_id = data["item_id"]
        norm_val = data["price"]
        update_item_prices(item_id, norm_val, res_val)
        item = get_item(item_id)
        plan_name = format_item_html(item) if item else f"ID {item_id}"
        await state.clear()
        await msg.answer(
            f"✅ <b>កែប្រែតម្លៃជោគជ័យ!</b>\n\n"
            f"📌 Plan: <b>{plan_name}</b>\n"
            f"💵 តម្លៃធម្មតាថ្មី: <b>${norm_val:.2f}</b>\n"
            f"🏷 តម្លៃ Reseller ថ្មី: <b>${res_val:.2f}</b>"
        )
    except Exception:
        await msg.answer("❌ សូមបញ្ចូលតម្លៃជាលេខត្រឹមត្រូវ (ឧ. 4.0):", reply_markup=cancel_inline())


@dp.callback_query(F.data == "adm_del_item")
@auto_answer()
async def adm_del_item(call: CallbackQuery):
    items = get_all_items()
    kb = [[IBtn(text=i["name"], callback_data=f"docdelitem_{i['id']}", style="primary")] for i in items]
    kb.append([IBtn(text="Back", callback_data="adm_manage_products",
                    style="primary", icon_custom_emoji_id=ICON_BACK)])
    await safe_edit_or_send(call, "Select plan to delete:", InlineKeyboardMarkup(inline_keyboard=kb))


@dp.callback_query(F.data.startswith("docdelitem_"))
@auto_answer("✅ Deleted!", alert=True)
async def doc_del_item(call: CallbackQuery):
    try:
        del_item(int(call.data.split("_")[1]))
    except (ValueError, IndexError):
        return
    try:
        await call.message.delete()
    except Exception:
        pass
    await bot.send_message(call.message.chat.id, MANAGE_PRODUCTS_TEXT, reply_markup=manage_products_kb())


@dp.callback_query(F.data == "adm_add_cat_media")
@auto_answer()
async def set_cat_media(call: CallbackQuery):
    cats = get_categories()
    kb = [[IBtn(text=c[1], callback_data=f"setcatmd_{c[0]}", style="primary")] for c in cats]
    kb.append([IBtn(text="Back", callback_data="adm_manage_products",
                    style="primary", icon_custom_emoji_id=ICON_BACK)])
    await safe_edit_or_send(call, "Select Product to add Picture/Video:", InlineKeyboardMarkup(inline_keyboard=kb))


@dp.callback_query(F.data.startswith("setcatmd_"))
@auto_answer()
async def set_cat_media2(call: CallbackQuery, state: FSMContext):
    try:
        await state.update_data(cat_id=int(call.data.split("_")[1]))
    except (ValueError, IndexError):
        return
    await safe_edit_or_send(call, "Send a Picture or Video:", cancel_inline())
    await state.set_state(AdminCatMedia.media)


@dp.message(AdminCatMedia.media)
async def set_cat_media3(msg: Message, state: FSMContext):
    cat_id = (await state.get_data()).get("cat_id")
    media_obj, err = _extract_video_or_photo_from_msg(msg)
    if err:
        return await msg.answer(err, reply_markup=cancel_inline())
    if not media_obj:
        return await msg.answer("❌ Only Picture, Video (MP4), or HTTPS URL allowed!", reply_markup=cancel_inline())
    set_category_media(cat_id, media_obj["src"])
    update_category_web_fields(cat_id, top_media=media_obj)
    await msg.answer("✅ Saved! (បង្ហាញលើ Mini App ផងដែរ)")
    await state.clear()


@dp.callback_query(F.data == "adm_del_cat_media")
@auto_answer()
async def del_cat_media(call: CallbackQuery):
    cats = get_categories()
    kb = [[IBtn(text=c[1], callback_data=f"delcatmd_{c[0]}", style="primary")] for c in cats]
    kb.append([IBtn(text="Back", callback_data="adm_manage_products",
                    style="primary", icon_custom_emoji_id=ICON_BACK)])
    await safe_edit_or_send(call, "Select Product to delete Picture/Video:", InlineKeyboardMarkup(inline_keyboard=kb))


@dp.callback_query(F.data.startswith("delcatmd_"))
@auto_answer("✅ Deleted!", alert=True)
async def del_cat_media2(call: CallbackQuery):
    try:
        cid = int(call.data.split("_")[1])
        set_category_media(cid, None)
        update_category_web_fields(cid, top_media=None)
    except (ValueError, IndexError):
        return
    try:
        await call.message.delete()
    except Exception:
        pass
    await bot.send_message(call.message.chat.id, MANAGE_PRODUCTS_TEXT, reply_markup=manage_products_kb())


@dp.callback_query(F.data == "adm_add_post_media")
@auto_answer()
async def set_post_media(call: CallbackQuery):
    items = get_all_items()
    kb = [[IBtn(text=i["name"], callback_data=f"setpostmd_{i['id']}", style="primary")] for i in items]
    kb.append([IBtn(text="Back", callback_data="adm_manage_products",
                    style="primary", icon_custom_emoji_id=ICON_BACK)])
    await safe_edit_or_send(call, "Select Plan to add File/Link (sent after purchase):", InlineKeyboardMarkup(inline_keyboard=kb))


@dp.callback_query(F.data.startswith("setpostmd_"))
@auto_answer()
async def set_post_media2(call: CallbackQuery, state: FSMContext):
    try:
        await state.update_data(item_id=int(call.data.split("_")[1]))
    except (ValueError, IndexError):
        return
    await safe_edit_or_send(call, "Send Video/Picture/File/Text/Voice:", cancel_inline())
    await state.set_state(AdminPostMedia.media)


@dp.message(AdminPostMedia.media)
async def set_post_media3(msg: Message, state: FSMContext):
    item_id = (await state.get_data()).get("item_id")
    if msg.photo:
        val = f"photo:{msg.photo[-1].file_id}"
    elif msg.video:
        val = f"video:{msg.video.file_id}"
    elif msg.document:
        val = f"document:{msg.document.file_id}"
    elif msg.audio:
        val = f"audio:{msg.audio.file_id}"
    elif msg.voice:
        val = f"voice:{msg.voice.file_id}"
    else:
        val = f"text:{msg.html_text or ''}"
    set_item_post_media(item_id, val)
    await msg.answer("✅ Saved!")
    await state.clear()


@dp.callback_query(F.data == "adm_del_post_media")
@auto_answer()
async def del_post_media(call: CallbackQuery):
    items = get_all_items()
    kb = [[IBtn(text=i["name"], callback_data=f"delpostmd_{i['id']}", style="primary")] for i in items]
    kb.append([IBtn(text="Back", callback_data="adm_manage_products",
                    style="primary", icon_custom_emoji_id=ICON_BACK)])
    await safe_edit_or_send(call, "Select Plan to delete File/Link:", InlineKeyboardMarkup(inline_keyboard=kb))


@dp.callback_query(F.data.startswith("delpostmd_"))
@auto_answer("✅ Deleted!", alert=True)
async def del_post_media2(call: CallbackQuery):
    try:
        set_item_post_media(int(call.data.split("_")[1]), None)
    except (ValueError, IndexError):
        return
    try:
        await call.message.delete()
    except Exception:
        pass
    await bot.send_message(call.message.chat.id, MANAGE_PRODUCTS_TEXT, reply_markup=manage_products_kb())


# ====================================================================================================
# [ STOCK SYSTEM ]
# ====================================================================================================

@dp.callback_query(F.data == "adm_manage_stock")
@auto_answer()
async def adm_manage_stock(call: CallbackQuery):
    cats = get_categories()
    if not cats:
        return await bot.send_message(call.message.chat.id, "No products yet!")

    kb = []
    for c in cats:
        items = get_items(c[0])
        plan_names = ", ".join([i["name"] for i in items]) if items else "No plans"
        kb.append([IBtn(text=f"{c[1]}: {plan_names}", callback_data=f"stkcat_{c[0]}",
                        style="primary", icon_custom_emoji_id=ICON_ADD_PLAN)])

    kb.append([IBtn(text="Back", callback_data="back_admin",
                    style="primary", icon_custom_emoji_id=ICON_BACK)])

    text = f'<tg-emoji emoji-id="{ICON_STOCK_PLAN}">📦</tg-emoji> <b>STOCK PLAN</b>\n\nSelect a product :'
    await safe_edit_or_send(call, text, InlineKeyboardMarkup(inline_keyboard=kb))


@dp.callback_query(F.data.startswith("stkcat_"))
@auto_answer()
async def stk_plan_pick(call: CallbackQuery):
    try:
        cat_id = int(call.data.split("_")[1])
    except (ValueError, IndexError):
        return
    cat = get_category(cat_id)
    if not cat:
        return
    items = get_items(cat_id)
    if not items:
        return await bot.send_message(call.message.chat.id, "No plans in this product!")

    kb = [[IBtn(text=i["name"], callback_data=f"stkopt_{i['id']}",
                style="primary", icon_custom_emoji_id=ICON_ADD_PLAN)] for i in items]
    kb.append([IBtn(text="Back", callback_data="adm_manage_stock",
                    style="primary", icon_custom_emoji_id=ICON_BACK)])
    await safe_edit_or_send(call, f"📂 <b>{format_cat_html(cat)}</b>\n\nSelect a Plan:", InlineKeyboardMarkup(inline_keyboard=kb))


@dp.callback_query(F.data.startswith("stkopt_"))
@auto_answer()
async def stk_options(call: CallbackQuery):
    try:
        item_id = int(call.data.split("_")[1])
    except (ValueError, IndexError):
        return
    item = get_item(item_id)
    if not item:
        return
    cat = get_category(item["cat_id"])
    cat_name = format_cat_html(cat) if cat else "?"
    is_unlim = is_item_unlimited(item_id)
    stock_display = "Unlimited" if is_unlim else str(count_stock(item_id))

    kb_rows = [
        [IBtn(text="Add Stock", callback_data=f"addstk_{item_id}", style="primary",
              icon_custom_emoji_id=ICON_ADD_FILE_LINK),
         IBtn(text="View Key", callback_data=f"viewkey_{item_id}", style="primary",
              icon_custom_emoji_id=ICON_ADD_PLAN)]
    ]
    if is_unlim:
        kb_rows.append([IBtn(text="🗑 លុបស្តុក Unlimited", callback_data=f"delunlim_{item_id}",
                             style="danger", icon_custom_emoji_id=ICON_DELETE_PRODUCT)])
    kb_rows.append([IBtn(text="Back", callback_data=f"stkcat_{item['cat_id']}",
                         style="primary", icon_custom_emoji_id=ICON_BACK)])
    kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)

    p_norm = float(item.get("price", 0.0))
    p_res = float(item.get("reseller_price", p_norm))

    text = (
        f'<tg-emoji emoji-id="{ICON_STOCK_PLAN}">📦</tg-emoji><b>STOCK PLAN</b>\n'
        f"━━━━━━━━━━━━━━━━━━━\n"
        f'<tg-emoji emoji-id="{ICON_STK_PRODUCT}">🏷</tg-emoji> Product: <b>{cat_name}</b>\n'
        f'<tg-emoji emoji-id="{ICON_STK_PLAN}">📌</tg-emoji> Plan: <b>{format_item_html(item)}</b>\n'
        f'<tg-emoji emoji-id="{ICON_STK_PRICE}">💵</tg-emoji> Price: <b>${p_norm:.2f}</b> | '
        f'<tg-emoji emoji-id="{ICON_STK_RESELLER}">🏷</tg-emoji> Reseller: <b>${p_res:.2f}</b>\n'
        f'<tg-emoji emoji-id="{ICON_STK_STOCK}">📊</tg-emoji> Available Stock: <b>{stock_display}</b>\n'
        f"━━━━━━━━━━━━━━━━━━━"
    )
    await safe_edit_or_send(call, text, kb)


@dp.callback_query(F.data.startswith("delunlim_"))
@auto_answer("✅ បានលុបស្តុក Unlimited រួចរាល់!", alert=True)
async def del_unlimited_stock_handler(call: CallbackQuery):
    try:
        item_id = int(call.data.split("_")[1])
    except (ValueError, IndexError):
        return
    clear_unlimited_stock(item_id)
    call.data = f"stkopt_{item_id}"
    await stk_options(call)


@dp.callback_query(F.data.startswith("addstk_"))
@auto_answer()
async def add_stock_choose_mode(call: CallbackQuery, state: FSMContext):
    try:
        item_id = int(call.data.split("_")[1])
    except (ValueError, IndexError):
        return
    item = get_item(item_id)
    if not item:
        return
    await state.clear()
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [IBtn(text="📦 ស្តុកធម្មតា", callback_data=f"addstkmode_normal_{item_id}", style="primary"),
         IBtn(text="♾️ Unlimited", callback_data=f"addstkmode_unlimited_{item_id}", style="success")],
        [IBtn(text="Back", callback_data=f"stkopt_{item_id}", style="danger",
              icon_custom_emoji_id=ICON_BACK)],
    ])
    text = (
        f'<tg-emoji emoji-id="{ICON_STOCK_PLAN}">📦</tg-emoji> <b>ជ្រើសរើសប្រភេទស្តុក</b>\n'
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"📌 Plan: <b>{format_item_html(item)}</b>\n\n"
        f"• <b>ស្តុកធម្មតា</b> : លក់មួយកាត់មួយ (តាមចំនួន Key)\n"
        f"• <b>Unlimited</b> : អេតតែ 1 ជាប់រហូត មិនចេះអស់ (លោតស្តុក Unlimited)"
    )
    await safe_edit_or_send(call, text, kb)


@dp.callback_query(F.data.startswith("addstkmode_"))
@auto_answer()
async def add_stock_start(call: CallbackQuery, state: FSMContext):
    parts = call.data.split("_")
    try:
        mode = parts[1]
        item_id = int(parts[2])
    except (ValueError, IndexError):
        return
    await state.update_data(item_id=item_id, mode=mode)
    if mode == "unlimited":
        text = (
            "♾️ <b>សូមផ្ញើស្តុក Unlimited ឥឡូវនេះ (តែ 1 ប៉ុណ្ណោះ)</b>\n"
            "(files / video / picture / link / text)\n\n"
            "<i>ស្តុកនេះនឹងជាប់តែមួយរហូត ហើយបង្ហាញជា Unlimited</i>"
        )
    else:
        text = (
            "📥 <b>សូមផ្ញើស្តុកធម្មតាឥឡូវនេះ</b>\n"
            "(as files / video / picture / link / text)\n\n"
            "<i>If text: one key per line</i>"
        )
    await safe_edit_or_send(call, text, cancel_inline())
    await state.set_state(AdminAddStock.keys)


@dp.message(AdminAddStock.keys)
async def add_stock_save(msg: Message, state: FSMContext):
    data = await state.get_data()
    item_id = data.get("item_id")
    mode = data.get("mode", "normal")
    if not item_id:
        await state.clear()
        return
    await state.clear()

    rows: List[Tuple[str, str]] = []
    sample_keys = []

    if msg.photo:
        rows.append((f"photo:{msg.photo[-1].file_id}", "file"))
        sample_keys.append("(photo file)")
    elif msg.video:
        rows.append((f"video:{msg.video.file_id}", "file"))
        sample_keys.append("(video file)")
    elif msg.document:
        rows.append((f"document:{msg.document.file_id}", "file"))
        sample_keys.append("(document file)")
    elif msg.text:
        if mode == "unlimited":
            k = msg.text.strip()
            if k:
                rows.append((k, "text"))
                sample_keys.append(k)
        else:
            lines = [L.strip() for L in msg.text.split("\n") if L.strip()]
            for k in lines:
                rows.append((k, "text"))
                sample_keys.append(k)
    else:
        return await msg.answer("❌ Unsupported format!", reply_markup=cancel_inline())

    if not rows:
        return await msg.answer("❌ សូមផ្ញើស្តុកត្រឹមត្រូវ!", reply_markup=cancel_inline())

    if mode == "unlimited":
        key_data, stype = rows[0]
        set_unlimited_stock(item_id, key_data, stype)
        added_label = "Unlimited"
        await msg.answer(
            f"✅ <b>DONE FOR ADD UNLIMITED STOCK!</b>\n\n"
            f"<b>NAME KEY (♾️ Unlimited)</b>\n"
            f"<code>{html.escape(sample_keys[0])}</code>"
        )
    else:
        added = add_stock_rows_bulk(item_id, rows, is_unlimited=0)
        added_label = str(added)
        key_list = "\n".join([f"<code>{html.escape(k)}</code>" for k in sample_keys[:20]])
        if len(sample_keys) > 20:
            key_list += f"\n... and {len(sample_keys) - 20} more"
        await msg.answer(f"✅ <b>DONE FOR ADD STOCK {added}!</b>\n\n<b>NAME KEY</b>\n{key_list}")

    item = get_item(item_id)
    if not item:
        return

    cat = get_category(item["cat_id"])
    cat_name = format_cat_html(cat) if cat else format_item_html(item)

    alert = (
        f'<tg-emoji emoji-id="6269366244462301331">📢</tg-emoji> '
        f"<b>ស្តុកថ្មីបានមកដល់ហេីយ!</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"ទំនិញ៖ <b>{cat_name}</b>\n"
        f"កញ្ចប់៖ <b>{format_item_html(item)}</b>\n"
        f"ចំនួនបន្ថែមថ្មី៖ <b>{added_label}</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f'<tg-emoji emoji-id="6181304696041378504">✅</tg-emoji> '
        f"<b>រួចរាល់សម្រាប់ទិញឥឡូវនេះ!</b>\n"
        f'<tg-emoji emoji-id="6071226041454564573">👉</tg-emoji> '
        f"ចុចប៊ូតុងខាងក្រោមដើម្បីទិញ៖"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[[IBtn(
        text="ទិញឥឡូវនេះ", callback_data="buy_now_direct",
        style="success", icon_custom_emoji_id="5312361253610475399")]])
    run_bg_task(broadcast_users(alert, kb))


async def _render_view_key(call: CallbackQuery, item_id: int):
    item = get_item(item_id)
    if not item:
        return await bot.send_message(call.message.chat.id, "Item not found.")
    cat = get_category(item["cat_id"])
    cat_name = format_cat_html(cat) if cat else "?"

    stocks = get_stock_list(item_id)

    if not stocks:
        text = (
            f"🔑 <b>VIEW KEY</b>\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"🏷 Product: <b>{cat_name}</b>\n"
            f"📌 Plan: <b>{format_item_html(item)}</b>\n\n"
            f"❌ <i>No keys in stock.</i>"
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [IBtn(text="Back", callback_data=f"stkopt_{item_id}", style="primary",
                  icon_custom_emoji_id=ICON_BACK)]
        ])
        await safe_edit_or_send(call, text, kb)
        return

    key_lines = [s[1] for s in stocks]
    txt_content = "\n".join(key_lines)
    file_bytes = txt_content.encode("utf-8")

    safe_fn = re.sub(r"[^\w\-]+", "_", str(item["name"])).strip("_") or f"plan_{item_id}"
    clean_filename = f"{safe_fn}_keys.txt"
    file = BufferedInputFile(file_bytes, filename=clean_filename)

    total_label = "♾️ Unlimited" if is_item_unlimited(item_id) else str(len(stocks))
    caption = (
        f"🔑 <b>VIEW ALL KEYS</b>\n"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"🏷 Product: <b>{cat_name}</b>\n"
        f"📌 Plan: <b>{format_item_html(item)}</b>\n"
        f"📊 Total Keys: <b>{total_label}</b>\n"
        f"━━━━━━━━━━━━━━━━━━━"
    )

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [IBtn(text="Back", callback_data=f"stkopt_{item_id}", style="primary",
              icon_custom_emoji_id=ICON_BACK)]
    ])

    try:
        await call.message.delete()
    except Exception:
        pass

    await bot.send_document(chat_id=call.message.chat.id, document=file, caption=caption, reply_markup=kb)


@dp.callback_query(F.data.startswith("viewkey_"))
@auto_answer()
async def view_key_handler(call: CallbackQuery):
    try:
        item_id = int(call.data.split("_")[1])
    except (ValueError, IndexError):
        return
    await _render_view_key(call, item_id)


# ====================================================================================================
# [ BROADCAST / RESELLER / ADMINS / MAINTENANCE / START MEDIA ]
# ====================================================================================================

@dp.callback_query(F.data == "adm_broadcast")
@auto_answer()
async def adm_broadcast(call: CallbackQuery, state: FSMContext):
    await safe_edit_or_send(
        call,
        "✍️ Send a message to broadcast to all users:\n(Link / Video / File / Picture / Voice / Text):",
        cancel_inline(),
    )
    await state.set_state(AdminBroadcast.msg)


@dp.message(AdminBroadcast.msg)
async def execute_broadcast(msg: Message, state: FSMContext):
    await state.clear()
    await msg.answer("Sending...")
    run_bg_task(_do_broadcast(msg))


async def _do_broadcast(msg: Message):
    users = db_all_users()
    success, fail = 0, 0
    html_caption = msg.html_text or ""

    for uid_str in users:
        try:
            uid = int(uid_str)
            if msg.text:
                await bot.send_message(uid, html_caption)
            elif msg.photo:
                await bot.send_photo(uid, msg.photo[-1].file_id, caption=html_caption)
            elif msg.video:
                await bot.send_video(uid, msg.video.file_id, caption=html_caption)
            elif msg.document:
                await bot.send_document(uid, msg.document.file_id, caption=html_caption)
            elif msg.audio:
                await bot.send_audio(uid, msg.audio.file_id, caption=html_caption)
            elif msg.voice:
                await bot.send_voice(uid, msg.voice.file_id, caption=html_caption)
            success += 1
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
            fail += 1
        except TelegramForbiddenError:
            fail += 1
        except Exception as e:
            logger.warning(f"Broadcast to {uid_str} failed: {e}")
            fail += 1
        await asyncio.sleep(0.05)

    try:
        await bot.send_message(
            msg.chat.id,
            f"📊 Sent to <b>{success + fail}</b> users \n"
            f"- ✅ Success: <b>{success}</b> \n- ❌ Failed: <b>{fail}</b>",
        )
    except Exception:
        pass


@dp.callback_query(F.data == "adm_reseller")
@auto_answer()
async def adm_reseller(call: CallbackQuery):
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [IBtn(text="View Resellers (Total Buy)", callback_data="view_resellers",
              style="success", icon_custom_emoji_id=ICON_RES_TITLE)],
        [IBtn(text="Add Reseller", callback_data="add_reseller", style="primary",
              icon_custom_emoji_id=ICON_CREATE_PRODUCT),
         IBtn(text="Del Reseller", callback_data="del_reseller", style="danger",
              icon_custom_emoji_id=ICON_DELETE_PRODUCT)],
        [IBtn(text="Back", callback_data="back_admin", style="primary",
              icon_custom_emoji_id=ICON_BACK)],
    ])
    await safe_edit_or_send(call, "<b>Manage Reseller</b>\n\nChoose an option:", kb)


@dp.callback_query(F.data == "view_resellers")
@auto_answer()
async def view_resellers(call: CallbackQuery):
    resellers = db_get_resellers()
    if not resellers:
        return await bot.send_message(call.message.chat.id, "❌ No resellers yet.")

    lines = [
        f'<tg-emoji emoji-id="{ICON_RES_TITLE}">👥</tg-emoji><b>RESELLER LIST</b>',
        "━━━━━━━━━━━━━━━━━━━━━━",
    ]
    grand_orders = 0
    grand_money = 0.0

    for idx, r in enumerate(resellers, 1):
        uname = f"@{r['username']}" if r["username"] else "—"
        lines.append(
            f"\n<b>{idx}. {html.escape(r['first_name'])}</b>\n"
            f'   <tg-emoji emoji-id="{ICON_RES_ID}">🆔</tg-emoji> ID: <code>{r["id"]}</code>\n'
            f'   <tg-emoji emoji-id="{ICON_RES_USER}">📛</tg-emoji> User: {uname}\n'
            f'   <tg-emoji emoji-id="{ICON_RES_ORDERS}">📦</tg-emoji> Orders: <b>{r["total_orders"]}</b>\n'
            f'   <tg-emoji emoji-id="{ICON_RES_PRICE}">💵</tg-emoji> Total Buy: <b>${r["total_spent"]:.2f}</b>'
        )
        grand_orders += r["total_orders"]
        grand_money += r["total_spent"]

    lines.append("\n━━━━━━━━━━━━━━━━━━━━━━")
    lines.append(f'<tg-emoji emoji-id="{ICON_RES_TITLE}">👥</tg-emoji> <b>Total Resellers:</b> <b>{len(resellers)}</b>')
    lines.append(f'<tg-emoji emoji-id="{ICON_RES_ORDERS}">📦</tg-emoji> <b>Total Buy (Orders):</b> <b>{grand_orders}</b>')
    lines.append(f'<tg-emoji emoji-id="{ICON_RES_TOTAL_MONEY}">💰</tg-emoji> <b>Total Buy (Money):</b> <b>${grand_money:.2f}</b>')

    text = "\n".join(lines)
    if len(text) > 4000:
        text = text[:3900] + "\n\n<i>... truncated</i>"

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [IBtn(text="Refresh", callback_data="view_resellers", style="primary",
              icon_custom_emoji_id=ICON_REFRESH),
         IBtn(text="Back", callback_data="adm_reseller", style="primary",
              icon_custom_emoji_id=ICON_BACK)],
    ])
    await safe_edit_or_send(call, text, kb)


@dp.callback_query(F.data == "add_reseller")
@auto_answer()
async def add_reseller_st(call: CallbackQuery, state: FSMContext):
    await safe_edit_or_send(call, "Enter User ID to add as Reseller:", cancel_inline())
    await state.set_state(AdminReseller.add_id)


@dp.message(AdminReseller.add_id)
async def add_reseller_save(msg: Message, state: FSMContext):
    try:
        rid = int((msg.text or "").strip())
        db_upsert_user(rid, is_reseller=1)
        await msg.answer(f"✅ User <code>{rid}</code> is now a Reseller (ទទួលបានតម្លៃពិសេស)!")
    except ValueError:
        await msg.answer("❌ Invalid ID.")
    except Exception as e:
        await msg.answer(f"❌ Error: {e}")
    await state.clear()


@dp.callback_query(F.data == "del_reseller")
@auto_answer()
async def del_reseller_st(call: CallbackQuery, state: FSMContext):
    await safe_edit_or_send(call, "Enter User ID to remove from Reseller:", cancel_inline())
    await state.set_state(AdminReseller.del_id)


@dp.message(AdminReseller.del_id)
async def del_reseller_save(msg: Message, state: FSMContext):
    try:
        rid = int((msg.text or "").strip())
        db_upsert_user(rid, is_reseller=0)
        await msg.answer(f"✅ User <code>{rid}</code> removed from Reseller.")
    except ValueError:
        await msg.answer("❌ Invalid ID.")
    except Exception as e:
        await msg.answer(f"❌ Error: {e}")
    await state.clear()


@dp.callback_query(F.data == "adm_manage_admins")
@auto_answer()
async def adm_manage_admins(call: CallbackQuery):
    await safe_edit_or_send(call, "<b>MANAGE ADMINS</b>\n\nសូមជ្រើសរើសជម្រើសខាងក្រោម៖", manage_admins_kb())


@dp.callback_query(F.data == "adm_view_admins")
@auto_answer()
async def adm_view_admins(call: CallbackQuery):
    admins = db_get_admins()
    lines = [
        f'<tg-emoji emoji-id="{ICON_VIEW_ADMINS}">👑</tg-emoji> <b>បញ្ជីរាយនាម ADMIN ទាំងអស់</b>',
        "━━━━━━━━━━━━━━━━━━━━━━",
    ]
    for idx, a in enumerate(admins, 1):
        uname = f"@{a['username']}" if a["username"] else "—"
        role = " <b>Owner</b>" if a["is_owner"] else "<b>Admin</b>"
        lines.append(
            f"<b>{idx}. {html.escape(a['first_name'])}</b> ({role})\n"
            f"   🆔 ID: <code>{a['id']}</code>\n"
            f"   📛 User: {uname}\n"
        )
    lines.append("━━━━━━━━━━━━━━━━━━━━━━")
    lines.append(f"👥 <b>សរុប Admin:</b> <b>{len(admins)}</b> នាក់")

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [IBtn(text="🔄 Refresh", callback_data="adm_view_admins", style="primary"),
         IBtn(text="Back", callback_data="adm_manage_admins", style="primary",
              icon_custom_emoji_id=ICON_BACK)],
    ])
    await safe_edit_or_send(call, "\n".join(lines), kb)


@dp.callback_query(F.data == "adm_add_admin")
async def adm_add_admin_st(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != OWNER_ID:
        return await quick_answer(call, "⚠️ មានតែ Owner ប៉ុណ្ណោះដែលអាចតែងតាំង Admin បាន!", show_alert=True)
    await quick_answer(call)
    text = (
        f'<tg-emoji emoji-id="{ICON_ADD_ADMIN}">➕</tg-emoji> '
        f"<b>Add Admin:</b>\n\nសូមផ្ញើ <b>User ID</b> របស់បុគ្គលដែលអ្នកចង់តែងតាំងជា Admin:"
    )
    await safe_edit_or_send(call, text, cancel_inline())
    await state.set_state(AdminAdmin.add_id)


@dp.message(AdminAdmin.add_id)
async def adm_add_admin_save(msg: Message, state: FSMContext):
    try:
        target_id = int((msg.text or "").strip())
        db_upsert_user(target_id, is_admin=1)
        await msg.answer(f"✅ User ID <code>{target_id}</code> ត្រូវបានតែងតាំងជា <b>Admin</b> ដោយជោគជ័យ!")
    except ValueError:
        await msg.answer("❌ Invalid ID! សូមបញ្ចូល User ID ជាលេខត្រឹមត្រូវ។")
    except Exception as e:
        await msg.answer(f"❌ Error: {e}")
    await state.clear()


@dp.callback_query(F.data == "adm_del_admin")
async def adm_del_admin_st(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != OWNER_ID:
        return await quick_answer(call, "មានតែ Owner ប៉ុណ្ណោះដែលអាចដកសិទ្ធិ Admin បាន!", show_alert=True)
    await quick_answer(call)
    text = (
        f'<tg-emoji emoji-id="{ICON_DEL_ADMIN}">🗑️</tg-emoji> '
        f"<b>Del Admin:</b>\n\nសូមផ្ញើ <b>User ID</b> របស់ Admin ដែលអ្នកចង់ដកសិទ្ធិចេញ (មិនអាចដក Owner បានទេ):"
    )
    await safe_edit_or_send(call, text, cancel_inline())
    await state.set_state(AdminAdmin.del_id)


@dp.message(AdminAdmin.del_id)
async def adm_del_admin_save(msg: Message, state: FSMContext):
    try:
        target_id = int((msg.text or "").strip())
        if target_id == OWNER_ID:
            await state.clear()
            return await msg.answer("❌ <b>មិនអាចដកសិទ្ធិ Owner បានទេ!</b>")
        db_upsert_user(target_id, is_admin=0)
        await msg.answer(f"✅ User ID <code>{target_id}</code> ត្រូវបានដកសិទ្ធិពី Admin រួចរាល់។")
    except ValueError:
        await msg.answer("❌ Invalid ID! សូមបញ្ចូល User ID ជាលេខត្រឹមត្រូវ។")
    except Exception as e:
        await msg.answer(f"❌ Error: {e}")
    await state.clear()


@dp.callback_query(F.data == "adm_maintenance")
@auto_answer()
async def adm_maintenance_menu(call: CallbackQuery):
    text, kb = maintenance_kb()
    await safe_edit_or_send(call, text, kb)


@dp.callback_query(F.data == "adm_maint_open")
@auto_answer("✅ Bot ត្រូវបានបើកដំណើរការធម្មតាវិញ!", alert=True)
async def adm_maint_open_handler(call: CallbackQuery):
    db_set_setting("maintenance", "0")
    text, kb = maintenance_kb()
    await safe_edit_or_send(call, text, kb)


@dp.callback_query(F.data == "adm_maint_close")
@auto_answer("🔴 Bot ត្រូវបានបិទ (Maintenance Mode)!", alert=True)
async def adm_maint_close_handler(call: CallbackQuery):
    db_set_setting("maintenance", "1")
    text, kb = maintenance_kb()
    await safe_edit_or_send(call, text, kb)


@dp.callback_query(F.data == "adm_start_media")
@auto_answer()
async def adm_start_media(call: CallbackQuery, state: FSMContext):
    await safe_edit_or_send(call, "Send Video or Picture for /start (or type 'del' to remove):", cancel_inline())
    await state.set_state(AdminStartMedia.media)


@dp.message(AdminStartMedia.media)
async def save_start_media(msg: Message, state: FSMContext):
    if msg.text and msg.text.lower() == "del":
        data = _load_db()
        data["settings"].pop("start_media", None)
        _save_db(data)
    elif msg.photo:
        db_set_setting("start_media", f"photo:{msg.photo[-1].file_id}")
    elif msg.video:
        db_set_setting("start_media", f"video:{msg.video.file_id}")
    await msg.answer("✅ Saved!")
    await state.clear()


@dp.callback_query(F.data == "adm_change_lang")
async def adm_change_lang_handler(call: CallbackQuery):
    current = get_admin_lang()
    new_lang = "km" if current == "en" else "en"
    db_set_setting("admin_lang", new_lang)
    msg_txt = t("lang_switched_km") if new_lang == "km" else t("lang_switched_en")
    await quick_answer(call, msg_txt, show_alert=True)
    await safe_edit_or_send(call, f"<b>{t('admin_panel')}</b>", admin_main_kb())


@dp.callback_query(F.data == "ignore")
async def ignore_cb(call: CallbackQuery):
    await quick_answer(call)


# ====================================================================================================
# [ MAIN: RUN BOT + MINI APP WEB SERVER TOGETHER ]
# ====================================================================================================

async def main():
    logger.info("Starting SINA STORE Bot + Telegram Mini App Server...")

    # 1) Start aiohttp Mini App Web Server
    app = create_web_app()
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, WEB_HOST, WEB_PORT)
    await site.start()
    logger.info(f"Mini App Web Server listening on http://{WEB_HOST}:{WEB_PORT}")

    # 2) Configure Telegram Bot commands & Menu Button
    try:
        await bot.delete_webhook(drop_pending_updates=True)
    except Exception as e:
        logger.warning(f"delete_webhook failed: {e}")

    try:
        await bot.set_my_commands([
            BotCommand(command="start", description="ចាប់ផ្ដើម bot ឥឡូវនេះ / Start"),
            BotCommand(command="buy", description="មើលទំនិញ / View Products"),
        ])
    except Exception as e:
        logger.warning(f"set_my_commands failed: {e}")

    await sync_bot_menu_button()

    # 3) Run Aiogram Polling
    try:
        await dp.start_polling(
            bot,
            polling_timeout=30,
            backoff=0.02,
            allowed_updates=dp.resolve_used_update_types(),
        )
    finally:
        await runner.cleanup()
        await close_http()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
