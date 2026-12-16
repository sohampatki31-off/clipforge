"""The only file that talks to Google: login (OAuth) and the resumable video upload. Google libraries are imported when used."""
import json
from core import SECRETS

SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly"]
CLIENT = SECRETS / "client_secret.json"
TOKEN = SECRETS / "token.json"
CHANNEL = SECRETS / "channel.txt"


def configured():
    return CLIENT.exists()


def authed():
    return TOKEN.exists()


def channel_name():
    return CHANNEL.read_text(encoding="utf-8") if CHANNEL.exists() else ""


def creds():
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    c = Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
    if not c.valid and c.refresh_token:
        c.refresh(Request())
        TOKEN.write_text(c.to_json())
    return c


def _yt():
    from googleapiclient.discovery import build
    return build("youtube", "v3", credentials=creds(), cache_discovery=False)


def login():
    """Opens the Google sign-in page in the browser, waits for approval, saves the login, returns the channel name."""
    from google_auth_oauthlib.flow import InstalledAppFlow
    c = InstalledAppFlow.from_client_secrets_file(str(CLIENT), SCOPES).run_local_server(port=0, open_browser=True)
    TOKEN.write_text(c.to_json())
    r = _yt().channels().list(part="snippet", mine=True).execute()
    name = (r.get("items") or [{}])[0].get("snippet", {}).get("title") or ""
    CHANNEL.write_text(name, encoding="utf-8")
    return name


def logout():
    TOKEN.unlink(missing_ok=True)
    CHANNEL.unlink(missing_ok=True)


def upload_video(path, body, progress=None):
    """videos.insert with a resumable upload. Returns Google's video resource (has "id" and "status")."""
    from googleapiclient.http import MediaFileUpload
    media = MediaFileUpload(str(path), chunksize=4 * 1024 * 1024, resumable=True)
    req = _yt().videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    while resp is None:
        st, resp = req.next_chunk()
        if st and progress:
            progress(st.progress() * 100)
    return resp


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["login"]:
        print("Logged in as:", login())
    else:
        print("usage: python youtube_api.py login")
