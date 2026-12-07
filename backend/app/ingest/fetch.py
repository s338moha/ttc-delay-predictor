"""HTTP fetching of GTFS-Realtime protobuf feeds with retry + exponential backoff."""
from __future__ import annotations

import logging
import time
from collections.abc import Callable

import requests
from google.protobuf.message import DecodeError
from google.transit import gtfs_realtime_pb2

log = logging.getLogger(__name__)

RETRYABLE_STATUS = {429, 500, 502, 503, 504}
USER_AGENT = "ttc-delay-predictor/0.1 (open-source portfolio project)"


class FeedError(Exception):
    pass


class FeedFetcher:
    def __init__(
        self,
        timeout: float = 15.0,
        max_retries: int = 3,
        session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.timeout = timeout
        self.max_retries = max(1, max_retries)
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", USER_AGENT)
        self._sleep = sleep

    def fetch(self, url: str) -> gtfs_realtime_pb2.FeedMessage:
        delay, last_err = 1.0, None
        for attempt in range(1, self.max_retries + 1):
            try:
                resp = self.session.get(url, timeout=self.timeout)
                if resp.status_code in RETRYABLE_STATUS:
                    raise FeedError(f"HTTP {resp.status_code}")
                if resp.status_code >= 400:  # client errors will not fix themselves; fail fast
                    raise FeedError(f"HTTP {resp.status_code} (not retried)")
                msg = gtfs_realtime_pb2.FeedMessage()
                msg.ParseFromString(resp.content)
                if not msg.HasField("header"):
                    raise FeedError("feed has no header")
                return msg
            except FeedError as e:
                if "not retried" in str(e):
                    raise
                last_err = e
            except (requests.ConnectionError, requests.Timeout, DecodeError) as e:
                last_err = e
            log.warning("Fetch %s failed (attempt %d/%d): %s", url, attempt, self.max_retries, last_err)
            if attempt < self.max_retries:
                self._sleep(delay)
                delay *= 2
        raise FeedError(f"{url}: giving up after {self.max_retries} attempts: {last_err}")
