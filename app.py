import os, re, uuid, threading, time, tempfile
from flask import Flask, render_template, request, jsonify, send_file, abort
import yt_dlp

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024
JOBS = {}
LOCK = threading.Lock()
DOWNLOAD_DIR = os.environ.get("DOWNLOAD_DIR", "/tmp/insta-vault")
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

ALLOWED_HOSTS = {"instagram.com", "www.instagram.com", "m.instagram.com"}

def valid_instagram_url(value):
    from urllib.parse import urlparse
    try:
        p = urlparse(value.strip())
        host = (p.hostname or "").lower()
        return p.scheme == "https" and host in ALLOWED_HOSTS and bool(re.match(r"^/(reel|p|tv)/[A-Za-z0-9_-]+", p.path))
    except Exception:
        return False

def run_download(job_id, url):
    filepath = os.path.join(DOWNLOAD_DIR, job_id + ".mp4")
    def hook(data):
        with LOCK:
            job = JOBS.get(job_id)
            if not job: return
            status = data.get("status")
            if status == "downloading":
                total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
                done = data.get("downloaded_bytes") or 0
                job["progress"] = min(99, int(done * 100 / total)) if total else 0
                job["state"] = "downloading"
            elif status == "finished":
                job["progress"] = 100
                job["state"] = "processing"
    opts = {
        "outtmpl": filepath,
        "format": "best[ext=mp4]/best",
        "merge_output_format": "mp4",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "socket_timeout": 20,
        "max_filesize": 150 * 1024 * 1024,
        "progress_hooks": [hook],
        "restrictfilenames": True,
    }
    cookie_file = os.environ.get("INSTAGRAM_COOKIES_FILE")
    if cookie_file and os.path.isfile(cookie_file):
        opts["cookiefile"] = cookie_file
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            actual = ydl.prepare_filename(info)
            if not os.path.exists(actual):
                base = os.path.splitext(actual)[0] + ".mp4"
                actual = base if os.path.exists(base) else actual
        if not os.path.exists(actual):
            raise RuntimeError("لم يتم العثور على ملف الفيديو بعد اكتمال التنزيل.")
        with LOCK:
            JOBS[job_id].update(state="complete", progress=100, filename=actual,
                                title=(info.get("title") or "Instagram video")[:100])
    except Exception as e:
        with LOCK:
            JOBS[job_id].update(state="error", error=str(e)[:350])

@app.get("/")
def index():
    return render_template("index.html")

@app.post("/api/download")
def start_download():
    payload = request.get_json(silent=True) or {}
    url = (payload.get("url") or "").strip()
    if not valid_instagram_url(url):
        return jsonify(error="أدخل رابط منشور أو Reel صالحاً من Instagram يبدأ بـ https://"), 400
    job_id = uuid.uuid4().hex
    with LOCK:
        JOBS[job_id] = {"state": "queued", "progress": 0, "created": time.time()}
    threading.Thread(target=run_download, args=(job_id, url), daemon=True).start()
    return jsonify(job_id=job_id)

@app.get("/api/status/<job_id>")
def status(job_id):
    with LOCK:
        job = JOBS.get(job_id)
        if not job: return jsonify(error="انتهت صلاحية المهمة أو لم يتم العثور عليها."), 404
        data = {k:v for k,v in job.items() if k not in ("filename",)}
        if job.get("state") == "complete":
            data["download_url"] = f"/api/file/{job_id}"
        return jsonify(data)

@app.get("/api/file/<job_id>")
def get_file(job_id):
    with LOCK:
        job = JOBS.get(job_id)
        path = job.get("filename") if job and job.get("state") == "complete" else None
    if not path or not os.path.isfile(path): abort(404)
    return send_file(path, as_attachment=True, download_name="insta-vault-video.mp4")

@app.get("/health")
def health():
    return {"status": "ok"}

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
