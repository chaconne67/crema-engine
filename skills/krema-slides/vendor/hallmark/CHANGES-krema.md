# Changes made in this copy

This folder is a copy of Nutlope/hallmark at revision 04977e15f3dfd6ee4b74c887dac3eb52665d6c92, MIT (see LICENSE).

Changes:
- `SKILL.md` was renamed to `upstream-skill.md` so that agents which discover skills in nested folders do not load it as a separate skill. Its content is unchanged. `scripts/refcheck.mjs` and `scripts/install.mjs` still look for `SKILL.md`; krema-webpage does not use them.
- The description line of the former SKILL.md was changed earlier in the Controlroom copy (2026-11-16).
- This file was added.

The procedure that uses this copy is `../../../krema-webpage/SKILL.md` (krema-webpage). Hallmark's own flow (asking, the theme deal, Picks, the log) is not followed there.

2026-12-02: moved from `krema-webpage/vendor/hallmark` to `krema-slides/vendor/hallmark` (engine `skills/`), so the products that ship only krema-slides carry it too. krema-webpage reads it there.
