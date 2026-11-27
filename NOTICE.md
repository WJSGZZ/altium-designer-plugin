# Notice

## Altium MCP server

The MCP server in this package (`start_server.py`, `requirements.txt`, `server/`) is a modified copy of
[coffeenmusic/altium-mcp](https://github.com/coffeenmusic/altium-mcp) by Stephen Thompson
(coffeenmusic) and the contributors listed in that repository, released under the MIT License.
`LICENSE` is upstream's license file, unchanged (including the copyright line upstream ships), and it
applies to the server code.

Modifications by WJSGZZ, on top of upstream commit `e8dcd0e` (2026-11-14):

- fixes and additions to PCB tools found while using the server on Altium Designer 26
  (connectivity from copper geometry instead of the ratsnest, silkscreen placement that follows the
  board's silkscreen rules, `render_pcb` text and keep-out handling, script lint for calls that fail
  on AD26);
- working beside a user in the same Altium session (expected-state checks, user-change reports,
  change log, automatic project backups through `tools/snapshot.ps1`);
- automatic Altium restart when memory runs out, reopening projects as projects, and never saving
  protected libraries (`ALTIUM_MCP_PROTECTED_LIB_DIRS`);
- `find_library_parts` and other library and verification tools.

When the package was exported, a few comments, docstrings and one hint message that named the
author's own boards were reworded. Program logic was not changed. `RECEIPT.json` records the source
commit and the SHA-256 of every file.

## Backup script and bridge

`tools/snapshot.ps1`, `extras/vm-bridge/`, `README.md` and `README.zh-CN.md` were written for this
package by WJSGZZ and are distributed under the same MIT terms.

## Not included

The DelphiScript API reference
[coffeenmusic/altium-scripts-skill](https://github.com/coffeenmusic/altium-scripts-skill) declares no
license, so it is not redistributed here. The MCP tool `ensure_altium_script_skill` can install it on
request.

Altium and Altium Designer are trademarks of Altium Limited. This package is not affiliated with or
endorsed by Altium.
