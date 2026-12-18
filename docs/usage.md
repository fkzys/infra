# infra

## Adding a new service

1. Create `<service>/templates/`, `<service>/secrets/`, `<service>/deploy.py`
2. Write Jinja2 templates (replace hardcoded secrets with variables)
3. Create SOPS-encrypted secrets
4. Write `deploy.py`:

```python
#!/usr/bin/env python3
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.deploy import ServiceDeployer

BASE = Path(__file__).parent

deployer = ServiceDeployer({
    'templates_dir': BASE / 'templates',
    'secrets_file': BASE / 'secrets' / 'secrets.enc.yaml',
    'files': [
        ('myservice.container.j2', '/etc/containers/systemd/myservice.container'),
        ('config.yml.j2', '/opt/podman/myservice/config.yml'),
        ('secret.conf.j2', '/etc/myservice/secret.conf', {'owner': 'root:root', 'mode': '0600'}),
    ],
    'setup_dirs': ['/opt/podman/myservice'],
    # string — same command for every instance:
    'restart_cmd': 'systemctl daemon-reload && systemctl restart myservice',
    # or callable(secrets, instance_name) — dynamic command per instance:
    # 'restart_cmd': lambda secrets, instance_name: f"systemctl --user restart myservice-{instance_name}",
})

if __name__ == '__main__':
    deployer.run_cli()
```

5. Test: `render` then `diff` then `deploy`

Rootless services use `RootlessLayout.for_service(BASE.name)` from `lib/rootless.py`; the host user is the directory name as-is. Paths, directory modes and unit restarts come from that layout instead of hardcoded values. Pass the layout as `'rootless': layout_for()` to `ServiceDeployer` so `--pull` and `--reload` run as the service user.

## File and directory permissions

Outside rootless deploys, files default to `root:root` with mode `0644` and directories default to `root:root` with mode `0755`, while unspecified `owner` or `mode` fields fall back to those defaults.\
These defaults are applied on every deploy to all listed files and directories, including ones that already exist, so an explicitly restrictive mode must be set in the deploy config.\
Rootless deploys apply only the options given explicitly.

Files in the `files` list support an optional third element — a dict with `owner` and/or `mode`:

```python
'files': [
    ('config.yml.j2', '/opt/podman/myservice/config.yml'),                           # no perms
    ('wg0.conf.j2', '/etc/wireguard/wg0.conf', {'owner': 'root:root', 'mode': '0600'}),   # both
    ('opencloud.proxy.yaml.j2', '/home/opencloud/podman/opencloud/config/proxy.yaml', {'owner': 'opencloud:opencloud', 'mode': '0640'}),  # owner + mode
    ('backup.sh.j2', '/root/scripts/backup.sh', {'owner': 'root:root', 'mode': '0700'}),  # script
]
```

Applied after rsync via `chown`/`chmod` over SSH when the remote owner or mode differs.\
Shown in `render` and `diff` output, and `diff` reports permission-only differences too.\
`owner` accepts user or `user:group` names or numeric IDs, while `mode` must be a 3- or 4-digit octal string.

Directories in `setup_dirs` accept the same optional `{'owner', 'mode'}` dict:

```python
'setup_dirs': [
    '/root/scripts',
    ('/home/opencloud/podman/opencloud', {'owner': 'opencloud:opencloud'}),
    ('/home/opencloud/podman/opencloud/config', {'owner': 'opencloud:opencloud', 'mode': '0750'}),
],
```

Directories are created with `mkdir -p`, then the listed directories receive `chown`/`chmod` over SSH.\
Intermediate parents created by `mkdir -p` inherit the remote umask and are not changed.\
Unlike file permissions, directory permissions are not shown in `render`/`diff`.

## Restart command

`restart_cmd` controls what runs after files change. It can be a **string** or a **callable**:

```python
# Static — same command for all instances
'restart_cmd': 'systemctl daemon-reload && systemctl restart myservice',

# Dynamic — receives (secrets, instance_name), returns command string
'restart_cmd': lambda secrets, instance_name: (
    f"systemctl --user daemon-reload"
    f" && systemctl --user restart myservice-{instance_name}"
),
```

Useful when the restart command depends on per-instance secrets or unit names.

`deploy` doesn't pull images: Podman pulls a missing image when the unit starts, but an existing tag is not refreshed. Use `--pull` to fetch the versions declared by the rendered container units.

## Pulling images and reloading units

`--pull` and `--reload` work on their own, without a command, and perform only their own action — no file sync, no restart:

```bash
python deploy.py --pull                 # pull images declared by rendered *.container units
python deploy.py --reload               # systemctl --user daemon-reload and systemctl daemon-reload when rootful
python deploy.py --pull --reload        # pull, then reload
```

Multi-instance services take instance names or `--all`:

