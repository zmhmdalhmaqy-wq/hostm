import json
import os
import re
import subprocess
import psutil
import socket
import sys
import hashlib
import secrets
import time
import zipfile
import shutil
import requests
from datetime import datetime, timedelta
import threading
from flask import Flask, send_from_directory, request, jsonify, session, redirect, url_for, make_response, send_file
from huggingface_hub import HfApi, hf_hub_download

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# --- Backup Configuration ---
HF_TOKEN = os.environ.get("HF_TOKEN", "").strip() or None
BACKUP_REPO = "AlliFF/AlliFF-Host-Data"
BACKUP_FILENAME = "alliff_host_backup.zip"
hf_api = HfApi(token=HF_TOKEN) if HF_TOKEN else None
USERS_DIR = os.path.join(BASE_DIR, "USERS")
os.makedirs(USERS_DIR, exist_ok=True)
USERS_FILE = os.path.join(BASE_DIR, "users.json")
REMEMBER_TOKENS_FILE = os.path.join(BASE_DIR, "remember_tokens.json")

# --- مفتاح سري ثابت للجلسات (يُحفظ ولا يتغير عند إعادة التشغيل) ---
SECRET_KEY_FILE = os.path.join(BASE_DIR, "secret_key.txt")
def get_or_create_secret_key():
    if os.path.exists(SECRET_KEY_FILE):
        with open(SECRET_KEY_FILE, "r") as f:
            key = f.read().strip()
            if key:
                return key
    key = secrets.token_hex(32)
    with open(SECRET_KEY_FILE, "w") as f:
        f.write(key)
    return key

def perform_backup():
    """Create a zip of all user data and upload to HF Dataset"""
    if not hf_api:
        print("⚠️ HF_TOKEN not set, skipping backup.")
        return
    try:
        backup_path = os.path.join(os.path.dirname(BASE_DIR), BACKUP_FILENAME)
        with zipfile.ZipFile(backup_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
            if os.path.exists(USERS_DIR):
                for root, dirs, files in os.walk(USERS_DIR):
                    for file in files:
                        file_path = os.path.join(root, file)
                        arcname = os.path.relpath(file_path, BASE_DIR)
                        zipf.write(file_path, arcname)
            for json_file in ["users.json", "remember_tokens.json", "database.json", "secret_key.txt"]:
                file_path = os.path.join(BASE_DIR, json_file)
                if os.path.exists(file_path):
                    zipf.write(file_path, json_file)
        hf_api.upload_file(
            path_or_fileobj=backup_path,
            path_in_repo=BACKUP_FILENAME,
            repo_id=BACKUP_REPO,
            repo_type="dataset",
            commit_message=f"Auto-backup at {datetime.now().isoformat()}"
        )
        print(f"✅ Backup uploaded successfully to {BACKUP_REPO}")
    except Exception as e:
        print(f"❌ Backup failed: {str(e)}")

def restore_backup():
    """Download the latest backup from HF and extract it"""
    if not HF_TOKEN:
        print("⚠️ HF_TOKEN not set, skipping restore.")
        return
    try:
        print("🔄 Attempting to restore backup from Hugging Face...")
        backup_path = hf_hub_download(
            repo_id=BACKUP_REPO,
            filename=BACKUP_FILENAME,
            repo_type="dataset",
            token=HF_TOKEN
        )
        with zipfile.ZipFile(backup_path, 'r') as zipf:
            zipf.extractall(BASE_DIR)
        print("✅ Backup restored successfully!")
    except Exception as e:
        print(f"ℹ️ No backup found or restore failed: {str(e)}")

def trigger_backup():
    """Run backup in a separate thread to avoid blocking"""
    threading.Thread(target=perform_backup).start()

def check_and_restart_servers():
    """Check all running servers for restart schedules and restart if due"""
    while True:
        time.sleep(60) # Check every minute
        for proc_key, proc in list(running_procs.items()):
            if proc.poll() is not None: # Server is not running
                del running_procs[proc_key]
                continue

            username, folder = proc_key.split("_", 1)
            user_servers_dir = get_user_servers_dir(username)
            meta_path = os.path.join(user_servers_dir, folder, "meta.json")

            if os.path.exists(meta_path):
                with open(meta_path, "r", encoding="utf-8") as f: meta = json.load(f)
                schedule_interval = meta.get("restart_schedule")
                last_restart_time_str = meta.get("last_restart_time")

                if schedule_interval and schedule_interval != "none" and last_restart_time_str:
                    last_restart_time = datetime.fromisoformat(last_restart_time_str)
                    now = datetime.now()
                    
                    should_restart = False
                    if schedule_interval.endswith("h"):
                        hours = int(schedule_interval[:-1])
                        if now - last_restart_time >= timedelta(hours=hours):
                            should_restart = True
                    # Add more intervals if needed (e.g., days)

                    if should_restart:
                        print(f"🔄 Restarting server {folder} for user {username} due to schedule.")
                        # Stop the server
                        try:
                            p = psutil.Process(proc.pid)
                            for child in p.children(recursive=True): child.terminate()
                            p.terminate()
                        except: pass
                        del running_procs[proc_key]

                        # Start the server
                        startup = meta.get("startup_file") or "app.py"
                        venv_python = os.path.join(user_servers_dir, folder, ".venv", "bin", "python")
                        if os.path.exists(venv_python):
                            log_file = open(os.path.join(user_servers_dir, folder, "server.log"), "a")
                            new_proc = subprocess.Popen([venv_python, startup], cwd=os.path.join(user_servers_dir, folder), stdout=log_file, stderr=log_file)
                            running_procs[proc_key] = new_proc
                            meta["last_restart_time"] = now.isoformat()
                            with open(meta_path, "w", encoding="utf-8") as f: json.dump(meta, f, indent=2)
                            trigger_backup()
                        else:
                            print(f"❌ Could not restart server {folder}: venv not found.")



restore_backup()
# --- End Backup Configuration ---

app = Flask(__name__, static_folder=BASE_DIR)
# استخدام مفتاح سري ثابت لا يتغير عند إعادة التشغيل
app.secret_key = get_or_create_secret_key()
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)

