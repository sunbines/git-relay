# 使用说明

## Windows 11 界面（Git Bash 终端风格）

从源码启动：

```bat
script\git-relay.cmd
```

或：

```powershell
python src\git_relay.py gui
```

打包后直接双击 `dist\git-relay.exe`。这是无控制台的 GUI 版本，不会弹出 PowerShell 窗口，主窗口本身就是一扇 Git Bash（mintty）风格的终端：黑底、Consolas 等宽字体、带颜色标记的输出，底部提示符形如 `[user@host MINGW64 ~]$`（方括号包住 `user@host` 和当前目录），后可直接输入命令。提示符颜色可以在 Options 的 **Appearance** 里改。右键菜单和 **Options** 设置窗口使用系统原生的浅色界面，与终端窗口区分开。Linux 端仍使用原有命令行，不受影响。

### 命令

在底部提示符后输入，回车执行：

| 命令 | 作用 |
| --- | --- |
| `help` | 显示内置命令 |
| `check` / `test` | 测试中转主机连接 |
| `clone <url> [dest]` | 克隆仓库，省略 `dest` 时自动推导 |
| `fetch` / `pull` / `push` | 同步 `dest` 指向的已有仓库 |
| `cd [path]` | 切换目录，支持 `~`、`..`、`-` 和 `/f/repo` 写法；进入 Git 仓库时同步 `dest` |
| `pwd` | 打印当前目录 |
| `lscpu` | 在 Windows 图形终端中查看本机 CPU 型号、核心和线程、缓存、NUMA、虚拟化及可用指令集 |
| `set <key> [value]` | 查看或设置配置项 |
| `config` | 打印当前配置 |
| `save` | 写入配置文件（不含密码） |
| `options` | 打开设置窗口 |
| `clear` / `cls` | 清屏 |
| `shell <cmd>` | 显式交给 Git Bash 执行 |
| `exit` | 退出 |

**其它命令不再报“未知命令”，而是交给本机 Git Bash 执行。** 因此 `ls`、`ll`、`cat`、`less`、`grep`、`find`、`cp`、`mv`、`rm`、`mkdir`、`touch`、`chmod`、`git`、`ssh`、`scp`、`tar`、`unzip`、`curl`、`make`、`python`、`ps`、`kill`、`which` 等都能直接敲，并且支持管道、通配符和重定向：

```bash
ls -la | grep .py
cd /f/repo && git log --oneline -5
find . -name "*.toml" | head
echo hello > note.txt
```

`cd` 的实际结果会回读并同步到底部提示符。若与内置命令同名（`test`、`set`、`help` 等），在行首加 `!` 强制走 bash，例如 `!test -f README.md`。

在终端里用 `git-relay` 走中转，参数与命令行版完全一致：由中转主机下载、打包，再回传到本地，不走本机直连。省略 `dest` 时克隆到当前目录下、以仓库名命名的目录。

```bash
git-relay clone git@github.com:sunbines/3FS.git
git-relay clone --depth 1 https://github.com/ceph/ceph.git ceph
git-relay clone --recurse-submodules --jobs 8 https://github.com/x/y.git deep/y
git-relay submodules ceph
git-relay pull ceph --branch main
git-relay push ceph --mode direct
git-relay check
git-relay config
git-relay history -n 20
```

`git-relay clone` 支持 `<url> [dest]`、`--depth N`、`--branch B`、`--recurse-submodules`、`--jobs N`、`--dry-run`；出现中转覆盖不到的参数（`--filter`、`--mirror`、`--bare`、多个路径等）时会直接报错，不再悄悄回退。全局参数 `-c CONFIG`、`--ssh-backend auto|openssh|paramiko`、`--verbose` 同样可用；每条 `git-relay` 命令都会记入历史，`git-relay history` 可回看。各子命令的选项摘要列在 `git-relay -h` 末尾的 `Options per command:` 里（`history` 的 `-n/--limit`、`--all`、`--clear`、`--path`、`[count]` 也在其中），要看完整说明用 `git-relay <命令> -h`。

