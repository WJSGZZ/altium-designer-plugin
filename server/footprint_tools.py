"""Scripts and reports for the netlist and footprint-link tools.

Each tool runs ONE sandbox script that prints plain tab-separated lines,
and this module turns them into a short text report: the model reads a few
lines instead of a JSON dump, and Altium's script engine (which leaks memory
on every call) is called once per tool. Pad geometry is read from the saved
.PcbLib files by pcblib_pads, without Altium.

Pure Python: no Windows or Altium imports, so it is tested anywhere.
"""
import configparser
import os
import re
from typing import Dict, List, Optional, Tuple

import pcblib_pads

SEP = "\t"
# TLibIdentifierKind
KINDS = {0: "any", 1: "name", 2: "name", 3: "path", 4: "vault"}
SCOPE_KIND = {"any": 0, "name": 2, "path": 3}


def pas(s: str) -> str:
    """A Pascal string literal."""
    return "'" + s.replace("'", "''") + "'"


# Finds the project (open, or opened) and fills XkSheets with its schematic
# sheets and XkLibs with its PCB libraries, as full paths
_PROJECT = r"""
function XkProject(P : String) : IDispatch;
var
    I : Integer;
begin
    Result := nil;
    if P = '' then
    begin
        Result := GetWorkspace.DM_FocusedProject;
        Exit;
    end;
    for I := 0 to GetWorkspace.DM_ProjectCount - 1 do
        if SameText(GetWorkspace.DM_Projects(I).DM_ProjectFullPath, P) then
            Result := GetWorkspace.DM_Projects(I);
    if Result = nil then
    begin
        ResetParameters;
        AddStringParameter('ObjectKind', 'Project');
        AddStringParameter('FileName', P);
        RunProcess('WorkspaceManager:OpenObject');
        for I := 0 to GetWorkspace.DM_ProjectCount - 1 do
            if SameText(GetWorkspace.DM_Projects(I).DM_ProjectFullPath, P) then
                Result := GetWorkspace.DM_Projects(I);
    end;
end;

procedure XkDocs(Prj : IDispatch);
var
    I : Integer;
    D : IDispatch;
begin
    for I := 0 to Prj.DM_LogicalDocumentCount - 1 do
    begin
        D := Prj.DM_LogicalDocuments(I);
        if SameText(D.DM_DocumentKind, 'SCH') then XkSheets.Add(D.DM_FullPath);
        if SameText(D.DM_DocumentKind, 'PCBLIB') then XkLibs.Add(D.DM_FullPath);
    end;
end;
"""

_VARS = """var
    XkPrj, XkDoc : IDispatch;
    XkSheets, XkLibs, XkOut : TStringList;
    XkComp : ISch_Component;
    XkImpl : ISch_Implementation;
    XkPin : ISch_Pin;
    XkIt, XkIt2 : ISch_Iterator;
    XkI, XkJ, XkK, XkKind : Integer;
    XkLine, XkLoc, XkPins, XkFound : String;
"""

_OPEN = """XkSheets := TStringList.Create;
XkLibs := TStringList.Create;
XkOut := TStringList.Create;
XkPrj := XkProject({project});
if XkPrj = nil then
begin
    ResultText := 'ERROR' + #9 + 'project not open: {project_text}';
    Exit;
end;
XkDocs(XkPrj);
XkOut.Add('PROJECT' + #9 + XkPrj.DM_ProjectFullPath);
for XkI := 0 to XkLibs.Count - 1 do XkOut.Add('LIB' + #9 + XkLibs[XkI]);
"""

