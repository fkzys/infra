#!/usr/bin/env python3
"""Deploy the news bot stack on a rootless Podman host."""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.deploy import ServiceDeployer
from lib.rootless import RootlessLayout

BASE = Path(__file__).parent
CONTAINER_CONFIG = '/app/config'


def _csv(value) -> str:
    if isinstance(value, (list, tuple)):
        return ','.join(str(v) for v in value)
    return '' if value is None else str(value)


def _layout(instance_name=None):
    return RootlessLayout.for_service(BASE.name)


def build_context(secrets, instance_name=None):
    layout = _layout()
    raw = secrets.get('tg_get') or {}
    tg = {
        **raw,
        'llm_prompt': raw.get('llm_prompt') or raw.get('prompt') or '',
        'endpoints': raw.get('endpoints') or raw.get('llm_endpoint') or [],
        'models': raw.get('models') or raw.get('llm_model') or [],
    }
    bot = secrets.get('bot') or {}
    has_prompt = bool(tg['llm_prompt'].strip())
    return {
        **secrets,
        **layout.as_context(),
        'bot': bot,
        'tg_get': tg,
        'channels_csv': _csv(tg.get('channels')),
        'endpoints_csv': _csv(tg['endpoints']),
        'models_csv': _csv(tg['models']),
        'llm_key_csv': _csv(tg.get('llm_key')),
        'prompt_file': f'{CONTAINER_CONFIG}/telegram_get.prompt' if has_prompt else '',
        'has_prompt': has_prompt,
    }


def make_files(secrets, instance_name=None):
    layout = _layout()
    files = [
        ('news_bot.pod.j2', layout.quadlet('news_bot.pod'), layout.opts('0644')),
        ('1-news_bot.container.j2', layout.quadlet('1-news_bot.container'), layout.opts('0644')),
        ('2-telegram_get@.container.j2', layout.quadlet('2-telegram_get@.container'), layout.opts('0644')),
        ('telegram_get-morning-weekdays.timer.j2', layout.user_unit('telegram_get-morning-weekdays.timer'), layout.opts('0644')),
        ('telegram_get-morning-weekends.timer.j2', layout.user_unit('telegram_get-morning-weekends.timer'), layout.opts('0644')),
        ('telegram_get-midday-weekdays.timer.j2', layout.user_unit('telegram_get-midday-weekdays.timer'), layout.opts('0644')),
        ('telegram_get-evening-weekdays.timer.j2', layout.user_unit('telegram_get-evening-weekdays.timer'), layout.opts('0644')),
        ('telegram_get-evening-weekends.timer.j2', layout.user_unit('telegram_get-evening-weekends.timer'), layout.opts('0644')),
        ('news_bot.conf.j2', layout.config('news_bot.conf'), layout.opts('0600')),
        ('telegram_get.conf.j2', layout.config('telegram_get.conf'), layout.opts('0600')),
    ]
    if (secrets.get('tg_get') or {}).get('llm_prompt') or (secrets.get('tg_get') or {}).get('prompt'):
        files.append(('telegram_get.prompt.j2', layout.config('telegram_get.prompt'), layout.opts('0644')))
    if str((secrets.get('bot') or {}).get('users') or '').strip():
        files.append(('tokens.txt.j2', layout.state('tokens.txt'), layout.opts('0600')))
    return files


def restart_cmd(secrets, instance_name=None):
    layout = _layout()
    rc = layout.runuser('')
    check = f'{rc}systemctl --user show 1-news_bot.service -p LoadState --value | grep -qx loaded'
    msg = ('1-news_bot.service was not generated; check ~/.config/containers/systemd '
           'and journalctl --user -xe')
    return (
        f'{rc}systemctl --user daemon-reload && '
        f'{check} || {{ echo "{msg}" >&2; exit 1; }} ; '
        f'{rc}systemctl --user enable --now '
        'telegram_get-morning-weekdays.timer telegram_get-morning-weekends.timer telegram_get-midday-weekdays.timer telegram_get-evening-weekdays.timer telegram_get-evening-weekends.timer && '
        f'{rc}systemctl --user restart 1-news_bot.service'
    )


deployer = ServiceDeployer({
    'rootless': _layout(),
    'templates_dir': BASE / 'templates',
    'secrets_file': BASE / 'secrets' / 'secrets.enc.yaml',
    'context_builder': build_context,
    'files': make_files,
    'setup_dirs': lambda secrets, instance_name=None: _layout().dirs(config_mode='0711'),
    'pre_deploy': lambda secrets, instance_name=None: _layout().prepare_cmd(),
    'restart_cmd': restart_cmd,
})

if __name__ == '__main__':
    deployer.run_cli()
