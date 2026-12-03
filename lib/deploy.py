"""Generic service deployer: render templates, sync files, and manage remote units."""

import argparse
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

from lib.sops import decrypt_sops
from lib.remote import ssh_run, ssh_read_file, ssh_readlink, rsync_file, RemoteError
from lib.jinja import create_jinja_env

HOSTS_FILE = Path(__file__).resolve().parent.parent / 'secrets' / 'hosts.enc.yaml'
TRAEFIK_DYNAMIC = '/etc/traefik/dynamic'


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


def _apply_opts(opts: dict, rp: str, target: str, port: int):
    """Apply owner/mode options to a remote path."""
    if not opts:
        return
    cmds = []
    if 'owner' in opts:
        cmds.append(f'chown {opts["owner"]} {rp}')
    if 'mode' in opts:
        cmds.append(f'chmod {opts["mode"]} {rp}')
    if cmds:
        ssh_run(target, ' && '.join(cmds), port)


class ServiceDeployer:
    """Render and deploy templated files to a remote host."""

    def __init__(self, config: dict):
        """Store the service deploy configuration."""
        self.files = config['files']
        self.symlinks = config.get('symlinks', [])
        self.setup_dirs = config.get('setup_dirs', [])
        self.restart_cmd = config.get('restart_cmd')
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

    def _parse_file_entry(self, entry, secrets):
        """Expand callable entries in a file spec."""
        tpl = entry[0]
        remote_path = entry[1]
        opts = entry[2] if len(entry) == 3 else {}
        if callable(remote_path):
            remote_path = remote_path(secrets)
        return tpl, remote_path, opts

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

    @staticmethod
    def _print_unreachable(exc):
        """Print a consistent unreachable-host error."""
        detail = str(exc)
        if '\n' in detail:
            print(f"\033[1;35munreachable\033[0m:", file=sys.stderr)
            print(detail, file=sys.stderr)
        else:
            print(f"\033[1;35munreachable\033[0m: {detail}", file=sys.stderr)

    def _parse_dir_entry(self, entry, secrets, instance_name=None):
        """Expand a directory spec into (path, options)."""
        if isinstance(entry, tuple):
            d, opts = entry[0], entry[1] if len(entry) > 1 else {}
        else:
            d, opts = entry, {}
        if callable(d):
            d = d(secrets, instance_name)
        return d, opts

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
                print(f"  \033[0;32m✓\033[0m {name}{_fmt_opts(opts)}")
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
               force_restart=False):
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

        if setup_dirs:
            items = self._flatten_dirs(setup_dirs, secrets, instance_name)
            if items:
                ssh_run(target, f"mkdir -p {' '.join([p for p, _ in items])}", port)
                for dp, dopts in items:
                    if dopts:
                        _apply_opts(dopts, dp, target, port)

        changed = False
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
                _apply_opts(opts, rp, target, port)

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
        parser.add_argument('command', choices=['list', 'render', 'diff', 'deploy'])
        parser.add_argument('instance', nargs='*')
        parser.add_argument('-s', '--secrets', default=str(self.secrets_file))
        parser.add_argument('--all', action='store_true')
        restart = parser.add_mutually_exclusive_group()
        restart.add_argument('--no-restart', action='store_true')
        restart.add_argument('--restart', action='store_true',
                            help='restart even if no files changed')
        args = parser.parse_args()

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
                parser.error(f"'{args.command}' requires instance name(s) or --all")

            failed = []
            for inst in instances:
                if args.command == 'render':
                    self.render(secrets, env, inst)
                elif args.command == 'diff':
                    if not self.diff(hosts, secrets, env, inst):
                        failed.append(inst)
                elif args.command == 'deploy':
                    self.deploy(hosts, secrets, env, inst, no_restart=args.no_restart,
                                force_restart=args.restart)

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
                            force_restart=args.restart)