# بدء thread لمراقبة وإعادة تشغيل السيرفرات
threading.Thread(target=check_and_restart_servers, daemon=True).start()

running_procs = {}

ADMIN_USERNAME = "AlliFF121"
ADMIN_PASSWORD = "123123123"

def init_users_db():
    if not os.path.exists(USERS_FILE):
        with open(USERS_FILE, "w", encoding="utf-8") as f:
            admin_data = {
                ADMIN_USERNAME: {
                    "password": hash_password(ADMIN_PASSWORD),
                    "created_at": datetime.now().isoformat(),
                    "last_login": None,
                    "theme": "premium",
                    "is_admin": True,
                    "ram_limit": "infinite"
                }
            }
            json.dump(admin_data, f, indent=2)
    
def hash_password(password):
    return hashlib.sha256(password.encode()).hexdigest()

def create_remember_token(username):
    if not os.path.exists(REMEMBER_TOKENS_FILE):
        with open(REMEMBER_TOKENS_FILE, "w") as f: json.dump({}, f)
    with open(REMEMBER_TOKENS_FILE, "r") as f: tokens = json.load(f)
    token = secrets.token_urlsafe(32)
    tokens[token] = {"username": username, "expires_at": (datetime.now() + timedelta(days=30)).isoformat()}
    with open(REMEMBER_TOKENS_FILE, "w") as f: json.dump(tokens, f, indent=2)
    return token

def validate_remember_token(token):
    if not os.path.exists(REMEMBER_TOKENS_FILE): return None
    with open(REMEMBER_TOKENS_FILE, "r") as f: tokens = json.load(f)
    if token not in tokens: return None
    if datetime.now() > datetime.fromisoformat(tokens[token]["expires_at"]): return None
    return tokens[token]["username"]

def authenticate_user(username, password):
    init_users_db()
    with open(USERS_FILE, "r") as f: users = json.load(f)
    if username not in users or users[username]["password"] != hash_password(password): 
        return False, "خطأ في البيانات"
    
    # التحقق من البند
    if users[username].get("is_banned"):
        return False, "لا يمكنك التسجيل في الحساب لانه مبند يرجى التواصل مع الادمن"
        
    users[username]["last_login"] = datetime.now().isoformat()
    with open(USERS_FILE, "w") as f: json.dump(users, f, indent=2)
    return True, "تم الدخول"

def is_admin(username):
    init_users_db()
    with open(USERS_FILE, "r") as f: users = json.load(f)
    return users.get(username, {}).get("is_admin", False)

def get_user_servers_dir(username):
    d = os.path.join(USERS_DIR, username, "SERVERS")
    os.makedirs(d, exist_ok=True)
    return d

def sanitize_folder_name(name):
    return re.sub(r"[^A-Za-z0-9\-\_\.]", "", name.strip().replace(" ", "-"))[:200]

def ensure_meta(username, folder):
    user_servers_dir = get_user_servers_dir(username)
    meta_path = os.path.join(user_servers_dir, folder, "meta.json")
    if not os.path.exists(meta_path):
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump({"display_name": folder, "startup_file": "", "restart_schedule": None}, f)
    return meta_path

@app.before_request
def check_remember_token():
    if 'username' not in session:
        token = request.cookies.get('remember_token')
        if token:
            username = validate_remember_token(token)
            if username:
                session['username'] = username
                session.permanent = True

@app.route("/")
def home():
    if 'username' not in session: return redirect(url_for('login_page'))
    if is_admin(session['username']):
        return send_from_directory(BASE_DIR, "admin.html")
    return send_from_directory(BASE_DIR, "index.html")

@app.route("/login")
def login_page():
    if 'username' in session: return redirect(url_for('home'))
    return send_from_directory(BASE_DIR, "login.html")