# One LINK line per PCB model of every component:
# LINK des libref sheet model current kind location usecomplib resolved map pins
_LINKS_LOOP = """for XkI := 0 to XkSheets.Count - 1 do
begin
    XkDoc := OpenSchDoc(XkSheets[XkI]);
    if XkDoc = nil then
    begin
        XkOut.Add('NOSHEET' + #9 + XkSheets[XkI]);
        Continue;
    end;
    XkIt := XkDoc.SchIterator_Create;
    XkIt.AddFilter_ObjectSet(MkSet(eSchComponent));
    XkComp := XkIt.FirstSchObject;
    while XkComp <> nil do
    begin
        XkPins := '';
        XkIt2 := XkComp.SchIterator_Create;
        XkIt2.AddFilter_ObjectSet(MkSet(ePin));
        XkPin := XkIt2.FirstSchObject;
        while XkPin <> nil do
        begin
            XkPins := XkPins + XkPin.Designator + ' ';
            XkPin := XkIt2.NextSchObject;
        end;
        XkComp.SchIterator_Destroy(XkIt2);
        XkK := 0;
        XkIt2 := XkComp.SchIterator_Create;
        XkIt2.AddFilter_ObjectSet(MkSet(eImplementation));
        XkImpl := XkIt2.FirstSchObject;
        while XkImpl <> nil do
        begin
            if SameText(XkImpl.ModelType, 'PCBLIB') then
            begin
{per_model}
                XkKind := 0;
                XkLoc := '';
                if XkImpl.DatafileLinkCount > 0 then
                begin
                    XkKind := XkImpl.DatafileLink[0].LibIdentifierKind;
                    XkLoc := XkImpl.DatafileLink[0].Location;
                end;
                XkFound := IntegratedLibraryManager.FindDatafileEntityDatafilePath(XkKind, XkLoc,
                    XkImpl.ModelName, 'PCBLIB', True);
                XkLine := 'LINK' + #9 + XkComp.Designator.Text + #9 + XkComp.LibReference + #9 +
                    ExtractFileName(XkSheets[XkI]) + #9 + XkImpl.ModelName + #9;
                if XkImpl.IsCurrent then XkLine := XkLine + '1' else XkLine := XkLine + '0';
                XkLine := XkLine + #9 + IntToStr(XkKind) + #9 + XkLoc + #9;
                if XkImpl.UseComponentLibrary then XkLine := XkLine + '1' else XkLine := XkLine + '0';
                XkLine := XkLine + #9 + XkFound + #9 + XkImpl.MapAsString + #9 + Trim(XkPins);
                XkOut.Add(XkLine);
                XkK := XkK + 1;
            end;
            XkImpl := XkIt2.NextSchObject;
        end;
        XkComp.SchIterator_Destroy(XkIt2);
        if XkK = 0 then
            XkOut.Add('NOMODEL' + #9 + XkComp.Designator.Text + #9 + XkComp.LibReference + #9 +
                ExtractFileName(XkSheets[XkI]) + #9 + Trim(XkPins));
        XkComp := XkIt.NextSchObject;
    end;
    XkDoc.SchIterator_Destroy(XkIt);
{after_sheet}
end;
ResultText := XkOut.Text;
"""


def links_script(project_path: str) -> str:
    """Script listing every component's PCB models and their resolution."""
    return (_VARS + _PROJECT + _OPEN.format(project=pas(project_path), project_text=project_path.replace("'", ""))
            + _LINKS_LOOP.format(per_model="", after_sheet=""))


def scope_script(project_path: str, scope: str, location: str, designators: List[str],
                 save: bool) -> str:
    """Script that sets the library lookup of the current PCB model of the
    given components (all when empty), then lists the links as links_script
    does. The edit of each sheet is one undo step."""
    kind = SCOPE_KIND[scope]
    des = ",".join(designators)
    per_model = f"""                if XkImpl.IsCurrent and ((XkSel = '') or (Pos(',' + UpperCase(XkComp.Designator.Text) + ',', XkSel) > 0)) then
                begin
                    if not XkEditing then
                    begin
                        SchServer.ProcessControl.PreProcess(XkDoc, '');
                        XkEditing := True;
                    end;
                    SchServer.RobotManager.SendMessage(XkImpl.I_ObjectAddress, c_BroadCast, SCHM_BeginModify, c_NoEventData);
                    XkImpl.ClearAllDatafileLinks;
                    XkImpl.AddDataFileLink(XkImpl.ModelName, XkNewLoc, 'PCBLib');
                    if XkImpl.DatafileLinkCount > 0 then
                        if XkImpl.DatafileLink[0].LibIdentifierKind <> {kind} then
                            XkImpl.DatafileLink[0].LibIdentifierKind := {kind};
                    SchServer.RobotManager.SendMessage(XkImpl.I_ObjectAddress, c_BroadCast, SCHM_EndModify, c_NoEventData);
                    XkChanged := XkChanged + 1;
                end;"""
    after_sheet = """    if XkEditing then
    begin
        SchServer.ProcessControl.PostProcess(XkDoc, '');
        XkEditing := False;
""" + ("        SaveDoc(XkSheets[XkI]);\n" if save else "") + """    end;"""
    head = _VARS + """    XkSel, XkNewLoc : String;
    XkEditing : Boolean;
    XkChanged : Integer;
""" + _PROJECT
    body = (_OPEN.format(project=pas(project_path), project_text=project_path.replace("'", ""))
            + f"XkSel := {pas(',' + des.upper() + ',' if des else '')};\n"
            + f"XkNewLoc := {pas(location)};\n"
            + "XkEditing := False;\nXkChanged := 0;\n"
            + _LINKS_LOOP.format(per_model=per_model, after_sheet=after_sheet)
            + "ResultText := 'CHANGED' + #9 + IntToStr(XkChanged) + #13#10 + XkOut.Text;\n")
    return head + body


