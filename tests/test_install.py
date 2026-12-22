"""Offline regression tests. No packages installed and no real dotfiles touched."""

import argparse
import base64
import contextlib
import hashlib
import html
import importlib.util
import io
import json
import os
import plistlib
import re
import shlex
import shutil
import subprocess
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location('installer', ROOT / 'scripts/install.py')
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='dotfiles-test-')
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name) / "user's home é"
        self.home.mkdir()
        self.args = argparse.Namespace(
            home=self.home, profile='debian-server', apply=True, only=['shell'], firefox_policy=False
        )
        self.install = installer.Installer(self.args)
        self.install.identity = self.home / '.gitconfig.local'
        self.output = io.StringIO()
        self.silence = contextlib.redirect_stdout(self.output)
        self.silence.__enter__()
        self.addCleanup(self.silence.__exit__, None, None, None)

    def shell(self):
        if not self.install.identity.exists():
            self.install.identity.write_text(
                '[user]\n  name = "Test User"\n  email = "preserved@example.test"\n\n'
                '[github]\n  user = "github-test"\n\n'
                '[gitlab]\n  user = "gitlab-test"\n\n'
                '[bitbucket]\n  user = "bitbucket-test"\n'
            )
        with patch.object(self.install, 'run'):
            self.install.shell()

    def test_all_manifests_parse(self):
        for path in (ROOT / 'profiles').rglob('*.yaml'):
            with self.subTest(path=path):
                self.assertTrue(installer.manifest(path))

    def test_manifest_rejects_unsupported_yaml(self):
        path = self.home / 'bad.yaml'
        for text in ('native:\n  - foo # inline\n', 'native:\n  - {a: b}\n', 'native:\nnative:\n'):
            path.write_text(text)
            with self.assertRaises(ValueError):
                installer.manifest(path)

    def test_every_profile_dry_run_is_offline_and_read_only(self):
        for profile in installer.PROFILES:
            with (
                self.subTest(profile=profile),
                patch.object(installer, 'fetch', side_effect=AssertionError('network')),
                patch.object(installer.subprocess, 'run', side_effect=AssertionError('process')),
                contextlib.redirect_stdout(io.StringIO()) as output,
            ):
                self.args.profile = profile
                self.args.apply = False
                self.args.only = list(installer.STEPS)
                install = installer.Installer(self.args)
                install.env.pop('STACK_DIR', None)
                install.env.pop('XDG_DATA_HOME', None)
                # Not the checkout's own identity, which exists on a configured machine.
                install.identity = self.home / '.gitconfig.local'
                self.assertEqual(install.execute(), 0)
                self.assertEqual(list(self.home.iterdir()), [])
                checkout = self.home / '.local/share/stack'
                plan = output.getvalue()
                self.assertIn(
                    shlex.join(['git', 'clone', 'https://github.com/g-ongenae/stack.git', str(checkout)]), plan
                )
                self.assertIn(shlex.join(['python3', str(checkout / 'install.py'), '--target', 'both']), plan)

    def test_stack_reuses_an_explicit_worktree(self):
        checkout = self.home / 'my stack'
        checkout.mkdir()
        (checkout / '.git').write_text('gitdir: /path/to/stack/.git/worktrees/my-stack\n')
        self.install.env['STACK_DIR'] = str(checkout)
        self.install.env['XDG_DATA_HOME'] = str(self.home / 'data')

        with patch.object(self.install, 'run') as run:
            self.install.stack_skills()

        run.assert_called_once_with('python3', checkout / 'install.py', '--target', 'both')

    def test_server_plan_excludes_desktop_and_daemon_install(self):
        native = self.install.profile['native']
        for name in ('flatpak', 'firefox', 'codium', 'docker', 'openssh-server'):
            self.assertNotIn(name, native)
        with patch.object(self.install, 'run') as run:
            self.install.extensions()
            self.install.browsers()
        run.assert_not_called()
        self.assertFalse(self.install.config.exists())

    def test_extensions_skip_installed_ids_and_do_not_install_copilot_chat(self):
        self.args.profile = 'macos'
        self.args.only = ['extensions']
        install = installer.Installer(self.args)
        installed = '\n'.join(
            (
                'github.vscode-pull-request-github',
                'MS-CEINTL.vscode-language-pack-fr',
            )
        )

        def run(*args, **kwargs):
            if args[1:] == ('-p', 'process.execPath'):
                return '/usr/bin/node'
            if args[1:] == ('--list-extensions',):
                return installed
            return ''

        with (
            patch.object(installer.shutil, 'which', return_value='/usr/local/bin/code'),
            patch.object(install, 'run', side_effect=run) as run_mock,
        ):
            install.extensions()

        calls = [call.args for call in run_mock.call_args_list]
        self.assertEqual(calls[1], ('code', '--list-extensions'))
        installed_calls = [
            call for call in calls if call[1:] == ('--install-extension', 'GitHub.vscode-pull-request-github')
        ]
        self.assertFalse(installed_calls)
        self.assertFalse(any('copilot' in ' '.join(map(str, call)).casefold() for call in calls))

    def test_t3_install_strategy_is_profile_specific(self):
        packages = installer.manifest(ROOT / 'profiles/common/npm-packages.yaml')
        self.assertIn('t3', packages['macos'])
        self.assertIn('t3', packages['fedora'])
        self.assertNotIn('t3', packages['debian-server'])
        self.assertTrue(any('pingdotgg/t3code' in item for item in self.install.profile['binary-releases']))

    def test_vendor_repositories_precede_tailscale_install_without_enrollment(self):
        for profile in ('debian-server', 'fedora'):
            with self.subTest(profile=profile):
                self.args.profile = profile
                install = installer.Installer(self.args)
                with (
                    patch.object(installer, 'fetch', return_value=b'repository data'),
                    patch.object(install, 'run', return_value='') as run,
                ):
                    install.vendor_packages()
                calls = [call.args for call in run.call_args_list]
                package_call = next(
                    i
                    for i, call in enumerate(calls)
                    if call[:3] in (('sudo', 'apt-get', 'install'), ('sudo', 'dnf', 'install'))
                )
                repository_calls = [i for i, call in enumerate(calls) if call[:2] == ('sudo', 'install')]
                self.assertTrue(repository_calls)
                self.assertLess(max(repository_calls), package_call)
                self.assertIn('tailscale', calls[package_call])
                self.assertEqual(calls[-1], ('sudo', 'systemctl', 'enable', '--now', 'tailscaled'))
                self.assertFalse(any(call[:2] == ('sudo', 'tailscale') for call in calls))

    def test_macos_packages_unlink_old_openssh_after_upgrades(self):
        ssh_config = self.home / '.ssh/config'
        ssh_config.parent.mkdir()
        content = 'Host github.com\n  AddKeysToAgent yes\n  UseKeychain yes\n  IdentityFile ~/.ssh/id_ed25519\n'
        ssh_config.write_text(content)
        applications = self.home / 'Applications'
        (applications / 'Zen.app').mkdir(parents=True)
        for update in (False, True):
            for installed in ('git\nopenssh\n', 'git\n'):
                with self.subTest(update=update, installed=installed):
                    self.args.profile = 'macos'
                    self.args.update = update
                    install = installer.Installer(self.args)

                    def run(*argv, installed=installed, **kwargs):
                        return installed if argv[1:] == ('list', '--formula') else ''

                    with (
                        patch.object(installer.shutil, 'which', return_value='/opt/homebrew/bin/brew'),
                        patch.object(installer, 'APPLICATIONS', applications),
                        patch.object(install, 'run', side_effect=run) as calls,
                        patch.object(install, 'node'),
                    ):
                        install.packages()
                    commands = [call.args for call in calls.call_args_list]
                    unlink = ('/opt/homebrew/bin/brew', 'unlink', 'openssh')
                    if 'openssh' in installed:
                        self.assertIn(unlink, commands)
                        upgrades = [i for i, call in enumerate(commands) if call[1] == 'upgrade']
                        self.assertGreater(commands.index(unlink), max(upgrades))
                    else:
                        self.assertNotIn(unlink, commands)
                    self.assertIn(('/usr/bin/xattr', '-dr', 'com.apple.FinderInfo', applications / 'Zen.app'), commands)
                    self.assertEqual(ssh_config.read_text(), content)

    def test_private_identity_is_prompted_and_written(self):
        answers = iter(('Test User', 'test@example.test', 'octocat', 'gitlabcat', 'bucketcat'))
        with (
            patch.object(installer.sys.stdin, 'isatty', return_value=True),
            patch('builtins.input', side_effect=lambda _: next(answers)),
        ):
            self.install.ensure_identity()
        content = self.install.identity.read_text()
        self.assertIn('email = "test@example.test"', content)
        self.assertIn('user = "octocat"', content)
        self.assertEqual(self.install.identity.stat().st_mode & 0o777, 0o600)

    def test_missing_identity_requires_an_interactive_terminal(self):
        with (
            patch.object(installer.sys.stdin, 'isatty', return_value=False),
            self.assertRaisesRegex(ValueError, 'interactive terminal'),
        ):
            self.install.ensure_identity()
        self.assertFalse(self.install.identity.exists())

    def test_debian_system_moves_tmp_to_disk_and_enables_zswap(self):
        with (
            patch.object(self.install, 'run') as run,
            patch.object(installer, 'tmp_in_memory', return_value=True),
        ):
            self.install.debian_system()
        commands = [call.args for call in run.call_args_list]
        self.assertIn(('sudo', 'systemctl', 'mask', 'tmp.mount'), commands)
        self.assertIn(
            ('sudo', 'systemctl', 'mask', 'sleep.target', 'suspend.target', 'hibernate.target', 'hybrid-sleep.target'),
            commands,
        )
        self.assertIn(
            ('sudo', 'systemd-tmpfiles', '--create', '/etc/tmpfiles.d/dotfiles-zswap.conf'),
            commands,
        )
        self.assertEqual(self.install.notices, ['/tmp is still in memory; reboot to move it onto disk.'])

    def test_tmp_in_memory_reads_mount_table(self):
        mounts = self.home / 'mounts'
        mounts.write_text('/dev/sda2 / ext4 rw 0 0\ntmpfs /tmp tmpfs rw,size=1957100k 0 0\n')
        self.assertTrue(installer.tmp_in_memory(mounts))
        mounts.write_text('/dev/sda2 / ext4 rw 0 0\ntmpfs /run tmpfs rw 0 0\n')
        self.assertFalse(installer.tmp_in_memory(mounts))
        self.assertFalse(installer.tmp_in_memory(self.home / 'missing'))

    def test_zswap_settings_enable_zswap_last(self):
        lines = [
            line.split()
            for line in (ROOT / 'profiles/debian-server/dotfiles-zswap.conf').read_text().splitlines()
            if line and not line.startswith('#')
        ]
        self.assertTrue(all(fields[0] == 'w-' and len(fields) == 7 for fields in lines))
        self.assertEqual(lines[-1][1], '/sys/module/zswap/parameters/enabled')

    def test_update_selects_package_apply_mode(self):
        observed = {}
        with (
            patch.object(installer, 'detect_profile', return_value='debian-server'),
            patch.object(
                installer.Installer,
                'execute',
                autospec=True,
                side_effect=lambda instance: observed.update(vars(instance.args)) or 0,
            ),
        ):
            self.assertEqual(installer.main(['--update']), 0)
        self.assertTrue(observed['apply'])
        self.assertTrue(observed['update'])
        self.assertEqual(observed['only'], ['packages'])

    def test_write_backs_up_without_touching_symlink_target(self):
        source = self.home / 'original'
        source.write_text('keep me')
        target = self.home / '.zshrc'
        target.symlink_to(source)
        self.install.write(target, 'replacement')
        self.assertFalse(target.is_symlink())
        self.assertEqual(source.read_text(), 'keep me')
        backups = list((self.install.data / 'backups').iterdir())
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(), 'keep me')
        self.assertEqual(backups[0].stat().st_mode & 0o777, 0o600)
        self.install.write(target, 'replacement')
        self.assertEqual(len(list((self.install.data / 'backups').iterdir())), 1)

    def test_directory_and_malformed_block_are_not_overwritten(self):
        with self.assertRaises(ValueError):
            self.install.write(self.home, 'bad')
        rc = self.home / '.bashrc'
        rc.write_text('# >>> dotfiles managed >>>\nkeep this\n')
        with self.assertRaises(ValueError):
            self.install.hook(rc, 'new')
        self.assertIn('keep this', rc.read_text())

    def test_shell_is_idempotent_and_preserves_user_settings(self):
        rc = self.home / '.bashrc'
        rc.write_text('# user settings\nexport MY_SETTING=kept\n')
        (self.home / '.gitconfig').write_text('[user]\n  email = old@example.test\n')
        self.shell()
        snapshot = {p.relative_to(self.home): p.read_bytes() for p in self.home.rglob('*') if p.is_file()}
        self.shell()
        self.assertEqual(
            snapshot, {p.relative_to(self.home): p.read_bytes() for p in self.home.rglob('*') if p.is_file()}
        )
        self.assertIn('MY_SETTING=kept', rc.read_text())
        self.assertEqual(rc.read_text().count('# >>> dotfiles environment >>>'), 1)
        config = self.home / '.gitconfig'
        env = dict(os.environ, HOME=str(self.home), GIT_CONFIG_NOSYSTEM='1')
        for key, expected in (
            ('user.email', 'preserved@example.test'),
            ('core.editor', 'vim'),
            ('core.excludesFile', str(ROOT / 'git/.gitignore_global')),
        ):
            result = subprocess.run(
                ['git', 'config', '--file', str(config), '--includes', '--get', key],
                env=env,
                text=True,
                capture_output=True,
                check=True,
            )
            self.assertEqual(result.stdout.strip(), expected)
        self.assertNotIn('[user]', (ROOT / 'git/.gitconfig').read_text())

    def test_new_bash_login_preserves_distribution_profile(self):
        (self.home / '.profile').write_text('export FROM_PROFILE=preserved\n')
        self.shell()
        result = self.bash('. "$HOME/.bash_profile"; printf "%s" "$FROM_PROFILE"')
        self.assertEqual(result.stdout, 'preserved')

    def test_desktop_git_settings_are_quoted_and_profile_specific(self):
        for profile, editor, gui in (
            ('macos', 'code --wait', '!open -a "GitHub Desktop"'),
            ('fedora', 'codium --wait', '!github-desktop'),
        ):
            self.args.profile = profile
            self.shell()
            for key, expected in (('core.editor', editor), ('alias.k', gui)):
                result = subprocess.run(
                    ['git', 'config', '--file', str(self.install.config / 'gitconfig'), '--get', key],
                    text=True,
                    capture_output=True,
                    check=True,
                )
                self.assertEqual(result.stdout.strip(), expected)

    def test_migration_of_exact_legacy_template(self):
        rc = self.home / '.zshenv'
        legacy = 'export ZDOTDIR="$HOME/Documents/prog/dotfiles/run"\n'
        rc.write_text(legacy)
        with patch.dict(installer.LEGACY_HASHES, {'.zshenv': hashlib.sha256(legacy.encode()).hexdigest()}):
            self.shell()
        self.assertNotIn('ZDOTDIR', rc.read_text())
        self.assertIn(legacy, [p.read_text() for p in (self.install.data / 'backups').iterdir()])

    def test_custom_zdotdir_is_blocked_before_writes(self):
        (self.home / '.zshenv').write_text('export ZDOTDIR="$HOME/custom-zsh"\n')
        with self.assertRaises(ValueError):
            self.shell()
        self.assertFalse(self.install.config.exists())

    def test_modified_legacy_bash_resolver_is_detected_before_writes(self):
        (self.home / '.bashrc').write_text(
            'for DOTFILE in "$DOTFILES_DIR"/system/{env,alias}.sh; do\n  . "$DOTFILE"\ndone\n'
        )
        with self.assertRaisesRegex(ValueError, 'customized legacy'):
            self.shell()
        self.assertFalse(self.install.config.exists())

    def test_bash_restores_checkout_path_after_user_startup(self):
        (self.home / '.bashrc').write_text('DOTFILES_DIR=.\n')
        self.shell()
        result = self.bash('. "$HOME/.bashrc"; alias g; printf "%s" "$DOTFILES_DIR"', interactive=True)
        self.assertIn("alias g='git'", result.stdout)
        self.assertTrue(result.stdout.endswith(str(ROOT)))
        self.assertNotIn('No such file', result.stderr)

    def test_bash_integrations_require_a_supported_shell_version(self):
        self.args.profile = 'macos'
        fake_bin = self.home / 'bin'
        fake_bin.mkdir()
        for tool in ('fnm', 'fzf', 'zoxide', 'starship', 'atuin', 'kubectl'):
            path = fake_bin / tool
            path.write_text("#!/bin/sh\nprintf '%s\\n' 'export MODERN_INTEGRATION_CALLED=yes'\n")
            path.chmod(0o755)
        completion = self.home / 'brew/etc/profile.d/bash_completion.sh'
        completion.parent.mkdir(parents=True)
        completion.write_text('FRAMEWORK_CALLED=yes\n')
        result = self.bash(
            'PATH="$HOME/bin:$PATH"; HOMEBREW_PREFIX="$HOME/brew"; '
            '. "$DOTFILES_DIR/shell/interactive/init.bash"; '
            'printf "%s:%s:%s:%s" "${BASH_VERSINFO[0]}" "${BASH_VERSINFO[1]}" '
            '"${FRAMEWORK_CALLED:-no}" "${MODERN_INTEGRATION_CALLED:-no}"',
            interactive=True,
        )
        major, minor, framework, integration = result.stdout.split(':')
        expected = 'yes' if (int(major), int(minor)) >= (4, 2) else 'no'
        self.assertEqual((framework, integration), (expected, expected))

    def bash(self, command, interactive=False):
        env = {
            'HOME': str(self.home),
            'PATH': '/usr/bin:/bin',
            'TERM': 'dumb',
            'DOTFILES_DIR': str(ROOT),
            'DOTFILES_PROFILE': self.args.profile,
        }
        binary = os.environ.get('DOTFILES_TEST_BASH', 'bash')
        result = subprocess.run(
            [binary, '--noprofile', '--norc', '-ic' if interactive else '-c', command],
            env=env,
            text=True,
            capture_output=True,
            check=True,
        )
        return result

    def test_ssh_bash_environment_precedes_early_return(self):
        (self.home / '.bashrc').write_text('case $- in *i*) ;; *) return ;; esac\n')
        self.shell()
        result = self.bash('. "$HOME/.bashrc"; printf "%s:%s" "$DOTFILES_PROFILE" "$EDITOR"; alias g 2>/dev/null || :')
        self.assertEqual(result.stdout, 'debian-server:vim')
        self.assertEqual(result.stderr, '')

    def test_common_environment_is_silent_and_path_is_idempotent(self):
        node = self.home / '.local/share/fnm/node-versions/v24/bin'
        node.mkdir(parents=True)
        self.install.write(
            self.install.config / 'node-path.sh', 'dotfiles_prepend_path ' + shlex.quote(str(node)) + '\n'
        )
        command = '. "$DOTFILES_DIR/shell/common/init.sh"; old_path=$PATH; . "$DOTFILES_DIR/shell/common/init.sh"; test "$PATH" = "$old_path"; printf "%s" "$PATH"'
        result = self.bash(command)
        self.assertTrue(result.stdout.startswith(str(node) + ':'))
        self.assertEqual(result.stderr, '')

    def test_existing_node_path_is_moved_ahead_of_other_managers(self):
        node = self.home / 'node bin'
        node.mkdir()
        self.install.write(
            self.install.config / 'node-path.sh', 'dotfiles_prepend_path ' + shlex.quote(str(node)) + '\n'
        )
        result = self.bash(
            'PATH="/bin:' + str(node) + ':/usr/bin"; . "$DOTFILES_DIR/shell/common/init.sh"; printf "%s" "$PATH"'
        )
        self.assertTrue(result.stdout.startswith(str(node) + ':'))
        self.assertEqual(result.stdout.count(str(node)), 1)

    def test_pnpm_install_uses_fnm_even_with_an_inherited_npm_prefix(self):
        node_bin = self.home / '.local/share/fnm/node-versions/v24/installation/bin'
        node_bin.mkdir(parents=True)
        self.install.common['agents'] = []
        self.install.common['debian-server-agents'] = []
        self.install.env['npm_config_prefix'] = str(self.home / '.volta')
        self.install.env['NPM_CONFIG_PREFIX'] = str(self.home / 'old-global')
        observed = []

        def run(*argv, **kwargs):
            if argv[:2] == ('fnm', 'exec'):
                return str(node_bin / 'node') + '\n'
            if argv[0] == 'npm':
                observed.append((argv, self.install.env.copy()))
            return ''

        with patch.object(self.install, 'run', side_effect=run):
            self.install.node()
        self.assertEqual(len(observed), 1)
        argv, env = observed[0]
        self.assertIn('pnpm', argv)
        self.assertEqual(env['PATH'].split(os.pathsep)[0], str(node_bin))
        self.assertEqual(env['npm_config_prefix'], str(node_bin.parent))
        self.assertNotIn('NPM_CONFIG_PREFIX', env)
        result = self.bash('. "$DOTFILES_DIR/shell/common/init.sh"; printf "%s" "$PATH"')
        self.assertTrue(result.stdout.startswith(str(node_bin) + ':'))

    def zsh(self, interactive=False):
        binary = os.environ.get('DOTFILES_TEST_ZSH') or shutil.which('zsh')
        if not binary:
            self.skipTest('zsh is not installed; set DOTFILES_TEST_ZSH to an isolated binary')
        prefix = ''
        extracted = os.environ.get('DOTFILES_TEST_ZSH_ROOT')
        if extracted:
            # Optional extracted Debian packages, without installing anything.
            prefix = (
                'module_path=('
                + shlex.quote(extracted)
                + '/usr/lib/*/zsh/5.9 $module_path); fpath=('
                + shlex.quote(extracted)
                + '/usr/share/zsh/functions/**/*(/N) $fpath); '
            )
        self.shell()
        command = prefix + '. "$HOME/.zshenv"; . "$HOME/.zshrc"; '
        command += 'alias g rp' if interactive else 'printf "%s:%s" "$DOTFILES_PROFILE" "$EDITOR"; (( ! $+aliases[g] ))'
        env = {'HOME': str(self.home), 'PATH': '/usr/bin:/bin', 'TERM': 'dumb'}
        return subprocess.run(
            [binary, '-f', '-ic' if interactive else '-c', command], env=env, text=True, capture_output=True, check=True
        )

    def test_noninteractive_zsh_is_silent_except_requested_output(self):
        result = self.zsh()
        self.assertEqual(result.stdout, 'debian-server:vim')
        self.assertEqual(result.stderr, '')

    def test_interactive_zsh_loads_completions_and_linux_aliases(self):
        result = self.zsh(interactive=True)
        self.assertIn('g=git', result.stdout)
        self.assertIn("rp='ss -ltnp'", result.stdout)
        self.assertEqual(result.stderr, '')

    def test_interactive_bash_has_common_and_linux_aliases(self):
        result = self.bash(
            '. "$DOTFILES_DIR/shell/common/init.sh"; . "$DOTFILES_DIR/shell/interactive/init.bash"; alias g rp; ! alias b 2>/dev/null',
            interactive=True,
        )
        self.assertIn("alias g='git'", result.stdout)
        self.assertIn("alias rp='ss -ltnp'", result.stdout)

    def test_coding_agents_get_a_plain_shell(self):
        fake_bin = self.home / 'bin'
        fake_bin.mkdir()
        for tool in ('eza', 'bat', 'starship'):
            path = fake_bin / tool
            path.write_text("#!/bin/sh\nprintf '%s\\n' 'export STARSHIP_LOADED=yes'\n")
            path.chmod(0o755)
        command = (
            'PATH="$HOME/bin:$PATH"; . "$DOTFILES_DIR/shell/common/init.sh"; '
            '. "$DOTFILES_DIR/shell/interactive/init.bash"; '
            'printf "%s:%s:%s:" "${DOTFILES_AGENT:-}" "${GIT_PAGER:-}" "${STARSHIP_LOADED:-no}"; '
            'alias ls grep 2>/dev/null || printf "plain"'
        )
        for variable in ('CLAUDECODE', 'CODEX_THREAD_ID', 'CODEX_SANDBOX', 'GEMINI_CLI'):
            with self.subTest(agent=variable):
                result = self.bash(f'export {variable}=1; ' + command, interactive=True)
                self.assertEqual(result.stdout, '1:cat:no:plain')
        # Apple's Bash 3.2 skips Starship either way; the aliases tell them apart.
        result = self.bash(command, interactive=True)
        self.assertTrue(result.stdout.startswith('::'))
        self.assertIn("alias ls='eza'", result.stdout)
        self.assertIn("alias grep='grep --color=auto", result.stdout)

    def test_shared_t3_replaces_old_bashrc_helper_at_the_prompt(self):
        (self.home / '.bashrc').write_text('t3() { printf "old helper"; }\ncase $- in *i*) ;; *) return ;; esac\n')
        self.shell()
        result = self.bash('. "$HOME/.bashrc"; t3 --help', interactive=True)
        self.assertIn('tailscale connect', result.stdout)
        self.assertNotIn('old helper', result.stdout)

    def test_macos_bash_startup_loads_all_reported_aliases(self):
        self.args.profile = 'macos'
        self.shell()
        for filename in ('.bashrc', '.bash_profile'):
            with self.subTest(filename=filename):
                result = self.bash('. "$HOME/' + filename + '"; alias d p nr', interactive=True)
                for name, command in (('d', 'docker'), ('p', 'pnpm'), ('nr', 'npm run')):
                    self.assertIn(f"alias {name}='{command}'", result.stdout)

    def test_loaded_zsh_plugins_are_registered_installed_and_resolvable(self):
        # These three lists drifted apart before: a plugin was named in
        # .gitmodules but never initialized by the installer and never sourced,
        # and the loader only looked for one of the two entrypoint spellings.
        loader = (ROOT / 'shell/interactive/init.zsh').read_text()
        names = re.search(r'for dotfiles_plugin in ([^;]+); do', loader)
        self.assertIsNotNone(names, 'plugin loop not found in init.zsh')
        plugins = names.group(1).split()
        self.assertIn('nx-completion', plugins)
        installer = (ROOT / 'scripts/install.py').read_text()
        modules = (ROOT / '.gitmodules').read_text()
        for name in plugins:
            with self.subTest(plugin=name):
                self.assertIn(f"'zsh/plugins/{name}'", installer)
                self.assertIn(f'path = zsh/plugins/{name}\n', modules)
                directory = ROOT / 'zsh/plugins' / name
                if not directory.is_dir() or not any(directory.iterdir()):
                    continue  # submodule not checked out; wiring is still verified
                self.assertTrue(
                    (directory / f'{name}.zsh').is_file() or (directory / f'{name}.plugin.zsh').is_file(),
                    f'{name} has no {name}.zsh or {name}.plugin.zsh entrypoint',
                )

    def test_removed_volta_plugin_is_not_referenced_anywhere(self):
        # Brew's volta formula ships _volta; the plugin only fought fnm for PATH.
        self.assertNotIn('volta', (ROOT / '.gitmodules').read_text())
        self.assertNotIn('volta', (ROOT / 'shell/interactive/init.zsh').read_text())
        self.assertFalse((ROOT / 'zsh/plugins/volta').exists())

    def test_nx_is_a_function_running_the_nearest_workspace_binary(self):
        # It must not be an alias: nx-completion calls `nx --help` from inside a
        # completion function, where aliases are invisible.
        self.args.profile = 'macos'
        self.shell()
        binary = self.home / 'workspace/node_modules/.bin/nx'
        binary.parent.mkdir(parents=True)
        binary.write_text('#!/bin/sh\nprintf "workspace nx: %s" "$*"\n')
        binary.chmod(0o755)
        nested = self.home / 'workspace/packages/app/src'
        nested.mkdir(parents=True)
        result = self.bash(
            '. "$HOME/.bashrc"; cd ' + shlex.quote(str(nested)) + '; printf "%s:" "$(type -t nx)"; nx build app',
            interactive=True,
        )
        self.assertEqual(result.stdout, 'function:workspace nx: build app')

    def test_nx_reports_a_clear_error_outside_a_workspace(self):
        self.args.profile = 'macos'
        self.shell()
        outside = self.home / 'elsewhere'
        outside.mkdir()
        with self.assertRaises(subprocess.CalledProcessError) as caught:
            self.bash('. "$HOME/.bashrc"; cd ' + shlex.quote(str(outside)) + '; nx build', interactive=True)
        self.assertEqual(caught.exception.returncode, 127)
        self.assertIn('no node_modules/.bin/nx found', caught.exception.stderr)

    def test_archive_extraction_does_not_follow_paths_or_links(self):
        archive = self.home / 'test.tar.gz'
        with tarfile.open(archive, 'w:gz') as stream:
            symlink = tarfile.TarInfo('tool')
            symlink.type = tarfile.SYMTYPE
            symlink.linkname = '/etc/passwd'
            stream.addfile(symlink)
            regular = tarfile.TarInfo('../../tool')
            regular.size = 4
            stream.addfile(regular, io.BytesIO(b'safe'))
        self.assertEqual(installer.extract_binary(archive, 'tool'), b'safe')
        self.assertFalse((self.home / 'tool').exists())
        with zipfile.ZipFile(self.home / 'test.zip', 'w') as stream:
            stream.writestr('a/tool', b'first')
            stream.writestr('b/tool', b'second')
        with self.assertRaises(ValueError):
            installer.extract_binary(self.home / 'test.zip', 'tool')

    def test_checksum_mismatch_stops_before_install(self):
        metadata = {
            'assets': [
                {'name': 'tool', 'browser_download_url': 'https://example.test/tool', 'digest': 'sha256:' + '0' * 64}
            ]
        }
        with (
            patch.object(installer, 'fetch', side_effect=[json.dumps(metadata).encode(), b'bad']),
            self.assertRaisesRegex(ValueError, 'Checksum mismatch'),
        ):
            self.install.release('example/tool tool tool')
        self.assertFalse(self.install.bin.exists())

    def test_antigravity_native_install_across_profiles_and_architectures(self):
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode='w:gz') as archive:
            entry = tarfile.TarInfo('antigravity')
            entry.size = 4
            archive.addfile(entry, io.BytesIO(b'tool'))
        payload = stream.getvalue()
        metadata = {
            'version': '1.2.2',
            'url': 'https://example.test/cli.tar.gz',
            'sha512': hashlib.sha512(payload).hexdigest(),
        }
        for profile in installer.PROFILES:
            for machine, arch in (('x86_64', 'amd64'), ('aarch64', 'arm64')):
                with self.subTest(profile=profile, machine=machine):
                    self.args.profile = profile
                    install = installer.Installer(self.args)
                    self.assertIn('antigravity', install.common['agents'])
                    with (
                        patch.object(installer.platform, 'machine', return_value=machine),
                        patch.object(installer, 'fetch', side_effect=[json.dumps(metadata).encode(), payload]) as fetch,
                        patch.object(
                            installer.subprocess, 'run', side_effect=AssertionError('unexpected installer execution')
                        ),
                    ):
                        install.antigravity()
                    system = 'darwin' if profile == 'macos' else 'linux'
                    self.assertTrue(fetch.call_args_list[0].args[0].endswith(f'/manifests/{system}_{arch}.json'))
                    self.assertEqual((install.bin / 'agy').read_bytes(), b'tool')
                    self.assertEqual((install.bin / 'agy').stat().st_mode & 0o777, 0o755)
                    self.assertFalse((self.home / '.bashrc').exists())
                    self.assertFalse((self.home / '.zshrc').exists())

    def test_antigravity_checksum_failure_preserves_existing_binary(self):
        self.install.bin.mkdir(parents=True)
        binary = self.install.bin / 'agy'
        binary.write_bytes(b'previous version')
        metadata = {'version': '1.2.2', 'url': 'https://example.test/cli.tar.gz', 'sha512': '0' * 128}
        with (
            patch.object(installer.platform, 'machine', return_value='x86_64'),
            patch.object(installer, 'fetch', side_effect=[json.dumps(metadata).encode(), b'bad']),
            self.assertRaisesRegex(ValueError, 'Checksum mismatch'),
        ):
            self.install.antigravity()
        self.assertEqual(binary.read_bytes(), b'previous version')

    def test_browser_extensions_are_profile_specific(self):
        self.args.profile = 'fedora'
        with patch.object(installer, 'fetch', side_effect=self.greasyfork), patch.object(self.install, 'unduck'):
            self.install.browsers()
        page = (self.install.config / 'browser-extensions.html').read_text()
        self.assertIn('/switchyard/', page)
        self.assertIn('Add “Unduck”', page)
        self.assertIn(html.escape(installer.unduck_backup()[1]), page)
        self.assertNotIn('chromewebstore', page)
        self.assertIn('/violentmonkey/', page)
        self.assertIn('https://github.com/g-ongenae/parrot', page)
        self.assertNotIn('/addon/g-ongenae/parrot', page)
        self.assertIn('https://update.greasyfork.org/scripts/606132.user.js', page)
        self.assertIn('>Find active forks</a>', page)
        self.args.profile = 'macos'
        with (
            patch.object(installer, 'fetch', side_effect=self.greasyfork),
            patch.object(self.install, 'run'),
            patch.object(self.install, 'unduck'),
        ):
            self.install.browsers()
        page = (self.install.config / 'browser-extensions.html').read_text()
        self.assertNotIn('/switchyard/', page)
        self.assertNotIn('Add “Unduck”', page)
        self.assertIn('jhkfjpfhioaoopiapaipleecedggpimi', page)
        self.assertIn('jdkfjefccncegmcelnnbfmmibppjchgi', page)

    FORKS_URL = (
        'https://raw.githubusercontent.com/g-ongenae/userscripts/main/userscripts/github/find-active-forks.user.js'
    )

    @staticmethod
    def userscript(name, version='1.0.0'):
        return f'// ==UserScript==\n// @name         {name}\n// @version      {version}\n// ==/UserScript==\nvoid 0;\n'

    def greasyfork(self, url):
        """Answer `fetch` like Greasy Fork and GitHub do for the manifest's userscripts."""
        scripts = [
            {
                'id': 606132,
                'name': 'Reddit — Declutter',
                'code_url': 'https://update.greasyfork.org/scripts/606132/Reddit.user.js',
                'code_updated_at': '2026-11-18T15:01:16.000Z',
                'deleted': False,
            },
            {
                'id': 604905,
                'name': 'GitHub — Fold comments',
                'code_url': 'https://update.greasyfork.org/scripts/604905/GitHub.user.js',
                'code_updated_at': '2026-11-11T19:12:58.000Z',
                'deleted': False,
            },
            {
                'id': 1,
                'name': 'Deleted',
                'code_url': 'https://update.greasyfork.org/scripts/1/Deleted.user.js',
                'deleted': True,
            },
            {
                'id': 2,
                'name': 'A style',
                'code_url': 'https://update.greasyfork.org/scripts/2/Style.user.css',
                'deleted': False,
            },
        ]
        answers = {
            'https://api.greasyfork.org/en/users/1663163.json': {'id': 1663163, 'name': 'Test', 'scripts': scripts},
            'https://update.greasyfork.org/scripts/606132.user.js': self.userscript('Reddit — Declutter'),
            'https://update.greasyfork.org/scripts/604905.user.js': self.userscript('GitHub — Fold comments'),
            self.FORKS_URL: self.userscript('Find active forks', '2.1.1'),
        }
        if url not in answers:
            raise installer.urllib.error.HTTPError(url, 404, 'Not Found', {}, None)
        answer = answers[url]
        return (answer if isinstance(answer, str) else json.dumps(answer)).encode()

    def test_userscripts_come_from_greasy_fork_and_raw_urls_in_one_violentmonkey_zip(self):
        self.args.profile = 'fedora'
        config = installer.manifest(ROOT / 'profiles/common/browser-extensions.yaml')
        with patch.object(installer, 'fetch', side_effect=self.greasyfork) as fetch:
            section = self.install.userscripts(config)
        self.assertEqual(self.install.failures, [])
        self.assertEqual(fetch.call_count, 4)
        links = re.findall(r'<li><a href="([^"]+)">([^<]+)</a>', section)
        self.assertEqual(
            links,
            [
                ('https://update.greasyfork.org/scripts/606132.user.js', 'Reddit — Declutter'),
                ('https://update.greasyfork.org/scripts/604905.user.js', 'GitHub — Fold comments'),
                (self.FORKS_URL, 'Find active forks'),
            ],
        )
        self.assertIn('open them all</button>', section)
        archive_path = self.install.config / 'userscripts.zip'
        self.assertIn(html.escape(str(archive_path)), section)
        with zipfile.ZipFile(archive_path) as archive:
            self.assertEqual(
                archive.namelist(),
                [
                    'Reddit — Declutter.user.js',
                    'GitHub — Fold comments.user.js',
                    'Find active forks.user.js',
                    'violentmonkey',
                ],
            )
            self.assertEqual(archive.getinfo('Reddit — Declutter.user.js').date_time, (2026, 11, 18, 15, 1, 16))
            self.assertEqual(
                archive.read('Find active forks.user.js').decode(), self.userscript('Find active forks', '2.1.1')
            )
            backup = json.loads(archive.read('violentmonkey'))
        self.assertEqual(backup['scripts']['Find active forks'], {'custom': {'lastInstallURL': self.FORKS_URL}})
        # An unchanged set of scripts leaves the zip alone.
        self.output.truncate(0)
        with patch.object(installer, 'fetch', side_effect=self.greasyfork):
            self.install.userscripts(config)
        self.assertNotIn('Write', self.output.getvalue())

    def test_userscripts_link_a_source_that_cannot_be_read(self):
        config = {'greasyfork-users': ['1663163'], 'greasyfork-sets': ['42'], 'userscript-urls': [self.FORKS_URL]}
        with patch.object(installer, 'fetch', side_effect=self.greasyfork):
            section = self.install.userscripts(config)
        self.assertEqual(len(self.install.failures), 1)
        self.assertIn('Greasy Fork script set 42', self.install.failures[0])
        self.assertIn('<a href="https://greasyfork.org/scripts?set=42">Greasy Fork script set 42</a>', section)
        self.assertIn('Find active forks', section)
        # Unreachable Greasy Fork: nothing to pack, every source linked instead.
        self.install.failures = []
        archive = self.install.config / 'userscripts.zip'
        archive.unlink()
        with patch.object(installer, 'fetch', side_effect=installer.urllib.error.URLError('offline')):
            section = self.install.userscripts(config)
        self.assertEqual(len(self.install.failures), 3)
        self.assertFalse(archive.exists())
        self.assertNotIn('Import from zip', section)
        self.assertIn('<a href="https://greasyfork.org/users/1663163">', section)

    def test_userscript_script_that_cannot_be_downloaded_stays_linked(self):
        def fetch(url):
            if url == 'https://update.greasyfork.org/scripts/604905.user.js':
                raise installer.urllib.error.URLError('reset')
            return self.greasyfork(url)

        with patch.object(installer, 'fetch', side_effect=fetch):
            section = self.install.userscripts({'greasyfork-users': ['1663163']})
        self.assertEqual(len(self.install.failures), 1)
        self.assertIn('https://update.greasyfork.org/scripts/604905.user.js', self.install.failures[0])
        self.assertIn('GitHub — Fold comments</a>', section)
        with zipfile.ZipFile(self.install.config / 'userscripts.zip') as archive:
            self.assertEqual(archive.namelist(), ['Reddit — Declutter.user.js', 'violentmonkey'])

    def test_greasy_fork_script_sets_and_single_scripts_are_read_page_by_page(self):
        def listing(number, count):
            return [
                {
                    'id': number * 1000 + n,
                    'name': f'Script {number}.{n}',
                    'code_url': f'https://example.test/{n}.user.js',
                }
                for n in range(count)
            ]

        url = 'https://api.greasyfork.org/en/scripts.json?set=7&per_page=100'
        pages = {url: listing(1, 100), url + '&page=2': listing(2, 3)}
        with patch.object(installer, 'fetch', side_effect=lambda u: json.dumps(pages[u]).encode()):
            scripts = installer.greasyfork_scripts(url)
        self.assertEqual(len(scripts), 103)
        self.assertEqual(scripts[-1]['url'], 'https://update.greasyfork.org/scripts/2002.user.js')
        single = {'id': 397171, 'name': 'Find forks', 'code_url': 'https://example.test/f.user.js'}
        with patch.object(installer, 'fetch', return_value=json.dumps(single).encode()):
            self.assertEqual(
                [s['name'] for s in installer.greasyfork_scripts('https://example.test/s.json')], ['Find forks']
            )
        sources = installer.userscript_sources({'greasyfork-sets': ['7'], 'greasyfork-scripts': ['397171']})
        self.assertEqual([source[2] for source in sources], [url, 'https://api.greasyfork.org/en/scripts/397171.json'])
        for config in (
            {'greasyfork-users': ['me']},
            {'userscript-urls': ['http://example.test/a.user.js']},
            {'userscript-urls': ['https://example.test/a.js']},
        ):
            with self.subTest(config=config), self.assertRaises(ValueError):
                installer.userscript_sources(config)

    def test_firefox_autoconfig_clones_then_pulls_and_installs_on_macos_only(self):
        app = self.home / 'Firefox.app'
        app.mkdir()
        checkout = self.install.data / 'firefox-autoconfig/firefox-memory-guard'
        self.args.profile = 'macos'
        with (
            patch.object(installer, 'FIREFOX_APP', app),
            patch.object(self.install, 'run') as run,
            patch.object(self.install, 'unduck'),
            patch.object(self.install, 'userscripts', return_value=''),
        ):
            self.install.browsers()
            checkout.mkdir(parents=True)
            self.install.browsers()
        self.assertEqual(
            [call.args for call in run.call_args_list],
            [
                ('git', 'clone', '--depth=1', 'https://github.com/g-ongenae/firefox-memory-guard.git', checkout),
                ('sh', checkout / 'autoconfig/install.sh', app),
                ('git', '-C', checkout, 'pull', '--ff-only'),
                ('sh', checkout / 'autoconfig/install.sh', app),
            ],
        )
        self.args.profile = 'fedora'
        with (
            patch.object(self.install, 'run') as run,
            patch.object(self.install, 'unduck'),
            patch.object(self.install, 'userscripts', return_value=''),
        ):
            self.install.browsers()
        run.assert_not_called()

    def test_firefox_autoconfig_skips_missing_firefox_and_reports_clone_failure(self):
        self.args.profile = 'macos'
        with (
            patch.object(installer, 'FIREFOX_APP', self.home / 'missing.app'),
            patch.object(self.install, 'run') as run,
            patch.object(self.install, 'unduck'),
            patch.object(self.install, 'userscripts', return_value=''),
        ):
            self.install.browsers()
        run.assert_not_called()
        app = self.home / 'Firefox.app'
        app.mkdir()
        failure = subprocess.CalledProcessError(1, 'git')
        with (
            patch.object(installer, 'FIREFOX_APP', app),
            patch.object(self.install, 'run', side_effect=failure),
            patch.object(self.install, 'unduck'),
            patch.object(self.install, 'userscripts', return_value=''),
        ):
            self.install.browsers()
        self.assertEqual(len(self.install.failures), 1)
        self.assertIn('firefox-memory-guard', self.install.failures[0])

    def test_unduck_policy_keeps_other_policies_and_engines(self):
        existing = {
            'policies': {
                'DisableTelemetry': True,
                'SearchEngines': {
                    'Add': [
                        {'Name': 'Other', 'URLTemplate': 'https://example.test/?q={searchTerms}'},
                        {'Name': 'Unduck', 'URLTemplate': 'https://old.example.test/?q={searchTerms}'},
                    ],
                    'Remove': ['Google'],
                    'Default': 'Other',
                },
            }
        }
        merged = json.loads(installer.with_unduck(json.dumps(existing)))
        self.assertTrue(merged['policies']['DisableTelemetry'])
        engines = merged['policies']['SearchEngines']
        self.assertEqual(engines['Add'], [existing['policies']['SearchEngines']['Add'][0], installer.UNDUCK_ENGINE])
        self.assertEqual((engines['Remove'], engines['Default']), (['Google'], 'Unduck'))
        self.assertEqual(
            json.loads(installer.with_unduck('')),
            {'policies': {'SearchEngines': {'Add': [installer.UNDUCK_ENGINE], 'Default': 'Unduck'}}},
        )

    def test_unduck_link_carries_the_backup(self):
        data, link = installer.unduck_backup()
        prefix = installer.UNDUCK_URL + '?page=settings#import='
        self.assertTrue(link.startswith(prefix))
        encoded = link[len(prefix) :]
        self.assertRegex(encoded, r'^[\w-]+$')
        backup = json.loads(base64.urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4)))
        self.assertEqual(backup, json.loads((installer.ROOT / 'profiles/common/unduck-backup.json').read_text()))
        self.assertEqual(backup['version'], 1)
        self.assertEqual(json.loads(data), backup)

    def test_macos_unduck_sets_installed_browsers_and_imports_once(self):
        applications = self.home / 'Applications'
        for name in ('Firefox', 'Google Chrome'):
            (applications / f'{name}.app').mkdir(parents=True)
        self.args.profile = 'macos'
        with patch.object(installer, 'APPLICATIONS', applications), patch.object(self.install, 'run') as run:
            self.install.unduck()
            first = [call.args for call in run.call_args_list]
            run.reset_mock()
            self.install.unduck()
        link = installer.unduck_backup()[1]
        domains = {call[2] for call in first if call[0] == 'defaults'}
        self.assertEqual(domains, {'org.mozilla.firefox', 'com.google.Chrome'})
        engines = next(call[4] for call in first if call[3] == 'SearchEngines')
        self.assertEqual(
            plistlib.loads(f'<plist version="1.0">{engines}</plist>'.encode()),
            {'Add': [installer.UNDUCK_ENGINE], 'Default': 'Unduck'},
        )
        self.assertIn(
            (
                'defaults',
                'write',
                'com.google.Chrome',
                'DefaultSearchProviderSearchURL',
                '-string',
                installer.UNDUCK_ENGINE['URLTemplate'],
            ),
            first,
        )
        self.assertEqual(
            [call for call in first if call[0] == 'open'],
            [
                ('open', '-a', applications / 'Firefox.app', link),
                ('open', '-a', applications / 'Google Chrome.app', link),
            ],
        )
        self.assertFalse(any(call.args[0] == 'open' for call in run.call_args_list))
        self.assertTrue(any(call.args[0] == 'defaults' for call in run.call_args_list))

    def test_fedora_unduck_extends_distribution_policies_and_opens_each_browser(self):
        distribution = self.home / 'distribution-policies.json'
        distribution.write_text('{"policies": {"DisableAppUpdate": true}}')
        target = self.home / 'etc/firefox/policies/policies.json'
        self.args.profile = 'fedora'
        with (
            patch.object(installer, 'FEDORA_FIREFOX_POLICIES', target),
            patch.object(installer, 'FEDORA_FIREFOX_DISTRIBUTION', distribution),
            patch.object(self.install, 'run') as run,
            patch.object(self.install, 'launch') as launch,
        ):
            self.install.unduck()
        staged = self.install.data / 'firefox-search-policies.json'
        policies = json.loads(staged.read_text())['policies']
        self.assertTrue(policies['DisableAppUpdate'])
        self.assertEqual(policies['SearchEngines']['Default'], 'Unduck')
        self.assertEqual(
            [call.args for call in run.call_args_list], [('sudo', 'install', '-D', '-m', '644', staged, target)]
        )
        link = installer.unduck_backup()[1]
        self.assertEqual(
            [call.args for call in launch.call_args_list],
            [
                ('firefox', link),
                ('flatpak', 'run', 'io.gitlab.librewolf-community', link),
                ('flatpak', 'run', 'app.zen_browser.zen', link),
            ],
        )


if __name__ == '__main__':
    unittest.main()
