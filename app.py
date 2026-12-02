import os
import json
import sqlite3
from functools import wraps
from urllib.parse import quote
from flask import Flask, render_template, request, redirect, url_for, session, flash
from cryptography.fernet import Fernet, InvalidToken
from google_auth_oauthlib.flow import Flow
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "studio.db")
SCOPES = ["https://www.googleapis.com/auth/blogger"]
BLOGGER_API = "https://www.googleapis.com/blogger/v3"
GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY")
if not app.secret_key:
    # Set a long random FLASK_SECRET_KEY in Render for production.
    app.secret_key = "development-only-change-this-secret"
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "true").lower() == "true",
)

def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con

def cipher():
    key = os.environ.get("TOKEN_ENCRYPTION_KEY", "").strip()
    if not key:
        raise RuntimeError(
            "Render Environment Variables-এ TOKEN_ENCRYPTION_KEY যোগ করা নেই। "
            "একটি Fernet key তৈরি করে এই নামে সেট করুন।"
        )
    try:
        return Fernet(key.encode("utf-8"))
    except (ValueError, TypeError):
        raise RuntimeError("TOKEN_ENCRYPTION_KEY সঠিক Fernet key নয়। নতুন valid key দিন।")

def init_db():
    with db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS settings (
            id INTEGER PRIMARY KEY CHECK(id=1),
            gemini_key TEXT,
            gemini_model TEXT
        )""")
        con.execute("""CREATE TABLE IF NOT EXISTS google_tokens (
            id INTEGER PRIMARY KEY CHECK(id=1),
            token_blob TEXT NOT NULL
        )""")
        con.execute(
            "INSERT OR IGNORE INTO settings(id, gemini_key, gemini_model) "
            "VALUES(1, NULL, 'gemini-2.5-flash')"
        )
        # Safe migration for databases created by an earlier version.
        columns = {r["name"] for r in con.execute("PRAGMA table_info(settings)")}
        if "gemini_model" not in columns:
            con.execute("ALTER TABLE settings ADD COLUMN gemini_model TEXT")
            con.execute(
                "UPDATE settings SET gemini_model='gemini-2.5-flash' "
                "WHERE gemini_model IS NULL OR gemini_model=''"
            )
        if "gemini_key" not in columns:
            con.execute("ALTER TABLE settings ADD COLUMN gemini_key TEXT")

def get_settings():
    with db() as con:
        return con.execute("SELECT * FROM settings WHERE id=1").fetchone()

def get_credentials():
    with db() as con:
        row = con.execute("SELECT token_blob FROM google_tokens WHERE id=1").fetchone()
    if not row:
        return None
    try:
        token_data = json.loads(cipher().decrypt(row["token_blob"].encode()).decode())
        creds = Credentials.from_authorized_user_info(token_data, SCOPES)
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            save_credentials(creds)
        return creds if creds.valid else None
    except (InvalidToken, ValueError, RuntimeError, TypeError, KeyError):
        return None

def save_credentials(creds):
    encrypted = cipher().encrypt(creds.to_json().encode()).decode()
    with db() as con:
        con.execute(
            "INSERT OR REPLACE INTO google_tokens(id, token_blob) VALUES(1, ?)",
            (encrypted,)
        )

def google_client_config():
    client_id = os.environ.get("GOOGLE_CLIENT_ID")
    client_secret = os.environ.get("GOOGLE_CLIENT_SECRET")
    redirect_uri = os.environ.get("GOOGLE_REDIRECT_URI")
    if not all([client_id, client_secret, redirect_uri]):
        raise RuntimeError(
            "GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET এবং GOOGLE_REDIRECT_URI "
            "Render Environment Variables-এ সেট করুন।"
        )
    return {"web": {
        "client_id": client_id,
        "client_secret": client_secret,
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "redirect_uris": [redirect_uri],
    }}

def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not get_credentials():
            flash("আগে Google Account সংযুক্ত করুন।", "warning")
            return redirect(url_for("index"))
        return fn(*args, **kwargs)
    return wrapper

def normalize_model(model):
    model = (model or "").strip()
    if model.startswith("models/"):
        model = model[len("models/"):]
    if not model or "/" in model or " " in model:
        raise ValueError("Gemini Model ঘরে সঠিক model ID লিখুন, যেমন gemini-2.5-flash।")
    return model

def extract_gemini_text(data):
    candidates = data.get("candidates") or []
    if not candidates:
        feedback = data.get("promptFeedback", {})
        reason = feedback.get("blockReason") or "কোনো candidate ফেরত আসেনি"
        raise RuntimeError("Gemini উত্তর তৈরি করেনি: " + str(reason))
    parts = candidates[0].get("content", {}).get("parts", [])
    text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
    if not text.strip():
        raise RuntimeError("Gemini থেকে খালি উত্তর এসেছে।")
    return text.strip()

def generate_article(api_key, model, title, instructions, language, length):
    model = normalize_model(model)
    prompt = f"""Write one original, useful Blogger article.
