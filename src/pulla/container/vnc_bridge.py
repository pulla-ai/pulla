"""Bounded, full-duplex RFB relay, executed with Python inside the container.

A slow viewer must not block keyboard input: blocking stdout writes in the
same loop as socket reads used to stop both directions under frame pressure.
"""
import os
import selectors
import socket
import subprocess
import time

BUFFER_LIMIT = 256 * 1024


def relay(sock, input_fd=0, output_fd=1):
    sock.setblocking(False)
    os.set_blocking(input_fd, False)
    os.set_blocking(output_fd, False)
    outgoing, incoming = bytearray(), bytearray()
    input_open = True
    socket_open = True
    with selectors.DefaultSelector() as selector:
        while True:
            interests = {
                input_fd: selectors.EVENT_READ if input_open and socket_open and len(outgoing) < BUFFER_LIMIT else 0,
                output_fd: selectors.EVENT_WRITE if incoming else 0,
                sock: ((selectors.EVENT_READ if len(incoming) < BUFFER_LIMIT else 0)
                       | (selectors.EVENT_WRITE if outgoing else 0)) if socket_open else 0,
            }
            for fd, mask in interests.items():
                try:
                    selector.get_key(fd)
                except KeyError:
                    if mask:
                        selector.register(fd, mask)
                else:
                    if mask:
                        selector.modify(fd, mask)
                    else:
                        selector.unregister(fd)
            for key, mask in selector.select():
                try:
                    if key.fileobj == input_fd:
                        data = os.read(input_fd, min(65536, BUFFER_LIMIT - len(outgoing)))
                        if not data:
                            input_open = False
                        outgoing.extend(data)
                    elif key.fileobj == output_fd:
                        count = os.write(output_fd, incoming)
                        del incoming[:count]
                    else:
                        if mask & selectors.EVENT_READ:
                            data = sock.recv(min(65536, BUFFER_LIMIT - len(incoming)))
                            if not data:
                                socket_open = False
                                outgoing.clear()
                            incoming.extend(data)
                        if socket_open and mask & selectors.EVENT_WRITE:
                            count = sock.send(outgoing)
                            del outgoing[:count]
                except BlockingIOError:
                    continue
                except (BrokenPipeError, ConnectionResetError):
                    return
            if not input_open and not outgoing:
                return
            if not socket_open and not incoming:
                return


def main():
    def connect():
        return socket.create_connection(('127.0.0.1', 5900), timeout=2)
    try:
        sock = connect()
    except OSError:
        subprocess.Popen(['x11vnc', '-display', ':99', '-localhost', '-rfbport', '5900',
                          '-nopw', '-forever', '-shared', '-noshm', '-quiet'],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for attempt in range(30):
            time.sleep(.1)
            try:
                sock = connect()
                break
            except OSError:
                if attempt == 29:
                    raise
    with sock:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        relay(sock)


if __name__ == '__main__':
    main()
