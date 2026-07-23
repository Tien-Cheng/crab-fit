from __future__ import annotations

import io
import json
import sys
import threading
import unittest
import urllib.error
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import crab_fit  # noqa: E402


class FakeResponse:
    def __init__(self, value: object) -> None:
        self.body = json.dumps(value).encode()

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self) -> bytes:
        return self.body


class MockCrabFitHandler(BaseHTTPRequestHandler):
    event: dict[str, object] | None = None
    create_count = 0

    def log_message(self, format: str, *args: object) -> None:
        pass

    def _send(self, status: int, value: object) -> None:
        body = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        if self.path != "/event":
            self._send(404, {})
            return
        length = int(self.headers["Content-Length"])
        payload = json.loads(self.rfile.read(length))
        type(self).create_count += 1
        type(self).event = {"id": "local-id", "created_at": 1, **payload}
        self._send(201, type(self).event)

    def do_GET(self) -> None:
        if self.path == "/event/local-id":
            self._send(200, type(self).event)
        elif self.path == "/event/local-id/people":
            self._send(
                200,
                [
                    {
                        "name": "Ada",
                        "availability": ["0900-30072026", "0930-30072026"],
                        "created_at": 1,
                    }
                ],
            )
        else:
            self._send(404, {})


class GenerateTimesTests(unittest.TestCase):
    def test_window_is_start_inclusive_end_exclusive_and_converts_to_utc(self) -> None:
        actual = crab_fit.generate_times(
            "Asia/Singapore",
            ["2026-07-30T09:00/2026-07-30T10:00"],
            None,
            30,
        )
        self.assertEqual(actual, ["0100-30072026", "0130-30072026"])

    def test_exact_slots_are_sorted_and_deduplicated(self) -> None:
        actual = crab_fit.generate_times(
            "Asia/Singapore",
            None,
            [
                "2026-07-31T09:00",
                "2026-07-30T09:00",
                "2026-07-30T09:00",
            ],
            30,
        )
        self.assertEqual(actual, ["0100-30072026", "0100-31072026"])

    def test_rejects_nonexistent_dst_local_time(self) -> None:
        with self.assertRaisesRegex(crab_fit.CrabFitError, "does not exist"):
            crab_fit.generate_times(
                "America/New_York", None, ["2026-03-08T02:30"], 30
            )

    def test_rejects_ambiguous_dst_local_time(self) -> None:
        with self.assertRaisesRegex(crab_fit.CrabFitError, "ambiguous"):
            crab_fit.generate_times(
                "America/New_York", None, ["2026-11-01T01:30"], 30
            )

    def test_rejects_offset_bearing_input(self) -> None:
        with self.assertRaisesRegex(crab_fit.CrabFitError, "must not include an offset"):
            crab_fit.generate_times(
                "Asia/Singapore", None, ["2026-07-30T09:00+08:00"], 30
            )

    def test_rejects_bad_interval_and_reverse_window(self) -> None:
        with self.assertRaisesRegex(crab_fit.CrabFitError, "multiple of 15"):
            crab_fit.generate_times(
                "UTC", ["2026-07-30T09:00/2026-07-30T10:00"], None, 20
            )
        with self.assertRaisesRegex(crab_fit.CrabFitError, "end must be after"):
            crab_fit.generate_times(
                "UTC", ["2026-07-30T10:00/2026-07-30T09:00"], None, 30
            )

    def test_rejects_time_not_aligned_to_quarter_hour(self) -> None:
        with self.assertRaisesRegex(crab_fit.CrabFitError, "15-minute boundary"):
            crab_fit.generate_times("UTC", None, ["2026-07-30T09:07"], 30)


