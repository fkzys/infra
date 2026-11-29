# infra

## Secrets structure

### hosts.enc.yaml

Central SSH config referenced by all services:

```yaml
server1:
  address: server1.example.com
  ssh_port: 2222
  ssh_user: user_A
server2:
  address: server2.example.com
  ssh_port: 2222
  ssh_user: user_A
```

### certs secrets

```yaml
domain: example.com
acme_email: you@example.com
acme_eab_kid: "..."
acme_eab_hmac: "..."
cf_api_token: "..."

targets:
  - host: server1
    post_deploy: "touch /opt/podman/traefik/settings/dynamic/dynamic_tls.yml"
  - host: server2
    post_deploy: "touch /opt/podman/traefik/settings/dynamic/dynamic_tls.yml"
```

### Single-instance secrets

```yaml
host: server1

synapse:
  server_name: matrix.example.com
  matrix_rtc_domain: rtc.example.com
  postgres_password: "..."
```

### news_bot secrets

`news_bot` keeps its own secrets file with `bot` and `tg_get` blocks; the exact keys are
defined by `news_bot/deploy.py`. The optional `image` key overrides the image pinned in
the container templates. `bot.language` selects the bot's own message language (`en` or
`ru`, default `en`). `user` and `home` are ignored because the host user is derived
from the service directory name.

### synapse lk-jwt AS secrets

`synapse/secrets/secrets.enc.yaml` additionally contains only the AS token pair:

```yaml
livekit:
  as_token: "..."
  hs_token: "..."
```

The values must match `element-call/secrets/secrets.enc.yaml`.\
Synapse does not need `livekit.rtc_domain`, `livekit.key` or `livekit.secret`.

### Multi-instance secrets

```yaml
common:
  cert_domain: example.com
  cloudflare_ips:
    - ...

instances:
  server1:
    host: server1
    domain: metrics1.example.com
  server2:
    host: server2
    domain: metrics2.example.com
```

### system secrets

```yaml
common:
  ssh_port: 2222
  ssh_allowed_users:
    - user_A
    - user_B
  ssh_otp_users:
    - user_A
  journal_max_use: 200M
  network_stack: dual

instances:
  instance1:
    host: server1
    network_stack: dual
  instance2:
    host: server2
    network_stack: dual
```

### firewall secrets

```yaml
common:
  ssh_port: 2222
  wg_port: 51453
  i2pd_port: 12345
  trusted_ips:
    - 10.0.0.0/8
    - ...

instances:
  instance1:
    host: server1
    filter_zone: true
    ssh_on_public: true
    wireguard: true
    wg_endpoint: true
    web: true
    turn: true
    livekit: true
    i2pd: true
  instance2:
    host: server2
    filter_zone: true
    ssh_on_public: true
    wireguard: true
    wg_endpoint: true
    web: true
    turn: true
    livekit: true
    i2pd: true
```

### opencloud secrets

```yaml
host: server1

opencloud:
  domain: cloud.example.com
  initial_admin_password: "..."
  image: "..."                 # optional
  radicale_image: "..."        # optional
  trusted_proxies: "..."       # optional
  collabora_domain: "..."      # optional
```

### backup secrets

```yaml
host: server1

backup:
  hostname: vps1
  repo_password: "..."
  schedule: "*-*-* 04:00:00"
  prune_schedule: "*-*-* 05:00:00"
  repositories:
    - name: s3-backup
      bucket: my-bucket
      prefix: vps1
      endpoint: s3.example.com
      region: us-east-1
      access_key: "..."
      secret_key: "..."
```

OpenCloud and Radicale share one snapshot, tagged `opencloud` and `radicale`;\
Synapse has its own snapshot, tagged `synapse`.\
`prune.sh` keeps 7 daily, 4 weekly and 6 monthly snapshots per repository.

### mirotalk secrets

```yaml
host: server1

mirotalk:
  domain: meet.example.com
  announced_ip: "203.0.113.20"
  host_users: "..."
  api_key_secret: "..."
  jwt_secret: "..."
```

### element-call secrets

```yaml
host: server1

synapse:
  server_name: matrix.example.com

livekit:
  rtc_domain: rtc.example.com
  key: "..."
  secret: "..."
  as_token: "..."   # Application Service token, paired with hs_token
  hs_token: "..."
```

The same `livekit.as_token` / `livekit.hs_token` pair must also exist in `synapse/secrets/secrets.enc.yaml`.\
Synapse renders it into its AS registration file; element-call renders it into the lk-jwt registration file.\
Rotate both copies together.

