---
paths:
  - "web/**/*.scss"
  - "web/**/*.tsx"
---

- Use `--mp-*` tokens. Literal colors, fonts, radii and shadows appear only in token definitions.
- Write mobile-first: phone base styles, `min-width` queries at 760px and 1024px. Keep the backlog's tablet side-by-side layouts.
- Touch targets are at least 44px, focus is always visible, `prefers-reduced-motion` is respected, and color never shows state alone.
- Report tokens that fail accessibility; don't change them.
