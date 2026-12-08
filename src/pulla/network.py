"""urllib transports whose sockets participate in the active tool cancellation."""
import socket
import urllib.request

from pulla.execution import check_active, register_abort


def _disconnect(sock):
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        sock.close()


class _TrackedConnection:
    def connect(self):
        check_active()
        register_abort(lambda: _disconnect(self.sock))
        timeout = self.timeout
        self.timeout = min(timeout, 5) if isinstance(timeout, (int, float)) else 5
        try:
            super().connect()
            check_active()  # A cancelled DNS/connect must never send the request.
            if self.sock is not None:
                self.sock.settimeout(timeout if timeout is None or isinstance(timeout, (int, float)) else socket.getdefaulttimeout())
        except BaseException:
            self.close()
            raise
        finally:
            self.timeout = timeout

    def getresponse(self):
        check_active()
        response = super().getresponse()
        # http.client may transfer ownership to the response on Connection: close.
        sock = getattr(getattr(getattr(response, 'fp', None), 'raw', None), '_sock', None)
        register_abort(lambda: _disconnect(sock))
        return response


class _HTTP(urllib.request.HTTPHandler):
    def do_open(self, http_class, request, **kwargs):
        tracked = type('CancellableHTTP', (_TrackedConnection, http_class), {})
        return super().do_open(tracked, request, **kwargs)


class _HTTPS(urllib.request.HTTPSHandler):
    def do_open(self, http_class, request, **kwargs):
        tracked = type('CancellableHTTPS', (_TrackedConnection, http_class), {})
        return super().do_open(tracked, request, **kwargs)


def cancellation_handlers(context=None):
    return _HTTP(), _HTTPS(context=context)