@app.route("/api/login", methods=["POST"])
def api_login():
    data = request.get_json()
    username = data.get("username", "").strip()
    password = data.get("password", "").strip()
    remember = data.get("remember", False)
    
    success, message = authenticate_user(username, password)
    if success:
        session['username'] = username
        session.permanent = True
        response = make_response(jsonify({"success": True, "message": message}))
        if remember:
            token = create_remember_token(username)
            response.set_cookie('remember_token', token, max_age=30*24*60*60, httponly=True)
        return response
    return jsonify({"success": False, "message": message}), 401

@app.route("/api/logout", methods=["POST"])
def api_logout():
    session.clear()
    response = make_response(jsonify({"success": True}))
    response.set_cookie('remember_token', '', max_age=0)
    return response

@app.route("/api/servers", methods=["GET"])
def get_servers():
    if 'username' not in session: return jsonify([]), 401
    user_servers_dir = get_user_servers_dir(session['username'])
    servers = []
    for folder in os.listdir(user_servers_dir):
        server_path = os.path.join(user_servers_dir, folder)
        if os.path.isdir(server_path):
            meta_path = os.path.join(server_path, "meta.json")
            meta = {}
            if os.path.exists(meta_path):
                with open(meta_path, "r", encoding="utf-8") as f:
                    meta = json.load(f)
            
            proc_key = f"{session['username']}_{folder}"
            is_running = proc_key in running_procs and running_procs[proc_key].poll() is None
            
            # حساب الوقت المتبقي لإعادة التشغيل
            restart_remaining_ms = 0
            restart_remaining_seconds = 0
            schedule_interval = meta.get("schedule_interval", "none")
            next_restart = meta.get("next_restart", "none")
            
            if next_restart and next_restart != "none":
                try:
                    next_restart_time = datetime.fromisoformat(next_restart)
                    now = datetime.now()
                    time_diff = next_restart_time - now
                    if time_diff.total_seconds() > 0:
                        restart_remaining_ms = int(time_diff.total_seconds() * 1000)
                        restart_remaining_seconds = int(time_diff.total_seconds())
                except:
                    pass
            
            servers.append({
                "folder": folder,
                "display_name": meta.get("display_name", folder),
                "status": "Running" if is_running else "Stopped",
                "startup_file": meta.get("startup_file", ""),
                "restart_schedule": meta.get("restart_schedule", "none"),
                "schedule_interval": schedule_interval,
                "last_restart_time": meta.get("last_restart_time"),
                "next_restart": next_restart,
                "restart_remaining_ms": restart_remaining_ms,
                "restart_remaining_seconds": restart_remaining_seconds
            })
    return jsonify(servers)

@app.route("/api/servers", methods=["POST"])
def create_server():
    if 'username' not in session: return jsonify({"success": False}), 401
    data = request.get_json()
    folder = sanitize_folder_name(data.get("folder_name", ""))
    if not folder: return jsonify({"success": False, "message": "اسم المجلد غير صحيح"}), 400
    
    user_servers_dir = get_user_servers_dir(session['username'])
    server_path = os.path.join(user_servers_dir, folder)
    if os.path.exists(server_path): return jsonify({"success": False, "message": "السيرفر موجود بالفعل"}), 400
    
    os.makedirs(server_path, exist_ok=True)
    meta_path = os.path.join(server_path, "meta.json")
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump({"display_name": folder, "startup_file": "", "restart_schedule": "none"}, f, indent=2)
    trigger_backup()
    return jsonify({"success": True})

@app.route("/api/servers/<folder>/meta", methods=["GET"])
def get_server_meta(folder):
    if 'username' not in session: return jsonify({}), 401
    user_servers_dir = get_user_servers_dir(session['username'])
    meta_path = os.path.join(user_servers_dir, folder, "meta.json")
    if os.path.exists(meta_path):
        with open(meta_path, "r", encoding="utf-8") as f:
            return jsonify(json.load(f))
    return jsonify({})

@app.route("/api/servers/<folder>/meta", methods=["POST"])
def update_server_meta(folder):
    if 'username' not in session: return jsonify({"success": False}), 401
    data = request.get_json()
    user_servers_dir = get_user_servers_dir(session['username'])
    meta_path = os.path.join(user_servers_dir, folder, "meta.json")
    
    if os.path.exists(meta_path):
        with open(meta_path, "r", encoding="utf-8") as f:
            meta = json.load(f)
    else:
        meta = {}
    
    meta.update(data)
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)
    trigger_backup()
    return jsonify({"success": True})

@app.route("/api/servers/<folder>/schedule-restart", methods=["POST"])
def schedule_restart(folder):
    if 'username' not in session: return jsonify({"success": False}), 401
    
    data = request.get_json()
    restart_time_str = data.get("restart_time")
    
    user_servers_dir = get_user_servers_dir(session['username'])
    meta_path = os.path.join(user_servers_dir, folder, "meta.json")
    
    with open(meta_path, "r", encoding="utf-8") as f:
        meta = json.load(f)
    
    if restart_time_str == "none":
        meta["next_restart"] = "none"
        meta["restart_schedule"] = "none"
    else:
        meta["next_restart"] = restart_time_str
        restart_time = datetime.fromisoformat(restart_time_str)
        meta["last_restart_time"] = datetime.now().isoformat()
        meta["restart_schedule"] = "custom"
    
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)
    trigger_backup()
    return jsonify({"success": True, "message": "تم تحديث جدول إعادة التشغيل بنجاح"})