终端里的 `git clone` 现在是**原生直连**（本机直接下载），不再走中转。要走中转请用 `git-relay clone`；行首 `!` 依然表示强制交给 bash。

`fetch` / `pull` / `push`（包括 `git fetch` 这类直连命令）会自动补上 `--progress`（已经写了 `--progress` 或 `-q` 时不动）。git 默认只在 stderr 是终端时输出进度，而这里的输出走管道，补参数后进度才能取到：百分比和传输速率显示在左下状态栏，日志里只保留阶段节点与最终结果，不会被成百上千次刷新刷屏。中转任务同样如此：远端 `git clone` 的百分比与 SSH 传输速率都在状态栏原地刷新。没有进度输出的长命令，状态栏会显示已运行时长（`running 12s`），便于判断是慢还是卡死。提示符文字只显示目录，不会突然多出一段会闪动的运行状态；但运行超过约 0.3 秒后，提示符和输入框会变暗、暂时不能输入，像 Linux 终端那样表示“命令还没返回”，短命令则不会闪。终端里的输出、状态栏和提示信息全部是英文，与 Git Bash 一致。

`git-relay clone` 未指定分支时，终端会显示 10 秒倒计时。按回车或一直不输入，都会使用仓库默认分支。开始输入后停止倒计时，按回车确认分支名，或按 Ctrl+C 取消。

其它需要交互输入的程序（`ssh` 密码提示、`vi`、`top`）依赖真正的 TTY，当前终端不支持，请在本机 Git Bash 窗口里执行。

`set` 支持的配置项：`host`、`port`、`user`、`password`、`key`、`backend`、`url`、`dest`、`depth`、`branch`、`recurse`、`mode`。密码不会回显，也不会写入配置文件；在 Options 里保存后会加密保存在配置文件旁（见下文）。`branch` 只对本次克隆生效，不会持久化。上下方向键翻历史命令；右键菜单提供 Copy / Paste / Clear（每项都标着快捷键，见下）。

**Tab 补全**：第一个词按 Tab 补命令名（内置命令优先，其次是 PATH 里的程序和 Git Bash 自带的 `ls` / `grep` 等；例如输入 `git-re` 再按 Tab 得到 `git-relay`），`git-relay` 后面按 Tab 补子命令，其余位置补当前目录下的文件和文件夹（`cd F:/git-r` → `cd F:/git-relay/`，目录会带上 `/` 好接着往下补）。有多个候选时先补到公共前缀，补不动就把候选分行列出——回显行也会一起打印出来，方便对照。

### 设置

右键任意位置唤出菜单，选 **Options** 打开设置窗口。窗口左侧是页面列表（每项前面带点状引导线，选中的页名高亮，整块在栏内居中），右侧是对应页面的表单，点页名或按上下键、Home / End 切换，切页不改变窗口大小：

- **Connection**：连接信息 `host`、`port`、`user`、`password`（或 `key`、`backend`），以及**下载目录**（点 **Browse...** 选择，必须是绝对路径）。字段名是英文（Host、Port、User、Password、Private key、Backend）。**[ Test connection ]**（在 Host 输入框右侧）测试连接。
- **Appearance**：**Prompt color** 下拉里有 Green / Cyan / Amber / Yellow / White / Magenta / Blue / Red，选 **Custom...** 可以打开系统调色板自选，右侧色块是预览。只改提示符（含回显行和光标），其余终端颜色保持 mintty 配色。
- **Text**：**Size** 设终端字号（8–20 pt，默认 11），下面的黑色条是实时预览；日志、提示符、状态栏一起缩放。
- **Window**：**Columns** / **Rows** 设终端大小（按字符计，例如 100 × 30）；`0 x 0` 表示默认窗口 900 × 560，窗口会按字号换算成像素。

