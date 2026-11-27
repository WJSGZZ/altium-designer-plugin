# Altium Designer 插件

装上以后，AI Agent 可以直接操作你这台 Windows 电脑上的 Altium Designer（下称 AD）：读改原理图、建符号和封装、摆件布线、跑 ERC 和 DRC、出图。

它是一个 MCP 服务器，约 90 个工具，借 AD 自带的 DelphiScript 脚本引擎驱动桌面上开着的 AD，AD 里不用另装东西。在 AD 26 上用它踩坑得来的经验已经写进服务器本身：每个工具的说明里写了它能做什么、不能做什么，脚本运行前也会先检查有没有用到在 AD 26 上已知会出错的写法。

English: [README.md](README.md)

## 装之前要有

| 项目 | 要求 |
|---|---|
| 系统 | Windows 10 或 11，Agent 和 AD 在同一台电脑上 |
| AD | 已激活。在 AD 26.1.1 上测过，其他较新版本应该也能用，但没试过。服务器会自己找 `X2.EXE`，找不到时第一次调用工具会弹窗让你选 |
| Python | 3.10 到 3.14，命令行里打 `python` 能用 |
| 网络 | 第一次启动要联网装依赖 |

几点补充：

- **Python**：在 PowerShell 里运行 `python -c "import sys; print(sys.version)"` 检查。如果弹出微软商店或者报错，说明还没装真正的 Python。去 python.org 下安装包，安装时勾选 “Add python.exe to PATH”。ARM 版 Windows 要装 x64 的 Python，因为有一个依赖没有 ARM64 版本。
- **第一次启动**：服务器会在 `%USERPROFILE%\.altium-mcp` 建自己的虚拟环境，装 `mcp`、`pillow`、`pywin32` 等依赖（版本锁定，带哈希校验）。大约要一两分钟，以后启动不用再等。
- **AD 这边**：不用开任何设置。AD 要在你登录后的桌面上运行；没开的话，服务器会自己把它拉起来。

另一种情况是 Agent 在 Mac 上、AD 在 Windows 虚拟机里，这时见 `extras/vm-bridge/`。

## 安装

先下载发布页的压缩包解压（或者直接克隆这个仓库），放到一个以后不会动的位置，比如 `C:\Tools\altium-designer-plugin`。下面的命令都用这个路径，换成你实际的位置。

### Claude Code

插件文件夹本身就是一个只含它自己的本地插件市场，所以两条命令就能装好：

```powershell
claude plugin marketplace add C:\Tools\altium-designer-plugin
claude plugin install altium-designer@altium-designer-local
```

然后新开一个 Claude Code 会话。

只想先试试、不安装的话，用 `claude --plugin-dir C:\Tools\altium-designer-plugin` 启动。

### Codex

第 1 步，把插件复制到个人插件目录：

```powershell
Copy-Item -Recurse C:\Tools\altium-designer-plugin "$env:USERPROFILE\.codex\plugins\altium-designer"
```

第 2 步，在 `%USERPROFILE%\.agents\plugins\marketplace.json` 里登记它。没有这个文件就新建；已经有的话，把下面这一项加进 `plugins` 列表：

```json
{
  "name": "local-plugins",
  "plugins": [
    {
      "name": "altium-designer",
      "source": { "source": "local", "path": "./.codex/plugins/altium-designer" },
      "policy": { "installation": "AVAILABLE", "authentication": "ON_INSTALL" },
      "category": "Productivity"
    }
  ]
}
```

第 3 步，重启 Codex，启用这个插件。

插件里的 `mcp.json` 用 `${PLUGIN_ROOT}/start_server.py` 启动服务器。这一点还没在 Codex 上实测过。如果装好后看不到 `altium` 工具，就跳过插件，直接登记服务器：

```powershell
codex mcp add altium --env ALTIUM_MCP_SNAPSHOT_PS1=C:\Tools\altium-designer-plugin\tools\snapshot.ps1 -- python C:\Tools\altium-designer-plugin\start_server.py
```

### Claude Desktop

打开设置 → 扩展（Extensions）→ 高级设置 → 安装扩展（Install Extension…），选 `claude-desktop\altium-mcp.dxt`。

也可以不装扩展，自己在 `claude_desktop_config.json` 里加一个服务器：`command` 写 `python`，`args` 写 `start_server.py` 的完整路径。

## 检查装好了没有

按顺序做下面三步。

1. **服务器能自己起来**（这一步不用开 AD）。在 PowerShell 里，从任意文件夹运行：

   ```powershell
   python C:\Tools\altium-designer-plugin\start_server.py
   ```

   第一次会花一分钟左右建环境，然后停在那里不出声，等 MCP 输入。停住不动就说明成功了，按 Ctrl+C 退出。如果它报错退出，看 `%USERPROFILE%\.altium-mcp\build.log` 里写了什么。
