"""Tests for lib/rootless.py — pure layout and shell-command logic."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lib.rootless import RootlessLayout


def layout(**overrides):
    return RootlessLayout.from_secrets(
        {'user': 'news-bot', 'home': '/home/news-bot', **overrides}
    )


class TestLayout:
    def test_defaults(self):
        L = RootlessLayout.from_secrets({})
        assert L.user == 'news-bot'
        assert L.home == '/home/news-bot'

    def test_overrides(self):
        L = layout(user='news_bot', home='/var/lib/news_bot')
        assert L.user == 'news_bot'
        assert L.home == '/var/lib/news_bot'

    def test_paths(self):
        L = layout()
        assert L.owner == 'news-bot:news-bot'
        assert L.data_dir == '/home/news-bot/podman'
        assert L.config_dir == '/home/news-bot/podman/config'
        assert L.state_dir == '/home/news-bot/podman/state'
        assert L.quadlet_dir == '/home/news-bot/.config/containers/systemd'
        assert L.user_unit_dir == '/home/news-bot/.config/systemd/user'
        assert L.storage_conf_dir == '/home/news-bot/.config/containers/storage.conf.d'

    def test_named_paths(self):
        L = layout()
        assert L.quadlet('x.pod') == '/home/news-bot/.config/containers/systemd/x.pod'
        assert L.user_unit('t.timer') == '/home/news-bot/.config/systemd/user/t.timer'
        assert L.config('c.conf') == '/home/news-bot/podman/config/c.conf'
        assert L.state('s.json') == '/home/news-bot/podman/state/s.json'

    def test_context_and_opts(self):
        L = layout()
        ctx = L.as_context()
        assert ctx['owner'] == 'news-bot:news-bot'
        assert ctx['data_dir'] == L.data_dir
        assert L.opts('600') == {'owner': 'news-bot:news-bot', 'mode': '600'}

    def test_dirs(self):
        dirs = dict(layout().dirs())
        assert dirs['/home/news-bot/podman'] == {'owner': 'news-bot:news-bot', 'mode': '700'}
        assert dirs['/home/news-bot/podman/config']['mode'] == '700'
        assert dirs['/home/news-bot/podman/state']['mode'] == '700'
        assert dirs['/home/news-bot/.config/containers/systemd']['owner'] == 'news-bot:news-bot'
        assert dirs['/home/news-bot/.config/containers/storage.conf.d']['owner'] == 'news-bot:news-bot'
        assert dirs['/home/news-bot/.config/systemd/user']['owner'] == 'news-bot:news-bot'

    def test_runuser(self):
        cmd = layout().runuser('systemctl --user status')
        assert cmd == (
            "runuser -u news-bot -- env HOME=/home/news-bot "
            "XDG_RUNTIME_DIR=/run/user/$(id -u news-bot) systemctl --user status"
        )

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
        assert 'data=/home/news-bot/podman' in cmd
        assert 'stat -f -c %T' in cmd

    def test_prepare_cmd_custom_subuid_size(self):
        assert '$((start+131071))' in layout().prepare_cmd(subuid_size=131072)

    def test_storage_conf_path(self):
        assert layout().storage_conf == '/home/news-bot/.config/containers/storage.conf'
