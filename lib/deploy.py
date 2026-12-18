"""Generic service deployer: render templates, sync files, and manage remote units."""

import argparse
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

from lib.sops import decrypt_sops
from lib.remote import (
    ssh_run, ssh_read_file, ssh_readlink, ssh_read_stat, rsync_file, RemoteError,
)
from lib.jinja import create_jinja_env

HOSTS_FILE = Path(__file__).resolve().parent.parent / 'secrets' / 'hosts.enc.yaml'
TRAEFIK_DYNAMIC = '/etc/traefik/dynamic'
DEFAULT_OWNER = 'root:root'
DEFAULT_FILE_MODE = '0644'
DEFAULT_DIR_MODE = '0755'
_OWNER_RE = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_.-]*(?::[A-Za-z0-9_][A-Za-z0-9_.-]*)?$')
_MODE_RE = re.compile(r'^[0-7]{3,4}$')


def load_hosts() -> dict:
    """Load and decrypt the hosts file."""
    return decrypt_sops(HOSTS_FILE)


def resolve_target(hosts: dict, host_ref: str) -> tuple[str, int]:
    """Resolve a host reference to (user@address, port)."""
    if host_ref not in hosts:
        print(f"Host '{host_ref}' not found in hosts.enc.yaml", file=sys.stderr)
        print(f"Available: {', '.join(hosts.keys())}", file=sys.stderr)
        sys.exit(1)
    h = hosts[host_ref]
    user = h.get('ssh_user', 'root')
    port = h.get('ssh_port', 22)
    return f"{user}@{h['address']}", port


def _fmt_opts(opts: dict) -> str:
    """Format owner/mode options for display."""
    if not opts:
        return ''
    parts = []
    if 'owner' in opts:
        parts.append(opts['owner'])
    if 'mode' in opts:
        parts.append(opts['mode'])
    return f' ({", ".join(parts)})' if parts else ''


def _validate_opts(opts: dict):
    """Reject owner/mode values that could produce malformed shell commands."""
    if 'owner' in opts:
        owner = opts['owner']
        if not isinstance(owner, str) or not _OWNER_RE.fullmatch(owner):
            raise ValueError(f"invalid owner option: {owner!r}")
    if 'mode' in opts:
        mode = opts['mode']
        if not isinstance(mode, str) or not _MODE_RE.fullmatch(mode):
            raise ValueError(f"invalid mode option: {mode!r}")


def _owner_matches(expected: str, stat: tuple) -> bool:
    user, group, uid, gid, _ = stat
    exp_user, sep, exp_group = expected.partition(':')
    if exp_user not in (user, uid):
        return False
    return not sep or exp_group in (group, gid)


def _opts_match_remote(opts: dict, stat: tuple | None) -> bool:
    if not opts:
        return True
    if stat is None:
        return False
    if 'owner' in opts and not _owner_matches(opts['owner'], stat):
        return False
    if 'mode' in opts and int(opts['mode'], 8) != int(stat[4], 8):
        return False
    return True


def _apply_opts(opts: dict, rp: str, target: str, port: int) -> bool:
    """Apply owner/mode options to a remote path and return True when changed."""
    if not opts:
        return False
    stat = ssh_read_stat(target, rp, port)
    quoted_path = shlex.quote(rp)
    cmds = []
    if 'owner' in opts and (stat is None or not _owner_matches(opts['owner'], stat)):
        cmds.append(f'chown {shlex.quote(opts["owner"])} {quoted_path}')
    if 'mode' in opts and (stat is None or int(opts['mode'], 8) != int(stat[4], 8)):
        cmds.append(f'chmod {shlex.quote(opts["mode"])} {quoted_path}')
    if not cmds:
        return False
    ssh_run(target, ' && '.join(cmds), port)
    return True


