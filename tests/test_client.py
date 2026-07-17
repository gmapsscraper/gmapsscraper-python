import json
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from gmapsscraper import GMapsScraper, GMapsScraperError, parse_csv  # noqa: E402


def make_http(responses):
    """Build a fake transport from a list of (status, body) tuples (last one repeats)."""
    calls = []

    def http(method, url, headers, body):
        index = min(len(calls), len(responses) - 1)
        calls.append({"method": method, "url": url, "headers": headers, "body": body})
        return responses[index]

    http.calls = calls
    return http


class ClientTest(unittest.TestCase):
    def test_requires_api_key(self):
        with self.assertRaises(TypeError):
            GMapsScraper("")
        with self.assertRaises(TypeError):
            GMapsScraper("   ")
        with self.assertRaises(TypeError):
            GMapsScraper(None)

    def test_repr_does_not_leak_api_key(self):
        client = GMapsScraper("secret_key")
        self.assertNotIn("secret_key", repr(client))

    def test_create_job_sends_auth_and_wraps_keyword(self):
        http = make_http([(201, json.dumps({"id": "job_1", "credits_remaining": 8}))])
        client = GMapsScraper("key_123", http=http)
        result = client.create_job("coffee shop in Austin TX", email=True)
        self.assertEqual(result["id"], "job_1")
        call = http.calls[0]
        self.assertEqual(call["url"], "https://gmapsscraper.io/api/v1/scrape")
        self.assertEqual(call["headers"]["Authorization"], "Bearer key_123")
        self.assertEqual(
            json.loads(call["body"]),
            {"email": True, "keywords": ["coffee shop in Austin TX"]},
        )

    def test_create_job_keywords_cannot_be_clobbered(self):
        http = make_http([(201, json.dumps({"id": "job_2", "credits_remaining": 6}))])
        client = GMapsScraper("key_123", http=http)
        # Python itself rejects double-passing keywords; nothing reaches the API
        with self.assertRaises(TypeError):
            client.create_job(["a in NYC"], keywords=["evil"], depth=1)
        self.assertEqual(http.calls, [])
        # ...but passing keywords purely as a kwarg is fine
        client.create_job(keywords=["a in NYC", "b in NYC"], depth=1)
        self.assertEqual(
            json.loads(http.calls[0]["body"]),
            {"depth": 1, "keywords": ["a in NYC", "b in NYC"]},
        )

    def test_create_job_rejects_invalid_keywords(self):
        client = GMapsScraper("key_123", http=make_http([(201, "{}")]))
        for bad in ([], "", ["ok", "  "], [None], 42):
            with self.assertRaises(TypeError):
                client.create_job(bad)

    def test_http_error_with_json_body(self):
        http = make_http([(402, json.dumps({"error": "Insufficient credits"}))])
        client = GMapsScraper("key_123", http=http)
        with self.assertRaises(GMapsScraperError) as ctx:
            client.credits()
        self.assertEqual(ctx.exception.status, 402)
        self.assertEqual(str(ctx.exception), "Insufficient credits")

    def test_http_error_with_non_json_body(self):
        http = make_http([(502, "<html>gateway error</html>")])
        client = GMapsScraper("key_123", http=http)
        with self.assertRaises(GMapsScraperError) as ctx:
            client.credits()
        self.assertEqual(ctx.exception.status, 502)
        self.assertIn("HTTP 502", str(ctx.exception))

    def test_network_error_is_wrapped_with_cause(self):
        boom = OSError("connection refused")

        def http(method, url, headers, body):
            raise boom

        client = GMapsScraper("key_123", http=http)
        with self.assertRaises(GMapsScraperError) as ctx:
            client.credits()
        self.assertIn("Network error", str(ctx.exception))
        self.assertIs(ctx.exception.__cause__, boom)

    def test_wait_for_job_polls_until_complete(self):
        http = make_http([
            (200, json.dumps({"id": "job_1", "status": "running"})),
            (200, json.dumps({"id": "job_1", "status": "running"})),
            (200, json.dumps({"id": "job_1", "status": "complete"})),
        ])
        client = GMapsScraper("key_123", http=http)
        seen = []
        job = client.wait_for_job("job_1", poll_interval=0.001, on_progress=lambda j: seen.append(j["status"]))
        self.assertEqual(job["status"], "complete")
        self.assertEqual(seen, ["running", "running", "complete"])

    def test_wait_for_job_raises_on_failed(self):
        http = make_http([(200, json.dumps({"id": "job_1", "status": "failed", "error": "backend exploded"}))])
        client = GMapsScraper("key_123", http=http)
        with self.assertRaises(GMapsScraperError) as ctx:
            client.wait_for_job("job_1", poll_interval=0.001)
        self.assertIn("backend exploded", str(ctx.exception))

    def test_wait_for_job_times_out_but_not_early(self):
        http = make_http([(200, json.dumps({"id": "job_1", "status": "running"}))])
        client = GMapsScraper("key_123", http=http)
        start = time.monotonic()
        with self.assertRaises(GMapsScraperError) as ctx:
            client.wait_for_job("job_1", poll_interval=0.005, timeout=0.03)
        self.assertIn("Timed out", str(ctx.exception))
        self.assertGreaterEqual(time.monotonic() - start, 0.03)

    def test_scrape_full_flow(self):
        csv_text = 'title,phone,email\n"Joe\'s ""Best"" Pizza, Inc",+1 555,joe@example.com\nBar,+2 555,\n'

        def http(method, url, headers, body):
            if url.endswith("/scrape"):
                return 201, json.dumps({"id": "job_9", "credits_remaining": 6})
            if url.endswith("/download"):
                return 200, csv_text
            return 200, json.dumps({"id": "job_9", "status": "complete"})

        bodies = []

        def recording_http(method, url, headers, body):
            if body is not None:
                bodies.append(json.loads(body))
            return http(method, url, headers, body)

        client = GMapsScraper("key_123", http=recording_http)
        records = client.scrape(["pizza in NYC"], poll_interval=0.001, email=True)
        # Client-side polling options must never leak into the API request body
        self.assertEqual(bodies, [{"email": True, "keywords": ["pizza in NYC"]}])
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["title"], 'Joe\'s "Best" Pizza, Inc')
        self.assertEqual(records[0]["email"], "joe@example.com")
        self.assertEqual(records[1]["email"], "")

    def test_job_id_is_url_quoted(self):
        http = make_http([(200, json.dumps({"id": "x", "status": "complete"}))])
        client = GMapsScraper("key_123", http=http)
        client.get_job("job/../weird id")
        self.assertIn("/jobs/job%2F..%2Fweird%20id", http.calls[0]["url"])


class ParseCsvTest(unittest.TestCase):
    def test_quoted_newlines_and_crlf(self):
        rows = parse_csv('a,b\r\n"line1\nline2",x\r\n')
        self.assertEqual(rows, [{"a": "line1\nline2", "b": "x"}])

    def test_empty_and_header_only(self):
        self.assertEqual(parse_csv(""), [])
        self.assertEqual(parse_csv("a,b\n"), [])

    def test_strips_utf8_bom(self):
        rows = parse_csv("\ufefftitle,phone\nJoe,+1 555\n")
        self.assertEqual(rows, [{"title": "Joe", "phone": "+1 555"}])

    def test_short_rows_fill_empty_strings(self):
        rows = parse_csv("a,b,c\n1,2\n")
        self.assertEqual(rows, [{"a": "1", "b": "2", "c": ""}])


if __name__ == "__main__":
    unittest.main()
