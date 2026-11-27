"""Closing Altium and starting it again, from the MCP server.

Altium's script engine keeps the memory of every script it runs (about 20 MB
a run), and only ending X2.EXE gives it back. The server runs in the user's
desktop session, so it can close Altium's main window and start X2.EXE again
there itself; nobody has to do it by hand.

Closing is the ordinary "close the window" (WM_CLOSE). If Altium answers with
a dialog instead of exiting (unsaved changes, a running command), the restart
stops and Altium stays open as it was. The one button ever pressed is Cancel
on the "Confirm Save Locally" prompt that this close raised: Cancel keeps
every document as it is and only stops the close.
"""
import ctypes
import os
import subprocess
import time
from ctypes import wintypes
from typing import Callable, Iterable, List, Optional, Tuple

import win_processes

WM_CLOSE, WM_GETTEXT, SMTO_ABORTIFHUNG = 0x0010, 0x000D, 0x0002
DETACHED_PROCESS, CREATE_NEW_PROCESS_GROUP = 0x00000008, 0x00000200

# Folders whose libraries the MCP never saves (given company or course
# libraries): a path with one of these as a folder name is protected.
# Semicolon-separated in ALTIUM_MCP_PROTECTED_LIB_DIRS.
PROTECTED_LIB_DIRS_ENV = "ALTIUM_MCP_PROTECTED_LIB_DIRS"
DEFAULT_PROTECTED_LIB_DIRS = "lib;shared_libs;teacher_libs"


def protected_lib_dirs(env=None) -> List[str]:
    """Folder names from ALTIUM_MCP_PROTECTED_LIB_DIRS (default
    DEFAULT_PROTECTED_LIB_DIRS), upper-cased, without slashes or blanks."""
    env = os.environ if env is None else env
    raw = env.get(PROTECTED_LIB_DIRS_ENV)
    if raw is None:
        raw = DEFAULT_PROTECTED_LIB_DIRS
    out = []
    for part in raw.split(";"):
        name = part.strip().strip("\\/").upper()
        if name and name not in out:
            out.append(name)
    return out


def _protected_lib_test(dirs: Iterable[str]) -> str:
    terms = ["(Pos('\\%s\\', U) > 0)" % d.replace("'", "''") for d in dirs]
    return " or ".join(terms) if terms else "False"


# Lists the open projects and saves every modified document in them; the
# result is one "file|<path>" line per file to open again, one
# "saved|<path>" line per document saved and one "skipped|<path>" line per
# unsaved protected library left alone
_SAVE_AND_LIST_TEMPLATE = r"""var
    WS, Prj, D, SD, SM : IDispatch;
    I, J : Integer;
    Path : String;
// Protected libraries are never written: in one of the protected folders
// (see protected_lib_dirs). Left unsaved, Altium asks on closing and the
// restart stops, so the user decides.
function IsProtectedLib(P : String) : Boolean;
var
  U : String;
begin
  U := UpperCase(P);
  Result := @PROTECTED_TEST@;
end;
WS := GetWorkspace;
for I := 0 to WS.DM_ProjectCount - 1 do begin
  Prj := WS.DM_Projects(I);
  if Pos('Free Documents', Prj.DM_ProjectFileName) = 0 then
    ResultText := ResultText + 'file|' + Prj.DM_ProjectFullPath + #13#10;
  for J := 0 to Prj.DM_LogicalDocumentCount - 1 do begin
    D := Prj.DM_LogicalDocuments(J);
    Path := D.DM_FullPath;
    SD := Client.GetDocumentByPath(Path);
    if SD <> nil then begin
      if SD.Modified and IsProtectedLib(Path) then
        ResultText := ResultText + 'skipped|' + Path + #13#10
      else if SD.Modified then begin
        SD.DoFileSave('');
        ResultText := ResultText + 'saved|' + Path + #13#10;
      end;
      ResultText := ResultText + 'file|' + Path + #13#10;
    end;
  end;
end;
// Documents outside the projects (a library opened on its own, a free
// document) are not in DM_LogicalDocuments; unsaved, they made Altium ask
// "Confirm Save Locally for (3) Modified Documents" on closing (11-18)
for I := 0 to 1 do begin
  try
    if I = 0 then SM := Client.ServerModuleByName('SCH');
    if I = 1 then SM := Client.ServerModuleByName('PCB');
    if SM <> nil then
      for J := 0 to SM.DocumentCount - 1 do begin
        SD := SM.Documents(J);
        Path := SD.FileName;
        if SD.Modified and IsProtectedLib(Path) then
          ResultText := ResultText + 'skipped|' + Path + #13#10 + 'file|' + Path + #13#10
        else if SD.Modified then begin
          SD.DoFileSave('');
          ResultText := ResultText + 'saved|' + Path + #13#10;
          ResultText := ResultText + 'file|' + Path + #13#10;
        end;
      end;
  except
  end;
end;
// What is still unsaved after saving: only a clean Altium may be ended by
// force when it does not close by itself
for I := 0 to 1 do begin
  try
    if I = 0 then SM := Client.ServerModuleByName('SCH');
    if I = 1 then SM := Client.ServerModuleByName('PCB');
    if SM <> nil then
      for J := 0 to SM.DocumentCount - 1 do begin
        SD := SM.Documents(J);
        if SD.Modified then
          ResultText := ResultText + 'dirty|' + SD.FileName + #13#10;
      end;
  except
    ResultText := ResultText + 'dirty|(could not check)' + #13#10;
  end;
end;"""


