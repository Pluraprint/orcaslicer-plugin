"""TLS for connections to the Pluraprint server.

OrcaSlicer's embedded Python does not set up a certificate store. Pluraprint instances often
run on private networks with certificates from the organization's own authority, which only
the operating system trusts, so the plugin verifies certificates with the operating system's
trust store through the vendored ``truststore`` package (Windows and macOS). If that is
unavailable, it falls back to Python's defaults, which on Windows also read the system store.
"""

from __future__ import annotations

import logging
import ssl

_log = logging.getLogger(__name__)


def create_ssl_context() -> ssl.SSLContext:
    try:
        from pluraprint_orcaslicer._vendor import truststore  # noqa: PLC0415
    except ImportError:
        truststore = None
    if truststore is not None:
        try:
            context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        except Exception:  # noqa: BLE001 - any failure falls back to Python's defaults.
            _log.warning("tls.truststore_unavailable", exc_info=True)
        else:
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            return context
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context
