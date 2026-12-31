"""
VideoPost - upload one video to YouTube, TikTok and Instagram from one window.
Settings/credentials are read from videopost.env (same folder as this file).
"""
import hashlib
import os
import re
import secrets
import sys
import tempfile
import webbrowser
import shutil
import subprocess
import time
import threading
import tkinter as tk
from tkinter import font as tkfont, ttk, filedialog, messagebox
from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlencode, urlparse, parse_qs

import requests
from dotenv import load_dotenv, set_key


# When built into an .exe (PyInstaller), user files (env, folders, tokens) live
# next to the .exe, while bundled files (Test_Video.mp4, env template) are
# unpacked into a temporary folder, sys._MEIPASS.
FROZEN = getattr(sys, "frozen", False)
BASE_DIR = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR))

ENV_PATH = BASE_DIR / "videopost.env"
if not ENV_PATH.exists():
    _template = RESOURCE_DIR / "videopost.env.template"
    if _template.exists():
        shutil.copy2(_template, ENV_PATH)  # blank settings file on first boot
load_dotenv(ENV_PATH)

TO_POST_DIR = BASE_DIR / "to be posted"
POSTED_DIR = BASE_DIR / "posted"
VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".webm"}


def ensure_folders():
    """Create the two folders next to this .py file if they don't exist."""
    TO_POST_DIR.mkdir(exist_ok=True)
    POSTED_DIR.mkdir(exist_ok=True)


ensure_folders()  # runs on first boot


def list_videos():
    ensure_folders()
    return sorted(
        p.name for p in TO_POST_DIR.iterdir()
        if p.is_file() and p.suffix.lower() in VIDEO_EXTS
    )


FIRST_RUN_FLAG = BASE_DIR / ".first_run_done"
TEST_VIDEO_NAME = "Test_Video.mp4"  # shipped next to this script
TEST_TEXT = {
    "yt_title": "VideoPost test upload",
    "yt_desc": "Test upload from VideoPost. Safe to delete.",
    "tt_desc": "VideoPost test #test",
    "ig_desc": "VideoPost test #test",
}


def find_ffmpeg():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001
        return shutil.which("ffmpeg")


def create_test_video_if_first_run():
    """On first boot, copy Test_Video.mp4 (next to this script) into 'to be posted'.
    If that file is missing, a short test video is generated instead.
    Returns an error message string, or None if all is fine."""
    if FIRST_RUN_FLAG.exists():
        return None
    ensure_folders()
    target = TO_POST_DIR / TEST_VIDEO_NAME
    bundled = RESOURCE_DIR / TEST_VIDEO_NAME  # inside the .exe when built
    if not target.exists() and bundled.exists():
        try:
            shutil.copy2(bundled, target)  # copy, so the original stays for later
        except Exception as e:  # noqa: BLE001
            return f"Could not copy the test video: {e}"
    if not target.exists():
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            return ("Could not create the test video: ffmpeg not found.\n"
                    "Run: pip install -r requirements.txt")
        cmd = [
            ffmpeg, "-y",
            "-f", "lavfi", "-i", "testsrc2=size=1080x1920:rate=30:duration=6",
            "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
            "-t", "6", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", "-movflags", "+faststart",
            str(target),
        ]
        try:
            subprocess.run(
                cmd, check=True, capture_output=True, timeout=180,
                creationflags=0x08000000 if sys.platform.startswith("win") else 0,
            )
        except Exception as e:  # noqa: BLE001
            target.unlink(missing_ok=True)
            return f"Could not create the test video: {e}"
    FIRST_RUN_FLAG.write_text("test video created\n")
    return None


def is_test_video(name):
    return Path(name).stem.lower() in {"test_video", "testvideo"}


def move_to_posted(video_path):
    """Move ONLY this one file into the posted folder (never overwrites)."""
    ensure_folders()
    src = Path(video_path)
    dest = POSTED_DIR / src.name
    n = 1
    while dest.exists():
        dest = POSTED_DIR / f"{src.stem}_{n}{src.suffix}"
        n += 1
    shutil.move(str(src), str(dest))
    return dest


def open_folder(path):
    if sys.platform.startswith("win"):
        os.startfile(path)  # noqa: S606
    elif sys.platform == "darwin":
        subprocess.run(["open", str(path)], check=False)
    else:
        subprocess.run(["xdg-open", str(path)], check=False)

LIMITS = {
    "yt_title": 100,
    "yt_desc": 5000,
    "yt_tags": 500,
    "tt_desc": 3900,
    "ig_desc": 2100,
}


def env(name, default=""):
    return os.getenv(name, default).strip()


