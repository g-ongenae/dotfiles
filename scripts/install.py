#!/usr/bin/env python3
"""Profile installer. Standard library only; dry runs never write or use the network."""

import argparse
import ast
import base64

# Brew may upgrade and clean up this very interpreter mid-run, so preload the
# modules that hostname lookups and tarfile.open would otherwise import lazily.
import bz2  # noqa: F401
import encodings.idna  # noqa: F401
import fnmatch
import gzip  # noqa: F401
import hashlib
import html
import io
import json
import lzma  # noqa: F401
import os
import platform
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROFILES = ('macos', 'fedora', 'debian-server')
SLEEP_TARGETS = ('sleep.target', 'suspend.target', 'hibernate.target', 'hybrid-sleep.target')
STEPS = ('packages', 'shell', 'extensions', 'browsers')
APPLICATIONS = Path('/Applications')
FIREFOX_APP = APPLICATIONS / 'Firefox.app'
USERSCRIPTS_REPO = 'https://github.com/g-ongenae/userscripts'
# Greasy Fork's JSON API; greasyfork.org redirects its .json pages here.
GREASYFORK_API = 'https://api.greasyfork.org/en/'
# Ask listings for this many scripts per page; a shorter page is the last one.
GREASYFORK_PAGE = 100
UNDUCK_URL = 'https://g-ongenae.github.io/unduck/'
# Added through each Firefox-family browser's SearchEngines policy (Firefox 139+).
UNDUCK_ENGINE = {
    'Name': 'Unduck',
    'URLTemplate': UNDUCK_URL + '?q={searchTerms}',
    'Method': 'GET',
    'IconURL': UNDUCK_URL + 'search.png',
    'Description': 'Fast, local-first search with DuckDuckGo bangs.',
}
# macOS browsers read policies from user defaults in their bundle's domain, which
# leaves the signed app bundles untouched: Gatekeeper reports a quarantined app
# with an edited bundle as damaged. Firefox-family browsers combine them with a
# bundled policies.json (LibreWolf ships one); Chromium browsers apply them as
# recommended policies, which users can still change.
MACOS_FIREFOX_DOMAINS = {
    'Firefox': 'org.mozilla.firefox',
    'LibreWolf': 'net.librewolf.librewolf',
    'Zen': 'app.zen-browser.zen',
}
MACOS_CHROMIUM_DOMAINS = {
    'Google Chrome': 'com.google.Chrome',
    'Chromium': 'io.ungoogled-software.ungoogled-chromium',
}
FEDORA_FIREFOX_POLICIES = Path('/etc/firefox/policies/policies.json')
# Fedora's own defaults, which /etc/firefox/policies replaces rather than extends.
FEDORA_FIREFOX_DISTRIBUTION = Path('/usr/lib64/firefox/distribution/policies.json')
FEDORA_FLATPAK_BROWSERS = ('io.gitlab.librewolf-community', 'app.zen_browser.zen')
# An untouched copy of the previous installer's template can migrate safely.
LEGACY_HASHES = {
    '.zshenv': 'd87ed002bb307efb306258142714c1d66e332dd1b651ca317d25eafb42dddb5f',
}


def manifest(path):
    """Read our YAML subset: top-level sections containing string lists.

    Reject unsupported YAML instead of silently misreading it. No YAML runtime
    needs to be installed merely to preview the packages on a fresh machine.
    """
    result, section = {}, None
    for number, line in enumerate(path.read_text().splitlines(), 1):
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        if re.fullmatch(r'[a-z][a-z0-9-]*:', line):
            section = line[:-1]
            if section in result:
                raise ValueError(f'{path}:{number}: duplicate section')
            result[section] = []
        elif line.startswith('  - ') and section:
            value = line[4:]
            if value.startswith(('"', "'")):
                value = ast.literal_eval(value)
            elif ': ' in value or ' #' in value or value.startswith(('[', '{', '&', '*', '!')):
                raise ValueError(f'{path}:{number}: quote this string')
            if not isinstance(value, str) or not value:
                raise ValueError(f'{path}:{number}: expected a nonempty string')
            result[section].append(value)
        else:
            raise ValueError(f'{path}:{number}: expected section: or two-space-indented - string')
    return result


def detect_profile():
    if sys.platform == 'darwin':
        return 'macos'
    release = Path('/etc/os-release')
    values = dict(re.findall(r'^(\w+)=(.*)$', release.read_text(), re.MULTILINE)) if release.exists() else {}
    distro = values.get('ID', '').strip('"')
    if distro == 'fedora':
        return 'fedora'
    if distro == 'debian' and values.get('VERSION_ID', '').strip('"') == '13':
        return 'debian-server'
    return None


def tmp_in_memory(mounts=Path('/proc/mounts')):
    """Whether /tmp is currently a tmpfs mount."""
    try:
        lines = mounts.read_text().splitlines()
    except OSError:
        return False
    return any(line.split()[1:3] == ['/tmp', 'tmpfs'] for line in lines)


def fetch(url):
    if not url.startswith('https://'):
        raise ValueError('Downloads must use HTTPS')
    request = urllib.request.Request(url, headers={'User-Agent': 'dotfiles-profile-installer'})
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read()


def extract_binary(path, name):
    """Read just the requested regular file; never extract archive paths or links."""
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            entries = [p for p in archive.infolist() if Path(p.filename).name == name and not p.is_dir()]
            if len(entries) == 1:
                return archive.read(entries[0])
    elif tarfile.is_tarfile(path):
        with tarfile.open(path) as archive:
            entries = [p for p in archive.getmembers() if p.isfile() and Path(p.name).name == name]
            if len(entries) == 1:
                return archive.extractfile(entries[0]).read()
    else:
        return path.read_bytes()
    raise ValueError(f'Expected exactly one {name} binary in {path.name}')


