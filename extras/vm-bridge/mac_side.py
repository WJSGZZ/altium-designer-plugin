"""Agent side of the optional bridge (Mac or any non-Windows machine).

The MCP client starts this as an stdio MCP server. It listens on the
address the Windows machine can reach, waits for win_side.py there to
connect, then passes the client's stdin/stdout through to the real Altium
MCP server on Windows.

Usage:  python3 mac_side.py <listen address> [port]
        (default port 47920; the address is this machine's IP on the
        network the Windows VM or PC shares with it)
Shared secret: environment variable VM_BRIDGE_TOKEN, or token.txt next to
this file. Both sides must use the same value; it keeps other programs
from posing as the Windows side.
"""
import os, socket, sys, threading


def load_token():
    token = os.environ.get("VM_BRIDGE_TOKEN", "").strip()
    if not token:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "token.txt")
        try:
            token = open(path, encoding="utf-8").read().strip()
        except OSError:
            token = ""
    if not token:
        sys.exit("vm-bridge: no token. Set VM_BRIDGE_TOKEN or put token.txt next to mac_side.py.")
    return token


if len(sys.argv) < 2:
    sys.exit(__doc__)
HOST = sys.argv[1]
PORT = int(sys.argv[2]) if len(sys.argv) > 2 else 47920
TOKEN = load_token()

srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind((HOST, PORT)); srv.listen(1)
srv.settimeout(30)   # the Windows side retries every 2 s; 30 s without it usually means Windows is off or not logged in
while True:
    try:
        conn, addr = srv.accept()
    except socket.timeout:
        sys.exit("vm-bridge: Windows did not connect within 30 s. Check that it is on and logged in to the desktop.")
    conn.settimeout(None)
    f = conn.makefile("rb")
    if f.readline().strip().decode(errors="ignore") == TOKEN:
        break
    conn.close()                      # wrong token: drop it and keep waiting
srv.close()
sys.stderr.write(f"vm-bridge: Windows connected from {addr[0]}\n")


def up():                             # MCP client -> Windows
    for line in sys.stdin.buffer:
        conn.sendall(line)
    conn.shutdown(socket.SHUT_WR)


threading.Thread(target=up, daemon=True).start()
for line in f:                        # Windows -> MCP client
    sys.stdout.buffer.write(line); sys.stdout.buffer.flush()
