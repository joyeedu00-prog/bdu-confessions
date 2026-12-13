import os
import json
import html
import time
import uuid
from contextlib import contextmanager
from threading import Thread
from flask import Flask
import telebot
from telebot import types
from psycopg2.extras import RealDictCursor
from psycopg2.pool import ThreadedConnectionPool

# ---------------- CONFIGURATION ----------------
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
ADMIN_GROUP_ID = int(os.environ.get("ADMIN_GROUP_ID", "").strip())
CHANNEL_ID = os.environ.get("CHANNEL_ID", "").strip()
BOT_USERNAME = os.environ.get("BOT_USERNAME", "").strip().lstrip("@")
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
COMMENTS_PER_PAGE = 10
# ------------------------------------------------

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN environment variable is missing!")

if not ADMIN_GROUP_ID:
    raise RuntimeError("ADMIN_GROUP_ID environment variable is missing!")

if not CHANNEL_ID:
    raise RuntimeError("CHANNEL_ID environment variable is missing!")

if not BOT_USERNAME:
    raise RuntimeError("BOT_USERNAME environment variable is missing!")

if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL environment variable is missing!")


bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")

# --- MINI WEB SERVER (Keeps Render Free Tier Awake) ---
web_app = Flask('')

@web_app.route('/')
def health_check():
    return "BDU Confessions Engine 24/7 is Live & Healthy!", 200

def run_web():
    port = int(os.environ.get("PORT", 8080))
    web_app.run(host="0.0.0.0", port=port, threaded=True)

def keep_alive():
    server_thread = Thread(target=run_web)
    server_thread.daemon = True
    server_thread.start()

keep_alive()

# --- POSTGRESQL CONNECTION POOL & HELPERS ---
db_pool = None

def init_pool():
    global db_pool
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL environment variable is missing!")
    if db_pool is None:
        db_pool = ThreadedConnectionPool(
            minconn=1,
            maxconn=10,
            dsn=DATABASE_URL,
            cursor_factory=RealDictCursor
        )

@contextmanager
def get_db():
    if db_pool is None:
        init_pool()
    conn = db_pool.getconn()
    try:
        yield conn
    except Exception:
        conn.rollback()
        raise
    finally:
        db_pool.putconn(conn)

def init_db():
    init_pool()
    with get_db() as conn:
        with conn:
            with conn.cursor() as cur:
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS confession_meta (
                        id INT PRIMARY KEY,
                        next_num INT NOT NULL
                    );
                """)
                cur.execute("""
                    INSERT INTO confession_meta (id, next_num)
                    VALUES (1, 224)
                    ON CONFLICT (id) DO NOTHING;
                """)

                cur.execute("""
                    CREATE TABLE IF NOT EXISTS confession_posts (
                        confession_num TEXT PRIMARY KEY,
                        msg_id BIGINT,
                        body TEXT,
                        tags TEXT,
                        author_id TEXT
                    );
                """)
                cur.execute("""
                    INSERT INTO confession_posts (confession_num, msg_id, body, tags, author_id)
                    VALUES ('18', 32, 'Put the actual confession text here', '#Other', '')
                    ON CONFLICT (confession_num) DO NOTHING;
                """)

                cur.execute("""
                    CREATE TABLE IF NOT EXISTS pending_confessions (
                        submission_id TEXT PRIMARY KEY,
                        author_id TEXT NOT NULL,
                        body TEXT NOT NULL,
                        tags TEXT NOT NULL
                    );
                """)

                cur.execute("""
                    CREATE TABLE IF NOT EXISTS confession_comments (
                        id SERIAL PRIMARY KEY,
                        confession_num TEXT NOT NULL,
                        c_type TEXT NOT NULL DEFAULT 'text',
                        c_text TEXT,
                        file_id TEXT,
                        sender_id TEXT,
                        reply_to INT,
                        timestamp TEXT,
                        liked_by JSONB NOT NULL DEFAULT '[]'::jsonb,
                        disliked_by JSONB NOT NULL DEFAULT '[]'::jsonb
                    );
                """)
                cur.execute("""
                    CREATE INDEX IF NOT EXISTS idx_confession_comments_num_id
                    ON confession_comments (confession_num, id);
                """)

                cur.execute("""
                    CREATE TABLE IF NOT EXISTS confession_users (
                        user_id TEXT PRIMARY KEY,
                        nickname TEXT,
                        bio TEXT NOT NULL DEFAULT 'No bio set',
                        aura INT NOT NULL DEFAULT 0
                    );
                """)

                cur.execute("""
                    CREATE TABLE IF NOT EXISTS support_tickets (
                        ticket_id TEXT PRIMARY KEY,
                        user_id TEXT NOT NULL,
                        status TEXT NOT NULL DEFAULT 'open',
                        active_admin_id TEXT,
                        created_at TEXT
                    );
                """)
        print("[DB] PostgreSQL pool and tables ready!", flush=True)

def get_current_counter():
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT next_num FROM confession_meta WHERE id = 1;")
            row = cur.fetchone()
            return int(row["next_num"]) if row else 197

def save_counter(num):
    with get_db() as conn:
        with conn:
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO confession_meta (id, next_num)
                    VALUES (1, %s)
                    ON CONFLICT (id) DO UPDATE SET next_num = EXCLUDED.next_num;
                """, (int(num),))

def claim_next_confession_num():
    with get_db() as conn:
        with conn:
            with conn.cursor() as cur:
                cur.execute("""
                    UPDATE confession_meta
                    SET next_num = next_num + 1
                    WHERE id = 1
                    RETURNING next_num - 1 AS assigned_num;
                """)
                row = cur.fetchone()
                if not row:
                    raise RuntimeError("confession_meta row id=1 is missing")
                return int(row["assigned_num"])

def save_pending_confession(submission_id, author_id, body, tags):
    with get_db() as conn:
        with conn:
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO pending_confessions (submission_id, author_id, body, tags)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (submission_id) DO UPDATE SET
                        author_id = EXCLUDED.author_id,
                        body = EXCLUDED.body,
                        tags = EXCLUDED.tags;
                """, (str(submission_id), str(author_id), body, tags))

def get_pending_confession(submission_id):
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM pending_confessions WHERE submission_id = %s;", (str(submission_id),))
            return cur.fetchone()

def delete_pending_confession(submission_id):
    with get_db() as conn:
        with conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM pending_confessions WHERE submission_id = %s;", (str(submission_id),))

def get_post_info(c_num):
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM confession_posts WHERE confession_num = %s;", (str(c_num),))
            row = cur.fetchone()
            if not row:
                return {}
            return {
                "msg_id": row["msg_id"],
                "text": row["body"] or "",
                "tags": row["tags"] or "",
                "author_id": str(row["author_id"] or "")
            }

def save_post_info(c_num, msg_id, text, tags, author_id):
    with get_db() as conn:
        with conn:
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO confession_posts (confession_num, msg_id, body, tags, author_id)
                    VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT (confession_num) DO UPDATE SET
                        msg_id = EXCLUDED.msg_id,
                        body = EXCLUDED.body,
                        tags = EXCLUDED.tags,
                        author_id = EXCLUDED.author_id;
                """, (str(c_num), int(msg_id), text, tags, str(author_id)))

