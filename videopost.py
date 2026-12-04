"""
VideoPost - upload one video to YouTube, TikTok and Instagram from one window.
Settings/credentials are read from videopost.env (same folder as this file).
"""
import os
import sys
import shutil
import subprocess
import time
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from pathlib import Path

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
    "yt_tags": "test, videopost",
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
            "privacyStatus": env("YOUTUBE_PRIVACY", "public"),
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
        raise RuntimeError("TIKTOK_ACCESS_TOKEN missing in videopost.env")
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
                # Unaudited TikTok apps can only post SELF_ONLY.
                "privacy_level": env("TIKTOK_PRIVACY", "SELF_ONLY"),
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
    if init.get("error", {}).get("code", "ok") != "ok":
        raise RuntimeError(f"TikTok init failed: {init['error']}")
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


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        first_run_error = create_test_video_if_first_run()
        self.title("VideoPost")
        self.geometry("720x860")
        self.minsize(620, 700)

        pad = {"padx": 12, "pady": 6}

        # Video file
        f = ttk.Frame(self)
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
        t = ttk.LabelFrame(self, text="Post to")
        t.pack(fill="x", **pad)
        self.yt_on, self.tt_on, self.ig_on = tk.BooleanVar(), tk.BooleanVar(), tk.BooleanVar()
        for text, var in (("YouTube", self.yt_on), ("TikTok", self.tt_on), ("Instagram", self.ig_on)):
            ttk.Checkbutton(t, text=text, variable=var, style="Toggle.TCheckbutton",
                            command=self.refresh_state).pack(side="left", padx=14, pady=8)

        # YouTube
        self.yt_frame = ttk.LabelFrame(self, text="YouTube")
        self.yt_frame.pack(fill="x", **pad)
        ttk.Label(self.yt_frame, text="Title").pack(anchor="w", padx=6)
        self.yt_title = LimitedText(self.yt_frame, "", LIMITS["yt_title"], height=1)
        self.yt_title.pack(fill="x", padx=6, pady=(0, 4))
        self.yt_desc = LimitedText(self.yt_frame, "Description", LIMITS["yt_desc"], height=6)
        self.yt_desc.pack(fill="x", padx=6, pady=4)
        self.yt_tags = LimitedText(self.yt_frame, "Tags (comma separated)", LIMITS["yt_tags"], height=2)
        self.yt_tags.pack(fill="x", padx=6, pady=(4, 6))

        # TikTok
        self.tt_frame = ttk.LabelFrame(self, text="TikTok")
        self.tt_frame.pack(fill="x", **pad)
        self.tt_desc = LimitedText(self.tt_frame, "Description", LIMITS["tt_desc"], height=4)
        self.tt_desc.pack(fill="x", padx=6, pady=6)

        # Instagram
        self.ig_frame = ttk.LabelFrame(self, text="Instagram")
        self.ig_frame.pack(fill="x", **pad)
        self.ig_desc = LimitedText(self.ig_frame, "Description", LIMITS["ig_desc"], height=4)
        self.ig_desc.pack(fill="x", padx=6, pady=6)

        # Send + log
        self.send_btn = ttk.Button(self, text="Send", command=self.on_send)
        self.send_btn.pack(**pad)
        self.log_box = tk.Text(self, height=8, state="disabled", bg="#f4f4f4")
        self.log_box.pack(fill="both", expand=True, **pad)

        self.refresh_state()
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
        boxes = {
            "yt_title": self.yt_title, "yt_desc": self.yt_desc, "yt_tags": self.yt_tags,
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
        def toggle(frame, on):
            for w in frame.winfo_children():
                self._set_enabled(w, on)
        toggle(self.yt_frame, self.yt_on.get())
        toggle(self.tt_frame, self.tt_on.get())
        toggle(self.ig_frame, self.ig_on.get())

    def _set_enabled(self, widget, on):
        if isinstance(widget, LimitedText):
            widget.text.config(state="normal" if on else "disabled")
        for child in widget.winfo_children():
            self._set_enabled(child, on)

    def log(self, msg):
        def _w():
            self.log_box.config(state="normal")
            self.log_box.insert("end", msg + "\n")
            self.log_box.see("end")
            self.log_box.config(state="disabled")
        self.after(0, _w)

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
        if self.ig_on.get():
            platforms.append("Instagram")
        if not platforms:
            messagebox.showwarning("Nothing selected", "Turn on at least one platform.")
            return

        n = len(platforms)
        answer = messagebox.askyesno(
            "Confirm post",
            f"Are you sure you wish to post to {n} platform{'s' if n > 1 else ''}?\n\n"
            + "\n".join(f"  - {p}" for p in platforms)
            + (
                "\n\nThis is the TEST video. Instagram posts it publicly as a Reel "
                "(delete it afterwards). YouTube/TikTok use your privacy settings."
                if is_test_video(name) and "Instagram" in platforms else
                ("\n\nThis is the TEST video." if is_test_video(name) else "")
            ),
            icon="question",
        )
        if not answer:
            self.log("Cancelled.")
            return

        data = {
            "yt_title": self.yt_title.get(),
            "yt_desc": self.yt_desc.get(),
            "yt_tags": self.yt_tags.get(),
            "tt_desc": self.tt_desc.get(),
            "ig_desc": self.ig_desc.get(),
        }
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