def save_and_list_script(env=None) -> str:
    """The save-and-list script with the protected folders of the
    environment (read at each restart, not at import)."""
    return _SAVE_AND_LIST_TEMPLATE.replace("@PROTECTED_TEST@",
                                           _protected_lib_test(protected_lib_dirs(env)))


# With the default protected folders
SAVE_AND_LIST_SCRIPT = save_and_list_script({})


def reopen_project_script(path: str) -> str:
    """Open a project as a project again and compile it. Passing the .PrjPcb
    on X2.EXE's command line brought back its documents but not the project,
    so footprints in a newly added library were not found (check_pin_pad_match,
    FindDatafileEntityDatafilePath) until it was opened with 'PCBPROJECT'
    (not 'PrjPcb') and compiled (AD26)."""
    p = path.replace("'", "''")
    return ("var\n    WS, D : IDispatch;\n    I : Integer;\n"
            f"D := Client.OpenDocument('PCBPROJECT', '{p}');\n"
            "WS := GetWorkspace;\n"
            "for I := 0 to WS.DM_ProjectCount - 1 do\n"
            f"  if UpperCase(WS.DM_Projects(I).DM_ProjectFullPath) = UpperCase('{p}') then begin\n"
            "    WS.DM_Projects(I).DM_Compile;\n"
            "    ResultText := 'compiled';\n"
            "  end;\n")


def parse_save_result(text: str) -> Tuple[List[str], List[str]]:
    """(files to open again, documents saved) from SAVE_AND_LIST_SCRIPT's result."""
    files, saved = [], []
    for line in (text or "").splitlines():
        kind, _, path = line.strip().partition("|")
        if not path:
            continue
        if kind == "file" and path not in files:
            files.append(path)
        elif kind == "saved":
            saved.append(path)
    return files, saved


def parse_dirty(text: str) -> List[str]:
    """Documents still unsaved after SAVE_AND_LIST_SCRIPT saved what it could."""
    out = []
    for line in (text or "").splitlines():
        kind, _, path = line.strip().partition("|")
        if kind == "dirty" and path and path not in out:
            out.append(path)
    return out


_DOC_KINDS = {".schdoc": "SCH", ".pcbdoc": "PCB", ".schlib": "SCHLIB", ".pcblib": "PCBLIB"}


def reopen_documents_script(paths: List[str]) -> str:
    """Open documents again after their projects are open, so they come back
    inside the project and not as free documents (reopen
    the .PrjPcb, never a PcbDoc on its own). Kinds other than these four
    are left closed; the project lists them."""
    lines = ["var\n    D : IDispatch;\n"]
    for path in paths:
        kind = next((k for e, k in _DOC_KINDS.items() if path.lower().endswith(e)), None)
        if kind is None:
            continue
        p = path.replace("'", "''")
        lines.append(f"D := Client.OpenDocument('{kind}', '{p}');\n"
                     f"if D <> nil then begin Client.ShowDocument(D); "
                     f"ResultText := ResultText + 'opened|{p}' + #13#10; end;\n")
    return "".join(lines)


def parse_skipped(text: str) -> List[str]:
    """Unsaved protected libraries the save-and-list script left alone."""
    out = []
    for line in (text or "").splitlines():
        kind, _, path = line.strip().partition("|")
        if kind == "skipped" and path and path not in out:
            out.append(path)
    return out


# "Confirm Save Locally for (3) Modified Documents": Altium closing with
# documents the save step did not reach
SAVE_PROMPT = "confirm save"


def dialog_advice(title: str) -> str:
    """What to do about the dialog Altium showed instead of closing."""
    if SAVE_PROMPT in (title or "").lower():
        return ("Altium still had unsaved documents the MCP could not save (it lists them). The close was "
                "cancelled, so nothing was lost and Altium is usable. Ask the user to save them (File > "
                "Save All, or Save in that dialog - never Don't Save), then call restart_altium again.")
    return "Answer or close the dialog in Altium, then call restart_altium again."