def get_comments_for_confession(c_num):
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT * FROM confession_comments
                WHERE confession_num = %s
                ORDER BY id ASC;
            """, (str(c_num),))
            return cur.fetchall()

def get_comments_page(c_num, page=0, per_page=COMMENTS_PER_PAGE):
    safe_page = max(0, int(page))
    offset = safe_page * per_page
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT COUNT(*) AS total
                FROM confession_comments
                WHERE confession_num = %s;
            """, (str(c_num),))
            total = int((cur.fetchone() or {}).get("total") or 0)

            cur.execute("""
                SELECT *
                FROM confession_comments
                WHERE confession_num = %s
                ORDER BY id ASC
                LIMIT %s OFFSET %s;
            """, (str(c_num), int(per_page), int(offset)))
            rows = cur.fetchall()
    return rows, total

def get_comment_by_id(comment_id):
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM confession_comments WHERE id = %s;", (int(comment_id),))
            return cur.fetchone()

def add_comment_to_db(c_num, comment_dict):
    sender_str = str(comment_dict.get("sender_id") or "").strip()
    with get_db() as conn:
        with conn:
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO confession_comments
                    (confession_num, c_type, c_text, file_id, sender_id, reply_to, timestamp, liked_by, disliked_by)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb);
                """, (
                    str(c_num),
                    comment_dict.get("type", "text"),
                    comment_dict.get("text", ""),
                    comment_dict.get("file_id"),
                    sender_str,
                    comment_dict.get("reply_to"),
                    comment_dict.get("timestamp", ""),
                    json.dumps([]),
                    json.dumps([])
                ))

def recalculate_user_aura(target_uid):
    if not target_uid:
        return 0
    s_uid = str(target_uid).strip()
    with get_db() as conn:
        with conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT liked_by, disliked_by
                    FROM confession_comments
                    WHERE sender_id = %s;
                """, (s_uid,))
                rows = cur.fetchall()

                net_aura = 0
                for r in rows:
                    likes_count = len(r.get("liked_by") or [])
                    dislikes_count = len(r.get("disliked_by") or [])
                    net_aura += (likes_count - dislikes_count)

                cur.execute("""
                    INSERT INTO confession_users (user_id, nickname, bio, aura)
                    VALUES (%s, NULL, 'No bio set', %s)
                    ON CONFLICT (user_id) DO UPDATE SET aura = EXCLUDED.aura;
                """, (s_uid, net_aura))
                return net_aura

def update_comment_votes(comment_db_id, liked_by, disliked_by, comment_author_id):
    with get_db() as conn:
        with conn:
            with conn.cursor() as cur:
                cur.execute("""
                    UPDATE confession_comments
                    SET liked_by = %s::jsonb, disliked_by = %s::jsonb
                    WHERE id = %s;
                """, (json.dumps(liked_by), json.dumps(disliked_by), int(comment_db_id)))

    if comment_author_id:
        recalculate_user_aura(comment_author_id)

def get_user_profile(uid):
    s_uid = str(uid).strip()
    with get_db() as conn:
        with conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM confession_users WHERE user_id = %s;", (s_uid,))
                row = cur.fetchone()
                if not row:
                    cur.execute("""
                        INSERT INTO confession_users (user_id, nickname, bio, aura)
                        VALUES (%s, NULL, 'No bio set', 0)
                        ON CONFLICT (user_id) DO NOTHING
                        RETURNING *;
                    """, (s_uid,))
                    row = cur.fetchone()
                    if not row:
                        cur.execute("SELECT * FROM confession_users WHERE user_id = %s;", (s_uid,))
                        row = cur.fetchone()
                return dict(row) if row else {"user_id": s_uid, "nickname": None, "bio": "No bio set", "aura": 0}

def update_user_profile(uid, nickname=None, bio=None):
    s_uid = str(uid).strip()
    existing = get_user_profile(s_uid)
    new_nick = nickname if nickname is not None else existing.get("nickname")
    new_bio = bio if bio is not None else (existing.get("bio") or "No bio set")
    current_aura = int(existing.get("aura") or 0)

    with get_db() as conn:
        with conn:
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO confession_users (user_id, nickname, bio, aura)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (user_id) DO UPDATE SET
                        nickname = EXCLUDED.nickname,
                        bio = EXCLUDED.bio;
                """, (s_uid, new_nick, new_bio, current_aura))

    return get_user_profile(s_uid)

def create_or_get_ticket(uid):
    s_uid = str(uid).strip()
    with get_db() as conn:
        with conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT * FROM support_tickets
                    WHERE user_id = %s AND status = 'open'
                    ORDER BY created_at DESC LIMIT 1;
                """, (s_uid,))
                existing = cur.fetchone()
                if existing:
                    return existing["ticket_id"]

                ticket_id = f"TKT-{uuid.uuid4().hex[:6].upper()}"
                cur.execute("""
                    INSERT INTO support_tickets (ticket_id, user_id, status, active_admin_id, created_at)
                    VALUES (%s, %s, 'open', NULL, %s);
                """, (ticket_id, s_uid, time.strftime("%Y-%m-%d %H:%M:%S")))
                return ticket_id

def get_ticket(ticket_id):
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM support_tickets WHERE ticket_id = %s;", (str(ticket_id),))
            return cur.fetchone()

def set_ticket_active_admin(ticket_id, admin_id):
    with get_db() as conn:
        with conn:
            with conn.cursor() as cur:
                cur.execute("""
                    UPDATE support_tickets
                    SET active_admin_id = %s, status = 'open'
                    WHERE ticket_id = %s;
                """, (str(admin_id), str(ticket_id)))

def clear_ticket_active_admin(ticket_id):
    with get_db() as conn:
        with conn:
            with conn.cursor() as cur:
                cur.execute("""
                    UPDATE support_tickets
                    SET active_admin_id = NULL
                    WHERE ticket_id = %s;
                """, (str(ticket_id),))

init_db()

users_data = {}
admin_reply_sessions = {}
rate_limit_cache = {}

ALL_CATEGORIES = [
    "Relationship", "Family", "Exam", "School",
    "Friendship", "Religion", "Mental", "Addiction",
    "Harassment", "Crush", "Health", "Trauma",
    "Sexual", "General", "Information", "Other"
]

# ---------- SAFE PARSING HELPERS ----------
def parse_int_or_none(value):
    if value is None:
        return None
    s = str(value).strip()
    if s.isdigit():
        return int(s)
    return None

def parse_cpage_data(data):
    parts = data.split("_", 2)
    if len(parts) != 3:
        return None, None
    c_num = parts[1].strip()
    page = parse_int_or_none(parts[2])
    if not c_num or page is None or page < 0:
        return None, None
    return c_num, page