2. **Agent 能调到工具**。对 Agent 说：“调用 altium 的 `get_server_status`”。它应该报告找到的 `X2.EXE` 路径。在 Claude Code 里，`/mcp` 列表中 `altium` 应显示为已连接。
3. **能读到 AD**。在 AD 里打开一个工程，再对 Agent 说：“列出 AD 里打开的文档”。它会调用 `list_open_documents`。

刚装好时，第一次调用可能在环境还没建完时就超时了。等一分钟再重新连接即可：Claude Code 里用 `/mcp` 重连，其他软件就重启一下。

## 设置

下面这些环境变量可以在宿主的 MCP 配置里设，也可以设成 Windows 用户环境变量：

| 变量 | 默认 | 作用 |
|---|---|---|
| `ALTIUM_MCP_BACKUP` | 开 | 设成 `0` 关掉自动备份工程 |
| `ALTIUM_MCP_BACKUP_MAX_MB` | 500 | `%USERPROFILE%\altium-backups` 的总量上限，超了自动删最旧的 |
| `ALTIUM_MCP_USER_KEEP` / `ALTIUM_MCP_USER_DAYS` | 10 / 7 | 每个文档保留你的几个版本、保留几天 |
| `ALTIUM_MCP_PROTECTED_LIB_DIRS` | `lib;shared_libs;teacher_libs` | 这些文件夹里的库服务器永远不替你保存；重启 AD 前遇到它们有未保存的改动，会停下来问你 |
| `ALTIUM_MCP_AUTO_RESTART` | 开 | 设成 `0` 后，AD 内存不够时不再自动重启 |
| `ALTIUM_MCP_RESPECT_SELECTION` | 关 | 设成 `1` 后，Agent 不碰你正选中的对象 |
| `ALTIUM_MCP_HOME` | `%USERPROFILE%\.altium-mcp` | 虚拟环境、配置和日志放在哪 |

## 文件在哪

| 位置 | 是什么 |
|---|---|
| `start_server.py`、`requirements.txt`、`server\` | MCP 服务器 |
| `tools\snapshot.ps1` | 每批修改前自动备份工程的脚本，备份放在 `%USERPROFILE%\altium-backups` |
| `.claude-plugin\`、`.mcp.json` | Claude Code 的插件清单、插件市场和服务器配置 |
| `plugin.json`、`mcp.json`、`.codex-plugin\` | 通用插件格式的清单（Codex 读它）和 Codex 兼容文件 |
| `claude-desktop\` | Claude Desktop 用的扩展包 |
| `extras\vm-bridge\` | 可选：Agent 和 AD 不在同一台电脑时用的桥 |
| `CITATION.cff` | 引用这个软件时用的信息 |
| `RECEIPT.json` | 每个文件的 SHA-256 和来源提交 |

服务器运行时会写这三个地方：

- `C:\Users\Public\altium_mcp\`：和 AD 交换数据的文件、改动日志、截图。
- `%USERPROFILE%\.altium-mcp\`：虚拟环境、配置和日志。
- `%USERPROFILE%\altium-backups\`：工程备份。

## 卸载

在对应软件里移除插件：Claude Code 运行 `claude plugin uninstall altium-designer`；Codex 和 Claude Desktop 在设置里停用。之后如果不再需要，可以手动删掉上面三个文件夹。

## 致谢与引用

这个包建立在 Stephen Thompson 和其他贡献者的 [coffeenmusic/altium-mcp](https://github.com/coffeenmusic/altium-mcp)（MIT 许可）之上：和 AD 脚本引擎打交道的那一层，以及大部分工具，都来自那里。这个包在它的基础上加了：在 AD 26 上发现的问题的修正和检查，和你在同一个 AD 里一起干活时的保护措施，自动备份工程，AD 内存不够时自动重启，以及给 Claude Code、Codex、Claude Desktop 的打包。具体改了什么见 `NOTICE.md`。

在论文或项目里用到它的话，请按 [`CITATION.cff`](CITATION.cff) 里的信息引用（GitHub 仓库页会据此显示 “Cite this repository” 按钮），也请一并引用上游项目。BibTeX：

```bibtex
@software{wjsgzz_altium_designer_plugin,
  author  = {WJSGZZ},
  title   = {altium-designer-plugin: an MCP server for Altium Designer},
  version = {0.1.0},
  date    = {2026-11-27},
  url     = {https://github.com/WJSGZZ/altium-designer-plugin},
  license = {MIT},
  note    = {Based on coffeenmusic/altium-mcp by Stephen Thompson}
}
```

## 许可

MIT。原作者署名和修改说明见 `LICENSE` 和 `NOTICE.md`。
