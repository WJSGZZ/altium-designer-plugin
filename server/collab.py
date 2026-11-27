"""Working beside the user in the same Altium, on the same documents.

The user may be editing in Altium while the MCP changes the design. Both
work on the one copy Altium holds in memory, so they never see two versions;
the danger is the MCP acting on what it read minutes ago. This module holds
the pure-Python parts of the rules that keep the two out of each other's way
(unit-tested in tests/test_collab.py):

* Expected state: an edit can carry what the caller last saw (a part's
  position, a match count); Altium reads the object again right before the
  change and skips it when it differs.
* The AI's version comes first (the user, 11-16: when both edit, he is
  mostly practising). A selection no longer keeps the AI off an object
  unless ALTIUM_MCP_RESPECT_SELECTION=1; it is reported instead.
* Seeing the user's work: after each AI edit the document's object list is
  kept as a baseline; before the next edit (or on request) the difference
  is the user's changes, for the AI to check its own work against.
* The user in a command (placing a wire...): an edit waits until he is out.
* Busy: while Altium shows a dialog or is not responding, calls wait and
  retry (wait_until_free) instead of failing at once.
* Change log: every change the MCP makes is appended to changes.log with
  time, tool and document, for the user to read.
* Backups: before a batch of changes the project folder is copied with
  snapshot.ps1, at most once per 10 minutes per project unless a file in it
  changed since; the user's version of a document the AI is about to edit
  over is kept as an object list. The whole backup folder has a size cap.

Nothing here talks to Altium; the Windows-only calls (powershell) are made
by run_snapshot and only when called.
"""
import asyncio
import os
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Awaitable, Callable, Dict, Iterable, List, Optional, Tuple

# --------------------------------------------------------------------------
# Busy: wait while Altium cannot take a command

DEFAULT_BUSY_WAIT = 120.0   # seconds a call waits for Altium to be free
MAX_BUSY_WAIT = 1800.0
BUSY_POLL = 3.0             # seconds between two looks
BUSY_ENV = "ALTIUM_MCP_BUSY_WAIT"


def busy_wait_seconds(override=None, env=None) -> float:
    """How long a call waits for a busy Altium: override when given, else the
    environment variable ALTIUM_MCP_BUSY_WAIT, else 120 s; 0 fails at once
    as before. Clamped to 0..1800."""
    env = os.environ if env is None else env
    value = override
    if value is None:
        raw = env.get(BUSY_ENV, "")
        try:
            value = float(raw) if raw.strip() else DEFAULT_BUSY_WAIT
        except ValueError:
            value = DEFAULT_BUSY_WAIT
    try:
        value = float(value)
    except (TypeError, ValueError):
        value = DEFAULT_BUSY_WAIT
    if value != value:  # NaN
        value = DEFAULT_BUSY_WAIT
    return max(0.0, min(MAX_BUSY_WAIT, value))


async def wait_until_free(probe: Callable[[], Awaitable[Optional[str]]], limit: float,
                          interval: float = BUSY_POLL,
                          sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                          clock: Callable[[], float] = time.monotonic,
                          stop: Callable[[str], bool] = lambda reason: False) -> Tuple[Optional[str], float]:
    """Look at Altium until it is free or limit seconds have passed.

    probe() returns None when Altium can take a command, else why not (the
    message to report). Returns (None, seconds waited) once free, or (the
    last reason, seconds waited) when it stayed busy. A free Altium costs one
    probe and no wait, so nothing gets slower when nothing is in the way. A
    reason stop() accepts is an error, not the user being busy, and is
    returned at once as before (a script of ours stuck in Altium)."""
    start = clock()
    while True:
        reason = await probe()
        waited = clock() - start
        if reason is None:
            return None, waited
        if waited >= limit or stop(reason):
            return reason, waited
        await sleep(max(0.05, min(interval, limit - waited)))


def busy_message(reason: str, waited: float) -> str:
    """The error for a call that waited in vain: why, and for how long."""
    if waited < 1:
        return reason
    return (f"{reason} (Waited {waited:.0f} s for Altium to become free; set busy_wait_seconds or "
            f"the {BUSY_ENV} environment variable to wait longer.)")


# --------------------------------------------------------------------------
# Expected state, sent along with an edit

