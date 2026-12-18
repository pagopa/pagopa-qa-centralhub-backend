from __future__ import annotations

from celery import Celery

from app.config import settings


def _redis_url_with_ssl(url: str) -> str:
    """Append ssl_cert_reqs=CERT_NONE to rediss:// URLs that lack it.

    Celery requires this parameter to be explicit when the scheme is rediss://.
    Azure Cache for Redis uses managed TLS certificates, so CERT_NONE is the
    standard setting used in PagoPA environments.
    """
    if url.startswith("rediss://") and "ssl_cert_reqs" not in url:
        separator = "&" if "?" in url else "?"
        return f"{url}{separator}ssl_cert_reqs=CERT_NONE"
    return url


_broker_url = _redis_url_with_ssl(settings.redis_url)

celery_app = Celery(
    "qachub",
    broker=_broker_url,
    backend=_broker_url,
)
celery_app.conf.update(
    task_default_queue=settings.celery_queue,
    task_default_exchange=settings.celery_queue,
    task_default_routing_key=settings.celery_queue,
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
)

from app.tasks import (
    enrich_status_page,  # noqa: E402, F401
    messaging,  # noqa: E402, F401
    recompute_flaky_scores,  # noqa: E402, F401
    sync_ea,  # noqa: E402, F401
    sync_ea_apim,  # noqa: E402, F401
    sync_nrt_ticket_status,  # noqa: E402, F401
    sync_sanp_health,  # noqa: E402, F401
    sync_status_page,  # noqa: E402, F401
    sync_test_lifecycle,  # noqa: E402, F401
    sync_test_lifecycle_jira,  # noqa: E402, F401
    sync_test_lifecycle_nrt,  # noqa: E402, F401
)
