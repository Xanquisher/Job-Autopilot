"""
Google OAuth Setup Tool — run this ONCE locally to generate google_token.json.

Steps:
1. Go to https://console.cloud.google.com
2. Create a project (or use existing)
3. Enable: Gmail API, Google Calendar API, Google Drive API
4. Go to APIs & Services → Credentials → Create Credentials → OAuth 2.0 Client ID
5. Application type: Desktop app
6. Download the JSON file and save it as: client_secret.json (in this folder)
7. Run: python tools/google_auth.py
8. A browser window opens — sign in with your Google account and approve access
9. google_token.json is created — upload it to VPS:
   python tools/google_auth.py --upload

The token contains a refresh token so it never expires.
"""
import os
import sys
import json
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent.parent / ".env")

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/drive.readonly",
]

CLIENT_SECRET = Path(__file__).parent / "client_secret.json"
TOKEN_OUT = Path(__file__).parent.parent / "google_token.json"
VPS_TOKEN_PATH = "/root/myai/google_token.json"


def auth():
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError:
        print("Install: pip install google-auth-oauthlib google-api-python-client")
        sys.exit(1)

    if not CLIENT_SECRET.exists():
        print(f"client_secret.json not found at {CLIENT_SECRET}")
        print("Download it from Google Cloud Console → APIs & Services → Credentials")
        sys.exit(1)

    flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRET), SCOPES)
    creds = flow.run_local_server(port=0)

    TOKEN_OUT.write_text(creds.to_json())
    print(f"\nToken saved to: {TOKEN_OUT}")
    print("Run with --upload to push it to the VPS.")


def upload():
    if not TOKEN_OUT.exists():
        print("google_token.json not found. Run without --upload first.")
        sys.exit(1)

    try:
        import paramiko
    except ImportError:
        print("Install: pip install paramiko")
        sys.exit(1)

    host = os.environ["VPS_HOST"]
    port = int(os.environ.get("VPS_PORT", 22))
    user = os.environ["VPS_USER"]
    password = os.environ["VPS_PASSWORD"]

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(host, port=port, username=user, password=password, timeout=15)
    sftp = client.open_sftp()
    sftp.put(str(TOKEN_OUT), VPS_TOKEN_PATH)
    sftp.close()
    client.close()

    print(f"Uploaded google_token.json to {host}:{VPS_TOKEN_PATH}")

    # Restart EA system to pick up new credentials
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(host, port=port, username=user, password=password, timeout=15)
    stdin, stdout, stderr = client.exec_command("systemctl restart ea-system && echo restarted")
    print(stdout.read().decode().strip())
    client.close()


if __name__ == "__main__":
    if "--upload" in sys.argv:
        upload()
    else:
        auth()
