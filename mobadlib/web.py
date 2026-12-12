"""The service's local JSON API (bound to 127.0.0.1 only), used by the settings app and `mobad status`.

It has no authentication: any program on this PC can use it. Web pages can't: requests must name
127.0.0.1/localhost as their Host (which defeats DNS rebinding), and POSTs must carry the
X-Mobad-Client header, which a browser won't send cross-origin without a CORS preflight that this
server never grants."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import usb



CLIENT_HEADER = "X-Mobad-Client"
MAX_BODY = 1_000_000


def serve(manager, port):
    from .daemon import ProfileConflict
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        timeout = 10  # a stalled client can't hold a handler thread forever

        def log_message(self, *a):
            pass

        def _host_ok(self):
            return self.headers.get("Host", "").lower() in allowed_hosts

        def _json(self, obj, code=200):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _body(self):
            if self.headers.get("Transfer-Encoding"):
                raise ValueError("send the body with a Content-Length")
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise ValueError("bad Content-Length") from None
            if not 0 <= n <= MAX_BODY:
                raise ValueError("body too large" if n > 0 else "bad Content-Length")
            data = self.rfile.read(n) if n else b""
            if len(data) != n:
                raise ValueError("body ended early")
            return json.loads(data or b"{}")

        def _allowed(self):
            # Refuse web pages: DNS-rebinding hosts, and cross-origin requests (which can't set our header)
            if not self._host_ok():
                return "unexpected Host"
            origin = self.headers.get("Origin")
            if origin is not None and origin not in ("http://" + h for h in allowed_hosts):
                return "cross-origin request refused"
            return None

        def do_GET(self):
            why = self._allowed()
            if why:
                return self._json({"error": why}, 403)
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
            why = self._allowed() or (None if self.headers.get(CLIENT_HEADER) else f"missing {CLIENT_HEADER} header")
            if why:
                self.close_connection = True
                return self._json({"error": why}, 403)
            p = self.path.split("?")[0]
            try:
                body = self._body()
                if not isinstance(body, dict):
                    raise ValueError("the request body must be a JSON object")
                if p == "/api/config":
                    manager.apply_config(body, from_api=True)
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
            except ProfileConflict as e:
                self._json({"ok": False, "conflict": True, "error": str(e)}, 409)
            except Exception as e:  # noqa: BLE001 - report it to the app; the service carries on
                self.close_connection = True
                self._json({"ok": False, "error": str(e)}, 400)

    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.daemon_threads = True
    try:
        httpd.serve_forever()
    except Exception as e:
        manager.log(f"Web UI stopped: {e}")
