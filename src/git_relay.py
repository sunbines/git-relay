#!/usr/bin/env python3
"""git-relay: clone Git repositories through a remote Linux host.

Linux/terminal client: parses the command line and dispatches subcommands. The
``gui`` subcommand hands off to the Windows interface in
``git_relay_gui``; the shared relay engine lives in the sibling modules.

The remote host accesses the internet and runs git clone; the repository is
packed and streamed back over SSH, then extracted and checked out locally.
Useful when direct access to GitHub from this machine is slow but an
internet-facing host is available.

Examples:
    git-relay gui
    git-relay clone https://github.com/ceph/ceph.git ceph --depth 1
    git-relay clone --recurse-submodules https://github.com/ceph/ceph.git
    git-relay check
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from relay_common import (
    DEFAULT_CONFIG,
    RelayError,
    config_relative_path,
    configure_stdio,
    configured_sync_repo,
    finish_progress_line,
    load_config,
    prompt_branch,
    profile_path,
    profiles_directory,
    render_config,
    resolve_dest,
    version_report,
)
from relay_ops import (
    check,
    clone,
    fetch_all,
    fetch_remote,
    fetch_submodules,
    list_branches,
    manage_cache,
    pull_remote,
    push_remote,
)
import relay_history
import relay_traffic


class VersionAction(argparse.Action):
    """Collect version information only when requested."""

    def __call__(self, parser, namespace, values, option_string=None):
        print(version_report())
        parser.exit()


def _command_usage(parser: argparse.ArgumentParser) -> str:
    """Keep a compact usage line and include aliases argparse omits from it."""
    usage = parser.format_usage().removeprefix("usage: ").rstrip()
    seen = usage.replace("[", " ").replace("]", " ").split()
    aliases = [" / ".join(action.option_strings) for action in parser._actions
               if action.dest != "help" and any(option not in seen for option in action.option_strings)]
    if aliases:
        usage += "\n    aliases: " + ", ".join(aliases)
    return "  " + usage.replace("\n", "\n  ")


def build_parser(command: str = "") -> argparse.ArgumentParser:
    """Build the canonical parser, or select the parser for a known command."""
    parser = argparse.ArgumentParser(
        prog="git-relay",
        description="Clone Git repositories through a remote Linux host "
                    "and transfer them back",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  git-relay gui\n"
            "  git-relay check --repo URL\n"
            "  git-relay config > git-relay.toml\n"
            "  git-relay branches URL\n"
            "  git-relay clone --select-branch --depth 1 URL ceph\n"
            "  git-relay clone --safe-replace --cache --resume URL ceph\n"
            "  git-relay clone --lfs --sparse src --sparse docs URL\n"
            "  git-relay clone --recurse-submodules URL\n"
            "  git-relay submodules ceph\n"
            "  git-relay fetch ceph --branch main\n"
            "  git-relay pull ceph --branch main\n"
            "  git-relay push ceph --mode direct\n"
            f"  git-relay history          (latest {relay_history.DEFAULT_SHOW} entries)\n"
            "  git-relay history -n 100\n"
            "  git-relay history --details\n"
            "  git-relay --profile office fetch-all --dry-run\n"
            "  git-relay traffic --month current --by-repo --csv\n"
            "  git-relay cache prune --older-than 30 --dry-run"
        ))
    parser.add_argument(
        "-c", "--config", default=None,
        help="TOML config file (default: /etc/git-relay/git-relay.toml, "
             "GUI uses %%APPDATA%%\\git-relay\\git-relay.toml on Windows)")
    parser.add_argument("--ssh-backend", choices=["auto", "openssh", "paramiko"],
                        help="SSH implementation (default: auto)")
    parser.add_argument("--verbose", action="store_true",
                        help="show more output")
    parser.add_argument("--version", action=VersionAction, nargs=0,
                        help="show the version, Git revision and runtime information")
    parser.add_argument("--profile", help="use a named TOML profile from the profiles directory")
    sub = parser.add_subparsers(dest="command", required=False)

    # Each subparser stores its command name in ``func``; main() dispatches on
    # that value, so no handler callables need to be registered here.
    p_gui = sub.add_parser("gui", help="open the GUI (requires tkinter)")
    p_gui.set_defaults(func="gui")

    p_check = sub.add_parser(
        "check", help="check local/remote dependencies and SSH connectivity")
    p_check.add_argument("--repo", help="test read access to this upstream Git URL")
    p_check.set_defaults(func="check")

    p_config = sub.add_parser(
        "config", help="print the effective configuration as TOML")
    p_config.set_defaults(func="config")

    p_history = sub.add_parser(
        "history", help="list recently executed git-relay commands, newest first",
        description="List recent commands, newest first. Use --detail to show transfer measurements.")
    p_history.add_argument(
        "--detail", "--details", action="store_true",
        help="show an aligned table with timestamps, transfer sizes and average speeds")
    p_history.add_argument(
        "-n", "--limit", type=int, default=relay_history.DEFAULT_SHOW,
        help=f"entries to show, 0 for all "
             f"(default: {relay_history.DEFAULT_SHOW})")
    p_history.add_argument(
        "--all", action="store_true", help="show every recorded command")
    p_history.add_argument(
        "count", nargs="?", type=int, default=None,
        help="entries to show, same as -n")
    p_history.add_argument(
        "--clear", action="store_true", help="delete the recorded history")
    p_history.add_argument(
        "--path", action="store_true",
        help="print the history file path and exit")
    p_history.set_defaults(func="history")
    traffic = sub.add_parser("traffic", help="show downloaded, returned and uploaded payload bytes")
    traffic.add_argument("--month", help="YYYY-MM, current, or previous")
    traffic.add_argument("--from", dest="start", help="inclusive start date (YYYY-MM-DD)")
    traffic.add_argument("--to", dest="end", help="inclusive end date (YYYY-MM-DD)")
    traffic.add_argument("--by-repo", action="store_true", help="group by relay and repository")
    traffic.add_argument("--csv", action="store_true", help="write CSV to stdout using raw byte counts")
    branches = sub.add_parser("branches", help="list an upstream repository's branches through the relay")
    branches.add_argument("url", help="upstream Git URL")
    cache = sub.add_parser("cache", help="list or prune the relay's cache")
    cache.add_argument("action", choices=("list", "prune"), help="inspect cache entries or remove expired ones")
    cache.add_argument("--older-than", type=int, default=30, metavar="DAYS",
                       help="prune entries older than DAYS (default: %(default)s)")
    cache.add_argument("--dry-run", action="store_true", help="preview pruning without removing entries")
    sub.add_parser("profiles", help="list saved relay profiles")
    batch = sub.add_parser("fetch-all", help="fetch every repository in git.repositories")
    batch.add_argument("--dry-run", action="store_true", help="preview each fetch")

    p_clone = sub.add_parser(
        "clone", help="clone on the remote host and transfer to local")
    p_clone.add_argument("url", help="Git repository URL")
    p_clone.add_argument("dest", nargs="?", help="local destination directory")
    p_clone.add_argument("--depth", type=int,
                         help="shallow clone depth; 0 means full history")
    p_clone.add_argument("--branch", help="clone only the specified branch")
    p_clone.add_argument("--recurse-submodules", action="store_true",
                         help="also fetch submodules")
    p_clone.add_argument("--jobs", type=int, help="submodule concurrency")
    replace_dest = p_clone.add_mutually_exclusive_group()
    replace_dest.add_argument("--force", action="store_true",
                         help="delete the existing destination directory before cloning")
    replace_dest.add_argument("--safe-replace", action="store_true",
                              help="replace an existing destination after checkout succeeds")
    p_clone.add_argument("--lfs", action=argparse.BooleanOptionalAction, default=None,
                         help="fetch Git LFS objects on the relay; requires Git LFS on both hosts")
    p_clone.add_argument("--sparse", metavar="DIR", action="append",
                         help="limit checkout to DIR (repeatable); Git history still transfers")
    p_clone.add_argument("--select-branch", action="store_true",
                         help="list upstream branches before the prompt or open the GUI branch picker")
    p_clone.add_argument("--cache", action=argparse.BooleanOptionalAction, default=None,
                         help="reuse the relay mirror for full-history clones without submodules")
    p_clone.add_argument("--resume", action=argparse.BooleanOptionalAction, default=None,
                         help="retain a verified archive and resume after interruption")
    p_clone.add_argument("--dry-run", action="store_true",
                         help="print the remote command without executing it")
    p_clone.set_defaults(func="clone")

    p_sub = sub.add_parser(
        "submodules",
        help="fetch submodules for an existing local clone via the remote host")
    p_sub.add_argument(
        "dest", nargs="?", default=".",
        help="existing local repository (default: current directory; a "
             "relative name is looked up under clone.download_dir)")
    p_sub.add_argument("--jobs", type=int, help="submodule concurrency")
    p_sub.add_argument("--dry-run", action="store_true",
                       help="print the remote command without executing it")
    p_sub.set_defaults(func="submodules")

    for action, help_text in (
            ("fetch", "fetch updates for an existing local repository"),
            ("pull", "fetch then fast-forward the current branch"),
            ("push", "push a local branch through the remote host")):
        p_sync = sub.add_parser(action, help=help_text)
        p_sync.add_argument(
            "dest", nargs="?",
            help="existing local repository (default: git.repo_dir or the "
                 "current directory; explicit relative names can use clone.download_dir)")
        p_sync.add_argument(
            "--branch", help="fetch only this branch" if action == "fetch"
            else "branch to pull/push (default: current branch)")
        p_sync.add_argument(
            "--remote", help="git remote name (default: git.remote, "
                             "usually origin)")
        p_sync.add_argument("--mode", choices=["relay", "direct"],
                            help="override git.mode for this run")
        p_sync.add_argument("--dry-run", action="store_true",
                            help="print the command without executing it")
        p_sync.set_defaults(func=action)
    if command in sub.choices:
        return sub.choices[command]

    # Use argparse's own usage strings so aliases, choices and new arguments
    # appear at the top level as soon as the matching subparser accepts them.
    parser.epilog += "\n\nOptions per command (git-relay COMMAND --help for details):\n"
    parser.epilog += "\n".join(_command_usage(item) for item in sub.choices.values())
    return parser


def show_history(args) -> int:
    """Handle the history subcommand: print, clear, or locate the log."""
    path = relay_history.history_path()
    if args.path:
        print(path, flush=True)
        return 0
    if args.clear:
        removed = relay_history.clear(path)
        if removed:
            print(f"[git-relay] removed {removed} history entries: {path}",
                  flush=True)
        else:
            print("[git-relay] history is already empty", flush=True)
        return 0
    if args.all:
        limit = 0
    else:
        wanted = args.count if args.count is not None else args.limit
        limit = wanted if wanted and wanted > 0 else 0
    items = relay_history.recent(limit, path, newest_first=True)
    if not items:
        print("[git-relay] no history yet; run a command first", flush=True)
        return 0
    print(relay_history.format_report(items, detail=args.detail), flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    """Parse arguments, dispatch the requested command, and return an exit code."""
    configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command in (None, "gui"):
        if args.command is None and os.name != "nt":
            parser.print_help()
            return 2
        try:
            from git_relay_gui import run_gui
            # Without an explicit -c the GUI picks the per-platform default
            # (%APPDATA% on Windows, /etc/git-relay elsewhere).
            explicit = Path(args.config).expanduser() if args.config else None
            return run_gui(explicit,
                           backend_override=args.ssh_backend,
                           verbose=args.verbose, profile=args.profile)
        except Exception as exc:
            print(f"[git-relay] error: failed to start the GUI: {exc}",
                  file=sys.stderr)
            return 1

    if args.command == "history":
        return show_history(args)
    if args.command == "traffic":
        try:
            bounds = relay_traffic.period(args.month, args.start, args.end)
            if args.csv:
                print(relay_traffic.export_csv(bounds, by_repo=args.by_repo), end="", flush=True)
            else:
                print(relay_traffic.report(bounds, by_repo=args.by_repo), flush=True)
        except (OSError, ValueError) as exc:
            print(f"[git-relay] error: {exc}", file=sys.stderr, flush=True)
            return 1
        return 0

    with relay_history.track(argv if argv is not None else sys.argv[1:]):
        rc = _run_configured_command(args)
        relay_history.set_result({0: "success", 130: "cancelled"}.get(rc, "failed"))
        return rc


def _run_configured_command(args: argparse.Namespace) -> int:
    try:
        config_path = (Path(args.config).expanduser()
                       if args.config else DEFAULT_CONFIG)
        if args.command == "profiles":
            for path in sorted(profiles_directory(config_path).glob("*.toml")):
                print(path.stem)
            return 0
        if args.profile:
            config_path = profile_path(config_path, args.profile)
        remote, options, git = load_config(config_path)
        if args.ssh_backend:
            remote.backend = args.ssh_backend
        if args.command == "branches":
            for branch in list_branches(remote, args.url, args.verbose, options.remote_git):
                print(branch)
            return 0
        if args.command == "cache":
            print(manage_cache(remote, args.verbose, git.cache_dir, args.action, args.older_than, args.dry_run))
            return 0
        if args.command == "clone":
            # CLI flags override the config file only when explicitly given.
            if args.depth is not None:
                options.depth = args.depth
            if args.branch:
                options.branch = args.branch
            elif not args.dry_run:
                if args.select_branch:
                    for branch in list_branches(remote, args.url, args.verbose, options.remote_git):
                        print(branch)
                # No --branch: allow an interactive choice before using the default.
                options.branch = prompt_branch(options.branch)
            if args.lfs is not None:
                options.lfs = args.lfs
            options.sparse = tuple(args.sparse or options.sparse)
            if args.recurse_submodules:
                options.recurse_submodules = True
            if args.jobs is not None:
                options.jobs = args.jobs
            if args.cache is not None:
                options.cache = args.cache
            if args.resume is not None:
                options.resume = args.resume
            if options.depth < 0:
                raise RelayError("depth cannot be negative")
            if options.jobs < 1:
                raise RelayError("jobs must be greater than 0")
            dest = resolve_dest(args.url, args.dest, options)
            clone(args.url, dest, remote, options, args.verbose, args.dry_run,
                  force=args.force, safe_replace=args.safe_replace, cache_dir=git.cache_dir)
            return 0
        if args.command == "fetch-all":
            paths = [config_relative_path(repo, config_path) for repo in git.repositories]
            fetch_all(paths, remote, options, git, verbose=args.verbose, dry_run=args.dry_run)
            return 0
        if args.command == "submodules":
            if args.jobs is not None:
                options.jobs = args.jobs
            if options.jobs < 1:
                raise RelayError("jobs must be greater than 0")
            fetch_submodules(Path(args.dest).expanduser(), remote, options,
                             args.verbose, args.dry_run)
            return 0
        if args.command == "check":
            return check(remote, args.verbose, options=options, cache_dir=git.cache_dir,
                         repo_url=args.repo or "")
        if args.command == "config":
            print(render_config(remote, options, git), end="")
            return 0
        sync = {"fetch": fetch_remote, "pull": pull_remote,
                "push": push_remote}[args.command]
        dest = (Path(args.dest).expanduser() if args.dest is not None
                else configured_sync_repo(git, config_path) or Path.cwd())
        sync(dest, remote, options, git,
             branch=args.branch or "", name=args.remote or "",
             mode=args.mode or "", verbose=args.verbose,
             dry_run=args.dry_run)
        return 0
    except KeyboardInterrupt:
        # 130 is the conventional exit status for SIGINT.
        finish_progress_line()
        print("\n[git-relay] interrupted", file=sys.stderr)
        return 130
    except RelayError as exc:
        # Expected operational failures exit 1; unexpected ones propagate.
        finish_progress_line()
        print(f"[git-relay] error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
