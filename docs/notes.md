# infra

## Single-instance vs multi-instance

Services deployed to one server (synapse, opencloud, element, element-call, mirotalk, news_bot, backup) have `host: server1` in their secrets.\
Services deployed to multiple servers (traefik, metrics, wireguard, sing-box, system, firewall, i2p) have `instances:` with a `host:` reference per instance and support `--all`.\
Router uses a different model: multiple routers defined under `routers:` in secrets with configs delivered via KV instead of SSH.

## Containerized vs native

Most services run as Podman containers managed via Quadlet units.\
**i2p**, **wireguard**, **system**, and **firewall** run as native systemd services.\
**Router** configs are native OpenWrt UCI/nftables files.

## Rootless host users

Rootless services run under a host user named after the service directory, as-is (e.g. `news_bot` -> `news_bot`). The `RootlessLayout` helper in `lib/rootless.py` owns the home, Quadlet and config paths, so a deploy never needs a hardcoded username.

## Traefik middleware notes

Two IP allowlist middlewares in `dynamic1.yml`:

**`blacklist`**: for services behind Cloudflare. Uses `ipStrategy.excludedIPs` to strip CF proxy IPs and check real client IP.

**`blacklist-direct`**: for services accessed directly (no CF). Same allowlist, no `ipStrategy`.

Controlled by `behind_cf` flag in service secrets.

## Pod vs shared network

Some services use a Quadlet Pod: synapse + postgresql, opencloud + radicale, element-call (livekit + lk-jwt).

## OpenCloud

`opencloud` runs OpenCloud and Radicale in one rootless pod. Only OpenCloud is\
published through Traefik (container port 9200, host loopback 18020); its proxy\
config (`/home/opencloud/podman/opencloud/config/proxy.yaml`) forwards\
`/caldav/`, `/carddav/`, `/.well-known/caldav` and `/.well-known/carddav` to\
Radicale.\
OpenCloud authenticates the request and passes the user in `X-Remote-User`;\
Radicale uses `http_x_remote_user` auth and must not be exposed directly.

## Sing-box

**Architecture:** Users connect to relay instances, relay proxies traffic to proxy nodes, proxy nodes route through WARP.

**whitelist-bypass bot:** `wlb` is an option for ANY instance: proxy nodes (`instances`, deploy.py) and relay nodes (`relay_instances`, deploy-relay.py) alike.\
Adding `wlb: true` deploys the bot container in that instance's pod.\
It polls VK for allowed-user requests and creates Yandex Telemost conferences via an HTTP API.
The bot's own HTTP calls to VK API/Telemost go out directly from its own IP; with upstream SOCKS enabled the\
joiner's tunneled traffic is routed through the instance's sing-box SOCKS (`127.0.0.1:1080` in the pod), where the\
instance's route rules/filters apply.
It needs fresh Yandex and VK cookies: paste each JSON array into `wlb.cookies_yandex` and `wlb.cookies_vk` verbatim;\
Do not re-format them with shell tools like `xargs`. Both cookie files are written `999:999, 600` and mounted RO (`TM_COOKIES` / `VK_COOKIES`); the bot session volume is mounted with `:U`.

`wlb` per instance can also be a dict — a merge on top of the shared `wlb:` block (instance keys win), e.g. to give one instance its own cookies or bot image:

```yaml
instances:
  instance1:
    wlb:
      cookies_yandex: '[...]'    # own Yandex session; everything else is shared
      cookies_vk: '[...]'        # own VK session
```

`wlb.direct: true` (optional) disables `UPSTREAM_SOCKS` on the bot — the creator then opens the joiner's\
connections straight from its own IP, without going through the local sing-box tunnel.\
Default (`false`/absent) keeps `UPSTREAM_SOCKS=127.0.0.1:1080`.

`wlb: true` without a top-level `wlb:` block is an error; a dict form works standalone.\
`wlb: false` (or absent) leaves the instance untouched.

