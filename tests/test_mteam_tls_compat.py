import hashlib
import ssl
import unittest
from unittest.mock import Mock, patch
from webapp.drivers.tls_compat import PinnedExpiryHTTPSHandler
from webapp.drivers.http import UrlSession


class PinnedExpiryTests(unittest.TestCase):
    def run_connection(self, host='hs1.holysalt.org', code=10, match=True):
        cert = b'test-certificate'
        handler = PinnedExpiryHTTPSHandler({host: hashlib.sha256(cert).hexdigest() if match else 'wrong'})
        error = ssl.SSLCertVerificationError(1, 'expired')
        error.verify_code = code
        calls = []
        def connect(connection):
            calls.append(connection._context.verify_mode)
            if len(calls) == 1: raise error
            connection.sock = Mock()
            connection.sock.getpeercert.return_value = cert
        def open_connection(cls, req):
            connection = cls(req.host)
            connection.connect()
            return connection
        with patch('http.client.HTTPSConnection.connect', connect), patch.object(handler, 'do_open', side_effect=open_connection):
            result = handler.https_open(__import__('urllib.request', fromlist=['Request']).Request('https://' + host))
        return calls, result

    def test_exact_pin_allows_only_expired_cert(self):
        calls, connection = self.run_connection()
        self.assertEqual(calls, [ssl.CERT_REQUIRED, ssl.CERT_NONE])
        connection.sock.getpeercert.assert_called_once_with(binary_form=True)

    def test_pin_mismatch_rejected(self):
        with self.assertRaisesRegex(ssl.SSLCertVerificationError, 'fingerprint mismatch'):
            self.run_connection(match=False)

    def test_other_certificate_errors_rejected(self):
        with self.assertRaises(ssl.SSLCertVerificationError): self.run_connection(code=62)

    def test_unlisted_host_rejected(self):
        handler = PinnedExpiryHTTPSHandler({'hs1.holysalt.org': 'pin'})
        error = ssl.SSLCertVerificationError(1, 'expired'); error.verify_code = 10
        def open_connection(cls, req): cls('other.invalid').connect()
        with patch('http.client.HTTPSConnection.connect', side_effect=error), patch.object(handler, 'do_open', side_effect=open_connection):
            with self.assertRaises(ssl.SSLCertVerificationError): handler.https_open(Mock())

    def test_regular_api_requests_never_select_compatibility(self):
        session = UrlSession(); session.download_tls_pins = {'hs1.holysalt.org': 'pin'}
        seen = []
        def read(request, timeout, *, decode):
            seen.append(request._download_tls_compat)
            return 200, b'ok'
        with patch.object(session, '_read_response', side_effect=read):
            session.request_bytes('GET', 'https://test.invalid', operation='mteam:detail')
            session.request_bytes('GET', 'https://test.invalid', operation='mteam:download')
        self.assertEqual(seen, [False, True])
