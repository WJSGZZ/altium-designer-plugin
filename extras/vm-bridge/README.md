# vm-bridge (optional)

Only needed when the agent runs on a different computer than Altium, for example the agent on a Mac
and Altium in a Windows virtual machine. If both are on the same Windows PC, ignore this folder.

中文说明在下半部分。

## Why a bridge

The server drives Altium through its scripting engine, which only works from the logged-in Windows
desktop session. A server started over SSH, as a Windows service, or through `prlctl exec` runs in
another session and cannot reach Altium. So the server must be started inside the desktop session,
and something has to carry MCP messages between it and the agent.

```
agent (MCP client) ⇄ mac_side.py ⇄ network :47920 ⇄ win_side.py ⇄ start_server.py ⇄ Altium
```

`win_side.py` runs in the Windows desktop session, starts the server, and connects out to
`mac_side.py`. `mac_side.py` is what the agent starts as its `altium` server. Both sides check a
shared token.

## Setup

1. **Token.** Generate one and give both sides the same value, either in the environment variable
   `VM_BRIDGE_TOKEN` or in a `token.txt` next to each script:

   ```sh
   python3 -c "import secrets; print(secrets.token_hex(16))"
   ```

2. **Windows side.** Copy the plugin folder to Windows (OpenSSH plus `scp` works well; Parallels
   shared folders can be blocked by isolation settings). Start the bridge in your desktop session:

   ```powershell
   python <plugin>\extras\vm-bridge\win_side.py <agent address> 47920 python <plugin>\start_server.py
   ```

   To have it start automatically, create a scheduled task that runs at logon, interactive only,
   with the full path to `pythonw.exe` (no console window). Its output goes to `server.log` next to
   `win_side.py`.

   Backups: set `ALTIUM_MCP_SNAPSHOT_PS1=<plugin>\tools\snapshot.ps1` in your Windows user
   environment, or copy `tools\snapshot.ps1` to `%USERPROFILE%\vm-bridge\snapshot.ps1`.

3. **Agent side.** Register the bridge as the `altium` server, and disable the plugin's own server
   on this computer if the plugin is installed here too (it would try to start Altium locally):

   ```sh
   claude mcp add altium -- python3 <path>/extras/vm-bridge/mac_side.py <listen address> 47920
   ```

   The listen address is the agent computer's address on the network the VM can reach, for example
   the host's IP on the VM's shared network. `mac_side.py` waits up to 30 seconds for `win_side.py`
   to connect.

## Pitfalls

- **Hangs after a reconnect**: restart the agent's MCP connection (in Claude Code, `/mcp`), which
  restarts `mac_side.py`; `win_side.py` reconnects by itself.
- **One session at a time**: only one agent session can use the bridge; a second one waits or fails.
- **Overhead**: about 15 ms per call, negligible next to the Altium script itself.
- **Starting from an SSH session**: programs started over SSH run in the background session and
  cannot reach Altium. Create the scheduled task with `schtasks /create ... /it` (interactive), use
  the full path to `pythonw.exe` (a bare name fails with 0x80070002), and note that `ssh` lands in
  `cmd` by default, where Chinese output may be garbled.
- **Windows on ARM**: install the x64 Python; one dependency has no ARM64 wheel.

---

# vm-bridge（可选）

只在 Agent 和 AD 不在同一台电脑上时用，比如 Agent 在 Mac 上、AD 在 Windows 虚拟机里。两者在同一台 Windows 电脑上就不用管这个文件夹。

## 为什么要桥

服务器靠 AD 的脚本引擎干活，而这个引擎只能从你登录后的 Windows 桌面会话里调用。通过 SSH、Windows 服务或 `prlctl exec` 启动的服务器跑在另一个会话里，够不着 AD。所以服务器必须在桌面会话里启动，再由桥把 MCP 消息在它和 Agent 之间来回传：

```
Agent（MCP 客户端）⇄ mac_side.py ⇄ 网络 :47920 ⇄ win_side.py ⇄ start_server.py ⇄ AD
```

`win_side.py` 在 Windows 桌面会话里运行，负责启动服务器，并主动连到 `mac_side.py`；`mac_side.py` 由 Agent 当作 `altium` 服务器启动。两边用同一个口令（token）核对身份。

## 配置

1. **口令**：生成一个，两边填同一个值，放在环境变量 `VM_BRIDGE_TOKEN` 里，或者放在各自脚本旁边的 `token.txt` 里：

   ```sh
   python3 -c "import secrets; print(secrets.token_hex(16))"
   ```

2. **Windows 这边**：把插件文件夹拷到 Windows（用 OpenSSH 加 `scp` 比较稳；Parallels 的共享文件夹可能被隔离设置挡住）。在桌面会话里启动桥：

   ```powershell
   python <插件目录>\extras\vm-bridge\win_side.py <Agent 所在电脑的地址> 47920 python <插件目录>\start_server.py
   ```

   想开机自动起来，就建一个“登录时运行、只在用户登录时运行”的计划任务，程序写 `pythonw.exe` 的完整路径（不弹黑窗）。输出写在 `win_side.py` 旁边的 `server.log`。

   备份：在 Windows 用户环境变量里设 `ALTIUM_MCP_SNAPSHOT_PS1=<插件目录>\tools\snapshot.ps1`，或者把 `tools\snapshot.ps1` 拷到 `%USERPROFILE%\vm-bridge\snapshot.ps1`。

3. **Agent 这边**：把桥登记成 `altium` 服务器。如果这台电脑上也装了插件，要停用插件自带的服务器（它会想在本机启动 AD）：

   ```sh
   claude mcp add altium -- python3 <路径>/extras/vm-bridge/mac_side.py <监听地址> 47920
   ```

   监听地址填 Agent 这台电脑在虚拟机能访问到的网络上的地址，比如宿主机在虚拟机共享网络里的 IP。`mac_side.py` 最多等 30 秒让 `win_side.py` 连上来。

## 常见的坑

- **重连后卡住**：重启 Agent 的 MCP 连接（Claude Code 里用 `/mcp`），这会重启 `mac_side.py`；`win_side.py` 会自己重连。
- **同时只能一个会话**：桥一次只服务一个 Agent 会话，第二个会等待或失败。
- **开销**：每次调用多约 15 毫秒，和 AD 脚本本身的耗时比可以忽略。
- **从 SSH 里启动**：SSH 里启动的程序在后台会话，够不着 AD。建计划任务时加 `/it`（交互式），`pythonw.exe` 写完整路径（只写文件名会报 0x80070002）；`ssh` 进去默认是 `cmd`，中文输出可能乱码。
- **ARM 版 Windows**：要装 x64 的 Python，有一个依赖没有 ARM64 版本。
