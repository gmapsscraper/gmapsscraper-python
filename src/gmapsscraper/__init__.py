"""Official Python SDK for the gmapsscraper.io API.

Scrape Google Maps business data — names, addresses, phones, emails,
websites, ratings, reviews. Get a free API key (10 credits) at
https://gmapsscraper.io/dashboard
"""

from __future__ import annotations

import csv as _csv
import io
import json
import time
import urllib.error
import urllib.request
from urllib.parse import quote
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple, Union

__version__ = "0.1.0"
__all__ = ["GMapsScraper", "GMapsScraperError", "parse_csv"]

DEFAULT_BASE_URL = "https://gmapsscraper.io/api/v1"

# (method, url, headers, body) -> (status_code, response_text)
HttpCallable = Callable[[str, str, Dict[str, str], Optional[str]], Tuple[int, str]]

BusinessRecord = Dict[str, str]
Job = Dict[str, Any]


class GMapsScraperError(Exception):
    """Raised for HTTP errors, network failures, failed jobs and timeouts.

    Attributes:
        status: HTTP status code, if the error came from an HTTP response.
        body: Parsed JSON error body or failed job dict, when available.
    """

    def __init__(self, message: str, status: Optional[int] = None, body: Any = None):
        super().__init__(message)
        self.status = status
        self.body = body


