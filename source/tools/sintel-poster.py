"""Serve the already downloaded poster on loopback for one Amane scrape."""

import argparse
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("poster", type=Path)
    parser.add_argument("sha256")
    args = parser.parse_args()
    poster = args.poster.read_bytes()
    if sha256(poster).hexdigest() != args.sha256.lower() or not poster.startswith(b"\xff\xd8"):
        raise SystemExit("Sintel poster validation failed")

    class PosterRequest(BaseHTTPRequestHandler):
        def respond(self, body):
            if self.path != "/avbd-sintel-poster.jpg":
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(poster)))
            self.end_headers()
            if body:
                self.wfile.write(poster)

        def do_GET(self):
            self.respond(True)

        def do_HEAD(self):
            self.respond(False)

        def log_message(self, format, *args):
            return

    with HTTPServer(("127.0.0.1", 18653), PosterRequest) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