```bash
python deploy.py --pull --all
python deploy.py --reload instance1 instance2
```

With `deploy`, the flags run after files and symlinks are synced and before the restart:

```bash
python deploy.py deploy --all --pull                  # sync + pull + restart; when files changed
python deploy.py deploy --all --no-restart --pull --reload
```

Images come from the `Image=` lines of the rendered `*.container` units. Units under the rootless home directory are pulled by the service user via `runuser`; units under `/etc/containers/systemd` are pulled as root. The same split applies to `--reload`: rootless units get `systemctl --user daemon-reload`, rootful units get `systemctl daemon-reload`. A mixed service (e.g. `metrics` with its rootful node-exporter) gets both.

## Dynamic file paths

`files` and `setup_dirs` can be **callables** that receive `(secrets, instance_name)` and return a list:

```python
# Dynamic paths per instance
'files': lambda secrets, instance_name: [
    ('container.j2', f'/etc/containers/systemd/{secrets["common"]["basename"]}.container'),
    ('config.yml.j2', f'/opt/podman/{secrets["common"]["basename"]}/config.yml'),
],
'setup_dirs': lambda secrets, instance_name: [
    f'/opt/podman/{secrets["common"]["basename"]}',
],
```

Useful when paths depend on secrets (e.g., container name from `common.basename`).\
Static lists still work as before — callable is checked first.

## Symlinks

`symlinks` is a list of `(link, target)` pairs. The link is created or replaced
with `ln -sfn`, so `render`, `diff` and `deploy` all understand it:

```python
'symlinks': [
    ('/etc/systemd/user/example.service', '/dev/null'),
],
```

A link to `/dev/null` masks the systemd user unit for every user, equivalent to
`systemctl --global mask example.service`.

`symlinks` can also be a callable that receives `(secrets, instance_name)`, and
each link or target can be a callable that receives `secrets`.

## Multi-instance services with `instances_key`

The `ServiceDeployer` supports deploying multiple instances of the same service from a single secrets file.\
By default, it looks for an `instances:` key in the secrets, but this can be overridden via `instances_key`:

```python
# Default — reads secrets['instances']
deployer = ServiceDeployer({
    'multi_instance': True,
})

# Custom key — reads secrets['relay_instances']
deployer = ServiceDeployer({
    'multi_instance': True,
    'instances_key': 'relay_instances',
})
```

The CLI (`list`, `render`, `diff`, `deploy --all`) uses this key to enumerate available instances.\
This allows a single secrets file to manage different logical groups (e.g., proxy nodes and relay nodes) with separate deploy scripts.

## SSH multiplexing

All remote work goes through `lib/remote.py`, which enables OpenSSH connection multiplexing (`ControlMaster=auto` + `ControlPersist=60s`).\
A deploy opens **one** TCP connection and authenticates **once** per host; every following `ssh` — including the `ssh` that rsync\
spawns via `-e` — reuses it as a channel:

```
first ssh/rsync → master connection + auth
rest of the run → channels over the same connection
```

One master per `user@host:port`, named by OpenSSH's `%C` token (hash of local host, remote host, port and user).\
Control sockets live in `$XDG_RUNTIME_DIR/infra-cm/` (or `~/.ssh/infra-cm/` when `XDG_RUNTIME_DIR` is unset);\
Ssh removes them when the master exits. Nothing in a service `deploy.py` has to change.

Trade-off: the master stays alive for 60s after the last command, so that authenticated\
session is reused without re-auth until it expires. To change or disable persistence,\
edit `CONTROL_PERSIST` in `lib/remote.py` (`"no"` disables it). To force fresh connections:

```bash
rm -rf "${XDG_RUNTIME_DIR:-$HOME/.ssh}/infra-cm"
```

## CLI

### Single-instance (synapse, opencloud, element, element-call, mirotalk, news_bot, backup)

```bash
cd synapse/
python deploy.py render
python deploy.py diff
python deploy.py deploy
python deploy.py deploy --no-restart
python deploy.py --pull
python deploy.py --reload
```

### Multi-instance (traefik, metrics, wireguard, sing-box, system, firewall, i2p)

```bash
cd firewall/
python deploy.py list
python deploy.py render instance1
python deploy.py diff instance1
python deploy.py deploy instance1
python deploy.py deploy instance1 instance2   # multiple instances
python deploy.py diff --all
python deploy.py deploy --all
python deploy.py deploy --all --no-restart
python deploy.py --pull --all
python deploy.py --reload --all
```

`diff` walks every requested instance: reachable hosts print their file status, unreachable ones print `<instance> unreachable: <ssh error>`,\
and the run ends with a non-zero exit code plus a summary of which instances failed. `deploy` still stops at the first failure.

### sing-box client/router configs

