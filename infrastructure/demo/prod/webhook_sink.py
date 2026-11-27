"""Tiny webhook receiver for the demo/integration tests: appends each POST body as one JSON line to /tmp/webhook.log."""
import http.server, json

class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("content-length", 0))).decode()
        with open("/tmp/webhook.log", "a") as f:
            f.write(json.dumps({"path": self.path, "secret": self.headers.get("X-Backup-Center-Secret"), "body": json.loads(body or "{}")}) + "\n")
        self.send_response(204); self.end_headers()
    def log_message(self, *a): pass

http.server.HTTPServer(("0.0.0.0", 9000), H).serve_forever()