def _default_http(
    method: str, url: str, headers: Dict[str, str], body: Optional[str], timeout: float = 120.0
) -> Tuple[int, str]:
    request = urllib.request.Request(
        url,
        data=body.encode("utf-8") if body is not None else None,
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.getcode(), response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


class GMapsScraper:
    """Client for the gmapsscraper.io REST API.

    Args:
        api_key: Your API key — get one at https://gmapsscraper.io/dashboard
        base_url: API base URL (default: https://gmapsscraper.io/api/v1).
        http_timeout: Per-request HTTP timeout in seconds for the default
            transport (default: 120). Independent of the job-polling ``timeout``.
        http: Optional transport override for testing:
            ``(method, url, headers, body) -> (status_code, response_text)``.
    """

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        http_timeout: float = 120.0,
        http: Optional[HttpCallable] = None,
    ):
        if not isinstance(api_key, str) or not api_key.strip():
            raise TypeError("api_key is required — get one at https://gmapsscraper.io/dashboard")
        self._api_key = api_key
        self.base_url = base_url.rstrip("/")
        self._http = http or (
            lambda method, url, headers, body: _default_http(method, url, headers, body, timeout=http_timeout)
        )

    def __repr__(self) -> str:  # never expose the API key in logs/repr
        return f"GMapsScraper(base_url={self.base_url!r})"

    def _request(self, path: str, *, method: str = "GET", body: Any = None, raw: bool = False) -> Any:
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "User-Agent": f"gmapsscraper-python/{__version__}",
        }
        payload = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            payload = json.dumps(body)
        try:
            status, text = self._http(method, f"{self.base_url}{path}", headers, payload)
        except GMapsScraperError:
            raise
        except Exception as exc:
            raise GMapsScraperError(f"Network error: {exc}") from exc
        if not 200 <= status < 300:
            err_body: Any = None
            try:
                err_body = json.loads(text)
            except ValueError:
                pass
            api_error = err_body.get("error") if isinstance(err_body, dict) else None
            if isinstance(api_error, str) and api_error:
                message = api_error
            elif api_error is not None:
                message = json.dumps(api_error)
            else:
                message = f"Request failed with HTTP {status}"
            raise GMapsScraperError(message, status=status, body=err_body)
        if raw:
            return text
        try:
            return json.loads(text)
        except ValueError as exc:
            raise GMapsScraperError(f"Failed to parse response: {exc}", status=status) from exc

    def create_job(self, keywords: Union[str, Iterable[str]], **options: Any) -> Dict[str, Any]:
        """Submit a scrape job. Costs 2 credits.

        Option names match the REST API wire format and are stable:
        ``email``, ``depth``, ``zoom``, ``radius``, ``lang``, ``fast_mode``,
        ``max_time``, ``lat``, ``lon``, ``name``.

        Returns:
            ``{"id": "job_xxx", "credits_remaining": 8}``
        """
        try:
            kw = [keywords] if isinstance(keywords, str) else list(keywords)
        except TypeError:
            raise TypeError(
                'keywords must be a non-empty string or an iterable of non-empty strings, '
                'e.g. "coffee shop in Austin TX"'
            ) from None
        if not kw or any(not isinstance(k, str) or not k.strip() for k in kw):
            raise TypeError(
                'keywords must be a non-empty string or an iterable of non-empty strings, '
                'e.g. "coffee shop in Austin TX"'
            )
        return self._request("/scrape", method="POST", body={**options, "keywords": kw})

    def get_job(self, job_id: str) -> Job:
        """Get job status: ``{"id", "status": "running"|"complete"|"failed", "name"}``."""
        return self._request(f"/jobs/{quote(job_id, safe='')}")

    def wait_for_job(
        self,
        job_id: str,
        *,
        poll_interval: float = 10.0,
        timeout: float = 3600.0,
        on_progress: Optional[Callable[[Job], None]] = None,
    ) -> Job:
        """Poll a job until it completes; raises GMapsScraperError on failure or timeout."""
        start = time.monotonic()
        while True:
            job = self.get_job(job_id)
            if on_progress is not None:
                on_progress(job)
            status = job.get("status")
            if status == "complete":
                return job
            if status == "failed":
                reason = job.get("error")
                suffix = f": {reason}" if isinstance(reason, str) and reason else ""
                raise GMapsScraperError(f"Job {job_id} failed{suffix}", body=job)
            remaining = timeout - (time.monotonic() - start)
            if remaining <= 0:
                raise GMapsScraperError(f"Timed out after {timeout}s waiting for job {job_id}", body=job)
            time.sleep(min(poll_interval, remaining))

    def download_csv(self, job_id: str) -> str:
        """Download job results as a raw CSV string.

        Columns: title, address, phone, email, website, rating, reviews_count,
        category, latitude, longitude, google_maps_url, opening_hours.

        Note: the full CSV is buffered in memory; typical result sets are a few
        hundred KB at most.
        """
        return self._request(f"/jobs/{quote(job_id, safe='')}/download", raw=True)

    def download_records(self, job_id: str) -> List[BusinessRecord]:
        """Download job results parsed into a list of dicts (one per business)."""
        return parse_csv(self.download_csv(job_id))

    def scrape(
        self,
        keywords: Union[str, Iterable[str]],
        *,
        poll_interval: float = 10.0,
        timeout: float = 3600.0,
        on_progress: Optional[Callable[[Job], None]] = None,
        **options: Any,
    ) -> List[BusinessRecord]:
        """One call: create a job, wait for completion, return parsed records."""
        job = self.create_job(keywords, **options)
        job_id = job.get("id") if isinstance(job, dict) else None
        if not job_id:
            raise GMapsScraperError("Malformed response from /scrape: missing job id", body=job)
        self.wait_for_job(job_id, poll_interval=poll_interval, timeout=timeout, on_progress=on_progress)
        return self.download_records(job_id)

    def credits(self) -> Dict[str, Any]:
        """Get remaining credit balance: ``{"credits": 8}``."""
        return self._request("/credits")


def parse_csv(text: str) -> List[BusinessRecord]:
    """Parse RFC 4180 CSV text (strips a UTF-8 BOM) into a list of dicts."""
    if text.startswith("\ufeff"):
        text = text[1:]
    reader = _csv.DictReader(io.StringIO(text))
    records: List[BusinessRecord] = []
    for row in reader:
        records.append({
            key: (value if isinstance(value, str) else "")
            for key, value in row.items()
            if key is not None
        })
    return records
