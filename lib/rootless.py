from dataclasses import dataclass
import shlex


@dataclass(frozen=True)
class RootlessLayout:
    user: str
    home: str

    @classmethod
    def from_secrets(cls, secrets, default_user='news-bot'):
        user = secrets.get('user') or default_user
        home = secrets.get('home') or f'/home/{user}'
        return cls(user=user, home=home)

    @property
    def owner(self) -> str:
        return f'{self.user}:{self.user}'

    @property
    def data_dir(self) -> str:
        return f'{self.home}/podman'

    @property
    def config_dir(self) -> str:
        return f'{self.data_dir}/config'

    @property
    def state_dir(self) -> str:
        return f'{self.data_dir}/state'

    @property
    def quadlet_dir(self) -> str:
        return f'{self.home}/.config/containers/systemd'

    @property
    def user_unit_dir(self) -> str:
        return f'{self.home}/.config/systemd/user'

    @property
    def storage_conf(self) -> str:
        return f'{self.home}/.config/containers/storage.conf'

    @property
    def storage_conf_dir(self) -> str:
        return f'{self.home}/.config/containers/storage.conf.d'

    def quadlet(self, name: str) -> str:
        return f'{self.quadlet_dir}/{name}'

    def user_unit(self, name: str) -> str:
        return f'{self.user_unit_dir}/{name}'

    def config(self, name: str) -> str:
        return f'{self.config_dir}/{name}'

    def state(self, name: str) -> str:
        return f'{self.state_dir}/{name}'

    def as_context(self) -> dict:
        return {
            'user': self.user,
            'home': self.home,
            'owner': self.owner,
            'data_dir': self.data_dir,
            'config_dir': self.config_dir,
            'state_dir': self.state_dir,
            'quadlet_dir': self.quadlet_dir,
            'user_unit_dir': self.user_unit_dir,
            'storage_conf': self.storage_conf,
            'storage_conf_dir': self.storage_conf_dir,
        }

    def opts(self, mode: str) -> dict:
        return {'owner': self.owner, 'mode': mode}

    def dirs(self) -> list:
        own = {'owner': self.owner, 'mode': '755'}
        return [
            (self.data_dir, {'owner': self.owner, 'mode': '700'}),
            (self.config_dir, {'owner': self.owner, 'mode': '700'}),
            (self.state_dir, {'owner': self.owner, 'mode': '700'}),
            (f'{self.home}/.config', own),
            (f'{self.home}/.config/containers', own),
            (self.storage_conf_dir, own),
            (f'{self.home}/.config/systemd', own),
            (f'{self.home}/.local', own),
            (self.quadlet_dir, own),
            (self.user_unit_dir, own),
        ]

    def runuser(self, cmd: str) -> str:
        u = shlex.quote(self.user)
        return (
            f'runuser -u {u} -- env HOME={shlex.quote(self.home)} '
            f'XDG_RUNTIME_DIR=/run/user/$(id -u {u}) {cmd}'
        )

    def prepare_cmd(self, subuid_size: int = 65536) -> str:
        return self._ensure_user_cmd(subuid_size) + self._ensure_data_cmd()

    def _ensure_user_cmd(self, subuid_size: int) -> str:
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
