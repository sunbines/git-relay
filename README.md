# git-relay

通过一台外网 Linux 主机执行 `git clone`，再把仓库流式回传到本地，解决本机直接 `git clone` 很慢的问题。

同一份 Python 代码可在 **Windows 11** 和 **Linux** 上运行：

- **Windows 11**：双击 GUI 版本（Git Bash 终端风格窗口），在底部提示符后输入命令——`git-relay <子命令>` 走中转（参数与命令行版一致），内置的 `clone` / `check` 仍然可用，`ls`、`grep`、`git`、`ssh` 等 bash 命令直接交给本机 Git Bash；参数在右键菜单 → Options 中设置。
- **Linux**：在 `/etc/git-relay/git-relay.toml` 或环境变量中配置服务器信息，使用命令行。
- 服务器地址、用户和密码不写死在代码里。

## 特性

- 远端负责访问 GitHub/GitLab，本地只接收 `.git` 数据。
- 默认只回传 `.git` 目录，源文件在本地 `git checkout`，传输量更小。
- 支持浅克隆、指定分支、子模块。
- 分支在执行时选择：`--branch` 指定，或在交互终端按提示输入（回车 = 默认分支）；不写入配置文件，不会影响其他仓库。
- 支持在克隆后单独通过远端补齐子模块。
- 支持在配置文件中设置默认下载目录。
- 支持对已有仓库执行 `fetch` / `pull` / `push`，可经中转（增量 bundle）或在本机直接执行。
- 实时显示远端克隆进度、下载速度、回传速度和最终仓库大小（令牌桶限流刷新）。
- 支持 Paramiko 和 OpenSSH 两种 SSH 后端。
- 记录并回看最近执行的命令（`git-relay history`），便于复现操作。
- 不修改全局 Git 配置，也不在本地启动代理。

## 快速开始

### Windows 11

双击安装包 `git-relay-setup-<版本号>.exe`，按向导安装（可选中文或英文；“仅当前用户”不需要管理员权限），然后从开始菜单启动；也可以像 Git Bash 一样，在资源管理器里右键某个文件夹、文件夹空白处或桌面，选“Open Git-relay Bash here”，终端直接开在那个目录（Windows 11 下在“显示更多选项”里，或按 Shift+F10）。也可以不安装，直接运行 `dist\git-relay.exe`（可带一个目录参数，如 `dist\git-relay.exe D:\work\demo`）。两种方式打开的是同一个界面，只开窗口，不会弹出 PowerShell 或控制台。主窗口是一扇 Git Bash（mintty）风格的终端：黑底、Consolas 等宽字体、带颜色标记的输出，底部提示符后可直接输入命令（`help` 查看内置命令，上下键翻历史，Tab 补全命令名 / 子命令 / 路径），右键唤出系统原生浅色菜单（每项都带快捷键，如 `Ctrl+O` 打开 Options、`Ctrl+T` 测试连接、`Ctrl+F` fetch、`Ctrl+Shift+P` pull、`Ctrl+Shift+U` push），服务器连接参数和**保存目录**在 **Options**（标准 Windows 窗口，左侧 Connection / Appearance / Text / Window 四个页面）中设置（Host / Port / User / Password / Private key / Backend，全英文），字号和终端行列数分别在 **Text**、**Window** 页，**Test connection**（在 Host 输入框右侧）的结果会弹窗显示，提示符颜色在 **Options → Appearance** 里改（保存到配置的 `[ui]` 段）；仓库地址、深度、分支等克隆选项都在终端用命令参数给出。除内置命令外，其它输入直接交给本机 Git Bash 执行，`ls` / `cat` / `grep` / `git` / `ssh` 等命令、管道与重定向都能用。走中转请用 `git-relay clone <url> [dest]`（支持 `--depth` / `--branch` / `--recurse-submodules` / `--jobs` / `--dry-run`，以及 `submodules` / `fetch` / `pull` / `push` / `check` / `config` / `history`）；终端里的 `git clone` 是原生直连，不再走中转。Linux 端仍使用原有命令行，未做改动。

```bat
dist\git-relay.exe
```

生成安装包（需要 Inno Setup 6，见 [构建与打包](docs/build.md)）：

```powershell
.\script\build-exe.ps1 -Setup      # 产出 dist\git-relay-setup-<版本号>.exe
```

