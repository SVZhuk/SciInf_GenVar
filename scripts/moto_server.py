"""Local S3 (moto server) with access logs in the API format; runs in the s3 Compose service.

The bucket named by S3_BUCKET is created at startup, so it exists again after every restart
(moto keeps objects in memory).

Usage (inside the motoserver/moto image): python /scripts/moto_server.py
"""

import logging
import os
import time

from moto.core.models import DEFAULT_ACCOUNT_ID
from moto.moto_server.werkzeug_app import (
    DomainDispatcherApplication,
    MotoRequestHandler,
    create_backend_app,
)
from moto.s3.models import s3_backends
from werkzeug import serving

# Same as app.core.logging.LOG_FORMAT; the moto image has no app package to import it from.
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
REGION = "us-east-1"

logger = logging.getLogger("moto.request")


class AccessLogRequestHandler(MotoRequestHandler):
    """One line per request: method, path without query string, status, duration."""

    _start: float | None = None

    def parse_request(self) -> bool:
        # Runs once the request line is read, also for requests rejected as malformed.
        self._start = time.perf_counter()
        return super().parse_request()

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        duration = "-"
        if self._start is not None:
            duration = f"{(time.perf_counter() - self._start) * 1000:.1f}"
        status = int(code) if str(code).isdigit() else 0
        level = logging.INFO
        if status >= 500:
            level = logging.ERROR
        elif status >= 400:
            level = logging.WARNING
        path = getattr(self, "path", "-").split("?", 1)[0]  # unset if the request line was bad
        logger.log(level, "%s %s -> %s (%s ms)", self.command or "-", path, code, duration)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
    bucket = os.environ["S3_BUCKET"]
    s3_backends[DEFAULT_ACCOUNT_ID]["global"].create_bucket(bucket, REGION)
    logger.info("Created bucket %s", bucket)
    serving._log_add_style = False  # no ANSI colour codes in the startup lines
    app = DomainDispatcherApplication(create_backend_app)
    serving.run_simple("0.0.0.0", 5000, app, threaded=True, request_handler=AccessLogRequestHandler)


if __name__ == "__main__":
    main()