# --------------------------------------------------------------------------
# Platform uploaders. Each takes (video_path, data, log) and raises on failure.
# --------------------------------------------------------------------------
def upload_youtube(video_path, data, log):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    scopes = ["https://www.googleapis.com/auth/youtube.upload"]
    token_file = BASE_DIR / "youtube_token.json"

    creds = None
    if token_file.exists():
        creds = Credentials.from_authorized_user_file(str(token_file), scopes)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            client_id = env("YOUTUBE_CLIENT_ID")
            client_secret = env("YOUTUBE_CLIENT_SECRET")
            if not (client_id and client_secret):
                raise RuntimeError("YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET missing in videopost.env")
            flow = InstalledAppFlow.from_client_config(
                {
                    "installed": {
                        "client_id": client_id,
                        "client_secret": client_secret,
                        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                        "token_uri": "https://oauth2.googleapis.com/token",
                        "redirect_uris": ["http://localhost"],
                    }
                },
                scopes,
            )
            creds = flow.run_local_server(port=0)
        token_file.write_text(creds.to_json())

    youtube = build("youtube", "v3", credentials=creds)
    tags = [t.strip() for t in data["yt_tags"].split(",") if t.strip()]
    body = {
        "snippet": {
            "title": data["yt_title"],
            "description": data["yt_desc"],
            "tags": tags,
            "categoryId": env("YOUTUBE_CATEGORY_ID", "22"),
        },
        "status": {
            "privacyStatus": "private" if data.get("yt_private") else "public",
            "selfDeclaredMadeForKids": False,
        },
    }
    media = MediaFileUpload(video_path, chunksize=8 * 1024 * 1024, resumable=True)
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
    response = None
    while response is None:
        status, response = request.next_chunk()
        if status:
            log(f"YouTube: {int(status.progress() * 100)}%")
    log(f"YouTube: done -> https://youtu.be/{response['id']}")


def _tiktok_refresh_token():
    refresh = env("TIKTOK_REFRESH_TOKEN")
    key, secret = env("TIKTOK_CLIENT_KEY"), env("TIKTOK_CLIENT_SECRET")
    if not (refresh and key and secret):
        return None
    r = requests.post(
        "https://open.tiktokapis.com/v2/oauth/token/",
        data={
            "client_key": key,
            "client_secret": secret,
            "grant_type": "refresh_token",
            "refresh_token": refresh,
        },
        timeout=30,
    )
    j = r.json()
    if "access_token" not in j:
        return None
    set_key(str(ENV_PATH), "TIKTOK_ACCESS_TOKEN", j["access_token"])
    if j.get("refresh_token"):
        set_key(str(ENV_PATH), "TIKTOK_REFRESH_TOKEN", j["refresh_token"])
    os.environ["TIKTOK_ACCESS_TOKEN"] = j["access_token"]
    return j["access_token"]


def upload_tiktok(video_path, data, log):
    token = _tiktok_refresh_token() or env("TIKTOK_ACCESS_TOKEN")
    if not token:
        raise RuntimeError("TikTok not connected.")
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json; charset=UTF-8",
    }
    size = os.path.getsize(video_path)
    if size <= 64 * 1024 * 1024:
        chunk, total = size, 1
    else:
        chunk = 10 * 1024 * 1024
        total = size // chunk  # last chunk absorbs the remainder

    post = data["tt"]
    draft = post["mode"] == "draft"
    body = {"source_info": {"source": "FILE_UPLOAD", "video_size": size,
                            "chunk_size": chunk, "total_chunk_count": total}}
    if not draft:
        body["post_info"] = {
            "title": post["title"],
            "privacy_level": post["privacy"],
            "disable_comment": not post["comment"],
            "disable_duet": not post["duet"],
            "disable_stitch": not post["stitch"],
            "brand_organic_toggle": post["own"],
            "brand_content_toggle": post["branded"],
        }
    path = "inbox/video/init/" if draft else "video/init/"
    init = requests.post("https://open.tiktokapis.com/v2/post/publish/" + path,
                         headers=headers, json=body, timeout=60).json()
    err = init.get("error", {})
    if err.get("code", "ok") != "ok":
        if err.get("code") == "unaudited_client_can_only_post_to_private_accounts":
            raise RuntimeError(
                "TikTok has not approved this app for public posts yet, so it only "
                "accepts private posts. Choose 'Only me' and set your TikTok "
                "account to private."
            )
        raise RuntimeError(f"TikTok init failed: {err}")
    upload_url = init["data"]["upload_url"]
    publish_id = init["data"]["publish_id"]

    with open(video_path, "rb") as f:
        for i in range(total):
            start = i * chunk
            end = size - 1 if i == total - 1 else start + chunk - 1
            f.seek(start)
            blob = f.read(end - start + 1)
            r = requests.put(
                upload_url,
                data=blob,
                headers={
                    "Content-Type": "video/mp4",
                    "Content-Length": str(len(blob)),
                    "Content-Range": f"bytes {start}-{end}/{size}",
                },
                timeout=600,
            )
            if r.status_code not in (200, 201, 206):
                raise RuntimeError(f"TikTok chunk {i + 1} failed: {r.status_code} {r.text}")
            log(f"TikTok: chunk {i + 1}/{total}")

    for _ in range(60):
        st = requests.post(
            "https://open.tiktokapis.com/v2/post/publish/status/fetch/",
            headers=headers,
            json={"publish_id": publish_id},
            timeout=30,
        ).json()
        status = st.get("data", {}).get("status", "")
        if status == "PUBLISH_COMPLETE":
            log("TikTok: done")
            return
        if status == "SEND_TO_USER_INBOX":
            log("TikTok: draft sent. Open your TikTok inbox to finish posting.")
            return
        if status == "FAILED":
            raise RuntimeError(f"TikTok failed: {st['data'].get('fail_reason')}")
        time.sleep(5)
    log("TikTok: upload sent, still processing (check the app)")


