#!/usr/bin/env python3
"""Deploy the metrics stack on a rootless Podman host."""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.deploy import ServiceDeployer, TRAEFIK_DYNAMIC
from lib.rootless import MAP_HOST_LOOPBACK, RootlessLayout

BASE = Path(__file__).parent
REMOTE_BASE = '/opt/podman/metrics'
DEFAULT_GRAFANA_PORT = 13000


def layout_for():
    """Return the rootless layout for this service."""
    return RootlessLayout.for_service(BASE.name)


def grafana_port(instance):
    """Return the Grafana port for an instance."""
    return instance.get('grafana_port', DEFAULT_GRAFANA_PORT)


def build_context(secrets, instance_name):
    """Build the template context for a metrics instance."""
    layout = layout_for()
    instance = secrets['instances'][instance_name]
    return {
        'common': secrets.get('common', {}),
        'instance': instance,
        'instance_name': instance_name,
        'map_host_loopback': MAP_HOST_LOOPBACK,
        'pasta_network': layout.pasta_network,
        'grafana_port': grafana_port(instance),
    }


def make_files(secrets, instance_name):
    """Return the files to render and deploy."""
    layout = layout_for()
    return [
        ('metrics.pod.j2', layout.quadlet('metrics.pod'),
         {'owner': layout.owner, 'mode': '0644'}),
        ('1-prometheus.container.j2', layout.quadlet('1-prometheus.container'),
         {'owner': layout.owner, 'mode': '0644'}),
        ('2-node-exporter.container.j2', '/etc/containers/systemd/2-node-exporter.container',
         {'owner': 'root:root', 'mode': '0644'}),
        ('3-grafana.container.j2', layout.quadlet('3-grafana.container'),
         {'owner': layout.owner, 'mode': '0644'}),
        ('prometheus.yml.j2', f'{REMOTE_BASE}/prometheus/prometheus.yml',
         {'owner': layout.owner, 'mode': '0644'}),
        ('metrics.yml.j2', f'{TRAEFIK_DYNAMIC}/metrics-{instance_name}.yml',
         {'owner': 'root:traefik', 'mode': '0640'}),
    ]


def make_setup_dirs(secrets, instance_name):
    layout = layout_for()
    return layout.dirs() + [
        (REMOTE_BASE, {'owner': layout.owner, 'mode': '0755'}),
        (f'{REMOTE_BASE}/prometheus', {'owner': layout.owner, 'mode': '0755'}),
        (TRAEFIK_DYNAMIC, {'owner': 'root:traefik', 'mode': '0750'}),
    ]


def pre_deploy(secrets, instance_name):
    return layout_for().prepare_cmd(ensure_data=False)


def restart_cmd(secrets, instance_name):
    layout = layout_for()
    units = 'metrics-pod.service 1-prometheus.service 3-grafana.service'
    return ' && '.join([
        'systemctl daemon-reload',
        '{ systemctl reset-failed 2-node-exporter.service 2>/dev/null || true; }',
        'systemctl restart 2-node-exporter.service',
        layout.restart_units(units),
    ])


deployer = ServiceDeployer({
    'rootless': layout_for(),
    'templates_dir': BASE / 'templates',
    'secrets_file': BASE / 'secrets' / 'secrets.enc.yaml',
    'multi_instance': True,
    'context_builder': build_context,
    'files': make_files,
    'setup_dirs': make_setup_dirs,
    'pre_deploy': pre_deploy,
    'restart_cmd': restart_cmd,
})

if __name__ == '__main__':
    deployer.run_cli()
