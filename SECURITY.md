# Security policy

## Reporting a vulnerability

Please report security issues **privately** through GitHub's
[private vulnerability reporting](https://github.com/ELARION12/airsathi/security/advisories/new)
rather than in a public issue. Include steps to reproduce and the impact you observed. We aim
to acknowledge reports within three working days.

## Supported versions

Only the latest commit on `main` receives security fixes.

## Design summary

| Threat | Mitigation |
|---|---|
| Leaked API keys | Keys are read from the environment only, stored as `SecretStr`, never logged, never sent to the browser. `.env` is excluded from git and the Docker build context. |
| Injection through inputs | Strict Pydantic schemas (`extra="forbid"`, numeric bounds, no NaN or ∞) and text sanitisation that strips control, zero-width and bidi-override characters. Validation errors never echo submitted values. |
| Prompt injection | User text is confined to delimited blocks whose delimiters it cannot reproduce. System prompts treat it as data, numbers in the output come from server-side computation, and the model's text is sanitised and length-bounded before use. |
| Cross-site scripting | A strict Content-Security-Policy with no inline script or style, and DOM construction via `textContent` only (enforced by a test). |
| Clickjacking and data leaks | `frame-ancestors 'none'`, `X-Frame-Options: DENY`, COOP/CORP same-origin, a restrictive `Permissions-Policy` and `Referrer-Policy`, and `Cache-Control: no-store` on API responses. |
| Abuse and cost attacks | Read-aloud asks Gemini's speech model when a key is set (the key goes in a header, 60 s limit); otherwise, or if it fails, it runs eSpeak NG as a separate program with the text on stdin (never as an argument, markup off), capped at 1,500 characters, 20 s and two runs at once, and cached. Per-client sliding-window rate limits (tighter for GenAI endpoints), a request body cap (including chunked uploads), Host header validation, and upstream and LLM timeouts. Free upstream services are protected too: Nominatim is called at most once a second, Photon only when a Nominatim lookup can follow, and every answer is cached. |
| Privacy | No accounts, cookies or third-party scripts. With a Gemini key set, plan text read aloud goes to Gemini's speech model, as the plan request already does. The household profile stays in the browser. Coordinates are rounded to about 1 km for air-quality calls, and to about 100 m before a reverse lookup names the area. Access-log lines lose their query string and upstream URLs are not logged, so logs never hold searches or coordinates. With a GenAI key set, the provider receives the place name (never coordinates), the air data and the household's make-up; Gemini's free tier lets Google use requests to improve its products, so real households should use a paid key or `LLM_PROVIDER=none`. |
| Supply chain | Pinned dependencies, a `pip-audit` vulnerability scan on every CI run, and a non-root container. |