def netlist_script(project_path: str, reopen: bool) -> str:
    reopen_code = """for XkI := 0 to XkSheets.Count - 1 do
begin
    XkDoc := OpenSchDoc(XkSheets[XkI]);
    SaveDoc(XkSheets[XkI]);
    Client.CloseDocument(Client.GetDocumentByPath(XkSheets[XkI]));
    XkDoc := OpenSchDoc(XkSheets[XkI]);
end;
""" if reopen else ""
    return (_VARS + """    XkFlat, XkNet : IDispatch;
""" + _PROJECT + _OPEN.format(project=pas(project_path), project_text=project_path.replace("'", ""))
            + reopen_code + """XkPrj.DM_Compile;
XkFlat := XkPrj.DM_DocumentFlattened;
if XkFlat = nil then
begin
    ResultText := 'ERROR' + #9 + 'the project did not compile';
    Exit;
end;
for XkI := 0 to XkFlat.DM_NetCount - 1 do
begin
    XkNet := XkFlat.DM_Nets(XkI);
    XkLine := 'NET' + #9 + XkNet.DM_CalculatedNetName + #9;
    for XkJ := 0 to XkNet.DM_PinCount - 1 do
        XkLine := XkLine + XkNet.DM_Pins(XkJ).DM_LogicalPartDesignator + '-' + XkNet.DM_Pins(XkJ).DM_PinNumber + ' ';
    XkOut.Add(XkLine);
end;
ResultText := XkOut.Text;
""")


# --------------------------------------------------------------------------- parsing

def parse(text: str) -> Tuple[dict, List[str]]:
    """Script output -> ({"project", "libs", "changed", "links", "nomodel",
    "nosheet", "nets"}, errors)."""
    out = {"project": "", "libs": [], "changed": None, "links": [], "nomodel": [], "nosheet": [],
           "nets": []}
    errors = []
    for line in text.splitlines():
        f = line.split(SEP)
        tag = f[0]
        if tag == "ERROR":
            errors.append(SEP.join(f[1:]))
        elif tag == "PROJECT":
            out["project"] = f[1]
        elif tag == "LIB":
            out["libs"].append(f[1])
        elif tag == "CHANGED":
            out["changed"] = int(f[1])
        elif tag == "NOSHEET":
            out["nosheet"].append(f[1])
        elif tag == "NOMODEL" and len(f) >= 4:
            out["nomodel"].append({"des": f[1], "libref": f[2], "sheet": f[3],
                                   "pins": f[4].split() if len(f) > 4 else []})
        elif tag == "LINK" and len(f) >= 12:
            out["links"].append({"des": f[1], "libref": f[2], "sheet": f[3], "model": f[4],
                                 "current": f[5] == "1", "kind": int(f[6] or 0), "location": f[7],
                                 "complib": f[8] == "1", "resolved": f[9], "map": f[10],
                                 "pins": f[11].split()})
        elif tag == "NET" and len(f) >= 3:
            out["nets"].append((f[1], f[2].split()))
    return out, errors