这些改动都是即时预览：只有点 **Apply** / **Save** 才会写入配置（`[ui]` 段的 `prompt_color`、`font_size`、`columns`、`rows`），**Cancel** 会恢复保存时的值。底部与 Git Bash 的 Options 一致：**[ Save ]** 保存并关闭，**[ Cancel ]** 关闭并放弃修改，**[ Apply ]** 保存但不关闭，**[ About... ]** 显示版本、构建时间、运行环境、版权、许可证和项目主页（与 mintty 的 About 一致）。

**[ 测试连接 ]** 的结果会弹窗显示：成功时提示 `Connected to user@host`，失败时带上具体原因（输出的最后几行），同时在终端日志里保留完整记录。配置有误时同样弹窗提示；如果既没有密码也没有私钥，失败原因会提示先输入密码或设置 `GIT_RELAY_PASSWORD`。

**保存目录**决定 `git-relay clone <url>` 省略目标目录时仓库落在哪：下载到 `<保存目录>/<仓库名>`，目录不存在会自动创建；留空则用当前目录。命令里显式写了目标目录时以命令为准。

在 **Options → Connection → Download directory** 勾选 **Delete existing destination before cloning**，保存后图形界面的克隆会先删除已有目标目录。这个选项默认关闭；只想替换一次时，可以在命令中加 `--force`。

克隆时可以通过命令参数指定仓库地址、目标目录、深度和分支，例如 `git-relay clone --depth 1 --branch main <url> <dest>`。在 **Options → Connection → Sync repository** 可以设置 **Fetch / Pull / Push** 的默认本地仓库。

右键菜单每一项都标着对应的快捷键，不用打开菜单也能直接按：

| 动作 | 快捷键 |
| --- | --- |
| Options... | `Ctrl+O` |
| Test connection | `Ctrl+T` |
| Fetch | `Ctrl+F` |
| Pull | `Ctrl+Shift+P` |
| Push | `Ctrl+Shift+U` |
| Copy | `Ctrl+C` |
| Paste | `Ctrl+Shift+V` |
| Clear | `Ctrl+L` |
| Exit | `Ctrl+Q` |

快捷键只在终端窗口里生效，Options / About 对话框打开时不会误触发。有任务在跑时，Fetch / Pull / Push / Test connection 会和菜单项一样被拒绝，并提示 `a task is still running`。

**[ Apply ]** / **[ Save ]** 会把服务器、用户、端口、私钥和默认克隆选项写入配置文件，窗口底部会用绿色显示实际写入的路径；写入失败则在同一位置显示红色错误原因（例如没有权限），不再只写进被对话框挡住的终端日志。配置文件里不包含明文密码。

Windows 下配置文件默认位于 `%APPDATA%\git-relay\git-relay.toml`（通常是 `C:\Users\<用户>\AppData\Roaming\git-relay\git-relay.toml`）。若旧的 `\etc\git-relay\git-relay.toml` 已存在，则继续沿用旧文件，不会因为升级而读不到原配置。用 `-c/--config` 可以指定其他路径。

**[ Apply ]** / **[ Save ]** 同时会把修改提交到当前会话（提示符里的 `user@host` 会立即更新）。**[ Cancel ]**、`Esc` 和窗口关闭按钮都会放弃尚未保存的修改，回到上次保存的状态。

Windows 下密码用当前 Windows 用户的 DPAPI 加密后保存在配置文件旁的 `<配置文件名>.secret`（例如 `git-relay.toml.secret`），不使用明文，也不会写进配置文件。下次启动或重新打开 Options 时会自动填回 Password，直接点 Test connection 即可。把 Password 清空后保存会删除已保存的密码；设置 `GIT_RELAY_PASSWORD` 环境变量时优先使用环境变量。非 Windows 平台不保存密码，只保留在当前会话内存中。

启动失败时会弹出提示，详细堆栈写入 `git-relay-error.log`（源码运行在仓库根目录，exe 运行在 exe 同目录）。

## Linux 配置文件