The resolved wlb config must contain `vk_token`, `vk_group_id`, and non-empty `cookies_yandex` and `cookies_vk` JSON arrays of `{"name", "value"}` objects. `direct`, when present, must be a boolean.\
Removing relay: If `relay_instances` is removed from secrets, clients connect directly to proxy nodes and proxy inbounds accept `users` credentials.

## MatrixRTC / LiveKit AS

Synapse and lk-jwt run as two sides of one Matrix Application Service.\
Each service renders its own registration file from its own secrets:

- `synapse` -> `/home/synapse/podman/data/lk-jwt-registration.yaml`, loaded via
  `app_service_config_files`.
- `element-call` -> `/opt/podman/element-call/config/lk-jwt-registration.yaml`,
  read by lk-jwt via `LIVEKIT_AS_REGISTRATION_FILE`.

The `livekit.as_token` / `livekit.hs_token` values must be identical in
`synapse/secrets/secrets.enc.yaml` and `element-call/secrets/secrets.enc.yaml`.\
They are deliberately duplicated so neither deploy has to decrypt the other service's secrets.\
Rotate both copies and redeploy both services together.

`livekit.key` / `livekit.secret` stay only in element-call; Synapse never needs\
the LiveKit API credentials.
`synapse.matrix_rtc_domain` and `livekit.rtc_domain` must point at the same public host.

The two registration files are local to their service, so deploy order does not matter.\
Each deploy writes its registration file before restarting its pod.

The whole Matrix stack is rootless. Each service runs under its own host user (`synapse`, `element`, `element-call`) with Quadlet units in `~/.config/containers/systemd` and Traefik routes in `/etc/traefik/dynamic/`.\
The Synapse pod uses `UserNS=keep-id:uid=991,gid=991` so the image's `991:991` maps onto the host `synapse` user; Synapse data and the PostgreSQL cluster live in `/home/synapse/podman/{data,db}` and are writable by the containers.\
Element/Element Call configs stay read-only under `/opt/podman/`.

OpenCloud and Radicale run as host user `opencloud`; both containers use\
`UserNS=keep-id:uid=1000,gid=1000`, and config/data live under\
`/home/opencloud/podman/{opencloud,radicale}`. MiroTalk runs as host user\
`mirotalk`, with its env at `/home/mirotalk/podman/config/mirotalk.env` and\
media ports published directly.

OpenCloud verifies its own OIDC discovery through `https://<domain>`. The pod\
maps `opencloud.domain` to pod loopback, and `opencloud-hairpin-proxy` forwards\
pod `:443` to rootless Traefik on host loopback `:8443`. This is required for\
the same reason as the Matrix lk-jwt proxy: host `:443` is only an external\
firewalld forward and is not reached reliably from a pasta namespace.

lk-jwt uses `https://<server_name>/.well-known/matrix/server` only to discover
the homeserver base URL for its OpenID token check. Synapse serves that document
via `serve_server_wellknown` on the client listener. The actual check is OpenID
userinfo at `https://<server_name>/_matrix/federation/v1/openid/userinfo`,
served by the `openid` resource. Federation is not enabled: the listener has
only `[client, openid]`, no `federation` resource.

Rootful Traefik published host `:443` directly, so lk-jwt's discovery request
reached it. Rootless Traefik publishes `:8443`; host `:443` is only a firewalld
forward for external ingress, and a connection originating from the rootless
pasta pod does not reliably traverse that forward. The pod maps both the
homeserver name and `livekit.rtc_domain` to pod loopback, and
`matrix-hairpin-proxy` forwards pod `:443` to rootless Traefik on host loopback
`:8443`. No `8448` listener is published.

## news_bot

`news_bot` runs rootless as `news_bot` in a Quadlet pod. The bot listens on loopback `:8787`; the `telegram_get@` units are started by two user timers (08:00 and 18:00) and publish to that port. The LLM prompt is optional; when present it is written `0644` and mounted read-only. Config lives under `/home/news_bot/podman/config` and state under `/home/news_bot/podman/state`. Deploys do not pull images; Podman pulls the configured image when the unit starts.

## License

Fork-Parity-1.0.1
