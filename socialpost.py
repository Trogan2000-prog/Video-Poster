"""
SocialPost - post one video OR one image from a single window.

  Video -> YouTube, TikTok, Instagram + Facebook Page (as a Post, a Story, or both)
  Image -> Instagram Story + Facebook Page Story

Pick a file from the "to be posted" folder (or press Browse for any file).
The program sees whether it is a video or an image and turns on the right
options by itself.

Settings/credentials are read from socialpost.env (same folder as this file).
If that file does not exist, your old videopost.env / imagepost.env are used,
so nothing breaks.

Categories (YouTube only): the Category list in the YouTube box and the tags each one adds
come from categories.json (same folder). It is created on first run - open it with the
"Edit list" button to change tags or add your own, e.g. "Food" that uploads to YouTube's
Entertainment category.

Schedule: "Schedule this post..." saves everything (file, platforms, titles, tags...) in
schedule.json next to the program. SocialPost sends each post when it is due, so it has to
be open at that time. Closed or asleep when a post was due? It asks what to do next time.

Logins are automatic. Put each platform's app keys in socialpost.env (Meta: FACEBOOK_APP_ID +
FACEBOOK_APP_SECRET, TikTok: TIKTOK_CLIENT_KEY + TIKTOK_CLIENT_SECRET, YouTube: YOUTUBE_CLIENT_ID +
YOUTUBE_CLIENT_SECRET). When SocialPost starts (and every 6 hours, and on "Recheck logins") it
looks at each platform: no login yet, a login that expired, or one that ends soon -> it opens
your browser, you approve it, and the new tokens are saved in the env file. Add a platform's
keys later and press "Recheck logins" (or restart) and it sets that one up too.
Needed once in each developer portal - Meta: the "Facebook Login" product and the redirect
address http://localhost:8765/ ; TikTok: Desktop Redirect URI exactly http://localhost:8080/ ;
YouTube: an OAuth client of type "Desktop app".

Instagram / Facebook video: "Post as" is Post (with the description - Instagram publishes
videos as Reels), Story only (no description) or Both (a Post and a Story).

Needs:  pip install requests python-dotenv pillow
        pip install google-api-python-client google-auth-oauthlib   (YouTube only)
        pip install imageio-ffmpeg                                  (optional, test video)
"""
import hashlib
import json
import math
import os
import re
import secrets
import string
import sys
import shutil
import subprocess
import tempfile
import time
import threading
import uuid
import tkinter as tk
import webbrowser
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from tkinter import ttk, filedialog, messagebox
from pathlib import Path
from urllib.parse import urlencode, urlparse, parse_qs

import requests
from dotenv import load_dotenv, set_key

try:
    from PIL import Image, ImageTk
except ImportError:
    Image = ImageTk = None

# --------------------------------------------------------------------------
# Paths + settings
# --------------------------------------------------------------------------
# When built into an .exe (PyInstaller), user files (env, folders, tokens) live
# next to the .exe, while bundled files (Test_Video.mp4, env template) are
# unpacked into a temporary folder, sys._MEIPASS.
FROZEN = getattr(sys, "frozen", False)
BASE_DIR = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR))

# Newest name first. The first file that exists has priority; the others are
# loaded as a fallback so old setups keep working.
ENV_CANDIDATES = [BASE_DIR / n for n in ("socialpost.env", "videopost.env", "imagepost.env")]
ENV_FILES = [p for p in ENV_CANDIDATES if p.exists()]
if not ENV_FILES:
    for _name in ("socialpost.env.template", "videopost.env.template"):
        _template = RESOURCE_DIR / _name
        if _template.exists():
            shutil.copy2(_template, ENV_CANDIDATES[0])  # blank settings file on first boot
            ENV_FILES = [ENV_CANDIDATES[0]]
            break
ENV_PATH = ENV_FILES[0] if ENV_FILES else ENV_CANDIDATES[0]  # tokens get saved here
for _p in ENV_FILES:
    load_dotenv(_p)  # does not override, so earlier files win

ENV_KEYS = [
    "INSTAGRAM_ACCESS_TOKEN", "INSTAGRAM_USER_ID", "FACEBOOK_PAGE_ID", "FACEBOOK_PAGE_TOKEN",
    "FACEBOOK_APP_ID", "FACEBOOK_APP_SECRET", "GRAPH_API_VERSION",
    "YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_DEFAULT_TAGS", "YouTube_Description_LINK",
    "TIKTOK_CLIENT_KEY", "TIKTOK_CLIENT_SECRET", "TIKTOK_ACCESS_TOKEN", "TIKTOK_REFRESH_TOKEN",
    "Other_Description_LINK",
]


def reload_env():
    """Re-read the env file(s), so edits (or a fresh login) apply
    without restarting the program."""
    global ENV_FILES, ENV_PATH
    ENV_FILES = [p for p in ENV_CANDIDATES if p.exists()]
    ENV_PATH = ENV_FILES[0] if ENV_FILES else ENV_CANDIDATES[0]
    for k in ENV_KEYS:
        os.environ.pop(k, None)
    for p in reversed(ENV_FILES):  # reversed + override = the first file still wins
        load_dotenv(p, override=True)

TO_POST_DIR = BASE_DIR / "to be posted"
POSTED_DIR = BASE_DIR / "posted"
VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".webm"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}
VIDEO_TYPES = [("Videos", " ".join(f"*{e}" for e in sorted(VIDEO_EXTS))), ("All files", "*.*")]
IMAGE_TYPES = [("Images", " ".join(f"*{e}" for e in sorted(IMAGE_EXTS))), ("All files", "*.*")]


def ensure_folders():
    """Create the two folders next to this .py file if they don't exist."""
    TO_POST_DIR.mkdir(exist_ok=True)
    POSTED_DIR.mkdir(exist_ok=True)


ensure_folders()  # runs on first boot


def media_kind(path):
    """'video', 'image', or None for anything else."""
    ext = Path(path).suffix.lower()
    if ext in VIDEO_EXTS:
        return "video"
    if ext in IMAGE_EXTS:
        return "image"
    return None


def is_in_to_post(path):
    """True only for a file directly inside the "to be posted" folder."""
    try:
        return Path(path).resolve().parent == TO_POST_DIR.resolve()
    except OSError:
        return False


def list_media(kind):
    """File names in 'to be posted' of one kind: 'video' or 'image'."""
    ensure_folders()
    return sorted(
        p.name for p in TO_POST_DIR.iterdir()
        if p.is_file() and media_kind(p) == kind
    )


FIRST_RUN_FLAG = BASE_DIR / ".first_run_done"
TEST_VIDEO_NAME = "Test_Video.mp4"  # shipped next to this script

# YouTube categories shown in the UI (name -> API id).
YT_CATEGORIES = {
    "Film & Animation": "1",
    "Autos & Vehicles": "2",
    "Music": "10",
    "Pets & Animals": "15",
    "Sports": "17",
    "Travel & Events": "19",
    "Gaming": "20",
    "People & Blogs": "22",
    "Comedy": "23",
    "Entertainment": "24",
    "News & Politics": "25",
    "Howto & Style": "26",
    "Education": "27",
    "Science & Technology": "28",
    "Nonprofits & Activism": "29",
}
DEFAULT_YT_CATEGORY = "People & Blogs"

# --------------------------------------------------------------------------
# Categories (Category list + tags). Stored in categories.json so it can be edited
# without rebuilding the .exe.
#   "youtube_category" (optional) = the REAL YouTube category used when posting.
#   "tags"                        = added after your default tags.
# --------------------------------------------------------------------------
CATEGORIES_PATH = BASE_DIR / "categories.json"
CATEGORIES_HELP = (
    "Each entry is a name in the Category list. 'tags' are added after your default tags "
    "(YOUTUBE_DEFAULT_TAGS). Optional 'youtube_category' is the real YouTube category used "
    "when posting - e.g. Food is shown as Food but uploads to Entertainment. It must be one "
    "of: " + ", ".join(YT_CATEGORIES) + ". Save this file, then open the Category list "
    "again - no restart needed."
)
DEFAULT_CATEGORY_DATA = {
    "Autos & Vehicles": {"tags": ["Cars", "Car", "Vehicle", "Driving", "Truck", "Motorcycle", "Racing"]},
    "Comedy": {"tags": ["Comedy", "Funny", "Humor", "Memes", "Skit", "Joke", "Laugh"]},
    "Education": {"tags": ["Education", "Learn", "Learning", "Tutorial", "Study", "Facts", "Explained"]},
    "Entertainment": {"tags": ["Entertainment", "Funny", "Viral", "Trending", "Reaction", "Fun"]},
    "Film & Animation": {"tags": ["Film", "Movie", "Cinema", "Animation", "Cartoon", "Short Film"]},
    "Food": {"youtube_category": "Entertainment", "tags": ["Food", "Kitchen", "Cooking", "Recipe"]},
    "Gaming": {"tags": ["Gaming", "Gameplay", "Gamer", "PlayStation", "Xbox", "Nintendo Switch", "PC", "Steam", "Console"]},
    "Howto & Style": {"tags": ["How To", "Tutorial", "Guide", "DIY", "Tips", "Style", "Fashion", "Beauty"]},
    "Music": {"tags": ["Music", "Song", "Live Music", "Cover", "Beat", "Playlist", "Singing"]},
    "News & Politics": {"tags": ["News", "Politics", "Breaking News", "Current Events", "Discussion", "Debate"]},
    "Nonprofits & Activism": {"tags": ["Nonprofit", "Charity", "Activism", "Community", "Volunteer", "Fundraiser", "Awareness"]},
    "People & Blogs": {"tags": []},
    "Pets & Animals": {"tags": ["Cat", "Dog", "Kitten", "Puppy", "Furr Baby", "Pets", "Animals", "Cute Pets"]},
    "Science & Technology": {"tags": ["Science", "Technology", "Tech", "Gadgets", "Review", "Innovation", "Engineering"]},
    "Sports": {"tags": ["Sports", "Football", "Basketball", "Soccer", "Baseball", "Workout", "Highlights"]},
    "Travel & Events": {"tags": ["Travel", "Vacation", "Trip", "Adventure", "Explore", "Event", "Tourism"]},
}


def ensure_categories_file():
    """Write categories.json on first run (one category per line, easy to edit)."""
    if CATEGORIES_PATH.exists():
        return
    lines = ["{", f"  \"_help\": {json.dumps(CATEGORIES_HELP, ensure_ascii=False)},"]
    items = list(DEFAULT_CATEGORY_DATA.items())
    for i, (name, info) in enumerate(items):
        comma = "," if i < len(items) - 1 else ""
        lines.append(f"  {json.dumps(name, ensure_ascii=False)}: {json.dumps(info, ensure_ascii=False)}{comma}")
    lines.append("}")
    try:
        CATEGORIES_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass


def load_categories():
    """Returns ({name: {"youtube": real YouTube category, "tags": [...]}}, [problem messages])."""
    ensure_categories_file()
    problems = []
    try:
        raw = json.loads(CATEGORIES_PATH.read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict):
            raise ValueError("the file must hold one { ... } object")
    except Exception as e:  # noqa: BLE001
        problems.append(f"categories.json could not be read ({e}). Using the built-in list.")
        raw = DEFAULT_CATEGORY_DATA
    cats = {}
    for name, info in raw.items():
        if name.startswith("_") or not isinstance(info, dict):
            continue
        yt = info.get("youtube_category", name)
        if yt not in YT_CATEGORIES:
            problems.append(f'categories.json: "{name}" uses unknown youtube_category "{yt}" '
                            f"- posting it as {DEFAULT_YT_CATEGORY}.")
            yt = DEFAULT_YT_CATEGORY
        tags = info.get("tags", [])
        if isinstance(tags, str):
            tags = tags.split(",")
        cats[name] = {"youtube": yt, "tags": [str(t).strip() for t in tags if str(t).strip()]}
    if not cats:
        problems.append("categories.json has no categories. Using the built-in list.")
        cats = {n: {"youtube": n, "tags": list(i["tags"])} for n, i in DEFAULT_CATEGORY_DATA.items()
                if "youtube_category" not in i}
    return dict(sorted(cats.items(), key=lambda kv: kv[0].lower())), problems


def default_tags():
    return [t.strip() for t in env("YOUTUBE_DEFAULT_TAGS").split(",") if t.strip()]


def merge_tags(*lists):
    """Join tag lists in order, dropping repeats (ignoring upper/lower case)."""
    seen, out = set(), []
    for lst in lists:
        for t in lst:
            if t.lower() not in seen:
                seen.add(t.lower())
                out.append(t)
    return out


# --------------------------------------------------------------------------
# YouTube tags. YouTube's own help says tags play a minimal role in discovery (they mainly
# help when a topic is commonly misspelled) and that the title, thumbnail and description
# matter more. So the goal here: tags that are relevant, in a sensible order, and ALWAYS
# inside YouTube's real 500-character limit (so an upload is never rejected over tags).
# --------------------------------------------------------------------------
TAG_LIMIT = 500
TAG_STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "these", "those", "are", "was", "were",
    "but", "not", "you", "your", "our", "its", "his", "her", "they", "them", "then", "than",
    "into", "out", "over", "just", "how", "what", "why", "when", "who", "all", "can", "has",
    "had", "have", "got", "get", "one", "very", "too", "vs",
}


def tags_api_length(tags):
    """How YouTube counts the list: every letter, 1 for each comma between tags, and 2 more
    for the quote marks it puts around any tag that contains a space."""
    if not tags:
        return 0
    return sum(len(t) + (2 if " " in t else 0) for t in tags) + len(tags) - 1


def parse_tags(text):
    """'a, #B ,a,,c d' -> ['a', 'B', 'c d']  (cleaned, no repeats, order kept)."""
    seen, out = set(), []
    for raw in re.split(r"[,\n]", text or ""):
        t = " ".join(raw.replace("#", " ").replace("<", " ").replace(">", " ").split())
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out


def fit_tag_list(tags, limit=TAG_LIMIT):
    """Keep tags, in order, while the list still fits. Returns (kept, left_out)."""
    kept, left_out = [], []
    for t in tags:
        if tags_api_length(kept + [t]) <= limit:
            kept.append(t)
        else:
            left_out.append(t)
    return kept, left_out


def _clean_title(title):
    return " ".join(re.sub(r"[^\w\s'&-]", " ", title or "").split())


def significant_words(title):
    return [w for w in _clean_title(title).split() if len(w) >= 3 and w.lower() not in TAG_STOPWORDS]


def title_tags(title):
    """Tags taken from the title: the title itself (or its first main words when it is long),
    then its main words."""
    clean = _clean_title(title)
    words = significant_words(clean)
    if not words:
        return []
    phrase = clean
    if len(clean) > 40:
        phrase = ""
        for w in words[:4]:
            if len(f"{phrase} {w}".strip()) > 40:
                break
            phrase = f"{phrase} {w}".strip()
    tags = [phrase] if " " in phrase else []
    return merge_tags(tags + words[:4])


def build_tags(title, defaults, category, own=(), suggestions=(), limit=TAG_LIMIT):
    """Priority order (what is left out first when space runs short is at the end):
    title words, tags you typed yourself, your default channel tags, YouTube search
    suggestions, then the category's tags. Returns (kept, left_out)."""
    return fit_tag_list(merge_tags(title_tags(title), list(own), defaults, suggestions, category), limit)


def seo_queries(title):
    """What to ask YouTube's search suggestions about: the title, and its first main words."""
    clean = _clean_title(title)
    words = significant_words(clean)
    queries = [clean[:60].rstrip()]
    if len(words) >= 2:
        queries.append(" ".join(words[:3]))
    return merge_tags([q for q in queries if q])


def youtube_suggestions(query, timeout=8):
    """The popular searches YouTube offers while you type (its autocomplete). This is an
    unofficial, key-free address, so it can change or fail - callers must cope with that."""
    r = requests.get("https://suggestqueries.google.com/complete/search",
                     params={"client": "firefox", "ds": "yt", "q": query}, timeout=timeout)
    data = json.loads(r.content.decode("utf-8", errors="replace"))
    if len(data) < 2:
        return []
    return [s.strip() for s in data[1] if isinstance(s, str) and s.strip()]


# "Link line" options. The wording is here; the links come from the env file
# (YouTube_Description_LINK and Other_Description_LINK).
YT_LINK_LINES = [
    "For my vods, you can find them here:",
    "Catch my full vods here:",
    "Want to watch the full streams? My vods are here:",
    "Missed the stream? Watch the vods here:",
    "All of my vods live here:",
    "Looking for the full vod? You can find it here:",
    "Watch the full stream vods on my main channel:",
    "More of my streams and vods can be found here:",
    "Full-length vods are on my main channel:",
    "Don't miss the full stream, my vods are here:",
]

