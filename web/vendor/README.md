# Vendored files

Served only when somebody opens the file editor under Settings > Access (`web/access-file.js`).

| File | From | License | sha256 |
|---|---|---|---|
| `access-editor-1.js` | Built from `docs/mockups/access/editor/src.js`: [CodeMirror 6](https://codemirror.net/) and what `access.json` may say, as the global `AccessEditor` | MIT, `codemirror-LICENSE` | `b86dcc4a33f7e9adf46d1c87524f85e972ab9e9c7e468c7b6dfee705bd34f1b8` |

It is the same file as `docs/mockups/access/editor/editor.min.js`. The versions of the CodeMirror packages were not
written down when it was built.

To update: bundle `src.js` into one minified script that sets `AccessEditor`, for example with
`esbuild src.js --bundle --minify --format=iife --global-name=AccessEditor`. Save it under the next number, write the
package versions here, and change the name in `web_files.py` and `web/access-file.js`. Browsers keep this file for a year, so never change it in place.
