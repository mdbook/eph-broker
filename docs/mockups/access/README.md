# Mockup of the Access page

The approved design for the page that manages roles and rules ([access-design.md](../../access-design.md)). All data is made up.

- `python3 build.py` writes `access.html`, one file to open in a browser. It takes the frame from `dash.py`.
- `python3 behave.py` clicks through the logic, `python3 shoot.py desktop dark phone` takes the pictures (`shots/`). Both need Playwright.
- `editor/src.js` is the source of the file editor, `editor/editor.min.js` the built one (CodeMirror 6).