class RankingTests(unittest.TestCase):
    event = {
        "id": "test-event",
        "name": "Planning",
        "timezone": "Europe/London",
        "times": ["0100-30072026", "0130-30072026", "0200-30072026"],
        "created_at": 1,
    }
    people = [
        {
            "name": "Ann",
            "availability": ["0100-30072026", "0130-30072026"],
            "created_at": 1,
        },
        {
            "name": "Bob",
            "availability": [
                "0100-30072026",
                "0130-30072026",
                "0200-30072026",
            ],
            "created_at": 1,
        },
        {
            "name": "Cal",
            "availability": ["0100-30072026", "0200-30072026"],
            "created_at": 1,
        },
    ]

    def test_ranks_individual_times_by_count_then_time(self) -> None:
        ranked, interval = crab_fit.rank_results(self.event, self.people)
        self.assertIsNone(interval)
        self.assertEqual(
            [candidate["start"] for candidate in ranked],
            ["0100-30072026", "0130-30072026", "0200-30072026"],
        )
        self.assertEqual(ranked[0]["available_count"], 3)
        self.assertEqual(ranked[1]["available_count"], 2)
        self.assertEqual(ranked[1]["unavailable_people"], ["Cal"])

    def test_contiguous_window_requires_every_grid_cell(self) -> None:
        ranked, interval = crab_fit.rank_results(
            self.event, self.people, duration_minutes=60
        )
        self.assertEqual(interval, 30)
        self.assertEqual(len(ranked), 2)
        self.assertEqual(ranked[0]["start"], "0100-30072026")
        self.assertEqual(ranked[0]["end"], "0200-30072026")
        self.assertEqual(ranked[0]["available_people"], ["Ann", "Bob"])
        self.assertEqual(ranked[0]["unavailable_people"], ["Cal"])
        self.assertEqual(ranked[1]["available_people"], ["Bob"])

    def test_top_limits_ranked_candidates(self) -> None:
        ranked, _ = crab_fit.rank_results(self.event, self.people, top=1)
        self.assertEqual(len(ranked), 1)

    def test_duration_must_align_to_interval(self) -> None:
        with self.assertRaisesRegex(crab_fit.CrabFitError, "exact multiple"):
            crab_fit.rank_results(
                self.event, self.people, duration_minutes=45, interval_minutes=30
            )

    def test_single_slot_duration_needs_explicit_interval(self) -> None:
        event = {**self.event, "times": ["0100-30072026"]}
        with self.assertRaisesRegex(crab_fit.CrabFitError, "Cannot infer"):
            crab_fit.rank_results(event, [], duration_minutes=30)


class ClientTests(unittest.TestCase):
    def test_post_network_failure_is_not_retried(self) -> None:
        client = crab_fit.CrabFitClient("https://example.invalid", sleep=lambda _: None)
        payload = {"name": "Test", "timezone": "UTC", "times": ["0900-30072026"]}
        with mock.patch.object(
            crab_fit.urllib.request,
            "urlopen",
            side_effect=urllib.error.URLError("connection lost"),
        ) as urlopen, self.assertRaisesRegex(
            crab_fit.UncertainCreateError, "may have been created"
        ):
            client.create_event(payload)
        self.assertEqual(urlopen.call_count, 1)

    def test_get_retries_transient_http_errors(self) -> None:
        headers = Message()
        headers["Retry-After"] = "0"
        failure = urllib.error.HTTPError(
            "https://example.invalid/event/id",
            429,
            "rate limited",
            headers,
            io.BytesIO(b'{"detail":"slow down"}'),
        )
        event = {
            "id": "id",
            "name": "Test",
            "timezone": "UTC",
            "times": ["0900-30072026"],
            "created_at": 1,
        }
        client = crab_fit.CrabFitClient("https://example.invalid", sleep=lambda _: None)
        with mock.patch.object(
            crab_fit.urllib.request,
            "urlopen",
            side_effect=[failure, FakeResponse(event)],
        ) as urlopen:
            self.assertEqual(client.get_event("id"), event)
        self.assertEqual(urlopen.call_count, 2)

    def test_get_network_failure_uses_bounded_retries(self) -> None:
        client = crab_fit.CrabFitClient("https://example.invalid", sleep=lambda _: None)
        with mock.patch.object(
            crab_fit.urllib.request,
            "urlopen",
            side_effect=urllib.error.URLError("offline"),
        ) as urlopen, self.assertRaisesRegex(crab_fit.CrabFitError, "after 3 attempts"):
            client.get_event("id")
        self.assertEqual(urlopen.call_count, 3)