安装脚本会把模板复制到 `/etc/git-relay/git-relay.toml`。如果跳过了安装，手动创建：

```bash
sudo mkdir -p /etc/git-relay
sudo cp conf/git-relay.toml.example /etc/git-relay/git-relay.toml
```

编辑 `/etc/git-relay/git-relay.toml`：

```toml
[remote]
host = "your-server.example.com"
user = "your-user"
port = 22
# password = "your-password"
# key = "/home/you/.ssh/id_ed25519"
# ssh_backend = "auto"

[clone]
download_dir = "/root"   # 默认下载目录
```

`download_dir` 是默认下载目录：命令行未指定 `DEST` 时，仓库会克隆到 `<download_dir>/<仓库名>`；如果指定了 `DEST`，则 `DEST` 优先。相对路径按当前工作目录解析。未配置时默认为 `/root`。

分支不在配置文件里设置，用 `--branch` 指定，或在交互终端里按提示输入（回车 = 默认分支）。

推荐不要把密码写进文件，改用环境变量：

```bash
export GIT_RELAY_PASSWORD='你的密码'
```

`/etc/git-relay/git-relay.toml` 由 root 管理，卸载时不会删除。

Linux 下也可以使用图形界面（需要图形环境和 `tkinter`）：

```bash
./script/git-relay gui
```

## 安装 git-relay 命令

在仓库根目录执行：

```bash
./setup-git-relay.sh
git-relay --version
```

安装脚本把程序和手册复制到安装前缀下的 `lib/git-relay/`，并将命令链接放到前缀的 `bin/`。

- root 用户默认安装到 `/usr/local/bin`。
- 普通用户默认安装到 `~/.local/bin`。
- 用 `--prefix DIR` 可以把程序装在 `DIR/lib/git-relay`，命令入口放在 `DIR/bin`。
- 用 `--uninstall` 卸载并保留 `/etc/git-relay/git-relay.toml`。在源码仓库执行时可以加 `--build`，同时删除构建产物和 Python 缓存。
- 用 `--force` 覆盖冲突的命令或手册入口。卸载时加 `--force` 可以移除其他方式安装的同名命令。

配置模板只在目标文件不存在时复制，不会覆盖已有配置。普通用户安装时，如果无权写 `/etc/git-relay`，脚本会尝试用 `sudo` 创建目录并复制模板；没有 `sudo` 时会打印手动执行的命令。

如果 `~/.local/bin` 不在 `PATH`，脚本会打印需要添加的 `export PATH=...`。安装后可以移动或删除源码仓库。直接运行仓库中的 `./script/git-relay` 也能使用。配置默认读取 `/etc/git-relay/git-relay.toml`。

Windows 双击打包后的 `dist\git-relay.exe` 即可，不需要这个脚本。

## 生成配置文件

```bash
git-relay config > /tmp/git-relay.toml
```

命令把当前生效的配置输出为 TOML（配置文件 + 环境变量 + 默认值），可直接作为配置文件使用。密码不会写入输出，请使用 `GIT_RELAY_PASSWORD` 环境变量；没有配置文件时，`host` 和 `user` 使用占位符。

如果目标配置文件已存在，先输出到临时文件再替换，避免 shell 重定向提前截断正在读取的配置：

```bash
git-relay config > /tmp/git-relay.toml
# 检查后替换
sudo mv /tmp/git-relay.toml /etc/git-relay/git-relay.toml
```

## 命令行用法

先检查本机和远端环境：

```bash
./script/git-relay check
```

完整克隆：

```bash
./script/git-relay clone https://github.com/ceph/ceph.git
```

指定目录和浅克隆：

```bash
./script/git-relay clone --depth 1 \
  https://github.com/ceph/ceph.git ceph
```

克隆并包含所有子模块：

```bash
./script/git-relay clone --depth 1 --recurse-submodules \
  https://github.com/ceph/ceph.git ceph
```

