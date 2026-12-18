#!/usr/bin/env python3
"""
Centralized wildcard certificate management.

Obtains a wildcard cert from Google Trust Services or Let's Encrypt via
Cloudflare DNS challenge using lego, stores locally, distributes to
/opt/podman/tls/ on remote servers.

A test (staging) certificate can be obtained with --test. It is stored
separately and is never distributed.

DNS propagation checks go through a local DoH proxy by default. The upstream
can be Cloudflare, Gcore Public DNS, a custom URL, or a plain resolver; the
proxy can also be disabled to use the system resolver.

Usage:
    python deploy.py status [--test]
    python deploy.py issue [--force] [--ca NAME|URL] [--test]
                           [--resolver NAME|URL|ADDR | --no-doh]
    python deploy.py diff [HOST]
    python deploy.py distribute [HOST]
    python deploy.py renew [--ca NAME|URL] [--resolver NAME|URL|ADDR | --no-doh]
"""

import os
import sys
import subprocess
import time
import signal
import shutil
import tempfile
import argparse
from pathlib import Path
from datetime import datetime, timezone

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.sops import decrypt_sops
from lib.deploy import load_hosts, resolve_target
from lib.remote import RemoteError, ssh_read_file, ssh_run, rsync_file
from lib.rootless import TLS_DIR

BASE = Path(__file__).parent
CERT_STORE = BASE / ".certstore"
SECRETS_FILE = BASE / "secrets" / "secrets.enc.yaml"

RENEW_DAYS = 30
DOH_PROXY_PORT = 5053
DOH_UPSTREAMS = {
    "cloudflare": "https://1.1.1.1/dns-query",
    "gcore": "https://gcoredns.com/dns-query",
}
DEFAULT_RESOLVER = "cloudflare"

ACME_CAS = {
    "google": {
        "prod": "https://dv.acme-v02.api.pki.goog/directory",
        "test": "https://dv.acme-v02.test-api.pki.goog/directory",
        "eab": True,
    },
    "letsencrypt": {
        "prod": "https://acme-v02.api.letsencrypt.org/directory",
        "test": "https://acme-staging-v02.api.letsencrypt.org/directory",
        "eab": False,
    },
}
DEFAULT_CA = "google"


def resolve_acme(ca: str | None, test: bool) -> tuple[str, bool]:
    """Map --ca/--test to (ACME directory URL, EAB required).

    A custom directory URL is used as-is; --test then only selects the
    separate test store and does not rewrite the URL.
    """
    ca = ca or DEFAULT_CA
    spec = ACME_CAS.get(ca)
    if spec is None:
        return ca, False
    return spec["test" if test else "prod"], spec["eab"]


def resolve_dns(resolver: str | None, no_doh: bool) -> tuple[str | None, str | None]:
    """Map a --resolver value to (dnsproxy upstream, lego resolver).

    DoH names and URLs run through the local dnsproxy; plain addresses are
    passed to lego directly. With --no-doh lego uses the system resolver.
    """
    if no_doh:
        return None, None

    resolver = resolver or DEFAULT_RESOLVER
    upstream = DOH_UPSTREAMS.get(resolver)
    if upstream is None and "://" in resolver:
        upstream = resolver
    if upstream:
        return upstream, f"127.0.0.1:{DOH_PROXY_PORT}"
    return None, resolver


