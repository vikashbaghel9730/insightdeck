"""Starts the backend and the frontend together.

APP_HOST and PORT change where the app listens. The backend always stays on this computer only.
"""
import os
import signal
import subprocess
import sys
import time
import urllib.request

from dotenv import load_dotenv

os.chdir(os.path.dirname(os.path.abspath(__file__)))
load_dotenv(".env")  # both parts inherit these settings
host = os.getenv("APP_HOST", "localhost")
# Docker and Render stop the app with SIGTERM. Turn it into a normal exit so both parts are closed.
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

parts = [subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.main:app", "--port", "8000"])]
try:
    for _ in range(60):
        try:
            urllib.request.urlopen("http://127.0.0.1:8000/health", timeout=1)
            break
        except OSError:
            if parts[0].poll() is not None:
                sys.exit("Backend failed to start. Is port 8000 already in use?")
            time.sleep(1)
    else:
        sys.exit("Backend did not start in 60 seconds.")
    parts.append(subprocess.Popen(
        [sys.executable, "-m", "streamlit", "run", "frontend/app.py",
         "--server.address", host, "--server.port", os.getenv("PORT", "8501"),
         "--server.headless", "false" if host == "localhost" else "true",
         "--browser.gatherUsageStats", "false"]))
    # If either part stops, stop the other too, so a server can restart the whole app.
    while all(p.poll() is None for p in parts):
        time.sleep(1)
    sys.exit("The app stopped because one of its two parts closed.")
except KeyboardInterrupt:
    pass
finally:
    for p in parts:
        p.terminate()
    for p in parts:
        p.wait()