子模块在远端一并下载并检出，本地不会再访问 GitHub。

如果目标目录已经是 Git 仓库，`clone` 不会覆盖它，而是提示改用 `fetch` 或 `pull` 更新已有仓库；需要重新克隆时请指定其他目标目录。

如果最初没有加 `--recurse-submodules`，可以在已有仓库中单独补齐子模块：

```bash
./script/git-relay submodules ceph
```

工具会读取仓库的 `origin` URL 和当前 `HEAD`，在远端按同一提交拉取子模块，只回传子模块工作区和 `.git/modules`，最后在本地离线检出。相对名称在当前目录不存在时，会按配置中的 `download_dir` 查找，所以配置了 `download_dir = "/home"` 时可以直接写 `submodules ceph`。要求该提交已存在于远端；如果本地有新提交，请先 push。若子模块已全部初始化，命令会直接提示后退出；只有部分初始化时会提示先执行本地 `git submodule update --init --recursive --no-fetch`。

只克隆某个分支：

```bash
./script/git-relay clone --branch main \
  https://github.com/example/project.git
```

不传 `--branch` 时，交互终端会提示输入分支并显示 **10 秒倒计时**。按回车或在倒计时结束前一直不输入，都使用默认分支。开始输入后倒计时停止，按回车确认。

```text
branch to clone (Enter = default branch) [10s]:
```

脚本、管道、CI 等非交互环境不会提示，直接按默认分支克隆，不会阻塞等待输入。环境变量 `GIT_RELAY_BRANCH` 仍可作为单次运行的默认值。

要重新克隆到已有目录，显式指定 `--force`。实际克隆开始前，已有目标目录及其内容会被删除。加上 `--dry-run` 可以预览操作。

```bash
git-relay clone --force https://github.com/example/project.git project
```

`[clone]` 里的 `branch` 配置项已废弃：它会作为全局默认给每次 clone 都加上 `--branch`，遇到默认分支不同的仓库会直接失败（`Remote branch X not found in upstream origin`）。旧配置里残留的 `branch` 会被忽略并打印警告，克隆行为不受影响。

只查看远端命令，不执行：

```bash
./script/git-relay clone --dry-run \
  https://github.com/example/project.git
```

## 命令历史（history）

每次运行 `git-relay` 都会把命令追加到历史文件，`history` 子命令用来回看最近执行过的命令：

```bash
git-relay history            # 默认最多显示最近 20 条
git-relay history 50         # 最近 50 条
git-relay history -n 100     # 最多显示最近 100 条，也可用 --limit 100
git-relay history --details  # 查看对齐的统计表，也可用 --detail
git-relay history --all      # 全部（等价 -n 0）
git-relay history --path     # 只打印历史文件位置
git-relay history --clear    # 清空历史
```

默认每行只显示一条命令，最近完成的排在最前。`--detail` 和 `--details` 显示带表头的表格。`Downloaded` 和 `Returned` 两列显示大小和平均速度，有上传数据时显示 `Uploaded`。

```text
Time                 Downloaded           Returned             Command
2026-11-25 21:48:05  -                    -                    git-relay config
2026-11-25 21:47:41  9.0 MiB @ 3.0 MiB/s  8.0 MiB @ 4.0 MiB/s  git-relay clone https://github.com/ceph/ceph.git
```

默认位置：`$XDG_STATE_HOME/git-relay/history`，未设置时为 `~/.local/state/git-relay/history`；Windows 下为 `%LOCALAPPDATA%\git-relay\history`。可用环境变量 `GIT_RELAY_HISTORY=/path/to/file` 指定其他位置（例如放进项目目录方便排查）。

说明：