Title: {title}
Topic/instructions: {instructions}
Language: {language}
Approximate length: {length} words.
Return ONLY a valid JSON object with keys "title" and "content".
The content must be clean Blogger-compatible HTML. Use headings, paragraphs and lists.
Do not include markdown fences. Do not invent facts or claim sources you did not consult."""
    url = GEMINI_ENDPOINT.format(model=quote(model, safe="-._"))
    response = requests.post(
        url,
        headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
        json={
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json"},
        },
        timeout=120,
    )
    if not response.ok:
        try:
            detail = response.json().get("error", {}).get("message", response.text)
        except ValueError:
            detail = response.text
        if response.status_code == 404:
            raise RuntimeError(
                f"Gemini model পাওয়া যায়নি (404): {detail} "
                "Google AI Studio-তে তোমার API key-এর জন্য উপলভ্য exact model ID ব্যবহার করো।"
            )
        if response.status_code in (400, 401, 403, 429):
            raise RuntimeError(f"Gemini API error {response.status_code}: {detail}")
        raise RuntimeError(f"Gemini server error {response.status_code}: {detail}")
    try:
        raw = extract_gemini_text(response.json())
        raw = raw.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        article = json.loads(raw)
    except (ValueError, KeyError, TypeError) as exc:
        raise RuntimeError("Gemini-এর উত্তর valid JSON নয়। আবার চেষ্টা করো।") from exc
    if not isinstance(article, dict) or not article.get("title") or not article.get("content"):
        raise RuntimeError("Gemini অসম্পূর্ণ article data দিয়েছে।")
    return article

@app.route("/", methods=["GET"])
def index():
    settings = get_settings()
    connected = get_credentials() is not None
    blogs = []
    if connected:
        try:
            blogs = list_blogs(get_credentials())
        except Exception as exc:
            flash("Blogger তালিকা আনা যায়নি: " + str(exc), "danger")
    return render_template(
        "index.html",
        connected=connected,
        blogs=blogs,
        has_gemini=bool(settings["gemini_key"]),
        model=settings["gemini_model"] or "gemini-2.5-flash",
    )

@app.route("/settings/gemini", methods=["POST"])
def save_gemini():
    key = request.form.get("gemini_key", "").strip()
    try:
        model = normalize_model(request.form.get("gemini_model", "gemini-2.5-flash"))
    except ValueError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("index"))
    with db() as con:
        if key:
            con.execute(
                "UPDATE settings SET gemini_key=?, gemini_model=? WHERE id=1",
                (key, model),
            )
            flash("Gemini API Key ও Model সংরক্ষণ হয়েছে।", "success")
        else:
            con.execute("UPDATE settings SET gemini_model=? WHERE id=1", (model,))
            flash("Gemini Model আপডেট হয়েছে। API Key আগের মতো রাখা হয়েছে।", "success")
    return redirect(url_for("index"))

@app.route("/google/connect")
def google_connect():
    try:
        flow = Flow.from_client_config(google_client_config(), scopes=SCOPES)
        flow.redirect_uri = os.environ["GOOGLE_REDIRECT_URI"]
        auth_url, state = flow.authorization_url(
            access_type="offline",
            include_granted_scopes="true",
            prompt="consent",
        )
        session["oauth_state"] = state
        return redirect(auth_url)
    except Exception as exc:
        flash("Google OAuth সেটআপে সমস্যা: " + str(exc), "danger")
        return redirect(url_for("index"))

@app.route("/oauth/callback")
def oauth_callback():
    try:
        state = session.pop("oauth_state", None)
        if not state or request.args.get("state") != state:
            raise RuntimeError("OAuth state validation failed. আবার Google Connect করো।")
        flow = Flow.from_client_config(
            google_client_config(), scopes=SCOPES, state=state
        )
        flow.redirect_uri = os.environ["GOOGLE_REDIRECT_URI"]
        flow.fetch_token(authorization_response=request.url)
        save_credentials(flow.credentials)
        flash("Google Account সফলভাবে সংযুক্ত হয়েছে।", "success")
    except Exception as exc:
        flash("Google সংযোগ ব্যর্থ: " + str(exc), "danger")
    return redirect(url_for("index"))

def list_blogs(creds):
    response = requests.get(
        BLOGGER_API + "/users/self/blogs",
        headers={"Authorization": "Bearer " + creds.token},
        timeout=30,
    )
    response.raise_for_status()
    return response.json().get("items", [])

@app.route("/publish", methods=["POST"])
@login_required
def publish():
    settings = get_settings()
    api_key = (settings["gemini_key"] or "").strip()
    if not api_key:
        flash("প্রথমে Gemini API Key যোগ করুন।", "warning")
        return redirect(url_for("index"))
    blog_id = request.form.get("blog_id", "").strip()
    base_title = request.form.get("title", "").strip()
    instructions = request.form.get("instructions", "").strip()
    language = request.form.get("language", "English")
    try:
        count = int(request.form.get("count", "1"))
        length = int(request.form.get("length", "800"))
        model = normalize_model(settings["gemini_model"])
    except (ValueError, TypeError) as exc:
        flash("পোস্ট সংখ্যা, দৈর্ঘ্য অথবা Gemini Model সঠিক নয়: " + str(exc), "danger")
        return redirect(url_for("index"))
    is_draft = request.form.get("publish_mode", "draft") != "publish"
    if not blog_id or not base_title or not instructions or not (1 <= count <= 10) or not (200 <= length <= 3000):
        flash("ব্লগ, টাইটেল, নির্দেশনা, পোস্ট সংখ্যা (১–১০) ও দৈর্ঘ্য সঠিকভাবে দিন।", "danger")
        return redirect(url_for("index"))
    creds = get_credentials()
    try:
        blogs = list_blogs(creds)
        if not any(str(blog.get("id")) == blog_id for blog in blogs):
            raise RuntimeError("নির্বাচিত ব্লগটি এই Google Account-এ পাওয়া যায়নি।")
        created = []
        for i in range(count):
            title = base_title if count == 1 else f"{base_title} - Part {i + 1}"
            article = generate_article(
                api_key, model, title, instructions, language, length
            )
            response = requests.post(
                f"{BLOGGER_API}/blogs/{blog_id}/posts",
                params={"isDraft": "true" if is_draft else "false"},
                headers={
                    "Authorization": "Bearer " + creds.token,
                    "Content-Type": "application/json",
                },
                json={
                    "kind": "blogger#post",
                    "title": article["title"],
                    "content": article["content"],
                },
                timeout=45,
            )
            response.raise_for_status()
            created.append(article["title"])
        flash(
            f"{len(created)}টি নতুন পোস্ট {'Draft' if is_draft else 'Publish'} হয়েছে।",
            "success",
        )
    except requests.HTTPError as exc:
        detail = ""
        if exc.response is not None:
            detail = f" HTTP {exc.response.status_code}: {exc.response.text[:500]}"
        flash("কাজ সম্পূর্ণ হয়নি: " + str(exc) + detail, "danger")
    except Exception as exc:
        flash("কাজ সম্পূর্ণ হয়নি: " + str(exc), "danger")
    return redirect(url_for("index"))

@app.route("/google/disconnect", methods=["POST"])
def disconnect():
    with db() as con:
        con.execute("DELETE FROM google_tokens")
    session.clear()
    flash(
        "এই টুল থেকে Google সংযোগ বিচ্ছিন্ন হয়েছে। Google Account Settings থেকে "
        "প্রয়োজনে permission আলাদাভাবে প্রত্যাহার করো।",
        "info",
    )
    return redirect(url_for("index"))

@app.errorhandler(500)
def server_error(error):
    app.logger.exception("Unhandled server error: %s", error)
    return "Server error. Render Logs দেখুন।", 500

init_db()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")), debug=False)
