#!/usr/bin/env python3
"""Make the read-only Gmail token (the GMAIL_TOKEN_JSON secret) for ONE Google account, and prove it is
the right account before printing anything.

Run it on your own computer (it opens a browser), not in Cloud Shell.

    pip3 install --user google-auth-oauthlib requests
    python3 scripts/get_gmail_token.py --email you@gmail.com
    python3 scripts/get_gmail_token.py --email you@gmail.com --client-json client_secret.json

1. Asks for the OAuth client ID and secret (a "Desktop app" client), or reads its downloaded JSON.
2. Builds Google's sign-in link with your address pre-filled and lets you choose which Chrome profile
   opens it, or just prints it.
3. Waits for Google to redirect back to http://localhost, then exchanges the code for a token.
4. Checks the signed-in account is --email and that Gmail answers. If not, NO token is printed.
5. Prints the token as one line of JSON.

The token can only READ mail (gmail.readonly): it cannot send, delete or change anything.
Treat it like a password: never paste it into a chat or commit it to GitHub.
"""
import argparse
import base64
import getpass
import http.server
import json
import os
import platform
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import urllib.parse
import webbrowser

try:
    import requests
    from google_auth_oauthlib.flow import Flow
except ImportError:
    sys.exit("Missing libraries. Run:  pip3 install --user google-auth-oauthlib requests")

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",  # read mail; nothing else
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",  # only to check which account signed in
]
WAIT_SECONDS = 300
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")  # Google may list granted scopes in another order


def client_config(path):
    if path:
        with open(os.path.expanduser(path)) as f:
            data = json.load(f)
        if "installed" not in data and "web" not in data:
            sys.exit("That file is not an OAuth client JSON.")
        return data
    print("Paste the OAuth client details (Google Auth Platform > Clients > your Desktop client).")
    client_id = input("Client ID: ").strip()
    client_secret = getpass.getpass("Client secret (hidden while you paste): ").strip()
    if not client_id or not client_secret:
        sys.exit("Client ID and secret are both needed.")
    return {"installed": {"client_id": client_id, "client_secret": client_secret,
                          "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                          "token_uri": "https://oauth2.googleapis.com/token",
                          "redirect_uris": ["http://localhost"]}}


def chrome_profiles():
    home = os.path.expanduser("~")
    path = {"Darwin": os.path.join(home, "Library/Application Support/Google/Chrome/Local State"),
            "Windows": os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google/Chrome/User Data/Local State")
            }.get(platform.system(), os.path.join(home, ".config/google-chrome/Local State"))
    try:
        with open(path, encoding="utf-8") as f:
            cache = json.load(f).get("profile", {}).get("info_cache", {})
    except (OSError, ValueError):
        return []
    return sorted(((d, i.get("name") or d, i.get("user_name") or "") for d, i in cache.items()),
                  key=lambda p: p[1].lower())


def open_in_profile(directory, url):
    flag = f"--profile-directory={directory}"
    if platform.system() == "Darwin":
        cmd = ["open", "-na", "Google Chrome", "--args", flag, url]
    else:
        exe = shutil.which("google-chrome") or shutil.which("chrome") or shutil.which("chromium")
        if not exe:
            return False
        cmd = [exe, flag, url]
    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except OSError:
        return False


def choose_and_open(url, email):
    profiles = chrome_profiles()
    print("\nWhere should the Google sign-in page open?")
    best = ""
    for n, (_, name, user) in enumerate(profiles, 1):
        mark = "   <- signed in as " + email if user.lower() == email.lower() else (f"   ({user})" if user else "")
        best = best or (str(n) if user.lower() == email.lower() else "")
        print(f"  {n}) Chrome profile \"{name}\"{mark}")
    print("  d) Default browser\n  c) Don't open anything, show me the link to copy")
    while True:
        choice = input(f"Choose [{best or 'c'}]: ").strip().lower() or best or "c"
        if choice == "d":
            webbrowser.open(url, new=1)
            return
        if choice == "c":
            print(f"\nOpen this link in a browser window where {email} is signed in:\n\n{url}\n")
            return
        if choice.isdigit() and 1 <= int(choice) <= len(profiles):
            if not open_in_profile(profiles[int(choice) - 1][0], url):
                print(f"Could not start Chrome. Open this link yourself:\n\n{url}\n")
            return
        print("Please type one of the choices above.")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for_redirect(port):
    result, done = {}, threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            params = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query))
            if "code" not in params and "error" not in params:
                self.send_response(404)
                self.end_headers()
                return
            result.update(params)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"<h2 style='font-family:sans-serif'>Done. Go back to the terminal.</h2>")
            done.set()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    finished = done.wait(WAIT_SECONDS)
    server.shutdown()
    if not finished:
        sys.exit("No answer from Google in time. Run the script again.")
    return result


def signed_in_email(id_token):
    try:
        payload = id_token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload)).get("email", "")
    except Exception:
        return ""


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--email", required=True, help="the Gmail address to watch (must be the one that signs in)")
    p.add_argument("--client-json", help="downloaded OAuth client JSON (otherwise you are asked for ID and secret)")
    args = p.parse_args()

    port = free_port()
    flow = Flow.from_client_config(client_config(args.client_json), scopes=SCOPES,
                                   redirect_uri=f"http://localhost:{port}/", autogenerate_code_verifier=True)
    state = secrets.token_urlsafe(24)
    url, _ = flow.authorization_url(access_type="offline", prompt="consent", login_hint=args.email,
                                    include_granted_scopes="false", state=state)
    print(f"\nSign in as {args.email}, then Continue / Allow. If Google says the app isn't verified, "
          "click Continue (it is your own app).")
    choose_and_open(url, args.email)
    print(f"Waiting for Google (up to {WAIT_SECONDS // 60} minutes)...")
    params = wait_for_redirect(port)
    if "error" in params or params.get("state") != state:
        sys.exit(f"\nSign-in did not complete ({params.get('error', 'state mismatch')}). Nothing was saved.")
    flow.fetch_token(code=params["code"])
    creds = flow.credentials

    email = signed_in_email(getattr(creds, "id_token", "") or "")
    print(f"\nSigned-in account: {email or 'unknown'}")
    if email.lower() != args.email.lower():
        sys.exit(f"STOP: expected {args.email}. This token would read the wrong inbox, so it is NOT printed.")
    if not creds.refresh_token:
        sys.exit("STOP: no refresh token. Remove the app at myaccount.google.com/permissions and run again.")
    r = requests.get("https://gmail.googleapis.com/gmail/v1/users/me/profile",
                     headers={"Authorization": f"Bearer {creds.token}"}, timeout=30)
    if r.status_code != 200:
        sys.exit(f"STOP: Gmail answered {r.status_code}. Is the Gmail API enabled in the client's project?")
    print(f"Gmail check: OK ({r.json().get('messagesTotal', '?')} messages)")
    print("\nGMAIL_TOKEN_JSON (one line). Treat it like a password.\n")
    print(creds.to_json())


if __name__ == "__main__":
    main()
