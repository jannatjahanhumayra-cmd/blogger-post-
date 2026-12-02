AI BLOGGER STUDIO — STARTER PROJECT
===================================

ফিচার:
- Webpage থেকে Gemini API Key যোগ করা
- Google OAuth দিয়ে Blogger account সংযোগ
- সংযুক্ত Google account-এর Blogger blog তালিকা
- নির্বাচিত ব্লগে নতুন Draft অথবা Publish পোস্ট তৈরি
- একবারে ১–১০টি পোস্ট
- পুরোনো পোস্ট edit/delete/update করার কোনো route বা feature নেই

গুরুত্বপূর্ণ সীমাবদ্ধতা:
PythonAnywhere Free-এর outbound internet allowlist-এর কারণে Google OAuth,
Blogger API বা Gemini API-তে request block হতে পারে। Deploy করার আগে
Google OAuth, Blogger API এবং Gemini API host allowlist-এ আছে কি না পরীক্ষা করো।
কোনো host allowlist-এ না থাকলে Free plan-এ এই backend নির্ভরযোগ্যভাবে চলবে না।

LOCAL / PYTHONANYWHERE SETUP
---------------------------
1) PythonAnywhere-এ project folder upload/unzip করো।
2) Bash console:
   cd ~/ai_blogger_studio
   python -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt

3) Secret values তৈরি করো (নিজের Bash console-এ):
   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   python -c "import secrets; print(secrets.token_hex(32))"

4) Web app environment variables সেট করো:
   FLASK_SECRET_KEY = দ্বিতীয় command-এর output
   TOKEN_ENCRYPTION_KEY = Fernet command-এর output
   GOOGLE_CLIENT_ID = Google Cloud OAuth Web Client ID
   GOOGLE_CLIENT_SECRET = Google Cloud OAuth Client Secret
   GOOGLE_REDIRECT_URI = https://YOUR-USERNAME.pythonanywhere.com/oauth/callback

5) Google Cloud Console:
   - Blogger API v3 Enable করো
   - OAuth consent screen configure করো
   - OAuth Client ID তৈরি করো: Web application
   - Authorized redirect URI-তে উপরের callback URL যোগ করো
   - App testing mode হলে নিজের Google account test user হিসেবে যোগ করো

6) PythonAnywhere Web tab:
   - Source code: /home/YOUR-USERNAME/ai_blogger_studio
   - Virtualenv: /home/YOUR-USERNAME/ai_blogger_studio/venv
   - WSGI file-এ:
       import sys
       path = '/home/YOUR-USERNAME/ai_blogger_studio'
       if path not in sys.path: sys.path.insert(0, path)
       from app import app as application
   - Reload web app

SECURITY
--------
- Gmail password কখনো এই app-এ চাওয়া হয় না।
- Google OAuth client secret শুধু server environment variable-এ রাখবে।
- Gemini key database-এ এই starter-এ plain text রাখা হয়; production ব্যবহারের আগে
  key encryption এবং authentication/password protection যোগ করা জরুরি।
- এই starter personal/private use-এর জন্য; public users-এর জন্য deploy করার আগে
  proper user authentication, CSRF protection, rate limits, key encryption এবং
  privacy policy যোগ করতে হবে।
- Google OAuth Blogger scope ব্যাপক permission চাইতে পারে। Consent screen-এ
  permission ভালোভাবে পড়ে অনুমোদন দেবে।
- Publish করলে পোস্ট সরাসরি public হতে পারে; প্রথমে Draft ব্যবহার করো।

API CALL SCOPE
--------------
Google OAuth scope: https://www.googleapis.com/auth/blogger
Blogger API endpoint used for writes: POST /blogs/{blogId}/posts
No posts update/delete endpoints are implemented.