def upload_instagram(video_path, data, log):
    token = env("INSTAGRAM_ACCESS_TOKEN")
    user_id = env("INSTAGRAM_USER_ID")
    ver = env("GRAPH_API_VERSION", "v21.0")
    if not (token and user_id):
        raise RuntimeError("INSTAGRAM_ACCESS_TOKEN / INSTAGRAM_USER_ID missing in videopost.env")

    r = requests.post(
        f"https://graph.facebook.com/{ver}/{user_id}/media",
        data={
            "media_type": "REELS",
            "upload_type": "resumable",
            "caption": data["ig_desc"],
            "access_token": token,
        },
        timeout=60,
    ).json()
    if "id" not in r:
        raise RuntimeError(f"Instagram container failed: {r}")
    container = r["id"]

    size = os.path.getsize(video_path)
    with open(video_path, "rb") as f:
        up = requests.post(
            f"https://rupload.facebook.com/ig-api-upload/{ver}/{container}",
            headers={
                "Authorization": f"OAuth {token}",
                "offset": "0",
                "file_size": str(size),
            },
            data=f,
            timeout=1800,
        )
    if up.status_code != 200:
        raise RuntimeError(f"Instagram upload failed: {up.text}")
    log("Instagram: uploaded, processing...")

    for _ in range(120):
        st = requests.get(
            f"https://graph.facebook.com/{ver}/{container}",
            params={"fields": "status_code,status", "access_token": token},
            timeout=30,
        ).json()
        code = st.get("status_code")
        if code == "FINISHED":
            break
        if code in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram processing failed: {st}")
        time.sleep(5)
    else:
        raise RuntimeError("Instagram processing timed out")

    pub = requests.post(
        f"https://graph.facebook.com/{ver}/{user_id}/media_publish",
        data={"creation_id": container, "access_token": token},
        timeout=60,
    ).json()
    if "id" not in pub:
        raise RuntimeError(f"Instagram publish failed: {pub}")
    log(f"Instagram: done (media id {pub['id']})")


# --------------------------------------------------------------------------
# TikTok login, account info and posting panel
# --------------------------------------------------------------------------
API = "https://open.tiktokapis.com/v2"
SCOPES = "user.info.basic,video.upload,video.publish"
NOWINDOW = 0x08000000 if sys.platform.startswith("win") else 0


def _save(env_path, **values):
    for k, v in values.items():
        set_key(str(env_path), k, v)
        os.environ[k] = v


def tiktok_login(env_path):
    """Open TikTok in the browser, catch the redirect, save both tokens."""
    key = os.getenv("TIKTOK_CLIENT_KEY", "").strip()
    secret = os.getenv("TIKTOK_CLIENT_SECRET", "").strip()
    redirect = os.getenv("TIKTOK_REDIRECT_URI", "").strip() or "http://localhost:8080/callback/"
    if not (key and secret):
        raise RuntimeError("Add TIKTOK_CLIENT_KEY and TIKTOK_CLIENT_SECRET to videopost.env")
    verifier, state = secrets.token_urlsafe(48), secrets.token_urlsafe(16)
    url = urlparse(redirect)
    result = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            got = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(got.query).items()}
            if got.path == url.path and q.get("state") == state:
                result.update(q)
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<h2>Done. You can return to VideoPost.</h2>")

        def log_message(self, *args):
            pass

    with HTTPServer(("localhost", url.port), Handler) as server:
        server.timeout = 1
        webbrowser.open("https://www.tiktok.com/v2/auth/authorize/?" + urlencode({
            "client_key": key, "scope": SCOPES, "response_type": "code",
            "redirect_uri": redirect, "state": state,
            # TikTok desktop PKCE uses a HEX SHA-256, not base64
            "code_challenge": hashlib.sha256(verifier.encode()).hexdigest(),
            "code_challenge_method": "S256"}))
        end = time.time() + 180
        while not result and time.time() < end:
            server.handle_request()
    if "code" not in result:
        raise RuntimeError(result.get("error_description") or "Login cancelled or timed out")
    j = requests.post(f"{API}/oauth/token/", timeout=30, data={
        "client_key": key, "client_secret": secret, "code": result["code"],
        "grant_type": "authorization_code", "redirect_uri": redirect,
        "code_verifier": verifier}).json()
    if "access_token" not in j:
        raise RuntimeError(j.get("error_description") or "Token exchange failed")
    _save(env_path, TIKTOK_ACCESS_TOKEN=j["access_token"], TIKTOK_REFRESH_TOKEN=j["refresh_token"])


def tiktok_logout(env_path):
    _save(env_path, TIKTOK_ACCESS_TOKEN="", TIKTOK_REFRESH_TOKEN="")


