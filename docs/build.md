# 构建与打包

## Linux 安装包

在仓库根目录运行 `python3 -m unittest discover -s test -v` 可执行单元测试。RPM 构建也会执行这套测试。

### openEuler、Fedora 和其他 RPM 系发行版

需要 Python 3.9+、`rpm-build` 和 `gzip`。在 Linux 上运行：

```bash
sh script/build-rpm.sh
sudo dnf install ./dist/git-relay-1.5-1.noarch.rpm
man git-relay
```

脚本在 `dist/` 生成 `noarch` 安装包和源码 RPM。也可以传入输出目录。安装包包含 CLI、英文手册和默认配置，RPM 升级保留已修改的配置。[RPM spec 参考](https://rpm.org/docs/latest/manual/spec.html)

### Ubuntu 和 Debian

需要 Python 3.9+、`dpkg-deb` 和 `gzip`。在 Ubuntu 或 Debian 上运行：

```bash
sh script/build-deb.sh
sudo apt install ./dist/git-relay_1.5-1_all.deb
man git-relay
```

脚本生成 `all` 架构的 DEB 安装包。包管理器负责依赖，目标机需要可用的软件源或已有相关依赖。已修改的 `/etc/git-relay/git-relay.toml` 由包管理器保留。[dpkg-deb 参考](https://manpages.debian.org/trixie/dpkg/dpkg-deb.1.en.html)

源码安装脚本也会安装手册。还可以在仓库中直接运行 `man -l man/git-relay.1`。

## Windows 构建依赖

构建 Windows exe 需要：

- Windows 11
- Python 3.11+
- PowerShell
- 网络（首次安装 PyInstaller 和 Paramiko）
- Inno Setup 6（只有生成安装包时需要）

PyInstaller 不能跨平台打包，请在 Windows 上执行。构建脚本会在仓库根目录创建独立的 `.build-venv`，不会污染系统 Python。

Inno Setup 用 winget 即可安装（只装给当前用户，不需要管理员）：

```powershell
winget install --id JRSoftware.InnoSetup --scope user
```

脚本会依次在 `%LOCALAPPDATA%\Programs\Inno Setup 6`、`Program Files` 和 `PATH` 里找编译器，也可以用环境变量 `INNO_SETUP` 指定目录。

## 构建

在仓库根目录执行：

```powershell
.\script\build-exe.ps1
```

也可以在 `script` 目录中双击或执行：

```bat
build-exe.cmd
```

默认会把 Paramiko 一起打包，密码登录无需另外安装 SSH 客户端。只用 SSH 密钥时可以减小体积：

```powershell
.\script\build-exe.ps1 -NoParamiko
```

构建脚本会自动定位仓库根目录，因此从其他目录调用也可以。

## 产物

```text
dist\
  git-relay.exe          图形界面（无控制台）
  git-relay.toml.example
  README.md
```

`git-relay.exe` 使用 GUI 子系统构建，双击不会弹出 PowerShell 或控制台。要发给别人的话，用下面的安装包，而不是这个裸 exe。加 `-Setup` 时 `dist\` 里还会多出 `git-relay-setup-<版本号>.exe`。

默认只构建图形界面。需要命令行版本时加 `-WithCli`，会额外生成下面两个文件（不想要时再按默认方式构建即可清除）：

```powershell
.\script\build-exe.ps1 -WithCli
```

```text
dist\
  git-relay-cli.exe      命令行版本
  git-relay.cmd          自动选择 GUI/CLI 的入口
```

## 安装包

加 `-Setup` 会在 exe 之后把它封装成安装包：

```powershell
.\script\build-exe.ps1 -Setup
```

`dist\git-relay.exe` 已经是最新的、只需要重新封装时：

```powershell
.\script\build-setup.ps1 -SkipExe
```

产物是 `dist\git-relay-setup-<版本号>.exe`（版本号取自 `src/relay_common.py` 的 `VERSION`），用 Inno Setup 生成，和 Git for Windows 的安装包是同一种：

- 可选简体中文 / 英文向导。
- 安装范围可选“所有用户”或“仅当前用户”，默认仅当前用户，不需要管理员权限，装到 `%LOCALAPPDATA%\Programs\git-relay`。
- 创建开始菜单项和卸载项；桌面快捷方式是可选项，默认不勾。
- 默认勾选任务 `shellmenu`：往资源管理器右键菜单加“Open Git-relay Bash here”（文件夹、文件夹空白处、桌面），终端开在右键的那个目录。“所有用户”装到 `HKLM\Software\Classes\Directory\shell\git-relay`，“仅当前用户”装到 `HKCU` 下的同名位置，卸载时移除。注册的命令行是 `"git-relay.exe" "%V\"`：末尾的反斜杠不能省，否则在驱动器根目录（`%V` = `F:\`）时 Windows 会把 `"F:\"` 里的反斜杠当成转义引号，程序收到的是 `F:"`；普通目录多一个分隔符则无影响。
- 从向导最后一页启动的 git-relay 用普通权限运行（`runasoriginaluser`），即使安装包是提权装的。
- 安装或卸载时如果 git-relay 正在运行，会先请它正常关闭再继续；30 秒内关不掉就提示并中止，不会强杀。
- 卸载不会删除 `%APPDATA%\git-relay\git-relay.toml` 里的配置。

静默安装（脚本或批量部署用）：

```bat
git-relay-setup-1.5.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CURRENTUSER
git-relay-setup-1.5.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /ALLUSERS /TASKS="desktopicon"
```

退出码：`0` 成功；`7` git-relay 正在运行且没能自动关闭；其它非零值含义见 [Inno Setup 文档的 Setup Exit Codes](https://jrsoftware.org/ishelp/index.php?topic=setupexitcodes)。

## 打包配置

PyInstaller 配置放在 `packaging/`：

- `packaging/git-relay-gui.spec`：GUI 版本，`console=False`
- `packaging/git-relay-cli.spec`：命令行版本，`console=True`

两个 spec 都通过 `SPECPATH` 定位仓库根目录，不依赖当前工作目录。

安装包配置也在 `packaging/`：

- `packaging/git-relay.iss`：Inno Setup 脚本。文件名、安装范围、快捷方式、关闭运行中的程序都在这里；程序自身的标识 `AppId` 固定不变，升级靠它识别旧安装。
- `packaging/isl/ChineseSimplified.isl`：简体中文界面文本，取自 Inno Setup 官方仓库的 `Files/Languages/ChineseSimplified.isl`（编译器自带的只有其它语言），末尾追加了本安装包自己的一条提示。

## 注意

- 图形界面保存到 `/etc/git-relay/git-relay.toml`（Windows 下为当前盘符的 `\etc\git-relay\`），且不包含密码；可用 `-c/--config` 指定其他路径。
- Windows 首次使用前，把 `dist\git-relay.toml.example` 复制为 `\etc\git-relay\git-relay.toml`（需要管理员权限），或通过 `git-relay-cli.exe -c 路径` 使用指定配置文件（命令行版需用 `-WithCli` 构建）；图形界面默认使用 `%APPDATA%\git-relay\git-relay.toml`，无需手动复制。
- 本机仍需安装 Git for Windows，用于本地 `git checkout`。
- 单文件 exe 首次启动会解压到临时目录，启动稍慢属正常现象。
- 未签名的 PyInstaller exe 可能触发 Windows Defender 误报，发布时建议做代码签名。
- `dist/`、`build/` 和 `.build-venv/` 已被 `.gitignore` 忽略，不提交到仓库。
