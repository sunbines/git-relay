"""Interface language for the Windows GUI.

The installer asks which language to use, so that choice has to reach the
running app. Inno Setup writes ``git-relay.language`` (``zh`` or ``en``) next
to the installed ``git-relay.exe``; this module reads it and returns the
Chinese text for an English source string.

English is the source language: :func:`tr` returns the string unchanged in
English mode and for anything that has no translation yet, so the English
interface needs no second table and never drifts from the code.

Resolution order: ``GIT_RELAY_LANG`` (handy for the portable exe and for
tests), then the file written by the installer, then English.
"""

from __future__ import annotations

import calendar
import os
import sys
from pathlib import Path

LANGUAGE_FILE = "git-relay.language"
ENGLISH = "en"
CHINESE = "zh"
DEFAULT_LANGUAGE = ENGLISH

# English source text -> Chinese. Keys are the exact strings the interface
# passes to tr(); anything missing simply stays English.
_ZH = {
    # ---- Window and context menu ----
    "Options...": "选项…",
    "Test connection": "测试连接",
    "Fetch": "获取",
    "Pull": "拉取",
    "Push": "推送",
    "Copy": "复制",
    "Cancel task": "取消任务",
    "Paste": "粘贴",
    "Clear": "清屏",
    "Exit": "退出",
    "Ctrl+O: Options  ·  Title bar right-click: Menu":
        "Ctrl+O：选项  ·  右键标题栏：菜单",
    # ---- Status bar ----
    "ready": "就绪",
    "failed": "失败",
    "cancelled": "已取消",
    "interrupted": "已中断",
    "nothing to copy": "没有可复制的内容",
    "cancelling task…": "正在取消任务…",
    "task running · Ctrl+C to interrupt": "任务运行中 · Ctrl+C 中断",
    "task still running; close again to force exit":
        "任务仍在运行；再次关闭将强制退出",
    "{name} running...": "{name} 运行中…",
    "clone done: {dest}": "克隆完成：{dest}",
    "submodules done: {dest}": "子模块完成：{dest}",
    "{action} done: {dest}": "{action} 完成：{dest}",
    "{command} done": "{command} 完成",
    "batch fetch done": "批量 fetch 完成",
    "branches loaded": "分支列表已加载",
    "List branches": "列出分支",
    "copied {count} chars": "已复制 {count} 个字符",
    "running {seconds}s  ·  {command}": "运行中 {seconds} 秒  ·  {command}",
    "shell: {command}": "执行：{command}",
    "loaded {path}": "已加载 {path}",
    "settings saved; password stored encrypted for this user":
        "设置已保存；密码已为当前用户加密存储",
    "settings saved; password not stored": "设置已保存；密码未存储",
    "settings saved; the password is not written to disk":
        "设置已保存；密码不会写入磁盘",
    # ---- Result popups ----
    "{name} failed": "{name} 失败",
    "{name} succeeded": "{name} 成功",
    "Task finished": "任务完成",
    "Test connection failed": "测试连接失败",
    "Invalid settings: {error}": "设置无效：{error}",
    "connection check passed": "连接检查通过",
    "Connected to {target}": "已连接到 {target}",
    # ---- Branch picker ----
    "Choose branch": "选择分支",
    "(Default branch)": "（默认分支）",
    "Clone": "克隆",
    # ---- Options dialog ----
    "git-relay Options": "git-relay 选项",
    "Connection": "连接",
    "Directories": "目录",
    "Appearance": "外观",
    "Text": "文本",
    "Window": "窗口",
    "Traffic": "流量",
    "Profiles": "配置集",
    "Repositories": "仓库",
    "About...": "关于…",
    "Save": "保存",
    "Cancel": "取消",
    "Apply": "应用",
    "Save applies and closes    ·    Apply applies without closing"
    "    ·    Cancel discards your changes":
        "保存：应用并关闭    ·    应用：应用但不关闭    ·    取消：放弃更改",
    # Connection page
    "Remote": "远端主机",
    "Host": "主机",
    "Port": "端口",
    "User": "用户",
    "Password": "密码",
    "Show password": "显示密码",
    "Private key": "私钥",
    "Browse...": "浏览…",
    "Backend": "后端",
    "Password login: prefer paramiko. Key login: auto or openssh.\n"
    "Saved passwords are encrypted for your Windows user.":
        "密码登录：建议使用 paramiko；密钥登录：auto 或 openssh。\n"
        "保存的密码会为当前 Windows 用户加密存储。",
    "Download directory": "下载目录",
    "Directory": "目录",
    "Without a target directory, git-relay clone downloads to\n"
    "<download directory>/<repository name>; empty means the current directory":
        "未指定目标目录时，git-relay clone 会下载到\n"
        "<下载目录>/<仓库名>；留空表示当前目录",
    "Delete existing destination before cloning": "克隆前删除已存在的目标目录",
    "Reuse remote clone cache": "复用远端克隆缓存",
    "Resume interrupted clone transfers": "断点续传中断的克隆",
    "Sync repository": "同步仓库",
    "Default local repository for fetch, pull and push.\n"
    "Leave empty to use the current session's repository.":
        "fetch、pull、push 默认使用的本地仓库。\n"
        "留空则使用当前会话所在的仓库。",
    # Appearance page
    "Terminal theme": "终端主题",
    "Theme": "主题",
    "Popular palettes: One Dark, Dracula, Nord, Solarized, Gruvbox, Monokai, "
    "Tokyo Night and GitHub Light.\n"
    "Terminal background, text, status bar and scrollbars change together.":
        "内置主流配色：One Dark、Dracula、Nord、Solarized、Gruvbox、Monokai、"
        "Tokyo Night 和 GitHub Light。\n"
        "终端背景、文字、状态栏和滚动条会一起切换。",
    "Mintty Classic": "Mintty 经典",
    "Solarized Dark": "Solarized 深色",
    "Solarized Light": "Solarized 浅色",
    "Gruvbox Dark": "Gruvbox 深色",
    "GitHub Light": "GitHub 浅色",
    "Prompt color": "提示符颜色",
    "Overrides the prompt colour of the selected theme.\n"
    "Affects the prompt line, its echo lines and the caret.":
        "单独覆盖当前主题的提示符颜色。\n"
        "影响提示符行、回显行和光标。",
    "Changes the prompt line, its echo lines and the caret.\n"
    "The rest of the terminal keeps the mintty colours.":
        "修改提示符行、回显行和光标的颜色。\n"
        "终端其余部分保持 mintty 配色。",
    "Mouse": "鼠标",
    "Right-click to copy or paste": "右键复制或粘贴",
    "Copies the selection or pastes at the cursor.\n"
    "Right-click the title bar or use Shift+right-click for the menu.":
        "复制选中内容，或在光标处粘贴。\n"
        "右键标题栏或 Shift+右键可打开菜单。",
    "Green": "绿色",
    "Cyan": "青色",
    "Amber": "琥珀色",
    "Yellow": "黄色",
    "White": "白色",
    "Magenta": "品红",
    "Blue": "蓝色",
    "Red": "红色",
    "Custom...": "自定义…",
    # Text page
    "Font": "字体",
    "Size": "大小",
    "Applies to the log, the prompt line and the status bar.\n"
    "Changes are live; Save or Apply keeps them.":
        "作用于日志、提示符行和状态栏。\n"
        "更改实时生效；点“保存”或“应用”写入配置。",
    # Window page
    "Terminal size": "终端尺寸",
    "Columns": "列",
    "Rows": "行",
    "Columns and rows are counted in characters.\n"
    "0 x 0 means the default window ({width} x {height}).":
        "列数和行数按字符计算。\n"
        "0 x 0 表示默认窗口（{width} x {height}）。",
    "Transparency": "透明度",
    "Opacity": "不透明度",
    # Traffic page
    "Period": "时间段",
    "Range": "范围",
    "Dates": "日期",
    "All time": "全部时间",
    "This month": "本月",
    "Last month": "上月",
    "Custom": "自定义",
    "From": "起",
    "To": "止",
    "Select date…": "选择日期…",
    "Monthly budget": "每月额度",
    "Relay traffic": "中转流量",
    "Group by repository": "按仓库分组",
    "Export CSV…": "导出 CSV…",
    "Refresh": "刷新",
    "Relay host": "中转主机",
    "Repository": "仓库",
    "Downloaded": "已下载",
    "Returned": "已回传",
    "Uploaded": "已上传",
    "Downloaded: upstream Git packs received by the relay.\n"
    "Returned: archives and bundles received from the relay.\n"
    "Uploaded: push bundles sent to the relay.":
        "已下载：中转主机收到的上游 Git 包。\n"
        "已回传：从主机收到的归档和 bundle。\n"
        "已上传：发送到中转主机的 push bundle。",
    "No relay traffic recorded yet.": "暂无中转流量记录。",
    "(unknown)": "（未知）",
    "This month on {host}: {used} / {budget}":
        "本月 {host}：{used} / {budget}",
    "Set a relay host to view monthly usage.": "设置中转主机后可查看本月用量。",
    "Monthly budget disabled": "未启用每月额度",
    "Enter a non-negative monthly budget.": "请输入非负的每月额度。",
    "Choose a unit for the monthly budget.": "请选择每月额度的单位。",
    "The monthly budget must equal a whole number of bytes.":
        "每月额度必须是整数个字节。",
    # Date picker
    "Choose date": "选择日期",
    "Start date": "开始日期",
    "End date": "结束日期",
    "Clear date": "清除日期",
    "Today": "今天",
    # Profiles page
    "Relay profiles": "中转配置集",
    "Load": "加载",
    "Save as…": "另存为…",
    "Save the current Options as a named profile, then select it here.\n"
    "Passwords are entered again or supplied by the environment.":
        "把当前选项保存为具名配置集，然后在这里选择它。\n"
        "密码需要重新输入，或由环境变量提供。",
    "(Main config)": "（主配置）",
    "Save relay profile": "保存中转配置集",
    "Profile name": "配置集名称",
    "Wait for the current command before switching profiles.":
        "请等当前命令结束后再切换配置集。",
    "Loaded {path}": "已加载 {path}",
    "That profile already exists. Load it and use Apply to update it.":
        "该配置集已存在。请加载它，再用“应用”更新。",
    # Repositories page
    "Batch fetch": "批量 fetch",
    "Add folder…": "添加文件夹…",
    "Fetch all": "全部 fetch",
    "One local repository per line.": "每行一个本地仓库。",
    "Batch fetch could not start. Check the terminal message.":
        "无法开始批量 fetch，请查看终端提示。",
    # File and colour dialogs
    "Choose a repository": "选择仓库",
    "Select SSH private key": "选择 SSH 私钥",
    "Select download directory": "选择下载目录",
    "Select default sync repository": "选择默认同步仓库",
    "CSV files": "CSV 文件",
    # Saving
    "Save failed: {error}": "保存失败：{error}",
    "Saved to {path}": "已保存到 {path}",
    "Saved to {path} (password encrypted for this Windows user)":
        "已保存到 {path}（密码已为当前 Windows 用户加密）",
    "Saved to {path}, but the password could not be stored":
        "已保存到 {path}，但密码未能存储",
    # About
    "About git-relay": "关于 git-relay",
    "I see": "知道了",
    "License: not declared yet, see the project page.":
        "许可协议：尚未声明，见项目主页。",
    "Icon: Git logo by Jason Long, CC BY 3.0.":
        "图标：Jason Long 绘制的 Git 标志，CC BY 3.0。",
    "There is no warranty, to the extent permitted by law.":
        "在法律允许的范围内，本软件不提供任何担保。",
    "Please report bugs or request enhancements through the issue":
        "请通过问题跟踪器反馈缺陷或提出改进建议，",
    "tracker on the git-relay project page located at":
        "该项目跟踪器位于 git-relay 项目主页：",
}

