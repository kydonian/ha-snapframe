# Changelog

## [4.2.0]

- The first tap asks for full screen (Fullscreen API, WebKit-prefixed fallback) where the browser has it; it is asked again after the app returns to the foreground or leaves full screen. Without the API, or if refused, the tap opens the menu as before.

## [4.1.1]

- The menu is back at the top of the screen, below the safe area.

## [4.1.0]

- Full-screen Home Screen app: manifest (`display: fullscreen`), Apple meta tags, icons, safe-area layout, no bounce or zoom.
- No scroll bounce or pinch zoom; the menu and date keep clear of the safe areas.
- `/manifest.webmanifest` and the icons are readable without the token; the manifest's `start_url` carries the token only for a signed-in client.

## [4.0.0]

Forked from emo546/ha-snapframe 3.1.3 and rewritten as a small, token-protected add-on.

- Removed `full_access`, `SYS_ADMIN`, `DAC_READ_SEARCH` and `apparmor: false`, the in-container SMB mount and all SMB options.
- Removed the Nominatim reverse-geocoding call, the Anthropic API key and its code, MQTT, waste-collection reminders, weather mode, the SK/DE translations, ingress and the basic-auth options.
- Every route except `/health` needs the access token (header or cookie); the one-time URL `/?token=…` sets the cookie.
- Photos are served only as resized re-encodes without metadata; uploads are re-encoded to JPEG with GPS dropped.
