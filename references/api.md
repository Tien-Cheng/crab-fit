# Crab Fit v3 API reference

Use this reference to debug or extend the bundled client. The source of truth is Crab Fit's public [OpenAPI document](https://api.crab.fit/docs/openapi.json).

## Service basics

- Default API base URL: `https://api.crab.fit`
- Default web base URL: `https://crab.fit`
- Authentication for event creation and reads: none
- Request and response content type: `application/json`
- API version documented at publication: `3.0.0`

Override the two base URLs with `CRAB_FIT_API_BASE_URL` and `CRAB_FIT_WEB_BASE_URL` for self-hosting or tests.

Crab Fit represents candidate times and availability as UTC strings in `HHmm-DDMMYYYY` form. For example, `0130-30072026` means 2026-07-30 at 01:30 UTC. Convert between this representation and the event's IANA `timezone` for user-facing input and output.

## Create an event

`POST /event`

Request:

```json
{
  "name": "Project sync",
  "times": ["0100-30072026", "0130-30072026"],
  "timezone": "Asia/Singapore"
}
```

`name` is nullable in the upstream API. The bundled CLI supplies a name. `times` and `timezone` are required.

Success is `201 Created`:

```json
{
  "id": "project-sync-123456",
  "name": "Project sync",
  "times": ["0100-30072026", "0130-30072026"],
  "timezone": "Asia/Singapore",
  "created_at": 1785373200
}
```

The web link is `<web-base-url>/<id>`.

Expected errors include:

- `415 Unsupported Media Type`
- `422 Unprocessable Entity` for invalid input
- `429 Too Many Requests`

Do not automatically retry this request. The API does not accept an idempotency key, so a response lost after server-side creation creates an uncertain result.

## Read an event

`GET /event/{event_id}`

Success is `200 OK` with the same event response shape returned by creation. Expected errors include `404 Not Found` and `429 Too Many Requests`.

The CLI accepts an event ID or a URL and extracts the URL's final path component as the event ID. Only pass trusted Crab Fit or explicitly configured self-hosted URLs.

## Read participants

`GET /event/{event_id}/people`

Success is `200 OK` with an array:

```json
[
  {
    "name": "Avery",
    "availability": ["0100-30072026", "0130-30072026"],
    "created_at": 1785376800
  }
]
```

Each `availability` entry refers to a candidate time string on the event. Expected errors include `404 Not Found` and `429 Too Many Requests`.

To rank a single candidate time, count participants whose availability contains that value. To rank a contiguous duration, count a participant only when their availability contains every candidate grid point from the window start through the last interval before the window end.

The API also exposes per-person read and update endpoints. They can create or update a participant and may use password authorization. They are intentionally outside this skill's scope. Do not use them.

## Retry and error policy

- Retry only read-only `GET` requests, with a bounded delay, for `429` and transient `5xx` failures.
- Honor `Retry-After` when the server supplies it.
- Do not retry validation errors or `404` responses.
- Treat network loss during creation as uncertain, not as a definite failure.
- Keep HTTP details out of normal user-facing summaries. Return actionable descriptions.

## CLI JSON contract

Use `--json` when consuming output programmatically.

A create dry run returns `dry_run`, `request`, and `slot_count`. A completed creation returns `dry_run`, `event`, `event_url`, `api_url`, and `slot_count`.

Results return:

```json
{
  "event": {},
  "event_url": "https://crab.fit/project-sync-123456",
  "response_count": 2,
  "duration_minutes": 60,
  "interval_minutes": 30,
  "ranked_candidates": []
}
```

Each ranked candidate contains `start`, `start_local`, `available_count`, `total_count`, `available_people`, and `unavailable_people`. Duration candidates also contain `end` and `end_local`. UTC fields use Crab Fit's wire format; local fields use offset-bearing ISO 8601 in the event timezone.
