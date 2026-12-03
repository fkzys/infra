#!/usr/bin/env python3
"""Client/router config generator with pluggable config storage.

Renders client and router configs into .output/ and optionally uploads them to
Gcore FastEdge or Cloudflare Workers KV. Also lists users and inspects or
revokes the configs stored in KV.

Usage:
    python generate.py generate [--upload] [--backend NAME] [--target ...]
                                [--user NAME ...]
    python generate.py gen-token [--user NAME ...] [-n COUNT]
    python generate.py users [--kv] [--backend NAME]
    python generate.py kv-list [--prefix PREFIX] [--short-id | --full-id]
    python generate.py kv-revoke USERNAME [-y]
    python generate.py kv-purge [-y]

Uploaded URLs are recorded in .output/urls.json and .output/urls.md.
"""

import sys
import json
import secrets as secrets_module
import argparse
from pathlib import Path
from datetime import datetime

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.sops import decrypt_sops
from lib.jinja import create_jinja_env
from lib.cloudflare import create_uploader as create_cloudflare_uploader
from lib.gcore import create_uploader as create_gcore_uploader

BASE = Path(__file__).parent
TEMPLATES_DIR = BASE / 'templates'
SECRETS_FILE = BASE / 'secrets' / 'secrets.enc.yaml'
OUTPUT_DIR = BASE / '.output'

BACKENDS = {
    'gcore': create_gcore_uploader,
    'cloudflare': create_cloudflare_uploader,
}
DEFAULT_BACKEND = 'gcore'
BACKEND_LABELS = {'gcore': 'Gcore', 'cloudflare': 'Cloudflare'}


def get_uploader(secrets, backend):
    """Return an uploader for backend, warning when it is not configured."""
    uploader = BACKENDS[backend](secrets)
    if not uploader:
        print(f"⚠ {BACKEND_LABELS[backend]} not configured in secrets",
              file=sys.stderr)
    return uploader


def get_jinja_env():
    """Create the Jinja environment used for config templates."""
    env = create_jinja_env(TEMPLATES_DIR)
    env.filters['to_json'] = lambda x: json.dumps(x, ensure_ascii=False)
    return env


def render_json(env, template_name, context):
    """Render template and validate JSON."""
    rendered = env.get_template(template_name).render(**context)
    try:
        parsed = json.loads(rendered)
        return json.dumps(parsed, indent=2, ensure_ascii=False)
    except json.JSONDecodeError as e:
        print(f"Invalid JSON in {template_name}: {e}", file=sys.stderr)
        print(f"Near: {rendered[max(0, e.pos - 50):e.pos + 50]}", file=sys.stderr)
        sys.exit(1)


def get_user_by_name(secrets, name):
    """Return the user with the given name, or None."""
    return next(
        (u for u in secrets.get('users', []) if u['name'] == name),
        None
    )


def get_user_token(user):
    """Return the user's token, generating and reporting one if it is missing."""
    token = user.get('token')
    if not token:
        token = secrets_module.token_urlsafe(24)
        print(f"  ⚠ User '{user['name']}' has no token! "
              f"Add to secrets.yaml:", file=sys.stderr)
        print(f"    token: \"{token}\"", file=sys.stderr)
    return token


def filter_users(secrets, user_names=None, user_type=None):
    """Return users filtered by names and/or type.

    Args:
        secrets: decrypted secrets dict
        user_names: list of usernames to include, or None for all
        user_type: 'client' or 'router', or None for any
    """
    users = secrets.get('users', [])
    if user_names:
        unknown = [n for n in user_names if not get_user_by_name(secrets, n)]
        if unknown:
            all_names = [u['name'] for u in users]
            print(f"Unknown user(s): {', '.join(unknown)}. "
                  f"Available: {', '.join(all_names)}", file=sys.stderr)
            sys.exit(1)
        users = [u for u in users if u['name'] in user_names]
    if user_type:
        users = [u for u in users if u.get('type', 'client') == user_type]
    return users


def format_user_label(username, token, show_id='short'):
    """Build a '[name] (id)' label for a user/token pair.

    Args:
        username: display name
        token: user token, or None
        show_id: 'short' (first 6 chars), 'full', or 'none'
    """
    if show_id == 'none' or not token:
        return f"[{username}]"
    shown = token if show_id == 'full' else token[:6]
    return f"[{username}] ({shown})"


def load_existing_urls():
    """Load previously saved urls.json, return empty structure if missing."""
    urls_file = OUTPUT_DIR / 'urls.json'
    if urls_file.exists():
        try:
            return json.loads(urls_file.read_text())
        except (json.JSONDecodeError, OSError):
            pass
    return {'clients': {}, 'routers': {}}


