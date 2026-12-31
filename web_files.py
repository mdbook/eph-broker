"""web_files.py: GET /web/<name>, the scripts and styles that the dashboard loads only when a page needs them.

Only the names below are ever served. The browser asks again every time and gets a 304 while nothing changed. A name under
vendor/ has its version in it, so the browser keeps that one.
"""
import hashlib, os

FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
KINDS = {"js": "text/javascript; charset=utf-8", "css": "text/css; charset=utf-8"}
NAMES = ("frame.js", "frame.css", "access-rules.js", "access.js", "access.css", "access-file.js", "view-as.js",
         "settings.js", "settings.css", "settings-data.js", "settings-names.js", "vendor/access-editor-1.js")


def serve(handler, name):
    if name not in NAMES:
        return handler._reply(404, {"error": "not found"})
    try:
        with open(os.path.join(FOLDER, name), "rb") as f:
            body = f.read()
    except OSError:                             # not installed with the broker
        return handler._reply(404, {"error": "not found"})
    tag = '"%s"' % hashlib.sha256(body).hexdigest()[:32]
    same = handler.headers.get("If-None-Match") == tag
    handler.send_response(304 if same else 200)
    handler.send_header("ETag", tag)
    handler.send_header("Cache-Control", "private, max-age=31536000, immutable" if name.startswith("vendor/")
                        else "private, no-cache")
    if not same:
        handler.send_header("Content-Type", KINDS[name.rpartition(".")[2]])
        handler.send_header("Content-Length", str(len(body)))
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler._no_frame()
    handler.end_headers()
    return None if same else handler.wfile.write(body)
