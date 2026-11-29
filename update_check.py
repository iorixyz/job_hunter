#!/usr/bin/env python3
"""Standalone, standard-library Git update checker; never applies updates."""
from __future__ import annotations
import argparse
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.parse
import webbrowser


class CheckError(RuntimeError):
    pass


@dataclass
class Result:
    status: str
    local: str
    latest: str
    ahead: int
    behind: int
    dirty: bool
    branch: str
    url: str
    state_file: str

    @property
    def needs_update(self):
        return self.behind > 0

    def message(self):
        labels = {'current': '当前已是最新版本', 'behind': '发现可用更新',
                  'ahead': '本地版本领先，无需升级', 'diverged': '本地与远端已分叉，请先合并'}
        text = (f'{labels[self.status]}\n分支：{self.branch}\n'
                f'本地：{self.local[:12]}  远端：{self.latest[:12]}\n'
                f'本地领先 {self.ahead} 条提交，落后 {self.behind} 条提交。')
        if self.dirty:
            text += '\n本地有未提交的代码修改，请先保存。'
        if self.needs_update:
            text += '\n查看更新后，可在项目目录执行 git pull --ff-only。'
            if self.status == 'diverged':
                text += '\n分叉时该命令会安全停止，需要自行合并。'
        return text


def check(repo_dir, remote='origin', branch=None, timeout=8):
    if not 0 < timeout <= 120:
        raise CheckError('检查超时需在 0–120 秒之间')
    if not re.fullmatch(r'[A-Za-z0-9_.-]+', remote) or remote.startswith('-'):
        raise CheckError('远端名称无效')
    deadline = time.monotonic() + timeout
    repo = Path(repo_dir).resolve()
    env = os.environ.copy()
    env.update(GIT_TERMINAL_PROMPT='0', GCM_INTERACTIVE='Never', GIT_OPTIONAL_LOCKS='0')
    # Do not prompt for SSH passwords in scheduled/background checks.
    env.setdefault('GIT_SSH_COMMAND', 'ssh -oBatchMode=yes -oConnectTimeout=5')

    def git(*args, optional=False):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise CheckError('升级检查超时，本次已跳过')
        try:
            proc = subprocess.run(['git', '-C', str(repo), *args], env=env,
                                  stdin=subprocess.DEVNULL, capture_output=True,
                                  text=True, timeout=remaining)
        except FileNotFoundError:
            raise CheckError('未安装 Git 或项目目录不存在') from None
        except subprocess.TimeoutExpired:
            raise CheckError('升级检查超时，本次已跳过') from None
        if proc.returncode:
            if optional:
                return ''
            # stderr can contain credential-bearing URLs: never echo it.
            raise CheckError('无法检查更新：请确认 Git 仓库、远端分支、网络和 Git 认证')
        return proc.stdout.strip()

    git('rev-parse', '--show-toplevel')
    local = git('rev-parse', 'HEAD')
    remote_url = git('remote', 'get-url', remote)
    if branch is None:
        current = git('symbolic-ref', '--quiet', '--short', 'HEAD', optional=True)
        merged = git('config', '--get', f'branch.{current}.merge', optional=True) if current else ''
        if merged.startswith('refs/heads/'):
            branch = merged[len('refs/heads/'):]
        else:
            default = git('symbolic-ref', '--quiet', '--short', f'refs/remotes/{remote}/HEAD', optional=True)
            branch = default[len(remote)+1:] if default.startswith(remote+'/') else (current or 'main')
    if not branch or branch.startswith('-'):
        raise CheckError('分支名称无效')
    git('check-ref-format', '--branch', branch)
    digest = hashlib.sha256(f'{remote}:{branch}'.encode()).hexdigest()[:20]
    ref = f'refs/update-check/{digest}'
    # Fetch into our own ref, not the checked-out branch, index or FETCH_HEAD.
    git('fetch', '--quiet', '--no-tags', '--no-write-fetch-head', '--no-auto-maintenance',
        remote, f'+refs/heads/{branch}:{ref}')
    latest = git('rev-parse', ref)
    ahead, behind = map(int, git('rev-list', '--left-right', '--count', f'{local}...{ref}').split())
    status = 'diverged' if ahead and behind else 'ahead' if ahead else 'behind' if behind else 'current'
    dirty = bool(git('status', '--porcelain', '--untracked-files=no'))
    state_file = git('rev-parse', '--git-path', f'update-check-{digest}.json')
    state_file = str((repo / state_file).resolve())
    match = re.fullmatch(r'(?:https://(?:[^/@]+@)?github\.com/|git@github\.com:)([\w.-]+)/([\w.-]+?)(?:\.git)?/?', remote_url)
    url = (f'https://github.com/{match[1]}/{match[2]}/commits/{urllib.parse.quote(branch, safe="")}'
           if match else '')
    return Result(status, local, latest, ahead, behind, dirty, branch, url, state_file)