需要在 cmd / PowerShell 里直接调用时，用 `-WithCli` 构建，会额外生成命令行版 `dist\git-relay-cli.exe` 和自动分发的 `dist\git-relay.cmd`（默认构建只生成 `git-relay.exe`）：

```powershell
.\script\build-exe.ps1 -WithCli
dist\git-relay-cli.exe check
dist\git-relay.cmd clone --depth 1 https://github.com/ceph/ceph.git ceph
```

图形界面的配置默认位于 `%APPDATA%\git-relay\git-relay.toml`（若旧的 `\etc\git-relay\git-relay.toml` 已存在则继续沿用）；命令行的默认配置仍是 `/etc/git-relay/git-relay.toml`。两者都可以用 `-c/--config` 指定其他路径。

从源码启动 GUI：

```powershell
python src\git_relay.py gui
```

打包方法见 [docs/build.md](docs/build.md)。

### Linux

```bash
./setup-git-relay.sh
sudoedit /etc/git-relay/git-relay.toml
# 填入服务器和用户
export GIT_RELAY_PASSWORD='你的密码'

git-relay check
git-relay clone --depth 1 https://github.com/ceph/ceph.git ceph
git-relay history -n 10
```

不传 `--branch` 时，命令会在交互终端里提示输入分支，直接回车表示使用仓库默认分支；脚本、管道、CI 等非交互环境不会提示，直接按默认分支克隆：

```text
branch to clone (Enter = default branch): 
```

安装脚本会把配置模板复制到 `/etc/git-relay/git-relay.toml`（已存在则不覆盖）；普通用户安装时，若无写权限会尝试用 `sudo` 创建目录并复制模板。

`git-relay config` 输出当前生效的配置（配置文件 + 环境变量 + 默认值），可直接作为 TOML 文件使用；密码不会写入输出，请使用 `GIT_RELAY_PASSWORD`。先输出到临时文件再替换，避免 shell 重定向提前截断正在读取的配置：

```bash
git-relay config > /tmp/git-relay.toml
sudo mv /tmp/git-relay.toml /etc/git-relay/git-relay.toml
```

`setup-git-relay.sh` 会把命令链接到 PATH：root 用户默认 `/usr/local/bin`，普通用户默认 `~/.local/bin`；可用 `--prefix DIR` 指定其他位置。运行 `./setup-git-relay.sh --uninstall` 卸载（不会删除 `/etc/git-relay/git-relay.toml`），加 `--build` 同时清理 `.build-venv`、`build`、`dist` 和 Python 缓存。不安装时也可以继续用 `./script/git-relay`。

完整用法见 [docs/usage.md](docs/usage.md)。

## 依赖

- Python 3.9+（3.11+ 使用标准库 `tomllib`；3.9/3.10 使用内置 TOML 解析，安装 `tomli` 可获得完整支持）
- Git（本地和远端）
- SSH 客户端
- 密码登录建议安装 Paramiko：openEuler 可执行 `dnf install python3-paramiko`，也可使用 `python3 -m pip install paramiko`
- Linux 图形界面需要 `tkinter`，命令行不需要；openEuler 可安装 `python3-devel`，Debian/Ubuntu 为 `python3-tk`

配置好远端后，运行 `git-relay check`（或 `./script/git-relay check`）可检查本地 Python 模块、`git`/`ssh` 以及远端所需命令是否齐全。

## 文档

- [安装教程](docs/install.md)：Linux / Windows、pip 安装、配置、升级与卸载
- [使用说明](docs/usage.md)：Windows GUI、Linux 配置、命令行、环境变量
- [工作原理](docs/architecture.md)：传输流程、模式和限制
- [构建与打包](docs/build.md)：Windows exe 构建、产物说明
- [故障排查](docs/troubleshooting.md)：常见错误和处理方法

## 图标

程序图标是红色圆角方块 + 白色 Git 分支图形 + 底部两层橙色波浪（分支图形取自 Git 官方 logomark，[git-scm.com/community/logos](https://git-scm.com/community/logos)）：

> Git Logo by Jason Long is licensed under the [Creative Commons Attribution 3.0 Unported License](https://creativecommons.org/licenses/by/3.0/).

图形不是外部矢量文件，而是 `script/make-icon.py` 里的几何定义：脚本用标准库自己画多边形、扫描线填充、4 倍超采样（≤32px 用 8 倍），一次生成 16/24/32/48/64/128/256 七个尺寸并打包成 `packaging/git-relay.ico`。改了配色或形状后运行 `python script/make-icon.py` 重新生成，再重新打包即可。