OTHER_LINK_LINES = [  # TikTok and Instagram / Facebook
    "For my Vods & Live Stream Channels, Check them out here:",
    "Vods & Live Stream Channels, Check them out here:",
    "Check the link for Live Stream & Vod Channels:",
    "Watch me live and catch the vods here:",
    "Live Stream & Vod Channels, find them all here:",
    "Want more? My Live Streams & Vods are here:",
    "Catch my Live Streams & Vods here:",
    "Find my Live Stream & Vod Channels here:",
    "Missed it live? Vods & Live Stream Channels here:",
    "All my Live Stream & Vod Channels are right here:",
]

TEST_TEXT = {
    "yt_title": "SocialPost test upload",
    "yt_desc": "Test upload from SocialPost. Safe to delete.",
    "tt_desc": "SocialPost test #test",
    "ig_desc": "SocialPost test #test",
}

LIMITS = {
    "yt_title": 100,
    "yt_desc": 5000,
    "yt_tags": 500,
    "tt_desc": 3900,
    "ig_desc": 2100,
}


def env(name, default=""):
    return os.getenv(name, default).strip()


def graph_ver():
    return env("GRAPH_API_VERSION", "v26.0")


def fb_token():
    return env("FACEBOOK_PAGE_TOKEN") or env("INSTAGRAM_ACCESS_TOKEN")


def platform_status():
    """{platform: (ready, [env names YOU still have to add])}. ready = it can post right now.
    ready False with an empty list = the keys are there and the login is still to come
    (SocialPost does that by itself)."""
    def empty(*names):
        return [n for n in names if not env(n)]

    # YouTube: client id + secret (or a saved login, youtube_token.json).
    yt_missing = empty("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET")
    yt_ok = not yt_missing or (BASE_DIR / "youtube_token.json").exists()
    # TikTok: an access token, or a refresh token together with the app key + secret.
    tt_ok = bool(env("TIKTOK_ACCESS_TOKEN")) or not empty(
        "TIKTOK_CLIENT_KEY", "TIKTOK_CLIENT_SECRET", "TIKTOK_REFRESH_TOKEN")
    tt_missing = [] if tt_ok else empty("TIKTOK_CLIENT_KEY", "TIKTOK_CLIENT_SECRET")
    # Instagram / Facebook: the Instagram login (Facebook rides along when its Page id is set).
    ig_ok = not empty("INSTAGRAM_ACCESS_TOKEN", "INSTAGRAM_USER_ID")
    ig_missing = [] if ig_ok else empty("FACEBOOK_APP_ID", "FACEBOOK_APP_SECRET")
    return {"yt": (yt_ok, [] if yt_ok else yt_missing), "tt": (tt_ok, tt_missing), "ig": (ig_ok, ig_missing)}


# --------------------------------------------------------------------------
# File helpers
# --------------------------------------------------------------------------
def find_ffmpeg():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001
        return shutil.which("ffmpeg")


def create_test_video_if_first_run():
    """On first boot, copy Test_Video.mp4 into 'to be posted'. It is looked for
    next to the program (and inside the .exe if it was built with it). If it is
    not found, a short test video is generated when ffmpeg is available;
    otherwise there is simply no test video.
    Returns an error message string, or None if all is fine."""
    if FIRST_RUN_FLAG.exists():
        return None
    ensure_folders()
    target = TO_POST_DIR / TEST_VIDEO_NAME
    source = next((p for p in (BASE_DIR / TEST_VIDEO_NAME, RESOURCE_DIR / TEST_VIDEO_NAME)
                   if p.exists()), None)
    if not target.exists() and source:
        try:
            shutil.copy2(source, target)  # copy, so the original stays for later
        except Exception as e:  # noqa: BLE001
            return f"Could not copy the test video: {e}"
    if not target.exists():
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            return None  # no test video available; nothing to warn about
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


def move_to_posted(path):
    """Move ONLY this one file into the posted folder (never overwrites)."""
    ensure_folders()
    src = Path(path)
    dest = POSTED_DIR / src.name
    n = 1
    while dest.exists():
        dest = POSTED_DIR / f"{src.stem}_{n}{src.suffix}"
        n += 1
    shutil.move(str(src), str(dest))
    return dest


def open_in_editor(path):
    if sys.platform.startswith("win"):
        subprocess.Popen(["notepad.exe", str(path)])
    elif sys.platform == "darwin":
        subprocess.run(["open", "-t", str(path)], check=False)
    else:
        subprocess.run(["xdg-open", str(path)], check=False)


def open_folder(path):
    if sys.platform.startswith("win"):
        os.startfile(path)  # noqa: S606
    elif sys.platform == "darwin":
        subprocess.run(["open", str(path)], check=False)
    else:
        subprocess.run(["xdg-open", str(path)], check=False)


# --------------------------------------------------------------------------
# VIDEO uploaders. Each takes (path, data, log) and raises on failure.
# --------------------------------------------------------------------------
YT_SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]


def youtube_credentials(log, interactive=True, force=False):
    """The YouTube login: the saved one (renewed if needed). If there is none that works and
    interactive=True, the browser opens to log in. interactive=False returns None when there is
    no saved login, and lets Google's RefreshError through when the saved login was refused.
    force=True always logs in again."""
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    token_file = BASE_DIR / "youtube_token.json"
    creds = None
    if token_file.exists() and not force:
        creds = Credentials.from_authorized_user_file(str(token_file), YT_SCOPES)
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            token_file.write_text(creds.to_json())
            return creds
        except RefreshError:
            if not interactive:
                raise
            log("YouTube: Google no longer accepts the saved login - logging in again...")
    if not interactive:
        return None
    client_id, client_secret = env("YOUTUBE_CLIENT_ID"), env("YOUTUBE_CLIENT_SECRET")
    if not (client_id and client_secret):
        raise RuntimeError("YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET missing in socialpost.env")
    flow = InstalledAppFlow.from_client_config(
        {"installed": {"client_id": client_id, "client_secret": client_secret,
                       "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                       "token_uri": "https://oauth2.googleapis.com/token",
                       "redirect_uris": ["http://localhost"]}},
        YT_SCOPES)
    log("YouTube: opening your browser to log in...")
    try:
        creds = flow.run_local_server(port=0, timeout_seconds=300)
    except TypeError:   # an older google-auth-oauthlib has no timeout option
        creds = flow.run_local_server(port=0)
    token_file.write_text(creds.to_json())
    return creds