@app.route("/api/servers/<folder>/files", methods=["GET"])
def list_files(folder):
    if 'username' not in session: return jsonify([]), 401
    user_servers_dir = get_user_servers_dir(session['username'])
    path = os.path.join(user_servers_dir, folder)
    files = []
    for f in os.listdir(path):
        if f != "meta.json" and f not in ["venv", ".venv"]:
            files.append({"name": f, "is_dir": os.path.isdir(os.path.join(path, f))})
    return jsonify(files)

@app.route("/api/servers/<folder>/files/browse", methods=["POST"])
def browse_files(folder):
    """Browse files in a subdirectory within a server folder"""
    if 'username' not in session: return jsonify({"success": False}), 401
    
    data = request.get_json()
    subpath = data.get("path", "").strip()
    
    # Security: prevent path traversal attacks
    if ".." in subpath or subpath.startswith("/"):
        return jsonify({"success": False, "error": "Invalid path"}), 400
    
    # Protect venv and .venv directories
    if subpath.startswith("venv") or subpath.startswith(".venv") or "/venv" in subpath or "/.venv" in subpath:
        return jsonify({"success": False, "error": "Cannot access venv directory"}), 403
    
    user_servers_dir = get_user_servers_dir(session['username'])
    full_path = os.path.join(user_servers_dir, folder, subpath)
    
    # Verify the path is within the server folder
    if not os.path.abspath(full_path).startswith(os.path.abspath(os.path.join(user_servers_dir, folder))):
        return jsonify({"success": False, "error": "Invalid path"}), 400
    
    if not os.path.isdir(full_path):
        return jsonify({"success": False, "error": "Path is not a directory"}), 400
    
    files = []
    try:
        for f in os.listdir(full_path):
            file_path = os.path.join(full_path, f)
            is_dir = os.path.isdir(file_path)
            files.append({"name": f, "is_dir": is_dir})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500
    
    return jsonify({"success": True, "files": files})

@app.route("/api/servers/<folder>/files/read-nested", methods=["POST"])
def read_nested_file(folder):
    """Read a file from a subdirectory"""
    if 'username' not in session: return jsonify({"success": False}), 401
    
    data = request.get_json()
    filepath = data.get("filepath", "").strip()
    
    # Security checks
    if ".." in filepath or filepath.startswith("/"):
        return jsonify({"success": False, "error": "Invalid path"}), 400
    
    if filepath.startswith("venv") or filepath.startswith(".venv") or "/venv" in filepath or "/.venv" in filepath:
        return jsonify({"success": False, "error": "Cannot access venv directory"}), 403
    
    user_servers_dir = get_user_servers_dir(session['username'])
    full_path = os.path.join(user_servers_dir, folder, filepath)
    
    # Verify the path is within the server folder
    if not os.path.abspath(full_path).startswith(os.path.abspath(os.path.join(user_servers_dir, folder))):
        return jsonify({"success": False, "error": "Invalid path"}), 400
    
    if not os.path.isfile(full_path):
        return jsonify({"success": False, "error": "File not found"}), 404
    
    try:
        with open(full_path, "r", encoding="utf-8") as f:
            content = f.read()
        return jsonify({"success": True, "content": content})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/api/servers/<folder>/files/write-nested", methods=["POST"])
def write_nested_file(folder):
    """Write a file to a subdirectory"""
    if 'username' not in session: return jsonify({"success": False}), 401
    
    data = request.get_json()
    filepath = data.get("filepath", "").strip()
    content = data.get("content", "")
    
    # Security checks
    if ".." in filepath or filepath.startswith("/"):
        return jsonify({"success": False, "error": "Invalid path"}), 400
    
    if filepath.startswith("venv") or filepath.startswith(".venv") or "/venv" in filepath or "/.venv" in filepath:
        return jsonify({"success": False, "error": "Cannot access venv directory"}), 403
    
    user_servers_dir = get_user_servers_dir(session['username'])
    full_path = os.path.join(user_servers_dir, folder, filepath)
    
    # Verify the path is within the server folder
    if not os.path.abspath(full_path).startswith(os.path.abspath(os.path.join(user_servers_dir, folder))):
        return jsonify({"success": False, "error": "Invalid path"}), 400
    
    try:
        # Create parent directories if they don't exist
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        with open(full_path, "w", encoding="utf-8") as f:
            f.write(content)
        trigger_backup()
        return jsonify({"success": True})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/api/servers/<folder>/upload", methods=["POST"])
def upload_to_server(folder):
    if 'username' not in session: return jsonify({"success": False}), 401
    if 'file' not in request.files: return jsonify({"success": False}), 400
    file = request.files['file']
    user_servers_dir = get_user_servers_dir(session['username'])
    path = os.path.join(user_servers_dir, folder, file.filename)
    file.save(path)
    if file.filename.endswith(".zip"):
        with zipfile.ZipFile(path, 'r') as zip_ref:
            zip_ref.extractall(os.path.join(user_servers_dir, folder))
        os.remove(path)
    trigger_backup()
    return jsonify({"success": True})