LAYERS = ("top", "bottom")


class ExpectError(ValueError):
    pass


def _num(v, what) -> str:
    if isinstance(v, bool):
        raise ExpectError(f"{what} must be a number")
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ExpectError(f"{what} must be a number")
    if f != f or abs(f) > 1e7:
        raise ExpectError(f"{what} is out of range")
    return repr(round(f, 4))


def pcb_expect(expect, what: str = "expect") -> str:
    """A PCB part's expected state as the bridge reads it: 'x;y;rotation;layer'
    (mils from the board origin, degrees, top/bottom), an empty field not
    checked; '' for no expectation. expect is a dict with any of x, y,
    rotation, layer (get_layout's and place_components' form)."""
    if expect is None or expect == {}:
        return ""
    if not isinstance(expect, dict):
        raise ExpectError(f"{what} must be an object with x, y, rotation and/or layer")
    unknown = sorted(set(expect) - {"x", "y", "rotation", "layer"})
    if unknown:
        raise ExpectError(f"{what} does not take {', '.join(unknown)}")
    if ("x" in expect) != ("y" in expect):
        raise ExpectError(f"{what}: give both x and y, or neither")
    fields = ["", "", "", ""]
    if "x" in expect:
        fields[0] = _num(expect["x"], f"{what}.x")
        fields[1] = _num(expect["y"], f"{what}.y")
    if expect.get("rotation") is not None:
        fields[2] = _num(expect["rotation"], f"{what}.rotation")
    if expect.get("layer") not in (None, ""):
        layer = str(expect["layer"]).strip().lower()
        if layer not in LAYERS:
            raise ExpectError(f"{what}.layer must be 'top' or 'bottom'")
        fields[3] = layer
    return ";".join(fields)


def expect_count(value, what: str = "expect_count") -> int:
    """-1 for no expectation, else the number of objects the caller expects
    the filters to match (what a dry run reported)."""
    if value is None:
        return -1
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ExpectError(f"{what} must be a whole number of at least 0")
    return value


# --------------------------------------------------------------------------
# What a sandbox run reports through its log

CHANGE_PREFIX = "CHANGE: "          # SbxChange(Doc, Text)
SAVED_PREFIX = "SAVED: "            # SaveDoc saved: path|user_unsaved (yes/no)
SKIPPED_PREFIX = "SKIPPED: "        # SbxSkip(Doc, Text): selected by the user, or not as expected
FOCUS_PREFIX = "FOCUS: "            # SbxRestoreFocus
COLLAB_PREFIXES = (CHANGE_PREFIX, SAVED_PREFIX, SKIPPED_PREFIX, FOCUS_PREFIX)


def parse_log(steps: Iterable[str]) -> Tuple[dict, List[str]]:
    """({changes, saved, skipped, focus}, the other steps)
    from a sandbox step log. changes and skipped are [doc, text] pairs; saved
    is [path, user_unsaved 'yes'/'no']."""
    out = {"changes": [], "saved": [], "skipped": [], "focus": []}
    rest = []
    for s in steps:
        if s.startswith(CHANGE_PREFIX):
            out["changes"].append(_pair(s[len(CHANGE_PREFIX):]))
        elif s.startswith(SAVED_PREFIX):
            out["saved"].append(_pair(s[len(SAVED_PREFIX):]))
        elif s.startswith(SKIPPED_PREFIX):
            out["skipped"].append(_pair(s[len(SKIPPED_PREFIX):]))
        elif s.startswith(FOCUS_PREFIX):
            out["focus"].append(s[len(FOCUS_PREFIX):])
        else:
            rest.append(s)
    return out, rest


def _pair(text: str) -> List[str]:
    a, _, b = text.partition("|")
    return [a.strip(), b.strip()]


# --------------------------------------------------------------------------
# Change log

CHANGE_LOG = Path(r"C:\Users\Public\altium_mcp\changes.log")
CHANGE_LOG_MAX = 2_000_000   # bytes; the full log is then kept once as changes.log.1


