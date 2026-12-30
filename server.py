#!/usr/bin/env python3
"""Lokaler Server: liefert die Seite aus und erneuert die Daten alle 3 Stunden."""
import http.server, json, os, subprocess, sys, threading, time, webbrowser
HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data", "data.js")
PORT, MAX_AGE = 8765, 3 * 3600
FILES = {"/": ("index.html", "text/html"), "/index.html": ("index.html", "text/html"), "/data/data.js": ("data/data.js", "text/javascript"),
         "/s/": ("data/mini.html", "text/html"), "/s/sms.txt": ("data/mini.txt", "text/plain")}
lock = threading.Lock()
state = dict(running=False, error=None)


def age():
    return time.time() - os.path.getmtime(DATA) if os.path.exists(DATA) else 1e9


def refresh():
    if not lock.acquire(blocking=False):
        return
    state.update(running=True, error=None)
    try:
        r = subprocess.run([sys.executable, os.path.join(HERE, "update.py")], capture_output=True, text=True, timeout=900)
        print(r.stdout[-1500:], r.stderr[-1500:])
        if r.returncode:
            state["error"] = (r.stderr.strip().split("\n") or ["Unbekannter Fehler"])[-1][:300]
    except Exception as e:
        state["error"] = str(e)[:300]
    finally:
        state["running"] = False
        lock.release()


def auto():
    while True:
        if age() > MAX_AGE:
            refresh()
        time.sleep(300)


class Handler(http.server.BaseHTTPRequestHandler):
    def send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/api/status":
            return self.send(200, json.dumps(dict(state, mtime=int(time.time() - age()))).encode(), "application/json")
        f = FILES.get(p)
        if not f or not os.path.exists(os.path.join(HERE, f[0])):
            return self.send(404, b"nicht gefunden", "text/plain")
        self.send(200, open(os.path.join(HERE, f[0]), "rb").read(), f[1])

    def do_POST(self):
        if self.path != "/api/refresh" or self.headers.get("X-Falun") != "1":
            return self.send(403, b"{}", "application/json")
        threading.Thread(target=refresh, daemon=True).start()
        self.send(202, b"{}", "application/json")

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    threading.Thread(target=auto, daemon=True).start()
    print("Falun-Wetter: http://localhost:%d  (Beenden mit Ctrl+C)" % PORT)
    if "--no-open" not in sys.argv:
        webbrowser.open("http://localhost:%d" % PORT)
    http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
