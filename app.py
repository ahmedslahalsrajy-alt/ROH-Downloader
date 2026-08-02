import os
import re
import threading
import time
import uuid
from datetime import datetime

from flask import Flask, jsonify, render_template, request, send_from_directory
import yt_dlp

app = Flask(__name__)

DOWNLOAD_DIR = os.path.join(os.getcwd(), "downloads")
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

TASKS = {}
LOCK = threading.Lock()


class DownloadCancelled(Exception):
    pass


class DownloadPaused(Exception):
    pass


def task_template(task_id: str, url: str):
    return {
        "id": task_id,
        "url": url,
        "status": "queued",
        "progress": 0,
        "speed": 0,
        "eta": 0,
        "filename": "",
        "error": "",
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "stop_event": threading.Event(),
    }


def update_task(task_id: str, **kwargs):
    with LOCK:
        task = TASKS.setdefault(task_id, task_template(task_id, ""))
        for key, value in kwargs.items():
            task[key] = value
        task["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        return task


def list_downloaded_files():
    files = []
    for entry in sorted(os.listdir(DOWNLOAD_DIR), reverse=True):
        full_path = os.path.join(DOWNLOAD_DIR, entry)
        if os.path.isfile(full_path):
            files.append({
                "name": entry,
                "size": os.path.getsize(full_path),
                "path": f"/download/{entry}",
                "modified": datetime.fromtimestamp(os.path.getmtime(full_path)).strftime("%Y-%m-%d %H:%M:%S")
            })
    return files


def safe_filename(name: str, fallback: str = "video"):
    clean = re.sub(r"[^a-zA-Z0-9_\- ]+", " ", name or fallback)
    clean = re.sub(r"\s+", " ", clean).strip()
    return clean[:80] or fallback


def task_progress_hook(task_id):
    def hook(data):
        task = TASKS.get(task_id)
        if task is None:
            return

        if task.get("stop_event") and task["stop_event"].is_set():
            raise DownloadPaused()

        status = data.get("status")
        if status == "downloading":
            total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
            downloaded = data.get("downloaded_bytes") or 0
            progress = round((downloaded / total) * 100, 2) if total else 0
            update_task(task_id, status="downloading", progress=progress, speed=data.get("speed") or 0, eta=data.get("eta") or 0)
        elif status == "finished":
            update_task(task_id, status="completed", progress=100)
        elif status == "error":
            update_task(task_id, status="error", error=(data.get("error") or "حدث خطأ أثناء التحميل"))
    return hook


def run_download(task_id: str, url: str):
    task = TASKS.get(task_id)
    if not task:
        return

    try:
        update_task(task_id, status="downloading", progress=0, error="")
        output_template = os.path.join(DOWNLOAD_DIR, f"{task_id}_%(title)s.%(ext)s")

        ydl_opts = {
            "outtmpl": output_template,
            "noplaylist": True,
            "nocheckcertificate": True,
            "quiet": True,
            "no_warnings": True,
            "progress_hooks": [task_progress_hook(task_id)],
            "retries": 10,
            "fragment_retries": 10,
            "socket_timeout": 30,
        }

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            title = info.get("title", "video") if isinstance(info, dict) else "video"
            final_filename = safe_filename(title)
            update_task(task_id, filename=final_filename, status="completed", progress=100)

        for item in os.listdir(DOWNLOAD_DIR):
            if item.startswith(f"{task_id}_") and item.endswith((".mp4", ".mkv", ".webm", ".mp3", ".m4a")):
                final_name = item.replace(f"{task_id}_", "")
                update_task(task_id, filename=final_name)
                break

    except DownloadPaused:
        update_task(task_id, status="paused")
    except DownloadCancelled:
        update_task(task_id, status="cancelled")
    except Exception as exc:
        update_task(task_id, status="error", error=str(exc))


def pause_task(task_id: str):
    task = TASKS.get(task_id)
    if task is None:
        return {"error": "task not found"}
    task["stop_event"].set()
    update_task(task_id, status="paused")
    return {"status": "paused", "id": task_id}


def resume_task(task_id: str):
    task = TASKS.get(task_id)
    if task is None:
        return {"error": "task not found"}
    task["stop_event"].clear()
    update_task(task_id, status="downloading", progress=max(task.get("progress", 0), 0))
    threading.Thread(target=run_download, args=(task_id, task["url"]), daemon=True).start()
    return {"status": "resumed", "id": task_id}


def cancel_task(task_id: str):
    task = TASKS.get(task_id)
    if task is None:
        return {"error": "task not found"}
    task["stop_event"].set()
    update_task(task_id, status="cancelled")

    prefix = f"{task_id}_"
    for item in os.listdir(DOWNLOAD_DIR):
        if item.startswith(prefix):
            try:
                os.remove(os.path.join(DOWNLOAD_DIR, item))
            except OSError:
                pass

    return {"status": "cancelled", "id": task_id}


@app.route('/')
def index():
    return render_template('index.html')


@app.route('/downloads')
def downloads_page():
    return render_template('downloads.html', files=list_downloaded_files())


@app.route('/download/<path:filename>')
def download_file(filename):
    return send_from_directory(DOWNLOAD_DIR, filename, as_attachment=True)


@app.route('/health')
def health():
    return jsonify({
        "status": "ok",
        "service": "ROH Downloader",
        "free_plan": True,
        "bot": "Telegram Bot",
        "download_dir": DOWNLOAD_DIR,
    })


@app.route('/robots.txt')
def robots_txt():
    return send_from_directory(os.path.join(app.root_path), 'robots.txt', mimetype='text/plain')


@app.route('/sitemap.xml')
def sitemap_xml():
    return send_from_directory(os.path.join(app.root_path), 'sitemap.xml', mimetype='application/xml')


@app.route('/api/tasks')
def tasks_api():
    return jsonify({"tasks": list(TASKS.values())})


@app.route('/api/download', methods=['POST'])
def add_download_task():
    payload = request.get_json(silent=True) or {}
    url = (payload.get("url") or "").strip()
    if not url:
        return jsonify({"error": "يرجى إدخال رابط الفيديو."}), 400

    task_id = str(uuid.uuid4())[:8]
    TASKS[task_id] = task_template(task_id, url)
    update_task(task_id, url=url)

    thread = threading.Thread(target=run_download, args=(task_id, url), daemon=True)
    thread.start()

    return jsonify({"success": True, "task": TASKS[task_id]})


@app.route('/api/task/<task_id>/pause', methods=['POST'])
def pause_api(task_id):
    return jsonify(pause_task(task_id))


@app.route('/api/task/<task_id>/resume', methods=['POST'])
def resume_api(task_id):
    return jsonify(resume_task(task_id))


@app.route('/api/task/<task_id>/cancel', methods=['POST'])
def cancel_api(task_id):
    return jsonify(cancel_task(task_id))


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=True)
