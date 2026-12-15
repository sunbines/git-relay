# 安装

按使用场景选择安装方式：

| 场景 | 推荐方式 |
| --- | --- |
| Linux 服务器 / 终端使用 | [方式一：源码安装](#方式一linux-源码安装推荐) |
| 使用发行版包管理器 | [RPM 与 DEB 构建和安装](build.md#linux-安装包) |
| 想用 `pip` 管理、隔离环境 | [方式二：pip 安装](#方式二pip-安装) |
| Windows 11 图形界面 | [方式三：Windows](#方式三windows-11) |
| 只想临时运行，不安装 | 直接运行源码，见 [使用说明](usage.md) |

## 前置条件

| 依赖 | 说明 |
| --- | --- |
| Python 3.9+ | 运行环境；3.11+ 自带 `tomllib` |
| pip | 仅 pip 安装方式需要 |
| Git | 本地 `git checkout` 和远端 clone 都要用 |
| SSH 客户端 | 默认使用系统 `ssh`；也可改用 Paramiko |
| tkinter | 仅图形界面需要，Linux 上通常是独立的系统包 |
| Paramiko | 可选，密码登录更稳定；只走 SSH 密钥可不装 |

Linux 安装系统依赖（按发行版选择）：

```bash
# openEuler / RHEL 系
sudo dnf install git openssh-clients python3-pip

# Debian / Ubuntu
sudo apt install git openssh-client python3-pip
```

需要图形界面时再安装 tkinter：

```bash
# openEuler（部分版本包名为 python3-tk）
sudo dnf install python3-tkinter

# Debian / Ubuntu
sudo apt install python3-tk
```

## 方式一：Linux 源码安装（推荐）

```bash
git clone https://github.com/sunbines/git-relay.git
cd git-relay
./setup-git-relay.sh
```

安装脚本会做三件事：

1. 将程序和手册复制到安装前缀下的 `lib/git-relay/`，再从 `bin/` 和 `share/man/man1/` 链接到该副本。root 默认使用 `/usr/local`，普通用户默认使用 `~/.local`，也可以用 `--prefix DIR` 指定。安装后可以移动或删除源码仓库。
2. 若 `/etc/git-relay/git-relay.toml` 不存在，复制 `conf/git-relay.toml.example` 作为模板，不会覆盖已有配置。
3. 提示 `~/.local/bin` 是否已在 `PATH` 中。

如果此前在同一仓库运行过旧安装脚本，在原仓库里运行新版脚本即可将旧的源码链接迁移到独立副本。以后升级时也可以用新版源码再次运行安装脚本。

脚本依赖 `python3`，不会自动安装 Python 包。需要密码登录时补装 Paramiko：

```bash
# 优先用发行版包，避免 pip 与系统 Python 冲突
sudo dnf install python3-paramiko       # openEuler / RHEL 系
sudo apt install python3-paramiko       # Debian / Ubuntu

# 或者只给当前用户安装
python3 -m pip install --user paramiko
```

编辑配置并设置密码：

```bash
sudoedit /etc/git-relay/git-relay.toml   # 填 host / user / port 等
export GIT_RELAY_PASSWORD='你的密码'
```

密码建议用环境变量，不要写进配置文件。验证：

```bash
git-relay --version
git-relay check
```

不安装也可以继续使用仓库里的 `./script/git-relay`，命令行参数完全一致。

## 方式二：pip 安装

适合想用虚拟环境隔离依赖，或在 Windows 上通过 pip 安装命令行和 GUI 的场景。

### 从本地源码

```bash
git clone https://github.com/sunbines/git-relay.git
cd git-relay
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
```

开发或需要改代码时用可编辑安装：

```bash
python -m pip install -e .
```

`pip install` 会自动安装 `requirements.txt` 中的依赖（Paramiko、Python < 3.11 时的 tomli）。

### 从 wheel / sdist

先生成发布包，再安装（`build` 可用 `python -m pip install build` 安装）：

```bash
python -m build
python -m pip install dist/git_relay-*.whl
```

### 从 Git 仓库直接安装

```bash
python -m pip install "git+https://github.com/sunbines/git-relay.git"
```

### 发布到 PyPI 之后

```bash
python -m pip install git-relay
```

### 验证与卸载

```bash
git-relay --version
git-relay config          # 查看当前生效配置
git-relay-gui             # 图形界面（需要 tkinter 和桌面环境）
```

pip 只负责安装 Python 包和命令入口，**不会**创建 `/etc/git-relay/git-relay.toml`，也不会安装系统级配置。按方式一的手动步骤创建配置文件，或安装后执行：

```bash
mkdir -p ~/.config/git-relay
cp conf/git-relay.toml.example ~/.config/git-relay/git-relay.toml
git-relay -c ~/.config/git-relay/git-relay.toml check
```

卸载：

```bash
python -m pip uninstall git-relay
```

## 方式三：Windows 11

### 安装包（推荐）

双击 `git-relay-setup-<版本号>.exe`，按向导安装。向导可选简体中文或英文，安装范围可选“所有用户”或“仅当前用户”（默认，不需要管理员权限）。装好后从开始菜单启动 git-relay，卸载请在“设置 → 应用”里进行。

界面语言跟随向导里选的语言：选简体中文，程序界面就是中文（右键菜单的 Options 显示为“选项…”，Options 窗口、状态栏和弹窗同样汉化）；选英文则界面保持英文。安装器把选择写进安装目录下的 `git-relay.language`（内容为 `zh` 或 `en`），卸载时一并删除。想临时改语言，可以用环境变量 `GIT_RELAY_LANG=zh|en` 覆盖，免安装的 `dist\git-relay.exe` 也用它来指定语言。终端里命令输出、git-relay 自带命令帮助仍是英文。

安装向导默认勾选“在右键菜单中添加‘Open Git-relay Bash here’”（任务名 `shellmenu`）。装好后，在资源管理器里右键某个文件夹、已打开文件夹的空白处或桌面，选“Open Git-relay Bash here”，终端就直接开在那个目录，`ls` / `cd ..` / `git` 等命令都以它为当前目录，窗口标题和提示符一起显示该目录（如 `MINGW64 /f`）。驱动器根目录同样有效：在“此电脑”里打开 F 盘，右键空白处即可让终端开在 `F:\`。Windows 11 把这类菜单项收在“显示更多选项”里（Shift+F10）。右键的目录如果是一个仓库，`fetch` / `pull` / `push` 可以直接用；克隆时没写目标目录仍按 Options 里的保存目录来。卸载会一并移除这些菜单项。

免安装的 `dist\git-relay.exe` 也能指定目录：`git-relay.exe D:\work\demo`。

安装包默认不随仓库分发，需要自己生成（需要 Python 和 Inno Setup 6，见 [构建与打包](build.md)）：

```powershell
winget install --id JRSoftware.InnoSetup --scope user
.\script\build-exe.ps1 -Setup
```

git-relay 不会自带 Git：本机仍需安装 Git for Windows。配置在界面里点 Apply（或 Save）即可写入 `%APPDATA%\git-relay\git-relay.toml`，卸载时不会被删除。

### 免安装的 exe

在 Windows 11 上打包出 `dist\` 后也可以直接运行 `dist\git-relay.exe`，不需要安装，也不需要 Python：

```powershell
.\script\build-exe.ps1
.\dist\git-relay.exe
```

构建步骤、产物说明和注意事项见 [构建与打包](build.md)。首次使用前，把 `dist\git-relay.toml.example` 复制为 `\etc\git-relay\git-relay.toml`（当前盘符下，需要管理员权限），或通过 `git-relay-cli.exe -c 路径` 使用指定配置文件（命令行版需用 `-WithCli` 构建）。图形界面的配置默认在 `%APPDATA%\git-relay\git-relay.toml`，界面里点 Apply（或 Save）即可写入。

### pip 安装

需要 Python 3.9+ 和 Git for Windows：

```powershell
py -3 -m pip install .
git-relay-gui
git-relay --version
```

`git-relay-gui` 由 `pyproject.toml` 的 `gui-scripts` 生成，启动时不弹控制台。`git-relay` 是命令行入口。

也可以直接从源码运行：

```powershell
python src\git_relay.py gui
```

## 安装后配置

两个客户端的默认配置位置不同：

| 客户端 | 默认配置路径 |
| --- | --- |
| Linux 命令行 | `/etc/git-relay/git-relay.toml` |
| Windows 图形界面 | `%APPDATA%\git-relay\git-relay.toml`；若旧的 `\etc\git-relay\git-relay.toml` 存在则继续沿用 |

两者都可以用 `-c/--config` 指定其他文件。最小配置只需要远端主机和用户：

```toml
[remote]
host = "your-server.example.com"
user = "your-user"
port = 22
# key = "~/.ssh/id_ed25519"
# ssh_backend = "auto"      # auto / openssh / paramiko
```

也可以完全用环境变量覆盖，适合临时使用或 CI：

```bash
export GIT_RELAY_HOST='your-server.example.com'
export GIT_RELAY_USER='your-user'
export GIT_RELAY_PORT=22
export GIT_RELAY_PASSWORD='你的密码'
```

完整字段见 [配置模板](../conf/git-relay.toml.example) 和 [使用说明](usage.md)。

## 验证安装

```bash
git-relay --version        # 版本号、Git 提交和运行环境
git-relay config           # 配置文件 + 环境变量 + 默认值的合并结果
git-relay check            # 检查本地 git/ssh 和远端所需命令
```

`check` 会真正连一次中转主机，失败时先看 [故障排查](troubleshooting.md)。

## 升级

源码安装：

```bash
cd git-relay
git pull
```

安装脚本创建的是指向仓库的符号链接，拉取新代码后命令自动生效，不需要重装。

pip 安装：

```bash
python -m pip install --upgrade .
```

## 卸载

pip 安装：

```bash
python -m pip uninstall git-relay
```

源码安装：

```bash
./setup-git-relay.sh --uninstall
```

卸载会移除程序副本和安装时创建的命令及手册入口，并保留 `/etc/git-relay/git-relay.toml`。源码仓库已经移走时，可直接运行安装时保留的脚本。自定义安装前缀时，将下面的前缀换成安装位置。

```bash
# root 默认安装
sh /usr/local/lib/git-relay/setup-git-relay.sh --uninstall
# 普通用户默认安装
sh "$HOME/.local/lib/git-relay/setup-git-relay.sh" --uninstall
```

需要连同源码仓库里的构建产物和 Python 缓存一起清理时，在仓库中使用 `--build`。

```bash
./setup-git-relay.sh --uninstall --build
```