def parse_vote_or_reply_data(data):
    parts = data.split("_", 2)
    if len(parts) != 3:
        return None, None, None
    action, c_num, comment_id_str = parts[0].strip(), parts[1].strip(), parts[2].strip()
    comment_id = parse_int_or_none(comment_id_str)
    if not action or not c_num or comment_id is None or comment_id <= 0:
        return None, None, None
    return action, c_num, comment_id

# ---------- KEYBOARDS ----------
def main_menu_keyboard():
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    markup.row(types.KeyboardButton("✍️ Confess"))
    markup.row(types.KeyboardButton("👤 Profile"), types.KeyboardButton("ℹ️ Help"))
    return markup

def cancel_reply_keyboard():
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True)
    markup.row(types.KeyboardButton("❌ Cancel"))
    return markup

def help_inline_markup():
    markup = types.InlineKeyboardMarkup(row_width=1)
    markup.add(types.InlineKeyboardButton("📩 Contact Admin", callback_data="help_contact_admin"))
    return markup

def ticket_admin_markup(ticket_id):
    markup = types.InlineKeyboardMarkup(row_width=1)
    markup.add(types.InlineKeyboardButton("💬 Reply to User", callback_data=f"tkt_reply_{ticket_id}"))
    return markup

def preview_inline_markup():
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.row(
        types.InlineKeyboardButton("✅ Submit", callback_data="btn_submit"),
        types.InlineKeyboardButton("✍ Edit", callback_data="btn_edit")
    )
    markup.row(types.InlineKeyboardButton("❌ Cancel", callback_data="btn_cancel"))
    return markup

def categories_inline_markup(selected_cats):
    markup = types.InlineKeyboardMarkup(row_width=2)
    buttons = []
    for cat in ALL_CATEGORIES:
        prefix = "✅ " if cat in selected_cats else ""
        buttons.append(types.InlineKeyboardButton(f"{prefix}{cat}", callback_data=f"toggle_{cat}"))
    markup.add(*buttons)
    count = len(selected_cats)
    markup.row(types.InlineKeyboardButton(f"➡️ Done Selecting ({count}/3)", callback_data="done_cats"))
    markup.row(types.InlineKeyboardButton("❌ Cancel Selection", callback_data="btn_cancel"))
    return markup

def profile_inline_markup():
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.row(types.InlineKeyboardButton("✍ Edit Profile", callback_data="prof_edit"))
    markup.row(types.InlineKeyboardButton("📑 My Confessions", callback_data="prof_confessions"),
               types.InlineKeyboardButton("💬 My Comments", callback_data="prof_comments"))
    markup.row(types.InlineKeyboardButton("👥 Following", callback_data="prof_following"),
               types.InlineKeyboardButton("👥 Followers", callback_data="prof_followers"))
    markup.row(types.InlineKeyboardButton("⚙️ Settings", callback_data="prof_settings"))
    markup.row(types.InlineKeyboardButton("💬 My Chats", callback_data="prof_chats"))
    return markup

def edit_profile_inline_markup():
    markup = types.InlineKeyboardMarkup(row_width=1)
    markup.add(
        types.InlineKeyboardButton("✏️ Change Nickname", callback_data="edit_prof_nick"),
        types.InlineKeyboardButton("📝 Set/Update Bio", callback_data="edit_prof_bio"),
        types.InlineKeyboardButton("🔙 Back to Profile", callback_data="back_to_profile")
    )
    return markup

def channel_comment_button(c_num, count):
    markup = types.InlineKeyboardMarkup()
    url = f"https://t.me/{BOT_USERNAME}?start=comm_{c_num}"
    markup.add(types.InlineKeyboardButton(f"💬 View / Add Comments ({count})", url=url))
    return markup

def confession_hub_markup(c_num, count):
    markup = types.InlineKeyboardMarkup(row_width=1)
    b_add = types.InlineKeyboardButton("➕ Add Comment", callback_data=f"hub_add_{c_num}")
    b_browse = types.InlineKeyboardButton(f"💬 Browse Comments ({count})", callback_data=f"hub_browse_{c_num}")
    markup.add(b_add, b_browse)
    return markup

def comment_action_markup(c_num, comment_id, likes, dislikes):
    markup = types.InlineKeyboardMarkup(row_width=3)
    markup.row(
        types.InlineKeyboardButton(f"👍🏼 {likes}", callback_data=f"like_{c_num}_{comment_id}"),
        types.InlineKeyboardButton(f"👎🏼 {dislikes}", callback_data=f"dislike_{c_num}_{comment_id}"),
        types.InlineKeyboardButton("Reply", callback_data=f"rep_{c_num}_{comment_id}")
    )
    return markup

def is_admin_user(user_id):
    if not user_id:
        return False
    try:
        member = bot.get_chat_member(ADMIN_GROUP_ID, int(user_id))
        return member.status in ["creator", "administrator"]
    except Exception:
        return False

# ---------- REAL-TIME CHANNEL BUTTON UPDATE ----------
def update_channel_comment_count(c_num):
    post_info = get_post_info(c_num)
    msg_id = post_info.get("msg_id")
    comments_list = get_comments_for_confession(c_num)
    total_comments = len(comments_list)

    if not msg_id:
        print(f"[Warning] No message ID found for confession #{c_num}", flush=True)
        return

    try:
        bot.edit_message_reply_markup(
            chat_id=CHANNEL_ID,
            message_id=int(msg_id),
            reply_markup=channel_comment_button(c_num, total_comments)
        )
    except Exception as e:
        print(f"[Error] Failed to edit channel markup: {e}", flush=True)

# ---------- CONFESSION LANDING HUB & COMMENT BROWSING ----------
def show_confession_hub(chat_id, c_num):
    post_info = get_post_info(c_num)
    original_text = post_info.get("text", "")
    original_tags = post_info.get("tags", "")
    comments_list = get_comments_for_confession(c_num)
    count = len(comments_list)

    parts = [f"<b>Confession #{c_num}</b>"]
    if original_text:
        parts.append(html.escape(original_text))
    if original_tags:
        parts.append(html.escape(original_tags))

    hub_text = "\n\n".join(parts)
    bot.send_message(chat_id, hub_text, reply_markup=confession_hub_markup(c_num, count), parse_mode="HTML")

