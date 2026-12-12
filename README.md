# git-relay

通过 SSH 让一台能访问 GitHub 或 GitLab 的 Linux 主机执行克隆，再把仓库流式传回本地。适合本机直连 Git 仓库较慢的场景。

支持 Windows 11 图形界面和 Linux 命令行，也支持浅克隆、指定分支、子模块，以及对已有仓库执行 `fetch`、`pull` 和 `push`。

## 快速开始

先准备一台可通过 SSH 登录的 Linux 主机。主机需安装 Git，并能访问目标仓库。

### Windows 11

1. 安装 Git for Windows。从 [Releases](https://github.com/sunbines/git-relay/releases) 获取 Windows 安装包，安装后打开 git-relay。
2. 按 **Ctrl+O**，在 **Connection** 填写主机、用户名和密码或私钥。点 **Test connection** 检查连接，再点 **Save**。
3. 在 git-relay 窗口运行以下命令。分支提示会倒数 10 秒，按回车或等待倒计时结束即可使用默认分支。

```text
git-relay clone --depth 1 https://github.com/sunbines/git-relay.git demo
```

使用 `git-relay clone` 走中转。窗口里的 `git clone` 会交给本机 Git 处理。

### Linux

在本机准备 Python 3.9+、Git 和 SSH 客户端，然后安装 git-relay。

```bash
git clone https://github.com/sunbines/git-relay.git
cd git-relay
./setup-git-relay.sh
sudoedit /etc/git-relay/git-relay.toml
```

在 `[remote]` 中填写 `host` 和 `user`，按需设置端口和 SSH 私钥。使用密码登录时，可通过 `GIT_RELAY_PASSWORD` 提供密码。

```bash
git-relay check
git-relay clone --depth 1 https://github.com/sunbines/git-relay.git demo
```

## 文档

- [安装与卸载](docs/install.md)
- [Windows 界面、命令与配置](docs/usage.md)
- [工作原理](docs/architecture.md)
- [中转缓存、续传与批量操作设计](docs/relay-operations-design.md)
- [中转可靠性与运维功能设计](docs/中转可靠性与运维功能设计.md)
- [Windows 构建与打包](docs/build.md)
- [故障排查](docs/troubleshooting.md)

## 图标署名

图标中的 Git 标志由 Jason Long 设计，按 [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/) 授权。[Git 官方标志](https://git-scm.com/community/logos)
