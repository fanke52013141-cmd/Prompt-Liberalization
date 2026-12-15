"""Transport facts shared by the full and lightweight clients.

Only positive evidence that no application request could have been accepted may
release a reservation. In particular, retryability is not evidence of non-delivery.
"""
import socket
import ssl
import urllib.error


def dispatch_outcome(*, code=None, http_status=None, error=None):
    if code in ("PARAM_UNSUPPORTED", "CONFIG_INVALID", "REQUEST_INVALID"):
        return "not_sent"
    if isinstance(error, urllib.error.HTTPError):
        http_status = error.code
    elif isinstance(error, urllib.error.URLError):
        error = error.reason
    if isinstance(error, (socket.gaierror, ConnectionRefusedError, ssl.SSLCertVerificationError)):
        return "not_sent"
    # 408, 409 and gateway/5xx responses do not prove the original work stopped.
    if http_status in (400, 401, 403, 404, 405, 406, 407, 410, 411, 413, 414, 415, 422, 429):
        return "rejected"
    if http_status is None and code in ("AUTH_FAILED", "RATE_LIMITED"):
        return "rejected"
    return "sent_unknown"