_ZH_MONTHS = tuple(f"{month}月" for month in range(1, 13))
_ZH_WEEKDAYS = ("一", "二", "三", "四", "五", "六", "日")

_current = DEFAULT_LANGUAGE
_resolved = False


def _normalize(value: object) -> str:
    """Map anything that names a language onto ``zh`` or ``en`` (empty = unknown)."""
    text = str(value or "").strip().lower().replace("_", "-")
    if not text:
        return ""
    if text.startswith("zh") or text in ("cn", "chinese", "chinesesimplified", "hans"):
        return CHINESE
    if text.startswith("en") or text == "english":
        return ENGLISH
    return ""


def language_file() -> Path:
    """Return the file the installer writes next to the executable."""
    if getattr(sys, "frozen", False):
        base = Path(sys.executable).resolve().parent
    else:
        # Running from a checkout: look next to the repository root.
        base = Path(__file__).resolve().parent.parent
    return base / LANGUAGE_FILE


def detect_language() -> str:
    """Resolve the interface language: environment, installer file, then English."""
    chosen = _normalize(os.environ.get("GIT_RELAY_LANG", ""))
    if chosen:
        return chosen
    try:
        chosen = _normalize(language_file().read_text(encoding="utf-8", errors="replace"))
    except OSError:
        chosen = ""
    return chosen or DEFAULT_LANGUAGE


def current_language() -> str:
    """Return the language in use, resolving it once on first use."""
    global _current, _resolved
    if not _resolved:
        _current = detect_language()
        _resolved = True
    return _current


def set_language(code: object) -> str:
    """Force a language for this process; an unknown code falls back to English."""
    global _current, _resolved
    _current = _normalize(code) or DEFAULT_LANGUAGE
    _resolved = True
    return _current


def is_chinese() -> bool:
    """True when the interface should be shown in Chinese."""
    return current_language() == CHINESE


def tr(text: str) -> str:
    """Translate an English interface string, leaving untranslated text as is."""
    if current_language() != CHINESE:
        return text
    return _ZH.get(text, text)


def month_name(month: int) -> str:
    """Name of a month (1-12) in the interface language."""
    if is_chinese():
        return _ZH_MONTHS[month - 1]
    return calendar.month_name[month]


def weekday_abbr(index: int) -> str:
    """Short weekday name for a Monday-based index (0 = Monday)."""
    if is_chinese():
        return _ZH_WEEKDAYS[index % 7]
    return calendar.day_abbr[index % 7]


def translations() -> dict[str, str]:
    """Return the Chinese table, for checks that every key is really used."""
    return dict(_ZH)
