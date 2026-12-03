#!/usr/bin/env python3
"""Deploy base system configuration: SSH, sysctl, journald, shell, and timers."""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.deploy import ServiceDeployer

BASE = Path(__file__).parent

deployer = ServiceDeployer({
    'templates_dir': BASE / 'templates',
    'secrets_file': BASE / 'secrets' / 'secrets.enc.yaml',
    'multi_instance': True,
    'files': [
        ('sshd_config.j2', '/etc/ssh/sshd_config.d/10-default.conf',
         {'owner': 'root:root', 'mode': '0644'}),
        ('10-default-sysctl.conf.j2', '/etc/sysctl.d/10-default.conf',
         {'owner': 'root:root', 'mode': '0644'}),
        ('11-overcommit_memory.conf.j2', '/etc/sysctl.d/11-overcommit_memory.conf',
         {'owner': 'root:root', 'mode': '0644'}),
        ('10-default.network.j2', '/etc/systemd/network/10-default.network',
         {'owner': 'root:root', 'mode': '0644'}),
        ('journald.conf.j2', '/etc/systemd/journald.conf',
         {'owner': 'root:root', 'mode': '0644'}),
        ('storage-btrfs.conf.j2', '/etc/containers/storage.rootless.conf.d/99-btrfs.conf',
         {'owner': 'root:root', 'mode': '0644'}),
        ('bash_profile.j2', '/root/.bash_profile',
         {'owner': 'root:root', 'mode': '0644'}),
        ('bashrc.j2', '/root/.bashrc',
         {'owner': 'root:root', 'mode': '0644'}),
        ('config.fish.j2', '/root/.config/fish/config.fish',
         {'owner': 'root:root', 'mode': '0644'}),
        ('paccache.timer.j2', '/etc/systemd/system/10-paccache_user.timer',
         {'owner': 'root:root', 'mode': '0644'}),
        ('paccache.service.j2', '/etc/systemd/system/10-paccache_user.service',
         {'owner': 'root:root', 'mode': '0644'}),
        ('btrfs-scrub.timer.j2', '/etc/systemd/system/10-btrfs_scrub.timer',
         {'owner': 'root:root', 'mode': '0644'}),
        ('btrfs-scrub.service.j2', '/etc/systemd/system/10-btrfs_scrub.service',
         {'owner': 'root:root', 'mode': '0644'}),
        ('sysctl-boot.timer.j2', '/etc/systemd/system/10-sysctl_user.timer',
         {'owner': 'root:root', 'mode': '0644'}),
        ('sysctl-boot.service.j2', '/etc/systemd/system/10-sysctl_user.service',
         {'owner': 'root:root', 'mode': '0644'}),
    ],
    'setup_dirs': ['/etc/containers/storage.rootless.conf.d'],
    'restart_cmd': (
        'sshd -t && '
        'systemctl daemon-reload && '
        'sysctl --system && '
        'systemctl try-reload-or-restart systemd-journald && '
        'systemctl enable --now 10-paccache_user.timer 10-btrfs_scrub.timer 10-sysctl_user.timer'
    ),
})

if __name__ == '__main__':
    deployer.run_cli()