def start_doh_proxy(upstream: str) -> subprocess.Popen:
    """Start a local DNS proxy with the given upstream for lego."""
    proc = subprocess.Popen(
        ["dnsproxy", "-l", "127.0.0.1", "-p", str(DOH_PROXY_PORT),
         "-u", upstream],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    time.sleep(1)
    return proc


def stop_doh_proxy(proc: subprocess.Popen):
    """Stop the local DNS proxy and wait for it to exit."""
    proc.send_signal(signal.SIGTERM)
    proc.wait(timeout=5)


def cert_store_path(test: bool = False) -> Path:
    """Return the lego store directory for production or test certificates."""
    return CERT_STORE / ("lego-test" if test else "lego")


def cert_paths(domain: str, test: bool = False) -> tuple[Path, Path]:
    """Return local lego output paths for a wildcard domain."""
    certs_dir = cert_store_path(test) / "certificates"
    return certs_dir / f"_.{domain}.crt", certs_dir / f"_.{domain}.key"


def read_expiry(cert_file: Path) -> datetime | None:
    """Read expiry date from a PEM certificate via openssl."""
    r = subprocess.run(
        ["openssl", "x509", "-enddate", "-noout", "-in", str(cert_file)],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        return None
    date_str = r.stdout.strip().split("=", 1)[1]
    return datetime.strptime(date_str, "%b %d %H:%M:%S %Y %Z").replace(
        tzinfo=timezone.utc
    )


def issue(secrets: dict, force: bool = False,
          resolver: str | None = None, no_doh: bool = False,
          ca: str | None = None, test: bool = False) -> bool:
    """Obtain or renew the wildcard certificate using lego."""
    if not shutil.which("lego"):
        print("ERROR: lego not found in PATH", file=sys.stderr)
        print("  https://github.com/go-acme/lego#installation", file=sys.stderr)
        sys.exit(1)

    directory, eab_required = resolve_acme(ca, test)
    eab_kid = eab_hmac = None
    if eab_required:
        suffix = "_test" if test else ""
        eab_kid = secrets.get(f"acme_eab_kid{suffix}")
        eab_hmac = secrets.get(f"acme_eab_hmac{suffix}")
        if not eab_kid or not eab_hmac:
            print(f"ERROR: acme_eab_kid{suffix} and acme_eab_hmac{suffix} "
                  f"are required for {ca or DEFAULT_CA} "
                  f"{'test' if test else 'production'} certificates",
                  file=sys.stderr)
            sys.exit(1)

    upstream, lego_resolver = resolve_dns(resolver, no_doh)
    if upstream and not shutil.which("dnsproxy"):
        print("ERROR: dnsproxy not found in PATH (required for DoH; "
              "use --no-doh)", file=sys.stderr)
        print("  https://github.com/AdguardTeam/dnsproxy", file=sys.stderr)
        sys.exit(1)

    domain = secrets["domain"]
    crt, _ = cert_paths(domain, test)
    exists = crt.exists()

    if exists and not force:
        expiry = read_expiry(crt)
        if expiry:
            days = (expiry - datetime.now(timezone.utc)).days
            if days > RENEW_DAYS:
                print(f"  valid for {days} days, skipping (--force to override)")
                return False

    CERT_STORE.mkdir(parents=True, exist_ok=True)

    proxy = start_doh_proxy(upstream) if upstream else None
    try:

        if exists:
            if force:
                action = ["run", "--renew-force"]
            else:
                action = ["run", "--renew-days", str(RENEW_DAYS)]
        else:
            action = ["run"]

        cmd = ["lego"] + action + [
            "--email", secrets["acme_email"],
            "--server", directory,
        ]
        if eab_kid:
            cmd.extend(["--eab", "--eab.kid", eab_kid,
                        "--eab.hmac", eab_hmac])
        cmd.extend([
            "--dns", "cloudflare",
            "--dns.propagation.disable-ans",
            "--domains", f"*.{domain}",
            "--domains", domain,
            "--path", str(cert_store_path(test)),
            "--accept-tos",
        ])
        if lego_resolver:
            cmd.extend(["--dns.resolvers", lego_resolver])

        env = {
            **os.environ,
            "CLOUDFLARE_DNS_API_TOKEN": secrets["cf_api_token"],
            "CLOUDFLARE_PROPAGATION_TIMEOUT": "15",
            "CLOUDFLARE_POLLING_INTERVAL": "5",
        }

        if test:
            print("  \033[1;33mtest certificate\033[0m")
        print(f"  requesting *.{domain} from {directory} ...")
        r = subprocess.run(cmd, env=env)
    finally:
        if proxy:
            stop_doh_proxy(proxy)

    if r.returncode != 0:
        print("ERROR: lego failed", file=sys.stderr)
        sys.exit(1)

    if not crt.exists():
        print("ERROR: certificate not found after lego run", file=sys.stderr)
        sys.exit(1)

    print(f"  \033[0;32m✓\033[0m certificate ready")
    if test:
        print(f"  test cert in {cert_store_path(test)}")
    return True


def _select_targets(secrets: dict, only_host: str | None) -> list:
    """Return configured targets, optionally filtered to one host."""
    targets = secrets["targets"]
    if only_host:
        targets = [t for t in targets if t["host"] == only_host]
        if not targets:
            avail = ", ".join(t["host"] for t in secrets["targets"])
            print(f"ERROR: '{only_host}' not in targets ({avail})", file=sys.stderr)
            sys.exit(1)
    return targets


def _print_local_diff(local_path: Path, remote_path: str,
                      local_content: str, remote_content: str):
    """Print a unified diff between a remote file and its local source."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".txt") as lf, \
         tempfile.NamedTemporaryFile(mode="w", suffix=".txt") as rf:
        lf.write(local_content)
        lf.flush()
        rf.write(remote_content)
        rf.flush()
        subprocess.run([
            "diff", "--color", "-u",
            "--label", remote_path,
            "--label", str(local_path),
            rf.name, lf.name,
        ])
    print()


def diff(secrets: dict, hosts: dict, only_host: str = None):
    """Compare local certificate and key with target servers."""
    domain = secrets["domain"]
    crt, key = cert_paths(domain)

    if not crt.exists() or not key.exists():
        print("ERROR: no certificate in store, run 'issue' first", file=sys.stderr)
        sys.exit(1)

    local_files = [
        (crt, f"{TLS_DIR}/{domain}.crt", crt.read_text()),
        (key, f"{TLS_DIR}/{domain}.key", key.read_text()),
    ]

    failed = []
    targets = _select_targets(secrets, only_host)
    for t in targets:
        host_ref = t["host"]
        target, port = resolve_target(hosts, host_ref)
        print(f"\n\033[1;36m── {host_ref} ({target}) ──\033[0m")

        changed = False
        reachable = True
        for local, remote, local_content in local_files:
            try:
                remote_content = ssh_read_file(target, remote, port)
            except RemoteError as exc:
                print(f"  \033[1;35munreachable\033[0m: {exc}", file=sys.stderr)
                failed.append(host_ref)
                reachable = False
                break
            if local_content == remote_content:
                print(f"  \033[0;32m✓\033[0m {remote} unchanged")
            else:
                changed = True
                print(f"  \033[1;33m→\033[0m {remote} differs")
                _print_local_diff(local, remote, local_content, remote_content)

        if reachable and not changed:
            print("  \033[0;32m✓\033[0m no changes")

    if failed:
        print(f"\n\033[1;33mResult:\033[0m {len(failed)} of {len(targets)} "
              f"unreachable: {', '.join(failed)}", file=sys.stderr)
        sys.exit(1)


def distribute(secrets: dict, hosts: dict, only_host: str = None):
    """Push certificate and key to target servers at /opt/podman/tls/."""
    domain = secrets["domain"]
    crt, key = cert_paths(domain)

    if not crt.exists() or not key.exists():
        print("ERROR: no certificate in store, run 'issue' first", file=sys.stderr)
        sys.exit(1)

    remote_crt = f"{TLS_DIR}/{domain}.crt"
    remote_key = f"{TLS_DIR}/{domain}.key"
    targets = _select_targets(secrets, only_host)

    for t in targets:
        host_ref = t["host"]
        target, port = resolve_target(hosts, host_ref)
        print(f"\n\033[1;36m── {host_ref} ({target}) ──\033[0m")

        ssh_run(target, f"mkdir -p {TLS_DIR}", port)

        changed = False

        if rsync_file(crt, target, remote_crt, port):
            print(f"  \033[1;33m→\033[0m {remote_crt} updated")
            changed = True
        else:
            print(f"  \033[0;32m✓\033[0m {remote_crt} unchanged")

        if rsync_file(key, target, remote_key, port):
            print(f"  \033[1;33m→\033[0m {remote_key} updated")
            changed = True
        else:
            print(f"  \033[0;32m✓\033[0m {remote_key} unchanged")

        ssh_run(
            target,
            "if id -u sing-box >/dev/null 2>&1; then owner=sing-box; else owner=root; fi; "
            "if getent group traefik >/dev/null 2>&1; then group=traefik; else group=root; fi; "
            f"chown \"$owner:$group\" {TLS_DIR} {remote_crt} {remote_key}; "
            f"chmod 750 {TLS_DIR}; chmod 640 {remote_crt} {remote_key}",
            port,
        )

        if changed and "post_deploy" in t:
            ssh_run(target, t["post_deploy"], port)
            print(f"  \033[0;32m✓\033[0m post-deploy done")
        elif not changed:
            print(f"  \033[0;32m✓\033[0m no changes")


def status(secrets: dict, test: bool = False):
    """Print certificate status."""
    domain = secrets["domain"]
    crt, _ = cert_paths(domain, test)

    print(f"\n  domains:  *.{domain}, {domain}")
    if test:
        print("  type:     test certificate (not trusted)")

    if crt.exists():
        expiry = read_expiry(crt)
        if expiry:
            days = (expiry - datetime.now(timezone.utc)).days
            icon = "⚠️ " if days < RENEW_DAYS else "✅"
            print(f"  status:   {icon} {days} days left ({expiry:%Y-%m-%d %H:%M} UTC)")
        else:
            print("  status:   ❌ unreadable")
    else:
        print("  status:   ❌ not issued")

    print(f"  targets:  {', '.join(t['host'] for t in secrets['targets'])}")
    print()


def main():
    """Parse arguments and run the requested certificate command."""
    parser = argparse.ArgumentParser(
        description="Wildcard certificate management",
        formatter_class=argparse.RawTextHelpFormatter,
        epilog="""resolver examples:
  python deploy.py issue                                         Cloudflare
  python deploy.py issue --resolver gcore                        Gcore
  python deploy.py issue --resolver https://dns.google/dns-query custom
  python deploy.py issue --resolver 1.1.1.1:53                   plain
  python deploy.py issue --no-doh                                system resolver

CA examples:
  python deploy.py issue --ca google                             Google Trust Services
  python deploy.py issue --ca letsencrypt                        Let's Encrypt
  python deploy.py issue --ca letsencrypt --test                 Let's Encrypt staging
  python deploy.py issue --ca google --test                      Google staging
  python deploy.py issue --ca https://acme.example/directory     custom ACME URL

--resolver/--no-doh work with issue and renew; --ca also works with renew;
--test works with issue and status only.""",
    )
    parser.add_argument("command", choices=["status", "issue", "diff", "distribute", "renew"])
    parser.add_argument("host", nargs="?", help="target host for diff and distribute")
    parser.add_argument("--force", action="store_true")
    parser.add_argument(
        "--ca", metavar="NAME|URL",
        help="ACME certificate authority:\n"
             "  google        Google Trust Services (default, EAB required)\n"
             "  letsencrypt   Let's Encrypt\n"
             "  https://...   custom ACME directory URL",
    )
    parser.add_argument(
        "--test", action="store_true",
        help="obtain a test certificate via the CA's staging endpoint;\n"
             "it's stored in .certstore/lego-test and isn't distributed",
    )
    dns = parser.add_mutually_exclusive_group()
    dns.add_argument(
        "--resolver", metavar="VALUE",
        help="DNS resolver for propagation checks:\n"
             "  cloudflare    Cloudflare DoH via local proxy (default)\n"
             "  gcore         Gcore Public DNS DoH via local proxy\n"
             "  https://...   custom DoH upstream via local proxy\n"
             "  HOST[:PORT]   plain resolver, passed to lego directly",
    )
    dns.add_argument(
        "--no-doh", action="store_true",
        help="disable the local DoH proxy and use the system resolver",
    )
    args = parser.parse_args()

    if args.test and args.command not in ("issue", "status"):
        parser.error("--test is only supported with 'issue' and 'status'")
    if args.ca and args.ca not in ACME_CAS and "://" not in args.ca:
        parser.error("--ca must be google, letsencrypt, or a directory URL")

    secrets = decrypt_sops(SECRETS_FILE)
    hosts = load_hosts()

    if args.command == "status":
        status(secrets, test=args.test)
    elif args.command == "issue":
        issue(secrets, force=args.force, resolver=args.resolver,
              no_doh=args.no_doh, ca=args.ca, test=args.test)
    elif args.command == "diff":
        diff(secrets, hosts, only_host=args.host)
    elif args.command == "distribute":
        distribute(secrets, hosts, only_host=args.host)
    elif args.command == "renew":
        issue(secrets, resolver=args.resolver, no_doh=args.no_doh, ca=args.ca)
        distribute(secrets, hosts)


if __name__ == "__main__":
    main()
