#!/usr/bin/env python3
"""Deploy OpenCloud and Radicale on a rootless Podman host."""

import shlex
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.deploy import ServiceDeployer, TRAEFIK_DYNAMIC
from lib.rootless import MAP_HOST_LOOPBACK, RootlessLayout

BASE = Path(__file__).parent

DEFAULT_PORT = 18020
OPENCLOUD_UID = 1000
OPENCLOUD_GID = 1000


def layout_for():
    return RootlessLayout.for_service(BASE.name)


def opencloud_base(secrets):
    return f'{layout_for().data_dir}/opencloud'


def opencloud_config(secrets):
    return f'{opencloud_base(secrets)}/config'


def opencloud_data(secrets):
    return f'{opencloud_base(secrets)}/data'


def radicale_base(secrets):
    return f'{layout_for().data_dir}/radicale'


def radicale_config(secrets):
    return f'{radicale_base(secrets)}/config'


def radicale_data(secrets):
    return f'{radicale_base(secrets)}/data'


def opencloud_port(secrets):
    return secrets.get('opencloud_port', DEFAULT_PORT)


def build_context(secrets, instance_name=None):
    layout = layout_for()
    return {
        **secrets,
        **layout.as_context(),
        'opencloud_base': opencloud_base(secrets),
        'opencloud_config': opencloud_config(secrets),
        'opencloud_data': opencloud_data(secrets),
        'radicale_base': radicale_base(secrets),
        'radicale_config': radicale_config(secrets),
        'radicale_data': radicale_data(secrets),
        'opencloud_port': opencloud_port(secrets),
        'opencloud_uid': OPENCLOUD_UID,
        'opencloud_gid': OPENCLOUD_GID,
        'pasta_network': layout.pasta_network,
        'map_host_loopback': MAP_HOST_LOOPBACK,
    }


def make_files(secrets, instance_name=None):
    layout = layout_for()
    return [
        ('opencloud.yml.j2', f'{TRAEFIK_DYNAMIC}/opencloud.yml',
         {'owner': 'root:traefik', 'mode': '0640'}),
        ('opencloud.pod.j2', layout.quadlet('opencloud.pod'), layout.opts('0644')),
        ('opencloud.container.j2', layout.quadlet('opencloud.container'),
         layout.opts('0644')),
        ('radicale.container.j2', layout.quadlet('radicale.container'),
         layout.opts('0644')),
        ('opencloud-hairpin-proxy.container.j2',
         layout.quadlet('opencloud-hairpin-proxy.container'),
         layout.opts('0644')),
        ('radicale.config.j2', f'{radicale_config(secrets)}/config',
         layout.opts('0640')),
        ('opencloud.proxy.yaml.j2', f'{opencloud_config(secrets)}/proxy.yaml',
         layout.opts('0640')),
    ]


def make_setup_dirs(secrets, instance_name=None):
    layout = layout_for()
    return layout.dirs() + [
        (opencloud_base(secrets), layout.opts('0750')),
        (opencloud_config(secrets), layout.opts('0750')),
        (opencloud_data(secrets), layout.opts('0750')),
        (radicale_base(secrets), layout.opts('0750')),
        (radicale_config(secrets), layout.opts('0750')),
        (radicale_data(secrets), layout.opts('0750')),
        (TRAEFIK_DYNAMIC, {'owner': 'root:traefik', 'mode': '0750'}),
    ]


def pre_deploy(secrets, instance_name=None):
    layout = layout_for()
    cmd = layout.prepare_cmd()
    for path in (opencloud_base(secrets), radicale_base(secrets)):
        quoted = shlex.quote(path)
        cmd += (
            f'\nmkdir -p {quoted}'
            f'\nchown -R {layout.owner} {quoted}'
        )
    return cmd


def restart_cmd(secrets, instance_name=None):
    units = (
        'opencloud-pod.service opencloud-hairpin-proxy.service '
        'opencloud.service radicale.service'
    )
    return layout_for().restart_units(units)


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
