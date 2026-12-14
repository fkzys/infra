#!/usr/bin/env python3
"""Deploy sing-box proxy instances on a rootless Podman host."""

import shlex
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.deploy import ServiceDeployer, TRAEFIK_DYNAMIC
from lib.rootless import MAP_HOST_LOOPBACK, RootlessLayout
from lib.wlb import prepare_wlb, resolve_wlb

BASE = Path(__file__).parent

INSTANCES_KEY = 'instances'
DEFAULT_SING_BOX_PORT = 18443


def layout_for():
    return RootlessLayout.for_service(BASE.name)


def volume_path_for(secrets, instance_name):
    instance = secrets['instances'][instance_name]
    return instance.get('volume_path') or secrets['common']['volume_path']


def sing_box_port(instance):
    return instance.get('sing_box_port', DEFAULT_SING_BOX_PORT)


def build_context(secrets, instance_name):
    layout = layout_for()
    instance = secrets['instances'][instance_name]
    warp_instance = secrets.get('warp', {}).get(instance_name, {})

    basename = secrets['common']['basename']
    image = instance.get('image') or secrets['common']['image']
    volume_path = volume_path_for(secrets, instance_name)

    if secrets.get('relay_instances'):
        inbound_users = [{'name': name, **data} for name, data in secrets['relay_instances'].items()]
    else:
        inbound_users = secrets.get('users', [])

    return {
        **secrets,
        'basename': basename,
        'volume_path': volume_path,
        'cache_path': f'{layout.data_dir}/cache',
        'wlb_sessions_path': layout.state('wlb-sessions'),
        'reality': instance['reality'],
        'wlb': prepare_wlb(secrets, instance_name, INSTANCES_KEY),
        'current_instance': {
            **instance,
            'image': image,
            'warp_private_key': warp_instance.get('private_key', ''),
            'warp_ipv4': warp_instance.get('ipv4', ''),
            'warp_ipv6': warp_instance.get('ipv6', ''),
        },
        'inbound_users': inbound_users,
        'instance_name': instance_name,
        'map_host_loopback': MAP_HOST_LOOPBACK,
        'pasta_network': layout.pasta_network,
        'sing_box_port': sing_box_port(instance),
    }


def make_files(secrets, instance_name):
    layout = layout_for()
    basename = secrets['common']['basename']
    volume_path = volume_path_for(secrets, instance_name)
    settings_dir = f'{volume_path}/settings'
    settings_opts = {'owner': layout.root_owner, 'mode': '0640'}
    unit_opts = {'owner': layout.owner, 'mode': '0644'}
    container_opts = {'owner': layout.owner, 'mode': '0600'}
    files = [
        ('server_main.json.j2',     f'{settings_dir}/main.json', settings_opts),
        ('server_inbounds.json.j2', f'{settings_dir}/inbounds.json', settings_opts),
        ('server_ruleset.json.j2',  f'{settings_dir}/ruleset.json', settings_opts),
        ('server_warp.json.j2',     f'{settings_dir}/warp.json', settings_opts),
        ('server_container.j2',     layout.quadlet(f'{basename}.container'), container_opts),
        ('server_pod.j2',           layout.quadlet(f'{basename}.pod'), unit_opts),
        ('sing_box.yml.j2',         f'{TRAEFIK_DYNAMIC}/sing-box-{instance_name}.yml',
         {'owner': 'root:traefik', 'mode': '0640'}),
    ]
    if resolve_wlb(secrets, instance_name, INSTANCES_KEY):
        files += [
            ('wlb_bot.container.j2', layout.quadlet(f'{basename}-wlb.container'), container_opts),
            ('wlb_cookies_yandex.json.j2', f'{volume_path}/cookies/cookies-yandex.json',
             {'owner': layout.owner, 'mode': '0600'}),
            ('wlb_cookies_vk.json.j2', f'{volume_path}/cookies/cookies-vk.json',
             {'owner': layout.owner, 'mode': '0600'}),
        ]
    return files


def make_setup_dirs(secrets, instance_name):
    layout = layout_for()
    volume_path = volume_path_for(secrets, instance_name)
    settings_dir = f'{volume_path}/settings'
    dirs = layout.dirs() + [
        (settings_dir, {'owner': layout.root_owner, 'mode': '0750'}),
        (f'{layout.data_dir}/cache', {'owner': layout.owner, 'mode': '0700'}),
        (TRAEFIK_DYNAMIC, {'owner': 'root:traefik', 'mode': '0750'}),
    ]
    if resolve_wlb(secrets, instance_name, INSTANCES_KEY):
        dirs += [
            (f'{volume_path}/cookies', {'owner': layout.owner, 'mode': '0700'}),
            (layout.state('wlb-sessions'), {'owner': layout.owner, 'mode': '0700'}),
        ]
    return dirs


def pre_deploy(secrets, instance_name):
    layout = layout_for()
    volume_path = volume_path_for(secrets, instance_name)
    user = shlex.quote(layout.user)
    owner = shlex.quote(layout.owner)
    path = shlex.quote(volume_path)
    cache = shlex.quote(f'{layout.data_dir}/cache')
    return (
        layout.prepare_cmd(ensure_data=False)
        + f'\ninstall -d -m 0750 -o {user} -g {user} {path}'
        + f'\nchown -R {owner} {path}'
        + f'\ninstall -d -m 0700 -o {user} -g {user} {cache}'
        + f'\nchown -R {owner} {cache}'
        + '\ngetent group traefik >/dev/null || { echo "group traefik is required" >&2; exit 1; }'
        + '\n' + layout.cert_access_cmd()
    )


def restart_cmd(secrets, instance_name):
    layout = layout_for()
    basename = secrets['common']['basename']

    units = f'{basename}-pod.service {basename}.service'
    if prepare_wlb(secrets, instance_name, INSTANCES_KEY):
        units += f' {basename}-wlb.service'
    return layout.restart_units(units)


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
