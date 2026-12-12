# src

所有 Python 模块直接放在 `src/` 下，没有包目录；模块之间用裸模块名互相导入（`from relay_ops import clone`）。

```text
src/
├── relay_common.py          常量、配置加载与渲染、本地 git/解压辅助、日志与进度条
├── relay_ssh.py             SSH 后端（系统 ssh / paramiko）、进度转发、速度统计
├── relay_ops.py             远端命令构建，clone / submodule / fetch / pull / push / check
├── toml_parse.py            TOML 读取，标准库 tomllib，缺失时退回 tomli
├── git_relay.py             命令行入口：参数解析、子命令分发
├── relay_history.py         history 子命令的落盘记录
├── git_relay_gui.py         Tk 终端窗口：主窗口、命令执行、后台任务
├── git_relay_gui_common.py  界面公共层：配色/字体、控件工厂、配置读写、About 与弹窗
├── git_relay_gui_options.py Options 对话框：四个设置页与保存
└── git_relay_gui_launcher.py 无控制台入口；启动失败写日志并弹框
```

## 模块

| 文件 | 职责 |
| --- | --- |
| `relay_common.py` | 常量、版本号、配置加载与渲染、本地 git/解压辅助、日志与进度条 |
| `relay_ssh.py` | SSH 后端（系统 ssh / paramiko）、stderr 进度转发、上下行速度统计 |
| `relay_ops.py` | 远端命令构建，clone / submodule / fetch / pull / push / check |
| `toml_parse.py` | TOML 读取，标准库 `tomllib`，缺失时退回 `tomli` |
| `git_relay.py` | 命令行入口：参数解析、子命令分发（`clone` / `submodules` / `fetch` / `pull` / `push` / `check` / `history` / `config` / `gui`） |
| `relay_history.py` | `history` 子命令的落盘记录 |
| `git_relay_gui.py` | Tk 终端窗口：右键菜单、内置命令、其余输入交本机 Git Bash |
| `git_relay_gui_common.py` | 界面公共层：配色、控件工厂、配置读写、About 与提示弹窗 |
| `git_relay_gui_options.py` | Options 对话框：页面导航、Connection/Appearance/Text/Window 四页与保存 |
| `git_relay_gui_launcher.py` | 无控制台入口；启动失败写 `git-relay-error.log` 并弹框 |

## 怎么跑

直接运行 `src/` 下的入口文件即可，Python 会把脚本所在目录加入 `sys.path`，裸模块导入无需额外设置：

```bash
# Linux / 任意有 Python 3.9+ 的地方
python3 src/git_relay.py --version
./script/git-relay check

# Windows（源码运行图形界面）
python src\git_relay_gui_launcher.py
```

打包时 PyInstaller 的 `pathex` 指向 `src/`（见 `packaging/*.spec`）。

安装后也可以直接用命令（`pyproject.toml` 里注册了入口）：

```bash
pip install .
git-relay check
git-relay-gui          # Windows，或带桌面的 Linux
```

## 改动时注意

- 共用逻辑放 `relay_common.py` / `relay_ssh.py` / `relay_ops.py`，命令行和 GUI 只做参数翻译和界面。
- 模块之间用裸模块名导入（`from relay_ops import clone`），不要用相对导入；这套代码没有包边界。
- `git_relay_gui.py` 依赖 tkinter，只在 `git_relay.py` 的 `gui` 分支里延迟导入，Linux 命令行不会加载图形库。
- 版本号只维护 `relay_common.py` 里的 `VERSION`，`pyproject.toml` 会自动读取。
- pip 安装后这些模块会直接装进 site-packages 根目录（`git_relay`、`relay_common` 等），属于顶层模块，命名较通用；如果以后要长期发布到 PyPI，建议再收回到一个包目录里。
- 终端输出、状态栏、帮助、提示/弹窗信息以及 Options、About 窗口一律用英文；注释和 docstring 用英文，和现有代码保持一致。
