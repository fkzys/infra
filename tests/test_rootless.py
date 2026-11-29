"""Tests for lib/rootless.py — pure layout and shell-command logic."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lib.rootless import RootlessLayout


def layout():
    return RootlessLayout.for_service('news_bot')


class TestLayout:
    def test_user_from_service_dir(self):
        L = RootlessLayout.for_service('news_bot')
        assert L.user == 'news_bot'
        assert L.home == '/home/news_bot'

    def test_hyphenated_service(self):
        L = RootlessLayout.for_service('element-call')
        assert L.user == 'element-call'
        assert L.home == '/home/element-call'

    def test_paths(self):
        L = layout()
        assert L.owner == 'news_bot:news_bot'
        assert L.root_owner == 'root:news_bot'
        assert L.data_dir == '/home/news_bot/podman'
        assert L.config_dir == '/home/news_bot/podman/config'
        assert L.state_dir == '/home/news_bot/podman/state'
        assert L.quadlet_dir == '/home/news_bot/.config/containers/systemd'
        assert L.user_unit_dir == '/home/news_bot/.config/systemd/user'

    def test_named_paths(self):
        L = layout()
        assert L.quadlet('x.pod') == '/home/news_bot/.config/containers/systemd/x.pod'
        assert L.user_unit('t.timer') == '/home/news_bot/.config/systemd/user/t.timer'
        assert L.config('c.conf') == '/home/news_bot/podman/config/c.conf'
        assert L.state('s.json') == '/home/news_bot/podman/state/s.json'

    def test_context_and_opts(self):
        L = layout()
        ctx = L.as_context()
        assert ctx['owner'] == 'news_bot:news_bot'
        assert ctx['data_dir'] == L.data_dir
        assert ctx['map_host_loopback'] == '169.254.1.3'
        assert ctx['pasta_network'] == 'pasta:--map-host-loopback,169.254.1.3'
        assert 'storage_conf' not in ctx
        assert 'storage_conf_dir' not in ctx
        assert L.opts('0600') == {'owner': 'news_bot:news_bot', 'mode': '0600'}

    def test_pasta_network(self):
        assert layout().pasta_network == 'pasta:--map-host-loopback,169.254.1.3'

    def test_dirs(self):
        dirs = dict(layout().dirs())
        assert dirs['/home/news_bot/podman'] == {'owner': 'news_bot:news_bot', 'mode': '0700'}
        assert dirs['/home/news_bot/podman/config']['mode'] == '0700'
        assert dirs['/home/news_bot/podman/state']['mode'] == '0700'
        assert dirs['/home/news_bot/.config/containers/systemd']['owner'] == 'news_bot:news_bot'
        assert dirs['/home/news_bot/.config/systemd/user']['owner'] == 'news_bot:news_bot'
        assert '/home/news_bot/.config/containers/storage.conf.d' not in dirs

    def test_dirs_config_mode(self):
        dirs = dict(layout().dirs(config_mode='0711'))
        assert dirs['/home/news_bot/podman/config']['mode'] == '0711'

    def test_runuser(self):
        cmd = layout().runuser('systemctl --user status')
        assert cmd == (
            "cd /home/news_bot && runuser -u news_bot -- env HOME=/home/news_bot "
            "XDG_CONFIG_HOME=/home/news_bot/.config "
            "XDG_DATA_HOME=/home/news_bot/.local/share "
            "XDG_CACHE_HOME=/home/news_bot/.cache "
            "XDG_RUNTIME_DIR=/run/user/$(id -u news_bot) systemctl --user status"
        )

    def test_restart_units(self):
        cmd = layout().restart_units('a.service b.service')
        assert 'daemon-reload' in cmd
        assert 'reset-failed a.service b.service' in cmd
        assert 'restart a.service b.service' in cmd
        assert cmd.index('daemon-reload') < cmd.index('reset-failed')
        assert cmd.index('reset-failed') < cmd.index('restart a.service')

    def test_restart_units_without_daemon_reload(self):
        cmd = layout().restart_units('a.service', daemon_reload=False)
        assert 'daemon-reload' not in cmd
        assert 'restart a.service' in cmd

    def test_cert_access_cmd(self):
        cmd = layout().cert_access_cmd()
        assert 'chown news_bot:traefik /opt/podman/tls' in cmd
        assert 'chown news_bot:traefik /opt/podman/tls/*.crt /opt/podman/tls/*.key' in cmd
        assert 'chmod 750 /opt/podman/tls' in cmd
        assert 'chmod 640 /opt/podman/tls/*.crt /opt/podman/tls/*.key' in cmd
        assert cmd.startswith('if [ -d /opt/podman/tls ]; then ')
        assert cmd.endswith('fi')

    def test_prepare_cmd_user(self):
        cmd = layout().prepare_cmd()
        assert 'useradd -m -U -s "$nologin" -d "$h" "$u"' in cmd
        assert 'alloc /etc/subuid --add-subuids' in cmd
        assert 'alloc /etc/subgid --add-subgids' in cmd
        assert 'loginctl enable-linger "$u"' in cmd
        assert 'actual_home=$(getent passwd "$u"' in cmd
        assert cmd.index('actual_home=') < cmd.index('[ -d "$h" ]')
        assert 'chmod 700 "$h"' in cmd
        assert 'usermod -d "$h" "$u"' in cmd
        assert 'usermod -d "$h" -m' not in cmd
        assert cmd.index('loginctl terminate-user "$u"') < cmd.index('usermod -d "$h" "$u"')
        assert 'systemctl stop "user@$uid.service"' in cmd
        assert 'systemctl restart "user@$uid.service"' in cmd
        assert 'systemctl start "user@$uid.service"' in cmd
        assert "$((start+65535))" in cmd
        assert "BEGIN{m=100000} {if($2+$3>m)m=$2+$3} END{print m}" in cmd

    def test_prepare_cmd_data_subvolume(self):
        cmd = layout().prepare_cmd()
        assert 'btrfs subvolume show "$data"' in cmd
        assert 'btrfs subvolume create "$data"' in cmd
        assert 'data=/home/news_bot/podman' in cmd
        assert 'stat -f -c %T' in cmd

    def test_prepare_cmd_custom_subuid_size(self):
        assert '$((start+131071))' in layout().prepare_cmd(subuid_size=131072)

    def test_prepare_cmd_without_data_subvolume(self):
        cmd = layout().prepare_cmd(ensure_data=False)
        assert 'useradd -m -U' in cmd
        assert 'btrfs subvolume' not in cmd