def current_links(links: List[dict]) -> List[dict]:
    """One link per designator: its current PCB model (a component placed
    as several parts is listed once, with the pins of all its parts)."""
    by_des: Dict[str, dict] = {}
    for l in links:
        if not l["current"]:
            continue
        if l["des"] in by_des:
            seen = by_des[l["des"]]
            seen["pins"] = sorted(set(seen["pins"]) | set(l["pins"]), key=pcblib_pads._natural)
        else:
            by_des[l["des"]] = dict(l)
    return [by_des[d] for d in sorted(by_des, key=pcblib_pads._natural)]


def scope_text(link: dict) -> str:
    if link["complib"]:
        return "component-lib"
    kind = KINDS.get(link["kind"], str(link["kind"]))
    return kind if kind == "any" or not link["location"] else f"{kind}:{link['location']}"


def links_report(data: dict, designators: Optional[List[str]] = None, only_problems: bool = False) -> str:
    links = current_links(data["links"])
    if designators:
        want = {d.upper() for d in designators}
        links = [l for l in links if l["des"].upper() in want]
    unresolved = [l for l in links if not l["resolved"]]
    scopes: Dict[str, int] = {}
    for l in links:
        scopes[scope_text(l)] = scopes.get(scope_text(l), 0) + 1
    head = [f"project: {data['project']}",
            f"components: {len(links)} with a footprint, {len(data['nomodel'])} without; "
            f"unresolved: {len(unresolved)}",
            "lookup: " + ", ".join(f"{k} x{v}" for k, v in sorted(scopes.items(), key=lambda kv: -kv[1])),
            "resolved from: " + ", ".join(sorted({os.path.basename(l['resolved']) for l in links if l['resolved']}))]
    if data["nosheet"]:
        head.append("sheets not opened: " + ", ".join(data["nosheet"]))
    rows = []
    for l in links:
        if only_problems and l["resolved"]:
            continue
        where = os.path.basename(l["resolved"]) if l["resolved"] else "NOT FOUND"
        rows.append(f"{l['des']}\t{l['model']}\t{scope_text(l)}\t{where}")
    for n in data["nomodel"]:
        rows.append(f"{n['des']}\t(no footprint)\t-\t-")
    if rows:
        head.append("designator\tfootprint\tlookup\tresolved")
    return "\n".join(head + rows)


def netlist_report(data: dict) -> str:
    pins = sum(len(p) for _, p in data["nets"])
    lines = [f"project: {data['project']}", f"nets={len(data['nets'])} pins={pins}"]
    lines += [f"{name}|{' '.join(p)}" for name, p in data["nets"]]
    return "\n".join(lines)


def parse_map(text: str) -> Dict[str, str]:
    """Pin -> pad from ISch_Implementation.MapAsString. Altium writes pairs
    like '(1:2) (2:1)'; any 'a:b' pair is taken."""
    return {a: b for a, b in re.findall(r"([^\s:(),;]+)\s*:\s*([^\s:(),;]+)", text or "")}


