# src

`src/git_relay/` 是项目的唯一包，所有模块平铺在包内，不再按 Linux / Windows 分子目录。

```text
src/
└── git_relay/
    ├── __init__.py              版本号（__version__，打包时从这里读取）
    ├── relay_common.py          常量、配置加载与渲染、本地 git/解压辅助、日志与进度条
    ├── relay_ssh.py             SSH 后端（系统 ssh / paramiko）、进度转发、速度统计
    ├── relay_ops.py             远端命令构建，clone / submodule / fetch / pull / push / check
    ├── toml_parse.py            TOML 读取，标准库 tomllib，缺失时退回 tomli
    ├── git_relay.py             命令行入口：参数解析、子命令分发
    ├── relay_history.py         history 子命令的落盘记录
    ├── git_relay_gui.py         Tk 终端窗口
    └── git_relay_gui_launcher.py 无控制台入口；启动失败写日志并弹框
```

## 模块

| 文件 | 职责 |
| --- | --- |
| `relay_common.py` | 常量、配置加载与渲染、本地 git/解压辅助、日志与进度条 |
| `relay_ssh.py` | SSH 后端（系统 ssh / paramiko）、stderr 进度转发、上下行速度统计 |
| `relay_ops.py` | 远端命令构建，clone / submodule / fetch / pull / push / check |
| `toml_parse.py` | TOML 读取，标准库 `tomllib`，缺失时退回 `tomli` |
| `git_relay.py` | 命令行入口：参数解析、子命令分发（`clone` / `submodules` / `fetch` / `pull` / `push` / `check` / `history` / `config` / `gui`） |
| `relay_history.py` | `history` 子命令的落盘记录 |
| `git_relay_gui.py` | Tk 终端窗口：右键 Options、内置命令、其余输入交本机 Git Bash |
| `git_relay_gui_launcher.py` | 无控制台入口；启动失败写 `git-relay-error.log` 并弹框 |

## 怎么跑

源码运行时，入口脚本会把 `src/` 自己插进 `sys.path`：

```bash
# Linux / 任意有 Python 3.9+ 的地方
python3 src/git_relay/git_relay.py --version
./script/git-relay check

# Windows（源码运行图形界面）
python src\git_relay\git_relay_gui_launcher.py
```

打包同理，PyInstaller 的 `pathex` 指向 `src/` 即可（见 `packaging/*.spec`）。

安装后也可以直接用命令（`pyproject.toml` 里注册了入口）：

```bash
pip install .
git-relay check
git-relay-gui          # Windows，或带桌面的 Linux
```

## 改动时注意

- 共用逻辑放 `relay_common.py` / `relay_ssh.py` / `relay_ops.py`，命令行和 GUI 只做参数翻译和界面。
- `git_relay_gui.py` 依赖 tkinter，只在 `git_relay.py` 的 `gui` 分支里延迟导入，Linux 命令行不会加载图形库。
- 模块之间用绝对包名导入（`from git_relay.relay_ops import clone`），不要用相对路径或裸模块名，打包时才能正常解析。
- 版本号只维护 `git_relay/__init__.py` 里的 `__version__`，`pyproject.toml` 会自动读取。
- 面向用户的字符串是中文；注释和 docstring 用英文，和现有代码保持一致。