class FakeClient:
    def __init__(self) -> None:
        self.created: list[dict[str, object]] = []

    def create_event(self, payload: dict[str, object]) -> dict[str, object]:
        self.created.append(payload)
        return {
            "id": "poll-id",
            "name": payload["name"],
            "timezone": payload["timezone"],
            "times": payload["times"],
            "created_at": 1,
        }

    def get_event(self, event_id: str) -> dict[str, object]:
        return {
            "id": event_id,
            "name": "Planning",
            "timezone": "UTC",
            "times": ["0900-30072026", "0930-30072026"],
            "created_at": 1,
        }

    def get_people(self, event_id: str) -> list[dict[str, object]]:
        return [
            {
                "name": "Ada",
                "availability": ["0900-30072026"],
                "created_at": 1,
            }
        ]


class CliTests(unittest.TestCase):
    def test_create_dry_run_json_does_not_call_api(self) -> None:
        output = io.StringIO()
        client = FakeClient()
        exit_code = crab_fit.main(
            [
                "create",
                "--name",
                "Demo",
                "--timezone",
                "Asia/Singapore",
                "--window",
                "2026-07-30T09:00/2026-07-30T10:00",
                "--dry-run",
                "--json",
            ],
            stdout=output,
            client=client,
        )
        self.assertEqual(exit_code, 0)
        self.assertEqual(client.created, [])
        result = json.loads(output.getvalue())
        self.assertTrue(result["dry_run"])
        self.assertEqual(result["slot_count"], 2)
        self.assertEqual(result["request"]["times"], ["0100-30072026", "0130-30072026"])

    def test_create_human_dry_run_displays_local_times(self) -> None:
        output = io.StringIO()
        exit_code = crab_fit.main(
            [
                "create",
                "--name",
                "Demo",
                "--timezone",
                "Asia/Singapore",
                "--slot",
                "2026-07-30T09:00",
                "--dry-run",
            ],
            stdout=output,
        )
        self.assertEqual(exit_code, 0)
        self.assertIn("2026-07-30T09:00+08:00", output.getvalue())
        self.assertNotIn("0100-30072026", output.getvalue())

    def test_create_posts_once_and_prints_public_url(self) -> None:
        output = io.StringIO()
        client = FakeClient()
        with mock.patch.dict(
            crab_fit.os.environ,
            {"CRAB_FIT_WEB_BASE_URL": "https://polls.example"},
        ):
            exit_code = crab_fit.main(
                [
                    "create",
                    "--name",
                    "Demo",
                    "--timezone",
                    "UTC",
                    "--slot",
                    "2026-07-30T09:00",
                ],
                stdout=output,
                client=client,
            )
        self.assertEqual(exit_code, 0)
        self.assertEqual(len(client.created), 1)
        self.assertIn("https://polls.example/poll-id", output.getvalue())

    def test_results_accepts_url_and_emits_stable_json_shape(self) -> None:
        output = io.StringIO()
        exit_code = crab_fit.main(
            ["results", "https://crab.fit/poll-id", "--top", "1", "--json"],
            stdout=output,
            client=FakeClient(),
        )
        self.assertEqual(exit_code, 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["event"]["id"], "poll-id")
        self.assertEqual(result["response_count"], 1)
        self.assertEqual(len(result["ranked_candidates"]), 1)
        self.assertEqual(result["ranked_candidates"][0]["available_people"], ["Ada"])

    def test_human_results_include_unavailable_names(self) -> None:
        output = io.StringIO()
        event = {
            "id": "id",
            "name": "Planning",
            "timezone": "UTC",
            "times": ["0900-30072026"],
        }
        people = [
            {"name": "Ada", "availability": ["0900-30072026"]},
            {"name": "Bob", "availability": []},
        ]
        result = crab_fit.results_output("id", event, people, None, None, 5)
        crab_fit._print_results_human(result, output)
        self.assertIn("Unavailable: Bob", output.getvalue())

    def test_json_mode_errors_are_json_on_stderr(self) -> None:
        output = io.StringIO()
        errors = io.StringIO()
        exit_code = crab_fit.main(
            [
                "create",
                "--name",
                "Bad",
                "--timezone",
                "UTC",
                "--slot",
                "2026-07-30T09:07",
                "--dry-run",
                "--json",
            ],
            stdout=output,
            stderr=errors,
        )
        self.assertEqual(exit_code, 1)
        self.assertEqual(output.getvalue(), "")
        error = json.loads(errors.getvalue())
        self.assertEqual(error["error"]["type"], "request_failed")
        self.assertIn("15-minute boundary", error["error"]["message"])

    def test_main_reports_validation_error_without_traceback(self) -> None:
        output = io.StringIO()
        errors = io.StringIO()
        exit_code = crab_fit.main(
            [
                "create",
                "--name",
                "Bad",
                "--timezone",
                "UTC",
                "--slot",
                "2026-07-30T09:00",
                "--interval-minutes",
                "7",
                "--dry-run",
            ],
            stdout=output,
            stderr=errors,
        )
        self.assertEqual(exit_code, 1)
        self.assertIn("multiple of 15", errors.getvalue())

    def test_complete_create_and_results_flow_against_local_server(self) -> None:
        MockCrabFitHandler.event = None
        MockCrabFitHandler.create_count = 0
        server = ThreadingHTTPServer(("127.0.0.1", 0), MockCrabFitHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = crab_fit.CrabFitClient(
                f"http://127.0.0.1:{server.server_port}", sleep=lambda _: None
            )
            create_stream = io.StringIO()
            with mock.patch.dict(
                crab_fit.os.environ,
                {"CRAB_FIT_WEB_BASE_URL": "https://polls.example"},
            ):
                create_code = crab_fit.main(
                    [
                        "create",
                        "--name",
                        "Local integration",
                        "--timezone",
                        "UTC",
                        "--window",
                        "2026-07-30T09:00/2026-07-30T10:00",
                        "--json",
                    ],
                    stdout=create_stream,
                    client=client,
                )
                results_stream = io.StringIO()
                results_code = crab_fit.main(
                    [
                        "results",
                        "local-id",
                        "--duration-minutes",
                        "60",
                        "--json",
                    ],
                    stdout=results_stream,
                    client=client,
                )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

        self.assertEqual(create_code, 0)
        self.assertEqual(results_code, 0)
        self.assertEqual(MockCrabFitHandler.create_count, 1)
        created = json.loads(create_stream.getvalue())
        results = json.loads(results_stream.getvalue())
        self.assertEqual(created["event_url"], "https://polls.example/local-id")
        self.assertEqual(results["ranked_candidates"][0]["available_people"], ["Ada"])


class EventIdTests(unittest.TestCase):
    def test_extracts_event_id_from_url(self) -> None:
        self.assertEqual(
            crab_fit.extract_event_id("https://crab.fit/my-event/?source=test"),
            "my-event",
        )

    def test_rejects_invalid_id(self) -> None:
        with self.assertRaises(crab_fit.CrabFitError):
            crab_fit.extract_event_id("bad id")

    def test_rejects_url_from_unconfigured_host(self) -> None:
        with self.assertRaisesRegex(crab_fit.CrabFitError, "configured Crab Fit host"):
            crab_fit.extract_event_id("https://example.com/my-event")


if __name__ == "__main__":
    unittest.main()
