"""web_files.py: GET /web/<name>, the scripts and styles that the dashboard loads only when a page needs them.

Only the names below are ever served. The browser asks again every time and gets a 304 while nothing changed. A name under
vendor/ has its version in it, so the browser keeps that one.

agent-view.js is viewer/ui.js: the view of a run is the one of an agent. The viewer is a package of its own, so an
installed broker has its own copy in web/ (packaging/eph-broker.spec, Dockerfile). A checkout serves the original.
"""
import hashlib, os

HERE = os.path.dirname(os.path.abspath(__file__))
FOLDER = os.path.join(HERE, "web")
ORIGINALS = {"agent-view.js": os.path.join(HERE, "viewer", "ui.js")}
KINDS = {"js": "text/javascript; charset=utf-8", "css": "text/css; charset=utf-8"}
NAMES = ("frame.js", "frame.css", "access-rules.js", "access.js", "access.css", "access-file.js", "view-as.js",
         "settings.js", "settings.css", "settings-data.js", "settings-models.js", "settings-names.js", "settings-work.js",
         "agent-view.js", "vendor/access-editor-1.js")


def path_of(name):
    path = os.path.join(FOLDER, name)
    return path if name not in ORIGINALS or os.path.exists(path) else ORIGINALS[name]


def serve(handler, name):
    if name not in NAMES:
        return handler._reply(404, {"error": "not found"})
    try:
        with open(path_of(name), "rb") as f:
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
