# Vendored files

Unchanged copies, served only when somebody opens a live pane (`viewer/pane.js`).

| File | From | License | sha256 |
|---|---|---|---|
| `xterm-6.0.0.mjs` | `lib/xterm.mjs` in [@xterm/xterm 6.0.0](https://www.npmjs.com/package/@xterm/xterm/v/6.0.0) | MIT, `xterm-LICENSE` | `b336ec65a086c056d4804b3d4c2347da5663d3f23c3f25be866467bd8857ad59` |
| `xterm-6.0.0.css` | `css/xterm.css` in the same package | MIT, `xterm-LICENSE` | `854a7c0fb70e8b1a083c16797ab827299fb18744f5ad34f227b48337e33293c6` |

To update: download the package, compare its sha512 with the `integrity` value npm lists, copy the files under a name
with the new version, and change that name in `viewer/server.py`, `viewer/pane.js` and here. Browsers keep these files
for a year, so never change one in place.
