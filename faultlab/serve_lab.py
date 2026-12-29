"""Offline static server for the failure laboratory.

Usage (from the faultline-queue root):
    python -m faultlab.serve_lab [--port 8765]

Serves faultlab/web/lab.standalone.html on 127.0.0.1 only. No database, no network egress, no external assets: the
standalone HTML embeds its dataset and the
rendering script. Refuses to start if the standalone file has not been built.

The server is intentionally minimal (stdlib http.server) and single-threaded;
it exists so the laboratory can be opened in a browser at
http://127.0.0.1:<port>/ during review. It is not part of the product.
"""

from __future__ import annotations

import argparse
import http.server
import sys
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
WEB = HERE / "web"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="faultlab.serve_lab")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-open", action="store_true",
                        help="do not attempt to open a browser")
    args = parser.parse_args(argv)

    standalone = WEB / "lab.standalone.html"
    if not standalone.exists():
        print("BLOCKED: faultlab/web/lab.standalone.html is missing. Run "
              "`python -m faultlab.build_lab` first.", file=sys.stderr)
        return 2

    class LabHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            kw.setdefault("directory", str(WEB))
            super().__init__(*a, **kw)

        def do_GET(self):
            # Serve the standalone laboratory at the root.
            if self.path in ("/", "/index.html", "/lab"):
                self.path = "/lab.standalone.html"
            return super().do_GET()

        def end_headers(self):
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            super().end_headers()

    server = http.server.HTTPServer(("127.0.0.1", args.port), LabHandler)
    url = f"http://127.0.0.1:{args.port}/"
    print(f"Faultline failure laboratory serving on {url} (127.0.0.1 only).")
    print("Press Ctrl+C to stop.")
    if not args.no_open:
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
