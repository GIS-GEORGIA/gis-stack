# Mobile management application — design (nothing is implemented)

There is no `mobile/` management app yet. `gisstack/templates/mobile/` holds generated *map* templates and is unrelated.

**Precondition:** the authentication model of [SECURITY_ARCHITECTURE](SECURITY_ARCHITECTURE.md) (login, refresh, MFA, revocation). A long-lived
`admin` token typed into a phone is not an acceptable substitute, so screens are not built before it.

## Proposed architecture (to confirm when Phase 6 starts)

```
mobile/lib/
  core/      api client (generated from docs/openapi.json), auth, storage, errors, theme, localisation (ka, en)
  features/  dashboard nodes services gis plugins monitoring alerts security settings
             each: data (repository) · state · ui
```

State and routing: Riverpod and go_router (candidates; versions chosen and pinned at start). Material 3, light and dark, native widgets, no WebView.

## Rules

- Business and permission logic stays in the backend; the app renders what the API allows.
- Tokens in Keystore / Keychain; no server or database passwords; refresh and revocation handled; biometric re-authentication before destructive actions, plus the API's explicit confirmation.
- Offline: last known data, read-only, visibly stale. No queued destructive actions.
- No secrets or tokens in logs or crash reports.
- TLS required; a private CA or pinned certificate must be supportable (no mandatory public cloud).

## Screens

Dashboard, nodes, services, GIS, plugins, monitoring, alerts, security, settings. A screen ships when its API exists; today only service
definitions, inventory and the node registry would be available.

## Tests

Unit, widget and integration tests against a real gis-stack API in CI; iOS builds need a macOS runner and Apple signing.
