"""Rootless Podman/Quadlet layout and user setup helpers."""

from dataclasses import dataclass
import shlex

# Pasta maps this host loopback address into the rootless network namespace.
# A fixed address avoids depending on the host's default route (--map-gw).
MAP_HOST_LOOPBACK = '169.254.1.3'

TLS_DIR = '/opt/podman/tls'


@dataclass(frozen=True)
class RootlessLayout:
    """Paths and shell commands for a rootless Podman service user."""

    user: str
    home: str

    @classmethod
    def for_service(cls, service: str) -> 'RootlessLayout':
        """Use the service directory name as the host user."""
        return cls(user=service, home=f'/home/{service}')

    @property
    def owner(self) -> str:
        """Return the user:group owner string."""
        return f'{self.user}:{self.user}'

    @property
    def root_owner(self) -> str:
        """Return the root:user owner string."""
        return f'root:{self.user}'

    @property
    def pasta_network(self) -> str:
        """Return the pasta network option for rootless containers."""
        return f'pasta:--map-host-loopback,{MAP_HOST_LOOPBACK}'

    @property
    def data_dir(self) -> str:
        """Return the writable service data directory."""
        return f'{self.home}/podman'

    @property
    def config_dir(self) -> str:
        """Return the read-only service config directory."""
        return f'{self.data_dir}/config'

    @property
    def state_dir(self) -> str:
        """Return the service state directory."""
        return f'{self.data_dir}/state'

    @property
    def quadlet_dir(self) -> str:
        """Return the user's Quadlet unit directory."""
        return f'{self.home}/.config/containers/systemd'

    @property
    def user_unit_dir(self) -> str:
        """Return the user's systemd user unit directory."""
        return f'{self.home}/.config/systemd/user'

    def quadlet(self, name: str) -> str:
        """Return the path of a Quadlet unit."""
        return f'{self.quadlet_dir}/{name}'

    def user_unit(self, name: str) -> str:
        """Return the path of a systemd user unit."""
        return f'{self.user_unit_dir}/{name}'

    def config(self, name: str) -> str:
        """Return the path of a service config file."""
        return f'{self.config_dir}/{name}'

    def state(self, name: str) -> str:
        """Return the path of a service state file."""
        return f'{self.state_dir}/{name}'

    def as_context(self) -> dict:
        """Return the layout as template context."""
        return {
            'user': self.user,
            'home': self.home,
            'owner': self.owner,
            'map_host_loopback': MAP_HOST_LOOPBACK,
            'pasta_network': self.pasta_network,
            'data_dir': self.data_dir,
            'config_dir': self.config_dir,
            'state_dir': self.state_dir,
            'quadlet_dir': self.quadlet_dir,
            'user_unit_dir': self.user_unit_dir,
        }

    def opts(self, mode: str) -> dict:
        """Return owner/mode options for a file."""
        return {'owner': self.owner, 'mode': mode}

    def dirs(self, *, data_mode: str = '0700', config_mode: str = '0700',
             state_mode: str = '0700') -> list:
        """Return the standard rootless directory specs."""
        own = {'owner': self.owner, 'mode': '0755'}
        return [
            (self.data_dir, {'owner': self.owner, 'mode': data_mode}),
            (self.config_dir, {'owner': self.owner, 'mode': config_mode}),
            (self.state_dir, {'owner': self.owner, 'mode': state_mode}),
            (f'{self.home}/.config', own),
            (f'{self.home}/.config/containers', own),
            (f'{self.home}/.config/systemd', own),
            (f'{self.home}/.local', own),
            (self.quadlet_dir, own),
            (self.user_unit_dir, own),
        ]

    def runuser(self, cmd: str) -> str:
        """Run a command as the rootless user with its XDG environment."""
        u = shlex.quote(self.user)
        home = shlex.quote(self.home)
        return (
            f'cd {home} && runuser -u {u} -- env HOME={home} '
            f'XDG_CONFIG_HOME={shlex.quote(f"{self.home}/.config")} '
            f'XDG_DATA_HOME={shlex.quote(f"{self.home}/.local/share")} '
            f'XDG_CACHE_HOME={shlex.quote(f"{self.home}/.cache")} '
            f'XDG_RUNTIME_DIR=/run/user/$(id -u {u}) {cmd}'
        )

    def cert_access_cmd(self, tls_dir: str = TLS_DIR,
                        group: str = 'traefik') -> str:
        """Give this rootless user and the shared Traefik group read access."""
        path = shlex.quote(tls_dir)
        owner = shlex.quote(f'{self.user}:{group}')
        return (
            f'if [ -d {path} ]; then '
            f'chown {owner} {path}; '
            f'chown {owner} {path}/*.crt {path}/*.key 2>/dev/null || true; '
            f'chmod 750 {path}; '
            f'chmod 640 {path}/*.crt {path}/*.key 2>/dev/null || true; '
            'fi'
        )

    def restart_units(self, units: str, *, daemon_reload: bool = True) -> str:
        """Reload Quadlet, clear failed state, and restart the given user units."""
        reset = self.runuser(f'systemctl --user reset-failed {units} 2>/dev/null')
        parts = []
        if daemon_reload:
            parts.append(self.runuser('systemctl --user daemon-reload'))
        parts.append(f'{{ {reset} || true; }}')
        parts.append(self.runuser(f'systemctl --user restart {units}'))
        return ' && '.join(parts)

    def prepare_cmd(self, subuid_size: int = 65536, ensure_data: bool = True) -> str:
        """Prepare the user, subuid/subgid ranges, and data directories."""
        cmd = self._ensure_user_cmd(subuid_size)
        if ensure_data:
            cmd += self._ensure_data_cmd()
        return cmd

    def _ensure_user_cmd(self, subuid_size: int) -> str:
        """Shell fragment that creates the user and enables lingering."""
        u = shlex.quote(self.user)
        h = shlex.quote(self.home)
        return (
            'set -e\n'
            f'u={u}\nh={h}\n'
            'nologin=$(command -v nologin || echo /usr/sbin/nologin)\n'
            'id -u "$u" >/dev/null 2>&1 || useradd -m -U -s "$nologin" -d "$h" "$u"\n'
            'actual_home=$(getent passwd "$u" | cut -d: -f6)\n'
            'uid=$(id -u "$u")\n'
            'home_changed=0\n'
            'if [ "$actual_home" != "$h" ]; then\n'
            '  loginctl terminate-user "$u" 2>/dev/null || true\n'
            '  systemctl stop "user@$uid.service" 2>/dev/null || true\n'
            '  usermod -d "$h" "$u"\n'
            '  home_changed=1\n'
            'fi\n'
            '[ -d "$h" ] || install -d -m 700 -o "$u" -g "$u" "$h"\n'
            'chown "$u:$u" "$h"\n'
            'chmod 700 "$h"\n'
            'alloc() {\n'
            '  grep -q "^$u:" "$1" && return 0\n'
            "  start=$(awk -F: 'BEGIN{m=100000} {if($2+$3>m)m=$2+$3} END{print m}' \"$1\")\n"
            f'  usermod "$2" "$start-$((start+{subuid_size - 1}))" "$u"\n'
            '}\n'
            'alloc /etc/subuid --add-subuids\n'
            'alloc /etc/subgid --add-subgids\n'
            'loginctl enable-linger "$u"\n'
            'if [ "$home_changed" = 1 ]; then\n'
            '  systemctl restart "user@$uid.service"\n'
            'else\n'
            '  systemctl start "user@$uid.service"\n'
            'fi\n'
            'for i in $(seq 1 50); do [ -S "/run/user/$uid/systemd/private" ] && break; sleep 0.1; done\n'
            '[ -S "/run/user/$uid/systemd/private" ] || { echo "user manager for $u did not start" >&2; exit 1; }\n'
        )

    def _ensure_data_cmd(self) -> str:
        """Shell fragment that creates the btrfs data subvolume."""
        parent = shlex.quote(self.home)
        data = shlex.quote(self.data_dir)
        # A nested subvolume is excluded from parent snapshots, so service data
        # is never rolled back together with the home directory.
        return (
            f'parent={parent}\ndata={data}\n'
            'command -v btrfs >/dev/null || { echo "btrfs-progs is required for $data" >&2; exit 1; }\n'
            '[ -d "$parent" ] || install -d -m 700 -o "$u" -g "$u" "$parent"\n'
            'fs=$(stat -f -c %T "$parent")\n'
            '[ "$fs" = btrfs ] || { echo "$parent is on $fs, not btrfs" >&2; exit 1; }\n'
            'if ! btrfs subvolume show "$data" >/dev/null 2>&1; then\n'
            '  if [ -e "$data" ]; then\n'
            '    rmdir "$data" 2>/dev/null || { echo "$data exists and is not an empty dir or subvolume" >&2; exit 1; }\n'
            '  fi\n'
            '  btrfs subvolume create "$data"\n'
            'fi\n'
            'chown "$u:$u" "$data"\n'
            'chmod 700 "$data"\n'
        )
