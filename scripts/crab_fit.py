#!/usr/bin/env python3
"""Create Crab Fit polls and summarize their responses.

This module deliberately uses only the Python standard library so it can ship as
part of an Agent Skill without installing runtime dependencies.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, TextIO
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_API_BASE_URL = "https://api.crab.fit"
DEFAULT_WEB_BASE_URL = "https://crab.fit"
DEFAULT_INTERVAL_MINUTES = 30
DEFAULT_TOP = 5
HTTP_TIMEOUT_SECONDS = 20
GET_ATTEMPTS = 3
CRAB_TIME_FORMAT = "%H%M-%d%m%Y"


class CrabFitError(Exception):
    """An expected, user-facing error."""


class UncertainCreateError(CrabFitError):
    """A create request failed without a definitive HTTP response."""


def _base_url(env_name: str, default: str) -> str:
    value = os.environ.get(env_name, default).strip().rstrip("/")
    if not value:
        raise CrabFitError(f"{env_name} cannot be empty")
    return value


def load_timezone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:
        raise CrabFitError(f"Unknown IANA timezone: {name}") from exc


def parse_local_datetime(value: str, timezone_name: str) -> datetime:
    """Parse a minute-precision local time and reject DST gaps and folds."""
    try:
        naive = datetime.fromisoformat(value)
    except ValueError as exc:
        raise CrabFitError(
            f"Invalid local datetime {value!r}; use YYYY-MM-DDTHH:MM"
        ) from exc
    if naive.tzinfo is not None:
        raise CrabFitError(
            f"Local datetime {value!r} must not include an offset; "
            "use --timezone to specify its IANA timezone"
        )
    if naive.second or naive.microsecond:
        raise CrabFitError(f"Local datetime {value!r} must use whole minutes")
    if naive.minute % 15:
        raise CrabFitError(
            f"Local datetime {value!r} must align to a 15-minute boundary"
        )

    zone = load_timezone(timezone_name)
    candidates: dict[datetime, datetime] = {}
    for fold in (0, 1):
        aware = naive.replace(tzinfo=zone, fold=fold)
        utc_value = aware.astimezone(UTC)
        round_trip = utc_value.astimezone(zone).replace(tzinfo=None)
        if round_trip == naive:
            candidates[utc_value] = aware

    if not candidates:
        raise CrabFitError(
            f"Local datetime {value!r} does not exist in {timezone_name} "
            "because of a daylight-saving transition"
        )
    if len(candidates) > 1:
        raise CrabFitError(
            f"Local datetime {value!r} is ambiguous in {timezone_name} "
            "because of a daylight-saving transition"
        )
    return next(iter(candidates.values()))


def format_crab_time(value: datetime) -> str:
    return value.astimezone(UTC).strftime(CRAB_TIME_FORMAT)


def parse_crab_time(value: str) -> datetime:
    try:
        return datetime.strptime(value, CRAB_TIME_FORMAT).replace(tzinfo=UTC)
    except (TypeError, ValueError) as exc:
        raise CrabFitError(f"Crab Fit returned an invalid time value: {value!r}") from exc


def _validate_interval(value: int, label: str = "interval") -> None:
    if value <= 0 or value % 15:
        raise CrabFitError(f"{label} must be a positive multiple of 15 minutes")


def generate_times(
    timezone_name: str,
    windows: Sequence[str] | None,
    slots: Sequence[str] | None,
    interval_minutes: int,
) -> list[str]:
    """Generate sorted, deduplicated Crab Fit UTC timestamp strings."""
    _validate_interval(interval_minutes)
    generated: set[datetime] = set()

    if bool(windows) == bool(slots):
        raise CrabFitError("Provide either one or more --window values or --slot values")

    if windows:
        step = timedelta(minutes=interval_minutes)
        for window in windows:
            if window.count("/") != 1:
                raise CrabFitError(
                    f"Invalid window {window!r}; use START_ISO/END_ISO"
                )
            start_text, end_text = window.split("/", 1)
            start = parse_local_datetime(start_text, timezone_name)
            end = parse_local_datetime(end_text, timezone_name)
            start_naive = start.replace(tzinfo=None)
            end_naive = end.replace(tzinfo=None)
            if end_naive <= start_naive:
                raise CrabFitError(f"Window end must be after its start: {window!r}")

            cursor = start_naive
            while cursor < end_naive:
                # Resolve every generated cell independently. A window that crosses
                # a DST gap or fold is rejected rather than silently shifted.
                generated.add(
                    parse_local_datetime(cursor.isoformat(timespec="minutes"), timezone_name)
                )
                cursor += step
    else:
        for slot in slots or ():
            generated.add(parse_local_datetime(slot, timezone_name))

    if not generated:
        raise CrabFitError("At least one poll time is required")
    return [format_crab_time(value) for value in sorted(generated)]


def extract_event_id(value: str) -> str:
    candidate = value.strip()
    if "://" in candidate:
        parsed = urllib.parse.urlparse(candidate)
        expected = urllib.parse.urlparse(
            _base_url("CRAB_FIT_WEB_BASE_URL", DEFAULT_WEB_BASE_URL)
        )
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.netloc.casefold() != expected.netloc.casefold()
        ):
            raise CrabFitError(
                f"Event URL must use the configured Crab Fit host {expected.netloc!r}"
            )
        candidate = parsed.path.rstrip("/").rsplit("/", 1)[-1]
    else:
        candidate = candidate.strip("/")
    if not candidate or "/" in candidate or any(char.isspace() for char in candidate):
        raise CrabFitError(f"Invalid Crab Fit event ID or URL: {value!r}")
    return candidate


def _error_body(error: urllib.error.HTTPError) -> str:
    try:
        body = error.read().decode("utf-8", errors="replace").strip()
    except OSError:
        return ""
    if len(body) > 300:
        return body[:297] + "..."
    return body


class CrabFitClient:
    def __init__(
        self,
        api_base_url: str | None = None,
        timeout: float = HTTP_TIMEOUT_SECONDS,
        sleep: Any = time.sleep,
    ) -> None:
        self.api_base_url = (
            api_base_url.rstrip("/")
            if api_base_url
            else _base_url("CRAB_FIT_API_BASE_URL", DEFAULT_API_BASE_URL)
        )
        self.timeout = timeout
        self._sleep = sleep

    def _request_json(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> Any:
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        headers = {
            "Accept": "application/json",
            "User-Agent": "crab-fit-agent-skill/0.1.0",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self.api_base_url + path, data=data, headers=headers, method=method
        )
        attempts = GET_ATTEMPTS if method == "GET" else 1

        for attempt in range(attempts):
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    raw = response.read()
                try:
                    return json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise CrabFitError("Crab Fit returned invalid JSON") from exc
            except urllib.error.HTTPError as exc:
                retryable = exc.code == 429 or 500 <= exc.code <= 599
                if method == "GET" and retryable and attempt + 1 < attempts:
                    retry_after = exc.headers.get("Retry-After")
                    try:
                        delay = min(float(retry_after), 5.0) if retry_after else 0.25 * 2**attempt
                    except ValueError:
                        delay = 0.25 * 2**attempt
                    self._sleep(max(0.0, delay))
                    continue
                detail = _error_body(exc)
                suffix = f": {detail}" if detail else ""
                raise CrabFitError(
                    f"Crab Fit API returned HTTP {exc.code} for {method} {path}{suffix}"
                ) from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if method == "GET" and attempt + 1 < attempts:
                    self._sleep(0.25 * 2**attempt)
                    continue
                if method == "POST":
                    raise UncertainCreateError(
                        "The create request ended without a definitive response. The poll may "
                        "have been created, so this command will not retry it. Check Crab Fit "
                        "before creating another poll."
                    ) from exc
                raise CrabFitError(
                    f"Could not reach Crab Fit after {attempts} attempts: {exc}"
                ) from exc

        raise AssertionError("unreachable")

    def create_event(self, payload: dict[str, Any]) -> dict[str, Any]:
        result = self._request_json("POST", "/event", payload)
        if not isinstance(result, dict) or not isinstance(result.get("id"), str):
            raise CrabFitError("Crab Fit returned an invalid event after creation")
        return result

    def get_event(self, event_id: str) -> dict[str, Any]:
        quoted = urllib.parse.quote(event_id, safe="")
        result = self._request_json("GET", f"/event/{quoted}")
        if not isinstance(result, dict):
            raise CrabFitError("Crab Fit returned invalid event details")
        if not isinstance(result.get("times"), list) or not isinstance(
            result.get("timezone"), str
        ):
            raise CrabFitError("Crab Fit event details are missing times or timezone")
        return result

    def get_people(self, event_id: str) -> list[dict[str, Any]]:
        quoted = urllib.parse.quote(event_id, safe="")
        result = self._request_json("GET", f"/event/{quoted}/people")
        if not isinstance(result, list) or any(not isinstance(item, dict) for item in result):
            raise CrabFitError("Crab Fit returned invalid participant details")
        return result


def _local_iso(value: datetime, zone: ZoneInfo) -> str:
    return value.astimezone(zone).isoformat(timespec="minutes")


def _participant_data(people: Iterable[dict[str, Any]]) -> list[tuple[str, set[str]]]:
    participants: list[tuple[str, set[str]]] = []
    for person in people:
        name = person.get("name")
        availability = person.get("availability")
        if not isinstance(name, str) or not isinstance(availability, list) or any(
            not isinstance(value, str) for value in availability
        ):
            raise CrabFitError("Crab Fit returned invalid participant details")
        participants.append((name, set(availability)))
    return sorted(participants, key=lambda item: item[0].casefold())


def _infer_interval_minutes(times: Sequence[datetime]) -> int:
    differences = sorted(
        {
            int((later - earlier).total_seconds() // 60)
            for earlier, later in zip(times, times[1:], strict=False)
            if later > earlier
        }
    )
    if not differences:
        raise CrabFitError(
            "Cannot infer the poll interval from fewer than two distinct times; "
            "provide --interval-minutes"
        )
    interval = differences[0]
    _validate_interval(interval)
    return interval


def rank_results(
    event: dict[str, Any],
    people: Sequence[dict[str, Any]],
    duration_minutes: int | None = None,
    interval_minutes: int | None = None,
    top: int = DEFAULT_TOP,
) -> tuple[list[dict[str, Any]], int | None]:
    """Rank individual poll cells or contiguous meeting windows."""
    if top <= 0:
        raise CrabFitError("top must be a positive integer")
    if duration_minutes is not None and duration_minutes <= 0:
        raise CrabFitError("duration must be a positive number of minutes")
    if duration_minutes is None and interval_minutes is not None:
        raise CrabFitError("--interval-minutes requires --duration-minutes")

    timezone_name = event.get("timezone")
    if not isinstance(timezone_name, str):
        raise CrabFitError("Crab Fit event details are missing a timezone")
    zone = load_timezone(timezone_name)
    raw_times = event.get("times")
    if not isinstance(raw_times, list) or any(not isinstance(item, str) for item in raw_times):
        raise CrabFitError("Crab Fit event details contain invalid times")

    time_by_raw = {raw: parse_crab_time(raw) for raw in raw_times}
    ordered = sorted(set(time_by_raw.values()))
    canonical_by_time = {value: format_crab_time(value) for value in ordered}
    participants = _participant_data(people)
    all_names = [name for name, _ in participants]
    total_count = len(participants)

    resolved_interval = interval_minutes
    if duration_minutes is not None:
        if resolved_interval is None:
            resolved_interval = _infer_interval_minutes(ordered)
        _validate_interval(resolved_interval)
        if duration_minutes % resolved_interval:
            raise CrabFitError("duration must be an exact multiple of the poll interval")
        cell_count = duration_minutes // resolved_interval
    else:
        cell_count = 1

    event_time_set = set(ordered)
    candidates: list[dict[str, Any]] = []
    for start in ordered:
        required_times = [
            start + timedelta(minutes=(resolved_interval or 0) * offset)
            for offset in range(cell_count)
        ]
        if any(required not in event_time_set for required in required_times):
            continue
        required_raw = {canonical_by_time[required] for required in required_times}
        available_names = [
            name for name, availability in participants if required_raw <= availability
        ]
        unavailable_names = [name for name in all_names if name not in available_names]
        end = (
            start + timedelta(minutes=duration_minutes)
            if duration_minutes is not None
            else None
        )
        candidate: dict[str, Any] = {
            "start": format_crab_time(start),
            "start_local": _local_iso(start, zone),
            "available_count": len(available_names),
            "total_count": total_count,
            "available_people": available_names,
            "unavailable_people": unavailable_names,
        }
        if end is not None:
            candidate["end"] = format_crab_time(end)
            candidate["end_local"] = _local_iso(end, zone)
        candidates.append(candidate)

    candidates.sort(key=lambda item: (-item["available_count"], parse_crab_time(item["start"])))
    return candidates[:top], resolved_interval


def _web_url(event_id: str) -> str:
    return f"{_base_url('CRAB_FIT_WEB_BASE_URL', DEFAULT_WEB_BASE_URL)}/{event_id}"


def create_output(
    payload: dict[str, Any], event: dict[str, Any] | None = None
) -> dict[str, Any]:
    if event is None:
        return {
            "dry_run": True,
            "request": payload,
            "slot_count": len(payload["times"]),
        }
    event_id = event["id"]
    return {
        "dry_run": False,
        "event": event,
        "event_url": _web_url(event_id),
        "api_url": f"{_base_url('CRAB_FIT_API_BASE_URL', DEFAULT_API_BASE_URL)}/event/{event_id}",
        "slot_count": len(event.get("times", payload["times"])),
    }


def results_output(
    event_id: str,
    event: dict[str, Any],
    people: Sequence[dict[str, Any]],
    duration_minutes: int | None,
    interval_minutes: int | None,
    top: int,
) -> dict[str, Any]:
    ranked, resolved_interval = rank_results(
        event,
        people,
        duration_minutes=duration_minutes,
        interval_minutes=interval_minutes,
        top=top,
    )
    return {
        "event": event,
        "event_url": _web_url(event_id),
        "response_count": len(people),
        "duration_minutes": duration_minutes,
        "interval_minutes": resolved_interval,
        "ranked_candidates": ranked,
    }


def _print_create_human(result: dict[str, Any], stream: TextIO) -> None:
    if result["dry_run"]:
        request = result["request"]
        print("Dry run: no Crab Fit poll was created.", file=stream)
        print(f"Name: {request['name']}", file=stream)
        print(f"Timezone: {request['timezone']}", file=stream)
        print(f"Slots: {result['slot_count']}", file=stream)
        zone = load_timezone(request["timezone"])
        for value in request["times"]:
            print(f"  {_local_iso(parse_crab_time(value), zone)}", file=stream)
        return
    event = result["event"]
    print(f"Created Crab Fit poll: {result['event_url']}", file=stream)
    print(f"Name: {event.get('name') or '(untitled)'}", file=stream)
    print(f"Timezone: {event.get('timezone')}", file=stream)
    print(f"Slots: {result['slot_count']}", file=stream)


def _print_results_human(result: dict[str, Any], stream: TextIO) -> None:
    event = result["event"]
    print(f"Poll: {event.get('name') or '(untitled)'}", file=stream)
    print(f"URL: {result['event_url']}", file=stream)
    print(f"Responses: {result['response_count']}", file=stream)
    duration = result["duration_minutes"]
    heading = f"Best {duration}-minute windows:" if duration else "Best times:"
    print(heading, file=stream)
    candidates = result["ranked_candidates"]
    if not candidates:
        print("  No complete candidate windows.", file=stream)
        return
    for index, candidate in enumerate(candidates, start=1):
        when = candidate["start_local"]
        if duration:
            when = f"{when} to {candidate['end_local']}"
        names = ", ".join(candidate["available_people"]) or "no participants"
        print(
            f"  {index}. {when}: {candidate['available_count']}/"
            f"{candidate['total_count']} available ({names})",
            file=stream,
        )
        unavailable = ", ".join(candidate["unavailable_people"]) or "none"
        print(f"     Unavailable: {unavailable}", file=stream)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Create Crab Fit polls and rank their responses."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    create = subparsers.add_parser("create", help="Create a new poll")
    create.add_argument("--name", required=True, help="Poll title")
    create.add_argument("--timezone", required=True, help="IANA timezone, such as Asia/Singapore")
    inputs = create.add_mutually_exclusive_group(required=True)
    inputs.add_argument(
        "--window",
        action="append",
        metavar="START_ISO/END_ISO",
        help="Local start-inclusive, end-exclusive window; may be repeated",
    )
    inputs.add_argument(
        "--slot",
        action="append",
        metavar="LOCAL_ISO",
        help="Exact local candidate start time; may be repeated",
    )
    create.add_argument("--interval-minutes", type=int, default=DEFAULT_INTERVAL_MINUTES)
    create.add_argument("--dry-run", action="store_true")
    create.add_argument("--json", action="store_true", dest="as_json")

    results = subparsers.add_parser("results", help="Fetch and rank poll responses")
    results.add_argument("event", help="Crab Fit event ID or public URL")
    results.add_argument("--duration-minutes", type=int)
    results.add_argument("--interval-minutes", type=int)
    results.add_argument("--top", type=int, default=DEFAULT_TOP)
    results.add_argument("--json", action="store_true", dest="as_json")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    client: CrabFitClient | None = None,
) -> int:
    output_stream = stdout or sys.stdout
    error_stream = stderr or sys.stderr
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "create":
            times = generate_times(
                args.timezone, args.window, args.slot, args.interval_minutes
            )
            payload = {"name": args.name, "times": times, "timezone": args.timezone}
            event = None if args.dry_run else (client or CrabFitClient()).create_event(payload)
            result = create_output(payload, event)
            if args.as_json:
                json.dump(result, output_stream, indent=2, sort_keys=True)
                print(file=output_stream)
            else:
                _print_create_human(result, output_stream)
            return 0

        event_id = extract_event_id(args.event)
        api = client or CrabFitClient()
        event = api.get_event(event_id)
        people = api.get_people(event_id)
        result = results_output(
            event_id,
            event,
            people,
            args.duration_minutes,
            args.interval_minutes,
            args.top,
        )
        if args.as_json:
            json.dump(result, output_stream, indent=2, sort_keys=True)
            print(file=output_stream)
        else:
            _print_results_human(result, output_stream)
        return 0
    except CrabFitError as exc:
        if getattr(args, "as_json", False):
            json.dump(
                {
                    "error": {
                        "message": str(exc),
                        "type": (
                            "uncertain_create"
                            if isinstance(exc, UncertainCreateError)
                            else "request_failed"
                        ),
                    }
                },
                error_stream,
                indent=2,
                sort_keys=True,
            )
            print(file=error_stream)
        else:
            print(f"error: {exc}", file=error_stream)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