### wireguard secrets

```yaml
common:
  listen_port: 51453

instances:
  server1:
    host: server1
    address: "...::1/128"
    private_key: "..."
    peers:
      - name: Vps2
        public_key: "..."
        allowed_ips: ["...::2/128", "...::5/128", "...::6/128"]
        endpoint: "1.2.3.4:51453"
        keepalive: 20
      - name: Phone
        public_key: "..."
        allowed_ips: ["...::3/128"]
      - name: Pc
        public_key: "..."
        allowed_ips: ["...::4/128"]
  server2:
    host: server2
    address: "...::2/128"
    private_key: "..."
    peers:
      - name: Vps1
        public_key: "..."
        allowed_ips: ["...::1/128", "...::3/128", "...::4/128"]
        endpoint: "4.5.6.7:51453"
        keepalive: 20
      - name: Phone
        public_key: "..."
        allowed_ips: ["...::6/128"]
      - name: Pc
        public_key: "..."
        allowed_ips: ["...::5/128"]
```

### router secrets

```yaml
gcore:
  api_token: "..."
  store_id: 130
  app_url: "https://singbox-configs-xxxx.fastedge.app"

cloudflare:
  account_id: "..."
  api_token: "..."
  kv_namespace_id: "..."
  worker_domain: "..."

shared:
  timezone: "UTC-2"
  zonename: "Afrika/Juba"
  wifi:
    country: "PA"
    main:
      ssid: "main"
      key: "..."
      mobility_domain: "4f11"
    guest:
      ssid: "guest"
      key: "..."
  sing_box:
    binary: "/root/sing-box"
    config_dir: "/etc/sing-box"
    files:
      - main.json
      - sing-box_prx.json

routers:
  router-1:
    hostname: "OpenWrt"
    token: "..."
    sing_box_token: "..."
    network:
      wan_mac: "..."
      lan_ipaddr: "192.168.x.1"
      ...
    nftables:
      local_v6: [...]
    dhcp:
      router_ipv4: "..."
      router_ula: "..."
      static_hosts: [...]
    radios: [...]
    leds: [...]
```

### sing-box secrets

sing-box uses two instance groups in one secrets file,  proxy nodes and relay nodes:

```yaml
common:
  basename: my-container          # container/pod name, systemd unit name
  volume_path: /opt/podman/my-container
  image: ghcr.io/sagernet/sing-box:latest

instances:                        # deployed via deploy.py
  instance1:
    host: server1
    reality:
      server_name: "proxy-sni.com"
    wlb: true                     # whitelist-bypass bot on this proxy (optional, see below)
  instance2:
    host: server2
    reality:
      server_name: "proxy-sni.com"
    image: ghcr.io/sagernet/sing-box:latest-beta    # per-instance override

relay_instances:                  # deployed via deploy-relay.py
  relay-eu:
    host: server3
    address: "..."
    reality:
      server_name: "relay-sni.com"
    image: ghcr.io/sagernet/sing-box:latest-testing    # per-instance override
    password: "..."               # relay→proxy authentication
    short_id: "..."
    wlb: true                     # whitelist-bypass bot on this relay (optional, see below)

wlb:                              # shared whitelist-bypass config (top level)
  image: ghcr.io/kulikov0/whitelist-bypass-bot:latest
  vk_token: "..."
  vk_group_id: "..."
  vk_user_ids: "12345,67890"      # optional — comma-separated VK IDs allowed to use the bot
  resources: default              # optional, defaults to "default"
  cookies_yandex: |
    [
      {"name": "Session_id", "value": "..."},
      {"name": "ys", "value": "..."}
    ]
  cookies_vk: |
    [
      {"name": "...", "value": "..."}
    ]

users:                            # same credentials for both relay and proxy inbounds
  - name: alice
    uuid: "..."
    password: "..."
    short_id: "..."
    token: "..."
```

Config distribution backends:

```yaml
gcore:                            # default backend for sing-box
  api_token: "..."
  store_id: 130
  app_url: "https://singbox-configs-xxxx.fastedge.app"

cloudflare:                       # optional backend, kept for rollback
  account_id: "..."
  api_token: "..."
  kv_namespace_id: "..."
  worker_domain: "..."
```

## What gets deployed where

Rootless services get Quadlet units in `/home/<user>/.config/containers/systemd/`; units that are still rootful/native stay in `/etc/containers/systemd/`. The host user is the service directory name as-is (e.g. `news_bot` runs as `news_bot`).