def save_urls(urls):
    """Merge new URLs into existing urls.json and regenerate urls.md."""
    if not urls.get('clients') and not urls.get('routers'):
        return

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    # Merge with existing data so single-user uploads don't erase others
    existing = load_existing_urls()
    existing.setdefault('clients', {}).update(urls.get('clients', {}))
    existing.setdefault('routers', {}).update(urls.get('routers', {}))

    urls_file = OUTPUT_DIR / 'urls.json'
    urls_file.write_text(json.dumps(existing, indent=2, ensure_ascii=False))
    print(f"\n📋 URLs saved to: {urls_file}")

    # Regenerate full .md from merged data, preserving insertion order
    readme_file = OUTPUT_DIR / 'urls.md'
    with open(readme_file, 'w') as f:
        f.write("# Config URLs\n\n")
        f.write(f"Updated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n")
        f.write("⚠️ **Keep these URLs private!**\n\n")
        if existing.get('clients'):
            f.write("## Clients\n\n")
            for name, url in existing['clients'].items():
                f.write(f"### {name}\n```\n{url}\n```\n\n")
        if existing.get('routers'):
            f.write("## Routers\n\n")
            for router_name, router_urls in existing['routers'].items():
                f.write(f"### {router_name}\n\n")
                for config_type, url in router_urls.items():
                    f.write(f"**{config_type}:**\n```\n{url}\n```\n\n")
    print(f"📋 URLs readme: {readme_file}")


def cmd_gen_token(args):
    """Print generated tokens or secrets.yaml entries for users."""
    count = args.count or 1
    length = args.token_length

    if args.user:
        users = args.user if isinstance(args.user, list) else [args.user]
        print("# Add these to your secrets.enc.yaml under the user entry:\n")
        for user in users:
            token = secrets_module.token_urlsafe(length)
            print(f"  - name: {user}")
            print(f"    token: \"{token}\"")
            print()
    else:
        print(f"# {count} generated token(s) ({length} bytes → "
              f"{len(secrets_module.token_urlsafe(length))} chars):\n")
        for _ in range(count):
            print(f"  {secrets_module.token_urlsafe(length)}")


def cmd_list_kv(secrets, args):
    """Print the KV contents as a tree grouped by user token."""
    uploader = get_uploader(secrets, args.backend)
    if not uploader:
        sys.exit(1)

    token_map = {}
    for user in secrets.get('users', []):
        token = user.get('token')
        if token:
            token_map[token] = user['name']

    keys = uploader.list_all_keys(prefix=args.prefix or '')
    if not keys:
        print("No keys found in KV")
        return

    print(f"{len(keys)} total keys:\n")

    grouped = {}
    for key_info in keys:
        key_name = key_info['name']
        parts = key_name.split('/', 1)
        grouped.setdefault(parts[0], []).append(parts[1] if len(parts) > 1 else '')

    show_id = 'full' if args.full_id else 'short' if args.short_id else 'none'

    entries = []
    for token_prefix, files in grouped.items():
        username = token_map.get(token_prefix, '???')
        entries.append((username, token_prefix, sorted(files)))
    entries.sort(key=lambda entry: entry[0].lower())

    print("kv")
    for i, (username, token_prefix, files) in enumerate(entries):
        is_last_user = i == len(entries) - 1
        branch = '└──' if is_last_user else '├──'
        print(f"{branch} {format_user_label(username, token_prefix, show_id)}")
        child_indent = '    ' if is_last_user else '│   '
        for j, f in enumerate(files):
            file_branch = '└──' if j == len(files) - 1 else '├──'
            print(f"{child_indent}{file_branch} {f}")


def cmd_revoke(secrets, args):
    """Delete all KV configs belonging to a user."""
    uploader = get_uploader(secrets, args.backend)
    if not uploader:
        sys.exit(1)

    user = get_user_by_name(secrets, args.username)
    if not user:
        print(f"User '{args.username}' not found in secrets", file=sys.stderr)
        sys.exit(1)

    token = user.get('token')
    if not token:
        print(f"User '{args.username}' has no token", file=sys.stderr)
        sys.exit(1)

    if not args.yes:
        print(f"This will delete ALL configs for '{args.username}' from KV.")
        if input("Continue? [y/N] ").strip().lower() != 'y':
            print("Aborted")
            return

    deleted = uploader.delete_by_prefix(token)
    if deleted:
        for key in deleted:
            print(f"  ✗ Deleted: {key}")
        print(f"\n✓ Revoked {len(deleted)} config(s) for '{args.username}'")
    else:
        print(f"No configs found for '{args.username}'")