def _call(method, path, token, **kw):
    j = requests.request(method, API + path, timeout=30,
                         headers={"Authorization": f"Bearer {token}"}, **kw).json()
    if j.get("error", {}).get("code", "ok") != "ok":
        raise RuntimeError(j["error"].get("message") or j["error"]["code"])
    return j["data"]


def tiktok_user_info(token):
    return _call("GET", "/user/info/", token,
                 params={"fields": "open_id,display_name,avatar_url"})["user"]


def tiktok_creator_info(token):
    return _call("POST", "/post/publish/creator_info/query/", token)


def picture(source, ffmpeg, height):
    """A PNG PhotoImage of an image URL or a video's first frame, or None."""
    try:
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "p.png")
            subprocess.run([ffmpeg, "-y", "-i", source, "-frames:v", "1", "-vf",
                            f"scale=-2:{height}", out], check=True, capture_output=True,
                           timeout=30, creationflags=NOWINDOW)
            return tk.PhotoImage(file=out)
    except Exception:  # noqa: BLE001
        return None


def _duration(video, ffmpeg):
    try:
        out = subprocess.run([ffmpeg, "-i", video], capture_output=True, text=True,
                             errors="ignore", creationflags=NOWINDOW).stderr
        h, m, s = re.search(r"Duration: (\d+):(\d+):([\d.]+)", out).groups()
        return int(h) * 3600 + int(m) * 60 + float(s)
    except Exception:  # noqa: BLE001
        return 0


class PostPanel(ttk.LabelFrame):
    """TikTok posting settings, shown inside the main window."""

    def __init__(self, parent):
        super().__init__(parent, text="TikTok")
        ttk.Frame(self, width=440, height=1).pack()  # fixed panel width
        self.box = None
        self.message("")

    def message(self, msg):
        if self.box:
            self.box.destroy()
        self.box = ttk.Frame(self, padding=12)
        self.box.pack(fill="both", expand=True)
        self.video = None  # set once settings are loaded
        self.too_long = ""
        ttk.Label(self.box, text=msg, wraplength=400).pack(anchor="w")

    def load(self, info, video, ffmpeg):
        self.message("")
        box = self.box

        def add(widget, **kw):
            widget.pack(anchor="w", pady=2, **kw)
            return widget

        add(ttk.Label(box, text=f"Posting to: {info['creator_nickname']} (@{info['creator_username']})",
                      wraplength=400))

        self.mode = tk.StringVar(master=self, value="none")
        for label, value in (("Post now", "direct"), ("Send to TikTok drafts", "draft")):
            add(ttk.Radiobutton(box, text=label, value=value, variable=self.mode, command=self.update_note))

        names = {"PUBLIC_TO_EVERYONE": "Everyone", "MUTUAL_FOLLOW_FRIENDS": "Friends",
                 "FOLLOWER_OF_CREATOR": "Followers", "SELF_ONLY": "Only me"}
        self.choices = {names.get(v, v): v for v in info["privacy_level_options"]}
        add(ttk.Label(box, text="Who can view this video"))
        self.privacy = add(ttk.Combobox(box, values=list(self.choices), state="readonly"))
        self.privacy.bind("<<ComboboxSelected>>", lambda e: self.update_note())

        self.allow, self.locked = {}, []
        for name in ("comment", "duet", "stitch"):
            self.allow[name] = tk.BooleanVar(master=self, value=False)
            cb = add(ttk.Checkbutton(box, text=f"Allow {name.title()}", variable=self.allow[name]))
            if info.get(f"{name}_disabled"):
                cb.state(["disabled"])
                self.locked.append(cb)

        self.commercial, self.own, self.branded = (tk.BooleanVar(master=self) for _ in range(3))
        add(ttk.Checkbutton(box, text="Disclose commercial content", variable=self.commercial,
                            command=self.update_note))
        self.subs = [add(ttk.Checkbutton(box, text=t, variable=v, command=self.update_note), padx=20)
                     for t, v in (("Your brand (labelled Promotional content)", self.own),
                                  ("Branded content (labelled Paid partnership)", self.branded))]
        self.note = add(ttk.Label(box, foreground="red", wraplength=400))
        self.consent = add(ttk.Label(box, wraplength=400))
        add(ttk.Label(box, text="After posting, it can take a few minutes to appear on your profile.",
                      wraplength=400))
        limit = info.get("max_video_post_duration_sec", 0)
        if limit and _duration(video, ffmpeg) > limit:
            self.too_long = f"Video is longer than your limit of {limit} seconds."
        self.video = video
        self.update_note()

    def restore(self):
        """Re-apply TikTok's limits after the panel is enabled again."""
        for cb in self.locked:
            cb.state(["disabled"])
        self.update_note()

    def _problem(self):
        if self.too_long:
            return self.too_long
        if self.commercial.get():
            if not (self.own.get() or self.branded.get()):
                return "Choose Your brand, Branded content, or both."
            if self.branded.get() and self.privacy.get() == "Only me":
                return "Branded content can't be set to Only me."
        return ""

    def update_note(self):
        for s in self.subs:
            s.state(["!disabled"] if self.commercial.get() else ["disabled"])
        self.note.config(text=self._problem())
        policy = "Branded Content Policy and " if self.commercial.get() and self.branded.get() else ""
        self.consent.config(text=f"By posting, you agree to TikTok's {policy}Music Usage Confirmation.")

    def result(self, video, caption):
        """Return (settings, None), or (None, what is missing)."""
        if self.video != video:
            return None, "TikTok settings are not loaded yet. Check the TikTok panel."
        mode = self.mode.get()
        if mode == "none":
            return None, "Choose Post now or Send to TikTok drafts."
        if mode == "direct":
            if not self.privacy.get():
                return None, "Choose who can view this video."
            if self._problem():
                return None, self._problem()
        commercial = self.commercial.get()
        return dict(mode=mode, title=caption, privacy=self.choices.get(self.privacy.get()),
                    own=commercial and self.own.get(),
                    branded=commercial and self.branded.get(),
                    **{k: v.get() for k, v in self.allow.items()}), None


