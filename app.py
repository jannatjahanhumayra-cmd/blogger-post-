import os, json, sqlite3, secrets
from functools import wraps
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
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "CHANGE-THIS-TO-A-LONG-RANDOM-SECRET")
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")

def cipher():
    key = os.environ.get("TOKEN_ENCRYPTION_KEY")
    if not key:
        raise RuntimeError("TOKEN_ENCRYPTION_KEY is not configured.")
    return Fernet(key.encode())

def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con

def init_db():
    with db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS settings
            (id INTEGER PRIMARY KEY CHECK(id=1), gemini_key TEXT, gemini_model TEXT)""")
        con.execute("""CREATE TABLE IF NOT EXISTS google_tokens
            (id INTEGER PRIMARY KEY CHECK(id=1), token_blob TEXT NOT NULL)""")
        con.execute("INSERT OR IGNORE INTO settings(id, gemini_model) VALUES(1, 'gemini-2.5-flash')")

def get_settings():
    with db() as con:
        return con.execute("SELECT * FROM settings WHERE id=1").fetchone()

def get_credentials():
    with db() as con:
        row = con.execute("SELECT token_blob FROM google_tokens WHERE id=1").fetchone()
    if not row:
        return None
    try:
        data = json.loads(cipher().decrypt(row["token_blob"].encode()).decode())
        creds = Credentials.from_authorized_user_info(data, SCOPES)
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            save_credentials(creds)
        return creds if creds.valid else None
    except (InvalidToken, ValueError, RuntimeError):
        return None

def save_credentials(creds):
    encrypted = cipher().encrypt(creds.to_json().encode()).decode()
    with db() as con:
        con.execute("INSERT OR REPLACE INTO google_tokens(id, token_blob) VALUES(1, ?)", (encrypted,))

def google_client_config():
    client_id = os.environ.get("GOOGLE_CLIENT_ID")
    client_secret = os.environ.get("GOOGLE_CLIENT_SECRET")
    redirect_uri = os.environ.get("GOOGLE_REDIRECT_URI")
    if not all([client_id, client_secret, redirect_uri]):
        raise RuntimeError("Google OAuth environment variables are missing.")
    return {"web": {
        "client_id": client_id, "client_secret": client_secret,
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "redirect_uris": [redirect_uri]
    }}

def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not get_credentials():
            flash("আগে Google Account সংযুক্ত করুন।", "warning")
            return redirect(url_for("index"))
        return fn(*args, **kwargs)
    return wrapper

@app.route("/", methods=["GET"])
def index():
    settings = get_settings()
    connected = get_credentials() is not None
    blogs = []
    if connected:
        try:
            blogs = list_blogs(get_credentials())
        except Exception as e:
            flash("Blogger তালিকা আনা যায়নি: " + str(e), "danger")
    return render_template("index.html", connected=connected, blogs=blogs,
                           has_gemini=bool(settings["gemini_key"]),
                           model=settings["gemini_model"])

@app.route("/settings/gemini", methods=["POST"])
def save_gemini():
    key = request.form.get("gemini_key", "").strip()
    model = request.form.get("gemini_model", "gemini-2.5-flash").strip()
    if key:
        with db() as con:
            con.execute("UPDATE settings SET gemini_key=?, gemini_model=? WHERE id=1", (key, model))
        flash("Gemini API Key সংরক্ষণ হয়েছে।", "success")
    else:
        flash("API Key খালি রাখা হয়েছে; কোনো পরিবর্তন হয়নি।", "warning")
    return redirect(url_for("index"))

@app.route("/google/connect")
def google_connect():
    try:
        flow = Flow.from_client_config(google_client_config(), scopes=SCOPES)
        flow.redirect_uri = os.environ["GOOGLE_REDIRECT_URI"]
        auth_url, state = flow.authorization_url(
            access_type="offline", include_granted_scopes="true", prompt="consent"
        )
        session["oauth_state"] = state
        return redirect(auth_url)
    except Exception as e:
        flash("Google OAuth সেটআপে সমস্যা: " + str(e), "danger")
        return redirect(url_for("index"))

@app.route("/oauth/callback")
def oauth_callback():
    try:
        state = session.pop("oauth_state", None)
        if not state or request.args.get("state") != state:
            raise RuntimeError("OAuth state validation failed.")
        flow = Flow.from_client_config(google_client_config(), scopes=SCOPES, state=state)
        flow.redirect_uri = os.environ["GOOGLE_REDIRECT_URI"]
        flow.fetch_token(authorization_response=request.url)
        save_credentials(flow.credentials)
        flash("Google Account সফলভাবে সংযুক্ত হয়েছে।", "success")
    except Exception as e:
        flash("Google সংযোগ ব্যর্থ: " + str(e), "danger")
    return redirect(url_for("index"))

def list_blogs(creds):
    response = requests.get(
        BLOGGER_API + "/users/self/blogs",
        headers={"Authorization": "Bearer " + creds.token}, timeout=30
    )
    response.raise_for_status()
    return response.json().get("items", [])

def generate_article(api_key, model, title, instructions, language, length):
    prompt = f"""Write one original, useful Blogger article.