def cmd_purge_kv(secrets, args):
    """Delete every key from the KV store."""
    uploader = get_uploader(secrets, args.backend)
    if not uploader:
        sys.exit(1)

    keys = uploader.list_all_keys()
    if not keys:
        print("KV is already empty")
        return

    if not args.yes:
        print(f"This will delete ALL {len(keys)} key(s) from KV.")
        if input("Type 'yes' to confirm: ").strip().lower() != 'yes':
            print("Aborted")
            return

    for key_info in keys:
        uploader.delete(key_info['name'])
        print(f"  ✗ Deleted: {key_info['name']}")
    print(f"\n✓ Purged {len(keys)} key(s) from KV")


def cmd_list_users(secrets, args):
    """Print users from secrets, optionally grouped by KV presence."""
    users = secrets.get('users', [])
    if not users:
        print("No users found in secrets")
        return
    users = sorted(users, key=lambda u: u['name'].lower())

    kv_tokens = None
    if args.kv:
        uploader = get_uploader(secrets, args.backend)
        if not uploader:
            sys.exit(1)
        kv_tokens = {
            key_info['name'].split('/', 1)[0]
            for key_info in uploader.list_all_keys()
        }

    print(f"Users ({len(users)} total):\n")
    if kv_tokens is None:
        for user in users:
            print(f"  {format_user_label(user['name'], user.get('token'))}")
        print()
        return

    groups = (
        ('In KV', [u for u in users if u.get('token') in kv_tokens]),
        ('Not in KV', [u for u in users if u.get('token') not in kv_tokens]),
    )
    for title, group in groups:
        print(f"{title} ({len(group)}):")
        for user in group:
            print(f"  {format_user_label(user['name'], user.get('token'))}")
        print()


def generate_client_configs(secrets, env, users, uploader=None):
    """Generate configs for client-type users.

    Args:
        users: pre-filtered list of client users
    """
    clients_dir = OUTPUT_DIR / 'clients'
    clients_dir.mkdir(parents=True, exist_ok=True)
    urls = {}

    for user in users:
        context = {**secrets, 'current_user': user}
        # Include relay_instances in context if it exists (clients connect to relays)
        if 'relay_instances' in secrets:
            context['relay_instances'] = secrets['relay_instances']
        config = render_json(env, 'client.json.j2', context)

        output_file = clients_dir / f"client_{user['name']}.json"
        output_file.write_text(config)
        print(f"✓ Created: {output_file}")

        if uploader:
            token = get_user_token(user)
            url = uploader.upload(f"{token}/config.json", config)
            urls[user['name']] = url
            print(f"  ↳ URL: {url}")

    return urls


def generate_router_configs(secrets, env, users, uploader=None):
    """Generate configs for router-type users.

    Args:
        users: pre-filtered list of router users
    """
    if not users:
        return {}

    urls = {}
    for router_user in users:
        router_name = router_user['name']
        router_dir = OUTPUT_DIR / 'router' / router_name
        router_dir.mkdir(parents=True, exist_ok=True)

        context = {**secrets, 'current_user': router_user}
        # Include relay_instances in context if it exists (routers connect to relays)
        if 'relay_instances' in secrets:
            context['relay_instances'] = secrets['relay_instances']
        router_urls = {}
        token = get_user_token(router_user) if uploader else None

        main_config = render_json(env, 'router_main.json.j2', context)
        (router_dir / 'sing-box.json').write_text(main_config)
        print(f"✓ Created: {router_dir / 'sing-box.json'}")

        if uploader and token:
            url = uploader.upload(f"{token}/main.json", main_config)
            router_urls['main'] = url
            print(f"  ↳ URL: {url}")

        prx_filename = 'sing-box_prx.json'
        prx_config = render_json(env, 'router_prx.json.j2', context)
        (router_dir / prx_filename).write_text(prx_config)
        print(f"✓ Created: {router_dir / prx_filename}")

        if uploader and token:
            url = uploader.upload(f"{token}/{prx_filename}", prx_config)
            router_urls['prx'] = url
            print(f"  ↳ URL: {url}")

        if router_urls:
            urls[router_name] = router_urls

    return urls


def cmd_generate(args):
    """Handle 'generate' subcommand."""
    secrets = decrypt_sops(SECRETS_FILE)
    env = get_jinja_env()

    uploader = None
    if args.upload:
        uploader = get_uploader(secrets, args.backend)
        if not uploader:
            print("⚠ Continuing without upload...", file=sys.stderr)

    all_urls = {'clients': {}, 'routers': {}}
    targets = args.target

    if 'all' in targets or 'clients' in targets:
        client_users = filter_users(secrets, args.user, user_type='client')
        if client_users:
            all_urls['clients'] = generate_client_configs(
                secrets, env, client_users, uploader)

    if 'all' in targets or 'router' in targets:
        router_users = filter_users(secrets, args.user, user_type='router')
        if router_users:
            all_urls['routers'] = generate_router_configs(
                secrets, env, router_users, uploader)

    if uploader:
        save_urls(all_urls)