`sing-box/generate.py` generates client and router configs locally and optionally uploads them to a config store for remote distribution via URL.\
Gcore FastEdge Edge Storage is the default backend while Cloudflare Workers KV is the second one.\
Subcommands:

```bash
cd sing-box/

# Locally
python generate.py generate                        # all clients + routers
python generate.py generate --target clients       # only clients
python generate.py generate --target router        # only routers
python generate.py generate --user alice bob       # only specific users

# Upload with Gcore by default
python generate.py generate --upload
python generate.py generate --upload --backend cloudflare
python generate.py generate --upload --user alice   # upload only alice

python generate.py gen-token                        # generate 1 token
python generate.py gen-token -n 5                   # generate 5 tokens
python generate.py gen-token --user bob alice       # tokens formatted for secrets.yaml

python generate.py kv-list
python generate.py kv-list --prefix phone           # filter by prefix
python generate.py kv-revoke phone-m                # delete phone-m configs from KV
python generate.py kv-purge                         # delete everything from KV
```

When uploading with `--user`, the generated `urls.json` is merged with\
existing data instead of overwriting — so single-user uploads don't erase other users' URLs.

Add new user:

1. `python generate.py gen-token --user new-phone`
2. `sops secrets/secrets.enc.yaml` — add user block with token
3. `python generate.py generate --upload`
4. Send URL from `output/urls.md`

### Router configs

`router/generate.py` generates OpenWrt configs (nftables, network, wireless, firewall, dhcp, system, init scripts) and uploads them to\
the selected backend — Gcore Edge Storage or Cloudflare KV via `--backend cloudflare`.\
Both `update.sh` and the sing-box init script use that backend's URL, so the backend must match the one used for `sing-box/generate.py --target router`.

```bash
cd router/

python generate.py list
python generate.py render router-1
python generate.py generate router-1           # generate to output/
python generate.py generate --upload router-1
python generate.py generate --upload --backend cloudflare router-1
python generate.py generate --upload --all
```

On the router:

```bash
sh /root/update.sh                             # pull configs from the backend
reboot
```

`update.sh` is generated locally, not uploaded. After changing the backend, copy `router/.output/<router>/update.sh` to the router once, then run it;\
it pulls the rest of the configs, including the sing-box init script, from the selected backend.

### Certificates

Wildcard certificate is managed centrally by `certs/deploy.py`:

1. Obtains `*.example.com` from Google Trust Services or Let's Encrypt via Cloudflare DNS challenge using [lego](https://github.com/go-acme/lego)
2. Uses a local DoH proxy ([dnsproxy](https://github.com/AdguardTeam/dnsproxy)) to bypass DNS caching during propagation checks — Cloudflare by default, Gcore Public DNS or a custom resolver can be selected, or the proxy can be disabled
3. Stores certificate locally in `.certstore/` for prod and in `.certstore/lego-test/` for staging
4. Distributes cert and key to `/opt/podman/tls/` on target servers via rsync
5. Triggers Traefik config reload via `touch` on dynamic config

```bash
cd certs/
python deploy.py status                # certificate expiry
python deploy.py status --test         # test certificate expiry
python deploy.py issue                 # obtain/renew from Google
python deploy.py issue --force         # regardless of expiry
python deploy.py issue --ca letsencrypt                  # Let's Encrypt
python deploy.py issue --ca letsencrypt --test           # Let's Encrypt staging
python deploy.py issue --ca google --test                # Google staging
python deploy.py issue --ca https://acme.example/directory  # custom ACME URL
python deploy.py issue --resolver gcore                  # Gcore DoH
python deploy.py issue --resolver https://dns.google/dns-query  # custom DoH
python deploy.py issue --resolver 1.1.1.1:53             # plain resolver
python deploy.py issue --no-doh                          # system resolver
python deploy.py diff                  # compare local cert and key with targets
python deploy.py diff server1          # specific server
python deploy.py distribute            # to all target servers
python deploy.py distribute server1    # specific server
python deploy.py renew                 # issue if <30 days + distribute
```

`--ca` and `--resolver`/`--no-doh` also work with `renew`.\
`--test` works with `issue` and `status` only: it uses the CA's staging endpoint, stores the certificate separately and don't distribute it.\
Google staging requires its own `acme_eab_kid_test` / `acme_eab_hmac_test` credentials while Let's Encrypt does not use EAB.\
A custom ACME URL is used as-is and is issued without EAB.

Traefik reads certificates from `/etc/ssl/tls/` via file provider with `watch: true`; the host directory
`/opt/podman/tls/` is mounted read-only there. Updating the cert files and touching the dynamic config
is enough, no container restart required.

The same wildcard certificate is used by other native services — they read directly from `/opt/podman/tls/` on the host.

## License

Fork-Parity-1.0.1
