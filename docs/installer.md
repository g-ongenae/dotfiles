# Installer

Where each package comes from, what the installer does to the files you already
have, and what it deliberately leaves alone. For running it, see
[Install](../README.md#install) in the README.

- [Package choices](#package-choices)
- [Agents](#agents)
- [Tailscale](#tailscale)
- [macOS operations tools](#macos-operations-tools)
- [Where shared tools come from](#where-shared-tools-come-from)
- [Git](#git)
- [Node, fnm and pnpm](#node-fnm-and-pnpm)
- [SSH on macOS](#ssh-on-macos)
- [Headless Chromium on Debian](#headless-chromium-on-debian)
- [mitmproxy on Debian](#mitmproxy-on-debian)
- [Wake-on-LAN](#wake-on-lan)
- [Memory and /tmp on builders](#memory-and-tmp-on-builders)
- [Sleep on builders](#sleep-on-builders)
- [Browser routing on macOS](#browser-routing-on-macos)
- [Editor and browser extensions](#editor-and-browser-extensions)
- [Your existing configuration](#your-existing-configuration)
- [Backups](#backups)
- [Upstream binaries](#upstream-binaries)

## Package choices

| Component       | macOS                                                         | Fedora                                                  | Debian server                        |
| --------------- | ------------------------------------------------------------- | ------------------------------------------------------- | ------------------------------------ |
| Browser routing | [Finicky]                                                     | [Switchyard] (Flatpak)                                  | —                                    |
| Launcher        | [Vicinae] (Homebrew)                                          | [Vicinae] (COPR)                                        | —                                    |
| Browsers        | [LibreWolf], [Firefox], [Zen], [Chrome], [Ungoogled Chromium] | [LibreWolf], [Firefox], [Zen]                           | [Chromium] for headless use          |
| Editor          | [VS Code]                                                     | [VSCodium]                                              | [Vim]                                |
| Git GUI         | [GitHub Desktop]                                              | [shiftkey's GitHub Desktop]                             | —                                    |
| Proxy inspector | [Proxyman]                                                    | [Proxyman AppImage]                                     | —                                    |
| Agents          | [Claude Code], [Gemini CLI], [Antigravity CLI]                | [Codex], [Claude Code], [Gemini CLI], [Antigravity CLI] | [Codex], [Claude Code], [Gemini CLI] |
| [Tailscale]     | Standalone desktop app                                        | Official stable RPM repository                          | Official stable APT repository       |
| [T3 Code]       | npm package                                                   | npm package                                             | upstream AppImage                    |

On macOS, the Brewfile includes Vicinae only on Apple Silicon with macOS 14.4
or later, per the [Vicinae macOS requirements](https://docs.vicinae.com/install/macos#requirements).

The Fedora Flatpak list also contains [Apostrophe], [Buffer], [Drum Machine],
[Eloquent], [FocusWriter], [OBS Studio], [Sound Recorder], and [SSH Pilot].
[Flameshot] comes from dnf. Switchyard needs first-run routing setup and
selection as the default browser.

## Agents

Gemini CLI uses the
[official npm package](https://geminicli.com/docs/get-started/installation/)
with fnm's Node on every profile.

Antigravity CLI uses the native release manifest published through Google's
[official installer](https://antigravity.google/cli/install.sh) on every
profile. It verifies the release's SHA-512 checksum and installs `agy` under
`~/.local/bin`, without invoking upstream's shell-profile editing step. Run
`agy` to start the CLI; agent sign-in remains a manual first-run step.

The packages step installs [Stack](https://github.com/g-ongenae/stack) skills
for Codex and Claude Code on every profile. It clones Stack into
`${XDG_DATA_HOME:-$HOME/.local/share}/stack` on the first run and reuses the
checkout on later runs. Set `STACK_DIR` to use a different permanent checkout.
Stack links its skills into `~/.agents/skills` and `${CLAUDE_CONFIG_DIR:-$HOME/.claude}/skills`
and reports any conflicting entries. To update the skills, run `git pull --ff-only`
in the Stack checkout and rerun `./install.sh --apply --only packages` to link
any new skills.

## Tailscale

Tailscale uses the `tailscale-app` [Homebrew] cask on macOS and the
[official stable repositories](https://pkgs.tailscale.com/stable/) on Linux.

Linux enables `tailscaled` after installation; it does not run `tailscale up`,
enable Tailscale SSH, or configure routes. Join the tailnet yourself by opening
the Tailscale app on macOS or running `sudo tailscale up` on Linux.

The Debian repository key is scoped with `signed-by`, and Fedora uses upstream's
signed repository metadata configuration.

The `t3` helper shares a T3 Code service over Tailscale Serve; see
[t3.md](t3.md).

## macOS operations tools

macOS additionally installs Google Cloud, Kubernetes, Terraform, Helm,
Telepresence, minikube, Wireshark, macFUSE, Docker Desktop, Insomnia, and Volta.
Approve applications, system extensions, licenses, and any debugger
code-signing prompts yourself.

The Brewfile explicitly trusts the Telepresence, HashiCorp, Multi-Gitter and
MongoDB taps using Homebrew's
[`trusted: true` declarations](https://docs.brew.sh/Brew-Bundle-and-Brewfile#trusted).
The latter two are declared so `brew upgrade` can handle an installation you
already have; their packages and database services are not added automatically.

After Homebrew installation/upgrades, the macOS packages step removes
`com.apple.quarantine` from `/Applications/LibreWolf.app`, following the
[LibreWolf first-launch fix](https://librewolf.net/docs/faq/#why-is-librewolf-marked-as-broken).
This also repairs an existing installation when rerun. If you installed
LibreWolf in a custom application directory, apply
`xattr -dr com.apple.quarantine` to that app's path yourself.

It also removes the `com.apple.FinderInfo` metadata the Zen cask leaves on
files inside `/Applications/Zen.app`. It fails strict signature checks, so macOS
reports the quarantined app as damaged; the app's signature is unaffected. If
you already chose **Cancel** on that warning, macOS keeps blocking Zen: choose
**Open Anyway** for Zen under System Settings > Privacy & Security.

## Where shared tools come from

Shared tools use native package managers where appropriate, plus upstream Linux
releases for Starship, Atuin, eza, difftastic, skim, zoxide, fnm, uv, hadolint
and yq. Linux yh and shfmt use Go; git-plus and tldr use isolated uv tool
environments; fx uses npm. Linux zsh-completions comes from its upstream
repository and zsh-lovers is saved as HTML under `~/.local/share/dotfiles/docs/`.

Name mappings and exceptions:

- `delta` / `git-delta`, `sk` / skim, and `kubectl` / `kubernetes-cli` are
  single tools, not duplicate installations.
- Linux supplies GNU sed, grep, patch, awk, which, watch and base64 through the
  distro packages. macOS installs GNU variants; shell PATH exposes their
  unprefixed names where Homebrew provides a `gnubin` directory.
- Debian names bat and fd executables `batcat` and `fdfind`; interactive aliases
  provide `bat` and `fd`. Scripts should use the distro executable names.

## Git

Git is upgraded through Homebrew on macOS. On Linux the installer resolves the
latest stable upstream Git tag and builds it under `~/.local`, ahead of the
distro Git in PATH. It requires compiler/development packages and can take a few
minutes. It does not replace `/usr/bin/git` or build documentation.

## Node, fnm and pnpm

fnm installs the latest Node LTS and selects it as default on every profile. A
generated Node path makes that version available to noninteractive SSH/builds.
Run the packages step again after changing/removing the default Node version.

Volta is installed on macOS, but fnm's selected Node has PATH priority, and
Volta's Zsh completion comes from brew's own `_volta` through `fpath`. Global
npm packages belong to the selected Node version and are installed again when
the LTS changes.

pnpm is installed through npm alongside fnm's default Node. Global npm installs
explicitly target that Node's prefix, whatever an existing npm configuration
points at, so `command -v pnpm` resolves under fnm's Node installation. If
`node --version` and pnpm ever disagree, rerun
`./install.sh --apply --only packages` and open a new shell.

## SSH on macOS

macOS uses Apple's `/usr/bin/ssh` and `/usr/bin/ssh-add` so `UseKeychain`
settings work. After package upgrades, the packages step unlinks any Homebrew
OpenSSH so it cannot shadow them. SSH configuration and keys are preserved.

If a Homebrew SSH client is still in the way when you pull, run this from the
checkout on your Mac:

```bash
GIT_SSH_COMMAND=/usr/bin/ssh git pull --ff-only
./install.sh --apply --only packages,shell
```

Open a new terminal afterward; `command -v ssh` should show `/usr/bin/ssh`.

## Headless Chromium on Debian

The Debian npm profile includes `puppeteer-core`, paired with distro Chromium
(no separate browser download). Puppeteer Core requires an explicit
`executablePath: process.env.PUPPETEER_EXECUTABLE_PATH` when launching; the
server profile exports that variable.

For project imports, install `puppeteer-core` in that project: Node does not
resolve global npm packages as project dependencies. Run as a non-root user; the
installer does not disable Chromium's sandbox.

## mitmproxy on Debian

The Debian server packages step installs mitmproxy in an isolated uv tool
environment. Rerunning the packages step lets uv upgrade the installed tool.
Starting capture and trusting the mitmproxy CA in Chromium are separate opt-in
steps. Provisioning only manages the tool and leaves existing captures in place.

The Index and Stack integrations use this local capture interface:

- Regular HTTP proxy at `127.0.0.1:8080` while capture is running.
- Per-user systemd unit named `mitmproxy-capture.service`.
- Native mitmproxy capture files at `${XDG_STATE_HOME:-$HOME/.local/state}/mitmproxy/traffic-*.mitm`.
  Each capture session uses a fresh filename to preserve previous captures.

## Wake-on-LAN

Debian installs `wakeonlan` for sending magic packets and enables wake on
supported physical Ethernet adapters with `ethtool`. The
`dotfiles-wakeonlan.service` unit reapplies this after networking starts at
boot; it does not restart networking.

Check the results with:

```bash
journalctl -u dotfiles-wakeonlan.service
sudo ethtool <interface>            # look for `Wake-on: g`
```

Firmware/BIOS must also permit Wake-on-LAN, and the machine must retain Ethernet
power while asleep/off. If a network manager later resets the setting, rerun
`sudo systemctl start dotfiles-wakeonlan.service`.

Fedora installs only the `wol` sender; macOS skips Wake-on-LAN setup.

## Memory and /tmp on builders

Debian 13 mounts `/tmp` as a tmpfs sized to half the RAM. On a small builder,
agent scratch directories, review checkouts and Node's compile cache fill it
within days, and whatever sits there also takes RAM or swap. The Debian profile
masks `tmp.mount`, so from the next boot `/tmp` is a plain directory on the root
filesystem; `systemd-tmpfiles` still deletes files older than 10 days. The
installer does not reboot: it prints a note while `/tmp` is still in memory.

It also turns on [zswap], which keeps pages bound for the existing disk swap
compressed in RAM (`zstd`, at most 20% of RAM) and writes the coldest ones back
to disk under pressure. Disk swap and hibernation are unchanged.
`/etc/tmpfiles.d/dotfiles-zswap.conf` applies these settings immediately and at
every boot.

Check the results with:

```bash
findmnt /tmp                                # no output, or not tmpfs, after a reboot
grep -r . /sys/module/zswap/parameters      # enabled=Y, compressor=zstd
sudo grep -r . /sys/kernel/debug/zswap      # stored_pages, pool_total_size, written_back_pages
swapon --show; vmstat 5                     # disk swap use and si/so I/O
```

To roll back, run `sudo systemctl unmask tmp.mount`, delete
`/etc/tmpfiles.d/dotfiles-zswap.conf`, and reboot.

Fedora Workstation already uses zram swap and keeps `/tmp` in memory; macOS
manages both itself. Neither is changed.

[zswap]: https://docs.kernel.org/admin-guide/mm/zswap.html

## Sleep on builders

A Debian builder must stay reachable over SSH, Tailscale and T3 Connect, so the
profile stops it from sleeping. It masks `sleep.target`, `suspend.target`,
`hibernate.target` and `hybrid-sleep.target`, and installs
`/etc/systemd/logind.conf.d/dotfiles-no-sleep.conf`, which ignores idle time
and the suspend and hibernate keys. `t3 connect nosleep` is not enough there:
polkit refuses a sleep inhibitor to a user service with no active session.

To roll back, unmask those four targets and delete the logind file.

## Browser routing on macOS

The shell step copies `apps/finicky.template.js` to `~/.finicky.js`, which
[Finicky] reads to decide which browser opens a given link. Edit the template in
the checkout and rerun `./install.sh --apply --only shell` to change the rules;
editing `~/.finicky.js` directly means the next run replaces your edits, after
saving them to the backup directory.

## Editor and browser extensions

The editor manifest includes Bruno. The unpublished
[mermaid-jsdoc-viewer](https://github.com/g-ongenae/mermaid-jsdoc-viewer) is
built with npm from a pinned commit, packaged as a VSIX, and installed locally.
Update the commit in the manifest deliberately when you want a newer build.

VSCodium uses Open VSX; if an existing extension is unavailable there, the
installer reports it instead of changing the marketplace endpoint or silently
omitting it. Copilot is only selected for VS Code on macOS.

Browser installation needs confirmation in each browser. Open
`~/.config/dotfiles/browser-extensions.html` after the browsers step. It lists
uBlock Origin, SponsorBlock, Privacy Badger, PR Review Collector, GitHub
Mermaid JSDoc Viewer and Violentmonkey for Firefox/LibreWolf/Zen, plus
Switchyard on Fedora; the macOS page also has two Chrome Web Store extensions.

[Parrot](https://github.com/g-ongenae/parrot) is not published on
addons.mozilla.org, so the page links to its repository instead (the
`firefox-source` section). Follow its README to load it temporarily, or sign it
as an unlisted add-on to keep it.

Violentmonkey stays on that list, but the userscripts it runs now live in
their own repository, [g-ongenae/userscripts](https://github.com/g-ongenae/userscripts),
and are published on [Greasy Fork](https://greasyfork.org/users/1663163-guillaume-ongenae).
In `--apply` mode the browsers step reads the sources of the manifest's
userscript sections (preview mode does not touch the network):

- `greasyfork-users`: every script of these Greasy Fork users, read from
  `https://api.greasyfork.org/en/users/<id>.json`;
- `greasyfork-sets`: the scripts of Greasy Fork script sets, such as a user's
  Favorites, read from `https://api.greasyfork.org/en/scripts.json?set=<id>`.
  Greasy Fork currently answers HTTP 403 to these listings outside a browser,
  so a set is then linked from the page rather than read; list favorites in
  `greasyfork-scripts` instead;
- `greasyfork-scripts`: single Greasy Fork scripts, by id;
- `userscript-urls`: scripts published elsewhere, by their `.user.js` URL.

It downloads each script and packs them into
`~/.config/dotfiles/userscripts.zip`, in Violentmonkey's backup format. No
userscript manager installs scripts silently: from a link, Violentmonkey always
asks for a confirmation per script, and no browser policy installs
userscripts. Its backup import is the one exception, so the fastest way to
install every script is a single import: in Violentmonkey's dashboard, open
**Settings**, **Backup and maintenance**, **Import from zip**, and choose that
file. Each script keeps updating from Greasy Fork (or the URL it came from),
and importing a newer zip replaces the scripts in place. The page also lists
each script's install link, and an **open them all** button that opens one
Violentmonkey install tab per script (allow the page's pop-ups when the browser
blocks them).

A source or script that cannot be downloaded, for example when Greasy Fork is
unreachable, is reported at the end of the run and linked from the page, so it
can be installed by hand or by running the browsers step again.

Installed today:

- [Demonic Scans — Favorites](https://greasyfork.org/scripts/606012-demonic-scans-favorites)
- [GitHub — Fold comments](https://greasyfork.org/scripts/604905-github-fold-comments)
- [GitHub — Fold profile sections](https://greasyfork.org/scripts/604906-github-fold-profile-sections)
- [GitHub — Hide bots on pull requests](https://greasyfork.org/scripts/604910-github-hide-bots-on-pull-requests)
- [GitHub — Hide repositories from notifications](https://greasyfork.org/scripts/604909-github-hide-repositories-from-notifications)
- [GitHub — Hide sidebar sections](https://greasyfork.org/scripts/604908-github-hide-sidebar-sections)
- [GitHub — Hide the Agents tab](https://greasyfork.org/scripts/604907-github-hide-the-agents-tab)
- [GitHub — README tab](https://greasyfork.org/scripts/605019-github-readme-tab)
- [Google Meet — Float call controls](https://greasyfork.org/scripts/604911-google-meet-float-call-controls)
- [Google Meet — Keyboard shortcuts](https://greasyfork.org/scripts/604912-google-meet-keyboard-shortcuts)
- [Google Slides — Declutter the editor](https://greasyfork.org/scripts/604913-google-slides-declutter-the-editor)
- [Hacker News — Keyboard shortcuts](https://greasyfork.org/scripts/605852-hacker-news-keyboard-shortcuts)
- [LinkedIn — Better post composer](https://greasyfork.org/scripts/604914-linkedin-better-post-composer)
- [LinkedIn — Declutter & wide feed](https://greasyfork.org/scripts/604915-linkedin-declutter-wide-feed)
- [LinkedIn — Keyboard shortcuts](https://greasyfork.org/scripts/604916-linkedin-keyboard-shortcuts)
- [Reddit — Declutter](https://greasyfork.org/scripts/606132-reddit-declutter)
- [Slack — Declutter](https://greasyfork.org/scripts/604917-slack-declutter)
- [Slack — Fold sidebar](https://greasyfork.org/scripts/604918-slack-fold-sidebar)
- [Slack — Upload shortcut](https://greasyfork.org/scripts/604919-slack-upload-shortcut)
- [Twitch — Followed channels on the home page](https://greasyfork.org/scripts/604920-twitch-followed-channels-on-the-home-page)
- [YouTube — Fold related videos](https://greasyfork.org/scripts/604921-youtube-fold-related-videos)
- [YouTube — Subscriptions on the home page](https://greasyfork.org/scripts/604922-youtube-subscriptions-on-the-home-page)
- Find active forks, a modified copy of [Greasy Fork script 397171](https://greasyfork.org/scripts/397171)
  not published on Greasy Fork: installed from
  [its raw URL](https://raw.githubusercontent.com/g-ongenae/userscripts/main/userscripts/github/find-active-forks.user.js)

Demonic Scans — Favorites is made for a phone's browser. The zip installs it
on the computer too, where it only runs on that site; on the phone, open its
Greasy Fork page in a browser running Violentmonkey (Firefox for Android has
it).

`--firefox-policy` additionally resolves the real AMO IDs and generates
`~/.config/dotfiles/firefox-policies.json`. This optional extension policy is
**not** deployed automatically: native Firefox, LibreWolf, Zen and Flatpak builds have
different policy locations/support. Review and deploy it according to your
browser's enterprise-policy documentation. It uses `normal_installed`, leaving
users able to remove extensions. No browser profile is overwritten.

### Firefox Memory Guard (macOS)

On macOS, the browsers step also installs
[Firefox Memory Guard](https://github.com/g-ongenae/firefox-memory-guard). It
warns when a tab's process uses more than 1 GB of memory and offers to unload or
close it. It is an AutoConfig script, because regular Firefox gives extensions
no access to per-tab memory. The installer clones it into
`~/.local/share/dotfiles/firefox-autoconfig/` and updates it with `git pull` on
later runs. It then runs its
`autoconfig/install.sh` against `/Applications/Firefox.app`. Quit and reopen
Firefox to activate it.

- Only Firefox is changed: LibreWolf ships its own AutoConfig file, which this
  would replace.
- The step is skipped when Firefox is not installed. A clone or install failure
  (for example, no network) is reported at the end of the run instead of
  stopping it.
- A Firefox update can remove the installed files. Rerun
  `./install.sh --apply --only browsers` to put them back.
- The repositories come from the `macos-firefox-autoconfig` section of
  `profiles/common/browser-extensions.yaml`.

### Unduck search engine

The browsers step makes [Unduck](https://github.com/g-ongenae/unduck) the
default search engine and imports the bangs saved in
`profiles/common/unduck-backup.json`, an export from Unduck's settings page.

- On macOS, Firefox, LibreWolf and Zen receive a `SearchEngines` enterprise
  policy, and Chrome and Ungoogled Chromium the `DefaultSearchProvider*`
  policies, all written with `defaults write` to each browser's preferences
  domain. App bundles are left untouched: an edited bundle breaks its code
  signature, and macOS then reports a quarantined app as damaged. Firefox-family
  browsers combine these policies with a bundled `policies.json` (LibreWolf
  ships one). Chromium browsers apply them as recommended policies, so you can
  still pick another default.
- On Fedora, the step merges the policy into
  `/etc/firefox/policies/policies.json` (starting from Fedora's bundled
  policies, which that file replaces) and installs it with `sudo`. The LibreWolf
  and Zen Flatpaks are not configured: the setup page explains how to add Unduck
  by hand.
- Unduck keeps bangs in each browser's site storage, so no file can carry them.
  The step opens an Unduck link carrying the backup (`#import=`, base64url JSON)
  in each installed browser, and Unduck asks you to confirm the restore. This
  happens only when the backup changed since the last run, tracked in
  `~/.local/share/dotfiles/unduck-backup.sha256`; the link is also on the setup
  page.
- To change the bangs, edit them in Unduck, choose **Export**, replace
  `profiles/common/unduck-backup.json` with the download, then rerun
  `./install.sh --apply --only browsers`.

## Your existing configuration

### Git identity

Managed blocks preserve unrelated shell and Git settings. On the first shell
install, the installer asks for your name, email, and GitHub/GitLab/Bitbucket
usernames, then writes them to the ignored root file `.gitconfig.local` with
mode 0600.

A generated include supplies that identity, the current checkout path, and
profile-specific defaults. A Git-config symlink found in its place is converted
to a regular include file without changing its source.

### Your startup files

Managed startup files live at the standard `~/.bashrc`, `~/.zshenv` and
`~/.zshrc` locations, where the installer adds its managed blocks and leaves
everything else alone. An untouched stock Zsh template is migrated
automatically.

A startup file carrying a custom `ZDOTDIR` assignment, or the startup files of
the installer this one replaced, stop the shell step with an explanation
instead. Back those up and remove the old settings by hand before retrying.

macOS installs Homebrew Bash and `bash-completion@2`, which replaces the
conflicting `bash-completion` formula. Open a new terminal and run `bash` to use
it. Explicit `/bin/bash` sessions still get environment and aliases, but skip
modern prompt and completion integrations that require Bash 4.2+. Completions
load through their framework entrypoint; individual files in
`bash_completion.d` are never sourced as a startup loop.

### Keeping your own additions

Keep personal shell additions in `~/.config/dotfiles/local.bash` or `local.zsh`.
`zsh/secret/alias.zsh` and `secret/starship.toml` are loaded when present, but
are never created or committed by the installer.

## Backups

Before replacing existing content, the installer saves it under
`~/.local/share/dotfiles/backups/` with restrictive permissions. Names contain
the original home-relative path (slashes replaced by `__`) and a content hash.

Backups contain file content, not original symlink metadata. Restore a chosen
backup by copying its content back to the original path; remove managed blocks
to disconnect the checkout. Package installs are not undone by restoring files.

## Upstream binaries

Upstream binaries are downloaded over HTTPS. GitHub SHA-256 digests or matching
checksum sidecars are verified when published; a missing checksum is explicitly
reported. Installed release tags, asset names and digests are recorded under
`~/.local/share/dotfiles/versions/`. Latest-release installs intentionally
follow upstream rather than a lockfile. Review the manifests before trusting any
third-party package source.

<!-- Links -->

[Antigravity CLI]: https://antigravity.google/
[Apostrophe]: https://gitlab.gnome.org/World/apostrophe
[Buffer]: https://gitlab.gnome.org/cheywood/buffer
[Chrome]: https://www.google.com/chrome/
[Chromium]: https://www.chromium.org/chromium-projects/
[Claude Code]: https://claude.com/fr/product/claude-code
[Codex]: https://openai.com/fr-FR/codex/
[Drum Machine]: https://github.com/Revisto/drum-machine
[Eloquent]: https://github.com/sonnyp/Eloquent
[Finicky]: https://github.com/johnste/finicky
[Firefox]: https://www.firefox.com/
[Flameshot]: https://github.com/flameshot-org/flameshot/
[FocusWriter]: https://gottcode.org/focuswriter/
[Gemini CLI]: https://geminicli.com/
[GitHub Desktop]: https://github.com/apps/desktop
[Homebrew]: https://brew.sh
[LibreWolf]: https://librewolf.net/
[OBS Studio]: https://github.com/obsproject/obs-studio
[Proxyman]: https://proxyman.com/
[Proxyman AppImage]: https://github.com/ProxymanApp/proxyman-windows-linux
[shiftkey's GitHub Desktop]: https://github.com/shiftkey/desktop
[Sound Recorder]: https://gitlab.gnome.org/World/vocalis
[SSH Pilot]: https://github.com/mfat/sshpilot
[Switchyard]: https://github.com/alyraffauf/switchyard
[T3 Code]: https://github.com/pingdotgg/t3code
[Tailscale]: https://tailscale.com/
[Ungoogled Chromium]: https://ungoogled-software.github.io/
[Vicinae]: https://www.vicinae.com
[Vim]: https://www.vim.org/
[VS Code]: https://code.visualstudio.com/
[VSCodium]: https://vscodium.com/
[Zen]: https://zen-browser.app/
