#!/usr/bin/env python3
"""Deploy the Element Call stack (LiveKit and JWT service) on a rootless Podman host."""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.deploy import ServiceDeployer, TRAEFIK_DYNAMIC
from lib.rootless import MAP_HOST_LOOPBACK, RootlessLayout

BASE = Path(__file__).parent
REMOTE_BASE = '/opt/podman/element-call'

DEFAULT_LIVEKIT_PORT = 17880
DEFAULT_JWT_PORT = 18082


def layout_for():
    """Return the rootless layout for this service."""
    return RootlessLayout.for_service(BASE.name)


def build_context(secrets, instance_name=None):
    """Build the template context for Element Call."""
    layout = layout_for()
    livekit = secrets.get('livekit', {})
    missing = [
        key
        for key in ('rtc_domain', 'key', 'secret', 'as_token', 'hs_token')
        if not livekit.get(key)
    ]
    if missing:
        sys.exit(
            'element-call secrets are missing '
            + ', '.join(f'livekit.{key}' for key in missing)
        )
    return {
        **secrets,
        **layout.as_context(),
        'livekit_port': secrets.get('livekit_port', DEFAULT_LIVEKIT_PORT),
        'lk_jwt_port': secrets.get('lk_jwt_port', DEFAULT_JWT_PORT),
        'pasta_network': layout.pasta_network,
        'map_host_loopback': MAP_HOST_LOOPBACK,
    }


def make_files(secrets, instance_name=None):
    """Return the files to render and deploy."""
    layout = layout_for()
    return [
        ('element-call.yml.j2', f'{TRAEFIK_DYNAMIC}/element-call.yml',
         {'owner': 'root:traefik', 'mode': '0640'}),
        ('element-call.pod.j2', layout.quadlet('element-call.pod'), layout.opts('0644')),
        ('livekit.container.j2', layout.quadlet('livekit.container'), layout.opts('0644')),
        ('lk-jwt.container.j2', layout.quadlet('lk-jwt.container'), layout.opts('0644')),
        ('matrix-hairpin-proxy.container.j2',
         layout.quadlet('matrix-hairpin-proxy.container'), layout.opts('0644')),
        ('livekit.yaml.j2', f'{REMOTE_BASE}/config/livekit.yaml',
         {'owner': layout.owner, 'mode': '0600'}),
        ('lk-jwt-registration.yaml.j2', f'{REMOTE_BASE}/config/lk-jwt-registration.yaml',
         {'owner': layout.owner, 'mode': '0600'}),
    ]


def make_setup_dirs(secrets, instance_name=None):
    """Return the directories to create before deploying."""
    layout = layout_for()
    return layout.dirs() + [
        (REMOTE_BASE, layout.opts('0755')),
        (f'{REMOTE_BASE}/config', layout.opts('0755')),
        (TRAEFIK_DYNAMIC, {'owner': 'root:traefik', 'mode': '0750'}),
    ]


def pre_deploy(secrets, instance_name=None):
    """Return the shell command that prepares the host."""
    return layout_for().prepare_cmd(ensure_data=False)


def restart_cmd(secrets, instance_name=None):
    """Return the command that restarts the service units."""
    units = (
        'element-call-pod.service matrix-hairpin-proxy.service '
        'livekit.service lk-jwt.service'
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