@app.route("/api/servers/<folder>/action", methods=["POST"])
def server_action(folder):
    if 'username' not in session: 
        print("DEBUG: No username in session, returning 401")
        return jsonify({"success": False, "message": "غير مصرح لك"}), 401
    
    try:
        data = request.get_json()
        action = data.get("action")
        print(f"DEBUG: Received action '{action}' for folder '{folder}' from user '{session['username']}'")

        user_servers_dir = get_user_servers_dir(session['username'])
        server_path = os.path.join(user_servers_dir, folder)
        proc_key = f"{session['username']}_{folder}"

        if action == "start":
            if proc_key in running_procs and running_procs[proc_key].poll() is None:
                print(f"DEBUG: Server {proc_key} is already running.")
                return jsonify({"success": False, "message": "السيرفر يعمل بالفعل"})
            
            meta_path = ensure_meta(session['username'], folder)
            with open(meta_path, "r", encoding="utf-8") as f: meta = json.load(f)
            startup = meta.get("startup_file")
            if not startup:
                py_files = [f for f in os.listdir(server_path) if f.endswith(".py")]
                if not py_files: 
                    print(f"ERROR: No Python files found in {server_path}")
                    return jsonify({"success": False, "message": "لا يوجد ملفات Python"})
                startup = "app.py" if "app.py" in py_files else py_files[0]
            
            venv_dir = os.path.join(server_path, ".venv")
            venv_python = os.path.join(venv_dir, "bin", "python")
            
            if not os.path.exists(venv_python):
                print(f"DEBUG: Creating venv for {proc_key}")
                try:
                    subprocess.run([sys.executable, "-m", "venv", venv_dir], check=True)
                    # إعطاء صلاحيات التنفيذ للمجلد والملفات
                    subprocess.run(["chmod", "-R", "777", venv_dir], check=True)
                    print(f"DEBUG: Venv created and permissions set for {proc_key}")
                except Exception as e:
                    print(f"ERROR: Failed to create venv for {proc_key}: {str(e)}")
                    return jsonify({"success": False, "message": f"فشل إنشاء البيئة الافتراضية: {str(e)}"})

            # التأكد من صلاحيات التنفيذ لملف python قبل كل تشغيل
            try:
                os.chmod(venv_python, 0o777)
            except: pass

            req_path = os.path.join(server_path, "requirements.txt")
            if os.path.exists(req_path):
                print(f"DEBUG: Installing requirements for {proc_key}")
                try:
                    # استخدام pip من داخل venv لتثبيت المتطلبات
                    subprocess.run([venv_python, "-m", "pip", "install", "--upgrade", "pip"], check=True)
                    subprocess.run([venv_python, "-m", "pip", "install", "-r", req_path], cwd=server_path, check=True)
                    print(f"DEBUG: Requirements installed for {proc_key}")
                except Exception as e:
                    print(f"ERROR: Failed to install requirements for {proc_key}: {str(e)}")
                    return jsonify({"success": False, "message": f"فشل تثبيت المتطلبات: {str(e)}"})

            log_file_path = os.path.join(server_path, "server.log")
            print(f"DEBUG: Starting server {proc_key} with startup file {startup}, logging to {log_file_path}")
            try:
                log_file = open(log_file_path, "a") # Use 'a' for append mode
                proc = subprocess.Popen([venv_python, startup], cwd=server_path, stdout=log_file, stderr=log_file)
                running_procs[proc_key] = proc
                print(f"DEBUG: Server {proc_key} started with PID {proc.pid}")
                return jsonify({"success": True})
            except Exception as e:
                print(f"ERROR: Failed to start server {proc_key}: {str(e)}")
                return jsonify({"success": False, "message": f"فشل تشغيل السيرفر: {str(e)}"})

        elif action == "stop":
            if proc_key in running_procs:
                proc = running_procs[proc_key]
                print(f"DEBUG: Stopping server {proc_key} with PID {proc.pid}")
                try:
                    p = psutil.Process(proc.pid)
                    for child in p.children(recursive=True): child.terminate()
                    p.terminate()
                    print(f"DEBUG: Server {proc_key} stopped.")
                except psutil.NoSuchProcess: 
                    print(f"DEBUG: Process {proc.pid} not found, likely already stopped.")
                except Exception as e:
                    print(f"ERROR: Failed to stop server {proc_key}: {str(e)}")
                    return jsonify({"success": False, "message": f"فشل إيقاف السيرفر: {str(e)}"})
                finally:
                    del running_procs[proc_key]
                return jsonify({"success": True})
            print(f"DEBUG: Server {proc_key} not running, cannot stop.")
            return jsonify({"success": False, "message": "السيرفر غير مشغل"})
        
        elif action == "restart":
            print(f"DEBUG: Restarting server {proc_key}")
            # Stop
            if proc_key in running_procs:
                proc = running_procs[proc_key]
                print(f"DEBUG: Stopping server {proc_key} for restart.")
                try:
                    p = psutil.Process(proc.pid)
                    for child in p.children(recursive=True): child.terminate()
                    p.terminate()
                except psutil.NoSuchProcess:
                    print(f"DEBUG: Process {proc.pid} not found during restart stop, likely already stopped.")
                except Exception as e:
                    print(f"ERROR: Failed to stop server {proc_key} during restart: {str(e)}")
                    return jsonify({"success": False, "message": f"فشل إعادة تشغيل السيرفر (إيقاف): {str(e)}"})
                finally:
                    del running_procs[proc_key]
            else:
                print(f"DEBUG: Server {proc_key} not running, starting it directly.")

            # Start
            meta_path = ensure_meta(session['username'], folder)
            with open(meta_path, "r", encoding="utf-8") as f: meta = json.load(f)
            startup = meta.get("startup_file")
            if not startup:
                py_files = [f for f in os.listdir(server_path) if f.endswith(".py")]
                if not py_files: 
                    print(f"ERROR: No Python files found in {server_path} for restart.")
                    return jsonify({"success": False, "message": "لا يوجد ملفات Python لإعادة التشغيل"})
                startup = "app.py" if "app.py" in py_files else py_files[0]
            
            venv_dir = os.path.join(server_path, ".venv")
            venv_python = os.path.join(venv_dir, "bin", "python")
            
            if not os.path.exists(venv_python):
                print(f"DEBUG: Creating venv for {proc_key} during restart.")
                try:
                    subprocess.run([sys.executable, "-m", "venv", venv_dir], check=True)
                    subprocess.run(["chmod", "-R", "777", venv_dir], check=True)
                except Exception as e:
                    print(f"ERROR: Failed to create venv for {proc_key} during restart: {str(e)}")
                    return jsonify({"success": False, "message": f"فشل إنشاء البيئة الافتراضية لإعادة التشغيل: {str(e)}"})

            try:
                os.chmod(venv_python, 0o777)
            except: pass

            req_path = os.path.join(server_path, "requirements.txt")
            if os.path.exists(req_path):
                print(f"DEBUG: Installing requirements for {proc_key} during restart.")
                try:
                    subprocess.run([venv_python, "-m", "pip", "install", "--upgrade", "pip"], check=True)
                    subprocess.run([venv_python, "-m", "pip", "install", "-r", req_path], cwd=server_path, check=True)
                except Exception as e:
                    print(f"ERROR: Failed to install requirements for {proc_key} during restart: {str(e)}")
                    return jsonify({"success": False, "message": f"فشل تثبيت المتطلبات لإعادة التشغيل: {str(e)}"})

            log_file_path = os.path.join(server_path, "server.log")
            print(f"DEBUG: Starting server {proc_key} for restart, logging to {log_file_path}")
            try:
                log_file = open(log_file_path, "a")
                proc = subprocess.Popen([venv_python, startup], cwd=server_path, stdout=log_file, stderr=log_file)
                running_procs[proc_key] = proc
                print(f"DEBUG: Server {proc_key} restarted with PID {proc.pid}")
                return jsonify({"success": True})
            except Exception as e:
                print(f"ERROR: Failed to start server {proc_key} during restart: {str(e)}")
                return jsonify({"success": False, "message": f"فشل تشغيل السيرفر لإعادة التشغيل: {str(e)}"})

        else:
            print(f"ERROR: Unknown action '{action}' received.")
            return jsonify({"success": False, "message": "إجراء غير معروف"}), 400

    except Exception as e:
        print(f"CRITICAL ERROR in server_action: {str(e)}")
        import traceback
        traceback.print_exc()
        return jsonify({"success": False, "message": f"خطأ داخلي في الخادم: {str(e)}"}), 500

    return jsonify({"success": False, "message": "أمر غير معروف"})