def cmd_kv_list(args):
    """Handle 'kv-list' subcommand."""
    secrets = decrypt_sops(SECRETS_FILE)
    cmd_list_kv(secrets, args)


def cmd_kv_revoke(args):
    """Handle 'kv-revoke' subcommand."""
    secrets = decrypt_sops(SECRETS_FILE)
    cmd_revoke(secrets, args)


def cmd_kv_purge(args):
    """Handle 'kv-purge' subcommand."""
    secrets = decrypt_sops(SECRETS_FILE)
    cmd_purge_kv(secrets, args)


def cmd_users(args):
    """Handle 'users' subcommand."""
    secrets = decrypt_sops(SECRETS_FILE)
    cmd_list_users(secrets, args)


def add_backend_arg(parser):
    """Add the shared --backend option to a subcommand parser."""
    parser.add_argument(
        '--backend',
        choices=sorted(BACKENDS),
        default=DEFAULT_BACKEND,
        help=f'Config storage backend (default: {DEFAULT_BACKEND})',
    )


def main():
    """Parse arguments and dispatch to the selected subcommand."""
    parser = argparse.ArgumentParser(
        description='sing-box client/router config generator',
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest='command', required=True)

    p_gen = sub.add_parser('generate', help='Generate configs (local + optional upload)',
                           formatter_class=argparse.RawDescriptionHelpFormatter,
                           epilog="""examples:
  python generate.py generate                        Generate all locally
  python generate.py generate --upload               Generate + upload
  python generate.py generate --upload --backend cloudflare
  python generate.py generate --user alice bob       Only these users
  python generate.py generate --target clients       Only client configs
  python generate.py generate --upload --user alice  Upload only alice""")
    p_gen.add_argument('--upload', action='store_true',
                       help='Upload configs to the selected backend')
    add_backend_arg(p_gen)
    p_gen.add_argument('--target', choices=['all', 'clients', 'router'],
                       nargs='+', default=['all'],
                       help='What to generate (default: all)')
    p_gen.add_argument('--user', nargs='+', metavar='NAME',
                       help='Generate only for these user(s)')
    p_gen.set_defaults(func=cmd_generate)

    p_tok = sub.add_parser('gen-token', help='Generate secure token(s)',
                           formatter_class=argparse.RawDescriptionHelpFormatter,
                           epilog="""examples:
  python generate.py gen-token                   Generate 1 random token
  python generate.py gen-token --user bob alice  Tokens formatted for secrets.yaml
  python generate.py gen-token -n 5              Generate 5 tokens""")
    p_tok.add_argument('--user', nargs='+', metavar='NAME',
                       help='Format tokens as secrets.yaml entries for these users')
    p_tok.add_argument('-n', '--count', type=int,
                       help='Number of tokens to generate')
    p_tok.add_argument('--token-length', type=int, default=24,
                       help='Token byte length (default: 24)')
    p_tok.set_defaults(func=cmd_gen_token)

    p_users = sub.add_parser('users', help='List users from secrets',
                             formatter_class=argparse.RawDescriptionHelpFormatter,
                             epilog="""examples:
  python generate.py users                   List all users
  python generate.py users --kv              Also check which users exist in KV
  python generate.py users --kv --backend cloudflare""")
    p_users.add_argument('--kv', action='store_true',
                         help='Check whether each user has configs in KV')
    add_backend_arg(p_users)
    p_users.set_defaults(func=cmd_users)

    p_kv_list = sub.add_parser('kv-list', help='List all keys in KV store')
    p_kv_list.add_argument('--prefix',
                           help='Filter keys by prefix')
    id_group = p_kv_list.add_mutually_exclusive_group()
    id_group.add_argument('--short-id', action='store_true',
                          help='Show first 6 characters of user tokens')
    id_group.add_argument('--full-id', action='store_true',
                          help='Show full user tokens (default: hide tokens)')
    add_backend_arg(p_kv_list)
    p_kv_list.set_defaults(func=cmd_kv_list)

    p_kv_rev = sub.add_parser('kv-revoke',
                              help='Delete all configs for a user from KV')
    p_kv_rev.add_argument('username', help='User whose configs to delete')
    p_kv_rev.add_argument('-y', '--yes', action='store_true',
                          help='Skip confirmation prompt')
    add_backend_arg(p_kv_rev)
    p_kv_rev.set_defaults(func=cmd_kv_revoke)

    p_kv_purge = sub.add_parser('kv-purge',
                                help='Delete ALL keys from KV store')
    p_kv_purge.add_argument('-y', '--yes', action='store_true',
                            help='Skip confirmation prompt')
    add_backend_arg(p_kv_purge)
    p_kv_purge.set_defaults(func=cmd_kv_purge)

    args = parser.parse_args()
    args.func(args)


if __name__ == '__main__':
    main()
