"""Windows side of the optional bridge.

Run it inside the logged-in desktop session (double-click, or a scheduled
task that starts at logon with "run only when user is logged on"). It keeps
trying to connect to the agent machine; for each connection it starts its
own Altium MCP server and joins that server's stdin/stdout to the
connection. Because it runs in the desktop session, the scripts the server
starts can reach the Altium Designer that is open on the desktop.

Usage:  python win_side.py <agent address> <port> <MCP server command...>
e.g.    python win_side.py 192.168.1.20 47920 python C:\\path\\to\\plugin\\start_server.py
Shared secret: environment variable VM_BRIDGE_TOKEN, or token.txt next to
this file (the same value as on the agent side). Server errors go to
server.log next to this file.
"""
import os, socket, subprocess, sys, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))


def load_token():
    token = os.environ.get("VM_BRIDGE_TOKEN", "").strip()
    if not token:
        try:
            token = open(os.path.join(HERE, "token.txt"), encoding="utf-8").read().strip()
        except OSError:
            token = ""
    if not token:
        sys.exit("vm-bridge: no token. Set VM_BRIDGE_TOKEN or put token.txt next to win_side.py.")
    return token


if len(sys.argv) < 4:
    sys.exit(__doc__)
HOST, PORT, CMD = sys.argv[1], int(sys.argv[2]), sys.argv[3:]
TOKEN = load_token()


def serve(s):
    """One client session: its own MCP server, until either side ends.
    Several run at once (one per session); the MCP servers share Altium's
    exchange folder through their own lock."""
    s.settimeout(None)
    s.sendall((TOKEN + "\n").encode())
    log = open(os.path.join(HERE, "server.log"), "ab")
    # 0x08000000 = CREATE_NO_WINDOW: no console window; server errors go to server.log
    p = subprocess.Popen(CMD, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                         creationflags=0x08000000 if os.name == "nt" else 0)

    def down():                       # agent -> MCP server
        try:
            for line in s.makefile("rb"):
                p.stdin.write(line); p.stdin.flush()
        except OSError:
            pass
        try: p.stdin.close()
        except OSError: pass

    def up():                         # MCP server -> agent
        try:
            for line in p.stdout:
                s.sendall(line)
        except OSError:
            pass

    d = threading.Thread(target=down, daemon=True); d.start()
    threading.Thread(target=up, daemon=True).start()
    # Do not wait for p.stdout to end: the Altium (X2.EXE) the server starts
    # inherits that pipe and keeps it open, so the end never comes. Finish when
    # the agent disconnects or the server exits, whichever happens first.
    while d.is_alive() and p.poll() is None:
        time.sleep(0.5)
    try: p.wait(timeout=10)
    except subprocess.TimeoutExpired: p.kill()   # ends the server only, never Altium
    try: s.close()
    except OSError: pass
    log.close()


# Keep connecting while a session is being served, so the agent side of a
# second session is picked up within seconds.
while True:
    try:
        conn = socket.create_connection((HOST, PORT), timeout=5)
    except OSError:
        time.sleep(2); continue
    threading.Thread(target=serve, args=(conn,), daemon=True).start()
    time.sleep(1)
