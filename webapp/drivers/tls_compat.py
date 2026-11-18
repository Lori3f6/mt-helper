"""Narrow certificate pin compatibility for the M-Team download outage."""
import hashlib
import http.client
import logging
import ssl
import urllib.request

from .http_cancel import _CancellableHTTPHandler

LOGGER = logging.getLogger(__name__)
MTEAM_DOWNLOAD_PINS = {
    'hs1.holysalt.org': '03830b133490d1c0df32faa4d4e596e15e1b10bde49d35a5d50106d7384ff853',
}


class PinnedExpiryHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, pins, cancellation=None):
        super().__init__()
        self.pins = dict(pins)
        self.cancellation = cancellation

    def https_open(self, request):
        pins = self.pins

        class Connection(http.client.HTTPSConnection):
            def connect(self):
                try:
                    super().connect()
                    return
                except ssl.SSLCertVerificationError as exc:
                    target = (self._tunnel_host or self.host).lower()
                    if exc.verify_code != 10 or target not in pins:
                        raise
                    # Reconnect before any HTTP headers are transmitted. Preserve
                    # HTTPConnection's request state while replacing the socket.
                    if self.sock is not None:
                        self.sock.close()
                    self.sock = None
                # Authenticate the exact certificate before sending any HTTP headers.
                self._context = ssl._create_unverified_context()
                super().connect()
                actual = hashlib.sha256(self.sock.getpeercert(binary_form=True)).hexdigest()
                if actual != pins[target]:
                    self.close()
                    raise ssl.SSLCertVerificationError('Download certificate fingerprint mismatch')
                LOGGER.warning('mteam_download_tls_compat host=%s reason=expired_certificate '
                               'authentication=sha256_pin fingerprint=%s', target, actual)

        if self.cancellation:
            return _CancellableHTTPHandler._open(self, request, Connection)
        return self.do_open(Connection, request)