@app.route("/api/servers/<folder>/status", methods=["GET"])
def server_status(folder):
    if 'username' not in session: return jsonify({}), 401
    proc_key = f"{session['username']}_{folder}"
    is_running = proc_key in running_procs and running_procs[proc_key].poll() is None
    cpu = 0
    mem = 0
    if is_running:
        try:
            p = psutil.Process(running_procs[proc_key].pid)
            cpu = p.cpu_percent(interval=0.1)
            mem = p.memory_info().rss / (1024 * 1024)
            
            # RAM limit check
            init_users_db()
            with open(USERS_FILE, "r") as f: users = json.load(f)
            user_data = users.get(session["username"], {})
            ram_limit_str = user_data.get("ram_limit", "1GB")

            if ram_limit_str != "infinite":
                ram_limit_mb = 1024 # Default to 1GB
                if ram_limit_str.endswith("GB"):
                    ram_limit_mb = float(ram_limit_str[:-2]) * 1024
                elif ram_limit_str.endswith("MB"):
                    ram_limit_mb = float(ram_limit_str[:-2])
                
                if mem > ram_limit_mb:
                    # بند المستخدم تلقائياً عند تجاوز الحد بشكل كبير (مثلاً 1.5 ضعف الحد)
                    if mem > (ram_limit_mb * 1.5):
                        init_users_db()
                        with open(USERS_FILE, "r") as f: users = json.load(f)
                        if session['username'] in users:
                            users[session['username']]["is_banned"] = True
                            with open(USERS_FILE, "w") as f: json.dump(users, f, indent=2)
                            print(f"AUTO-BAN: User {session['username']} banned for high RAM usage: {mem}MB")
                    
                    # Stop the server if RAM limit exceeded
                    try:
                        for child in p.children(recursive=True): child.terminate()
                        p.terminate()
                    except: pass
                    del running_procs[proc_key]
                    is_running = False # Update status
                    # Optionally log this event
                    user_servers_dir = get_user_servers_dir(session['username'])
                    with open(os.path.join(user_servers_dir, folder, "server.log"), "a") as f:
                        f.write(f"\n[ERROR] Server stopped due to RAM usage exceeding {ram_limit_str} limit.\n")

        except: pass
    
    user_servers_dir = get_user_servers_dir(session['username'])
    log_path = os.path.join(user_servers_dir, folder, "server.log")
    logs = ""
    if os.path.exists(log_path):
        with open(log_path, "r") as f: logs = f.read()[-5000:]
    
    # حساب الوقت المتبقي لإعادة التشغيل
    restart_remaining_ms = 0
    restart_remaining_seconds = 0
    schedule_interval = "none"
    next_restart = "none"
    
    meta_path = os.path.join(user_servers_dir, folder, "meta.json")
    if os.path.exists(meta_path):
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                meta = json.load(f)
            schedule_interval = meta.get("schedule_interval", "none")
            next_restart = meta.get("next_restart", "none")
            
            if next_restart and next_restart != "none":
                from datetime import timezone
                try:
                    next_restart_time = datetime.fromisoformat(next_restart)
                    now = datetime.now(timezone.utc)
                    time_diff = next_restart_time - now
                    if time_diff.total_seconds() > 0:
                        restart_remaining_ms = int(time_diff.total_seconds() * 1000)
                        restart_remaining_seconds = int(time_diff.total_seconds())
                except:
                    pass
        except:
            pass
    
    return jsonify({"status": "Running" if is_running else "Stopped", "cpu": round(cpu, 1), "memory": round(mem, 1), "logs": logs, "ram_limit": ram_limit_str if 'ram_limit_str' in locals() else '1GB', "schedule_interval": schedule_interval, "next_restart": next_restart, "restart_remaining_ms": restart_remaining_ms, "restart_remaining_seconds": restart_remaining_seconds})