def log_lines(tool: str, doc: str, changes: Iterable[str], when: Optional[datetime] = None) -> List[str]:
    """One line per change: 'YYYY-MM-DD HH:MM:SS | tool | document | change'."""
    stamp = (when or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    doc_name = os.path.basename(str(doc).replace("\\", "/")) if doc else "-"
    lines = []
    for c in changes:
        text = " ".join(str(c).split())
        if text:
            lines.append(f"{stamp} | {tool} | {doc_name} | {text[:500]}")
    return lines


def append_change_log(lines: List[str], path: Path = CHANGE_LOG, max_bytes: int = CHANGE_LOG_MAX) -> Optional[str]:
    """Append lines to the change log; None, or why it could not be written
    (never raises: a log that cannot be written must not fail an edit)."""
    if not lines:
        return None
    try:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > max_bytes:
            old = path.with_name(path.name + ".1")
            if old.exists():
                old.unlink()
            path.rename(old)
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        return None
    except OSError as e:
        return str(e)


_COUNT_KEYS = ("placed_count", "moved_count", "deleted", "changed", "applied", "created", "added",
               "count", "tracks", "vias", "placed", "removed", "repoured")


def _inner(result):
    """A command's result, unwrapped from {"success": .., "result": {..}}."""
    if isinstance(result, dict) and isinstance(result.get("result"), dict):
        return result["result"]
    return result


def result_changes(command: str, result) -> List[str]:
    """What a mutating bridge command changed, for the change log: its own
    "changes" list when it gives one, the objects a delete or modify matched,
    else a line with its counts. Nothing for a dry run."""
    result = _inner(result)
    if isinstance(result, dict):
        if result.get("dry_run") is True:
            return []
        listed = result.get("changes")
        if isinstance(listed, list) and listed:
            out = [str(c) for c in listed]
        elif result.get("action") in ("delete", "modify") and isinstance(result.get("objects"), list):
            done = result.get("deleted", result.get("changed", 0))
            out = [f"{result['action']}: {done} of {result.get('matched', 0)} matched objects"]
            # the objects as they were before: for a modify, what was changed
            # from (the new values are in the call, not in the result)
            head = "delete" if result["action"] == "delete" else "modify, was:"
            out += [f"{head} " + " ".join(f"{k}={v}" for k, v in o.items())
                    for o in result["objects"] if isinstance(o, dict)]
        else:
            counts = [f"{k}={result[k]}" for k in _COUNT_KEYS
                      if isinstance(result.get(k), (int, float)) and not isinstance(result.get(k), bool)]
            out = [f"{command}: " + (", ".join(counts) if counts else "ran (no itemised list)")]
        if result.get("saved") is True:
            doc = result_doc(result)
            out.append(f"saved {os.path.basename(doc.replace(chr(92), '/')) or 'the document'}" +
                       (" (with the user's unsaved edits in it)" if result.get("user_unsaved_saved") else ""))
        return out
    return [f"{command}: ran (no itemised list)"]


def result_doc(result, params: Optional[dict] = None) -> str:
    """The document a command worked on, as its result or request names it."""
    result = _inner(result)
    for src in (result if isinstance(result, dict) else {}, params or {}):
        for k in ("board", "board_path", "sheet", "sheet_path", "path", "library_path"):
            v = src.get(k)
            if isinstance(v, str) and v:
                return v
    return ""


# --------------------------------------------------------------------------
# Backups before a batch of changes

PROJECT_EXTS = (".prjpcb", ".prjpcbstructure", ".libpkg", ".prjmbd")
BACKUP_INTERVAL = 600        # seconds; at most one backup per project in that time
SNAPSHOT_ENV = "ALTIUM_MCP_SNAPSHOT_PS1"
BACKUP_KEEP = 30             # newest backups kept
BACKUP_KEEP_DAYS = 14        # and the first backup of each of the last days

_MUTATING_SCRIPT_RE = re.compile(
    r"\b(PreProcess|SaveDoc|DoFileSave|AddPCBObject|RemovePCBObject|AddSchObject|RemoveSchObject|"
    r"RegisterSchObjectInContainer|MoveToXY|MoveByXY|BeginModify|SetState_\w+|RotateAroundXY|"
    r"Mirror|DeleteSchObject|RemoveComponent|CreatePCBLibComp|DM_AddSourceDocument)\b", re.IGNORECASE)


def script_mutates(code_without_strings: str) -> bool:
    """Whether a sandbox script (strings and comments already blanked) looks
    like it changes a design. A guess on the calls it makes: enough to decide
    on a backup and a change-log line, not a guarantee."""
    return bool(_MUTATING_SCRIPT_RE.search(code_without_strings))


def project_folder(doc_path: str, exists=os.path.isdir, listdir=os.listdir, depth: int = 3) -> Optional[str]:
    """The folder of the Altium project a document belongs to: the nearest
    folder, from the document's own up to depth levels above, that holds a
    project file (.PrjPcb ...). None when there is none: a random folder is
    not copied, it could be the whole Documents folder."""
    if not doc_path:
        return None
    p = str(doc_path).replace("/", "\\")
    if p.lower().endswith(PROJECT_EXTS):
        return p.rsplit("\\", 1)[0] if "\\" in p else None
    folder = p.rsplit("\\", 1)[0] if "\\" in p else ""
    for _ in range(depth + 1):
        if not folder or not exists(folder):
            return None
        try:
            names = listdir(folder)
        except OSError:
            return None
        if any(n.lower().endswith(PROJECT_EXTS) for n in names):
            return folder
        if "\\" not in folder.rstrip("\\") or folder.rstrip("\\").endswith(":"):
            return None
        folder = folder.rstrip("\\").rsplit("\\", 1)[0]
    return None


class BackupThrottle:
    """At most one backup per project folder per interval, in this server.
    snapshot.ps1 also refuses a second copy within -MinMinutes, which covers
    several servers (Claude sessions) sharing the one Altium."""

    def __init__(self, interval: float = BACKUP_INTERVAL, clock: Callable[[], float] = time.monotonic):
        self.interval = interval
        self.clock = clock
        self._last: Dict[str, float] = {}
        self._wall: Dict[str, float] = {}

    def due(self, folder: str, newest_file: float = 0.0) -> bool:
        """Due after the interval, or at once when a file in the folder was
        saved after the last backup (newest_file: its time.time())."""
        t = self._last.get(folder.lower())
        if t is None or self.clock() - t >= self.interval:
            return True
        return newest_file > self._wall.get(folder.lower(), 0.0)

    def mark(self, folder: str) -> None:
        self._last[folder.lower()] = self.clock()
        self._wall[folder.lower()] = time.time()


def default_snapshot_script(env=None) -> Path:
    env = os.environ if env is None else env
    if env.get(SNAPSHOT_ENV):
        return Path(env[SNAPSHOT_ENV])
    return Path.home() / "vm-bridge" / "snapshot.ps1"


def snapshot_command(script: Path, folder: str, min_minutes: int = BACKUP_INTERVAL // 60,
                     keep: int = BACKUP_KEEP, keep_days: int = BACKUP_KEEP_DAYS) -> List[str]:
    return ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
            "-Project", folder, "-MinMinutes", str(int(min_minutes)), "-Keep", str(int(keep)),
            "-KeepDays", str(int(keep_days))]


