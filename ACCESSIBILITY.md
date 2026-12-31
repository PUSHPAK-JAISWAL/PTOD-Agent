# Accessibility Statement

## Commitment

**PTOD-Agent** aims to be usable by everyone across its documentation, API, CLI scripts, and Android monitor app. We strive to follow clear typography, high-contrast color combinations, predictable navigation, and plain-language error messages.

## Supported Environments

- **Backend / API**: FastAPI server (OpenAPI docs at `/docs`) running on Python 3.12 and Docker.
- **CLI Scripts**: Standard terminal interfaces using plain-text output and hidden credential prompts (`getpass`).
- **Cloudflare Worker**: JSON HTTP API (`/status`, `/events`, `/tokens`, `/trigger`).
- **Android Monitor App (`mobile/`)**: Android devices running recent Android versions (dark theme with dark system navigation bar and high-contrast status indicators).

## Known Limitations

- The Android app currently uses a dark theme only and relies on color paired with text badges for status (`Accepted`, `Expired`, `Missing`, `Time limit exceeded`).
- Explicit screen-reader labels (`accessibilityLabel`) and dynamic font-scaling audits across all Android modals are still being improved.
- Generated code solutions and error details come from third-party judges and may include dense formatting.

## Reporting Accessibility Barriers

If you encounter an accessibility barrier in the app, docs, or CLI scripts, please open an issue on [PUSHPAK-JAISWAL/PTOD-Agent](https://github.com/PUSHPAK-JAISWAL/PTOD-Agent/issues) (a blank issue or feature request works great) describing:

- Which component you used (backend docs, CLI script, or Android app version)
- The assistive technology or settings involved (e.g., TalkBack, font scaling, keyboard-only navigation)
- What barrier occurred and how we can reproduce or improve it

We welcome pull requests that improve labels, contrast, keyboard navigation, and documentation clarity.