def userscript_sources(config):
    """The manifest's userscript sources as (label, page to install from by hand, URL to read).

    The URL is a Greasy Fork API URL, or the script itself for `userscript-urls`.
    """
    sources = []
    for section, label, page, api in (
        ('greasyfork-users', 'Greasy Fork user', 'users/{}', 'users/{}.json'),
        (
            'greasyfork-sets',
            'Greasy Fork script set',
            'scripts?set={}',
            'scripts.json?set={}&per_page=' + str(GREASYFORK_PAGE),
        ),
        ('greasyfork-scripts', 'Greasy Fork script', 'scripts/{}', 'scripts/{}.json'),
    ):
        for identifier in config.get(section, []):
            if not identifier.isdigit():
                raise ValueError(f'{section}: expected a numeric Greasy Fork id, got {identifier}')
            sources.append(
                (
                    f'{label} {identifier}',
                    'https://greasyfork.org/' + page.format(identifier),
                    GREASYFORK_API + api.format(identifier),
                )
            )
    for url in config.get('userscript-urls', []):
        if not url.startswith('https://') or not url.endswith('.user.js'):
            raise ValueError(f'userscript-urls: expected an HTTPS .user.js URL, got {url}')
        sources.append((url.rsplit('/', 1)[-1], url, url))
    return sources


def greasyfork_scripts(url):
    """Read the userscripts of a Greasy Fork user, script set or single script.

    Each is a dict with its name, its short install URL and when its code last
    changed. Deleted scripts and user styles are left out.
    """
    data = json.loads(fetch(url))
    if isinstance(data, list):  # a listing, such as a script set: read its next pages too
        page, number = data, 1
        while len(page) == GREASYFORK_PAGE:
            number += 1
            page = json.loads(fetch(f'{url}&page={number}'))
            data += page
    scripts = data if isinstance(data, list) else data.get('scripts', [data])
    return [
        {
            'name': script['name'],
            'url': f'https://update.greasyfork.org/scripts/{script["id"]}.user.js',
            'updated': script.get('code_updated_at'),
        }
        for script in scripts
        if not script.get('deleted') and script.get('code_url', '').endswith('.user.js')
    ]


def userscript_name(code, fallback):
    """The `@name` of a userscript, or `fallback` when its header has none."""
    match = re.search(r'^//\s*@name\s+(.+?)\s*$', code.split('==/UserScript==', 1)[0], re.MULTILINE)
    return match.group(1) if match else fallback


def violentmonkey_backup(scripts):
    """A zip that Violentmonkey's import installs in one go, without a dialog per script.

    It holds the `.user.js` files of a Violentmonkey backup plus its `violentmonkey`
    entry, which records each script's install URL for scripts whose header has
    no `@downloadURL`, so that every script keeps updating. Entries carry the time
    the code last changed, not the time of this run, so an unchanged set of
    scripts gives the same file.
    """
    stream, entries = io.BytesIO(), {}
    with zipfile.ZipFile(stream, 'w') as archive:
        for script in scripts:
            base = name = re.sub(r'[\\/:*?"<>|]', '-', script['name'])
            number = 1
            while name in entries:
                number += 1
                name = f'{base} ({number})'
            entries[name] = {'custom': {'lastInstallURL': script['url']}}
            numbers = [int(n) for n in re.findall(r'\d+', script.get('updated') or '')[:6]]
            info = zipfile.ZipInfo(name + '.user.js', tuple(numbers) if len(numbers) == 6 else (1980, 1, 1, 0, 0, 0))
            archive.writestr(info, script['code'], zipfile.ZIP_DEFLATED)
        archive.writestr(
            zipfile.ZipInfo('violentmonkey'), json.dumps({'scripts': entries}, indent=2, ensure_ascii=False)
        )
    return stream.getvalue()


def with_unduck(text):
    """Add Unduck to a Firefox policies.json and make it the default, keeping other policies."""
    data = json.loads(text) if text.strip() else {}
    engines = data.setdefault('policies', {}).setdefault('SearchEngines', {})
    engines['Add'] = [e for e in engines.get('Add', []) if e.get('Name') != UNDUCK_ENGINE['Name']] + [UNDUCK_ENGINE]
    engines['Default'] = UNDUCK_ENGINE['Name']
    return json.dumps(data, indent=4, ensure_ascii=False) + '\n'


def plist_value(value):
    """A value as the XML fragment `defaults write` accepts."""
    document = plistlib.dumps(value).decode()
    return document[document.index('<plist version="1.0">') + 21 : document.rindex('</plist>')].strip()


def unduck_backup():
    """The bangs backup, compacted, and the Unduck link that imports it in a browser."""
    data = json.dumps(
        json.loads((ROOT / 'profiles/common/unduck-backup.json').read_text()), separators=(',', ':'), ensure_ascii=False
    ).encode()
    return data, UNDUCK_URL + '?page=settings#import=' + base64.urlsafe_b64encode(data).decode().rstrip('=')


def migrate_startup(filename, text):
    if hashlib.sha256(text.encode()).hexdigest() == LEGACY_HASHES.get(filename):
        return ''
    return text


