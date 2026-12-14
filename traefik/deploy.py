#!/usr/bin/env python3
"""Deploy Traefik on a rootless Podman host."""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.deploy import ServiceDeployer, TRAEFIK_DYNAMIC
from lib.rootless import MAP_HOST_LOOPBACK, RootlessLayout

BASE = Path(__file__).parent
CONFIG_DIR = '/etc/traefik'
DYNAMIC_DIR = TRAEFIK_DYNAMIC


def layout_for():
    return RootlessLayout.for_service(BASE.name)


def traefik_context(secrets, instance_name):
    layout = layout_for()
    return {
        'common': secrets['common'],
        'instance': secrets['instances'][instance_name],
        'instance_name': instance_name,
        'map_host_loopback': MAP_HOST_LOOPBACK,
        'pasta_network': layout.pasta_network,
        'log_dir': f'{layout.home}/logs',
    }


def make_files(secrets, instance_name):
    layout = layout_for()
    return [
        ('traefik.yml.j2', f'{CONFIG_DIR}/traefik.yml',
         {'owner': layout.root_owner, 'mode': '0640'}),
        ('dynamic1.yml.j2', f'{DYNAMIC_DIR}/dynamic1.yml',
         {'owner': layout.root_owner, 'mode': '0640'}),
        ('dynamic_tls.yml.j2', f'{DYNAMIC_DIR}/dynamic_tls.yml',
         {'owner': layout.root_owner, 'mode': '0640'}),
        ('traefik.container.j2', layout.quadlet('traefik.container'),
         {'owner': layout.owner, 'mode': '0644'}),
    ]


def make_setup_dirs(secrets, instance_name):
    layout = layout_for()
    return layout.dirs() + [
        (CONFIG_DIR, {'owner': layout.root_owner, 'mode': '0750'}),
        (DYNAMIC_DIR, {'owner': layout.root_owner, 'mode': '0750'}),
        (f'{layout.home}/logs', {'owner': layout.owner, 'mode': '0750'}),
    ]


def pre_deploy(secrets, instance_name):
    return layout_for().prepare_cmd(ensure_data=False)


def restart_cmd(secrets, instance_name):
    return layout_for().restart_units('traefik.service')


deployer = ServiceDeployer({
    'rootless': layout_for(),
    'templates_dir': BASE / 'templates',
    'secrets_file': BASE / 'secrets' / 'secrets.enc.yaml',
    'multi_instance': True,
    'context_builder': traefik_context,
    'files': make_files,
    'setup_dirs': make_setup_dirs,
    'pre_deploy': pre_deploy,
    'restart_cmd': restart_cmd,
})

if __name__ == '__main__':
    deployer.run_cli()
