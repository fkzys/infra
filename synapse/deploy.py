#!/usr/bin/env python3
"""Deploy Synapse and PostgreSQL on a rootless Podman host."""

import shlex
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.deploy import ServiceDeployer, TRAEFIK_DYNAMIC
from lib.remote import write_secret_remote, ssh_run
from lib.rootless import MAP_HOST_LOOPBACK, RootlessLayout

BASE = Path(__file__).parent

DEFAULT_SYNAPSE_PORT = 18008

# The official Synapse image drops from root to 991:991 in start.py.
# keep-id maps that container UID/GID onto the host rootless user, so
# /home/synapse/podman stays owned by synapse and writable by the container.
SYNAPSE_UID = 991
SYNAPSE_GID = 991


def layout_for():
    return RootlessLayout.for_service(BASE.name)


def data_dir(secrets):
    return f'{layout_for().data_dir}/data'


def db_dir(secrets):
    return f'{layout_for().data_dir}/db'


def synapse_port(secrets):
    return secrets.get('synapse_port', DEFAULT_SYNAPSE_PORT)


def build_context(secrets, instance_name=None):
    layout = layout_for()
    livekit = secrets.get('livekit', {})
    missing = [key for key in ('as_token', 'hs_token') if not livekit.get(key)]
    if missing:
        sys.exit(
            'synapse secrets are missing '
            + ', '.join(f'livekit.{key}' for key in missing)
        )
    return {
        **secrets,
        **layout.as_context(),
        'data_path': data_dir(secrets),
        'db_path': db_dir(secrets),
        'synapse_port': synapse_port(secrets),
        'synapse_uid': SYNAPSE_UID,
        'synapse_gid': SYNAPSE_GID,
        'pasta_network': layout.pasta_network,
        'map_host_loopback': MAP_HOST_LOOPBACK,
    }


def make_files(secrets, instance_name=None):
    layout = layout_for()
    data = data_dir(secrets)
    server_name = secrets['synapse']['server_name']
    return [
        ('synapse.yml.j2', f'{TRAEFIK_DYNAMIC}/synapse.yml',
         {'owner': 'root:traefik', 'mode': '0640'}),
        ('synapse.pod.j2', layout.quadlet('synapse.pod'), layout.opts('0644')),
        ('1-postgresql.container.j2', layout.quadlet('1-postgresql.container'), layout.opts('0644')),
        ('2-synapse.container.j2', layout.quadlet('2-synapse.container'), layout.opts('0644')),
        ('homeserver.yaml.j2', f'{data}/homeserver.yaml',
         {'owner': layout.owner, 'mode': '0600'}),
        ('lk-jwt-registration.yaml.j2', f'{data}/lk-jwt-registration.yaml',
         {'owner': layout.owner, 'mode': '0600'}),
        ('log.config.j2', f'{data}/{server_name}.log.config',
         {'owner': layout.owner, 'mode': '0644'}),
    ]


def make_setup_dirs(secrets, instance_name=None):
    layout = layout_for()
    return layout.dirs() + [
        (data_dir(secrets), layout.opts('0700')),
        (db_dir(secrets), layout.opts('0700')),
        (TRAEFIK_DYNAMIC, {'owner': 'root:traefik', 'mode': '0750'}),
    ]


def pre_deploy(secrets, instance_name=None):
    return layout_for().prepare_cmd()


def restart_cmd(secrets, instance_name=None):
    layout = layout_for()
    units = 'synapse-pod.service 1-postgresql.service 2-synapse.service'
    return layout.restart_units(units)


def write_signing_key(secrets, target, port):
    sk = secrets.get('synapse', {}).get('signing_key')
    if not sk:
        return
    layout = layout_for()
    path = f"{data_dir(secrets)}/{secrets['synapse']['server_name']}.signing.key"
    write_secret_remote(target, sk, path, port)
    ssh_run(
        target,
        f'chown {shlex.quote(layout.owner)} {shlex.quote(path)} && '
        f'chmod 600 {shlex.quote(path)}',
        port,
    )
    print("  \033[0;32m✓\033[0m signing key written")


deployer = ServiceDeployer({
    'rootless': layout_for(),
    'templates_dir': BASE / 'templates',
    'secrets_file': BASE / 'secrets' / 'secrets.enc.yaml',
    'context_builder': build_context,
    'files': make_files,
    'setup_dirs': make_setup_dirs,
    'pre_deploy': pre_deploy,
    'restart_cmd': restart_cmd,
    'secrets_hooks': [write_signing_key],
})

if __name__ == '__main__':
    deployer.run_cli()