class Installer:
    def __init__(self, args):
        self.args = args
        self.home = args.home.expanduser().resolve()
        self.config = self.home / '.config/dotfiles'
        self.data = self.home / '.local/share/dotfiles'
        self.bin = self.home / '.local/bin'
        self.identity = ROOT / '.gitconfig.local'
        self.common = manifest(ROOT / 'profiles/common/packages.yaml')
        self.profile = {} if args.profile == 'macos' else manifest(ROOT / f'profiles/{args.profile}/packages.yaml')
        self.env = os.environ.copy()
        # Set HOME only in child-process environments; never alter the agent's environment.
        self.env['HOME'] = str(self.home)
        self.env['PATH'] = str(self.bin) + os.pathsep + self.env.get('PATH', '/usr/bin:/bin')
        if args.profile == 'macos':
            self.env['PATH'] += (
                ':/opt/homebrew/bin:/usr/local/bin:/Applications/Visual Studio Code.app/Contents/Resources/app/bin'
            )
        self.env['FNM_DIR'] = str(self.home / '.local/share/fnm')
        self.env['PATH'] += os.pathsep + self.env['FNM_DIR']
        self.failures = []
        self.notices = []

    def run(self, *argv, cwd=None, capture=False, env=None):
        argv = [str(x) for x in argv]
        print('+ ' + shlex.join(argv), flush=True)
        if not self.args.apply:
            return ''
        return (
            subprocess.run(
                argv, cwd=cwd, env=env or self.env, check=True, stdout=subprocess.PIPE if capture else None, text=True
            ).stdout
            or ''
        )

    def sudo(self, *argv):
        return self.run('sudo', *argv)

    def launch(self, *argv):
        """Start a GUI program in the background; Linux browsers otherwise block until closed."""
        argv = [str(x) for x in argv]
        print('+ ' + shlex.join(argv) + ' &', flush=True)
        if self.args.apply:
            subprocess.Popen(
                argv,
                env=self.env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )

    def write(self, path, content, executable=False):
        content = content.encode() if isinstance(content, str) else content
        if path.is_file() and not path.is_symlink() and path.read_bytes() == content:
            return
        print(f'Write {path}' + (' (backup existing file)' if path.exists() or path.is_symlink() else ''))
        if not self.args.apply:
            return
        if path.exists() or path.is_symlink():
            if path.is_dir():
                raise ValueError(f'Refusing to replace directory {path}')
            old = path.read_bytes() if path.exists() else str(path.readlink()).encode()
            digest = hashlib.sha256(old).hexdigest()[:16]
            try:
                backup_name = str(path.relative_to(self.home)).replace('/', '__')
            except ValueError:
                backup_name = 'external__' + hashlib.sha256(str(path).encode()).hexdigest()[:16]
            backup = self.data / 'backups' / (backup_name + '.' + digest)
            backup.parent.mkdir(parents=True, exist_ok=True)
            if not backup.exists():
                backup.write_bytes(old)
                backup.chmod(0o600)
            print(f'  Backup: {backup}')
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            stream.write(content)
            temporary = Path(stream.name)
        temporary.chmod(0o755 if executable else 0o600)
        temporary.replace(path)  # replaces a symlink, never its target

    def hook(self, path, body, prepend=False, label='managed'):
        start, end = f'# >>> dotfiles {label} >>>', f'# <<< dotfiles {label} <<<'
        text = path.read_text() if path.exists() else ''
        text = migrate_startup(path.name, text)  # write() backs up the original
        if text.count(start) != text.count(end) or text.count(start) > 1:
            raise ValueError(f'Malformed managed block in {path}; refusing to overwrite')
        if start in text:
            text = re.sub(re.escape(start) + r'.*?' + re.escape(end) + r'\n?', '', text, flags=re.DOTALL)
        block = start + '\n' + body.rstrip() + '\n' + end + '\n'
        self.write(path, block + text if prepend else text.rstrip() + '\n' + block)

    def preflight_shell(self):
        for filename in ('.zshenv', '.bashrc', '.bash_profile'):
            path = self.home / filename
            if not path.exists():
                continue
            # Legacy Bash profiles are no longer migrated, only refused: a
            # machine still carrying one is handled by hand.
            text = migrate_startup(filename, path.read_text())
            if re.search(
                r'^[^#\n]*(?:ZDOTDIR\s*=|/(?:run|system)/(?:\{?env|alias|\.zshrc)|CURRENT_SCRIPT=\$BASH_SOURCE|for completion_file in)',
                text,
                re.MULTILINE,
            ):
                raise ValueError(
                    f'{path} has customized legacy startup/ZDOTDIR settings. Back it up and remove those settings before applying the shell step.'
                )

    def ensure_identity(self):
        fields = (
            ('user.name', 'Name'),
            ('user.email', 'Email'),
            ('github.user', 'GitHub username'),
            ('gitlab.user', 'GitLab username'),
            ('bitbucket.user', 'Bitbucket username'),
        )
        if self.identity.exists():
            missing = []
            for key, _ in fields:
                result = subprocess.run(
                    ('git', 'config', '--file', str(self.identity), '--get', key),
                    env=self.env,
                    capture_output=True,
                    text=True,
                )
                if result.returncode or not result.stdout.strip():
                    missing.append(key)
            if missing:
                raise ValueError(f'{self.identity} is missing: {", ".join(missing)}')
            if self.args.apply and not self.identity.is_symlink():
                self.identity.chmod(0o600)
            return
        print(f'Create private Git identity: {self.identity}')
        if not self.args.apply:
            return
        if not sys.stdin.isatty():
            raise ValueError(
                f'{self.identity} is missing; run the shell step from an interactive terminal to create it'
            )
        values = {}
        for key, label in fields:
            current = subprocess.run(
                ('git', 'config', '--global', '--get', key), env=self.env, capture_output=True, text=True
            ).stdout.strip()
            prompt = f'{label}' + (f' [{current}]' if current else '') + ': '
            value = input(prompt).strip() or current
            if not value or '\n' in value or '\r' in value:
                raise ValueError(f'{label} cannot be empty or contain a newline')
            values[key] = value
        content = (
            '[user]\n'
            f'  name = {json.dumps(values["user.name"], ensure_ascii=False)}\n'
            f'  email = {json.dumps(values["user.email"], ensure_ascii=False)}\n\n'
            '[github]\n'
            f'  user = {json.dumps(values["github.user"], ensure_ascii=False)}\n\n'
            '[gitlab]\n'
            f'  user = {json.dumps(values["gitlab.user"], ensure_ascii=False)}\n\n'
            '[bitbucket]\n'
            f'  user = {json.dumps(values["bitbucket.user"], ensure_ascii=False)}\n'
        )
        self.write(self.identity, content)

    def release(self, spec, kind='binary'):
        repo, name, pattern = shlex.split(spec)
        arch = platform.machine()
        arch = {'arm64': 'aarch64', 'amd64': 'x86_64'}.get(arch, arch)
        if arch not in ('x86_64', 'aarch64'):
            raise ValueError(f'Unsupported release architecture: {arch}')
        if name == 'proxyman' and arch != 'x86_64':
            raise ValueError(f'{name} does not publish an ARM Linux AppImage')
        if name == 't3-code' and arch != 'x86_64':
            # Upstream publishes an ARM AppImage, but `t3 update` only fetches the x86_64 one.
            raise ValueError(f'{name} is installed on x86_64 Linux only')
        pattern = pattern.format(
            arch=arch,
            arm='arm64' if arch == 'aarch64' else arch,
            debarch='arm64' if arch == 'aarch64' else 'amd64',
            fnm='arm64' if arch == 'aarch64' else 'linux',
        )
        print(f'Latest release: {repo} / {pattern} -> {name} ({kind})')
        if not self.args.apply:
            return
        release = json.loads(fetch(f'https://api.github.com/repos/{repo}/releases/latest'))
        assets = release['assets']
        matches = [a for a in assets if fnmatch.fnmatchcase(a['name'], pattern)]
        if len(matches) != 1:
            raise ValueError(f'{repo}: expected one asset matching {pattern}, found {len(matches)}')
        asset = matches[0]
        content = fetch(asset['browser_download_url'])
        digest = asset.get('digest') or ''
        expected = digest.removeprefix('sha256:') if digest.startswith('sha256:') else ''
        checksum = next((a for a in assets if a['name'] == asset['name'] + '.sha256'), None)
        if not expected and checksum:
            expected = fetch(checksum['browser_download_url']).decode().split()[0]
        actual = hashlib.sha256(content).hexdigest()
        if expected and actual != expected:
            raise ValueError(f'Checksum mismatch for {repo}/{asset["name"]}')
        if not expected:
            print(f'  No upstream SHA-256 provided; HTTPS download SHA-256: {actual}')
        with tempfile.TemporaryDirectory(prefix='dotfiles-release-') as directory:
            path = Path(directory) / asset['name']
            path.write_bytes(content)
            if kind == 'rpm':
                self.sudo('dnf', 'install', '-y', path)
            elif kind == 'appimage':
                self.write(self.bin / name, content, executable=True)
                self.write(
                    self.home / '.local/share/applications' / f'{name}.desktop',
                    f'[Desktop Entry]\nType=Application\nName=Proxyman\nExec="{self.bin / name}" %U\nTerminal=false\nCategories=Development;\n',
                )
            else:
                self.write(self.bin / name, extract_binary(path, name), executable=True)
                if name == 'uv':
                    self.write(self.bin / 'uvx', extract_binary(path, 'uvx'), executable=True)
        self.write(
            self.data / 'versions' / (repo.replace('/', '__') + '.json'),
            json.dumps({'tag': release['tag_name'], 'asset': asset['name'], 'sha256': actual}, indent=2) + '\n',
        )

    def source_tool(self, tool):
        print(f'Install source tool: {tool}')
        if not self.args.apply:
            return
        if tool == 'zsh-completions':
            dest = self.data / 'zsh-completions'
            if dest.exists():
                self.run('git', '-C', dest, 'pull', '--ff-only')
            else:
                self.run('git', 'clone', '--depth=1', 'https://github.com/zsh-users/zsh-completions.git', dest)
        elif tool == 'zsh-lovers':
            self.write(self.data / 'docs/zsh-lovers.html', fetch('https://grml.org/zsh/zsh-lovers.html'))
        elif tool == 'git-latest':
            refs = self.run('git', 'ls-remote', '--tags', 'https://github.com/git/git.git', capture=True)
            tags = re.findall(r'refs/tags/(v\d+\.\d+\.\d+)$', refs, re.MULTILINE)
            if not tags:
                raise ValueError('Cannot resolve latest stable Git tag')
            tag = max(tags, key=lambda s: tuple(map(int, s[1:].split('.'))))
            current = (
                subprocess.run([str(self.bin / 'git'), '--version'], capture_output=True, text=True).stdout.strip()
                if (self.bin / 'git').exists()
                else ''
            )
            if current == 'git version ' + tag[1:]:
                return
            with tempfile.TemporaryDirectory(prefix='dotfiles-git-') as directory:
                self.run('git', 'clone', '--depth=1', '--branch', tag, 'https://github.com/git/git.git', directory)
                self.run(
                    'make', f'-j{min(os.cpu_count() or 2, 8)}', f'prefix={self.home / ".local"}', 'all', cwd=directory
                )
                self.run('make', f'prefix={self.home / ".local"}', 'install', cwd=directory)
        else:
            raise ValueError(f'Unknown source tool {tool}')

    def node(self):
        self.run('fnm', 'install', '--lts')
        self.run('fnm', 'default', 'lts-latest')
        if self.args.apply:
            # fnm exec's child gets the selected Node without shell eval.
            output = self.run(
                'fnm', 'exec', '--log-level=quiet', '--using=lts-latest', 'node', '-p', 'process.execPath', capture=True
            )
            self.env['PATH'] = str(Path(output.strip()).parent) + os.pathsep + self.env['PATH']
            # Keep global tools with fnm even if an old npmrc/manager overrides
            # npm's prefix; otherwise pnpm can still fall through to Volta.
            self.env['npm_config_prefix'] = str(Path(output.strip()).parent.parent)
            self.env.pop('NPM_CONFIG_PREFIX', None)
            self.write(
                self.config / 'node-path.sh',
                'dotfiles_prepend_path ' + shlex.quote(str(Path(output.strip()).parent)) + '\n',
            )
        packages = manifest(ROOT / 'profiles/common/npm-packages.yaml')
        selected = packages['common'] + packages.get(self.args.profile, [])
        self.run('npm', 'install', '--global', *selected)
        agents = self.common['agents'] + self.common.get(self.args.profile + '-agents', [])
        if 'claude' in agents:
            # Native installer, downloaded to disk and run only in --apply mode.
            print('Install Claude Code: https://claude.ai/install.sh (stable)')
            if self.args.apply:
                with tempfile.TemporaryDirectory(prefix='dotfiles-claude-') as directory:
                    installer = Path(directory) / 'install.sh'
                    installer.write_bytes(fetch('https://claude.ai/install.sh'))
                    self.run('bash', installer, 'stable')
        if 'codex' in agents:
            self.run('npm', 'install', '--global', '@openai/codex')
        if 'antigravity' in agents:
            self.antigravity()

    def antigravity(self):
        print('Install Antigravity CLI from the official native release manifest')
        if not self.args.apply:
            return
        arch = {'x86_64': 'amd64', 'amd64': 'amd64', 'arm64': 'arm64', 'aarch64': 'arm64'}.get(
            platform.machine().lower()
        )
        if not arch:
            raise ValueError('Antigravity CLI requires x86_64 or arm64')
        system = 'darwin' if self.args.profile == 'macos' else 'linux'
        # Source and SHA-512 verification match Google's cli/install.sh. Install
        # the binary directly to avoid its native shell-profile editing handoff.
        base = 'https://antigravity-cli-auto-updater-974169037036.us-central1.run.app'
        release = json.loads(fetch(f'{base}/manifests/{system}_{arch}.json'))
        payload = fetch(release['url'])
        digest = hashlib.sha512(payload).hexdigest()
        if digest != release['sha512']:
            raise ValueError('Checksum mismatch for Antigravity CLI')
        with tempfile.TemporaryDirectory(prefix='dotfiles-antigravity-') as directory:
            archive = Path(directory) / 'release'
            archive.write_bytes(payload)
            self.write(self.bin / 'agy', extract_binary(archive, 'antigravity'), executable=True)
        self.write(
            self.data / 'versions/antigravity.json',
            json.dumps({'version': release['version'], 'url': release['url'], 'sha512': digest}, indent=2) + '\n',
        )

    def stack_skills(self):
        data_dir = Path(self.env.get('XDG_DATA_HOME') or self.home / '.local/share')
        checkout = Path(self.env.get('STACK_DIR') or data_dir / 'stack').absolute()
        if not (checkout / '.git').exists():
            self.run('git', 'clone', 'https://github.com/g-ongenae/stack.git', checkout)
        self.run('python3', checkout / 'install.py', '--target', 'both')

    def vendor_packages(self):
        for entry in self.profile.get('repositories', []):
            url, destination = shlex.split(entry)
            source = self.data / 'repositories' / Path(destination).name
            print(f'Download repository configuration: {url}')
            self.write(source, fetch(url) if self.args.apply else b'')
            self.sudo('install', '-D', '-m', '644', source, destination)
        packages = self.profile.get('vendor-packages', [])
        if packages:
            if self.args.profile == 'debian-server':
                self.sudo('apt-get', 'update')
                self.sudo('apt-get', 'install', '-y', *packages)
            else:
                self.sudo('dnf', 'install', '--refresh', '-y', *packages)
        for service in self.profile.get('services', []):
            self.sudo('systemctl', 'enable', '--now', service)

    def debian_system(self):
        """System services and memory settings for the Debian builder."""
        self.sudo(
            'install',
            '-D',
            '-m',
            '755',
            ROOT / 'scripts/wakeonlan.py',
            '/usr/local/libexec/dotfiles-wakeonlan.py',
        )
        self.sudo(
            'install',
            '-m',
            '644',
            ROOT / 'profiles/debian-server/dotfiles-wakeonlan.service',
            '/etc/systemd/system/dotfiles-wakeonlan.service',
        )
        self.sudo('systemctl', 'daemon-reload')
        self.sudo('systemctl', 'enable', '--now', 'dotfiles-wakeonlan.service')
        # Debian 13 mounts /tmp as a tmpfs of half the RAM, which agents and
        # build caches fill within days. Masking the unit leaves /tmp on the
        # root filesystem from the next boot; the 10-day cleanup still applies.
        self.sudo('systemctl', 'mask', 'tmp.mount')
        if tmp_in_memory():
            self.notices.append('/tmp is still in memory; reboot to move it onto disk.')
        # zswap in front of the existing disk swap; applied now and at every boot.
        self.sudo(
            'install',
            '-m',
            '644',
            ROOT / 'profiles/debian-server/dotfiles-zswap.conf',
            '/etc/tmpfiles.d/dotfiles-zswap.conf',
        )
        self.sudo('systemd-tmpfiles', '--create', '/etc/tmpfiles.d/dotfiles-zswap.conf')
        # A builder must stay reachable over SSH, Tailscale and T3 Connect. A
        # user service cannot hold a sleep inhibitor without an active session,
        # so prevent sleep outright instead.
        self.sudo(
            'install',
            '-D',
            '-m',
            '644',
            ROOT / 'profiles/debian-server/dotfiles-no-sleep.conf',
            '/etc/systemd/logind.conf.d/dotfiles-no-sleep.conf',
        )
        self.sudo('systemctl', 'mask', *SLEEP_TARGETS)

    def packages(self):
        if self.args.profile == 'macos':
            brew = shutil.which('brew')
            if not brew:
                brew = next((p for p in ('/opt/homebrew/bin/brew', '/usr/local/bin/brew') if Path(p).exists()), None)
            if not brew:
                if self.args.apply:
                    raise ValueError('Install Homebrew from https://brew.sh first, then rerun.')
                brew = 'brew'
            self.env['PATH'] = str(Path(brew).parent) + os.pathsep + self.env['PATH']
            self.run(brew, 'update')
            self.run(brew, 'bundle', '--file', ROOT / 'profiles/macos/Brewfile')
            if getattr(self.args, 'update', False):
                self.run(brew, 'upgrade')
                self.run(brew, 'cleanup')
            else:
                self.run(brew, 'upgrade', 'git')
            # The previous profile shadowed Apple's SSH client with Homebrew
            # OpenSSH, which cannot read UseKeychain. Unlink after upgrades too,
            # since upgrading an old installed copy can restore its symlinks.
            installed_formulae = self.run(brew, 'list', '--formula', capture=True).splitlines()
            if not self.args.apply or 'openssh' in installed_formulae:
                self.run(brew, 'unlink', 'openssh')
            # LibreWolf's unsigned macOS build otherwise appears damaged on
            # first launch. Also repair already-installed copies on reruns.
            # https://librewolf.net/docs/faq/#why-is-librewolf-marked-as-broken
            if not self.args.apply or Path('/Applications/LibreWolf.app').is_dir():
                self.run('/usr/bin/xattr', '-dr', 'com.apple.quarantine', '/Applications/LibreWolf.app')
            # Zen's cask leaves Finder metadata on files inside the bundle, which
            # fails strict signature checks, so macOS reports the quarantined app
            # as damaged. Unlike quarantine, it is not part of Gatekeeper's checks.
            if not self.args.apply or (APPLICATIONS / 'Zen.app').is_dir():
                self.run('/usr/bin/xattr', '-dr', 'com.apple.FinderInfo', APPLICATIONS / 'Zen.app')
            self.env['PATH'] = '/Applications/Visual Studio Code.app/Contents/Resources/app/bin:' + self.env['PATH']
        else:
            manager = 'apt-get' if self.args.profile == 'debian-server' else 'dnf'
            self.sudo(manager, 'update' if manager == 'apt-get' else 'makecache')
            self.sudo(manager, 'install', '-y', *self.profile['native'])
            if self.args.profile == 'debian-server':
                self.debian_system()
            self.vendor_packages()
            for spec in self.common['linux-releases']:
                self.release(spec)
            for spec in self.profile.get('binary-releases', []):
                self.release(spec)
            for spec in self.common['linux-go']:
                env = dict(self.env, GOBIN=str(self.bin))
                self.run('go', 'install', spec, env=env)
            for tool in self.common['linux-source']:
                self.source_tool(tool)
            for copr in self.profile.get('copr', []):
                self.sudo('dnf', 'copr', 'enable', '-y', copr)
            if self.profile.get('copr-packages'):
                self.sudo('dnf', 'install', '-y', *self.profile['copr-packages'])
            for spec in self.profile.get('rpm-releases', []):
                self.release(spec, 'rpm')
            for spec in self.profile.get('appimage-releases', []):
                self.release(spec, 'appimage')
            if self.profile.get('flatpak'):
                self.run(
                    'flatpak',
                    'remote-add',
                    '--user',
                    '--if-not-exists',
                    'flathub',
                    'https://flathub.org/repo/flathub.flatpakrepo',
                )
                self.run('flatpak', 'install', '--user', '--noninteractive', '-y', 'flathub', *self.profile['flatpak'])
        for tool in self.common['uv'] + self.profile.get('uv', []):
            self.run('uv', 'tool', 'install', '--upgrade', tool)
        if getattr(self.args, 'update', False):
            self.run('tldr', '--update')
        self.node()
        self.stack_skills()

    def shell(self):
        self.preflight_shell()
        self.ensure_identity()
        session = (
            f'export DOTFILES_DIR={shlex.quote(str(ROOT))}\nexport DOTFILES_PROFILE={shlex.quote(self.args.profile)}\n'
        )
        self.write(self.config / 'session.sh', session)
        hook = 'if [ -r "$HOME/.config/dotfiles/session.sh" ]; then\n  . "$HOME/.config/dotfiles/session.sh"\n  . "$DOTFILES_DIR/shell/common/init.sh"\nfi'
        self.hook(self.home / '.zshenv', hook)
        self.hook(
            self.home / '.zshrc',
            hook + '\nif [ -n "${DOTFILES_DIR:-}" ]; then\n  . "$DOTFILES_DIR/shell/interactive/init.zsh"\nfi',
        )
        # User startup snippets can overwrite DOTFILES_DIR/PATH. Restore the
        # installed session immediately before loading prompt integrations.
        bash_hook = (
            'case $- in\n  *i*)\n'
            + hook
            + '\n    if [ -n "${DOTFILES_DIR:-}" ]; then\n      . "$DOTFILES_DIR/shell/interactive/init.bash"\n    fi\n    ;;\nesac'
        )
        # Debian's .bashrc returns early over SSH; put only environment above it.
        self.hook(self.home / '.bashrc', hook, prepend=True, label='environment')
        self.hook(self.home / '.bashrc', bash_hook)
        login = self.home / '.bash_profile'
        if not login.exists():
            self.write(
                login,
                '# Preserve distribution login setup.\nif [ -r "$HOME/.profile" ]; then\n  . "$HOME/.profile"\nfi\n',
            )
        self.hook(login, hook + '\n' + bash_hook)
        # Preserve unrelated global settings; the ignored identity include wins.
        gitconfig = (
            '[include]\n  path = ' + json.dumps(str(ROOT / 'git/.gitconfig'), ensure_ascii=False) + '\n'
            '[include]\n  path = ' + json.dumps(str(self.identity), ensure_ascii=False) + '\n'
            '[core]\n  excludesFile = '
            + json.dumps(str(ROOT / 'git/.gitignore_global'), ensure_ascii=False)
            + '\n  editor = vim\n'
        )
        if self.args.profile != 'debian-server':
            gitconfig += '[core]\n  editor = ' + ('code' if self.args.profile == 'macos' else 'codium') + ' --wait\n'
        gitconfig += '[alias]\n  ci = !gh run list --limit 5\n'
        if self.args.profile == 'debian-server':
            gitconfig += '  open = !gh repo view\n  k = !gh repo view\n'
        else:
            gitconfig += '  open = !gh repo view --web\n'
            gitconfig += (
                '  k = '
                + json.dumps('!open -a "GitHub Desktop"' if self.args.profile == 'macos' else '!github-desktop')
                + '\n'
            )
        self.write(self.config / 'gitconfig', gitconfig)
        global_git = self.home / '.gitconfig'
        if global_git.is_symlink() and global_git.resolve() == ROOT / 'git/.gitconfig':
            self.write(global_git, '')
        self.hook(global_git, '[include]\n  path = ' + json.dumps(str(self.config / 'gitconfig'), ensure_ascii=False))
        if self.args.profile == 'macos':
            self.write(self.home / '.finicky.js', (ROOT / 'apps/finicky.template.js').read_bytes())
        self.run(
            'git',
            'submodule',
            'update',
            '--init',
            '--',
            'zsh/plugins/zsh-autosuggestions',
            'zsh/plugins/zsh-syntax-highlighting',
            'zsh/plugins/nx-completion',
            'zsh/plugins/jq',
            cwd=ROOT,
        )

    def extensions(self):
        if self.args.profile == 'debian-server':
            print('Server profile: no desktop editor extensions.')
            return
        command = 'code' if self.args.profile == 'macos' else 'codium'
        if self.args.apply and not shutil.which(command, path=self.env['PATH']):
            raise ValueError(f'{command} is missing; install packages first')
        if self.args.apply:
            output = self.run(
                'fnm', 'exec', '--log-level=quiet', '--using=default', 'node', '-p', 'process.execPath', capture=True
            )
            self.env['PATH'] = str(Path(output.strip()).parent) + os.pathsep + self.env['PATH']
        config = manifest(ROOT / 'profiles/common/vscode-extension.yaml')
        installed = set()
        if self.args.apply:
            installed = {
                extension.casefold() for extension in self.run(command, '--list-extensions', capture=True).splitlines()
            }
        for extension in config['common'] + config.get(self.args.profile, []):
            if extension.casefold() in installed:
                print(f'Skip installed extension: {extension}')
                continue
            try:
                self.run(command, '--install-extension', extension)
            except subprocess.CalledProcessError:
                self.failures.append(f'Extension unavailable or incompatible: {extension} ({command})')
        for spec in config.get('source', []):
            repo, commit = shlex.split(spec)
            print(f'Build unpublished extension: {repo}@{commit}')
            if self.args.apply:
                with tempfile.TemporaryDirectory(prefix='dotfiles-vsix-') as directory:
                    self.run('git', 'clone', f'https://github.com/{repo}.git', directory)
                    self.run('git', 'checkout', '--detach', commit, cwd=directory)
                    self.run('npm', 'ci', cwd=directory)
                    vsix = Path(directory) / 'extension.vsix'
                    self.run('npx', '--yes', '@vscode/vsce', 'package', '--out', vsix, cwd=directory)
                    self.run(command, '--install-extension', vsix)

    def browsers(self):
        if self.args.profile == 'debian-server':
            print('Server profile: no browser extensions or GUI browser setup.')
            return
        config = manifest(ROOT / 'profiles/common/browser-extensions.yaml')
        slugs = config['firefox'] + (config.get('fedora-firefox', []) if self.args.profile == 'fedora' else [])
        links = [(slug, 'https://addons.mozilla.org/firefox/addon/' + slug + '/') for slug in slugs]
        text = '<!doctype html><meta charset="utf-8"><title>Browser extensions</title><h1>Firefox, LibreWolf and Zen</h1><p>Open these links in each browser and confirm installation.</p><ul>'
        text += (
            ''.join(f'<li><a href="{html.escape(url)}">{html.escape(name)}</a></li>' for name, url in links) + '</ul>'
        )
        text += '<h2>Unpublished</h2><p>Not on addons.mozilla.org: follow the README to load the extension, or sign it as an unlisted add-on.</p><ul>'
        text += (
            ''.join(
                f'<li><a href="https://github.com/{html.escape(repo)}">{html.escape(repo)}</a></li>'
                for repo in config.get('firefox-source', [])
            )
            + '</ul>'
        )
        text += self.userscripts(config)
        if self.args.profile == 'macos':
            text += '<h1>Chrome and Chromium</h1><ul>'
            text += (
                ''.join(
                    f'<li><a href="https://chromewebstore.google.com/detail/{identifier}">{label}</a></li>'
                    for identifier, label in zip(
                        config['chromium'], ('github-mermaid-jsdoc-viewer', 'pr-review-collector')
                    )
                )
                + '</ul>'
            )
        if self.args.profile == 'fedora':
            text += (
                '<p>Open Switchyard after installation to configure routing and select it as your default browser.</p>'
            )
        text += '<h1>Unduck</h1><p>The browsers step makes <a href="https://github.com/g-ongenae/unduck">Unduck</a> the default search engine'
        if self.args.profile == 'fedora':
            text += ' of Firefox. In the LibreWolf and Zen Flatpaks, open Unduck, right-click the address bar, choose <b>Add “Unduck”</b>, then select it as the default search engine in the settings.'
        else:
            text += ' of every browser.'
        text += f' It also opens this link in each browser when the bangs backup changes; open it again to restore your bangs there: <a href="{html.escape(unduck_backup()[1])}">Import Unduck bangs</a></p>'
        self.write(self.config / 'browser-extensions.html', text + '\n')
        if self.args.profile == 'macos':
            self.firefox_autoconfig(config.get('macos-firefox-autoconfig', []))
        self.unduck()
        # Generate, do not deploy system/browser policies to unknown profile paths.
        if self.args.firefox_policy:
            policy = self.config / 'firefox-policies.json'
            print(f'Generate Firefox policy at {policy} using AMO extension IDs')
            if self.args.apply:
                settings = {}
                for slug in slugs:
                    addon = json.loads(fetch(f'https://addons.mozilla.org/api/v5/addons/addon/{slug}/'))
                    settings[addon['guid']] = {
                        'installation_mode': 'normal_installed',
                        'install_url': addon['current_version']['file']['url'],
                    }
                self.write(policy, json.dumps({'policies': {'ExtensionSettings': settings}}, indent=2) + '\n')

    def userscripts(self, config):
        """Fetch the manifest's userscripts, pack them for Violentmonkey, and return the page section.

        Only --apply reads the sources. A source or script that cannot be read is
        reported and linked from the page, so it can still be installed by hand.
        """
        archive = self.config / 'userscripts.zip'
        scripts, unread = [], []
        for label, page, url in userscript_sources(config):
            print(f'Fetch userscripts: {url}')
            if not self.args.apply:
                unread.append((label, page))
                continue
            try:
                if url == page:  # a .user.js URL outside Greasy Fork
                    code = fetch(url).decode()
                    found = [{'name': userscript_name(code, label), 'url': url, 'code': code}]
                else:
                    found = greasyfork_scripts(url)
            except (OSError, ValueError) as error:
                unread.append((label, page))
                self.failures.append(
                    f'Cannot read {label} ({error}); install its userscripts from {page}, or rerun the browsers step'
                )
                continue
            known = {script['url'] for script in scripts}
            scripts += [script for script in found if script['url'] not in known]
        for script in scripts:
            try:
                if 'code' not in script:
                    script['code'] = fetch(script['url']).decode() if self.args.apply else ''
            except (OSError, ValueError) as error:
                self.failures.append(
                    f'Cannot download {script["name"]} ({error}); install it from {script["url"]}, or rerun the browsers step'
                )
        packed = [script for script in scripts if script.get('code')]
        if packed or not self.args.apply:
            self.write(archive, violentmonkey_backup(packed) if self.args.apply else b'')
        text = (
            f'<h2>Userscripts</h2><p>From <a href="{USERSCRIPTS_REPO}">g-ongenae/userscripts</a> and Greasy Fork. '
            'Install Violentmonkey first.</p>'
        )
        if packed:
            text += (
                '<p><b>All at once:</b> open Violentmonkey&#39;s dashboard, then <b>Settings</b>, <b>Backup and maintenance</b>, '
                f'<b>Import from zip</b>, and choose <code>{html.escape(str(archive))}</code>. It installs every script below '
                'without a dialog per script, and each one keeps updating from where it came from.</p>'
            )
        if scripts:
            text += (
                '<p><b>One by one:</b> open each link and confirm Violentmonkey&#39;s install dialog, or '
                '<button onclick="document.querySelectorAll(&#39;#userscripts a&#39;).forEach(link =&gt; window.open(link.href))">'
                'open them all</button> (one tab each; allow this page&#39;s pop-ups if the browser blocks them).</p><ul id="userscripts">'
            )
            text += (
                ''.join(
                    f'<li><a href="{html.escape(script["url"])}">{html.escape(script["name"])}</a></li>'
                    for script in scripts
                )
                + '</ul>'
            )
        if unread:
            text += '<p>Not read by the last run: install their userscripts from these pages.</p><ul>'
            text += (
                ''.join(f'<li><a href="{html.escape(page)}">{html.escape(label)}</a></li>' for label, page in unread)
                + '</ul>'
            )
        return text

    def unduck(self):
        """Make Unduck the default search engine, then import its bangs into each browser.

        Unduck keeps bangs in each browser's site storage, so they are imported by
        opening a link, and only when profiles/common/unduck-backup.json changed.
        """
        engine = {
            'Name': UNDUCK_ENGINE['Name'],
            'SearchURL': UNDUCK_ENGINE['URLTemplate'],
            'IconURL': UNDUCK_ENGINE['IconURL'],
        }
        browsers = []
        if self.args.profile == 'macos':
            search_engines = plist_value({'Add': [UNDUCK_ENGINE], 'Default': UNDUCK_ENGINE['Name']})
            for name, domain in MACOS_FIREFOX_DOMAINS.items():
                app = APPLICATIONS / f'{name}.app'
                if self.args.apply and not app.is_dir():
                    continue
                browsers.append(app)
                self.run('defaults', 'write', domain, 'EnterprisePoliciesEnabled', '-bool', 'true')
                self.run('defaults', 'write', domain, 'SearchEngines', search_engines)
            for name, domain in MACOS_CHROMIUM_DOMAINS.items():
                app = APPLICATIONS / f'{name}.app'
                if self.args.apply and not app.is_dir():
                    continue
                browsers.append(app)
                self.run('defaults', 'write', domain, 'DefaultSearchProviderEnabled', '-bool', 'true')
                for key, value in engine.items():
                    self.run('defaults', 'write', domain, 'DefaultSearchProvider' + key, '-string', value)
        else:
            current = FEDORA_FIREFOX_POLICIES if FEDORA_FIREFOX_POLICIES.is_file() else FEDORA_FIREFOX_DISTRIBUTION
            staged = self.data / 'firefox-search-policies.json'
            self.write(staged, with_unduck(current.read_text() if current.is_file() else ''))
            self.sudo('install', '-D', '-m', '644', staged, FEDORA_FIREFOX_POLICIES)
        data, link = unduck_backup()
        digest = hashlib.sha256(data).hexdigest()
        stamp = self.data / 'unduck-backup.sha256'
        if stamp.is_file() and stamp.read_text().strip() == digest:
            print('Skip Unduck bang import: the backup has not changed since it was last opened')
            return
        try:
            if self.args.profile == 'macos':
                for app in browsers:
                    self.run('open', '-a', app, link)
            else:
                self.launch('firefox', link)
                for app in FEDORA_FLATPAK_BROWSERS:
                    self.launch('flatpak', 'run', app, link)
        except (OSError, subprocess.CalledProcessError) as error:
            self.failures.append(f'Cannot open the Unduck bang import ({error}); open it from the browser setup page')
            return
        self.write(stamp, digest + '\n')

    def firefox_autoconfig(self, repos):
        """Run each repository's autoconfig/install.sh against Firefox.app.

        Firefox only: LibreWolf ships its own AutoConfig file, which this would
        replace. A failure is reported instead of stopping the run.
        """
        for repo in repos:
            if self.args.apply and not FIREFOX_APP.is_dir():
                print(f'Skip {repo}: {FIREFOX_APP} is not installed')
                continue
            checkout = self.data / 'firefox-autoconfig' / repo.split('/')[-1]
            try:
                if checkout.exists():
                    self.run('git', '-C', checkout, 'pull', '--ff-only')
                else:
                    self.run('git', 'clone', '--depth=1', f'https://github.com/{repo}.git', checkout)
                self.run('sh', checkout / 'autoconfig/install.sh', FIREFOX_APP)
            except subprocess.CalledProcessError:
                self.failures.append(
                    f'Cannot install {repo} into Firefox; check the network connection, then rerun the browsers step'
                )

    def execute(self):
        print(f'Profile: {self.args.profile}; mode: {"APPLY" if self.args.apply else "DRY RUN"}; home: {self.home}')
        if self.args.apply and 'shell' in self.args.only:
            self.preflight_shell()
        for note in self.common.get('notes', []) + self.profile.get('notes', []):
            print('Note: ' + note)
        for step in self.args.only:
            getattr(self, step)()
        for notice in self.notices:
            print('Note: ' + notice)
        for failure in self.failures:
            print('ACTION REQUIRED: ' + failure, file=sys.stderr)
        if self.failures and self.args.apply:
            return 1
        print('Done.' if self.args.apply else 'Preview complete; nothing was installed or changed.')
        if self.args.apply and 'shell' in self.args.only:
            print('Start a new shell to load the configuration.')
        if 'browsers' in self.args.only and self.args.profile != 'debian-server':
            print(f'Browser setup page: {self.config / "browser-extensions.html"}')
        return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', choices=PROFILES, default=detect_profile())
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--apply', action='store_true', help='perform installation (default is a dry run)')
    mode.add_argument('--dry-run', action='store_true', help='print the plan without writes/network')
    mode.add_argument('--update', action='store_true', help='apply package updates for the detected profile')
    parser.add_argument(
        '--home',
        type=Path,
        default=Path.home(),
        help='configuration destination; package installs still affect the host',
    )
    parser.add_argument('--only', default=','.join(STEPS), help='comma-separated: packages,shell,extensions,browsers')
    parser.add_argument(
        '--firefox-policy', action='store_true', help='also generate an optional Firefox extension policy'
    )
    args = parser.parse_args(argv)
    if args.update:
        args.apply = True
        args.only = 'packages'
    if not args.profile:
        parser.error('Cannot detect a supported OS; choose --profile to preview')
    args.only = args.only.split(',')
    if any(s not in STEPS for s in args.only) or len(set(args.only)) != len(args.only):
        parser.error('--only must contain unique known steps')
    if args.apply and args.profile != detect_profile():
        parser.error('Applying a profile for a different OS is not supported; use --dry-run')
    if args.apply and os.geteuid() == 0:
        parser.error('Run as your normal user; native package steps invoke sudo as needed')
    try:
        return Installer(args).execute()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f'Installation stopped: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
