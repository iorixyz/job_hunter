"""Real local Git remotes exercise update detection without network or secrets."""
import contextlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import update_check as updates


class GitUpdateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env = os.environ.copy()
        for role in ('AUTHOR', 'COMMITTER'):
            self.env[f'GIT_{role}_NAME'] = 'Synthetic Fixture'
            self.env[f'GIT_{role}_EMAIL'] = 'fixture@example.invalid'
        self.remote = self.root/'remote.git'
        self.seed = self.root/'seed'
        self.local = self.root/'local'
        self.git(self.root, 'init', '--bare', '-b', 'main', str(self.remote))
        self.git(self.root, 'init', '-b', 'main', str(self.seed))
        self.commit(self.seed, 'first')
        self.git(self.seed, 'remote', 'add', 'origin', str(self.remote))
        self.git(self.seed, 'push', '-u', 'origin', 'main')
        self.git(self.root, 'clone', str(self.remote), str(self.local))

    def git(self, cwd, *args):
        return subprocess.run(['git', '-c', 'commit.gpgsign=false', '-C', str(cwd), *args],
                              env=self.env, capture_output=True, text=True,
                              check=True, timeout=10).stdout.strip()

    def commit(self, repo, text):
        (repo/'code.txt').write_text(text)
        self.git(repo, 'add', 'code.txt')
        self.git(repo, 'commit', '-m', text)

    def advance_remote(self):
        self.commit(self.seed, 'new remote version')
        self.git(self.seed, 'push', 'origin', 'main')

    def test_same_version(self):
        r = updates.check(self.local)
        self.assertEqual(r.status, 'current')
        self.assertFalse(r.needs_update)
        self.assertEqual(r.local, r.latest)

    def test_remote_ahead_preserves_worktree_staging_and_private_inputs(self):
        before = self.git(self.local, 'rev-parse', 'HEAD')
        self.advance_remote()
        (self.local/'code.txt').write_text('local edit')
        self.git(self.local, 'add', 'code.txt')
        private = self.local/'config.json'
        private.write_text('{"local_setting":"keep"}')
        staged = self.git(self.local, 'diff', '--cached')
        fetch = self.local/'.git/FETCH_HEAD'
        previous_fetch = fetch.read_bytes() if fetch.exists() else None
        r = updates.check(self.local)
        self.assertEqual(r.status, 'behind')
        self.assertEqual(r.behind, 1)
        self.assertTrue(r.dirty)
        self.assertTrue(r.needs_update)
        self.assertEqual(self.git(self.local, 'rev-parse', 'HEAD'), before)
        self.assertEqual((self.local/'code.txt').read_text(), 'local edit')
        self.assertEqual(private.read_text(), '{"local_setting":"keep"}')
        self.assertEqual(self.git(self.local, 'diff', '--cached'), staged)
        self.assertEqual(fetch.read_bytes() if fetch.exists() else None, previous_fetch)

    def test_local_unpublished_commit_is_not_an_upgrade(self):
        self.commit(self.local, 'local only')
        r = updates.check(self.local)
        self.assertEqual((r.status, r.ahead, r.behind), ('ahead', 1, 0))
        with patch.object(updates, 'show_popup') as popup:
            self.assertFalse(updates.notify(r))
            popup.assert_not_called()

    def test_divergence_is_reported_without_resetting(self):
        self.commit(self.local, 'local feature')
        self.advance_remote()
        r = updates.check(self.local)
        self.assertEqual((r.status, r.ahead, r.behind), ('diverged', 1, 1))
        self.assertIn('分叉', r.message())
        self.assertEqual((self.local/'code.txt').read_text(), 'local feature')

    def test_explicit_branch_with_slash(self):
        self.git(self.seed, 'checkout', '-b', 'release/stable')
        self.commit(self.seed, 'stable version')
        self.git(self.seed, 'push', 'origin', 'release/stable')
        r = updates.check(self.local, branch='release/stable')
        self.assertEqual((r.branch, r.status), ('release/stable', 'behind'))

    def test_upstream_branch_is_followed(self):
        self.git(self.local, 'checkout', '-b', 'feature')
        self.git(self.local, 'branch', '--set-upstream-to=origin/main')
        self.advance_remote()
        self.assertEqual(updates.check(self.local).branch, 'main')

    def test_detached_head_uses_remote_default(self):
        self.git(self.local, 'checkout', '--detach')
        self.advance_remote()
        self.assertEqual(updates.check(self.local).status, 'behind')

    def test_missing_remote_or_branch_is_a_sanitized_error(self):
        with self.assertRaises(updates.CheckError):
            updates.check(self.local, remote='missing')
        with self.assertRaises(updates.CheckError):
            updates.check(self.local, branch='missing')

    def test_manual_cli_json_no_popup(self):
        self.advance_remote()
        with patch.object(updates, 'show_popup') as popup, patch('builtins.print') as output:
            self.assertEqual(updates.main(['--repo-dir', str(self.local), '--json', '--no-popup']), 0)
        self.assertEqual(json.loads(output.call_args[0][0])['status'], 'behind')
        popup.assert_not_called()


class UpdateUITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.r = updates.Result('behind', 'a'*40, 'b'*40, 0, 1, False, 'main',
                                'https://github.com/example/sample/commits/main',
                                str(self.root/'notice.json'))
        self.env = patch.dict(os.environ, {'CI':'', 'JOBSEEKER_NO_UPDATE_CHECK':''})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_native_macos_dialog_and_browser_action(self):
        with patch.object(updates.sys, 'platform', 'darwin'), \
             patch.object(updates.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '查看更新\n')) as run, \
             patch.object(updates.webbrowser, 'open') as browser:
            self.assertTrue(updates.show_popup(self.r, 'A "quoted" title'))
        self.assertEqual(run.call_args[0][0][-2], 'A "quoted" title')
        self.assertNotIn('shell', run.call_args.kwargs)
        browser.assert_called_once_with(self.r.url)

    def test_dismissing_dialog_does_not_open_browser(self):
        with patch.object(updates.sys, 'platform', 'darwin'), \
             patch.object(updates.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '稍后\n')), \
             patch.object(updates.webbrowser, 'open') as browser:
            self.assertTrue(updates.show_popup(self.r))
        browser.assert_not_called()

    def test_headless_failure_is_nonfatal(self):
        with patch.object(updates.sys, 'platform', 'darwin'), \
             patch.object(updates.subprocess, 'run', side_effect=FileNotFoundError):
            self.assertFalse(updates.show_popup(self.r))

    def test_startup_deduplicates_same_version_but_manual_check_can_prompt(self):
        with patch.object(updates, 'show_popup', return_value=True) as popup:
            self.assertTrue(updates.notify(self.r, startup=True))
            self.assertFalse(updates.notify(self.r, startup=True))
            self.assertTrue(updates.notify(self.r, startup=False))
        self.assertEqual(popup.call_count, 2)

    def test_failed_popup_is_not_remembered(self):
        with patch.object(updates, 'show_popup', return_value=False):
            updates.notify(self.r, startup=True)
        self.assertFalse(Path(self.r.state_file).exists())

    def test_startup_is_detached_and_config_can_disable(self):
        (self.root/'.git').mkdir()
        (self.root/'update_check.py').write_text('# fixture')
        with patch.object(updates.subprocess, 'Popen') as popen:
            self.assertTrue(updates.launch_on_startup(self.root))
            self.assertIn('--startup', popen.call_args[0][0])
            self.assertEqual(popen.call_args.kwargs['stdout'], subprocess.DEVNULL)
            popen.return_value.wait.assert_not_called()
            (self.root/'config.json').write_text('{"updates":{"check_on_startup":false}}')
            self.assertFalse(updates.launch_on_startup(self.root))
            self.assertEqual(popen.call_count, 1)

    def test_personal_workspace_finds_release_checkout(self):
        (self.root/'release'/'.git').mkdir(parents=True)
        (self.root/'update_check.py').write_text('# fixture')
        with patch.object(updates.subprocess, 'Popen') as popen:
            self.assertTrue(updates.launch_on_startup(self.root))
            self.assertIn(str((self.root/'release').resolve()), popen.call_args[0][0])

    def test_malformed_config_does_not_break_startup(self):
        (self.root/'.git').mkdir()
        (self.root/'update_check.py').write_text('# fixture')
        for text in ('[1]', '{"updates":true}', '{not json'):
            (self.root/'config.json').write_text(text)
            with patch.object(updates.subprocess, 'Popen'):
                self.assertTrue(updates.launch_on_startup(self.root))

    def test_ci_can_disable_startup_checks(self):
        with patch.dict(os.environ, {'JOBSEEKER_NO_UPDATE_CHECK':'1'}), \
             patch.object(updates.subprocess, 'Popen') as popen:
            self.assertFalse(updates.launch_on_startup(self.root))
        popen.assert_not_called()

    def test_errors_do_not_echo_authentication_details(self):
        error = subprocess.TimeoutExpired(['git', 'private-context'], 1)
        with patch.object(updates.subprocess, 'run', side_effect=error):
            with self.assertRaises(updates.CheckError) as ctx:
                updates.check(self.root, timeout=1)
        self.assertNotIn('private-context', str(ctx.exception))


class StartupIntegrationTests(unittest.TestCase):
    def test_manual_command_does_not_run_scanner(self):
        import run
        with patch.object(updates, 'main', return_value=0) as check, \
             patch.object(run, 'load_config') as config:
            self.assertEqual(run.main(['--check-updates']), 0)
        check.assert_called_once()
        config.assert_not_called()

    def test_list_mode_launches_background_check(self):
        import run
        config = Mock()
        with patch.object(run, 'load_config', return_value=config), \
             patch.object(run, 'setup_logging'), \
             patch.object(run, 'cmd_list', return_value=0), \
             patch.object(updates, 'launch_on_startup') as launch:
            self.assertEqual(run.main(['--list']), 0)
            launch.assert_called_once()
            launch.reset_mock()
            self.assertEqual(run.main(['--list', '--no-update-check']), 0)
            launch.assert_not_called()