# --------------------------------------------------------------------------
# UI
# --------------------------------------------------------------------------
class LimitedText(ttk.Frame):
    """Multi-line text box with a hard character limit and live counter."""

    def __init__(self, parent, label, limit, height=4):
        super().__init__(parent)
        self.limit = limit
        head = ttk.Frame(self)
        head.pack(fill="x")
        ttk.Label(head, text=label).pack(side="left")
        self.counter = ttk.Label(head, text=f"0/{limit}")
        self.counter.pack(side="right")
        self.text = tk.Text(self, height=height, wrap="word", undo=True)
        self.text.pack(fill="x")
        self.text.bind("<KeyRelease>", self._enforce)
        self.text.bind("<<Paste>>", lambda e: self.after(10, self._enforce))
        self.text.bind("<<Cut>>", lambda e: self.after(10, self._enforce))

    def _enforce(self, _event=None):
        content = self.text.get("1.0", "end-1c")
        if len(content) > self.limit:
            self.text.delete("1.0", "end")
            self.text.insert("1.0", content[: self.limit])
        n = len(self.text.get("1.0", "end-1c"))
        self.counter.config(text=f"{n}/{self.limit}", foreground="red" if n >= self.limit else "")

    def get(self):
        return self.text.get("1.0", "end-1c").strip()

    def clear(self):
        self.text.delete("1.0", "end")
        self._enforce()

    def set(self, value):
        prev = str(self.text.cget("state"))
        self.text.config(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", value[: self.limit])
        self.text.config(state=prev)
        self._enforce()


XP_BEIGE, XP_BLUE, XP_EDGE = "#ece9d8", "#0046d5", "#003c74"


def apply_xp_theme(root):
    """Windows XP (Luna) colours and font."""
    style = ttk.Style(root)
    style.theme_use("clam")  # unlike the native theme, every colour can be set
    for name in ("TkDefaultFont", "TkTextFont"):
        tkfont.nametofont(name, root=root).configure(family="Tahoma", size=9)
    root.configure(bg=XP_BEIGE)
    root.option_add("*Text.relief", "solid")
    root.option_add("*Text.borderWidth", 1)
    style.configure(".", background=XP_BEIGE, foreground="black",
                    bordercolor="#919b9c", lightcolor=XP_BEIGE, darkcolor="#aca899")
    for name in (".", "TFrame", "TLabel", "TLabelframe", "TLabelframe.Label"):
        style.map(name, background=[("disabled", XP_BEIGE)])
    style.configure("TLabelframe", bordercolor="#d0d0bf")
    style.configure("TLabelframe.Label", foreground=XP_BLUE)
    style.configure("TButton", background="#f4f3ee", bordercolor=XP_EDGE, padding=(12, 3))
    style.map("TButton", background=[("pressed", "#e3e2da"), ("active", "#ffe9a8")])
    for name in ("TCheckbutton", "TRadiobutton"):
        style.configure(name, indicatorbackground="white", indicatorforeground="#21a121")
        style.map(name, background=[("disabled", XP_BEIGE), ("active", XP_BEIGE)])
    style.configure("TCombobox", fieldbackground="white", background="#c2d5fc", arrowcolor=XP_EDGE)
    style.map("TCombobox", fieldbackground=[("disabled", "#555555"), ("readonly", "white")])
    style.configure("Send.TButton", background="#3c9a3c", foreground="white",
                    bordercolor="#1f6b1f", font=("Tahoma", 11, "bold"), padding=(30, 5))
    style.map("Send.TButton", background=[("disabled", "#9bb89b"), ("active", "#4cb84c")])


def title_banner(parent):
    """Blue gradient bar like an XP title bar."""
    bar = tk.Canvas(parent, height=30, highlightthickness=0, bg="#0058e6")

    def draw(event):
        bar.delete("all")
        stops = ((9, 151, 255), (0, 83, 238), (0, 102, 255), (0, 61, 185))
        for y in range(30):
            i, f = divmod(y * 3 / 29, 1)
            a, b = stops[int(i)], stops[min(int(i) + 1, 3)]
            colour = "#%02x%02x%02x" % tuple(int(m + (n - m) * f) for m, n in zip(a, b))
            bar.create_line(0, y, event.width, y, fill=colour)
        bar.create_text(11, 16, text="VideoPost", anchor="w", fill="#0a246a", font=("Tahoma", 12, "bold"))
        bar.create_text(10, 15, text="VideoPost", anchor="w", fill="white", font=("Tahoma", 12, "bold"))

    bar.bind("<Configure>", draw)
    return bar


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        apply_xp_theme(self)
        title_banner(self).pack(side="top", fill="x")
        # Dark grey tick boxes and radio buttons for sections that are not ticked
        style = ttk.Style(self)
        for name in ("TCheckbutton", "TRadiobutton"):
            style.configure(f"Off.{name}", indicatorbackground="#555555")
            style.map(f"Off.{name}", indicatorbackground=[("disabled", "#555555")])
        first_run_error = create_test_video_if_first_run()
        self.title("VideoPost")
        self.geometry("720x860")
        self.minsize(620, 700)

        pad = {"padx": 12, "pady": 6}
        self.main = ttk.Frame(self)
        self.main.pack(side="left", fill="both", expand=True)

        # Video file
        f = ttk.Frame(self.main)
        f.pack(fill="x", **pad)
        self.video_var = tk.StringVar()
        ttk.Label(f, text='Video (from the "to be posted" folder)').pack(anchor="w")
        row = ttk.Frame(f)
        row.pack(fill="x")
        self.video_combo = ttk.Combobox(row, textvariable=self.video_var, state="readonly")
        self.video_combo.pack(side="left", fill="x", expand=True)
        self.video_combo.bind("<<ComboboxSelected>>", lambda e: self.maybe_prefill_test())
        ttk.Button(row, text="Refresh", command=self.refresh_videos).pack(side="left", padx=(6, 0))
        ttk.Button(row, text="Open folder", command=lambda: open_folder(TO_POST_DIR)).pack(side="left", padx=(6, 0))
        self.refresh_videos()

        # Toggles
        t = ttk.LabelFrame(self.main, text="Post to")
        t.pack(fill="x", **pad)
        self.yt_on, self.tt_on, self.ig_on = tk.BooleanVar(), tk.BooleanVar(), tk.BooleanVar()
        for text, var in (("YouTube", self.yt_on), ("TikTok", self.tt_on), ("Instagram", self.ig_on)):
            ttk.Checkbutton(t, text=text, variable=var, style="Toggle.TCheckbutton",
                            command=self.refresh_state).pack(side="left", padx=14, pady=8)

        # YouTube
        self.yt_frame = ttk.LabelFrame(self.main, text="YouTube")
        self.yt_frame.pack(fill="x", **pad)
        ttk.Label(self.yt_frame, text="Title").pack(anchor="w", padx=6)
        self.yt_title = LimitedText(self.yt_frame, "", LIMITS["yt_title"], height=1)
        self.yt_title.pack(fill="x", padx=6, pady=(0, 4))
        self.yt_desc = LimitedText(self.yt_frame, "Description", LIMITS["yt_desc"], height=6)
        self.yt_desc.pack(fill="x", padx=6, pady=4)
        self.yt_tags = LimitedText(self.yt_frame, "Tags (comma separated)", LIMITS["yt_tags"], height=2)
        self.yt_tags.pack(fill="x", padx=6, pady=(4, 6))
        self.yt_private = tk.BooleanVar(value=False)
        ttk.Checkbutton(self.yt_frame, text="Make private", variable=self.yt_private).pack(anchor="w", padx=6, pady=(0, 6))

        # TikTok
        self.tt_panel = PostPanel(self)
        self.tt_frame = ttk.Frame(self.tt_panel)
        self.tt_frame.pack(fill="x", padx=6, before=self.tt_panel.box)
        self.tt_desc = LimitedText(self.tt_frame, "Description (caption, used by Post now only)", LIMITS["tt_desc"], height=4)
        self.tt_desc.text.config(width=50)
        self.tt_desc.pack(fill="x", padx=6, pady=6)
        row = ttk.Frame(self.tt_frame)
        row.pack(fill="x", padx=6, pady=(0, 6))
        self.tt_account = ttk.Label(row, text="Not connected", compound="left")
        self.tt_account.pack(side="left")
        self.tt_connected = False
        self.tt_connecting = bool(env("TIKTOK_REFRESH_TOKEN"))  # saved login
        self.tt_failed = False
        if self.tt_connecting:
            self.after(500, lambda: self.connect_tiktok(False))

        # Instagram
        self.ig_frame = ttk.LabelFrame(self.main, text="Instagram")
        self.ig_frame.pack(fill="x", **pad)
        self.ig_desc = LimitedText(self.ig_frame, "Description", LIMITS["ig_desc"], height=4)
        self.ig_desc.pack(fill="x", padx=6, pady=6)

        # Send + log
        self.send_btn = ttk.Button(self.main, text="Send", style="Send.TButton", command=self.on_send)
        self.send_btn.pack(**pad)
        self.log_box = tk.Text(self.main, height=8, state="disabled", bg="#f4f4f4")
        self.log_box.pack(fill="both", expand=True, **pad)

        self.tt_key = None
        self.tt_panel.pack(side="left", fill="y", padx=(12, 0), pady=6, before=self.main)
        self.update_idletasks()
        extra = self.tt_panel.winfo_reqwidth() + 12
        self.geometry(f"{720 + extra}x860")
        self.minsize(620 + extra, 700)
        self.video_var.trace_add("write", lambda *_: self.refresh_tiktok_panel())

        self.refresh_state()
        self.yt_tags.set(env("YOUTUBE_DEFAULT_TAGS"))  # from videopost.env
        self.maybe_prefill_test()
        if first_run_error:
            self.after(300, lambda: messagebox.showwarning("First run", first_run_error))
        elif is_test_video(self.video_var.get()):
            self.log("First run: a test video was created. Toggle a platform, then press Send to try a test post.")

    # -- helpers ----------------------------------------------------------
    def maybe_prefill_test(self):
        """Fill in test text when the test video is selected and all boxes are empty."""
        if not hasattr(self, "ig_desc") or not is_test_video(self.video_var.get()):
            return
        # Tags keep your default list, so they are not part of the test text.
        boxes = {
            "yt_title": self.yt_title, "yt_desc": self.yt_desc,
            "tt_desc": self.tt_desc, "ig_desc": self.ig_desc,
        }
        if any(b.get() for b in boxes.values()):
            return
        for key, box in boxes.items():
            box.set(TEST_TEXT[key])

    def refresh_videos(self):
        videos = list_videos()
        self.video_combo["values"] = videos
        if self.video_var.get() not in videos:
            self.video_var.set(videos[0] if videos else "")

    def refresh_state(self):
        self._set_enabled(self.yt_frame, self.yt_on.get())
        self._set_enabled(self.ig_frame, self.ig_on.get())
        self.sync_tiktok()
        self.refresh_tiktok_panel()
        if not self.tt_on.get():
            self.tt_failed = False  # ticking TikTok again retries
        elif not (self.tt_connected or self.tt_connecting or self.tt_failed):
            self.connect_tiktok(True)
        self.refresh_tiktok_panel()

    def refresh_tiktok_panel(self):
        """Load the TikTok settings for the selected video."""
        name = self.video_var.get()
        video = str(TO_POST_DIR / name) if name else ""
        key = (self.tt_connected, video)
        if key == self.tt_key:
            return
        self.tt_key = key
        if not self.tt_connected:
            self.tt_panel.message("Tick TikTok to connect and see the posting settings.")
            return self.sync_tiktok()
        if not os.path.isfile(video):
            self.tt_panel.message("Select a video to see the posting settings.")
            return self.sync_tiktok()
        self.tt_panel.message("Loading TikTok settings...")
        self.sync_tiktok()

        def work():
            try:
                info = tiktok_creator_info(_tiktok_refresh_token() or env("TIKTOK_ACCESS_TOKEN"))
                self.after(0, lambda: done(info, None))
            except Exception as e:  # noqa: BLE001
                err = str(e)
                self.after(0, lambda: done(None, err))

        def done(info, err):
            if key != self.tt_key:
                return  # the selection changed while loading
            if err:
                self.tt_key = None  # untick and tick TikTok to retry
                self.tt_panel.message(f"Could not load TikTok settings: {err}\nUntick and tick TikTok to retry.")
                return self.sync_tiktok()
            self.tt_panel.load(info, video, find_ffmpeg())
            self.sync_tiktok()

        threading.Thread(target=work, daemon=True).start()

    def sync_tiktok(self):
        """Grey out or enable the whole TikTok panel to match its tick box."""
        on = self.tt_on.get()
        self._set_enabled(self.tt_panel, on)
        if on and self.tt_panel.video:
            self.tt_panel.restore()

    def _set_enabled(self, widget, on):
        if isinstance(widget, tk.Text):
            widget.config(state="normal" if on else "disabled",
                          bg="white" if on else "#555555", fg="black" if on else "#b0b0b0")
        elif isinstance(widget, ttk.Widget):
            widget.state(["!disabled"] if on else ["disabled"])
            kind = widget.winfo_class()
            if kind in ("TCheckbutton", "TRadiobutton"):
                widget.configure(style="" if on else f"Off.{kind}")
        for child in widget.winfo_children():
            self._set_enabled(child, on)

    def log(self, msg):
        def _w():
            self.log_box.config(state="normal")
            self.log_box.insert("end", msg + "\n")
            self.log_box.see("end")
            self.log_box.config(state="disabled")
        self.after(0, _w)

    # -- TikTok account ---------------------------------------------------
    def connect_tiktok(self, new_login):
        self.tt_connecting = True
        self.tt_account.config(text="Connecting...")

        def work():
            try:
                if new_login:
                    self.log("TikTok: approve access in your browser...")
                    tiktok_login(ENV_PATH)
                else:
                    _tiktok_refresh_token()
                user = tiktok_user_info(env("TIKTOK_ACCESS_TOKEN"))
                self.after(0, lambda: show(user))
            except Exception as e:  # noqa: BLE001
                self.log(f"TikTok: login failed - {e}")
                self.after(0, failed)

        def failed():
            self.tt_connecting = False
            if not new_login and self.tt_on.get():
                return self.connect_tiktok(True)  # saved login no longer works
            self.tt_failed = self.tt_on.get()
            self.tt_account.config(text="Not connected. Untick and tick TikTok to retry.")

        def show(user):
            self.tt_connecting = False
            self.tt_avatar = picture(user.get("avatar_url", ""), find_ffmpeg(), 40)
            self.tt_account.config(text=f"  Connected: {user['display_name']}",
                                   image=self.tt_avatar or "")
            self.tt_connected = True
            self.log("TikTok: connected")
            self.refresh_tiktok_panel()

        threading.Thread(target=work, daemon=True).start()

    # -- send -------------------------------------------------------------
    def on_send(self):
        name = self.video_var.get().strip()
        video = str(TO_POST_DIR / name) if name else ""
        if not name or not os.path.isfile(video):
            self.refresh_videos()
            messagebox.showerror("No video", 'Put a video in the "to be posted" folder and select it.')
            return

        platforms = []
        if self.yt_on.get():
            platforms.append("YouTube")
            if not self.yt_title.get():
                messagebox.showerror("Missing title", "YouTube needs a title.")
                return
        if self.tt_on.get():
            platforms.append("TikTok")
            if not self.tt_connected:
                messagebox.showerror("TikTok", "TikTok is not connected yet.")
                return
            tt_post, problem = self.tt_panel.result(video, self.tt_desc.get())
            if problem:
                messagebox.showerror("TikTok", problem)
                return
        if self.ig_on.get():
            platforms.append("Instagram")
        if not platforms:
            messagebox.showwarning("Nothing selected", "Turn on at least one platform.")
            return

        n = len(platforms)
        shown = []
        for pf in platforms:
            if pf == "YouTube":
                shown.append("YouTube (" + ("private" if self.yt_private.get() else "public") + ")")
            elif pf == "TikTok":
                shown.append("TikTok (drafts)" if tt_post["mode"] == "draft"
                             else f"TikTok ({self.tt_panel.privacy.get()})")
            else:
                shown.append("Instagram (public Reel)")
        answer = messagebox.askyesno(
            "Confirm post",
            f"Are you sure you wish to post to {n} platform{'s' if n > 1 else ''}?\n\n"
            + "\n".join(f"  - {p}" for p in shown)
            + ("\n\nThis is the TEST video. Delete it afterwards." if is_test_video(name) else ""),
            icon="question",
        )
        if not answer:
            self.log("Cancelled.")
            return

        data = {
            "yt_title": self.yt_title.get(),
            "yt_desc": self.yt_desc.get(),
            "yt_tags": self.yt_tags.get(),
            "ig_desc": self.ig_desc.get(),
            "yt_private": self.yt_private.get(),
        }
        if self.tt_on.get():
            data["tt"] = tt_post

        jobs = []
        if self.yt_on.get():
            jobs.append(("YouTube", upload_youtube))
        if self.tt_on.get():
            jobs.append(("TikTok", upload_tiktok))
        if self.ig_on.get():
            jobs.append(("Instagram", upload_instagram))

        self.send_btn.config(state="disabled")
        threading.Thread(target=self.run_jobs, args=(video, data, jobs), daemon=True).start()

    def run_jobs(self, video, data, jobs):
        results = {}

        def worker(name, fn):
            try:
                self.log(f"{name}: starting...")
                fn(video, data, self.log)
                results[name] = None
            except Exception as e:  # noqa: BLE001
                self.log(f"{name}: FAILED - {e}")
                results[name] = e

        threads = [threading.Thread(target=worker, args=j) for j in jobs]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        failed = [n for n, e in results.items() if e]
        ok = [n for n, e in results.items() if not e]

        moved_note = ""
        if not failed:
            # Every selected platform succeeded: move just this one video.
            try:
                dest = move_to_posted(video)
                self.log(f"Moved to posted folder: {dest.name}")
                moved_note = f'\nMoved "{dest.name}" to the posted folder.'
            except Exception as e:  # noqa: BLE001
                self.log(f"Could not move file: {e}")
                moved_note = f"\nPosted, but could not move the file: {e}"
        else:
            moved_note = "\nVideo left in the \"to be posted\" folder."

        def finish():
            self.send_btn.config(state="normal")
            self.refresh_videos()
            msg = ""
            if ok:
                msg += "Posted: " + ", ".join(ok) + "\n"
            if failed:
                msg += "Failed: " + ", ".join(failed) + " (see log)"
            msg += moved_note
            (messagebox.showwarning if failed else messagebox.showinfo)("Finished", msg.strip())
        self.after(0, finish)


if __name__ == "__main__":
    App().mainloop()