def parse_snapshot_output(text: str, returncode: int = 0) -> dict:
    """snapshot.ps1 prints 'saved: <folder>' or 'skipped: <folder of the
    recent backup>'; anything else is a failure."""
    for line in (text or "").splitlines():
        line = line.strip()
        if line.startswith("saved: "):
            return {"backup": "saved", "path": line[len("saved: "):]}
        if line.startswith("skipped: "):
            return {"backup": "recent", "path": line[len("skipped: "):]}
    tail = " ".join((text or "").split())[-300:]
    return {"backup": "failed", "error": tail or f"snapshot.ps1 exited with {returncode}"}


def run_snapshot(folder: str, script: Optional[Path] = None, timeout: float = 180) -> dict:
    """Copy the project folder aside with snapshot.ps1 (Windows only). Never
    raises: a failed backup is reported, the edit is not stopped by it."""
    script = script or default_snapshot_script()
    if not Path(script).exists():
        return {"backup": "failed", "error": f"snapshot script not found: {script} (set {SNAPSHOT_ENV})"}
    try:
        p = subprocess.run(snapshot_command(Path(script), folder), capture_output=True, text=True,
                           timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as e:
        return {"backup": "failed", "error": str(e)}
    return parse_snapshot_output((p.stdout or "") + "\n" + (p.stderr or ""), p.returncode)


# --------------------------------------------------------------------------
# Selection: reported, not obeyed, unless asked for

RESPECT_ENV = "ALTIUM_MCP_RESPECT_SELECTION"
RESPECT_FLAG = Path(r"C:\Users\Public\altium_mcp\respect_selection.flag")


def respect_selection(env=None) -> bool:
    env = os.environ if env is None else env
    return str(env.get(RESPECT_ENV, "")).strip().lower() in ("1", "true", "yes", "on")


def sync_respect_flag(flag: Path = RESPECT_FLAG, env=None) -> None:
    """The DelphiScript reads the flag file (it cannot see the environment)."""
    try:
        if respect_selection(env):
            if not flag.exists():
                flag.write_text("1", encoding="utf-8")
        elif flag.exists():
            flag.unlink()
    except OSError:
        pass


# --------------------------------------------------------------------------
# The user in a command

USER_CMD_PREFIX = "USER_IN_COMMAND: "


def user_command_of(error: Optional[str]) -> Optional[str]:
    """The command named by a bridge refusal 'USER_IN_COMMAND: <name>'."""
    if isinstance(error, str) and error.startswith(USER_CMD_PREFIX):
        return error[len(USER_CMD_PREFIX):].strip() or "a command"
    return None


def user_command_message(name: str, waited: float) -> str:
    return (f"Not run: the user is in a command in Altium ('{name}'), waited {waited:.0f} s for him to "
            f"finish. Nothing was changed. Retry later, or ask him to finish it (Esc).")


# --------------------------------------------------------------------------
# Seeing the user's work: object lists and their difference

def parse_snapshot(text: str) -> Tuple[str, List[str], List[str]]:
    """(document, object lines without the selection mark, selected lines)
    from a snapshot written by WriteDocSnapshot."""
    doc, objs, sel = "", [], []
    for line in (text or "").splitlines():
        line = line.rstrip("\r")
        if not line:
            continue
        if line.startswith("DOC|"):
            doc = line[4:]
            continue
        if line.endswith("|S"):
            line = line[:-2]
            sel.append(line)
        objs.append(line)
    return doc, objs, sel


def _mil(v: str) -> str:
    try:
        n = int(v) / 10
    except ValueError:
        return v
    return str(int(n)) if n == int(n) else f"{n:.1f}"


def _deg(v: str) -> str:
    return _mil(v)


_COORD_FIELDS = {  # kind -> indexes (after the kind) of fields in tenths of a mil
    "TRACK": {2, 3, 4, 5, 6}, "ARC": {2, 3, 4, 7}, "VIA": {1, 2, 3, 4}, "FILL": {2, 3, 4, 5},
    "POUR": {2, 3, 4, 5}, "REGION": {2, 3, 4, 5}, "LABEL": {1, 2}, "POWER": {1, 2}, "PORT": {1, 2},
    "JUNCTION": {0, 1}, "NOERC": {0, 1},
}


def describe(line: str) -> str:
    """An object line in mils, for people: 'TRACK GND Top Layer (200, 734)-(430, 734) w10'."""
    kind, *f = line.split("|")
    if kind == "COMP":
        return f"part {f[0] if f else ''} at {_comp_state(line)}"
    if kind in ("WIRE", "BUS"):
        pts = [p.split(",") for p in (f[0] if f else "").split(";") if "," in p]
        return kind.lower() + " " + "-".join(f"({_mil(a)}, {_mil(b)})" for a, b in pts)
    if kind == "TRACK" and len(f) >= 7:
        return f"track {f[0] or 'no net'} {f[1]} ({_mil(f[2])}, {_mil(f[3])})-({_mil(f[4])}, {_mil(f[5])}) w{_mil(f[6])}"
    idx = _COORD_FIELDS.get(kind, set())
    return kind.lower() + " " + " ".join(_mil(v) if i in idx else v for i, v in enumerate(f) if v != "")


def _is_pcb_comp(f: List[str]) -> bool:
    return len(f) > 5 and "layer" in f[5].lower()


def _comp_state(line: str) -> str:
    f = line.split("|") + ["", "", "", "", "", ""]
    if _is_pcb_comp(f):   # COMP|des|x|y|rotation (tenths of a degree)|layer|footprint|comment
        return f"({_mil(f[2])}, {_mil(f[3])}, {_deg(f[4])} deg, {f[5]})"
    return f"({_mil(f[2])}, {_mil(f[3])}, orientation {f[4]})"   # COMP|des|x|y|orientation|libref|comment


def diff_snapshots(base: List[str], now: List[str], limit: int = 40) -> List[str]:
    """What changed from base to now, for people: parts by designator
    (moved, changed, added, removed), other objects added or removed.
    Lines are compared whole, so a moved wire is one removed and one added."""
    from collections import Counter
    b, n = Counter(base), Counter(now)
    gone = list((b - n).elements())
    new = list((n - b).elements())
    out = []
    comps_b = {l.split("|")[1]: l for l in gone if l.startswith("COMP|")}
    comps_n = {l.split("|")[1]: l for l in new if l.startswith("COMP|")}
    for des in sorted(set(comps_b) | set(comps_n)):
        old, cur = comps_b.get(des), comps_n.get(des)
        if old and cur:
            fo, fn = old.split("|"), cur.split("|")
            cut = 6 if _is_pcb_comp(fo) else 5
            if fo[2:cut] != fn[2:cut]:
                out.append(f"moved {des}: {_comp_state(old)} -> {_comp_state(cur)}")
            rest = [f"{a!r} -> {c!r}" for a, c in zip(fo[cut:], fn[cut:]) if a != c]
            if rest:
                out.append(f"changed {des}: " + ", ".join(rest))
        elif cur:
            out.append("added " + describe(cur))
        else:
            out.append("removed " + describe(old))
    # A label, port, power port or text of one name gone in one place and
    # come in another, once each: it was moved
    named = ("LABEL|", "POWER|", "PORT|", "TEXT|")
    key = lambda l: "|".join(l.split("|")[:2])
    rest_gone = [l for l in gone if not l.startswith("COMP|")]
    rest_new = [l for l in new if not l.startswith("COMP|")]
    for k in sorted({key(l) for l in rest_gone if l.startswith(named)}):
        g = [l for l in rest_gone if key(l) == k]
        c = [l for l in rest_new if key(l) == k]
        if len(g) == 1 and len(c) == 1:
            out.append(f"moved {describe(g[0])} -> ({_mil(c[0].split('|')[2])}, {_mil(c[0].split('|')[3])})")
            rest_gone.remove(g[0])
            rest_new.remove(c[0])
    out += ["removed " + describe(l) for l in rest_gone]
    out += ["added " + describe(l) for l in rest_new]
    if len(out) > limit:
        out = out[:limit] + [f"... and {len(out) - limit} more"]
    return out


def baseline_name(doc: str) -> str:
    import hashlib
    return hashlib.sha1(doc.lower().replace("/", "\\").encode("utf-8")).hexdigest()[:16] + ".txt"


# --------------------------------------------------------------------------
# Backups: the user's version, and a cap on the whole folder

BACKUP_ROOT = Path.home() / "altium-backups"
MAX_BACKUP_MB_ENV = "ALTIUM_MCP_BACKUP_MAX_MB"
USER_KEEP_ENV = "ALTIUM_MCP_USER_KEEP"
USER_DAYS_ENV = "ALTIUM_MCP_USER_DAYS"
DEFAULT_MAX_BACKUP_MB = 500
DEFAULT_USER_KEEP = 10
DEFAULT_USER_DAYS = 7
USER_DIR = "user"
USER_SUFFIX = "user"
# Folders and suffixes of the user's versions
_USER_VERSION_DIRS = ((USER_DIR, USER_SUFFIX),)
_STAMP_RE = re.compile(r"^\d{8}-\d{6}$")
_USER_RES = {suffix: re.compile(r"^(?P<doc>.+)-(?P<stamp>\d{8}-\d{6})-" + suffix + r"\.txt$")
             for _, suffix in _USER_VERSION_DIRS}


def _env_num(env, key: str, default: float) -> float:
    try:
        v = float(env.get(key, default))
        return v if v >= 0 else default
    except (TypeError, ValueError):
        return default


def newest_mtime(folder: str) -> float:
    """Newest modification time of the files in a project folder (Altium's
    own History and preview folders left out); 0 when unreadable."""
    newest = 0.0
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in ("History", "__Previews") and not d.startswith("Project Logs for")]
        for f in files:
            try:
                newest = max(newest, os.path.getmtime(os.path.join(root, f)))
            except OSError:
                pass
    return newest


