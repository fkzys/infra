# infra

[![CI](https://github.com/fkzys/infra/actions/workflows/ci.yml/badge.svg)](https://github.com/fkzys/infra/actions/workflows/ci.yml)
![License](https://img.shields.io/badge/license-Fork_Parity_1.0.1-orange)
[![Spec](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/fkzys/specs/refs/heads/main/version.json&maxAge=300)](https://github.com/fkzys/specs)

Infrastructure-as-code for a personal server stack and home network.\
Podman Quadlet configs, OpenWrt router configs, service configs and secrets;\
All templated, versioned and deployed over SSH or distributed via Gcore Edge Storage or Cloudflare Workers KV.

## Docs

- **[usage](docs/usage.md)**
    - [Adding a new service](docs/usage.md#adding-a-new-service)
    - [File and directory permissions](docs/usage.md#file-and-directory-permissions)
    - [Restart command](docs/usage.md#restart-command)
    - [Dynamic file paths](docs/usage.md#dynamic-file-paths)
    - [Symlinks](docs/usage.md#symlinks)
    - [Multi-instance services with `instances_key`](docs/usage.md#multi-instance-services-with-instances_key)
    - [SSH multiplexing](docs/usage.md#ssh-multiplexing)
    - [CLI](docs/usage.md#cli)

- **[structure](docs/structure.md)**
    - [Secrets structure](docs/structure.md#secrets-structure)
    - [What gets deployed where](docs/structure.md#what-gets-deployed-where)
    - [Remote server layout](docs/structure.md#remote-server-layout)
    - [Rootless home layout](docs/structure.md#rootless-home-layout)
    - [Router layout](docs/structure.md#router-layout)

- **[notes](docs/notes.md)**
    - [Single-instance vs multi-instance](docs/notes.md#single-instance-vs-multi-instance)
    - [Containerized vs native](docs/notes.md#containerized-vs-native)
    - [Rootless host users](docs/notes.md#rootless-host-users)
    - [Traefik middleware notes](docs/notes.md#traefik-middleware-notes)
    - [Pod vs shared network](docs/notes.md#pod-vs-shared-network)
    - [OpenCloud](docs/notes.md#opencloud)
    - [Sing-box](docs/notes.md#sing-box)
    - [MatrixRTC / LiveKit AS](docs/notes.md#matrixrtc--livekit-as)
    - [news_bot](docs/notes.md#news_bot)

## Stack

| Service | What |
|---|---|
| `system` | Base OS hardening: sshd, sysctl, systemd-networkd, maintenance timers (btrfs scrub, paccache, sysctl reapply) |
| `firewall` | Firewalld zones: public, wireguard, filter-closed, trusted — ports opened per-instance from secrets |
| `backup` | Restic backups to S3: btrfs snapshots of opencloud, radicale and synapse, backup + prune timers |
| `certs` | Centralized wildcard TLS certificates (Google Trust Services / Let's Encrypt ACME + Cloudflare DNS challenge via lego) |
| `traefik` | Reverse proxy, TLS termination |
| `synapse` | Matrix homeserver + PostgreSQL |
| `element` | Element Web + Synapse Admin |
| `element-call` | Element Call via LiveKit SFU + lk-jwt-service |
| `opencloud` | OpenCloud (file sync/share) + Radicale (CalDAV/CardDAV) in one pod |
| `metrics` | Prometheus + Node Exporter + Grafana |
| `i2p` | I2P anonymous overlay network (i2pd daemon, native, no container) |
| `mirotalk` | MiroTalk SFU — WebRTC video conferencing (Podman container) |
| `news_bot` | Telegram broadcast bot + channel summarizer (rootless Podman pod) |
| `wireguard` | WireGuard mesh + client tunnels (native, no container) |
| `sing-box` | Proxy server + client/router config generator with Gcore Edge Storage distribution |
| `router` | OpenWrt router configs: nftables tproxy, network, wireless, firewall, dhcp — distributed via Gcore Edge Storage |

## Structure

```text
infra/
...
├── certs/
│   ├── deploy.py
│   ├── secrets/
│   └── .certstore/            <- gitignored, lego state + certs
...
├── sing-box/
│   ├── deploy.py              <- server deploy (render/diff/deploy)
│   ├── generate.py            <- client/router config generator + KV
│   ├── templates/
│   ├── secrets/
│   └── .output/               <- gitignored
...
└── router/
    ├── generate.py            <- OpenWrt config generator + KV
    ├── templates/
    ├── secrets/
    └── .output/               <- gitignored
```

## How it works

Each service has:

- `templates/` — Jinja2 templates for Quadlet units, configs or scripts
- `secrets/` — SOPS-encrypted YAML with passwords, domains, keys
- `deploy.py` — thin config that plugs into `lib/deploy.py`

### Server deploy flow

1. Decrypts secrets with SOPS
2. Resolves SSH target from `secrets/hosts.enc.yaml`
3. Renders Jinja2 templates
4. Syncs files to remote via rsync (checksum-based, idempotent)
5. Applies file ownership/permissions if specified (`owner`, `mode` in file config)
6. Restarts systemd units only if something changed (restart command can be a static string or a callable for dynamic commands)

### Router/client config flow

`sing-box/generate.py` and `router/generate.py` use a different delivery model: configs are rendered locally, uploaded to Gcore and pulled by devices over HTTPS:

```
sops decrypt -> jinja render -> KV upload -> device wget/curl
```

This avoids SSH to constrained devices (OpenWrt routers, phones) while keeping configs versioned and secrets encrypted at rest.

## Secrets

All secrets are SOPS-encrypted.

SSH connection info (shared by all services) is stored at:
```bash
sops secrets/hosts.enc.yaml
```

And service secrets are stored at:
```bash
.../secrets/secrets.enc.yaml
```

## Prerequisites

- Python 3.10+
- `pip install jinja2 pyyaml requests`
- [SOPS](https://github.com/getsops/sops) configured with your age key
- SSH access to target hosts
- rsync
- [lego](https://github.com/go-acme/lego) (for `certs/`)
- [dnsproxy](https://github.com/AdguardTeam/dnsproxy) (for `certs/`)
- [restic](https://restic.net/) (on hosts running `backup/`)

## License

Fork-Parity-1.0.1