def show_popup(result, title='软件升级提示'):
    message = result.message()
    question = '\n\n是否打开更新页面？' if result.url else ''
    open_page = False
    try:
        if sys.platform == 'darwin':
            script = '''on run argv
set answer to display dialog (item 2 of argv) with title (item 1 of argv) buttons {"稍后", "查看更新"} default button "查看更新" giving up after 120
if gave up of answer then return "稍后"
return button returned of answer
end run'''
            proc = subprocess.run(['osascript', '-e', script, title, message + question],
                                  capture_output=True, text=True, timeout=125)
            if proc.returncode:
                return False
            open_page = proc.stdout.strip() == '查看更新'
        elif sys.platform == 'win32':
            import ctypes
            message_box = ctypes.windll.user32.MessageBoxW
            message_box.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint]
            message_box.restype = ctypes.c_int
            answer = message_box(None, message + question, title, 0x04 | 0x40 | 0x10000)
            if answer == 0:
                return False
            open_page = answer == 6
        else:
            import tkinter as tk
            from tkinter import messagebox
            root = tk.Tk()
            root.withdraw()
            try:
                open_page = messagebox.askyesno(title, message + question, parent=root)
            finally:
                root.destroy()
        if open_page and result.url:
            webbrowser.open(result.url)
        return True
    except Exception:
        # Headless sessions still have the console result; never fail a scan.
        return False


def notify(result, startup=False):
    if not result.needs_update:
        return False
    path = Path(result.state_file)
    identity = {'local': result.local, 'latest': result.latest}
    if startup:
        try:
            if json.loads(path.read_text()) == identity:
                return False
        except (OSError, ValueError):
            pass
    shown = show_popup(result)
    if shown and startup:
        try:
            path.write_text(json.dumps(identity))
        except OSError:
            pass
    return shown


def launch_on_startup(project_dir, config_path=None):
    """Return immediately; UI and network live in a detached child process."""
    if os.environ.get('JOBSEEKER_NO_UPDATE_CHECK') == '1' or os.environ.get('CI'):
        return False
    root = Path(project_dir).resolve()
    settings = {}
    try:
        payload = json.loads(Path(config_path or root/'config.json').read_text())
        settings = (payload.get('updates') or {}) if isinstance(payload, dict) else {}
    except (OSError, ValueError):
        pass
    if not isinstance(settings, dict):
        settings = {}
    if not settings.get('check_on_startup', True):
        return False
    script = root/'update_check.py'
    # A personal non-Git workspace may hold its publishable checkout in release/.
    repo = root if (root/'.git').exists() else root/'release'
    if not script.is_file() or not (repo/'.git').exists():
        return False
    command = [sys.executable, str(script), '--repo-dir', str(repo), '--startup',
               '--timeout', str(settings.get('timeout', 8))]
    for name in ('remote', 'branch'):
        if settings.get(name):
            command += ['--'+name, str(settings[name])]
    kwargs = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if os.name == 'nt':
        kwargs['creationflags'] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    else:
        kwargs['start_new_session'] = True
    try:
        subprocess.Popen(command, **kwargs)
        return True
    except OSError:
        return False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    default_repo = Path(__file__).resolve().parent
    if not (default_repo/'.git').exists() and (default_repo/'release'/'.git').exists():
        default_repo = default_repo/'release'
    parser.add_argument('--repo-dir', default=str(default_repo))
    parser.add_argument('--remote', default='origin')
    parser.add_argument('--branch')
    parser.add_argument('--timeout', type=float, default=8)
    parser.add_argument('--no-popup', action='store_true')
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--startup', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--demo', action='store_true', help='离线演示升级弹窗，不检查或执行升级')
    args = parser.parse_args(argv)
    if args.demo:
        result = Result('behind', 'demo-local', 'demo-remote', 0, 1, False,
                        '演示（非真实版本）', '', '')
        return 0 if show_popup(result, '升级弹窗演示（不会执行升级）') else 1
    try:
        result = check(args.repo_dir, args.remote, args.branch, args.timeout)
    except (CheckError, ValueError, OSError) as exc:
        message = str(exc) if isinstance(exc, CheckError) else '升级检查失败，本次已跳过'
        if not args.startup:
            print(json.dumps({'status': 'error', 'message': message}, ensure_ascii=False) if args.json else message)
        return 1
    if not args.startup:
        print(json.dumps(asdict(result), ensure_ascii=False) if args.json else result.message())
    if not args.no_popup:
        notify(result, startup=args.startup)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