- 记录的是命令行参数；带空格的参数以 shell 引号形式保存，可直接复制重跑。历史文件按 `0600` 创建，避免 URL 里的 token 被其他用户读到。
- `history`、`traffic` 和 `gui` 自身不计入历史。时间戳在命令结束时写入，格式为 `YYYY-MM-DD HH:MM:SS`。
- 下载速度按收到的上游 Git pack 字节除以中转机的 Git 下载命令耗时计算。回传速度按本机收到的内容字节除以首批数据到接收结束的时间计算。同一命令的重试和多段传输合并统计。旧记录保留原样，速度缺失时显示 `n/a`。
- 写入失败（只读家目录、磁盘满）会静默跳过，不影响主命令。
- 文件超过 1000 条时自动裁剪为最近 500 条。

## 中转流量统计

在 Windows 打开 **Options → Traffic**，或在命令行运行 `git-relay traffic`，查看当前用户按中转地址累计的字节数。切换 IP 后，新旧地址会分别显示。

显示时会自动选择合适的二进制单位，例如 KiB、MiB、GiB。历史记录的平均速度使用对应的每秒单位。

可用 `git-relay traffic --month current` 看本月，或用 `--from` 和 `--to` 指定日期范围。`--by-repo` 按仓库拆分，`--csv` 导出原始字节数。Windows 的 **Traffic** 页也可选择日期、查看本月额度及导出 CSV。更多用法见[中转可靠性与运维功能设计](中转可靠性与运维功能设计.md)和[中转缓存、续传与批量操作设计](relay-operations-design.md)。

设置 **Monthly budget** 时，可以选择 B、KiB、MiB、GiB 或 TiB，再输入数值。保存时换算为 `traffic_budget_bytes`，填 `0` 可关闭额度提醒。

- **Downloaded** 统计中转主机从上游 Git 仓库收到的 pack 字节，适用于中转克隆、拉取更新和子模块下载。
- **Returned** 统计本机通过 SSH 从中转主机收到的压缩归档和 bundle 字节。

统计从使用此版本后开始，每次传输结束时写入本机。它统计的是内容字节，云服务账单中的协议开销、其他程序的流量和其他客户端的流量需在服务商控制台查看。默认文件为 Windows 的 `%LOCALAPPDATA%\git-relay\traffic.sqlite3` 或 Linux 的 `$XDG_STATE_HOME/git-relay/traffic.sqlite3`（未设置时在 `~/.local/state` 下）。可用 `GIT_RELAY_TRAFFIC` 指定其他文件。

## 同步已有仓库（fetch / pull / push）

对本地已有仓库执行网络操作，默认经中转主机访问外网：

```bash
./script/git-relay fetch ceph            # 只更新远端跟踪分支和标签
./script/git-relay pull ceph             # fetch 后对当前分支做 fast-forward
./script/git-relay pull ceph --branch main
./script/git-relay push ceph             # 推送当前分支
./script/git-relay push ceph --branch main --remote origin
```

- `--mode relay`：远端主机维护裸仓库镜像（默认缓存 `~/.cache/git-relay`），fetch 时把新对象打包回传；push 时把本机对象上传给远端，再由远端推送到 origin。
- `--mode direct`：直接用本机 `git` 执行，中转只用于 clone。
- 不传 `--mode` 时使用配置 `[git].mode`（默认 `relay`），`GIT_RELAY_GIT_MODE` 可覆盖。
- `pull` 只做 fast-forward，分支已分叉时会报错，请手动 merge/rebase。
- relay 模式 push 要求远端主机对该仓库具备推送凭据（SSH key、HTTPS token 等）；凭据错误会原样打印远端 git 的输出。

配置文件中的默认值：

```toml
[git]
mode = "relay"            # relay / direct
remote = "origin"         # 本地 git 远程名
# cache_dir = ""          # 远端镜像缓存目录（默认 ~/.cache/git-relay）
repo_dir = "D:/work/ceph" # 默认执行同步命令的本地仓库，Linux 也可填写 /home/you/ceph
```

`git-relay fetch`、`git-relay pull` 和 `git-relay push` 省略目标时使用 `repo_dir`。相对路径以配置文件所在目录为基准。显式指定目标（例如 `git-relay pull .`）会优先使用该目标。留空时，命令行使用当前目录，Windows 图形界面沿用当前会话的仓库。