def save_user_version(snapshot_text: str, doc: str, project: str, root: Path = BACKUP_ROOT,
                      when: Optional[datetime] = None) -> Optional[Path]:
    """Keep the user's version of a document (its object list) before the AI
    edits over it: <root>/<project>/user/<doc>-<time>-user.txt."""
    when = when or datetime.now()
    name = os.path.basename(doc.replace("\\", "/"))
    folder = root / project / USER_DIR
    try:
        folder.mkdir(parents=True, exist_ok=True)
        p = folder / f"{name}-{when.strftime('%Y%m%d-%H%M%S')}-{USER_SUFFIX}.txt"
        p.write_text(snapshot_text, encoding="utf-8")
        return p
    except OSError:
        return None


def _size(p: Path) -> int:
    if p.is_file():
        return p.stat().st_size
    total = 0
    for r, _, files in os.walk(p):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(r, f))
            except OSError:
                pass
    return total


def prune_backups(root: Path = BACKUP_ROOT, protect: Iterable[Path] = (), env=None,
                  now: Optional[datetime] = None) -> List[str]:
    """Apply the limits to the backup folder; returns what was deleted.
    The user's versions (user/*-user.txt): at most USER_KEEP per document, none older than USER_DAYS days. Then, while the whole folder is over
    MAX_BACKUP_MB, the oldest backups go, project copies and user versions
    alike. Never deleted: the newest of each document or project, and the
    paths in protect (the backup just made)."""
    import shutil
    env = os.environ if env is None else env
    now = now or datetime.now()
    keep_n = int(_env_num(env, USER_KEEP_ENV, DEFAULT_USER_KEEP))
    days = _env_num(env, USER_DAYS_ENV, DEFAULT_USER_DAYS)
    max_bytes = _env_num(env, MAX_BACKUP_MB_ENV, DEFAULT_MAX_BACKUP_MB) * 1024 * 1024
    protected = {str(Path(p)).lower() for p in protect}
    deleted: List[str] = []
    if not root.is_dir():
        return deleted

    items = []   # (time, group, path)
    for proj in root.iterdir():
        if not proj.is_dir():
            continue
        for d in proj.iterdir():
            if d.is_dir() and _STAMP_RE.match(d.name):
                items.append((datetime.strptime(d.name, "%Y%m%d-%H%M%S"), "proj:" + proj.name.lower(), d))
        for sub, suffix in _USER_VERSION_DIRS:
            folder = proj / sub
            if not folder.is_dir():
                continue
            for f in folder.iterdir():
                m = _USER_RES[suffix].match(f.name)
                if m and f.is_file():
                    items.append((datetime.strptime(m["stamp"], "%Y%m%d-%H%M%S"),
                                  f"user:{proj.name.lower()}/{m['doc'].lower()}", f))
    newest = {}
    for t, g, p in items:
        if g not in newest or t > newest[g][0]:
            newest[g] = (t, p)
    sacred = protected | {str(p).lower() for _, p in newest.values()}

    def remove(p: Path):
        try:
            shutil.rmtree(p) if p.is_dir() else p.unlink()
            deleted.append(str(p))
            return True
        except OSError:
            return False

    by_group: Dict[str, list] = {}
    for t, g, p in items:
        by_group.setdefault(g, []).append((t, p))
    for g, lst in by_group.items():
        if not g.startswith("user:"):
            continue
        lst.sort(reverse=True)
        for i, (t, p) in enumerate(lst):
            if str(p).lower() in sacred:
                continue
            if i >= keep_n or (now - t).total_seconds() > days * 86400:
                remove(p)
    left = [(t, g, p) for t, g, p in items if str(p) not in deleted]
    total = sum(_size(p) for _, _, p in left)
    for t, g, p in sorted(left, key=lambda x: x[0]):
        if total <= max_bytes:
            break
        if str(p).lower() in sacred:
            continue
        size = _size(p)
        if remove(p):
            total -= size
    return deleted