def pin_pad_report(data: dict, read_library=pcblib_pads.read_library,
                   designators: Optional[List[str]] = None) -> str:
    """Per component, the pins that have no pad and the pads that have no pin."""
    links = current_links(data["links"])
    if designators:
        want = {d.upper() for d in designators}
        links = [l for l in links if l["des"].upper() in want]
    cache: Dict[str, object] = {}
    problems, notes, ok = [], [], 0
    for l in links:
        if not l["resolved"]:
            problems.append(f"{l['des']}\t{l['model']}: footprint NOT FOUND ({scope_text(l)})")
            continue
        path = l["resolved"]
        if path not in cache:
            try:
                cache[path] = read_library(path)
            except Exception as e:      # not a binary PcbLib, unreadable, ...
                cache[path] = e
        lib = cache[path]
        if isinstance(lib, Exception):
            problems.append(f"{l['des']}\t{l['model']}: cannot read {os.path.basename(path)} ({lib})")
            continue
        fp = lib.get(l["model"]) or next((v for k, v in lib.items() if k.lower() == l["model"].lower()), None)
        if fp is None:
            problems.append(f"{l['des']}\t{l['model']}: not in the saved {os.path.basename(path)}")
            continue
        mapping = parse_map(l["map"])
        pins = {mapping.get(p, p) for p in l["pins"]}
        pads = set(pcblib_pads.pad_names(fp))
        no_pad = sorted(pins - pads, key=pcblib_pads._natural)
        no_pin = sorted(pads - pins, key=pcblib_pads._natural)
        mapped = f" (pin map {l['map'].strip()})" if mapping else ""
        if no_pad:
            problems.append(f"{l['des']}\t{l['model']}: pins without a pad: {' '.join(no_pad)}"
                            + (f"; pads without a pin: {' '.join(no_pin)}" if no_pin else "") + mapped)
        elif no_pin:
            notes.append(f"{l['des']}\t{l['model']}: pads without a pin: {' '.join(no_pin)}{mapped}")
        else:
            ok += 1
    out = [f"project: {data['project']}",
           f"checked {len(links)}: match {ok}, pins without pad {len(problems)}, only extra pads {len(notes)}"
           f" (pads read from the saved .PcbLib files)"]
    if problems:
        out += ["PROBLEMS (pins that would not connect):"] + problems
    if notes:
        out += ["NOTES (unconnected pads, e.g. mounting or thermal pads):"] + notes
    return "\n".join(out)


def compare_report(path_a: str, path_b: str, lib_a: dict, lib_b: dict, names: Optional[List[str]] = None,
                   tol: float = 0.01, max_lines: int = 200) -> str:
    keys_a = {k.lower(): k for k in lib_a}
    keys_b = {k.lower(): k for k in lib_b}
    common = sorted(set(keys_a) & set(keys_b))
    if names:
        want = {n.lower() for n in names}
        common = [k for k in common if k in want]
        missing = sorted(want - set(keys_a) - set(keys_b))
    else:
        missing = []
    same, differ = 0, []
    for k in common:
        d = pcblib_pads.compare_footprints(lib_a[keys_a[k]], lib_b[keys_b[k]], tol)
        if d:
            differ.append((keys_a[k], d))
        else:
            same += 1
    only_a = sorted(set(keys_a) - set(keys_b))
    only_b = sorted(set(keys_b) - set(keys_a))
    out = [f"A: {path_a} ({len(lib_a)} footprints)", f"B: {path_b} ({len(lib_b)} footprints)",
           f"same name: {len(common)}; pads identical: {same}; pads differ: {len(differ)}; "
           f"only in A: {len(only_a)}; only in B: {len(only_b)} (tolerance {tol:g} mil; pads only, "
           f"silkscreen not compared)"]
    if missing:
        out.append("asked for but in neither: " + ", ".join(missing))
    body = []
    for name, d in differ:
        body.append(f"{name}: " + "; ".join(d))
    if only_b and len(only_b) <= 50:
        body.append("only in B: " + ", ".join(keys_b[k] for k in only_b))
    if only_a and len(only_a) <= 50:
        body.append("only in A: " + ", ".join(keys_a[k] for k in only_a))
    if len(body) > max_lines:
        body = body[:max_lines] + [f"... {len(body) - max_lines} more lines"]
    return "\n".join(out + body)


def project_sheets(project_path: str) -> List[str]:
    """Full paths of the schematic sheets listed in a saved .PrjPcb."""
    return project_docs(project_path, ".schdoc")


def project_docs(project_path: str, ext: str) -> List[str]:
    """Full paths of the documents with this extension listed in a saved .PrjPcb."""
    if not project_path:
        return []
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        cp.read(project_path, encoding="utf-8-sig")
    except (configparser.Error, UnicodeDecodeError):
        try:
            cp.read(project_path, encoding="latin-1")
        except configparser.Error:
            return []
    base = os.path.dirname(project_path)
    out = []
    for sec in cp.sections():
        if sec.lower().startswith("document"):
            p = cp[sec].get("DocumentPath", "")
            full = os.path.normpath(os.path.join(base, p))
            if p.lower().endswith(ext) and full not in out:
                out.append(full)
    return out