@app.route("/api/servers/<folder>/files/write", methods=["POST"])
def write_file_api(folder):
    if 'username' not in session: return jsonify({"success": False}), 401
    data = request.get_json()
    filename = data.get("filename")
    content = data.get("content")
    user_servers_dir = get_user_servers_dir(session['username'])
    path = os.path.join(user_servers_dir, folder, filename)
    with open(path, "w", encoding="utf-8") as f: f.write(content)
    trigger_backup()
    return jsonify({"success": True})

@app.route("/api/servers/<folder>/files/read", methods=["POST"])
def read_file_api(folder):
    if 'username' not in session: return jsonify({"success": False}), 401
    filename = request.get_json().get("filename")
    user_servers_dir = get_user_servers_dir(session['username'])
    path = os.path.join(user_servers_dir, folder, filename)
    if not os.path.exists(path): return jsonify({"success": False})
    with open(path, "r", encoding="utf-8") as f: content = f.read()
    return jsonify({"success": True, "content": content})

@app.route("/api/servers/<folder>/delete", methods=["POST"])
def delete_server_api(folder):
    if 'username' not in session: return jsonify({"success": False}), 401
    user_servers_dir = get_user_servers_dir(session['username'])
    path = os.path.join(user_servers_dir, folder)
    if os.path.exists(path):
        proc_key = f"{session['username']}_{folder}"
        if proc_key in running_procs:
            try:
                p = psutil.Process(running_procs[proc_key].pid)
                for child in p.children(recursive=True): child.terminate()
                p.terminate()
            except: pass
            del running_procs[proc_key]
        shutil.rmtree(path)
        trigger_backup()
        return jsonify({"success": True})
    return jsonify({"success": False})

@app.route("/api/servers/<folder>/files/delete", methods=["POST"])
def delete_file_api(folder):
    if 'username' not in session: return jsonify({"success": False}), 401
    filename = request.get_json().get("filename")
    user_servers_dir = get_user_servers_dir(session['username'])
    p = os.path.join(user_servers_dir, folder, filename)
    if os.path.isfile(p): os.remove(p)
    elif os.path.isdir(p): shutil.rmtree(p)
    trigger_backup()
    return jsonify({"success": True})