def display_browse_comments(chat_id, c_num, page=0):
    post_info = get_post_info(c_num)
    confession_author_id = str(post_info.get("author_id") or "").strip()
    page_comments, total = get_comments_page(c_num, page=page, per_page=COMMENTS_PER_PAGE)

    if total == 0:
        markup = types.InlineKeyboardMarkup()
        markup.add(types.InlineKeyboardButton("➕ Add the First Comment", callback_data=f"hub_add_{c_num}"))
        bot.send_message(
            chat_id,
            f"💬 <b>Comments for Confession #{c_num}</b>\n\nNo comments yet! Be the first to share your thoughts anonymously.",
            reply_markup=markup,
            parse_mode="HTML"
        )
        return

    total_pages = max(1, (total + COMMENTS_PER_PAGE - 1) // COMMENTS_PER_PAGE)
    safe_page = min(max(0, int(page)), total_pages - 1)
    if safe_page != page:
        page_comments, total = get_comments_page(c_num, page=safe_page, per_page=COMMENTS_PER_PAGE)

    profile_cache = {}
    for c in page_comments:
        comment_id = int(c["id"])
        c_text = c.get("c_text", "")
        c_type = c.get("c_type", "text")
        c_sender_id = str(c.get("sender_id") or "").strip()
        liked_by = c.get("liked_by") or []
        disliked_by = c.get("disliked_by") or []
        c_likes = len(liked_by)
        c_dislikes = len(disliked_by)
        c_reply_to_id = c.get("reply_to")
        c_file_id = c.get("file_id")

        display_name = "Anonymous"
        aura_count = 0
        link_url = ""

        if c_sender_id:
            if c_sender_id not in profile_cache:
                profile_cache[c_sender_id] = get_user_profile(c_sender_id)
            author_prof = profile_cache[c_sender_id]
            nick = (author_prof.get("nickname") or "").strip()
            if confession_author_id and c_sender_id == confession_author_id:
                display_name = "⚜️ Confession Author"
            elif nick:
                display_name = nick
            aura_count = int(author_prof.get("aura") or 0)
            link_url = f"https://t.me/{BOT_USERNAME}?start=user_{c_sender_id}"

        safe_name = html.escape(str(display_name))
        user_link = f"<a href=\"{link_url}\"><b>{safe_name}</b></a>" if link_url else f"<b>{safe_name}</b>"
        user_info = f"👤 {user_link}    ⚡ {aura_count} Aura"

        reply_quote = ""
        if c_reply_to_id is not None:
            ref_c = get_comment_by_id(c_reply_to_id)
            if ref_c:
                ref_snippet = ref_c.get("c_text", "Media")
                clean_snippet = html.escape(str(ref_snippet)[:100])
                reply_quote = f"<blockquote>💬 {clean_snippet}</blockquote>\n"

        try:
            if c_type == "sticker" and c_file_id:
                if reply_quote:
                    bot.send_message(chat_id, reply_quote, parse_mode="HTML")
                bot.send_sticker(chat_id, c_file_id)
                bot.send_message(
                    chat_id, user_info,
                    reply_markup=comment_action_markup(c_num, comment_id, c_likes, c_dislikes),
                    parse_mode="HTML", disable_web_page_preview=True
                )
            elif c_type == "animation" and c_file_id:
                if reply_quote:
                    bot.send_message(chat_id, reply_quote, parse_mode="HTML")
                bot.send_animation(chat_id, c_file_id)
                bot.send_message(
                    chat_id, user_info,
                    reply_markup=comment_action_markup(c_num, comment_id, c_likes, c_dislikes),
                    parse_mode="HTML", disable_web_page_preview=True
                )
            else:
                clean_text = html.escape(str(c_text)) if c_text else ""
                body_message = f"{reply_quote}💬 {clean_text}\n\n{user_info}"
                bot.send_message(
                    chat_id, body_message,
                    reply_markup=comment_action_markup(c_num, comment_id, c_likes, c_dislikes),
                    parse_mode="HTML", disable_web_page_preview=True
                )
        except Exception as e:
            print(f"[Error rendering comment]: {e}", flush=True)

    start_num = safe_page * COMMENTS_PER_PAGE + 1
    end_num = start_num + len(page_comments) - 1
    bottom_markup = types.InlineKeyboardMarkup(row_width=2)
    nav_buttons = []
    if safe_page > 0:
        nav_buttons.append(types.InlineKeyboardButton("⬅️ Prev", callback_data=f"cpage_{c_num}_{safe_page - 1}"))
    if safe_page < total_pages - 1:
        nav_buttons.append(types.InlineKeyboardButton("Next ➡️", callback_data=f"cpage_{c_num}_{safe_page + 1}"))
    if nav_buttons:
        bottom_markup.row(*nav_buttons)
    bottom_markup.add(types.InlineKeyboardButton("➕ Add Your Comment", callback_data=f"hub_add_{c_num}"))

    bot.send_message(
        chat_id,
        f"Showing {start_num}–{end_num} of {total} comment(s) (Page {safe_page + 1}/{total_pages}).",
        reply_markup=bottom_markup,
        parse_mode="HTML"
    )

# ---------- START COMMAND & DEEP LINKING ----------
@bot.message_handler(commands=['start'])
def handle_start(message):
    uid = message.from_user.id if message.from_user else message.chat.id
    user = users_data.setdefault(uid, {
        "state": "IDLE", "text": "", "categories": [],
        "target_confession": None, "reply_to_idx": None
    })

    raw_text = message.text or ""
    parts = raw_text.strip().split()

    if len(parts) > 1 and "comm_" in parts[1]:
        c_num_str = parts[1].split("comm_")[1].strip()
        if c_num_str.isdigit():
            c_num = int(c_num_str)
            user["target_confession"] = str(c_num)
            user["state"] = "IDLE"
            user["reply_to_idx"] = None
            show_confession_hub(message.chat.id, c_num)
            return

    if len(parts) > 1 and "user_" in parts[1]:
        target_uid = parts[1].split("user_")[1].strip()
        target_profile = get_user_profile(target_uid)
        name = (target_profile.get("nickname") or "").strip() or "Anonymous"
        bio = target_profile.get("bio") or "No bio set"
        aura = int(target_profile.get("aura") or 0)
        public_profile_text = (
            f"👤 <b>{html.escape(name)}</b>\n\n"
            f"⚡ <b>Aura:</b> {aura}\n\n"
            f"<i>{html.escape(bio)}</i>"
        )
        bot.send_message(message.chat.id, public_profile_text, parse_mode="HTML", disable_web_page_preview=True)
        return

    user["state"] = "IDLE"
    bot.send_message(message.chat.id, "Welcome! Use Confess to submit confessions", reply_markup=main_menu_keyboard(), parse_mode="HTML")

# ---------- CANCEL REPLY COMMAND FOR ADMINS ----------
@bot.message_handler(commands=['cancel_reply'], func=lambda m: m.chat.id == ADMIN_GROUP_ID)
def handle_admin_cancel_reply(message):
    admin_id = message.from_user.id
    ticket_id = admin_reply_sessions.pop(admin_id, None)
    if ticket_id:
        ticket = get_ticket(ticket_id)
        if ticket and str(ticket.get("active_admin_id")) == str(admin_id):
            clear_ticket_active_admin(ticket_id)
        bot.reply_to(message, f"🔒 Closed active reply session for <b>{html.escape(ticket_id)}</b>.", parse_mode="HTML")
    else:
        bot.reply_to(message, "You do not have an active ticket reply session.")

# ---------- ADMIN GROUP REPLIES (TEXT OR PHOTO) ----------
@bot.message_handler(content_types=['text', 'photo'], func=lambda m: m.chat.id == ADMIN_GROUP_ID)
def handle_admin_group_messages(message):
    if not message.from_user or message.from_user.is_bot:
        return
    admin_id = message.from_user.id
    if not is_admin_user(admin_id):
        return

    ticket_id = None

    if message.reply_to_message and message.reply_to_message.text:
        for line in message.reply_to_message.text.splitlines():
            if "Ticket:" in line:
                candidate = line.split("Ticket:", 1)[1].strip().split()[0]
                if get_ticket(candidate):
                    ticket_id = candidate
                    break

    if not ticket_id:
        ticket_id = admin_reply_sessions.get(admin_id)

    if not ticket_id:
        return

    ticket = get_ticket(ticket_id)
    if not ticket:
        admin_reply_sessions.pop(admin_id, None)
        return

    active_admin = ticket.get("active_admin_id")
    if active_admin and str(active_admin) != str(admin_id):
        bot.reply_to(
            message,
            f"⚠️ Ticket <b>{html.escape(ticket_id)}</b> is currently being handled by another admin.",
            parse_mode="HTML"
        )
        return

    set_ticket_active_admin(ticket_id, admin_id)
    target_user_id = int(ticket["user_id"])

    try:
        if message.content_type == "photo" and message.photo:
            file_id = message.photo[-1].file_id
            caption = message.caption.strip() if message.caption else ""
            user_caption = f"📩 <b>Admin Reply ({html.escape(ticket_id)})</b>"
            if caption:
                user_caption += f"\n\n{html.escape(caption)}"
            bot.send_photo(target_user_id, file_id, caption=user_caption, parse_mode="HTML")
            bot.reply_to(message, f"✅ Photo reply sent for <b>{html.escape(ticket_id)}</b>.", parse_mode="HTML")
        elif message.content_type == "text" and message.text:
            if message.text.startswith("/"):
                return
            reply_body = f"📩 <b>Admin Reply ({html.escape(ticket_id)})</b>\n\n{html.escape(message.text.strip())}"
            bot.send_message(target_user_id, reply_body, parse_mode="HTML")
            bot.reply_to(message, f"✅ Message sent for <b>{html.escape(ticket_id)}</b>.", parse_mode="HTML")
    except Exception as e:
        bot.reply_to(message, f"⚠️ Failed to deliver reply to user: {e}")

# ---------- MAIN MENU BUTTONS ----------
@bot.message_handler(func=lambda m: m.chat.type == 'private' and m.text and ("Confess" in m.text))
def handle_confess_button(message):
    uid = message.from_user.id if message.from_user else message.chat.id
    now = time.time()
    if now - rate_limit_cache.get(uid, 0) < 20:
        remaining = int(20 - (now - rate_limit_cache.get(uid, 0)))
        bot.send_message(message.chat.id, f"⏳ Please wait {remaining} seconds before submitting another confession.", parse_mode="HTML")
        return

    user = users_data.setdefault(uid, {})
    user["state"] = "WAITING_TEXT"
    user["text"] = ""
    user["categories"] = []
    user["reply_to_idx"] = None
    bot.send_message(message.chat.id, "Please send the text of your confession. You will be able to review, edit, or enhance it next", reply_markup=cancel_reply_keyboard(), parse_mode="HTML")

@bot.message_handler(func=lambda m: m.chat.type == 'private' and m.text and ("Cancel" in m.text))
def handle_cancel_button(message):
    uid = message.from_user.id if message.from_user else message.chat.id
    if uid in users_data:
        users_data[uid]["state"] = "IDLE"
        users_data[uid]["categories"] = []
        users_data[uid]["text"] = ""
        users_data[uid]["target_confession"] = None
        users_data[uid]["reply_to_idx"] = None
        users_data[uid]["support_ticket"] = None
    bot.send_message(message.chat.id, "Action cancelled. You are back at the main menu.", reply_markup=main_menu_keyboard(), parse_mode="HTML")

def show_my_profile(uid, chat_id=None, message_id=None):
    if not chat_id:
        chat_id = uid
    prof = get_user_profile(uid)
    name = (prof.get("nickname") or "").strip() or "None Anonymous"
    bio = prof.get("bio") or "No bio set"
    aura = int(prof.get("aura") or 0)

    profile_text = (
        f"<b>{html.escape(name)}</b>\n\n"
        f"⚡ <b>Aura:</b> {aura}\n"
        "👥 <b>Followers:</b> 0 | <b>Following:</b> 0\n\n"
        f"<i>{html.escape(bio)}</i>"
    )

    if message_id:
        try:
            bot.edit_message_text(
                profile_text, chat_id=chat_id, message_id=message_id,
                reply_markup=profile_inline_markup(), parse_mode="HTML", disable_web_page_preview=True
            )
            return
        except Exception:
            pass

    bot.send_message(chat_id, profile_text, reply_markup=profile_inline_markup(), parse_mode="HTML", disable_web_page_preview=True)

@bot.message_handler(func=lambda m: m.chat.type == 'private' and m.text and ("Profile" in m.text))
def handle_profile_button(message):
    uid = message.from_user.id if message.from_user else message.chat.id
    show_my_profile(uid, chat_id=message.chat.id)

@bot.message_handler(func=lambda m: m.chat.type == 'private' and m.text and ("Help" in m.text))
def handle_help_button(message):
    help_text = (
        "ℹ <b>BDU Confessions Help</b>\n\n"
        "• Tap <b>✍ Confess</b> to submit a secret or campus story.\n"
        "• Submissions and comments are 100% anonymous.\n"
        "• Respect community guidelines: No names, no doxxing, no hate speech.\n\n"
        "Need direct help from an admin? Tap <b>Contact Admin</b> below."
    )
    bot.send_message(message.chat.id, help_text, reply_markup=help_inline_markup(), parse_mode="HTML")

# ---------- PRIVATE MESSAGE HANDLER (CONTACT ADMIN, PROFILE, CONFESSION, COMMENT) ----------
@bot.message_handler(content_types=['text', 'photo', 'sticker', 'animation', 'document'], func=lambda m: m.chat.type == 'private')
def handle_incoming_messages(message):
    uid = message.from_user.id if message.from_user else message.chat.id
    user = users_data.setdefault(uid, {
        "state": "IDLE", "text": "", "categories": [],
        "target_confession": None, "reply_to_idx": None, "support_ticket": None
    })

    if user.get("state") == "WAITING_ADMIN_MESSAGE":
        ticket_id = user.get("support_ticket") or create_or_get_ticket(uid)
        user["support_ticket"] = ticket_id

        if message.content_type == "photo" and message.photo:
            file_id = message.photo[-1].file_id
            caption = message.caption.strip() if message.caption else ""
            header = f"📩 <b>User Support Message</b>\nTicket: <code>{html.escape(ticket_id)}</code>"
            if caption:
                header += f"\n\n{html.escape(caption)}"
            bot.send_photo(ADMIN_GROUP_ID, file_id, caption=header, reply_markup=ticket_admin_markup(ticket_id), parse_mode="HTML")
            bot.send_message(
                message.chat.id,
                f"✅ Sent to admins (Ticket: <code>{html.escape(ticket_id)}</code>). You can send another message or tap <b>❌ Cancel</b>.",
                reply_markup=cancel_reply_keyboard(),
                parse_mode="HTML"
            )
            return

        elif message.content_type == "text" and message.text:
            text_val = message.text.strip()
            if not text_val:
                bot.send_message(message.chat.id, "Please enter a non-empty message or send an image.", parse_mode="HTML")
                return
            card = (
                f"📩 <b>User Support Message</b>\n"
                f"Ticket: <code>{html.escape(ticket_id)}</code>\n\n"
                f"{html.escape(text_val)}"
            )
            bot.send_message(ADMIN_GROUP_ID, card, reply_markup=ticket_admin_markup(ticket_id), parse_mode="HTML")
            bot.send_message(
                message.chat.id,
                f"✅ Sent to admins (Ticket: <code>{html.escape(ticket_id)}</code>). You can send another message or tap <b>❌ Cancel</b>.",
                reply_markup=cancel_reply_keyboard(),
                parse_mode="HTML"
            )
            return

        else:
            bot.send_message(message.chat.id, "⚠️ Please send a text message or a photo/image.", parse_mode="HTML")
            return

    if user.get("state") == "WAITING_NICKNAME":
        if message.content_type != "text":
            bot.send_message(message.chat.id, "Please send a text message for your nickname.", parse_mode="HTML")
            return
        new_nick = message.text.strip()
        if not new_nick:
            bot.send_message(message.chat.id, "Nickname cannot be empty. Please enter a nickname:", parse_mode="HTML")
            return
        if len(new_nick) > 25:
            bot.send_message(message.chat.id, "Nickname too long (max 25 characters). Please try another:")
            return
        try:
            update_user_profile(uid, nickname=new_nick)
        except Exception as e:
            print(f"[Error] Nickname update failed for {uid}: {e}", flush=True)
            bot.send_message(message.chat.id, "⚠️ Could not save your nickname right now. Please try again.", parse_mode="HTML")
            return
        user["state"] = "IDLE"
        markup = types.InlineKeyboardMarkup()
        markup.add(types.InlineKeyboardButton("🔙 Back to Profile", callback_data="back_to_profile"))
        bot.send_message(message.chat.id, f"✅ Nickname updated to: <b>{html.escape(new_nick)}</b>", reply_markup=markup, parse_mode="HTML")
        return

    elif user.get("state") == "WAITING_BIO":
        if message.content_type != "text":
            bot.send_message(message.chat.id, "Please send a text message for your bio.", parse_mode="HTML")
            return
        new_bio = message.text.strip()
        if not new_bio:
            bot.send_message(message.chat.id, "Bio cannot be empty. Please enter a bio:", parse_mode="HTML")
            return
        if len(new_bio) > 120:
            bot.send_message(message.chat.id, "Bio too long (max 120 characters). Please enter a shorter bio:")
            return
        try:
            update_user_profile(uid, bio=new_bio)
        except Exception as e:
            print(f"[Error] Bio update failed for {uid}: {e}", flush=True)
            bot.send_message(message.chat.id, "⚠️ Could not save your bio right now. Please try again.", parse_mode="HTML")
            return
        user["state"] = "IDLE"
        markup = types.InlineKeyboardMarkup()
        markup.add(types.InlineKeyboardButton("🔙 Back to Profile", callback_data="back_to_profile"))
        bot.send_message(message.chat.id, "✅ Bio updated!", reply_markup=markup, parse_mode="HTML")
        return

    elif user.get("state") == "WAITING_TEXT":
        if message.content_type != "text":
            bot.send_message(message.chat.id, "⚠ Confessions must be sent as text.", parse_mode="HTML")
            return
        raw_text = message.text.strip()
        if len(raw_text) < 10:
            bot.send_message(message.chat.id, "⚠ Your confession is too short. Please provide at least 10 characters.", parse_mode="HTML")
            return
        if len(raw_text) > 1500:
            bot.send_message(message.chat.id, "⚠️ Your confession exceeds the 1,500 character limit.", parse_mode="HTML")
            return

        user["text"] = raw_text
        user["state"] = "PREVIEW"
        preview_body = html.escape(raw_text)
        preview_text = (
            "Here is a preview of your confession:\n\n"
            f"<i>{preview_body}</i>\n\n"
            "Please review it and choose an option below."
        )
        bot.send_message(message.chat.id, preview_text, reply_markup=preview_inline_markup(), parse_mode="HTML")

    elif user.get("state") == "WAITING_COMMENT":
        target = user.get("target_confession")
        if not target:
            bot.send_message(message.chat.id, "Session expired. Please click '💬 View / Add Comments' from the channel again.", reply_markup=main_menu_keyboard(), parse_mode="HTML")
            user["state"] = "IDLE"
            return

        c_key = str(target)
        reply_to = user.get("reply_to_idx")
        new_comment = {
            "sender_id": str(uid),
            "reply_to": reply_to,
            "timestamp": time.strftime("%b %d, %H:%M")
        }

        if message.content_type == "text":
            new_comment["type"] = "text"
            new_comment["text"] = message.text.strip()
        elif message.content_type == "sticker" and message.sticker:
            new_comment["type"] = "sticker"
            new_comment["file_id"] = message.sticker.file_id
            new_comment["text"] = "[Sticker]"
        elif message.content_type == "animation" and message.animation:
            new_comment["type"] = "animation"
            new_comment["file_id"] = message.animation.file_id
            new_comment["text"] = "[GIF]"
        elif message.content_type == "document" and message.document:
            mime = (message.document.mime_type or "").lower()
            if "gif" in mime or "video" in mime:
                new_comment["type"] = "animation"
                new_comment["file_id"] = message.document.file_id
                new_comment["text"] = "[GIF]"
            else:
                bot.send_message(message.chat.id, "⚠ Only Text, Stickers, and GIFs are supported as comments.", parse_mode="HTML")
                return
        else:
            bot.send_message(message.chat.id, "⚠️ Unsupported comment format. Please send Text, Sticker, or GIF.", parse_mode="HTML")
            return

        try:
            add_comment_to_db(c_key, new_comment)
            get_user_profile(uid)
        except Exception as e:
            print(f"[Error] Comment save failed for {uid} on #{c_key}: {e}", flush=True)
            bot.send_message(message.chat.id, "⚠️ Could not save your comment right now. Please try again.", parse_mode="HTML")
            return

        update_channel_comment_count(c_key)

        user["state"] = "IDLE"
        user["reply_to_idx"] = None
        bot.send_message(message.chat.id, "✅ <b>Your anonymous comment has been posted!</b>", reply_markup=main_menu_keyboard(), parse_mode="HTML")
        display_browse_comments(message.chat.id, c_key)

# ---------- INLINE CALLBACK HANDLERS ----------
@bot.callback_query_handler(func=lambda call: True)
def handle_callbacks(call):
    actor_id = call.from_user.id if call.from_user else None
    uid = actor_id if actor_id is not None else call.message.chat.id
    chat_id = call.message.chat.id
    data = call.data or ""
    user = users_data.setdefault(uid, {
        "state": "IDLE", "text": "", "categories": [],
        "target_confession": None, "reply_to_idx": None, "support_ticket": None
    })

    if data == "help_contact_admin":
        ticket_id = create_or_get_ticket(uid)
        user["state"] = "WAITING_ADMIN_MESSAGE"
        user["support_ticket"] = ticket_id
        bot.send_message(
            chat_id,
            f"📩 <b>Contact Admin</b> (Ticket: <code>{html.escape(ticket_id)}</code>)\n\n"
            "Send your message, photo, or photo with a caption below. Admins will reply to you here.",
            reply_markup=cancel_reply_keyboard(),
            parse_mode="HTML"
        )
        bot.answer_callback_query(call.id)

    elif data.startswith("tkt_reply_"):
        if not is_admin_user(actor_id):
            bot.answer_callback_query(call.id, "Only admins can reply to tickets.", show_alert=True)
            return

        ticket_id = data.replace("tkt_reply_", "", 1).strip()
        ticket = get_ticket(ticket_id)
        if not ticket:
            bot.answer_callback_query(call.id, "Ticket not found.", show_alert=True)
            return

        active_admin = ticket.get("active_admin_id")
        if active_admin and str(active_admin) != str(actor_id):
            bot.answer_callback_query(
                call.id,
                f"Admin {active_admin} is already replying to {ticket_id}.",
                show_alert=True
            )
            return

        set_ticket_active_admin(ticket_id, actor_id)
        admin_reply_sessions[actor_id] = ticket_id
        admin_name = call.from_user.first_name if call.from_user and call.from_user.first_name else "Admin"
        bot.send_message(
            ADMIN_GROUP_ID,
            f"✍️ Admin <b>{html.escape(admin_name)}</b> is now replying to <code>{html.escape(ticket_id)}</code>.\n"
            "Send a text or photo message (or reply directly to the ticket card), or use /cancel_reply to finish.",
            parse_mode="HTML"
        )
        bot.answer_callback_query(call.id, f"Replying to {ticket_id}")

    elif data == "prof_edit":
        bot.edit_message_text(
            "<b>Edit Profile Settings:</b>\nChoose an action below:",
            chat_id=chat_id, message_id=call.message.message_id,
            reply_markup=edit_profile_inline_markup(), parse_mode="HTML"
        )
        bot.answer_callback_query(call.id)

    elif data == "edit_prof_nick":
        user["state"] = "WAITING_NICKNAME"
        bot.send_message(chat_id, "✏️ Enter your new nickname (max 25 characters):", reply_markup=cancel_reply_keyboard())
        bot.answer_callback_query(call.id)

    elif data == "edit_prof_bio":
        user["state"] = "WAITING_BIO"
        bot.send_message(chat_id, "📝 Enter your new bio (max 120 characters):", reply_markup=cancel_reply_keyboard())
        bot.answer_callback_query(call.id)

    elif data == "back_to_profile":
        show_my_profile(uid, chat_id=chat_id, message_id=call.message.message_id)
        bot.answer_callback_query(call.id)

    elif data.startswith("hub_add_"):
        c_num = data.replace("hub_add_", "", 1).strip()
        if not c_num:
            bot.answer_callback_query(call.id, "Invalid confession ID.", show_alert=True)
            return
        user["state"] = "WAITING_COMMENT"
        user["target_confession"] = str(c_num)
        user["reply_to_idx"] = None
        prompt_msg = (
            f"✍️ <b>Add Your Anonymous Comment for Confession #{html.escape(c_num)}</b>\n\n"
            "You can send your comment as:\n"
            "• 📝 <b>Text message</b>\n"
            "• 🎭 <b>Sticker</b>\n"
            "• 🎬 <b>GIF / Animation</b>\n\n"
            "<i>Everything you post is 100% anonymous!</i>"
        )
        bot.send_message(chat_id, prompt_msg, reply_markup=cancel_reply_keyboard(), parse_mode="HTML")
        bot.answer_callback_query(call.id)

    elif data.startswith("hub_browse_"):
        c_num = data.replace("hub_browse_", "", 1).strip()
        if not c_num:
            bot.answer_callback_query(call.id, "Invalid confession ID.", show_alert=True)
            return
        display_browse_comments(chat_id, c_num, page=0)
        bot.answer_callback_query(call.id)

    elif data.startswith("cpage_"):
        c_num, page_num = parse_cpage_data(data)
        if c_num is None or page_num is None:
            bot.answer_callback_query(call.id, "Invalid page request.", show_alert=True)
            return
        display_browse_comments(chat_id, c_num, page=page_num)
        bot.answer_callback_query(call.id)

    elif data == "btn_edit":
        user["state"] = "WAITING_TEXT"
        bot.edit_message_text("Please send the updated text of your confession:", chat_id=chat_id, message_id=call.message.message_id)

    elif data == "btn_cancel":
        user["state"] = "IDLE"
        user["categories"] = []
        user["text"] = ""
        user["target_confession"] = None
        user["reply_to_idx"] = None
        user["support_ticket"] = None
        try:
            bot.delete_message(chat_id=chat_id, message_id=call.message.message_id)
        except Exception:
            pass
        bot.send_message(chat_id, "Action cancelled. You are back at the main menu.", reply_markup=main_menu_keyboard(), parse_mode="HTML")

    elif data == "btn_submit":
        user["categories"] = []
        user["state"] = "CHOOSING_CATEGORIES"
        bot.edit_message_text(
            "Great! Now, please choose categories for your confession.",
            chat_id=chat_id, message_id=call.message.message_id,
            reply_markup=categories_inline_markup([])
        )

    elif data.startswith("toggle_"):
        cat = data.replace("toggle_", "", 1)
        if cat not in ALL_CATEGORIES:
            bot.answer_callback_query(call.id, "Unknown category.", show_alert=True)
            return
        current_cats = user.get("categories", [])
        if cat in current_cats:
            current_cats.remove(cat)
        else:
            if len(current_cats) >= 3:
                bot.answer_callback_query(call.id, "You can select a maximum of 3 categories.", show_alert=True)
                return
            current_cats.append(cat)
        user["categories"] = current_cats
        bot.edit_message_reply_markup(chat_id=chat_id, message_id=call.message.message_id, reply_markup=categories_inline_markup(current_cats))
        bot.answer_callback_query(call.id, f"'{cat}' updated.")

    elif data == "done_cats":
        selected = user.get("categories", []) or ["Other"]
        cat_hashtags = " ".join([f"#{c.lower()}" for c in selected])
        confession_body = user.get("text", "")
        submission_id = uuid.uuid4().hex[:10]

        save_pending_confession(submission_id, uid, confession_body, cat_hashtags)

        admin_markup = types.InlineKeyboardMarkup(row_width=2)
        admin_markup.add(
            types.InlineKeyboardButton("✅ Approve & Post", callback_data=f"adm_app_{submission_id}"),
            types.InlineKeyboardButton("❌ Reject", callback_data=f"adm_rej_{submission_id}")
        )

        safe_body = html.escape(confession_body)
        admin_card = f"<b>Pending Confession</b>\n\n{safe_body}\n\n{cat_hashtags}"
        bot.send_message(ADMIN_GROUP_ID, admin_card, reply_markup=admin_markup, parse_mode="HTML")

        try:
            bot.delete_message(chat_id=chat_id, message_id=call.message.message_id)
        except Exception:
            pass

        rate_limit_cache[uid] = time.time()
        user["state"] = "IDLE"
        user["categories"] = []
        user["text"] = ""
        bot.send_message(chat_id, "✅ Your confession has been submitted and is pending review.", reply_markup=main_menu_keyboard(), parse_mode="HTML")

    elif data.startswith("adm_rej_"):
        if not is_admin_user(actor_id):
            bot.answer_callback_query(call.id, "Only admins can reject confessions.", show_alert=True)
            return
        submission_id = data.replace("adm_rej_", "", 1).strip()
        if not submission_id:
            bot.answer_callback_query(call.id, "Invalid submission ID.", show_alert=True)
            return
        delete_pending_confession(submission_id)
        bot.edit_message_text("❌ <b>Submission Rejected.</b>", chat_id=call.message.chat.id, message_id=call.message.message_id, parse_mode="HTML")
        bot.answer_callback_query(call.id, "Rejected.")

    elif data.startswith("adm_app_"):
        if not is_admin_user(actor_id):
            bot.answer_callback_query(call.id, "Only admins can approve confessions.", show_alert=True)
            return
        submission_id = data.replace("adm_app_", "", 1).strip()
        if not submission_id:
            bot.answer_callback_query(call.id, "Invalid submission ID.", show_alert=True)
            return
        pending = get_pending_confession(submission_id)

        if pending:
            body = pending["body"]
            hashtags = pending["tags"]
            target_uid = pending["author_id"]
        else:
            target_uid = ""
            raw = call.message.text or ""
            parts = raw.split("\n\n")
            if len(parts) >= 3:
                body = "\n\n".join(parts[1:-1])
                hashtags = parts[-1]
            else:
                body = raw
                hashtags = "#other"

        try:
            current_num = claim_next_confession_num()
        except Exception as e:
            print(f"[Error] Failed to claim confession number: {e}", flush=True)
            bot.answer_callback_query(call.id, "Database error assigning confession number.", show_alert=True)
            return

        safe_body = html.escape(body)
        channel_post = f"<b>Confession #{current_num}</b>\n\n{safe_body}\n\n{hashtags}"

        channel_msg = bot.send_message(
            CHANNEL_ID, channel_post,
            reply_markup=channel_comment_button(current_num, 0),
            parse_mode="HTML"
        )

        try:
            save_post_info(current_num, channel_msg.message_id, body, hashtags, target_uid)
            delete_pending_confession(submission_id)
        except Exception as e:
            print(f"[Error] Post published as #{current_num} but post metadata/cleanup failed: {e}", flush=True)

        if target_uid and str(target_uid).isdigit():
            try:
                bot.send_message(
                    int(target_uid),
                    f"🎉 <b>Your confession has been approved and published!</b>\n\nIt is now live as <b>Confession #{current_num}</b> on {CHANNEL_ID}.",
                    parse_mode="HTML"
                )
            except Exception:
                pass

        bot.edit_message_text(
            f"✅ <b>Published as Confession #{current_num}</b>\n\n{safe_body}\n\n{hashtags}",
            chat_id=call.message.chat.id, message_id=call.message.message_id, parse_mode="HTML"
        )
        bot.answer_callback_query(call.id, f"Published as #{current_num}")

    elif data.startswith("like_") or data.startswith("dislike_"):
        action, c_num, comment_id = parse_vote_or_reply_data(data)
        if action not in ("like", "dislike") or c_num is None or comment_id is None:
            bot.answer_callback_query(call.id, "Invalid vote action.", show_alert=True)
            return

        target_c = get_comment_by_id(comment_id)

        if target_c and str(target_c.get("confession_num")) == str(c_num):
            uid_str = str(uid)
            liked_by = [str(x) for x in (target_c.get("liked_by") or [])]
            disliked_by = [str(x) for x in (target_c.get("disliked_by") or [])]
            comment_author_id = target_c.get("sender_id")

            if action == "like":
                if uid_str in liked_by:
                    liked_by.remove(uid_str)
                    bot.answer_callback_query(call.id, "Like removed.")
                else:
                    if uid_str in disliked_by:
                        disliked_by.remove(uid_str)
                    liked_by.append(uid_str)
                    bot.answer_callback_query(call.id, "Liked! 👍🏼")
            else:
                if uid_str in disliked_by:
                    disliked_by.remove(uid_str)
                    bot.answer_callback_query(call.id, "Dislike removed.")
                else:
                    if uid_str in liked_by:
                        liked_by.remove(uid_str)
                    disliked_by.append(uid_str)
                    bot.answer_callback_query(call.id, "Disliked! 👎🏼")

            update_comment_votes(comment_id, liked_by, disliked_by, comment_author_id)

            try:
                bot.edit_message_reply_markup(
                    chat_id=chat_id, message_id=call.message.message_id,
                    reply_markup=comment_action_markup(c_num, comment_id, len(liked_by), len(disliked_by))
                )
            except Exception:
                pass
        else:
            bot.answer_callback_query(call.id, "Comment no longer exists.", show_alert=True)

    elif data.startswith("rep_"):
        _, c_num, comment_id = parse_vote_or_reply_data(data)
        if c_num is None or comment_id is None:
            bot.answer_callback_query(call.id, "Invalid reply target.", show_alert=True)
            return

        user["state"] = "WAITING_COMMENT"
        user["target_confession"] = str(c_num)
        user["reply_to_idx"] = comment_id

        ref_c = get_comment_by_id(comment_id)
        preview_ref = ""
        if ref_c:
            snippet = ref_c.get("c_text", "Media")
            preview_ref = f"to: <i>\"{html.escape(str(snippet)[:35])}\"</i>"

        bot.send_message(
            chat_id,
            f"✍ <b>Replying {preview_ref}:</b>\n\nSend your text, sticker, or GIF reply:",
            reply_markup=cancel_reply_keyboard(), parse_mode="HTML"
        )
        bot.answer_callback_query(call.id)

# --- CLEAN STARTUP & RECOVERY ---
print("BDU Confession Bot Engine starting...", flush=True)
try:
    bot.remove_webhook()
except Exception as e:
    print(f"Webhook clearance notice: {e}", flush=True)

time.sleep(3)

while True:
    try:
        bot.infinity_polling(skip_pending=True, timeout=20, long_polling_timeout=25)
    except Exception as e:
        print(f"[Polling Error] Bot stopped and will restart in 5s: {e}", flush=True)
        time.sleep(5)
