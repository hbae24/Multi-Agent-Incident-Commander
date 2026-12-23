"""A disposable checkout API whose requests actually query a PostgreSQL database."""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import psycopg


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path not in ("/checkout", "/db-health"):
            self.send_error(404)
            return
        try:
            with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=2) as conn:
                conn.execute("SELECT 1").fetchone()
            status, body = 200, {"ok": True}
        except psycopg.Error as error:
            # Do not return connection strings, credentials, or raw SQL exception contents.
            message = f"orders-db unavailable ({type(error).__name__})"
            status, body = 503, {"ok": False, "message": message}
        encoded = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8081), Handler).serve_forever()
