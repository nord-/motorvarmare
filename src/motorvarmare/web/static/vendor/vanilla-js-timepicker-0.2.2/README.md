# @tito10047/vanilla-js-timepicker 0.2.2

The booking box's time picker (MIT, see `LICENSE`). Upstream: https://github.com/tito10047/vanilla-js-timepicker

`timepicker.esm.js` and `timepicker.css` are `dist/` from the npm tarball, byte for byte, and `tests/web/test_static.py` pins their SHA-256:

- Tarball: https://registry.npmjs.org/@tito10047/vanilla-js-timepicker/-/vanilla-js-timepicker-0.2.2.tgz
- npm integrity: `sha512-5+NqEqVARVSkaAGn49jDjk1OIWtPiGG9WySJ6am93xpuAOJQPtoV5usYFnqmH/D7kkerlHtlCI7VH+/BtVA6Cg==`

The readable ESM build is vendored rather than the minified UMD one, so the code served is the code that was read. It makes no network or storage calls. Its only HTML strings are the two static SVG arrows (`upBtn.innerHTML = SVG_ARROW_UP`, `downBtn.innerHTML = SVG_ARROW_DOWN`), which `test_static.py` allows by name. Its inline styles are CSSOM property sets, which the `default-src 'self'` CSP allows.

`../../timepicker.js` loads it as a module and exposes the class as `globalThis.VanillaTimepicker`; `../../timepicker-theme.css` restyles it to match the widget and admin.

To upgrade: download the new tarball, check its integrity against the npm registry, read the new `dist/timepicker.esm.js` and `dist/timepicker.css` in full, replace this folder (renamed to the new version), and update the hashes and paths in `test_static.py` and the templates.