@app.route("/api/servers/<folder>/files/edit", methods=["POST"])
def edit_file_api(folder):
    if 'username' not in session: return jsonify({"success": False}), 401
    data = request.get_json()
    filename = data.get("filename")
    content = data.get("content")
    user_servers_dir = get_user_servers_dir(session['username'])
    path = os.path.join(user_servers_dir, folder, filename)
    with open(path, "w", encoding="utf-8") as f: f.write(content)
    trigger_backup()
    return jsonify({"success": True})

# ===== PROXY API - تمرير الروابط والـ Query Strings =====
@app.route("/proxy/<port>/<path:path>", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
def proxy(port, path):
    """
    تمرير الطلبات إلى السيرفرات المحلية
    مثال: /proxy/8000/api/spam?user_id=12345678
    """
    try:
        port = int(port)
        if port < 1024 or port > 65535:
            return jsonify({"error": "Invalid port"}), 400
        
        # بناء الرابط الكامل مع الـ Query String
        query_string = request.query_string.decode('utf-8')
        url = f"http://localhost:{port}/{path}"
        if query_string:
            url += f"?{query_string}"
        
        # تمرير الرأس والبيانات
        headers = {key: value for key, value in request.headers if key != 'Host'}
        
        if request.method == "GET":
            resp = requests.get(url, headers=headers, timeout=30)
        elif request.method == "POST":
            resp = requests.post(url, data=request.get_data(), headers=headers, timeout=30)
        elif request.method == "PUT":
            resp = requests.put(url, data=request.get_data(), headers=headers, timeout=30)
        elif request.method == "DELETE":
            resp = requests.delete(url, headers=headers, timeout=30)
        elif request.method == "PATCH":
            resp = requests.patch(url, data=request.get_data(), headers=headers, timeout=30)
        
        # إرسال الرد
        response = make_response(resp.content)
        response.status_code = resp.status_code
        for key, value in resp.headers.items():
            if key.lower() not in ['content-encoding', 'content-length']:
                response.headers[key] = value
        return response
    
    except ValueError:
        return jsonify({"error": "Invalid port number"}), 400
    except requests.exceptions.Timeout:
        return jsonify({"error": "Request timeout"}), 504
    except requests.exceptions.ConnectionError:
        return jsonify({"error": "Connection refused"}), 503
    except Exception as e:
        return jsonify({"error": str(e)}), 500

# ===== API: المستخدم الحالي =====
@app.route("/api/current_user", methods=["GET"])
def get_current_user():
    if 'username' not in session:
        return jsonify({"success": False, "message": "غير مسجل"}), 401
    return jsonify({"success": True, "username": session['username']})

# ===== API: خطة المستخدم =====
@app.route("/api/user/plan", methods=["GET"])
def get_user_plan():
    if 'username' not in session:
        return jsonify({"success": False}), 401
    init_users_db()
    with open(USERS_FILE, "r") as f:
        users = json.load(f)
    user_data = users.get(session['username'], {})
    user_servers_dir = get_user_servers_dir(session['username'])
    servers_count = len([d for d in os.listdir(user_servers_dir) if os.path.isdir(os.path.join(user_servers_dir, d))]) if os.path.exists(user_servers_dir) else 0
    expiry_date = user_data.get("expiry_date", None)
    is_permanent = user_data.get("is_permanent", True) or (expiry_date is None)
    max_servers = user_data.get("max_servers", None)
    return jsonify({"success": True, "username": session['username'], "is_permanent": is_permanent, "expiry_date": expiry_date, "servers_count": servers_count, "max_servers": max_servers})

# ===== API: جدول إعادة التشغيل =====
@app.route("/api/servers/<folder>/set_restart_schedule", methods=["POST"])
def set_restart_schedule(folder):
    if 'username' not in session:
        return jsonify({"success": False}), 401
    data = request.get_json()
    schedule_interval = data.get("schedule_interval", "none")
    user_servers_dir = get_user_servers_dir(session['username'])
    meta_path = os.path.join(user_servers_dir, folder, "meta.json")
    if not os.path.exists(meta_path):
        return jsonify({"success": False, "message": "السيرفر غير موجود"}), 404
    with open(meta_path, "r", encoding="utf-8") as f:
        meta = json.load(f)
    meta["restart_schedule"] = schedule_interval
    meta["schedule_interval"] = schedule_interval
    if schedule_interval != "none":
        # استخدام UTC لتجنب مشاكل المناطق الزمنية
        from datetime import timezone
        now_utc = datetime.now(timezone.utc)
        meta["last_restart_time"] = now_utc.isoformat()
        interval_ms = {"1h": 3600000, "6h": 21600000, "12h": 43200000, "24h": 86400000}
        ms = interval_ms.get(schedule_interval, 0)
        if ms > 0:
            next_restart = now_utc + timedelta(milliseconds=ms)
            meta["next_restart"] = next_restart.isoformat()
            meta["restart_remaining_ms"] = ms
        else:
            meta["next_restart"] = "none"
    else:
        meta["next_restart"] = "none"
        meta["restart_remaining_ms"] = 0
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)
    trigger_backup()
    return jsonify({"success": True})

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=7860)
