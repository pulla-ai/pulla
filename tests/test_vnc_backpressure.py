"""Frame pressure must not freeze the browser's input channel."""
import os
import socket
import subprocess
import sys
import threading

from pulla.container import vnc_bridge


def test_input_survives_saturated_frame_output():
    client, server = socket.socketpair()
    server.settimeout(3)
    code = ('import socket; from pulla.container.vnc_bridge import relay; '
            f'relay(socket.socket(fileno={client.fileno()}))')
    proc = subprocess.Popen([sys.executable, '-c', code], pass_fds=[client.fileno()],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    client.close()
    stopped = threading.Event()

    def flood():
        try:
            # Deliberately do not read proc.stdout. Fill its pipe and the relay
            # buffers, reproducing a slow/hidden browser pane during scrolling.
            for _ in range(256):
                server.sendall(b'x' * 65536)
        except OSError:
            pass
        finally:
            stopped.set()

    thread = threading.Thread(target=flood, daemon=True)
    thread.start()
    try:
        # Read readiness means frame output has started; leave the pipe full.
        import select
        assert select.select([proc.stdout], [], [], 3)[0]
        # Waiting for send timeout proves downstream backpressure is present.
        assert stopped.wait(4)
        proc.stdin.write(b'keyboard-still-works')
        proc.stdin.flush()
        assert server.recv(128) == b'keyboard-still-works'
    finally:
        proc.terminate()
        proc.communicate(timeout=3)
        server.close()
        thread.join(timeout=1)


def test_partial_writes_preserve_all_frame_bytes():
    client, server = socket.socketpair()
    code = ('import socket; from pulla.container.vnc_bridge import relay; '
            f'relay(socket.socket(fileno={client.fileno()}))')
    proc = subprocess.Popen([sys.executable, '-c', code], pass_fds=[client.fileno()],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    client.close()
    payload = bytes(range(256)) * 8192

    def send():
        server.sendall(payload)
        server.shutdown(socket.SHUT_WR)

    thread = threading.Thread(target=send, daemon=True)
    thread.start()
    try:
        # Keep stdin open while draining output, including the final half-close.
        output = proc.stdout.read()
        assert output == payload
        assert proc.wait(timeout=3) == 0
    finally:
        if proc.poll() is None:
            proc.terminate()
        proc.communicate(timeout=3)
        server.close()
        thread.join(timeout=1)