def _top_windows(pids: Iterable[int]) -> List[tuple]:
    """(hwnd, class, title, area) of the visible top-level windows of these processes."""
    pids, found = set(pids), []
    user32 = ctypes.windll.user32
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value in pids:
                cls = ctypes.create_unicode_buffer(256)
                user32.GetClassNameW(hwnd, cls, 256)
                buf = ctypes.create_unicode_buffer(512)
                user32.SendMessageTimeoutW(hwnd, WM_GETTEXT, 512, buf, SMTO_ABORTIFHUNG, 1000, None)
                r = wintypes.RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(r))
                found.append((hwnd, cls.value, buf.value, (r.right - r.left) * (r.bottom - r.top)))
        return True

    user32.EnumWindows(proto(cb), 0)
    return found


def _dialog_text(hwnd) -> str:
    texts = []
    user32 = ctypes.windll.user32
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(child, _):
        buf = ctypes.create_unicode_buffer(512)
        user32.SendMessageTimeoutW(child, WM_GETTEXT, 512, buf, SMTO_ABORTIFHUNG, 1000, None)
        if buf.value.strip():
            texts.append(buf.value.strip())
        return True

    user32.EnumChildWindows(hwnd, proto(cb), 0)
    return " / ".join(texts)[:400]


def _end_processes(pids: Iterable[int], timeout: float = 30) -> bool:
    """End these processes by force (taskkill /F); True once they are gone."""
    for pid in pids:
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
    deadline = time.time() + timeout
    while set(win_processes.pids_by_name("X2.EXE")) & set(pids):
        if time.time() > deadline:
            return False
        time.sleep(1)
    return True


def close_and_start(altium_exe: str, files: List[str], exit_timeout: float = 120,
                    cancel: Optional[Callable[[List[str]], dict]] = None,
                    clean: bool = False) -> dict:
    """Close Altium's main window, wait for X2.EXE to end, start it again with
    `files`. Blocking; run it in a thread. Returns {"restarted": bool, ...}.
    cancel(patterns) presses Cancel on a "Confirm Save" prompt that the close
    itself raised, so it does not hold Altium until someone answers it.
    clean: every document was saved and nothing is left unsaved. Then an
    Altium that does not exit within exit_timeout and shows no dialog is
    ended by force: at 2.6-2.9 GB it ignored the close four times running
    (2026-11-20), and with nothing unsaved ending it loses nothing.
    Altium is started with no files: the caller opens the projects as
    projects, then their documents (an X2.EXE command line brings a PcbDoc
    back as a free document)."""
    pids = set(win_processes.pids_by_name("X2.EXE"))
    killed = False
    if pids:
        main = [w for w in _top_windows(pids) if w[1] != "#32770"]
        if not main:
            return {"restarted": False, "error": "Altium has no main window to close"}
        hwnd = max(main, key=lambda w: w[3])[0]
        ctypes.windll.user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        deadline = time.time() + exit_timeout
        while set(win_processes.pids_by_name("X2.EXE")) & pids:
            if time.time() > deadline:
                if clean and not [w for w in _top_windows(pids) if w[1] == "#32770"]:
                    if _end_processes(pids):
                        killed = True
                        break
                return {"restarted": False, "error": f"Altium did not exit within {exit_timeout:.0f} s; "
                                                     "it is still open, nothing was lost"
                                                     + ("" if clean else " (it had unsaved documents, so "
                                                        "it was not ended by force)")}
            time.sleep(1)
            dialogs = [w for w in _top_windows(pids) if w[1] == "#32770"]
            if dialogs:
                time.sleep(3)           # a progress box closes by itself
                dialogs = [w for w in _top_windows(pids) if w[1] == "#32770"]
                if dialogs and set(win_processes.pids_by_name("X2.EXE")) & pids:
                    title = dialogs[0][2]
                    out = {"restarted": False,
                           "error": "Altium asked something instead of closing; Altium stays open",
                           "dialog": f"{title}: {_dialog_text(dialogs[0][0])}",
                           "advice": dialog_advice(title)}
                    if cancel is not None and SAVE_PROMPT in (title or "").lower():
                        out["cancelled"] = cancel([SAVE_PROMPT]).get("cancelled", [])
                    else:
                        out["error"] += "; nothing was pressed"
                    return out
        time.sleep(2)
    subprocess.Popen([altium_exe], creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
                     close_fds=True)
    out = {"restarted": True, "to_reopen": list(files)}
    if killed:
        out["ended_by_force"] = ("Altium did not close by itself within "
                                 f"{exit_timeout:.0f} s and showed no dialog; everything was saved, so it was ended")
    return out
