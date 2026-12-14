#!/usr/bin/env python3
"""Deploy Element Web and Synapse Admin on a rootless Podman host."""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.deploy import ServiceDeployer, TRAEFIK_DYNAMIC
from lib.rootless import MAP_HOST_LOOPBACK, RootlessLayout

BASE = Path(__file__).parent
REMOTE_BASE = '/opt/podman/element_synapse_admin'

DEFAULT_ELEMENT_PORT = 18080
DEFAULT_ADMIN_PORT = 18081


def layout_for():
    """Return the rootless layout for this service."""
    return RootlessLayout.for_service(BASE.name)


def build_context(secrets, instance_name=None):
    """Build the template context for Element."""
    layout = layout_for()
    return {
        **secrets,
        **layout.as_context(),
        'element_port': secrets.get('element_port', DEFAULT_ELEMENT_PORT),
        'admin_port': secrets.get('admin_port', DEFAULT_ADMIN_PORT),
        'pasta_network': layout.pasta_network,
        'map_host_loopback': MAP_HOST_LOOPBACK,
    }


def make_files(secrets, instance_name=None):
    """Return the files to render and deploy."""
    layout = layout_for()
    return [
        ('element.yml.j2', f'{TRAEFIK_DYNAMIC}/element.yml',
         {'owner': 'root:traefik', 'mode': '0640'}),
        ('element-web.container.j2', layout.quadlet('element-web.container'), layout.opts('0644')),
        ('synapse-admin.container.j2', layout.quadlet('synapse-admin.container'), layout.opts('0644')),
        ('element_config.json.j2', f'{REMOTE_BASE}/element_config.json',
         {'owner': 'root:root', 'mode': '0644'}),
        ('synapse_config.json.j2', f'{REMOTE_BASE}/synapse_config.json',
         {'owner': 'root:root', 'mode': '0644'}),
    ]


def make_setup_dirs(secrets, instance_name=None):
    """Return the directories to create before deploying."""
    layout = layout_for()
    return layout.dirs() + [
        (REMOTE_BASE, {'owner': 'root:root', 'mode': '0755'}),
        (TRAEFIK_DYNAMIC, {'owner': 'root:traefik', 'mode': '0750'}),
    ]


def pre_deploy(secrets, instance_name=None):
    """Return the shell command that prepares the host."""
    return layout_for().prepare_cmd(ensure_data=False)


def restart_cmd(secrets, instance_name=None):
    """Return the command that restarts the service units."""
    return layout_for().restart_units('element-web.service synapse-admin.service')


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
