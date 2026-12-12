"""Local settings UI + JSON API (bound to 127.0.0.1 only)."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import usb



def serve(manager, port):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, obj, code=200):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > 1_000_000:
                raise ValueError("body too large")
            return json.loads(self.rfile.read(n) or b"{}")

        def _same_origin(self):
            # Block drive-by requests from web pages in the browser
            origin = self.headers.get("Origin")
            host = self.headers.get("Host", "")
            return origin is None or origin.endswith("//" + host)

        def do_GET(self):
            p = self.path.split("?")[0]
            if p in ("/", "/index.html"):
                body = b"mobad's settings are in the mobad app (run: mobad ui). This port serves its JSON API.\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif p == "/api/state":
                self._json(manager.status())
            elif p == "/api/config":
                self._json(manager.cfg.data)
            elif p == "/api/log":
                self._json(list(manager.logs))
            elif p == "/api/usb":
                self._json([d.to_dict() for d in usb.list_devices()])
            else:
                self._json({"error": "not found"}, 404)

        def do_POST(self):
            if not self._same_origin():
                return self._json({"error": "cross-origin request refused"}, 403)
            p = self.path.split("?")[0]
            try:
                body = self._body()
                if p == "/api/config":
                    manager.apply_config(body)
                    return self._json({"ok": True, "config": manager.cfg.data})
                if p == "/api/rumble":
                    manager.rumble_test(body.get("side", "both"))
                    return self._json({"ok": True})
                if p == "/api/calibrate":
                    return self._json({"ok": True, "wizard": manager.calibrate(body.get("action", ""))})
                if p == "/api/macro":
                    return self._json({"ok": True, "steps": manager.macro_record(body.get("action", ""))})
                if p == "/api/profile":
                    return self._json({"ok": True, **manager.profile(body.get("action", ""), body.get("name"),
                                                                     body.get("rename_to"))})
                if p == "/api/reconnect":
                    manager.reconnect()
                    return self._json({"ok": True})
                self._json({"error": "not found"}, 404)
            except Exception as e:
                self._json({"ok": False, "error": str(e)}, 400)

    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.daemon_threads = True
    try:
        httpd.serve_forever()
    except Exception as e:
        manager.log(f"Web UI stopped: {e}")
