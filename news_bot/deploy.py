#!/usr/bin/env python3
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


def _layout(secrets, instance_name=None):
    return RootlessLayout.from_secrets(secrets)


def build_context(secrets, instance_name=None):
    layout = _layout(secrets)
    raw = secrets.get('tg_get') or {}
    tg = {
        **raw,
        'llm_prompt': raw.get('llm_prompt') or raw.get('prompt') or '',
        'endpoints': raw.get('endpoints') or raw.get('llm_endpoint') or [],
        'models': raw.get('models') or raw.get('llm_model') or [],
    }
    bot = secrets.get('bot') or {}
    has_prompt = bool(tg['llm_prompt'].strip())
    version = str(secrets.get('image') or '').strip() or 'latest'
    return {
        **secrets,
        **layout.as_context(),
        'bot': bot,
        'tg_get': tg,
        'version': version,
        'has_users': bool(str(bot.get('users') or '').strip()),
        'channels_csv': _csv(tg.get('channels')),
        'endpoints_csv': _csv(tg['endpoints']),
        'models_csv': _csv(tg['models']),
        'llm_key_csv': _csv(tg.get('llm_key')),
        'prompt_file': f'{CONTAINER_CONFIG}/telegram_get.prompt' if has_prompt else '',
        'has_prompt': has_prompt,
    }


def make_files(secrets, instance_name=None):
    layout = _layout(secrets)
    files = [
        ('storage.conf.j2', layout.storage_conf, layout.opts('644')),
        ('99-driver.conf.j2', f'{layout.storage_conf_dir}/99-driver.conf', layout.opts('644')),
        ('news_bot.pod.j2', layout.quadlet('news_bot.pod'), layout.opts('644')),
        ('1-news_bot.container.j2', layout.quadlet('1-news_bot.container'), layout.opts('644')),
        ('2-telegram_get@.container.j2', layout.quadlet('2-telegram_get@.container'), layout.opts('644')),
        ('telegram_get-morning.timer.j2', layout.user_unit('telegram_get-morning.timer'), layout.opts('644')),
        ('telegram_get-evening.timer.j2', layout.user_unit('telegram_get-evening.timer'), layout.opts('644')),
        ('news_bot.conf.j2', layout.config('news_bot.conf'), layout.opts('600')),
        ('telegram_get.conf.j2', layout.config('telegram_get.conf'), layout.opts('600')),
    ]
    if (secrets.get('tg_get') or {}).get('llm_prompt') or (secrets.get('tg_get') or {}).get('prompt'):
        files.append(('telegram_get.prompt.j2', layout.config('telegram_get.prompt'), layout.opts('600')))
    if str((secrets.get('bot') or {}).get('users') or '').strip():
        files.append(('tokens.txt.j2', layout.state('tokens.txt'), layout.opts('600')))
    return files


def restart_cmd(secrets, instance_name=None):
    layout = _layout(secrets)
    rc = layout.runuser('')
    check = f'{rc}systemctl --user show 1-news_bot.service -p LoadState --value | grep -qx loaded'
    msg = ('1-news_bot.service was not generated; check ~/.config/containers/systemd '
           'and journalctl --user -xe')
    return (
        f'{rc}systemctl --user daemon-reload && '
        f'{check} || {{ echo "{msg}" >&2; exit 1; }} ; '
        f'{rc}systemctl --user enable --now '
        'telegram_get-morning.timer telegram_get-evening.timer && '
        f'{rc}systemctl --user restart 1-news_bot.service'
    )


deployer = ServiceDeployer({
    'templates_dir': BASE / 'templates',
    'secrets_file': BASE / 'secrets' / 'secrets.enc.yaml',
    'context_builder': build_context,
    'files': make_files,
    'setup_dirs': lambda secrets, instance_name=None: _layout(secrets).dirs(),
    'pre_deploy': lambda secrets, instance_name=None: _layout(secrets).prepare_cmd(),
    'restart_cmd': restart_cmd,
})

if __name__ == '__main__':
    deployer.run_cli()