Windows 命令行：

```bat
script\git-relay.cmd check
script\git-relay.cmd clone --depth 1 https://github.com/ceph/ceph.git ceph
script\git-relay.cmd submodules ceph
```

需要命令行版本时，加 `-WithCli` 构建（`.\script\build-exe.ps1 -WithCli`），然后：

```bat
dist\git-relay-cli.exe check
dist\git-relay-cli.exe clone --depth 1 https://github.com/ceph/ceph.git ceph
dist\git-relay-cli.exe submodules ceph
```

直接调用 Python 源码：

```bash
python3 src/git_relay.py check
```

## 进度输出

命令行和 GUI 使用相同的进度统计，示例：

```text
[git-relay] clone: Receiving objects 45% (1234/2741) 12.3 MiB | 5.6 MiB/s
[git-relay] transfer 18.4 MiB (9.2 MiB/s)
[git-relay] transfer complete: 45.2 MiB in 8.3s (5.45 MiB/s)
[git-relay] remote repository size: 117.7 MiB (cloned in 12s, 9.81 MiB/s)
[git-relay] local repository size: 210.4 MiB
```

- 远端 clone 阶段显示对象接收进度、已接收大小和远端下载速度。
- 回传阶段显示已传输大小和实时速度，结束时输出总量、耗时和平均速度。
- 完成后输出远端仓库大小和本地项目大小。
- 刷新频率由令牌桶算法控制（默认每秒 4 次，容量 2），终端中原地刷新一行，GUI 和重定向输出中逐行追加，避免刷屏。
- 小仓库可能在 1 秒内完成，此时只会看到最终统计结果。

## 配置优先级

命令行模式：

```text
命令行参数 > 环境变量 > TOML 配置文件 > 内置默认值（端口、后端、下载目录等）
```

图形界面以输入框内容为准；启动时用配置文件和环境变量预填。本地目录留空时，使用配置中的 `download_dir`；未配置则默认为 `/root`。

默认配置文件位置：

- Linux 命令行（源码运行和打包运行）：`/etc/git-relay/git-relay.toml`
- Windows 图形界面：`%APPDATA%\git-relay\git-relay.toml`；若旧的 `\etc\git-relay\git-relay.toml` 已存在则继续沿用

可以用 `-c/--config` 指定其他路径。

常用环境变量：

| 变量 | 说明 |
| --- | --- |
| `GIT_RELAY_HOST` | 远端主机 |
| `GIT_RELAY_USER` | SSH 用户 |
| `GIT_RELAY_PORT` | SSH 端口 |
| `GIT_RELAY_PASSWORD` | SSH 密码 |
| `GIT_RELAY_KEY` | SSH 私钥路径 |
| `GIT_RELAY_SSH_BACKEND` | `auto` / `openssh` / `paramiko` |
| `GIT_RELAY_DEPTH` | 默认浅克隆深度 |
| `GIT_RELAY_BRANCH` | 默认克隆分支 |
| `GIT_RELAY_JOBS` | 子模块并发数 |
| `GIT_RELAY_REMOTE_GIT` | 远端 `git` 可执行文件 |
| `GIT_RELAY_DOWNLOAD_DIR` | 默认下载目录 |
| `GIT_RELAY_GIT_MODE` | 同步方式 `relay` / `direct` |
| `GIT_RELAY_GIT_REMOTE` | 本地 git 远程名 |
| `GIT_RELAY_GIT_CACHE_DIR` | 远端镜像缓存目录 |
| `GIT_RELAY_GIT_REPO_DIR` | 省略目标时用于 fetch / pull / push 的本地仓库 |

## 退出码

- `0`：成功
- `1`：配置、SSH、clone、解压或 checkout 失败
- `2`：Linux 下未提供子命令（会打印帮助）
- `130`：用户按 Ctrl+C 中断