class ServiceDeployer:
    """Render and deploy templated files to a remote host."""

    def __init__(self, config: dict):
        """Store the service deploy configuration."""
        self.files = config['files']
        self.symlinks = config.get('symlinks', [])
        self.setup_dirs = config.get('setup_dirs', [])
        self.restart_cmd = config.get('restart_cmd')
        self.rootless = config.get('rootless')
        self.secrets_hooks = config.get('secrets_hooks', [])
        self.pre_deploy = config.get('pre_deploy')
        self.context_builder = config.get('context_builder')
        self.templates_dir = config['templates_dir']
        self.secrets_file = config['secrets_file']
        self.multi_instance = config.get('multi_instance', False)
        self.instances_key = config.get('instances_key', 'instances')

    def _get_env(self):
        """Create a Jinja2 environment rooted at the service templates."""
        return create_jinja_env(self.templates_dir)

    def _get_host_ref(self, secrets, instance_name=None):
        """Return the host reference for an instance."""
        if self.multi_instance:
            return secrets[self.instances_key][instance_name]['host']
        return secrets['host']

    def _get_target(self, hosts, secrets, instance_name=None):
        """Resolve the SSH target and port for an instance."""
        host_ref = self._get_host_ref(secrets, instance_name)
        return resolve_target(hosts, host_ref)

    def _build_context(self, secrets, instance_name=None):
        """Build the template context for an instance."""
        if self.context_builder:
            return self.context_builder(secrets, instance_name)
        if self.multi_instance:
            return {
                'common': secrets.get('common', {}),
                'instance': secrets[self.instances_key][instance_name],
                'instance_name': instance_name,
            }
        return secrets

    def _default_opts(self, opts, mode):
        """Fill owner/mode defaults for non-rootless deploys."""
        if opts is not None and not isinstance(opts, dict):
            raise ValueError(f"invalid permissions options: {opts!r}")
        merged = dict(opts or {})
        if not self.rootless:
            defaults = {'owner': DEFAULT_OWNER, 'mode': mode}
            defaults.update(merged)
            merged = defaults
        _validate_opts(merged)
        return merged

    def _parse_file_entry(self, entry, secrets):
        """Expand callable entries in a file spec."""
        tpl = entry[0]
        remote_path = entry[1]
        opts = entry[2] if len(entry) == 3 else None
        if callable(remote_path):
            remote_path = remote_path(secrets)
        return tpl, remote_path, self._default_opts(opts, DEFAULT_FILE_MODE)

    def _parse_symlink_entry(self, entry, secrets):
        """Expand callable entries in a symlink spec."""
        link, link_target = entry[0], entry[1]
        if callable(link):
            link = link(secrets)
        if callable(link_target):
            link_target = link_target(secrets)
        return link, link_target

    def _iter_symlinks(self, secrets, instance_name=None):
        """Return normalized symlink entries."""
        entries = self.symlinks(secrets, instance_name) if callable(self.symlinks) else self.symlinks
        return [self._parse_symlink_entry(entry, secrets) for entry in entries]

    UNIT_SUFFIXES = ('.container',)
    SYSTEMD_UNIT_SUFFIXES = (
        '.service', '.socket', '.timer', '.path', '.mount', '.automount',
        '.slice', '.target', '.container', '.pod', '.network', '.volume',
        '.image', '.build', '.kube',
    )

    def _iter_units(self, secrets, env, instance_name=None):
        """Yield (remote path, rendered text) for rendered container units."""
        ctx = self._build_context(secrets, instance_name)
        files = self.files(secrets, instance_name) if callable(self.files) else self.files
        for entry in files:
            tpl, rp, _ = self._parse_file_entry(entry, secrets)
            if not rp.endswith(self.UNIT_SUFFIXES):
                continue
            yield rp, env.get_template(tpl).render(**ctx)

    @staticmethod
    def _extract_images(rendered):
        """Return pullable Image= references from the [Container] section."""
        images = []
        section = None
        for line in rendered.splitlines():
            line = line.strip()
            if line.startswith('[') and line.endswith(']'):
                section = line[1:-1].strip()
                continue
            if section != 'Container':
                continue
            key, sep, value = line.partition('=')
            if not sep or key.strip() != 'Image':
                continue
            image = value.strip().strip('"\'')
            if (not image or '%' in image
                    or image.endswith(('.image', '.build'))):
                continue
            if image not in images:
                images.append(image)
        return images

    def _is_rootless_path(self, path):
        """Return True when a remote path belongs to the rootless user."""
        if not self.rootless:
            return False
        return path == self.rootless.home or path.startswith(f'{self.rootless.home}/')

    def _collect_images(self, secrets, env, instance_name=None):
        """Collect declared images split by the identity that must pull them."""
        rootless, rootful = [], []
        for path, rendered in self._iter_units(secrets, env, instance_name):
            bucket = rootless if self._is_rootless_path(path) else rootful
            for image in self._extract_images(rendered):
                if image not in bucket:
                    bucket.append(image)
        return rootless, rootful

    def _pull_images(self, target, port, secrets, env, instance_name=None):
        """Pull declared images without touching files or restarts."""
        rootless, rootful = self._collect_images(secrets, env, instance_name)
        if not rootless and not rootful:
            print("  \033[1;33m→\033[0m no container images to pull")
            return
        if rootless:
            refs = ' '.join(shlex.quote(image) for image in rootless)
            ssh_run(target, self.rootless.runuser(f'podman pull {refs}'), port)
            print(f"  \033[0;32m✓\033[0m pulled {len(rootless)} image(s) as {self.rootless.user}")
        if rootful:
            refs = ' '.join(shlex.quote(image) for image in rootful)
            ssh_run(target, f'podman pull {refs}', port)
            print(f"  \033[0;32m✓\033[0m pulled {len(rootful)} image(s) as root")

    def pull(self, hosts, secrets, env, instance_name=None):
        """Pull images declared by this service's rendered container units."""
        target, port = self._get_target(hosts, secrets, instance_name)
        label = instance_name or self._get_host_ref(secrets)
        print(f"\033[1;36m── {label} ({target}) ──\033[0m")
        self._pull_images(target, port, secrets, env, instance_name)

    def _needs_rootful_reload(self, secrets, instance_name=None):
        """Return True when a rootful systemd unit is deployed."""
        if not self.rootless:
            return True
        files = self.files(secrets, instance_name) if callable(self.files) else self.files
        paths = [self._parse_file_entry(entry, secrets)[1] for entry in files]
        paths += [link for link, _ in self._iter_symlinks(secrets, instance_name)]
        return any(
            not self._is_rootless_path(path)
            and not path.startswith('/etc/systemd/user/')
            and path.endswith(self.SYSTEMD_UNIT_SUFFIXES)
            for path in paths
        )

    def _reload_daemon(self, target, port, secrets, instance_name=None):
        """Reload unit definitions for this service's systemd scopes."""
        if self.rootless:
            ssh_run(target, self.rootless.runuser('systemctl --user daemon-reload'), port)
            print(f"  \033[0;32m✓\033[0m systemctl --user daemon-reload ({self.rootless.user})")
        if self._needs_rootful_reload(secrets, instance_name):
            ssh_run(target, 'systemctl daemon-reload', port)
            print("  \033[0;32m✓\033[0m systemctl daemon-reload")

    def reload(self, hosts, secrets, instance_name=None):
        """Run daemon-reload without touching files or restarts."""
        target, port = self._get_target(hosts, secrets, instance_name)
        label = instance_name or self._get_host_ref(secrets)
        print(f"\033[1;36m── {label} ({target}) ──\033[0m")
        self._reload_daemon(target, port, secrets, instance_name)

    @staticmethod
    def _print_unreachable(exc):
        """Print a consistent unreachable-host error."""
        detail = str(exc)
        if '\n' in detail:
            print(f"\033[1;35munreachable\033[0m:", file=sys.stderr)
            print(detail, file=sys.stderr)
        else:
            print(f"\033[1;35munreachable\033[0m: {detail}", file=sys.stderr)

    def _apply_remote_opts(self, opts, rp, target, port):
        """Apply permissions and exit cleanly when the host is unreachable."""
        try:
            return _apply_opts(opts, rp, target, port)
        except RemoteError as exc:
            self._print_unreachable(exc)
            sys.exit(1)

    def _parse_dir_entry(self, entry, secrets, instance_name=None):
        """Expand a directory spec into (path, options)."""
        if isinstance(entry, tuple):
            d, opts = entry[0], entry[1] if len(entry) > 1 else None
        else:
            d, opts = entry, None
        if callable(d):
            d = d(secrets, instance_name)
        return d, self._default_opts(opts, DEFAULT_DIR_MODE)

    def _flatten_dirs(self, entries, secrets, instance_name=None):
        """Flatten nested directory spec lists."""
        items = []
        for entry in entries:
            if isinstance(entry, list):
                items.extend(self._flatten_dirs(entry, secrets, instance_name))
            else:
                items.append(self._parse_dir_entry(entry, secrets, instance_name))
        return items

    def render(self, secrets, env, instance_name=None):
        """Print rendered files and symlinks without touching the host."""
        ctx = self._build_context(secrets, instance_name)
        label = instance_name or self._get_host_ref(secrets)
        print(f"\033[1;36m── {label} ──\033[0m")
        files = self.files(secrets, instance_name) if callable(self.files) else self.files
        for entry in files:
            tpl, rp, opts = self._parse_file_entry(entry, secrets)
            name = tpl.removesuffix('.j2')
            print(f"\033[1;33m═══ {name} → {rp}{_fmt_opts(opts)} ═══\033[0m")
            print(env.get_template(tpl).render(**ctx))
            print()
        for link, link_target in self._iter_symlinks(secrets, instance_name):
            print(f"\033[1;33m═══ {link} -> {link_target} ═══\033[0m")
            print()

    def diff(self, hosts, secrets, env, instance_name=None) -> bool:
        """Compare rendered files with the host; return False when unreachable."""
        ctx = self._build_context(secrets, instance_name)
        target, port = self._get_target(hosts, secrets, instance_name)
        label = instance_name or self._get_host_ref(secrets)
        print(f"\033[1;36m── {label} ({target}) ──\033[0m")
        files = self.files(secrets, instance_name) if callable(self.files) else self.files
        for entry in files:
            tpl, rp, opts = self._parse_file_entry(entry, secrets)
            name = tpl.removesuffix('.j2')
            rendered = env.get_template(tpl).render(**ctx)
            try:
                remote_content = ssh_read_file(target, rp, port)
            except RemoteError as exc:
                self._print_unreachable(exc)
                return False
            if rendered == remote_content:
                try:
                    stat = ssh_read_stat(target, rp, port) if opts else None
                except RemoteError as exc:
                    self._print_unreachable(exc)
                    return False
                if not opts or _opts_match_remote(opts, stat):
                    print(f"  \033[0;32m✓\033[0m {name}{_fmt_opts(opts)}")
                else:
                    current = 'missing' if stat is None else f'{stat[0]}:{stat[1]}, {stat[4]}'
                    print(f"  \033[1;33m→\033[0m {name} permissions differ{_fmt_opts(opts)} (remote: {current})")
            else:
                print(f"  \033[1;33m→\033[0m {name} differs{_fmt_opts(opts)}")
                with tempfile.NamedTemporaryFile(mode='w', suffix='.txt') as lf, \
                     tempfile.NamedTemporaryFile(mode='w', suffix='.txt') as rf:
                    lf.write(rendered); lf.flush()
                    rf.write(remote_content); rf.flush()
                    subprocess.run(['diff', '--color', '-u',
                                    '--label', rp,
                                    '--label', str(Path(self.templates_dir) / tpl),
                                    rf.name, lf.name])
                print()
        for link, link_target in self._iter_symlinks(secrets, instance_name):
            try:
                remote_target = ssh_readlink(target, link, port)
            except RemoteError as exc:
                self._print_unreachable(exc)
                return False
            if remote_target == link_target:
                print(f"  \033[0;32m✓\033[0m {link} -> {link_target}")
            else:
                current = remote_target or '(missing)'
                print(f"  \033[1;33m→\033[0m {link} differs: {current} -> {link_target}")
        return True

    def deploy(self, hosts, secrets, env, instance_name=None, no_restart=False,
               force_restart=False, pull=False, reload=False):
        """Deploy files, symlinks, hooks, and restart units on the host."""
        ctx = self._build_context(secrets, instance_name)
        target, port = self._get_target(hosts, secrets, instance_name)
        label = instance_name or self._get_host_ref(secrets)
        print(f"\033[1;33m→\033[0m deploying {label} to {target}")

        if self.pre_deploy:
            cmd = self.pre_deploy(secrets, instance_name) if callable(self.pre_deploy) else self.pre_deploy
            ssh_run(target, cmd, port)

        files = self.files(secrets, instance_name) if callable(self.files) else self.files
        setup_dirs = self.setup_dirs(secrets, instance_name) if callable(self.setup_dirs) else self.setup_dirs

        changed = False
        if setup_dirs:
            items = self._flatten_dirs(setup_dirs, secrets, instance_name)
            if items:
                paths = ' '.join(shlex.quote(p) for p, _ in items)
                ssh_run(target, f"mkdir -p {paths}", port)
                for dp, dopts in items:
                    if self._apply_remote_opts(dopts, dp, target, port):
                        changed = True

        with tempfile.TemporaryDirectory() as tmpdir:
            tmpdir = Path(tmpdir)
            for entry in files:
                tpl, rp, opts = self._parse_file_entry(entry, secrets)
                rendered = env.get_template(tpl).render(**ctx)
                local_file = tmpdir / tpl.removesuffix('.j2')
                local_file.write_text(rendered)
                if rsync_file(local_file, target, rp, port):
                    print(f"  \033[1;33m→\033[0m {tpl.removesuffix('.j2')} updated")
                    changed = True
                else:
                    print(f"  \033[0;32m✓\033[0m {tpl.removesuffix('.j2')} unchanged")
                if self._apply_remote_opts(opts, rp, target, port):
                    changed = True

        for link, link_target in self._iter_symlinks(secrets, instance_name):
            try:
                remote_target = ssh_readlink(target, link, port)
            except RemoteError as exc:
                self._print_unreachable(exc)
                sys.exit(1)
            if remote_target == link_target:
                print(f"  \033[0;32m✓\033[0m {link} unchanged")
            else:
                ssh_run(target, f'ln -sfn {shlex.quote(link_target)} {shlex.quote(link)}', port)
                print(f"  \033[1;33m→\033[0m {link} updated")
                changed = True

        for hook in self.secrets_hooks:
            hook(secrets, target, port)

        if pull:
            self._pull_images(target, port, secrets, env, instance_name)

        if reload:
            self._reload_daemon(target, port, secrets, instance_name)

        if not no_restart and self.restart_cmd and (changed or force_restart):
            if callable(self.restart_cmd):
                cmd = self.restart_cmd(secrets, instance_name)
            else:
                cmd = self.restart_cmd
            ssh_run(target, cmd, port)
            print(f"  \033[0;32m✓\033[0m restarted")
        elif not changed:
            hint = '; use --restart to restart' if self.restart_cmd and not no_restart else ''
            print(f"  \033[0;32m✓\033[0m no changes{hint}")

        print(f"\033[0;32m✓\033[0m {label} done\n")

    def run_cli(self):
        """Run the list/render/diff/deploy command-line interface."""
        parser = argparse.ArgumentParser()
        parser.add_argument('command', nargs='?')
        parser.add_argument('instance', nargs='*')
        parser.add_argument('-s', '--secrets', default=str(self.secrets_file))
        parser.add_argument('--all', action='store_true')
        restart = parser.add_mutually_exclusive_group()
        restart.add_argument('--no-restart', action='store_true')
        restart.add_argument('--restart', action='store_true',
                            help='restart even if no files changed')
        parser.add_argument('--pull', action='store_true',
                            help='pull images declared by rendered container units')
        parser.add_argument('--reload', action='store_true',
                            help='reload systemd unit definitions')
        args = parser.parse_args()

        commands = ('list', 'render', 'diff', 'deploy')
        if args.command is not None and args.command not in commands:
            if args.pull or args.reload:
                args.instance.insert(0, args.command)
                args.command = None
            else:
                parser.error(
                    f"invalid command: '{args.command}' "
                    f"(choose from {', '.join(commands)})"
                )
        if not args.command and not (args.pull or args.reload):
            parser.error('a command is required unless --pull or --reload is given')
        if args.command in ('list', 'render', 'diff') and (args.pull or args.reload):
            parser.error('--pull/--reload are only valid with deploy or on their own')
        if not args.command and (args.restart or args.no_restart):
            parser.error('--restart/--no-restart require a command')

        secrets = decrypt_sops(Path(args.secrets))
        env = self._get_env()
        hosts = load_hosts()

        if self.multi_instance:
            if args.command == 'list':
                for name, data in secrets[self.instances_key].items():
                    host_ref = data['host']
                    addr = hosts.get(host_ref, {}).get('address', '?')
                    print(f"  {name}\t{addr}")
                return

            if args.all:
                instances = list(secrets[self.instances_key].keys())
            elif args.instance:
                unknown = [i for i in args.instance if i not in secrets[self.instances_key]]
                if unknown:
                    print(f"Unknown: {', '.join(unknown)}. "
                          f"Available: {', '.join(secrets[self.instances_key].keys())}",
                          file=sys.stderr)
                    sys.exit(1)
                instances = args.instance
            else:
                action = args.command or '--pull/--reload'
                parser.error(f"'{action}' requires instance name(s) or --all")

            failed = []
            for inst in instances:
                if args.command == 'render':
                    self.render(secrets, env, inst)
                elif args.command == 'diff':
                    if not self.diff(hosts, secrets, env, inst):
                        failed.append(inst)
                elif args.command == 'deploy':
                    self.deploy(hosts, secrets, env, inst, no_restart=args.no_restart,
                                force_restart=args.restart, pull=args.pull,
                                reload=args.reload)
                else:
                    if args.pull:
                        self.pull(hosts, secrets, env, inst)
                    if args.reload:
                        self.reload(hosts, secrets, inst)

            if failed:
                print(f"---\n\033[1;33mResult:\033[0m\n{len(failed)} of {len(instances)} unreachable: "
                      f"{', '.join(failed)}", file=sys.stderr)
                sys.exit(1)
        else:
            if args.command == 'list':
                host_ref = secrets['host']
                addr = hosts.get(host_ref, {}).get('address', '?')
                print(f"  {host_ref}\t{addr}")
                return
            if args.command == 'render':
                self.render(secrets, env)
            elif args.command == 'diff':
                if not self.diff(hosts, secrets, env):
                    sys.exit(1)
            elif args.command == 'deploy':
                self.deploy(hosts, secrets, env, no_restart=args.no_restart,
                            force_restart=args.restart, pull=args.pull,
                            reload=args.reload)
            else:
                if args.pull:
                    self.pull(hosts, secrets, env)
                if args.reload:
                    self.reload(hosts, secrets)