def _upload_youtube_video(video_path, data, log):
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    creds = youtube_credentials(log)
    youtube = build("youtube", "v3", credentials=creds)
    tags, left_out = fit_tag_list(parse_tags(data["yt_tags"]))  # never over YouTube's real limit
    if left_out:
        log("YouTube: no room for these tags, left out: " + ", ".join(left_out[:5]))
    body = {
        "snippet": {
            "title": data["yt_title"],
            "description": data["yt_desc"],
            "tags": tags,
            "categoryId": data.get("yt_category_id", "22"),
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
    return youtube, response["id"]


THUMB_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}
THUMB_TYPES = [("Images", " ".join(f"*{e}" for e in sorted(THUMB_IMAGE_EXTS))), ("All files", "*.*")]
THUMB_MAX_BYTES = 2 * 1024 * 1024  # YouTube accepts JPEG/PNG up to 2 MB


def prepare_thumbnail(path, log):
    """YouTube takes a JPEG or PNG up to 2 MB. Anything else is converted or shrunk with
    Pillow. Returns (file to upload, is_temporary_copy)."""
    p = Path(path)
    if not p.is_file():
        raise RuntimeError(f"Thumbnail file not found: {p}")
    if p.suffix.lower() in (".jpg", ".jpeg", ".png") and p.stat().st_size <= THUMB_MAX_BYTES:
        return str(p), False
    if Image is None:
        raise RuntimeError("The thumbnail must be a JPEG or PNG under 2 MB. Install Pillow "
                           "(pip install pillow) so it can be converted automatically.")
    base = Image.open(p).convert("RGB")
    tmp = Path(tempfile.gettempdir()) / f"socialpost_thumb_{p.stem}.jpg"
    for box in ((1920, 1080), (1280, 720)):      # only ever makes the picture smaller
        img = base.copy()
        img.thumbnail(box)
        for quality in (92, 85, 75, 65):
            img.save(tmp, "JPEG", quality=quality)
            if tmp.stat().st_size <= THUMB_MAX_BYTES:
                log(f"Thumbnail: converted {p.name} to a JPEG under 2 MB.")
                return str(tmp), True
    tmp.unlink(missing_ok=True)
    raise RuntimeError("Could not shrink the thumbnail under 2 MB.")


def set_youtube_thumbnail(youtube, video_id, thumb_path, log):
    """The video is already up by now, so a thumbnail problem is only a warning."""
    from googleapiclient.http import MediaFileUpload
    mime = "image/png" if Path(thumb_path).suffix.lower() == ".png" else "image/jpeg"
    try:
        youtube.thumbnails().set(
            videoId=video_id, media_body=MediaFileUpload(thumb_path, mimetype=mime)).execute()
        log("YouTube: thumbnail set")
    except Exception as e:  # noqa: BLE001
        why = str(getattr(e, "reason", None) or e).rstrip(".")
        hint = ""
        if getattr(getattr(e, "resp", None), "status", None) == 403:
            hint = " Your channel may need to be verified for custom thumbnails (youtube.com/verify)."
        log(f"YouTube: video is up, but the thumbnail was NOT set - {why}.{hint} "
            "You can add it in YouTube Studio.")


def upload_youtube(video_path, data, log):
    thumb, temp = None, False
    if data.get("yt_thumbnail"):
        thumb, temp = prepare_thumbnail(data["yt_thumbnail"], log)  # fail early, before the upload
    try:
        youtube, video_id = _upload_youtube_video(video_path, data, log)
        if thumb:
            set_youtube_thumbnail(youtube, video_id, thumb, log)
    finally:
        if temp and thumb:
            Path(thumb).unlink(missing_ok=True)


def tiktok_refresh():
    """Ask TikTok for a fresh access token with the saved refresh token. Returns TikTok's reply
    (it has access_token, refresh_expires_in, ...) or None when the login is refused or there
    is nothing to refresh. Network problems raise."""
    refresh = env("TIKTOK_REFRESH_TOKEN")
    key, secret = env("TIKTOK_CLIENT_KEY"), env("TIKTOK_CLIENT_SECRET")
    if not (refresh and key and secret):
        return None
    j = requests.post(
        "https://open.tiktokapis.com/v2/oauth/token/",
        data={"client_key": key, "client_secret": secret,
              "grant_type": "refresh_token", "refresh_token": refresh},
        timeout=30,
    ).json()
    if "access_token" not in j:
        return None
    _save_env("TIKTOK_ACCESS_TOKEN", j["access_token"])
    if j.get("refresh_token"):
        _save_env("TIKTOK_REFRESH_TOKEN", j["refresh_token"])
    return j


def _tiktok_refresh_token():
    j = tiktok_refresh()
    return j["access_token"] if j else None


def upload_tiktok(video_path, data, log):
    token = _tiktok_refresh_token() or env("TIKTOK_ACCESS_TOKEN")
    if not token:
        raise RuntimeError("TIKTOK_ACCESS_TOKEN missing in socialpost.env - press 'Recheck logins'")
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

    init = requests.post(
        "https://open.tiktokapis.com/v2/post/publish/video/init/",
        headers=headers,
        json={
            "post_info": {
                "title": data["tt_desc"],
                "privacy_level": "SELF_ONLY" if data.get("tt_private") else "PUBLIC_TO_EVERYONE",
                "disable_duet": False,
                "disable_comment": False,
                "disable_stitch": False,
            },
            "source_info": {
                "source": "FILE_UPLOAD",
                "video_size": size,
                "chunk_size": chunk,
                "total_chunk_count": total,
            },
        },
        timeout=60,
    ).json()
    err = init.get("error", {})
    if err.get("code", "ok") != "ok":
        if err.get("code") == "unaudited_client_can_only_post_to_private_accounts":
            raise RuntimeError(
                "TikTok has not approved this app for public posts yet, so it only "
                "accepts private posts. Tick 'Private' in the TikTok section until "
                "TikTok approves the app."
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
        if status == "FAILED":
            raise RuntimeError(f"TikTok failed: {st['data'].get('fail_reason')}")
        time.sleep(5)
    log("TikTok: upload sent, still processing (check the app)")


def upload_instagram(video_path, data, log):
    token = env("INSTAGRAM_ACCESS_TOKEN")
    user_id = env("INSTAGRAM_USER_ID")
    ver = graph_ver()
    if not (token and user_id):
        raise RuntimeError("INSTAGRAM_ACCESS_TOKEN / INSTAGRAM_USER_ID missing in socialpost.env")

    media_type = data.get("ig_type", "REELS")
    fields = {
        "media_type": media_type,
        "upload_type": "resumable",
        "access_token": token,
    }
    if media_type == "REELS":  # stories cannot have a caption
        fields["caption"] = data["ig_desc"]
    r = requests.post(
        f"https://graph.facebook.com/{ver}/{user_id}/media",
        data=fields,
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


def upload_facebook(video_path, data, log):
    """Post the video to the Facebook Page as a Reel or a Story."""
    token = fb_token()
    page_id = env("FACEBOOK_PAGE_ID")
    ver = graph_ver()
    if not (token and page_id):
        raise RuntimeError(
            "FACEBOOK_PAGE_ID missing in socialpost.env - press 'Recheck logins'")

    story = data.get("ig_type") == "STORIES"
    edge = "video_stories" if story else "video_reels"
    kind = "story" if story else "reel"
    base = f"https://graph.facebook.com/{ver}/{page_id}/{edge}"

    start = requests.post(
        base, json={"upload_phase": "start", "access_token": token}, timeout=60).json()
    if "video_id" not in start or "upload_url" not in start:
        raise RuntimeError(f"Facebook {kind} start failed: {start}")
    video_id, upload_url = start["video_id"], start["upload_url"]

    size = os.path.getsize(video_path)
    with open(video_path, "rb") as f:
        up = requests.post(
            upload_url,
            headers={"Authorization": f"OAuth {token}", "offset": "0", "file_size": str(size)},
            data=f,
            timeout=1800,
        )
    if up.status_code != 200:
        raise RuntimeError(f"Facebook {kind} upload failed: {up.text}")
    log(f"Facebook {kind}: uploaded, publishing...")

    params = {"video_id": video_id, "upload_phase": "finish", "access_token": token}
    if not story:
        params["video_state"] = "PUBLISHED"
        params["description"] = data["ig_desc"]
    fin = requests.post(base, data=params, timeout=120).json()
    if not fin.get("success"):
        raise RuntimeError(f"Facebook {kind} publish failed: {fin}")

    for _ in range(60):
        st = requests.get(
            f"https://graph.facebook.com/{ver}/{video_id}",
            params={"fields": "status", "access_token": token},
            timeout=30,
        ).json()
        status = st.get("status", {})
        vs = status.get("video_status")
        pub = status.get("publishing_phase", {}).get("status")
        if vs == "error" or pub == "error":
            raise RuntimeError(f"Facebook {kind} failed: {st}")
        if vs == "ready" or pub == "complete":
            log(f"Facebook {kind}: done")
            return
        time.sleep(5)
    log(f"Facebook {kind}: sent, still processing (check your Page)")


# --------------------------------------------------------------------------
# IMAGE uploaders (Instagram Story + Facebook Page Story)
# --------------------------------------------------------------------------
def prepare_image(path, log):
    """Instagram only accepts JPEG. Convert anything else. Returns (path, is_temp)."""
    p = Path(path)
    if p.suffix.lower() in (".jpg", ".jpeg"):
        return str(p), False
    if Image is None:
        raise RuntimeError("This image is not a JPEG. Install Pillow (pip install pillow) "
                           "so it can be converted automatically, or pick a .jpg file.")
    img = Image.open(p).convert("RGB")
    tmp = Path(tempfile.gettempdir()) / f"socialpost_{p.stem}.jpg"
    img.save(tmp, "JPEG", quality=95)
    log(f"Converted {p.name} to JPEG.")
    return str(tmp), True


def upload_unpublished_photo(image_path):
    """Upload the file to the Facebook Page as an unpublished photo (not visible
    on the Page). Both stories are built from it. Returns the photo id."""
    page_id, token, ver = env("FACEBOOK_PAGE_ID"), fb_token(), graph_ver()
    if not (page_id and token):
        raise RuntimeError("FACEBOOK_PAGE_ID / token missing in socialpost.env "
                           "- press 'Recheck logins'")
    with open(image_path, "rb") as f:
        r = requests.post(
            f"https://graph.facebook.com/{ver}/{page_id}/photos",
            data={"published": "false", "access_token": token},
            files={"source": f},
            timeout=300,
        ).json()
    if "id" not in r:
        raise RuntimeError(f"Image upload failed: {r}")
    return r["id"]


def photo_public_url(photo_id):
    """Instagram needs a public image URL; Facebook gives us one for the upload."""
    r = requests.get(
        f"https://graph.facebook.com/{graph_ver()}/{photo_id}",
        params={"fields": "images", "access_token": fb_token()}, timeout=30,
    ).json()
    images = r.get("images")
    if not images:
        raise RuntimeError(f"Could not get a public image URL: {r}")
    return images[0]["source"]


class ImageShare:
    """Converts + uploads the image once; the Facebook and Instagram stories both use it."""

    def __init__(self, path, log):
        self.path, self.log = path, log
        self._photo_id = None
        self._temp = None
        self._lock = threading.Lock()

    def photo_id(self):
        with self._lock:
            if self._photo_id is None:
                self.log(f"Preparing {Path(self.path).name}...")
                jpeg, is_temp = prepare_image(self.path, self.log)
                self._temp = jpeg if is_temp else None
                self.log("Uploading image...")
                self._photo_id = upload_unpublished_photo(jpeg)
            return self._photo_id

    def cleanup(self):
        if self._temp:
            Path(self._temp).unlink(missing_ok=True)


def upload_facebook_image_story(_path, data, log):
    photo_id = data["image_share"].photo_id()
    page_id, ver = env("FACEBOOK_PAGE_ID"), graph_ver()
    r = requests.post(
        f"https://graph.facebook.com/{ver}/{page_id}/photo_stories",
        data={"photo_id": photo_id, "access_token": fb_token()},
        timeout=120,
    ).json()
    if not r.get("success"):
        raise RuntimeError(f"Facebook story failed: {r}")
    log("Facebook story: done")


def upload_instagram_image_story(_path, data, log):
    token, user_id, ver = env("INSTAGRAM_ACCESS_TOKEN"), env("INSTAGRAM_USER_ID"), graph_ver()
    if not (token and user_id):
        raise RuntimeError("INSTAGRAM_ACCESS_TOKEN / INSTAGRAM_USER_ID missing in socialpost.env")
    image_url = photo_public_url(data["image_share"].photo_id())
    r = requests.post(
        f"https://graph.facebook.com/{ver}/{user_id}/media",
        data={"media_type": "STORIES", "image_url": image_url, "access_token": token},
        timeout=60,
    ).json()
    if "id" not in r:
        raise RuntimeError(f"Instagram container failed: {r}")
    container = r["id"]

    for _ in range(60):
        st = requests.get(
            f"https://graph.facebook.com/{ver}/{container}",
            params={"fields": "status_code", "access_token": token}, timeout=30,
        ).json()
        code = st.get("status_code")
        if code == "FINISHED":
            break
        if code in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram processing failed: {st}")
        time.sleep(2)
    else:
        raise RuntimeError("Instagram processing timed out")

    pub = requests.post(
        f"https://graph.facebook.com/{ver}/{user_id}/media_publish",
        data={"creation_id": container, "access_token": token}, timeout=60,
    ).json()
    if "id" not in pub:
        raise RuntimeError(f"Instagram publish failed: {pub}")
    log("Instagram story: done")


# --------------------------------------------------------------------------
# Login status checks -> (level, short text, log detail)
# --------------------------------------------------------------------------
LOGIN_EXPIRES = None        # when the Instagram/Facebook login ends (None = unknown, or never)
RENEW_WITHIN_DAYS = 14      # try to renew the login when this few days are left
_last_renew_try = 0.0


def _save_env(key, value):
    ENV_PATH.touch(exist_ok=True)
    set_key(str(ENV_PATH), key, value, quote_mode="never")
    os.environ[key] = value


def days_until(when):
    """Whole days from now, rounded up (so 41.9 days shows as 42)."""
    return max(0, math.ceil((when - datetime.now()).total_seconds() / 86400))


def _days_text(days):
    return f"{days} day{'s' if days != 1 else ''}"


def token_info(token):
    """What Meta says about a token: {'valid': bool, 'expires': datetime or None (= never)}.
    Needs FACEBOOK_APP_ID + FACEBOOK_APP_SECRET (the login saves them), else None."""
    app_id, secret = env("FACEBOOK_APP_ID"), env("FACEBOOK_APP_SECRET")
    if not (app_id and secret and token):
        return None
    j = requests.get(f"https://graph.facebook.com/{graph_ver()}/debug_token",
                     params={"input_token": token, "access_token": f"{app_id}|{secret}"},
                     timeout=20).json()
    d = j.get("data")
    if not d:
        return None
    exp = d.get("expires_at") or 0
    return {"valid": bool(d.get("is_valid")), "expires": datetime.fromtimestamp(exp) if exp else None}


def try_renew_login(log):
    """Ask Meta for a fresh token without any login. Meta documents no way to extend a
    Facebook login that way, so it only counts as a success when the new token really ends
    later than the old one. Returns 'renewed', 'same', 'error', or None (skipped)."""
    global _last_renew_try
    app_id, secret, token = env("FACEBOOK_APP_ID"), env("FACEBOOK_APP_SECRET"), env("INSTAGRAM_ACCESS_TOKEN")
    if not (app_id and secret and token):
        return None
    if time.time() - _last_renew_try < 6 * 3600:  # at most one try every 6 hours
        return None
    _last_renew_try = time.time()
    try:
        before = token_info(token)
        r = requests.get(f"https://graph.facebook.com/{graph_ver()}/oauth/access_token",
                         params={"grant_type": "fb_exchange_token", "client_id": app_id,
                                 "client_secret": secret, "fb_exchange_token": token},
                         timeout=30).json()
        new = r.get("access_token")
        if not new:
            log(f"Login renewal: Meta said no - {r.get('error', {}).get('message', r)}")
            return "error"
        after = token_info(new)
        if (before and after and before["expires"] and after["expires"]
                and after["expires"] > before["expires"] + timedelta(days=1)):
            _save_env("INSTAGRAM_ACCESS_TOKEN", new)
            # the Facebook Page token is made from the user token, so renew it as well
            pages = requests.get(f"https://graph.facebook.com/{graph_ver()}/me/accounts",
                                 params={"access_token": new, "fields": "id,access_token", "limit": 100},
                                 timeout=30).json().get("data", [])
            for pg in pages:
                if pg.get("id") == env("FACEBOOK_PAGE_ID") and pg.get("access_token"):
                    _save_env("FACEBOOK_PAGE_TOKEN", pg["access_token"])
            log("Login renewal: the Instagram/Facebook login was renewed automatically "
                f"and now lasts until {after['expires'].strftime('%d/%m/%Y')}.")
            return "renewed"
        until = before["expires"].strftime("%d/%m/%Y") if before and before["expires"] else "soon"
        log(f"Login renewal: Meta did not extend the login (it still ends {until}). "
            "SocialPost will open a browser login a week before that.")
        return "same"
    except Exception as e:  # noqa: BLE001
        log(f"Login renewal failed: {e}")
        return "error"


def check_instagram():
    global LOGIN_EXPIRES
    LOGIN_EXPIRES = None
    token, uid = env("INSTAGRAM_ACCESS_TOKEN"), env("INSTAGRAM_USER_ID")
    if not (token and uid):
        return ("bad", "Keys missing", "Instagram: INSTAGRAM_ACCESS_TOKEN / INSTAGRAM_USER_ID are empty.")
    try:
        j = requests.get(f"https://graph.facebook.com/{graph_ver()}/{uid}",
                         params={"fields": "username", "access_token": token}, timeout=20).json()
    except requests.RequestException:
        return ("warn", "Could not check", "Instagram: could not reach Meta (offline?).")
    err = j.get("error")
    if err:
        if err.get("code") == 190:
            return ("bad", "Login expired", "Instagram: the login expired.")
        return ("bad", "Instagram error", f"Instagram: {err.get('message', 'unknown error')}")
    try:
        info = token_info(token)
    except Exception:  # noqa: BLE001
        info = None
    if info and info["expires"]:
        LOGIN_EXPIRES = info["expires"]
        days = days_until(info["expires"])
        until = info["expires"].strftime("%d/%m/%Y")
        if days <= 2:
            return ("bad", f"Ends in {_days_text(max(days, 0))}",
                    f"Instagram/Facebook login ends {until}.")
        if days <= RENEW_WITHIN_DAYS:
            return ("warn", f"{_days_text(days)} left", f"Instagram/Facebook login ends {until}.")
        return ("ok", f"Logged in - {_days_text(days)} left", "")
    return ("ok", "Logged in", "")


def check_facebook():
    page_id, token = env("FACEBOOK_PAGE_ID"), fb_token()
    if not (page_id and token):
        return ("bad", "Keys missing", "Facebook: FACEBOOK_PAGE_ID is empty.")
    try:
        j = requests.get(f"https://graph.facebook.com/{graph_ver()}/{page_id}",
                         params={"fields": "name", "access_token": token}, timeout=20).json()
    except requests.RequestException:
        return ("warn", "Could not check", "Facebook: could not reach Meta (offline?).")
    err = j.get("error")
    if err:
        if err.get("code") == 190:
            return ("bad", "Login expired", "Facebook: the login expired.")
        return ("warn", "Facebook problem", f"Facebook: {err.get('message', 'unknown error')}")
    return ("ok", "Logged in", "")


# --------------------------------------------------------------------------
# Meta (Facebook + Instagram) login - first set-up and renewal in one. It opens your
# browser, catches the answer on http://localhost:8765/ and saves the tokens in the env file.
# In your Meta app (developers.facebook.com) the "Facebook Login" product must be added and
# http://localhost:8765/ listed under Valid OAuth Redirect URIs.
# --------------------------------------------------------------------------
META_PORT = 8765
META_REDIRECT = f"http://localhost:{META_PORT}/"
META_SCOPES = [
    "instagram_basic", "instagram_content_publish", "pages_show_list",
    "pages_read_engagement", "pages_manage_posts", "business_management",
]


def meta_get(path, **params):
    r = requests.get(f"https://graph.facebook.com/{graph_ver()}/{path}", params=params, timeout=30).json()
    if "error" in r:
        raise RuntimeError(r["error"].get("message", str(r["error"])))
    return r


def oauth_wait_for_code(auth_url, state, log, port, service, timeout=300):
    """Open a login page in the browser and catch the answer on http://localhost:<port>/ ."""
    result = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            q = parse_qs(urlparse(self.path).query)
            result.update({k: v[0] for k, v in q.items()})
            ok = "code" in result and result.get("state") == state
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                ("<html><body style='font-family:Tahoma;padding:40px'>"
                 + ("<h2>Logged in.</h2><p>You can close this tab and go back to SocialPost.</p>"
                    if ok else "<h2>Login failed.</h2><p>Go back to SocialPost for details.</p>")
                 + "</body></html>").encode())

        def log_message(self, *_):
            pass

    try:
        server = HTTPServer(("localhost", port), Handler)
    except OSError as e:
        raise RuntimeError(f"Could not listen on port {port} ({e}). Is another login still open, "
                           "or another program using that port?")
    server.timeout = 1
    log(f"Opening {service} in your browser - approve the login there...")
    webbrowser.open(auth_url)
    deadline = time.time() + timeout
    try:
        while not result and time.time() < deadline:   # a stray request (no answer in it) is ignored
            server.handle_request()
    finally:
        server.server_close()
    if "error" in result:
        raise RuntimeError(f"Login was cancelled or denied: {result.get('error_description', result['error'])}")
    if result.get("state") != state or "code" not in result:
        raise RuntimeError("Login timed out or the answer did not match. Try again.")
    return result["code"]


def meta_wait_for_code(auth_url, state, log, timeout=300):
    return oauth_wait_for_code(auth_url, state, log, META_PORT, "Facebook", timeout)


def run_meta_login(app_id, secret, get_code, choose_page, log):
    """The whole login. get_code(auth_url, state) -> the code from Facebook;
    choose_page(list of pages) -> the page to use (only asked when it can't be worked out).
    Saves INSTAGRAM_ACCESS_TOKEN, INSTAGRAM_USER_ID, FACEBOOK_PAGE_ID, FACEBOOK_PAGE_TOKEN."""
    state = secrets.token_urlsafe(16)
    auth_url = f"https://www.facebook.com/{graph_ver()}/dialog/oauth?" + urlencode({
        "client_id": app_id, "redirect_uri": META_REDIRECT, "scope": ",".join(META_SCOPES),
        "response_type": "code", "state": state})
    code = get_code(auth_url, state)

    # code -> short-lived token -> long-lived token (about 60 days)
    short = meta_get("oauth/access_token", client_id=app_id, client_secret=secret,
                     redirect_uri=META_REDIRECT, code=code)["access_token"]
    long_token = meta_get("oauth/access_token", grant_type="fb_exchange_token", client_id=app_id,
                          client_secret=secret, fb_exchange_token=short)["access_token"]
    log("Instagram / Facebook: got a long-lived login token.")

    pages = meta_get("me/accounts", access_token=long_token, limit=100,
                     fields="id,name,access_token,instagram_business_account{id,username}").get("data", [])
    if not pages:
        raise RuntimeError("No Facebook Pages found for this login. Make sure you ticked your Page "
                           "in the login dialog and that you are an admin of it.")
    linked = [p for p in pages if p.get("instagram_business_account")]
    if not linked:
        raise RuntimeError(f"None of your Pages ({', '.join(p['name'] for p in pages)}) has an Instagram "
                           "professional account linked. Link it in Instagram: Settings > Account type "
                           "and tools, or in the Page's Linked accounts settings.")
    saved = env("FACEBOOK_PAGE_ID")   # the Page used last time is reused without asking
    page = (linked[0] if len(linked) == 1
            else next((p for p in linked if p["id"] == saved), None) or choose_page(linked))
    ig = page["instagram_business_account"]

    _save_env("INSTAGRAM_ACCESS_TOKEN", long_token)
    _save_env("INSTAGRAM_USER_ID", ig["id"])
    _save_env("FACEBOOK_PAGE_ID", page["id"])
    _save_env("FACEBOOK_PAGE_TOKEN", page["access_token"])

    proof = meta_get(ig["id"], fields="username", access_token=long_token)   # the saved keys work
    return {"page": page["name"], "page_id": page["id"],
            "instagram": proof.get("username") or ig.get("username") or "?"}


# --------------------------------------------------------------------------
# TikTok login - first set-up and renewal. In the TikTok developer portal the Desktop
# Redirect URI must be EXACTLY  http://localhost:8080/  and your app needs the Login Kit
# and Content Posting API products.
# --------------------------------------------------------------------------
TIKTOK_PORT = 8080
TIKTOK_REDIRECT = f"http://localhost:{TIKTOK_PORT}/"
TIKTOK_SCOPES = "user.info.basic,video.upload,video.publish"


def run_tiktok_login(key, secret, get_code, log):
    """The whole TikTok login. get_code(auth_url, state) -> the code from TikTok. Saves
    TIKTOK_ACCESS_TOKEN and TIKTOK_REFRESH_TOKEN and returns {'scope': what TikTok granted}."""
    # PKCE (TikTok requires it for desktop apps). TikTok wants the challenge as HEX.
    alphabet = string.ascii_letters + string.digits + "-._~"
    verifier = "".join(secrets.choice(alphabet) for _ in range(64))
    challenge = hashlib.sha256(verifier.encode()).hexdigest()
    state = secrets.token_urlsafe(16)
    auth_url = "https://www.tiktok.com/v2/auth/authorize/?" + urlencode({
        "client_key": key, "scope": TIKTOK_SCOPES, "response_type": "code",
        "redirect_uri": TIKTOK_REDIRECT, "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256"})
    code = get_code(auth_url, state)
    r = requests.post(
        "https://open.tiktokapis.com/v2/oauth/token/",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data={"client_key": key, "client_secret": secret, "code": code,
              "grant_type": "authorization_code", "redirect_uri": TIKTOK_REDIRECT,
              "code_verifier": verifier},
        timeout=30).json()
    if "access_token" not in r:
        raise RuntimeError(f"TikTok refused the token request: {r.get('error_description') or r}")
    _save_env("TIKTOK_ACCESS_TOKEN", r["access_token"])
    _save_env("TIKTOK_REFRESH_TOKEN", r.get("refresh_token", ""))
    return {"scope": r.get("scope", "")}


# --------------------------------------------------------------------------
# Automatic logins. For each platform, "state" says whether it is logged in, and whether a
# (browser) login is needed right now: none saved yet, expired, or ending soon. A state is a
# dict: level (ok/warn/bad/off), text (short, for the light), detail (for the log),
# login (True = log in now) and reason (why).
# --------------------------------------------------------------------------
META_BROWSER_DAYS = 7        # browser login for Instagram/Facebook when this few days are left
TIKTOK_RELOGIN_DAYS = 14     # same for TikTok
LOGIN_RETRY_HOURS = 12       # after a login was tried, don't open the browser again for this long


def meta_state(log):
    have_keys = bool(env("FACEBOOK_APP_ID") and env("FACEBOOK_APP_SECRET"))
    if not all(env(k) for k in ("INSTAGRAM_ACCESS_TOKEN", "INSTAGRAM_USER_ID", "FACEBOOK_PAGE_ID")):
        if have_keys:
            both = {"level": "warn", "text": "Login needed"}
            return dict(both, login=True, reason="no login saved yet", fb=dict(both))
        off = {"level": "off", "text": "Keys missing"}
        return dict(off, detail="Instagram / Facebook: add FACEBOOK_APP_ID and FACEBOOK_APP_SECRET to the "
                                "env file (then 'Recheck logins') and it logs in by itself.", fb=dict(off))
    level, text, detail = check_instagram()
    fb_level, fb_text, fb_detail = check_facebook()
    st = {"level": level, "text": text, "detail": detail,
          "fb": {"level": fb_level, "text": fb_text, "detail": fb_detail}}
    if text == "Login expired" or fb_text == "Login expired":
        return dict(st, login=have_keys, reason="the saved login expired")
    if LOGIN_EXPIRES:
        if days_until(LOGIN_EXPIRES) <= RENEW_WITHIN_DAYS and try_renew_login(log) == "renewed":
            level, text, detail = check_instagram()   # look again with the renewed login
            st.update(level=level, text=text, detail=detail)
        if LOGIN_EXPIRES and have_keys and days_until(LOGIN_EXPIRES) <= META_BROWSER_DAYS:
            st.update(login=True, reason=f"the login ends in {_days_text(days_until(LOGIN_EXPIRES))}")
    return st


def tiktok_state(log):
    have_keys = bool(env("TIKTOK_CLIENT_KEY") and env("TIKTOK_CLIENT_SECRET"))
    access, refresh = env("TIKTOK_ACCESS_TOKEN"), env("TIKTOK_REFRESH_TOKEN")
    if not (access or refresh):
        if have_keys:
            return {"level": "warn", "text": "Login needed", "login": True, "reason": "no login saved yet"}
        return {"level": "off", "text": "Keys missing",
                "detail": "TikTok: add TIKTOK_CLIENT_KEY and TIKTOK_CLIENT_SECRET to the env file "
                          "(then 'Recheck logins') and it logs in by itself."}
    if not have_keys:   # cannot check or renew without the keys
        return {"level": "ok", "text": "Logged in"}
    if not refresh:     # an access token alone lasts about a day
        return {"level": "warn", "text": "Login needed", "login": True,
                "reason": "only a one-day login is saved (no refresh token)"}
    try:
        reply = tiktok_refresh()
    except requests.RequestException:
        return {"level": "warn", "text": "Could not check", "detail": "TikTok: could not reach TikTok (offline?)."}
    if reply is None:
        return {"level": "bad", "text": "Login expired", "login": True,
                "reason": "TikTok no longer accepts the saved login"}
    seconds = reply.get("refresh_expires_in")
    if seconds:
        days = max(0, math.ceil(int(seconds) / 86400))
        if days <= TIKTOK_RELOGIN_DAYS:
            return {"level": "warn", "text": f"{_days_text(days)} left", "login": True,
                    "detail": f"TikTok login ends in {_days_text(days)}.",
                    "reason": f"the login ends in {_days_text(days)}"}
        return {"level": "ok", "text": f"Logged in - {_days_text(days)} left"}
    return {"level": "ok", "text": "Logged in"}


def youtube_state(log):
    have_keys = bool(env("YOUTUBE_CLIENT_ID") and env("YOUTUBE_CLIENT_SECRET"))
    if not (BASE_DIR / "youtube_token.json").exists():
        if have_keys:
            return {"level": "warn", "text": "Login needed", "login": True, "reason": "no login saved yet"}
        return {"level": "off", "text": "Keys missing",
                "detail": "YouTube: add YOUTUBE_CLIENT_ID and YOUTUBE_CLIENT_SECRET to the env file "
                          "(then 'Recheck logins') and it logs in by itself."}
    try:
        from google.auth.exceptions import RefreshError
    except ImportError:
        return {"level": "warn", "text": "Could not check", "detail": "YouTube: the Google libraries are not installed."}
    try:
        creds = youtube_credentials(log, interactive=False)
    except RefreshError:
        if have_keys:
            return {"level": "bad", "text": "Login expired", "login": True,
                    "reason": "Google no longer accepts the saved login (it can expire after 7 days "
                              "while your Google app is in 'Testing' mode)"}
        return {"level": "bad", "text": "Login expired",
                "detail": "YouTube: the saved login expired. Add YOUTUBE_CLIENT_ID and YOUTUBE_CLIENT_SECRET to log in again."}
    except Exception as e:  # noqa: BLE001  (offline and the like)
        return {"level": "warn", "text": "Could not check", "detail": f"YouTube: {e}"}
    if creds is None:
        return {"level": "warn", "text": "Login needed", "login": have_keys, "reason": "the saved login is incomplete"}
    return {"level": "ok", "text": "Logged in"}


STATUS_COLORS = {"ok": "#2EA043", "warn": "#E6A100", "bad": "#CC0000", "wait": "#9A9A9A", "off": "#B8B8B8"}
LIGHT_NAMES = {"ig": "IG:", "fb": "FB:"}

# --------------------------------------------------------------------------
# A "post" = the file, the platforms and every text for one video or image. The same
# dict is used for Send (now) and for scheduled posts (saved in schedule.json).
# --------------------------------------------------------------------------
DATA_KEYS = ("yt_title", "yt_desc", "yt_tags", "tt_desc", "ig_desc", "yt_private",
             "yt_thumbnail", "yt_category_id", "tt_private", "ig_type")


IG_MODES = {"Post": "REELS", "Story": "STORIES", "Both": "BOTH"}   # form choice -> saved value
IG_CHOICES = {v: k for k, v in IG_MODES.items()}


def ig_fb_parts(spec):
    """What goes to Instagram and to Facebook, as [(name suffix, ig_type)]:
    a Post (published as a Reel - the API's only way to post a video to the feed), a Story,
    or both. Images are always a Story."""
    mode = spec.get("ig_type") or "REELS"
    if spec.get("kind") == "image" or mode == "STORIES":
        return [("", "STORIES")]
    if mode == "BOTH":
        return [("", "REELS"), (" story", "STORIES")]
    return [("", "REELS")]


def post_targets(spec):
    """Platform names this post goes to, in the order they are shown, e.g. 'Instagram',
    'Instagram story'. Names in spec['skip'] already went out on an earlier try, so they
    are left out."""
    names = []
    if spec["kind"] == "video":
        if spec.get("yt"):
            names.append("YouTube")
        if spec.get("tt"):
            names.append("TikTok")
    if spec.get("ig"):
        parts = ig_fb_parts(spec)
        for platform in ("Instagram", "Facebook"):
            if platform == "Facebook" and not env("FACEBOOK_PAGE_ID"):   # Facebook rides along with Instagram
                continue
            names += [platform + suffix for suffix, _kind in parts]
    skip = set(spec.get("skip", []))
    return [n for n in names if n not in skip]


def describe_post(spec):
    """One line per destination, for the confirm box."""
    story_only = ig_fb_parts(spec) == [("", "STORIES")]
    lines = []
    for pf in post_targets(spec):
        if pf == "YouTube":
            lines.append("YouTube (" + ("private" if spec.get("yt_private") else "public")
                         + f", category: {spec.get('yt_category') or DEFAULT_YT_CATEGORY}"
                         + (", custom thumbnail" if spec.get("yt_thumbnail") else "") + ")")
        elif pf == "TikTok":
            lines.append("TikTok (" + ("private" if spec.get("tt_private") else "public") + ")")
        else:
            platform = "Instagram" if pf.startswith("Instagram") else "Facebook Page"
            if pf.endswith(" story"):
                lines.append(f"{platform} story (public, no description)")
            elif story_only:
                lines.append(f"{platform} (public Story, no description)")
            else:
                lines.append(f"{platform} (public post, with description)")
    if spec.get("ig") and not env("FACEBOOK_PAGE_ID"):
        lines.append("Facebook Page: skipped (FACEBOOK_PAGE_ID not set in socialpost.env)")
    return lines


def post_title(spec):
    """Short title for lists."""
    text = (spec.get("yt_title") or spec.get("tt_desc") or spec.get("ig_desc") or "").strip()
    text = text.replace("\n", " ")
    if not text:
        return "(image)" if spec.get("kind") == "image" else ""
    return text[:60] + ("..." if len(text) > 60 else "")


def fix_media_path(spec):
    """If the program folder was moved, look for the file in 'to be posted' by its name."""
    p = Path(spec["media"])
    if not p.is_file():
        alt = TO_POST_DIR / p.name
        if alt.is_file():
            spec["media"] = str(alt)
    return Path(spec["media"])


def build_jobs(spec, log):
    """Turn a post into (data for the uploaders, jobs). Platforms listed in spec['skip']
    (already done in an earlier try) are left out. Each inner list of jobs runs one after
    the other; separate lists run side by side."""
    skip = set(spec.get("skip", []))
    is_image = spec["kind"] == "image"
    fb_ready = bool(env("FACEBOOK_PAGE_ID"))
    status = platform_status()

    def guard(key, name, fn):  # a platform that lost its keys fails with a clear message
        ok, missing = status[key]
        if ok:
            return (name, fn)

        def not_set_up(*_args):
            raise RuntimeError("not set up - add " + ", ".join(missing) + " to the env file" if missing
                               else "not logged in yet - press 'Recheck logins'")
        return (name, not_set_up)

    def as_type(fn, kind):  # run an Instagram/Facebook video uploader as a post (REELS) or a story
        return lambda path, d, log_: fn(path, dict(d, ig_type=kind), log_)

    data = {k: spec.get(k, "") for k in DATA_KEYS}
    data["yt_category_id"] = spec.get("yt_category_id") or "22"
    jobs = []
    if is_image:
        data["image_share"] = ImageShare(spec["media"], log)
        chain = []
        if spec.get("ig") and fb_ready and "Facebook" not in skip:
            chain.append(guard("ig", "Facebook", upload_facebook_image_story))
        if spec.get("ig") and "Instagram" not in skip:
            chain.append(guard("ig", "Instagram", upload_instagram_image_story))
        if chain:
            jobs.append(chain)
    else:
        if spec.get("yt") and "YouTube" not in skip:
            jobs.append([guard("yt", "YouTube", upload_youtube)])
        if spec.get("tt") and "TikTok" not in skip:
            jobs.append([guard("tt", "TikTok", upload_tiktok)])
        chain = []
        if spec.get("ig"):
            for platform, fn in (("Facebook", upload_facebook), ("Instagram", upload_instagram)):  # Facebook first
                if platform == "Facebook" and not fb_ready:
                    continue
                for suffix, kind in ig_fb_parts(spec):
                    name = platform + suffix
                    if name not in skip:
                        chain.append(guard("ig", name, as_type(fn, kind)))
        if chain:
            jobs.append(chain)
    return data, jobs


def execute_post(spec, log):
    """Send one post. Returns {'ok': [...], 'failed': {platform: reason}, 'moved': name or
    None, 'move_error': text or None}. The file moves to 'posted' only when everything
    succeeded AND it sits directly in the 'to be posted' folder."""
    media = fix_media_path(spec)
    if not media.is_file():
        raise FileNotFoundError(f"File not found: {media}")
    data, jobs = build_jobs(spec, log)
    results = {}

    def worker(chain):
        for name, fn in chain:  # a failure never stops the next one in the chain
            try:
                log(f"{name}: starting...")
                fn(str(media), data, log)
                results[name] = None
            except Exception as e:  # noqa: BLE001
                log(f"{name}: FAILED - {e}")
                results[name] = e

    threads = [threading.Thread(target=worker, args=(chain,)) for chain in jobs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    share = data.get("image_share")
    if share:
        share.cleanup()  # remove the temporary JPEG, if one was made

    result = {"ok": [n for n, e in results.items() if not e],
              "failed": {n: str(e) for n, e in results.items() if e},
              "moved": None, "move_error": None}
    if not result["failed"] and is_in_to_post(media):
        try:
            dest = move_to_posted(media)
            log(f"Moved to posted folder: {dest.name}")
            result["moved"] = dest.name
        except Exception as e:  # noqa: BLE001
            log(f"Could not move file: {e}")
            result["move_error"] = str(e)
    return result


# --------------------------------------------------------------------------
# The schedule: saved in schedule.json next to the program, so it survives closing
# and reopening SocialPost. Times are this computer's local time.
# --------------------------------------------------------------------------
SCHEDULE_PATH = BASE_DIR / "schedule.json"
LATE_MINUTES = 15                 # a post due longer ago than this asks before it is sent
WHEN_ISO = "%Y-%m-%dT%H:%M"       # how times are stored
WHEN_SHOW = "%d/%m/%Y %H:%M"      # how times are shown (20/12/2026 14:30)
SCHED_PANEL_W = 470               # width of the schedule panel on the right of the window
PLATFORM_ABBR = {"YouTube": "YT", "TikTok": "TT", "Instagram": "IG", "Instagram story": "IGs",
                 "Facebook": "FB", "Facebook story": "FBs"}


def panel_width(screen_w):
    """Width of the schedule panel: full size on a wide screen, narrower on a small one."""
    return max(340, min(SCHED_PANEL_W, screen_w - 10 - 1000 - 12))


# --------------------------------------------------------------------------
# Partly sent files: when a manual Send reaches some platforms but not all, remember which
# ones, so pressing Send again only sends to the rest (and never posts twice).
# Saved in partial_sends.json, so it also works after closing and reopening SocialPost.
# --------------------------------------------------------------------------
PARTIAL_PATH = BASE_DIR / "partial_sends.json"


class PartialSends:
    def __init__(self, path):
        self.path = Path(path)
        self.data = {}   # file path -> platforms it was already sent to
        self.load()

    @staticmethod
    def key(media):
        return os.path.normcase(os.path.abspath(str(media)))

    def load(self):
        self.data = {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
            for k, v in raw.items():
                if isinstance(v, list) and os.path.isfile(k):   # forget files that are gone
                    self.data[k] = [str(x) for x in v]
        except (OSError, ValueError, AttributeError):
            self.data = {}

    def save(self):
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass

    def get(self, media):
        return list(self.data.get(self.key(media), []))

    def set(self, media, platforms):
        if platforms:
            self.data[self.key(media)] = list(platforms)
        else:
            self.data.pop(self.key(media), None)
        self.save()

    def clear(self, media):
        self.set(media, [])


def format_when(item):
    return Schedule.when(item).strftime(WHEN_SHOW)


class Schedule:
    """Item = {id, when, status, spec, done, error, created}.
    Status: pending, running, posted, failed, missed."""

    def __init__(self, path):
        self.path = Path(path)
        self.items = []
        self.problem = ""
        self.load()

    @staticmethod
    def when(item):
        return datetime.strptime(item["when"], WHEN_ISO)

    def load(self):
        self.items, self.problem = [], ""
        if not self.path.exists():
            return
        changed = False
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
            for it in (raw.get("items", []) if isinstance(raw, dict) else raw):
                try:
                    if not (isinstance(it, dict) and isinstance(it.get("spec"), dict)):
                        continue
                    datetime.strptime(it["when"], WHEN_ISO)
                except (KeyError, ValueError, TypeError):
                    continue
                it.setdefault("id", uuid.uuid4().hex[:8])
                it.setdefault("status", "pending")
                it.setdefault("done", [])
                it.setdefault("error", "")
                it.setdefault("created", datetime.now().strftime(WHEN_ISO))
                if it["status"] == "running":   # the program was closed in the middle of a post
                    it["status"] = "failed"
                    it["error"] = ("SocialPost was closed while this was posting. "
                                   "Check your accounts before retrying.")
                    changed = True
                self.items.append(it)
        except Exception:  # noqa: BLE001
            kept = self.path.with_name(self.path.name + ".bad")
            try:
                shutil.copy2(self.path, kept)
            except OSError:
                pass
            self.items = []
            self.problem = (f"schedule.json could not be read, so the schedule is empty. "
                            f"A copy was kept as {kept.name}.")
            return
        self._sort()
        if changed:
            self.save()

    def save(self):
        """Write the file in one go (temp file + replace), so a crash can't leave half a file."""
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            tmp.write_text(json.dumps({"version": 1, "items": self.items}, indent=2,
                                      ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)
            return True
        except OSError as e:
            self.problem = f"Could not save schedule.json: {e}"
            return False

    def _sort(self):
        self.items.sort(key=lambda i: (i["when"], i.get("created", "")))

    def add(self, spec, when):
        item = {"id": uuid.uuid4().hex[:8], "when": when.strftime(WHEN_ISO), "status": "pending",
                "spec": spec, "done": [], "error": "",
                "created": datetime.now().strftime(WHEN_ISO)}
        self.items.append(item)
        self._sort()
        return item

    def find(self, item_id):
        return next((i for i in self.items if i["id"] == item_id), None)

    def remove(self, item_id):
        self.items = [i for i in self.items if i["id"] != item_id]

    def set_time(self, item_id, when):
        item = self.find(item_id)
        if item:
            item["when"] = when.strftime(WHEN_ISO)
            item["status"] = "pending"
            self._sort()
        return item

    def pending(self):
        return [i for i in self.items if i["status"] == "pending"]

    def due(self, now):
        return [i for i in self.pending() if self.when(i) <= now]

    def for_media(self, path):
        """Pending items that use this file."""
        try:
            target = Path(path).resolve()
        except OSError:
            return []
        found = []
        for i in self.pending():
            try:
                if Path(i["spec"]["media"]).resolve() == target:
                    found.append(i)
            except (OSError, KeyError):
                pass
        return found


# --------------------------------------------------------------------------
# Windows XP "Luna" look
# --------------------------------------------------------------------------
XP_BG = "#ECE9D8"          # classic beige window colour
XP_BLUE = "#0A3EA6"        # bold section titles
XP_BLUE_BRIGHT = "#245EDC"
XP_BORDER = "#7F9DB9"      # text box border
XP_GREEN = "#3A9A2D"       # "Start button" green
XP_FONT = "Tahoma"
PLATFORM_COLORS = {"YT": "#C4161C", "TT": "#007F86", "IG": "#B5238C", "BLUE": XP_BLUE}


def apply_xp_theme(root):
    import tkinter.font as tkfont
    for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
        try:
            tkfont.nametofont(name).configure(family=XP_FONT, size=9)
        except tk.TclError:
            pass
    root.configure(bg=XP_BG)
    st = ttk.Style(root)
    st.theme_use("clam")
    st.configure(".", background=XP_BG, foreground="black", font=(XP_FONT, 9))
    st.configure("TFrame", background=XP_BG)
    st.configure("TLabel", background=XP_BG)
    st.configure("Field.TLabel", background=XP_BG, font=(XP_FONT, 9, "bold"))
    st.configure("Counter.TLabel", background=XP_BG, foreground="#666666", font=(XP_FONT, 8))
    st.configure("Status.TLabel", background=XP_BG, foreground="#333333")
    st.configure("Info.TLabel", background=XP_BG, foreground="#444444", font=(XP_FONT, 9, "italic"))
    st.configure("TCheckbutton", background=XP_BG)
    st.configure("TRadiobutton", background=XP_BG)
    st.configure("Toggle.TCheckbutton", background=XP_BG, font=(XP_FONT, 10, "bold"))
    for w in ("TCheckbutton", "TRadiobutton", "Toggle.TCheckbutton"):
        st.map(w, indicatorcolor=[("disabled", "#B8B6A8"), ("selected", XP_BLUE_BRIGHT)],
               foreground=[("disabled", "#8C8C8C")],
               background=[("disabled", XP_BG), ("active", XP_BG)])
    # group boxes with bold coloured titles
    for key, colour in PLATFORM_COLORS.items():
        style = f"{key}.TLabelframe"
        st.configure(style, background=XP_BG, bordercolor="#C5C2A8", relief="solid")
        st.configure(f"{style}.Label", background=XP_BG, foreground=colour, font=(XP_FONT, 10, "bold"))
    # buttons
    st.configure("TButton", background="#F3F1E6", bordercolor="#6B7F9F", padding=(10, 3))
    st.map("TButton", background=[("disabled", "#CFCDBF"), ("pressed", "#DAD7C5"), ("active", "#FBFAF4")],
           foreground=[("disabled", "#8C8C8C")])
    st.configure("Send.TButton", background=XP_GREEN, foreground="white", bordercolor="#1F6B17",
                 font=(XP_FONT, 12, "bold"), padding=(42, 8))
    st.map("Send.TButton", background=[("disabled", "#8FB48A"), ("pressed", "#2E7D24"), ("active", "#4CB43C")],
           foreground=[("disabled", "#E8E8E8")])
    # drop-downs: white when on, dark gray when off (matches the text boxes)
    st.configure("TCombobox", fieldbackground="white", background="#F3F1E6", bordercolor=XP_BORDER)
    st.map("TCombobox", fieldbackground=[("disabled", "#3B3B3B"), ("readonly", "white")],
           foreground=[("disabled", "#8C8C8C")], background=[("disabled", "#CFCDBF")],
           selectbackground=[("disabled", "#3B3B3B"), ("!focus", "white")],
           selectforeground=[("disabled", "#8C8C8C"), ("!focus", "black")])


def draw_banner(canvas):
    """Blue XP title-bar gradient with an orange underline."""
    canvas.delete("all")
    w = max(canvas.winfo_width(), 1)
    h = int(canvas["height"])
    c1, c2 = (0x0A, 0x3E, 0xA6), (0x3A, 0x8C, 0xF0)
    for x in range(w):
        t = x / w
        col = "#%02x%02x%02x" % tuple(int(a + (b - a) * t) for a, b in zip(c1, c2))
        canvas.create_line(x, 0, x, h - 3, fill=col)
    canvas.create_rectangle(0, h - 3, w, h, fill="#F5A02B", outline="#F5A02B")
    canvas.create_text(16, 20, anchor="w", text="SocialPost", fill="white", font=(XP_FONT, 17, "bold"))
    canvas.create_text(16, 40, anchor="w", fill="#DCE8FF", font=(XP_FONT, 9),
                       text="Post one video or image to YouTube, TikTok, Instagram and Facebook")


class Tip:
    """Small hover note, used to say why a platform is greyed out."""

    def __init__(self, widget):
        self.widget, self.text, self.win = widget, "", None
        widget.bind("<Enter>", self._show, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _show(self, _event=None):
        if not self.text or self.win:
            return
        x = self.widget.winfo_rootx() + 12
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        self.win = tk.Toplevel(self.widget)
        self.win.wm_overrideredirect(True)
        self.win.wm_geometry(f"+{x}+{y}")
        tk.Label(self.win, text=self.text, bg="#FFFFE1", fg="black", relief="solid", bd=1,
                 padx=6, pady=3, justify="left", font=(XP_FONT, 9)).pack()

    def _hide(self, _event=None):
        if self.win:
            self.win.destroy()
            self.win = None


class LimitedText(ttk.Frame):
    """Multi-line text box with a hard character limit and live counter."""

    def __init__(self, parent, label, limit, height=4, measure=None):
        super().__init__(parent)
        self.limit = limit
        self._measure = measure or len   # how "size" is counted (tags use YouTube's own rule)
        head = ttk.Frame(self)
        head.pack(fill="x")
        ttk.Label(head, text=label, style="Field.TLabel").pack(side="left")
        self.counter = ttk.Label(head, text=f"0/{limit}", style="Counter.TLabel")
        self.counter.pack(side="right")
        self.text = tk.Text(self, height=height, wrap="word", undo=True, relief="flat",
                            highlightthickness=1, highlightbackground=XP_BORDER,
                            highlightcolor=XP_BLUE_BRIGHT, font=(XP_FONT, 9))
        self.text.pack(fill="x")
        self.text.bind("<KeyRelease>", self._enforce)
        self.text.bind("<<Paste>>", lambda e: self.after(10, self._enforce))
        self.text.bind("<<Cut>>", lambda e: self.after(10, self._enforce))

    def set_enabled(self, on):
        """Enabled: white box. Disabled (platform toggle off): dark gray box."""
        if on:
            self.text.config(state="normal", bg="white", fg="black", insertbackground="black")
        else:
            self.text.config(state="disabled", bg="#3b3b3b", fg="#8c8c8c", insertbackground="#8c8c8c")

    def _enforce(self, _event=None):
        content = self.text.get("1.0", "end-1c")
        size = self._measure(content)
        if size > self.limit:
            lo, hi = 0, len(content)  # the longest start of the text that still fits
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if self._measure(content[:mid]) <= self.limit:
                    lo = mid
                else:
                    hi = mid - 1
            prev = str(self.text.cget("state"))
            self.text.config(state="normal")
            self.text.delete("1.0", "end")
            self.text.insert("1.0", content[:lo])
            self.text.config(state=prev)
            size = self._measure(content[:lo])
        self.counter.config(text=f"{size}/{self.limit}", foreground="#CC0000" if size >= self.limit else "#666666")

    def get(self):
        return self.text.get("1.0", "end-1c").strip()

    def clear(self):
        self.text.delete("1.0", "end")
        self._enforce()

    def set(self, value):
        prev = str(self.text.cget("state"))
        self.text.config(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", value)
        self._enforce()
        self.text.config(state=prev)


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        first_run_error = create_test_video_if_first_run()
        self.title("SocialPost")
        self.panel_w = panel_width(self.winfo_screenwidth())  # the schedule panel is always shown
        self.fit_and_center(1180 + self.panel_w + 12, 940, 1000 + self.panel_w + 12, 780)
        apply_xp_theme(self)

        self.media_kind = None          # "video", "image" or None
        self._preview_img = None
        self._saved_ig_type = None      # remembers Post/Story/Both while an image is selected
        self._cleared = False           # True after Clear, so Refresh does not re-pick a file
        self.platform_ready = {k: ok for k, (ok, _m) in platform_status().items()}  # keys present?
        self.schedule = Schedule(SCHEDULE_PATH)  # saved posts (schedule.json)
        self.partial = PartialSends(PARTIAL_PATH)  # files only partly sent (partial_sends.json)
        self._auto_tags = set()         # tags the program made from the title / YouTube searches
        self._busy = False              # a post is being sent right now
        self._modal = False             # a pop-up is open, so the scheduler waits
        self._late_asked = set()        # late posts we already asked about
        self._edit_when = None          # time of a scheduled post loaded back for editing
        self._sched_tree = None
        self._login_busy = False        # the logins are being checked / done
        self._login_tried = {}          # when a browser login was last tried, per platform
        pad = {"padx": 12, "pady": 6}

        # XP-style title banner
        banner = tk.Canvas(self, height=60, highlightthickness=0, bd=0)
        banner.pack(fill="x")
        self._banner = banner
        banner.bind("<Configure>", lambda e: draw_banner(banner))

        # ---- Media pickers: one drop-down for videos, one for images ---------
        mf = ttk.LabelFrame(self, text='Pick a video OR an image (from the "to be posted" folder, or Browse)',
                            style="BLUE.TLabelframe")
        mf.pack(fill="x", **pad)
        mf.columnconfigure(1, weight=1)
        self.video_var, self.image_var = tk.StringVar(), tk.StringVar()

        ttk.Label(mf, text="Video:", style="Field.TLabel").grid(row=0, column=0, sticky="w", padx=(8, 8), pady=(8, 3))
        self.video_combo = ttk.Combobox(mf, textvariable=self.video_var, state="readonly")
        self.video_combo.grid(row=0, column=1, sticky="ew", pady=(8, 3))
        self.video_combo.bind("<<ComboboxSelected>>", lambda e: self.pick("video"))
        ttk.Button(mf, text="Browse...", command=lambda: self.browse("video")).grid(
            row=0, column=2, padx=(6, 0), pady=(8, 3))
        ttk.Button(mf, text="Refresh", command=self.refresh_media).grid(
            row=0, column=3, padx=(6, 0), pady=(8, 3))

        ttk.Label(mf, text="Image:", style="Field.TLabel").grid(row=1, column=0, sticky="w", padx=(8, 8), pady=3)
        self.image_combo = ttk.Combobox(mf, textvariable=self.image_var, state="readonly")
        self.image_combo.grid(row=1, column=1, sticky="ew", pady=3)
        self.image_combo.bind("<<ComboboxSelected>>", lambda e: self.pick("image"))
        ttk.Button(mf, text="Browse...", command=lambda: self.browse("image")).grid(
            row=1, column=2, padx=(6, 0), pady=3)
        ttk.Button(mf, text="Open folder", command=lambda: open_folder(TO_POST_DIR)).grid(
            row=1, column=3, padx=(6, 0), pady=3)

        self.media_info = tk.StringVar(value="No file selected.")
        ttk.Label(mf, textvariable=self.media_info, style="Info.TLabel").grid(
            row=2, column=0, columnspan=3, sticky="w", padx=8, pady=(2, 8))
        ttk.Button(mf, text="Clear", command=self.clear_media).grid(
            row=2, column=3, padx=(6, 0), pady=(2, 8))
        prev_box = tk.Frame(mf, width=120, height=110, bg=XP_BG)
        prev_box.grid(row=0, column=4, rowspan=3, padx=(10, 10), pady=6)
        prev_box.pack_propagate(False)
        self.preview = ttk.Label(prev_box, text="", anchor="center")
        self.preview.pack(expand=True)

        # ---- Toggles + login lights ---------------------------------------
        t = ttk.LabelFrame(self, text="Post to", style="BLUE.TLabelframe")
        t.pack(fill="x", **pad)
        self.yt_on, self.tt_on, self.ig_on = tk.BooleanVar(), tk.BooleanVar(), tk.BooleanVar()
        yt_cell = ttk.Frame(t)
        yt_cell.grid(row=0, column=0, sticky="w", padx=(14, 6), pady=8)
        self.chk_yt = ttk.Checkbutton(yt_cell, text="YouTube", variable=self.yt_on,
                                      style="Toggle.TCheckbutton", command=self.refresh_state)
        self.chk_yt.pack(side="left")
        tt_cell = ttk.Frame(t)
        tt_cell.grid(row=0, column=1, sticky="w", padx=(14, 6), pady=8)
        self.chk_tt = ttk.Checkbutton(tt_cell, text="TikTok", variable=self.tt_on,
                                      style="Toggle.TCheckbutton", command=self.refresh_state)
        self.chk_tt.pack(side="left")
        self.dots, self.dot_tips = {}, {}   # a small light for YouTube and TikTok (hover for the text)
        for key, parent in (("yt", yt_cell), ("tt", tt_cell)):
            dot = tk.Canvas(parent, width=16, height=16, bg=XP_BG, highlightthickness=0)
            oval = dot.create_oval(2, 2, 14, 14, fill=STATUS_COLORS["wait"], outline="#555555")
            dot.pack(side="left", padx=(8, 0))
            self.dots[key] = (dot, oval)
            self.dot_tips[key] = Tip(dot)
        cell = ttk.Frame(t)
        cell.grid(row=0, column=2, sticky="w", padx=14, pady=8)
        self.chk_ig = ttk.Checkbutton(cell, text="Instagram / Facebook", variable=self.ig_on,
                                      style="Toggle.TCheckbutton", command=self.refresh_state)
        self.chk_ig.pack(side="left")
        self.tips = {"yt": Tip(self.chk_yt), "tt": Tip(self.chk_tt), "ig": Tip(self.chk_ig)}
        self.light_level, self.lights = {}, {}
        for key in ("ig", "fb"):  # one status light for each of the two logins
            dot = tk.Canvas(cell, width=16, height=16, bg=XP_BG, highlightthickness=0)
            oval = dot.create_oval(2, 2, 14, 14, fill=STATUS_COLORS["wait"], outline="#555555")
            dot.pack(side="left", padx=(14, 4))
            lbl = ttk.Label(cell, text=f"{LIGHT_NAMES[key]} Checking...", style="Status.TLabel")
            lbl.pack(side="left")
            self.lights[key] = (dot, oval, lbl)
        self.recheck_btn = ttk.Button(t, text="Recheck logins", command=self.run_checks)
        self.recheck_btn.grid(row=0, column=3, padx=14)
        recheck_tip = Tip(self.recheck_btn)
        recheck_tip.text = ("Re-reads your env file, checks every login and logs in (opening your browser) "
                            "wherever one is needed - for example after adding a platform's keys.")

        # ---- Two columns: YouTube left, TikTok + Instagram/Facebook right --
        cols = ttk.Frame(self)
        cols.pack(fill="both", expand=True, padx=12, pady=6)
        cols.columnconfigure(0, weight=1, uniform="col")
        cols.columnconfigure(1, weight=1, uniform="col")
        right = ttk.Frame(cols)
        right.grid(row=0, column=1, sticky="nsew", padx=(6, 0))

        # YouTube
        self.yt_frame = ttk.LabelFrame(cols, text="YouTube (video only)", style="YT.TLabelframe")
        self.yt_frame.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self.yt_title = LimitedText(self.yt_frame, "Title", LIMITS["yt_title"], height=1)
        self.yt_title.pack(fill="x", padx=6, pady=(4, 4))
        self.yt_desc = LimitedText(self.yt_frame, "Description", LIMITS["yt_desc"], height=6)
        self.yt_desc.pack(fill="x", padx=6, pady=4)
        self.make_link_row(self.yt_frame, self.yt_desc, YT_LINK_LINES, "YouTube_Description_LINK")
        self.yt_tags = LimitedText(self.yt_frame, "Tags (comma separated)", LIMITS["yt_tags"], height=2,
                                   measure=lambda t: tags_api_length(parse_tags(t)))
        self.yt_tags.pack(fill="x", padx=6, pady=(4, 6))
        thumb_row = ttk.Frame(self.yt_frame)
        thumb_row.pack(fill="x", padx=6, pady=(0, 6))
        ttk.Label(thumb_row, text="Thumbnail:", style="Field.TLabel").pack(side="left")
        self.thumb_path = ""
        self.thumb_text = tk.StringVar(value="None - YouTube picks one")
        ttk.Label(thumb_row, textvariable=self.thumb_text, style="Info.TLabel").pack(
            side="left", padx=8, fill="x", expand=True)
        ttk.Button(thumb_row, text="Browse...", command=self.browse_thumbnail).pack(side="left")
        ttk.Button(thumb_row, text="Clear", command=self.clear_thumbnail).pack(side="left", padx=(6, 0))
        cat_row = ttk.Frame(self.yt_frame)
        cat_row.pack(fill="x", padx=6, pady=(0, 6))
        ttk.Label(cat_row, text="Category:", style="Field.TLabel").pack(side="left")
        self.cats, self._cat_problems = load_categories()
        self.category = tk.StringVar(
            value=DEFAULT_YT_CATEGORY if DEFAULT_YT_CATEGORY in self.cats else next(iter(self.cats)))
        self.cat_combo = ttk.Combobox(cat_row, textvariable=self.category, values=list(self.cats),
                                      state="readonly", width=24, postcommand=self.reload_categories)
        self.cat_combo.pack(side="left", padx=6)
        self.cat_combo.bind("<<ComboboxSelected>>", lambda e: self.apply_category())
        ttk.Button(cat_row, text="Edit list", command=self.edit_categories).pack(side="left")
        self.seo_btn = ttk.Button(cat_row, text="SEO tags", command=self.seo_tags)
        self.seo_btn.pack(side="left", padx=(6, 0))
        seo_tip = Tip(self.seo_btn)
        seo_tip.text = ("Builds the tags from your title: title words first, then your default tags, "
                        "popular YouTube searches, then the category's tags.")
        self.yt_private = tk.BooleanVar(value=False)
        ttk.Checkbutton(self.yt_frame, text="Make private", variable=self.yt_private).pack(
            anchor="w", padx=6, pady=(0, 6))

        # TikTok
        self.tt_frame = ttk.LabelFrame(right, text="TikTok (video only)", style="TT.TLabelframe")
        self.tt_frame.pack(fill="x", pady=(0, 6))
        self.tt_desc = LimitedText(self.tt_frame, "Description", LIMITS["tt_desc"], height=4)
        self.tt_desc.pack(fill="x", padx=6, pady=6)
        self.make_link_row(self.tt_frame, self.tt_desc, OTHER_LINK_LINES, "Other_Description_LINK")
        self.tt_private = tk.BooleanVar(value=False)
        ttk.Checkbutton(self.tt_frame, text="Make private", variable=self.tt_private).pack(
            anchor="w", padx=6, pady=(0, 6))

        # Instagram / Facebook (video: post with description, story without, or both). Images
        # are always posted as a Story with no description, so this box is greyed out for them.
        self.ig_frame = ttk.LabelFrame(right, text="Instagram / Facebook video (same text and video)",
                                       style="IG.TLabelframe")
        self.ig_frame.pack(fill="x")
        self.ig_desc = LimitedText(self.ig_frame, "Description", LIMITS["ig_desc"], height=4)
        self.ig_desc.pack(fill="x", padx=6, pady=6)
        self.make_link_row(self.ig_frame, self.ig_desc, OTHER_LINK_LINES, "Other_Description_LINK")
        opt = ttk.Frame(self.ig_frame)
        opt.pack(fill="x", padx=6, pady=(0, 6))
        ttk.Label(opt, text="Post as:", style="Field.TLabel").pack(side="left")
        self.ig_type = tk.StringVar(value="Post")
        for text, value in (("Post", "Post"), ("Story only", "Story"), ("Both", "Both")):
            ttk.Radiobutton(opt, text=text, variable=self.ig_type, value=value).pack(side="left", padx=6)
        ttk.Label(self.ig_frame, style="Info.TLabel", wraplength=470, justify="left", text=(
            "Post = with the description above (Instagram publishes videos as Reels). "
            "Story = no description. Both = a Post and a Story.")).pack(anchor="w", padx=6, pady=(0, 6))

        # ---- Send + log -----------------------------------------------------
        btn_row = ttk.Frame(self)
        btn_row.pack(pady=(6, 6))
        self.send_btn = ttk.Button(btn_row, text="Send", command=self.on_send, style="Send.TButton")
        self.send_btn.pack(side="left")
        ttk.Button(btn_row, text="Schedule this post...", command=self.on_schedule).pack(
            side="left", padx=(18, 0), ipady=8)
        log_frame = ttk.LabelFrame(self, text="Activity log", style="BLUE.TLabelframe")
        log_frame.pack(fill="both", expand=True, padx=12, pady=(0, 10))
        self.log_box = tk.Text(log_frame, height=6, state="disabled", bg="white", relief="flat",
                               highlightthickness=1, highlightbackground=XP_BORDER,
                               font=("Consolas", 9))
        self.log_box.pack(fill="both", expand=True, padx=6, pady=6)

        # ---- Start-up -------------------------------------------------------
        self.apply_category()  # default tags into the YouTube tags box
        for line in self._cat_problems:
            self.log(line)
        self.refresh_media()
        self.log("Settings: " + (", ".join(p.name for p in ENV_FILES) if ENV_FILES
                                 else "no env file found - create socialpost.env"))
        self.update_availability(announce=True)
        if first_run_error:
            self.after(300, lambda: messagebox.showwarning("First run", first_run_error))
        elif self.media_kind == "video" and is_test_video(self.video_var.get()):
            self.log("First run: a test video was created. Toggle a platform, then press Send to try a test post.")
        self.after(800, lambda: self.run_checks(False))
        # ---- schedule + login upkeep ------------------------------------------
        if self.schedule.problem:
            self.log(self.schedule.problem)
            self.schedule.problem = ""
        self.build_schedule_panel()
        self.update_schedule_panel()
        self.refresh_schedule_view()
        if self.schedule.pending():
            n = len(self.schedule.pending())
            self.log(f"{n} scheduled post{'s' if n != 1 else ''} loaded. "
                     f"Next: {format_when(self.schedule.pending()[0])}. Keep SocialPost open.")
        for media, platforms in self.partial.data.items():
            self.log(f"{Path(media).name} was only partly sent (already on {', '.join(platforms)}). "
                     "Select it and press Send to retry just the rest.")
        self.after(3000, self.schedule_tick)
        self.after(6 * 3600 * 1000, self._periodic_login)
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    # -- window size / position -------------------------------------------
    def fit_and_center(self, want_w, want_h, min_w, min_h):
        """Fit the window inside the usable screen (above the taskbar) and centre it."""
        left, top = 0, 0
        right, bottom = self.winfo_screenwidth(), self.winfo_screenheight()
        if sys.platform.startswith("win"):
            try:  # the "work area" is the screen minus the taskbar
                import ctypes
                from ctypes import wintypes
                rect = wintypes.RECT()
                if ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0):  # SPI_GETWORKAREA
                    left, top, right, bottom = rect.left, rect.top, rect.right, rect.bottom
            except Exception:  # noqa: BLE001
                pass
        avail_w, avail_h = right - left, bottom - top
        title_bar = 45  # title bar + borders sit outside the size Tk is given
        w = min(want_w, avail_w - 10)
        h = min(want_h, avail_h - title_bar)
        x = left + max((avail_w - w) // 2, 0)
        y = top + max((avail_h - (h + title_bar)) // 2, 0)
        self.geometry(f"{w}x{h}+{x}+{y}")
        self.minsize(min(min_w, w), min(min_h, h))

    # -- logging ----------------------------------------------------------
    def log(self, msg):
        def _w():
            self.log_box.config(state="normal")
            self.log_box.insert("end", msg + "\n")
            self.log_box.see("end")
            self.log_box.config(state="disabled")
        self.after(0, _w)

    # -- category + tags --------------------------------------------------
    def reload_categories(self):
        """Re-read categories.json (runs each time the list opens, so edits show at once)."""
        cats, problems = load_categories()
        if problems != self._cat_problems:
            for line in problems:
                self.log(line)
            self._cat_problems = problems
        self.cats = cats
        self.cat_combo["values"] = list(cats)

    def edit_categories(self):
        ensure_categories_file()
        try:
            open_in_editor(CATEGORIES_PATH)
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("Could not open", f"Open this file yourself:\n{CATEGORIES_PATH}\n\n{e}")
        else:
            self.log("Editing categories.json - save it, then open the Category list again.")

    def youtube_category(self):
        """The real YouTube category for the chosen entry (custom ones map to a real one)."""
        info = self.cats.get(self.category.get())
        return info["youtube"] if info else DEFAULT_YT_CATEGORY

    def apply_category(self):
        """Fill the YouTube tags: words from the title first, then your default tags, then
        the chosen category's tags."""
        info = self.cats.get(self.category.get())
        title = self.yt_title.get()
        kept, _left_out = build_tags(title, default_tags(), info["tags"] if info else [])
        self._auto_tags = {t.lower() for t in title_tags(title)}
        self.yt_tags.set(", ".join(kept))

    def seo_tags(self):
        """Build the tags from the title (see build_tags), with real YouTube search phrases."""
        title = self.yt_title.get()
        if not title:
            messagebox.showinfo("SEO tags", "Type the YouTube title first - the tags are built from it.")
            return
        info = self.cats.get(self.category.get())
        category = info["tags"] if info else []
        defaults = default_tags()
        known = {t.lower() for t in defaults + category} | self._auto_tags
        own = [t for t in parse_tags(self.yt_tags.get()) if t.lower() not in known]  # tags you typed
        self.seo_btn.state(["disabled"])
        self.log("SEO tags: asking YouTube for popular searches about your title...")
        threading.Thread(target=self._seo_worker, args=(title, own, defaults, category), daemon=True).start()

    def _seo_worker(self, title, own, defaults, category):
        found, note = [], ""
        try:
            for q in seo_queries(title):
                found += youtube_suggestions(q)
        except Exception as e:  # noqa: BLE001
            note = f"Could not reach YouTube's search suggestions ({e}). Built the tags without them."
        suggestions = [s for s in merge_tags(found) if len(s) <= 50 and s.lower() != title.lower()][:8]
        self.after(0, lambda: self._seo_done(title, own, defaults, category, suggestions, note))

    def _seo_done(self, title, own, defaults, category, suggestions, note):
        kept, left_out = build_tags(title, defaults, category, own=own, suggestions=suggestions)
        self._auto_tags = {t.lower() for t in title_tags(title)} | {s.lower() for s in suggestions}
        self.yt_tags.set(", ".join(kept))
        self.refresh_state()  # turns the button back on (and keeps the YouTube box grey if YouTube is off)
        if note:
            self.log(note)
        used = sum(1 for s in suggestions if s in kept)
        self.log(f"SEO tags: {len(kept)} tags, {tags_api_length(kept)}/{TAG_LIMIT} characters "
                 f"({used} from YouTube searches).")
        if left_out:
            self.log("SEO tags: no room for: " + ", ".join(left_out[:6]) + ("..." if len(left_out) > 6 else ""))

    # -- YouTube thumbnail ------------------------------------------------
    def set_thumbnail(self, path):
        """Remember the thumbnail file and show its name (and size, when Pillow is there)."""
        self.thumb_path = path or ""
        if not path:
            self.thumb_text.set("None - YouTube picks one")
            return
        name = Path(path).name
        text = name if len(name) <= 38 else name[:35] + "..."
        if Image is not None:
            try:
                with Image.open(path) as img:
                    text += f"  ({img.width}x{img.height})"
            except Exception:  # noqa: BLE001
                pass
        self.thumb_text.set(text)

    def browse_thumbnail(self):
        path = filedialog.askopenfilename(title="Choose a YouTube thumbnail", filetypes=THUMB_TYPES)
        if not path:
            return
        if Path(path).suffix.lower() not in THUMB_IMAGE_EXTS:
            messagebox.showerror("Not an image", "Choose a JPEG, PNG, WebP, BMP or GIF picture.")
            return
        self.set_thumbnail(path)

    def clear_thumbnail(self):
        self.set_thumbnail("")

    # -- link line helpers ------------------------------------------------
    def make_link_row(self, parent, box, phrases, link_env):
        """Dropdown of link lines + Add button under a description box."""
        row = ttk.Frame(parent)
        row.pack(fill="x", padx=6, pady=(0, 4))
        ttk.Label(row, text="Link line:", style="Field.TLabel").pack(side="left")
        var = tk.StringVar(value=phrases[0])
        ttk.Combobox(row, textvariable=var, values=phrases, state="readonly").pack(
            side="left", fill="x", expand=True, padx=6)
        ttk.Button(
            row, text="Add",
            command=lambda: self.add_link_line(box, var.get(), phrases, link_env),
        ).pack(side="left")

    def add_link_line(self, box, phrase, phrases, link_env):
        """Append 'phrase link' to the box, replacing any link line added before."""
        link = env(link_env)
        if not link:
            messagebox.showerror("Missing link", f"{link_env} is not set in socialpost.env")
            return
        ours = {f"{p} {link}" for p in phrases}
        kept = [ln for ln in box.get().split("\n") if ln.strip() not in ours]
        text = "\n".join(kept).rstrip()
        result = (text + "\n\n" if text else "") + f"{phrase} {link}"
        if len(result) > box.limit:
            messagebox.showerror("Too long", "Not enough room left in this box for the link line.")
            return
        box.set(result)

    # -- media selection --------------------------------------------------
    def resolve_media(self):
        """Returns (Path or None, in_to_be_posted_folder). Only one of the two
        drop-downs holds a file at a time."""
        val = (self.video_var.get() or self.image_var.get()).strip()
        if not val:
            return None, False
        path = Path(val)
        if not path.is_absolute():       # just a file name -> it is in "to be posted"
            path = TO_POST_DIR / val
        if not path.is_file():
            return None, False
        return path, is_in_to_post(path)

    def _set_media(self, kind, value):
        """Put value into the drop-down for this kind and clear the other one."""
        mine, other = (self.video_var, self.image_var) if kind == "video" else (self.image_var, self.video_var)
        mine.set(value)
        other.set("")

    def refresh_media(self):
        videos, images = list_media("video"), list_media("image")
        self.video_combo["values"] = videos
        self.image_combo["values"] = images
        cur, _ = self.resolve_media()
        if cur is None and not self._cleared:
            if videos:
                self._set_media("video", videos[0])
            elif images:
                self._set_media("image", images[0])
            else:
                self.video_var.set("")
                self.image_var.set("")
        self.on_media_change()

    def clear_media(self):
        """Empty both pickers so no file is selected."""
        self._cleared = True
        self.video_var.set("")
        self.image_var.set("")
        self.on_media_change()

    def pick(self, kind):
        """A drop-down was used: keep its choice and clear the other drop-down."""
        self._cleared = False
        var = self.video_var if kind == "video" else self.image_var
        self._set_media(kind, var.get())
        self.on_media_change()

    def browse(self, kind):
        path = filedialog.askopenfilename(
            title=f"Choose a {kind}", filetypes=VIDEO_TYPES if kind == "video" else IMAGE_TYPES)
        if not path:
            return
        if media_kind(path) != kind:
            messagebox.showerror("Wrong file type", f"Choose a {kind} file here.")
            return
        self._cleared = False
        p = Path(path).resolve()
        # In the folder -> show just the name; elsewhere -> show the full path.
        self._set_media(kind, p.name if is_in_to_post(p) else str(p))
        self.on_media_change()

    def on_media_change(self):
        media, in_folder = self.resolve_media()
        self.media_kind = media_kind(media) if media else None
        self.update_preview(media)
        if self.media_kind == "video":
            self.media_info.set("Video: YouTube, TikTok, Instagram and Facebook (Reel or Story).")
        elif self.media_kind == "image":
            self.media_info.set("Image: Instagram Story + Facebook Page Story only "
                                "(no caption; converted to JPEG automatically).")
        else:
            self.media_info.set("No file selected.")
        if media and not in_folder:
            self.media_info.set(self.media_info.get() + "  [outside the folder: it will not be moved afterwards]")
        self.refresh_state()
        self.maybe_prefill_test()

    def update_preview(self, media):
        self._preview_img = None
        if media is not None and self.media_kind == "image" and Image is not None:
            try:
                img = Image.open(media)
                img.thumbnail((110, 100))
                self._preview_img = ImageTk.PhotoImage(img)
                self.preview.config(image=self._preview_img, text="")
                return
            except Exception:  # noqa: BLE001
                pass
        text = {"video": "Video", "image": "Image"}.get(self.media_kind, "")
        self.preview.config(image="", text=text)

    def maybe_prefill_test(self):
        """Fill in test text when the test video is selected and all boxes are empty."""
        if self.media_kind != "video" or not is_test_video(self.video_var.get()):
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

    # -- platforms that are not set up -------------------------------------
    def update_availability(self, announce=False):
        """Grey out (and untick) any platform that cannot post yet."""
        names = {"yt": "YouTube", "tt": "TikTok", "ig": "Instagram / Facebook"}
        status = platform_status()
        self.platform_ready = {k: ok for k, (ok, _m) in status.items()}
        for key, (ok, missing) in status.items():
            if ok:
                note = ""
            elif missing:
                note = (f"Not set up - add {', '.join(missing)} to {ENV_PATH.name}, then press "
                        "'Recheck logins' and it logs in by itself.")
            else:
                note = "Not logged in yet - press 'Recheck logins' (it opens your browser)."
            self.tips[key].text = note
            if announce and note:
                self.log(f"{names[key]}: turned off - {note[0].lower() + note[1:]}")
        self.refresh_state()

    # -- enable / disable sections ---------------------------------------
    def refresh_state(self):
        is_image = self.media_kind == "image"
        # A platform can only be ticked when its keys are set up. YouTube/TikTok also
        # cannot take images.
        for key, chk, var in (("yt", self.chk_yt, self.yt_on), ("tt", self.chk_tt, self.tt_on)):
            if is_image or not self.platform_ready[key]:
                var.set(False)
                chk.state(["disabled"])
            else:
                chk.state(["!disabled"])
        if self.platform_ready["ig"]:
            self.chk_ig.state(["!disabled"])
        else:
            self.ig_on.set(False)
            self.chk_ig.state(["disabled"])
        if is_image:
            # Instagram is Story-only for images.
            if self._saved_ig_type is None:
                self._saved_ig_type = self.ig_type.get()
            self.ig_type.set("Story")
        else:
            if self._saved_ig_type is not None:
                self.ig_type.set(self._saved_ig_type)
                self._saved_ig_type = None

        def toggle(frame, on):
            for w in frame.winfo_children():
                self._set_enabled(w, on)
        toggle(self.yt_frame, self.yt_on.get())
        toggle(self.tt_frame, self.tt_on.get())
        toggle(self.ig_frame, self.ig_on.get() and not is_image)

    def _set_enabled(self, widget, on):
        if isinstance(widget, LimitedText):
            widget.set_enabled(on)
        elif isinstance(widget, (ttk.Checkbutton, ttk.Combobox, ttk.Button, ttk.Radiobutton)):
            widget.state(["!disabled"] if on else ["disabled"])
        for child in widget.winfo_children():
            self._set_enabled(child, on)

    # -- login lights -----------------------------------------------------
    def run_checks(self, reread_env=True):
        """Look at every login and log in / renew wherever it is needed. Runs at start-up, every
        6 hours and when 'Recheck logins' is pressed (which also re-reads the env file)."""
        if self._login_busy:
            return
        if reread_env:
            reload_env()
            self.update_availability(announce=True)
        self._login_busy = True
        self.recheck_btn.state(["disabled"])
        for key in self.lights:
            self.set_light(key, "wait", "Checking...")
        for key in self.dots:
            self.set_dot(key, "wait", "checking...")
        threading.Thread(target=self._login_manager, args=(reread_env,), daemon=True).start()

    def _login_manager(self, force):
        """Background thread: for each platform check the login and, if one is needed, do it.
        force=True (the button) ignores the 'tried recently' pause."""
        for key, name, state_fn, login_fn in (
                ("ig", "Instagram / Facebook", meta_state, self._meta_login),
                ("tt", "TikTok", tiktok_state, self._tiktok_login),
                ("yt", "YouTube", youtube_state, self._youtube_login)):
            st = self._safe_state(name, state_fn)
            self._show_state(key, st)
            if not st.get("login"):
                continue
            if not force and time.time() - self._login_tried.get(key, 0) < LOGIN_RETRY_HOURS * 3600:
                self.log(f"{name}: login needed ({st['reason']}) - tried recently; press 'Recheck logins' to try again.")
                continue
            self._login_tried[key] = time.time()
            self.log(f"{name}: login needed ({st['reason']}) - opening your browser...")
            try:
                login_fn()
            except Exception as e:  # noqa: BLE001
                self.log(f"{name}: login FAILED - {e}")
            self._show_state(key, self._safe_state(name, state_fn))
        self.after(0, self._login_manager_done)

    def _safe_state(self, name, state_fn):
        try:
            return state_fn(self.log)
        except Exception as e:  # noqa: BLE001
            return {"level": "warn", "text": "Could not check", "detail": f"{name}: {e}"}

    def _show_state(self, key, st):
        def apply():
            if key == "ig":
                self.set_light("ig", st["level"], st["text"])
                fb = st.get("fb", st)
                self.set_light("fb", fb["level"], fb["text"])
                for d in (st.get("detail"), fb.get("detail") if fb is not st else None):
                    if d:
                        self.log(d)
            else:
                self.set_dot(key, st["level"], st["text"])
                if st.get("detail"):
                    self.log(st["detail"])
        self.after(0, apply)

    def _login_manager_done(self):
        self._login_busy = False
        self.recheck_btn.state(["!disabled"])
        self.update_availability()   # a new login may have switched a platform on

    def _meta_login(self):
        def choose(linked):
            page = self._ask_in_main(lambda: self._ask_page(linked))
            if page is None:
                raise RuntimeError("Login cancelled.")
            return page
        info = run_meta_login(env("FACEBOOK_APP_ID"), env("FACEBOOK_APP_SECRET"),
                              lambda url, state: meta_wait_for_code(url, state, self.log), choose, self.log)
        self.log(f"Instagram / Facebook: logged in - Page \"{info['page']}\", Instagram @{info['instagram']}.")

    def _tiktok_login(self):
        info = run_tiktok_login(
            env("TIKTOK_CLIENT_KEY"), env("TIKTOK_CLIENT_SECRET"),
            lambda url, state: oauth_wait_for_code(url, state, self.log, TIKTOK_PORT, "TikTok"), self.log)
        granted = info["scope"]
        self.log("TikTok: logged in." + (f" Permissions granted: {granted}." if granted else ""))
        if granted and "video.publish" not in granted:
            self.log("TikTok: WARNING - 'video.publish' was not granted, so posting may fail. "
                     "Check the scopes / products on your TikTok app.")

    def _youtube_login(self):
        youtube_credentials(self.log, interactive=True, force=True)
        self.log("YouTube: logged in.")

    def set_dot(self, key, level, text):
        dot, oval = self.dots[key]
        dot.itemconfig(oval, fill=STATUS_COLORS[level])
        self.dot_tips[key].text = f"{'YouTube' if key == 'yt' else 'TikTok'}: {text}"

    def set_light(self, key, level, text):
        dot, oval, lbl = self.lights[key]
        dot.itemconfig(oval, fill=STATUS_COLORS[level])
        lbl.config(text=f"{LIGHT_NAMES[key]} {text}")
        self.light_level[key] = level

    # -- reading the form -------------------------------------------------
    def check_form(self):
        """Read and check the form. Returns the post (a dict) or None after showing an error."""
        self.reload_categories()  # pick up any edit to categories.json
        media, _ = self.resolve_media()
        if media is None:
            self.refresh_media()
            messagebox.showerror("No file", 'Put a video or image in the "to be posted" folder, '
                                            "or press Browse, then select it.")
            return None
        kind = media_kind(media)
        if kind is None:
            messagebox.showerror("Unsupported file", "Choose a video or an image file.")
            return None
        is_image = kind == "image"
        if self.yt_on.get():
            if not self.yt_title.get():
                messagebox.showerror("Missing title", "YouTube needs a title.")
                return None
            if self.thumb_path and not Path(self.thumb_path).is_file():
                messagebox.showerror("Thumbnail not found",
                                     f"This thumbnail file no longer exists:\n{self.thumb_path}")
                return None
        if not (self.yt_on.get() or self.tt_on.get() or self.ig_on.get()):
            messagebox.showwarning("Nothing selected", "Turn on at least one platform.")
            return None
        # Images are uploaded through the Facebook Page, so that ID is always needed.
        if is_image and not env("FACEBOOK_PAGE_ID"):
            messagebox.showerror("Facebook not set up",
                                 "FACEBOOK_PAGE_ID is missing in socialpost.env.\n"
                                 "Press 'Recheck logins'.")
            return None
        ig_mode = "STORIES" if is_image else IG_MODES.get(self.ig_type.get(), "REELS")
        return {
            "media": str(media), "kind": kind,
            "yt": self.yt_on.get(), "tt": self.tt_on.get(), "ig": self.ig_on.get(),
            "yt_title": self.yt_title.get(),
            "yt_desc": self.yt_desc.get(),
            "yt_tags": self.yt_tags.get(),
            "tt_desc": self.tt_desc.get(),
            "ig_desc": self.ig_desc.get(),
            "yt_private": self.yt_private.get(),
            "yt_thumbnail": self.thumb_path if self.yt_on.get() else "",
            "category": self.category.get(),            # what was picked (can be a custom one)
            "yt_category": self.youtube_category(),     # the real YouTube category
            "yt_category_id": YT_CATEGORIES.get(self.youtube_category(), "22"),
            "tt_private": self.tt_private.get(),
            "ig_type": ig_mode,
        }

    def load_spec(self, spec):
        """Put a saved post back into the form, to edit it."""
        media = Path(spec["media"])
        self._cleared = False
        self._set_media(spec["kind"], media.name if is_in_to_post(media) else str(media))
        self.on_media_change()
        self.yt_on.set(bool(spec.get("yt")))
        self.tt_on.set(bool(spec.get("tt")))
        self.ig_on.set(bool(spec.get("ig")))
        if spec.get("category") in self.cats:
            self.category.set(spec["category"])
        self.yt_title.set(spec.get("yt_title", ""))
        self.yt_desc.set(spec.get("yt_desc", ""))
        self.yt_tags.set(spec.get("yt_tags", ""))
        self.tt_desc.set(spec.get("tt_desc", ""))
        self.ig_desc.set(spec.get("ig_desc", ""))
        self.yt_private.set(bool(spec.get("yt_private")))
        self.tt_private.set(bool(spec.get("tt_private")))
        self.ig_type.set(IG_CHOICES.get(spec.get("ig_type"), "Post"))
        self.set_thumbnail(spec.get("yt_thumbnail", ""))
        self.refresh_state()

    # -- send now ---------------------------------------------------------
    def on_send(self):
        if self._busy:
            return
        spec = self.check_form()
        if spec is None:
            return
        queued = self.schedule.for_media(spec["media"])
        if queued and not messagebox.askyesno(
                "Already scheduled",
                "This file is already scheduled for " + ", ".join(format_when(i) for i in queued)
                + ".\n\nPost it now and remove it from the schedule?"):
            return
        fresh = False   # True = the user chose to send everything again
        targets = post_targets(spec)
        done = [p for p in self.partial.get(spec["media"]) if p in targets]
        if done:
            left = [p for p in targets if p not in done]
            if left:
                choice = messagebox.askyesnocancel(
                    "Already partly sent",
                    f"This file was already sent to: {', '.join(done)}.\n\n"
                    f"Send only to the rest ({', '.join(left)})?\n\n"
                    "Yes = send only to the rest\n"
                    f"No = send to everything again (posts twice on {', '.join(done)})\n"
                    "Cancel = do nothing")
                if choice is None:
                    return
                if choice:
                    spec["skip"] = done
                else:
                    fresh = True
            elif messagebox.askyesno(
                    "Already sent",
                    f"This file was already sent to all the selected platforms ({', '.join(done)}).\n\n"
                    "Send everything again anyway?"):
                fresh = True
            else:
                return
        n = len(post_targets(spec))
        name = Path(spec["media"]).name
        answer = messagebox.askyesno(
            "Confirm post",
            f"Are you sure you wish to post this {spec['kind']} to {n} destination{'s' if n != 1 else ''}?\n\n"
            f"  {name}\n\n"
            + "\n".join(f"  - {line}" for line in describe_post(spec))
            + ("\n\nThis is the TEST video. Delete it afterwards." if is_test_video(name) else ""),
            icon="question",
        )
        if not answer:
            self.log("Cancelled.")
            return
        if fresh:
            self.partial.clear(spec["media"])
        elif spec.get("skip"):
            self.log("Already sent to " + ", ".join(spec["skip"]) + " - sending only to the rest.")
        for i in queued:
            self.schedule.remove(i["id"])
        if queued:
            self.schedule_changed()
        self._busy = True
        self.send_btn.config(state="disabled")
        threading.Thread(target=self.run_manual, args=(spec,), daemon=True).start()

    def run_manual(self, spec):
        try:
            result = execute_post(spec, self.log)
        except Exception as e:  # noqa: BLE001
            self.log(f"FAILED - {e}")
            result = {"ok": [], "failed": {"Post": str(e)}, "moved": None, "move_error": None}
        self.after(0, lambda: self.finish_manual(result, spec))

    def finish_manual(self, result, spec):
        ok, failed = result["ok"], result["failed"]
        sent = sorted(set(spec.get("skip", [])) | set(ok))   # everything that has gone out so far
        if failed:
            self.partial.set(spec["media"], sent)   # remembers it, or forgets it when nothing went out
        else:
            self.partial.clear(spec["media"])
        self._busy = False
        self.send_btn.config(state="normal")
        self._cleared = False
        if "YouTube" in ok:
            self.clear_thumbnail()  # never reuse a thumbnail by accident
        self.refresh_media()
        msg = ""
        if ok:
            msg += "Posted: " + ", ".join(ok) + "\n"
        if failed:
            msg += "Failed: " + ", ".join(failed) + " (see log)\n"
            msg += "\nFile left where it was."
            if sent:
                msg += (f"\n\nAlready sent to {', '.join(sent)}. Press Send again to retry only the "
                        "rest - it will not post twice.")
        elif result["moved"]:
            msg += f'\nMoved "{result["moved"]}" to the posted folder.'
        elif result["move_error"]:
            msg += f'\nPosted, but could not move the file: {result["move_error"]}'
        else:
            msg += "\nFile was outside the folder, so it was not moved."
        (messagebox.showwarning if failed else messagebox.showinfo)("Finished", msg.strip())
        self.check_schedule()

    # -- scheduling: adding a post ----------------------------------------
    def next_slot(self):
        """Suggested time: a day after the last waiting post, else tomorrow at 12:00."""
        now = datetime.now()
        pend = self.schedule.pending()
        if pend:
            return max(Schedule.when(pend[-1]) + timedelta(days=1), now + timedelta(hours=1))
        return (now + timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0)

    def ask_datetime(self, title, prompt, default):
        """Small pop-up asking for a date and time. Returns a datetime, or None if cancelled."""
        win = tk.Toplevel(self)
        win.title(title)
        win.configure(bg=XP_BG)
        win.transient(self)
        win.resizable(False, False)
        ttk.Label(win, text=prompt, style="Field.TLabel", wraplength=420, justify="left").grid(
            row=0, column=0, columnspan=2, sticky="w", padx=14, pady=(12, 8))
        date_var = tk.StringVar(value=default.strftime("%d/%m/%Y"))
        time_var = tk.StringVar(value=default.strftime("%H:%M"))
        ttk.Label(win, text="Date (DD/MM/YYYY):").grid(row=1, column=0, sticky="e", padx=(14, 6), pady=4)
        date_entry = ttk.Entry(win, textvariable=date_var, width=14)
        date_entry.grid(row=1, column=1, sticky="w", pady=4)
        ttk.Label(win, text="Time (24 hour, HH:MM):").grid(row=2, column=0, sticky="e", padx=(14, 6), pady=4)
        ttk.Entry(win, textvariable=time_var, width=14).grid(row=2, column=1, sticky="w", pady=4)
        ttk.Label(win, text="Uses this computer's clock. SocialPost must be open at that time.",
                  style="Info.TLabel").grid(row=3, column=0, columnspan=2, sticky="w", padx=14, pady=(6, 2))
        err = ttk.Label(win, text="", foreground="#CC0000")
        err.grid(row=4, column=0, columnspan=2, sticky="w", padx=14)
        result = {}

        def ok(_event=None):
            try:
                dt = datetime.strptime(f"{date_var.get().strip()} {time_var.get().strip()}", "%d/%m/%Y %H:%M")
            except ValueError:
                err.config(text="Use DD/MM/YYYY and HH:MM, for example 20/12/2026 14:30")
                return
            if dt <= datetime.now():
                err.config(text="That time has already passed. Pick a future time.")
                return
            result["dt"] = dt
            win.destroy()

        row = ttk.Frame(win)
        row.grid(row=5, column=0, columnspan=2, pady=12)
        ttk.Button(row, text="Schedule", command=ok).pack(side="left", padx=6)
        ttk.Button(row, text="Cancel", command=win.destroy).pack(side="left", padx=6)
        win.bind("<Return>", ok)
        win.bind("<Escape>", lambda e: win.destroy())
        win.update_idletasks()
        x = self.winfo_rootx() + (self.winfo_width() - win.winfo_width()) // 2
        y = self.winfo_rooty() + 120
        win.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        date_entry.focus_set()
        win.grab_set()
        self._modal = True
        try:
            self.wait_window(win)
        finally:
            self._modal = False
        return result.get("dt")

    def on_schedule(self):
        spec = self.check_form()
        if spec is None:
            return
        name = Path(spec["media"]).name
        queued = self.schedule.for_media(spec["media"])
        if queued and not messagebox.askyesno(
                "Already scheduled",
                "This file is already scheduled for " + ", ".join(format_when(i) for i in queued)
                + ".\n\nSchedule it again?"):
            return
        default = self._edit_when if self._edit_when and self._edit_when > datetime.now() else self.next_slot()
        prompt = (f"When should this be posted?\n\n  {name}\n"
                  + "\n".join(f"  - {line}" for line in describe_post(spec)))
        when = self.ask_datetime("Schedule post", prompt, default)
        if when is None:
            return
        if spec.get("ig") and LOGIN_EXPIRES and when > LOGIN_EXPIRES and not messagebox.askyesno(
                "Login ends before this post",
                f"Your Instagram/Facebook login ends on {LOGIN_EXPIRES.strftime('%d/%m/%Y')}, "
                f"before {when.strftime(WHEN_SHOW)}.\n\nSocialPost renews it automatically (it opens a browser "
                "login a week before it ends).\n\nSchedule it anyway?"):
            return
        self._edit_when = None
        self.schedule.add(spec, when)
        self.schedule_changed()
        self.log(f"Scheduled for {when.strftime(WHEN_SHOW)}: {name} -> " + ", ".join(post_targets(spec)))
        # ready for the next video: pick a new file (the texts stay so you can change them)
        self.clear_media()
        self.clear_thumbnail()

    # -- scheduling: running due posts ------------------------------------
    def schedule_tick(self):
        """Runs every 20 seconds."""
        try:
            self.check_schedule()
            self.refresh_schedule_view()
        finally:
            self.after(20000, self.schedule_tick)

    def check_schedule(self):
        """Start the next scheduled post that is due."""
        if self._busy or self._modal or self._login_busy:
            return
        now = datetime.now()
        due = self.schedule.due(now)
        late = [i for i in due if now - Schedule.when(i) > timedelta(minutes=LATE_MINUTES)
                and i["id"] not in self._late_asked]
        if late:   # due a while ago: SocialPost was closed or the computer was asleep
            self._late_asked.update(i["id"] for i in late)
            listing = "\n".join(f"  - {format_when(i)}   {Path(i['spec']['media']).name}" for i in late)
            self._modal = True
            try:
                post_now = messagebox.askyesno(
                    "Late scheduled posts",
                    "These posts were due while SocialPost was closed or the computer was asleep:\n\n"
                    f"{listing}\n\nPost them now?\n\nYes = post now\nNo = skip them "
                    "(they stay in the list as Missed)")
            finally:
                self._modal = False
            if not post_now:
                for i in late:
                    i["status"] = "missed"
                self.schedule_changed()
            due = [i for i in due if i["status"] == "pending"]
        if due:
            self.run_scheduled(due[0])

    def run_scheduled(self, item):
        self._busy = True
        self.send_btn.config(state="disabled")
        item["status"] = "running"
        item["error"] = ""
        self.schedule_changed()
        self.log(f"Scheduled post ({format_when(item)}): {Path(item['spec']['media']).name} - starting...")
        threading.Thread(target=self._scheduled_worker, args=(item,), daemon=True).start()

    def _scheduled_worker(self, item):
        try:
            result = execute_post(item["spec"], self.log)
        except Exception as e:  # noqa: BLE001
            self.log(f"FAILED - {e}")
            result = {"ok": [], "failed": {"Post": str(e)}, "moved": None, "move_error": None}
        self.after(0, lambda: self.finish_scheduled(item, result))

    def finish_scheduled(self, item, result):
        ok, failed = result["ok"], result["failed"]
        item["done"] = sorted(set(item.get("done", [])) | set(ok))
        if failed:
            item["status"] = "failed"
            item["error"] = "; ".join(f"{n}: {e}" for n, e in failed.items())
            self.log("Scheduled post FAILED: " + ", ".join(failed) + ". Open 'Scheduled posts' to retry.")
        else:
            item["status"] = "posted"
            item["error"] = ""
            item["posted_at"] = datetime.now().strftime(WHEN_ISO)
            self.log("Scheduled post finished: " + (", ".join(ok) or "nothing left to send"))
        self.schedule_changed()
        self._busy = False
        self.send_btn.config(state="normal")
        self.refresh_media()
        self.check_schedule()  # start the next due post straight away

    def schedule_changed(self):
        """Save the schedule and refresh the panel."""
        self.schedule.save()
        if self.schedule.problem:
            self.log(self.schedule.problem)
            self.schedule.problem = ""
        self.update_schedule_panel()
        self.refresh_schedule_view()

    # -- scheduling: the panel on the right of the window ----------------------
    def build_schedule_panel(self):
        """The schedule list on the right of the window. It is always shown."""
        panel = ttk.LabelFrame(self, text="Scheduled posts", style="BLUE.TLabelframe", width=self.panel_w)
        panel.pack_propagate(False)   # keep its width
        panel.pack(side="right", fill="y", padx=(0, 12), pady=6, after=self._banner)  # always visible
        self.sched_panel = panel
        inner = self.panel_w - 30
        ttk.Label(panel, text="SocialPost must stay open when a post is due. Times use this computer's clock.",
                  style="Info.TLabel", wraplength=inner, justify="left").pack(anchor="w", padx=8, pady=(6, 4))
        # bottom parts first, so they stay visible when the window is short
        grid = ttk.Frame(panel)
        grid.pack(side="bottom", fill="x", padx=5, pady=(0, 8))
        for i, (text, cmd) in enumerate((
                ("Post now", self.sched_post_now), ("Change time...", self.sched_change_time),
                ("Edit...", self.sched_edit), ("Retry failed", self.sched_retry),
                ("Delete", self.sched_delete), ("Clear finished", self.sched_clear_done))):
            ttk.Button(grid, text=text, command=cmd).grid(row=i // 3, column=i % 3, sticky="ew", padx=3, pady=3)
        for c in range(3):
            grid.columnconfigure(c, weight=1)
        self._sched_detail = tk.StringVar(value="")
        ttk.Label(panel, textvariable=self._sched_detail, style="Info.TLabel", wraplength=inner,
                  justify="left").pack(side="bottom", anchor="w", padx=8, pady=6)
        box = ttk.Frame(panel)
        box.pack(fill="both", expand=True, padx=8)
        tree = ttk.Treeview(box, columns=("when", "file", "to", "status"), show="headings", selectmode="browse")
        for key, text, width in (("when", "When", 108), ("file", "File", 140), ("to", "To", 120), ("status", "Status", 80)):
            tree.heading(key, text=text)
            tree.column(key, width=width, minwidth=60, anchor="w", stretch=(key == "file"))
        sb = ttk.Scrollbar(box, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="left", fill="y")
        for tag, colour in (("posted", "#2E7D32"), ("failed", "#CC0000"), ("missed", "#B26A00"),
                            ("running", XP_BLUE)):
            tree.tag_configure(tag, foreground=colour)
        tree.bind("<<TreeviewSelect>>", lambda e: self.show_sched_detail())
        self._sched_tree = tree

    def update_schedule_panel(self):
        waiting = len(self.schedule.pending())
        self.sched_panel.config(text=f"Scheduled posts - {waiting} waiting")

    def refresh_schedule_view(self):
        tree = self._sched_tree
        if tree is None:
            return
        keep = tree.selection()
        tree.delete(*tree.get_children())
        names = {"pending": "Waiting", "running": "Posting now...", "posted": "Posted",
                 "failed": "FAILED", "missed": "Missed"}
        for it in self.schedule.items:
            spec = it["spec"]
            tree.insert("", "end", iid=it["id"], tags=(it["status"],), values=(
                format_when(it), Path(spec["media"]).name,
                " ".join(PLATFORM_ABBR.get(n, n) for n in post_targets(spec)),
                names.get(it["status"], it["status"])))
        still = [k for k in keep if tree.exists(k)]
        if still:
            tree.selection_set(still)
        self.show_sched_detail()

    def _sched_selected(self):
        tree = self._sched_tree
        sel = tree.selection() if tree is not None else ()
        if not sel:
            messagebox.showinfo("Scheduled posts", "Click a post in the list first.")
            return None
        return self.schedule.find(sel[0])

    def show_sched_detail(self):
        tree = self._sched_tree
        sel = tree.selection() if tree is not None else ()
        it = self.schedule.find(sel[0]) if sel else None
        if not it:
            self._sched_detail.set("" if self.schedule.items else
                                   "Nothing scheduled yet. Fill in a post, then press 'Schedule this post...'.")
        elif it["status"] == "failed":
            done = f"  Already sent: {', '.join(it['done'])}." if it.get("done") else ""
            self._sched_detail.set(f"{it['error']}{done}  'Retry failed' sends only what did not go out.")
        elif it["status"] == "posted":
            self._sched_detail.set("Sent: " + ", ".join(it.get("done", [])))
        elif it["status"] == "missed":
            self._sched_detail.set("This was due while SocialPost was closed. Use 'Post now' or "
                                   "'Change time...'.")
        else:
            title = post_title(it["spec"])
            self._sched_detail.set((title + "\n" if title else "") + "  |  ".join(describe_post(it["spec"])))

    def _now(self):
        return datetime.now().replace(second=0, microsecond=0)

    def sched_post_now(self):
        it = self._sched_selected()
        if not it:
            return
        if it["status"] == "failed":
            self.sched_retry()
            return
        if it["status"] not in ("pending", "missed"):
            messagebox.showinfo("Scheduled posts", "That post is already sent or being sent.")
            return
        self.schedule.set_time(it["id"], self._now())
        self._late_asked.add(it["id"])   # you asked for it, so no 'late' question
        self.schedule_changed()
        self.check_schedule()

    def sched_retry(self):
        it = self._sched_selected()
        if not it:
            return
        if it["status"] != "failed":
            messagebox.showinfo("Scheduled posts", "Only failed posts can be retried.")
            return
        it["spec"]["skip"] = list(it.get("done", []))   # do not send twice to platforms that worked
        it["error"] = ""
        self.schedule.set_time(it["id"], self._now())
        self._late_asked.add(it["id"])
        self.schedule_changed()
        self.check_schedule()

    def sched_change_time(self):
        it = self._sched_selected()
        if not it:
            return
        if it["status"] in ("posted", "running"):
            messagebox.showinfo("Scheduled posts", "That post is already sent or being sent.")
            return
        default = Schedule.when(it)
        if default <= datetime.now():
            default = self.next_slot()
        when = self.ask_datetime("Change time", f"New time for:\n\n  {Path(it['spec']['media']).name}", default)
        if when is None:
            return
        if it["status"] == "failed":
            it["spec"]["skip"] = list(it.get("done", []))
        self.schedule.set_time(it["id"], when)
        self.schedule_changed()

    def sched_edit(self):
        """Load the post back into the main form; schedule it again when you are done."""
        it = self._sched_selected()
        if not it:
            return
        if it["status"] not in ("pending", "missed"):
            messagebox.showinfo("Scheduled posts", "Only waiting or missed posts can be edited. "
                                                   "Use 'Retry failed' for failed ones.")
            return
        self.load_spec(it["spec"])
        self._edit_when = Schedule.when(it)
        self.schedule.remove(it["id"])
        self.schedule_changed()
        self.log("Loaded into the form. Change what you need, then press 'Schedule this post...' again.")
        self.lift()

    def sched_delete(self):
        it = self._sched_selected()
        if not it:
            return
        if it["status"] == "running":
            messagebox.showinfo("Scheduled posts", "That post is being sent right now.")
            return
        if messagebox.askyesno("Delete", f"Remove this scheduled post?\n\n  {Path(it['spec']['media']).name}"):
            self.schedule.remove(it["id"])
            self.schedule_changed()

    def sched_clear_done(self):
        for it in [i for i in self.schedule.items if i["status"] == "posted"]:
            self.schedule.remove(it["id"])
        self.schedule_changed()

    # -- Instagram/Facebook login -------------------------------------------
    def _ask_in_main(self, fn):
        """Run fn() on the main thread and wait for the answer (pop-ups asked by the login thread)."""
        box, done = {}, threading.Event()

        def run():
            try:
                box["v"] = fn()
            except Exception as e:  # noqa: BLE001
                box["e"] = e
            finally:
                done.set()
        self.after(0, run)
        done.wait()
        if "e" in box:
            raise box["e"]
        return box.get("v")

    def _modal_window(self, title):
        win = tk.Toplevel(self)
        win.title(title)
        win.configure(bg=XP_BG)
        win.transient(self)
        win.resizable(False, False)
        return win

    def _show_modal(self, win, focus=None):
        win.update_idletasks()
        x = self.winfo_rootx() + (self.winfo_width() - win.winfo_width()) // 2
        win.geometry(f"+{max(x, 0)}+{max(self.winfo_rooty() + 120, 0)}")
        if focus is not None:
            focus.focus_set()
        win.grab_set()
        self._modal = True
        try:
            self.wait_window(win)
        finally:
            self._modal = False

    def _ask_page(self, linked):
        """Pop-up to choose the Facebook Page. Returns the page, or None if cancelled."""
        win = self._modal_window("Choose your Page")
        ttk.Label(win, text="Which Page (with its linked Instagram account) should SocialPost post to?",
                  wraplength=420, justify="left").grid(row=0, column=0, sticky="w", padx=14, pady=(12, 8))
        names = [f"{p['name']}  (Instagram @{p['instagram_business_account'].get('username', '?')})" for p in linked]
        var = tk.StringVar(value=names[0])
        combo = ttk.Combobox(win, textvariable=var, values=names, state="readonly", width=50)
        combo.grid(row=1, column=0, padx=14, pady=4)
        result = {}

        def ok(_event=None):
            result["page"] = linked[names.index(var.get())]
            win.destroy()
        row = ttk.Frame(win)
        row.grid(row=2, column=0, pady=12)
        ttk.Button(row, text="OK", command=ok).pack(side="left", padx=6)
        ttk.Button(row, text="Cancel", command=win.destroy).pack(side="left", padx=6)
        win.bind("<Return>", ok)
        win.bind("<Escape>", lambda e: win.destroy())
        self._show_modal(win, combo)
        return result.get("page")

    def _periodic_login(self):
        """The program may stay open for days, so look at the login every 6 hours."""
        self.run_checks(False)
        self.after(6 * 3600 * 1000, self._periodic_login)

    # -- closing ----------------------------------------------------------
    def on_close(self):
        pend = self.schedule.pending()
        msg = ""
        if self._busy:
            msg += "A post is being sent right now. Closing will cut it off.\n\n"
        if pend:
            msg += (f"{len(pend)} scheduled post{'s are' if len(pend) != 1 else ' is'} waiting "
                    f"(next: {format_when(pend[0])}). SocialPost must stay open to send "
                    f"{'them' if len(pend) != 1 else 'it'}.\n\n")
        if msg and not messagebox.askyesno("Close SocialPost?", msg + "Close anyway?", icon="warning"):
            return
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
