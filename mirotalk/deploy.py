#!/usr/bin/env python3
"""Deploy MiroTalk on a rootless Podman host."""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.deploy import ServiceDeployer, TRAEFIK_DYNAMIC
from lib.rootless import MAP_HOST_LOOPBACK, RootlessLayout

BASE = Path(__file__).parent

DEFAULT_PORT = 18030
MIROTALK_UID = 1000
MIROTALK_GID = 1000


def layout_for():
    return RootlessLayout.for_service(BASE.name)


def mirotalk_port(secrets):
    return secrets.get('mirotalk_port', DEFAULT_PORT)


def build_context(secrets, instance_name=None):
    layout = layout_for()
    return {
        **secrets,
        **layout.as_context(),
        'mirotalk_port': mirotalk_port(secrets),
        'mirotalk_uid': MIROTALK_UID,
        'mirotalk_gid': MIROTALK_GID,
        'mirotalk_env_path': f'{layout.config_dir}/mirotalk.env',
        'pasta_network': layout.pasta_network,
        'map_host_loopback': MAP_HOST_LOOPBACK,
    }


def make_files(secrets, instance_name=None):
    layout = layout_for()
    return [
        ('mirotalk.yml.j2', f'{TRAEFIK_DYNAMIC}/mirotalk.yml',
         {'owner': 'root:traefik', 'mode': '0640'}),
        ('mirotalk.container.j2', layout.quadlet('mirotalk.container'),
         layout.opts('0644')),
        ('mirotalk.env.j2', f'{layout.config_dir}/mirotalk.env',
         layout.opts('0600')),
    ]


def make_setup_dirs(secrets, instance_name=None):
    layout = layout_for()
    return layout.dirs() + [
        (TRAEFIK_DYNAMIC, {'owner': 'root:traefik', 'mode': '0750'}),
    ]


def pre_deploy(secrets, instance_name=None):
    return layout_for().prepare_cmd(ensure_data=False)


def restart_cmd(secrets, instance_name=None):
    return layout_for().restart_units('mirotalk.service')


deployer = ServiceDeployer({
    'rootless': layout_for(),
    'templates_dir': BASE / 'templates',
    'secrets_file': BASE / 'secrets' / 'secrets.enc.yaml',
    'context_builder': build_context,
    'files': make_files,
    'setup_dirs': make_setup_dirs,
    'pre_deploy': pre_deploy,
    'restart_cmd': restart_cmd,
})

if __name__ == '__main__':
    deployer.run_cli()