Read-only service configs go to `/opt/podman/<service>/` and are mounted into containers via Quadlet `Volume=`.\
Writable service data goes to `/home/<user>/podman/` next to the user's Quadlet units.

Secrets (signing keys, API tokens) are written via SSH with `chmod 600`.

Certificates live in `/opt/podman/tls/` on the host. Traefik mounts that directory read-only at `/etc/ssl/tls/`; native services read the host path directly.

Native service configs:
- system -> `/etc/ssh/sshd_config`, `/etc/sysctl.d/`, `/etc/systemd/network/`, `/etc/systemd/journald.conf`, systemd timers
- firewall -> `/etc/firewalld/zones/`
- backup -> `/root/scripts/backup.sh`, `/root/scripts/prune.sh`, backup + prune systemd service/timer
- wireguard -> `/etc/wireguard/wg0.conf`
- i2p -> `/etc/i2pd/i2pd.conf`

Router configs (via KV):
- nftables -> `/etc/nftables/nft-ipv6`
- network, wireless, firewall, dhcp, system -> `/etc/config/`
- sing-box init -> `/etc/init.d/sing-box_my`
- ip rules -> `/etc/rc.local`

## Remote server layout

```text
/etc/ssh/
└── sshd_config

/etc/sysctl.d/
├── 10-default.conf
└── 11-overcommit_memory.conf

/etc/systemd/
├── network/10-default.network
├── journald.conf
└── system/
    ├── 10-paccache_user.timer
    ├── 10-paccache_user.service
    ├── 10-btrfs_scrub.timer
    ├── 10-btrfs_scrub.service
    ├── 10-sysctl_user.timer
    ├── 10-sysctl_user.service
    ├── backup.service
    ├── backup.timer
    ├── prune.service
    └── prune.timer

/etc/firewalld/zones/
├── public.xml
├── filter-closed.xml
├── wireguard.xml
└── trusted.xml

/opt/podman/tls/
├── example.com.crt
└── example.com.key

/etc/wireguard/
└── wg0.conf

/etc/i2pd/
└── i2pd.conf

/root/scripts/
└── backup.sh

/opt/podman/
├── traefik/
│   ├── settings/traefik.yml
│   ├── settings/dynamic/dynamic1.yml
│   ├── settings/dynamic/dynamic_tls.yml
│   └── logs/
├── element_synapse_admin/
│   ├── element_config.json
│   └── synapse_config.json
├── element-call/
│   └── config/
│       ├── livekit.yaml
│       └── lk-jwt-registration.yaml
├── metrics/
│   └── prometheus/prometheus.yml
└── sing-box/
    └── sing-box_settings/
        ├── main.json
        ├── inbounds.json
        ├── ruleset.json
        └── warp.json
```

## Rootless home layout

```text
/home/synapse/
├── .config/containers/systemd/     # synapse.pod, 1-postgresql.container, 2-synapse.container
└── podman/
    ├── data/homeserver.yaml
    ├── data/lk-jwt-registration.yaml
    ├── data/*.signing.key
    ├── data/*.log.config
    ├── data/media_store/
    └── db/

/home/element/
└── .config/containers/systemd/     # element-web.container, synapse-admin.container

/home/element-call/
└── .config/containers/systemd/     # element-call.pod, livekit, lk-jwt, matrix-hairpin-proxy

/home/opencloud/
├── .config/containers/systemd/     # opencloud.pod, opencloud, radicale, opencloud-hairpin-proxy
└── podman/
    ├── opencloud/{config,data}/
    └── radicale/{config,data}/

/home/mirotalk/
├── .config/containers/systemd/     # mirotalk.container
└── podman/config/mirotalk.env

/home/news_bot/
├── .config/containers/systemd/     # news_bot.pod, 1-news_bot.container, 2-telegram_get@.container
├── .config/systemd/user/           # telegram_get-morning.timer, telegram_get-evening.timer
└── podman/
    ├── config/                     # news_bot.conf, telegram_get.conf, telegram_get.prompt
    └── state/tokens.txt
```

Element/Element Call configs stay read-only under `/opt/podman/element_synapse_admin/` and `/opt/podman/element-call/config/`.

## Router layout

```text
/etc/config/
├── network
├── wireless
├── firewall
├── dhcp
└── system

/etc/nftables/
└── nft-ipv6

/etc/init.d/
└── sing-box_my

/etc/rc.local

/etc/sing-box/
├── main.json
└── sing-box_prx.json

/root/
├── sing-box
└── update.sh
```

## License

Fork-Parity-1.0.1