Title: {title}
Topic/instructions: {instructions}
Language: {language}
Approximate length: {length} words.
Return ONLY a JSON object with keys "title" and "content".
The content must be clean Blogger-compatible HTML. Use headings, paragraphs and lists.
Do not include markdown fences. Do not invent facts or claim sources you did not consult."""
    response = requests.post(
        GEMINI_ENDPOINT.format(model=model) + "?key=" + api_key,
        json={"contents": [{"parts": [{"text": prompt}]}]},
        timeout=120
    )
    response.raise_for_status()
    raw = response.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
    raw = raw.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    article = json.loads(raw)
    if not article.get("title") or not article.get("content"):
        raise ValueError("Gemini returned incomplete article data.")
    return article

@app.route("/publish", methods=["POST"])
@login_required
def publish():
    settings = get_settings()
    if not settings["gemini_key"]:
        flash("প্রথমে Gemini API Key যোগ করুন।", "warning")
        return redirect(url_for("index"))
    blog_id = request.form.get("blog_id", "").strip()
    base_title = request.form.get("title", "").strip()
    instructions = request.form.get("instructions", "").strip()
    language = request.form.get("language", "English")
    try:
        count = int(request.form.get("count", "1"))
        length = int(request.form.get("length", "800"))
    except ValueError:
        count, length = 0, 0
    is_draft = request.form.get("publish_mode") != "publish"

    if not blog_id or not base_title or not instructions or not (1 <= count <= 10) or not (200 <= length <= 3000):
        flash("ব্লগ, টাইটেল, নির্দেশনা, পোস্ট সংখ্যা (১–১০) ও দৈর্ঘ্য সঠিকভাবে দিন।", "danger")
        return redirect(url_for("index"))

    creds = get_credentials()
    try:
        blogs = list_blogs(creds)
        if not any(str(b.get("id")) == blog_id for b in blogs):
            raise RuntimeError("নির্বাচিত ব্লগটি এই Google Account-এ পাওয়া যায়নি।")
        results = []
        for i in range(count):
            title = base_title if count == 1 else f"{base_title} - Part {i+1}"
            article = generate_article(settings["gemini_key"], settings["gemini_model"],
                                       title, instructions, language, length)
            # This application intentionally exposes ONLY the Blogger posts.insert operation.
            response = requests.post(
                f"{BLOGGER_API}/blogs/{blog_id}/posts",
                params={"isDraft": "true" if is_draft else "false"},
                headers={"Authorization": "Bearer " + creds.token,
                         "Content-Type": "application/json"},
                json={"kind": "blogger#post", "title": article["title"], "content": article["content"]},
                timeout=45
            )
            response.raise_for_status()
            results.append(article["title"])
        flash(f"{len(results)}টি নতুন পোস্ট {'Draft' if is_draft else 'Publish'} হয়েছে।", "success")
    except Exception as e:
        flash("কাজ সম্পূর্ণ হয়নি: " + str(e), "danger")
    return redirect(url_for("index"))

@app.route("/google/disconnect", methods=["POST"])
def disconnect():
    with db() as con:
        con.execute("DELETE FROM google_tokens")
    session.clear()
    flash("এই টুল থেকে Google সংযোগ বিচ্ছিন্ন হয়েছে। Google Account-এর অনুমতি আলাদাভাবে Google Account Settings থেকে প্রত্যাহার করা যায়।", "info")
    return redirect(url_for("index"))

@app.errorhandler(500)
def server_error(e):
    return "Server error. Check application logs.", 500

init_db()

if __name__ == "__main__":
    app.run(debug=True)
