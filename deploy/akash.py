#!/usr/bin/env python3
"""Akash Console API wrapper for the triage deployment (managed wallet + API key).

API facts (checked 2026-12-04 against https://akash.network/docs/api-documentation/console-api
and https://console-api.akash.network/v1/doc):
  base URL  https://console-api.akash.network     auth header  x-api-key: <AKASH_CONSOLE_API_KEY>
  POST   /v1/deployments            {"data": {"sdl": "<yaml>"}}  -> data.dseq, data.manifest
  GET    /v1/bids?dseq=<dseq>       -> data[].bid.{id{provider,gseq,oseq,...},price{denom,amount},state}
  POST   /v1/leases                 {"leases": [{"dseq","gseq","oseq","provider"}]}
  GET    /v1/deployments/<dseq>     -> data.deployment, data.leases[].status.services.<svc>.uris
  PUT    /v1/deployments/<dseq>/definition  {"data": {"sdl": "<yaml>"}}
  DELETE /v1/deployments/<dseq>
  GET    /v1/user/me, /v1/wallets?userId=<id>  (read-only balance)
Funding: the managed wallet funds the escrow automatically (no deposit field in the API).

Safety: every command that spends money or changes state is a DRY RUN unless --yes is given.
Secrets (API_TOKEN, SLACK_WEBHOOK_URL, GHCR_PULL_TOKEN) are read from the environment,
filled into the SDL in memory only, and redacted from all output. Nothing is retried automatically.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets as pysecrets
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import generate_sdl as gen  # noqa: E402

BASE_URL = os.environ.get("AKASH_CONSOLE_API_URL", "https://console-api.akash.network").rstrip("/")
STATE_FILE = Path(__file__).resolve().parent / ".deploy-state.json"  # dseq only, no secrets
BLOCKS_PER_HOUR = 600  # ~6 s blocks
SECRET_KEYS = ("API_TOKEN", "SLACK_WEBHOOK_URL", "GHCR_PULL_TOKEN")


class ApiError(Exception):
    def __init__(self, status: int, body: str, path: str):
        self.status, self.body, self.path = status, body, path
        super().__init__(f"HTTP {status} on {path}")


# ---------------------------------------------------------------- helpers

def api_key() -> str:
    key = os.environ.get("AKASH_CONSOLE_API_KEY", "").strip()
    if not key:
        sys.exit(
            "AKASH_CONSOLE_API_KEY is not set.\n"
            "Create one: sign in at https://console.akash.network -> Settings -> API Keys ->\n"
            "'Create API Key' (pick an expiry), copy it, then: export AKASH_CONSOLE_API_KEY=...\n"
            "Never use a wallet mnemonic or private key with this tool."
        )
    return key


def secret_values() -> list[str]:
    vals = [os.environ.get(k, "") for k in SECRET_KEYS]
    vals.append(os.environ.get("AKASH_CONSOLE_API_KEY", ""))
    return [v for v in vals if v]


def redact(text: str) -> str:
    return gen.redact(text, secret_values())


def request(method: str, path: str, body: dict | None = None, timeout: float = 120) -> dict:
    url = BASE_URL + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "x-api-key": api_key(),
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "runbook-llm-deploy/0.1",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode() or "{}"
    except urllib.error.HTTPError as exc:
        raise ApiError(exc.code, exc.read().decode(errors="replace"), path) from None
    except urllib.error.URLError as exc:
        raise ApiError(0, f"network error: {exc.reason}", path) from None
    except TimeoutError:
        raise ApiError(0, "request timed out", path) from None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"raw": raw}


def explain(err: ApiError) -> str:
    body = redact(err.body)[:800]
    low = body.lower()
    hint = ""
    if err.status == 401:
        hint = "The API key is invalid or expired. Create a new one in Console -> Settings -> API Keys."
    elif "insufficient" in low or "balance" in low or err.status == 402:
        hint = "Insufficient funds. Add credits in Console (Settings -> Payment / Billing), then retry manually."
    elif "provider_unreachable" in low:
        hint = "The provider did not respond; no lease was created. Pick a different bid."
    elif "manifest_not_delivered" in low:
        hint = "Lease exists but the manifest wasn't delivered. Check `status`; retry `update` or close."
    elif err.status == 0:
        hint = "Could not reach the Console API. Check your network and try again (nothing was retried)."
    elif err.status == 404:
        hint = "Not found. Check the dseq (see `status`) or whether the deployment was already closed."
    elif err.status >= 500:
        hint = "Console API server error. Wait and check `status` before retrying anything that spends money."
    return f"error: HTTP {err.status} on {err.path}\n{body}\n{('hint: ' + hint) if hint else ''}"


def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def save_state(**kw) -> None:
    state = load_state()
    state.update(kw)
    STATE_FILE.write_text(json.dumps(state, indent=2))


def resolve_dseq(arg: str | None) -> str:
    dseq = arg or load_state().get("dseq")
    if not dseq:
        sys.exit("error: no --dseq given and none saved from `create`")
    return str(dseq)


def build_filled_sdl(args) -> tuple[str, str]:
    """Return (filled_sdl_for_api, redacted_sdl_for_display). Filled text stays in memory."""
    cfg = gen.config_from_args(args)
    gen.validate(cfg, strict=True)
    sdl = gen.build_sdl(cfg)
    gen.validate_sdl(sdl)
    secrets = {k: os.environ.get(k) for k in SECRET_KEYS}
    if not secrets.get("API_TOKEN"):
        sys.exit("error: API_TOKEN must be set in the environment (generate one with `akash.py token`)")
    filled = gen.render_with_secrets(sdl, secrets)
    return filled, redact(filled)


def confirm_or_dry_run(args, method: str, path: str, display_body: dict) -> bool:
    print(f"{'EXECUTING' if args.yes else 'DRY RUN'}: {method} {BASE_URL}{path}")
    print(redact(json.dumps(display_body, indent=2)) if display_body else "(no body)")
    if not args.yes:
        print("\nNothing was sent. Re-run with --yes to execute (only after approving in chat).")
    return bool(args.yes)


def usd_per_hour(amount: float, denom: str) -> str:
    if denom == "uact":  # ACT is designed to track ~1 USD; confirm in Console
        return f"~${amount * BLOCKS_PER_HOUR / 1e6:.3f}/h"
    return f"{amount * BLOCKS_PER_HOUR / 1e6:.4f} {denom[1:].upper()}/h"


# ---------------------------------------------------------------- commands

def cmd_token(args) -> int:
    print(pysecrets.token_urlsafe(32))
    print("Store this yourself (password manager). It is not written anywhere.", file=sys.stderr)
    return 0


def cmd_balance(args) -> int:
    try:
        me = request("GET", "/v1/user/me")
        uid = me.get("data", {}).get("id")  # UUID; data.userId is the auth-provider id
        wallets = request("GET", "/v1/wallets?" + urllib.parse.urlencode({"userId": uid}))
        balances = request("GET", "/v1/balances").get("data", {})
    except ApiError as e:
        print(explain(e), file=sys.stderr)
        return 1
    for w in wallets.get("data", []):
        denom = w.get("denom", "")
        amt = float(w.get("creditAmount") or 0)
        shown = f"{amt / 1e6:.2f} {denom[1:].upper()}" if denom.startswith("u") else f"{amt} {denom}"
        print(f"wallet {w.get('address')}  available: {shown}  trialing: {w.get('isTrialing')}")
    if balances:
        f = lambda k: f"{float(balances.get(k) or 0) / 1e6:.2f}"
        print(f"balances: available={f('balance')}  in deployment escrow={f('deployments')}  total={f('total')}")
    if not wallets.get("data"):
        print("No managed wallet found. Create one by starting a trial or adding credits in Console.")
    return 0


def cmd_sdl(args) -> int:
    cfg = gen.config_from_args(args)
    try:
        gen.validate(cfg, strict=args.strict)
        sdl = gen.build_sdl(cfg)
        gen.validate_sdl(sdl)
    except gen.ConfigError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(gen.to_yaml(sdl))
    return 0


def cmd_create(args) -> int:
    try:
        filled, shown = build_filled_sdl(args)
    except gen.ConfigError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if not confirm_or_dry_run(args, "POST", "/v1/deployments", {"data": {"sdl": "<see below>"}}):
        print("\n--- SDL (secrets redacted) ---\n" + shown)
        return 0
    try:
        res = request("POST", "/v1/deployments", {"data": {"sdl": filled}})
    except ApiError as e:
        print(explain(e), file=sys.stderr)
        return 1
    dseq = res.get("data", {}).get("dseq")
    tx = res.get("data", {}).get("signTx", {})
    save_state(dseq=dseq)
    print(f"created deployment dseq={dseq} tx={tx.get('transactionHash')}")
    print(f"next: python deploy/akash.py bids --dseq {dseq}")
    return 0


def provider_info(addr: str) -> dict:
    try:
        return request("GET", f"/v1/providers/{addr}", timeout=20)
    except ApiError:
        return {}


def gpu_from_offer(bid: dict) -> str:
    models = []
    for ro in bid.get("resources_offer", []) or []:
        res = ro.get("resources", ro)
        gpu = res.get("gpu", {}) or {}
        for attr in gpu.get("attributes", []) or []:
            key = attr.get("key", "")
            if "model" in key:
                models.append(key.split("/model/")[-1].split("/")[0])
    return ",".join(sorted(set(models))) or "?"


def cmd_bids(args) -> int:
    dseq = resolve_dseq(args.dseq)
    try:
        res = request("GET", f"/v1/bids?dseq={dseq}")
    except ApiError as e:
        print(explain(e), file=sys.stderr)
        return 1
    bids = [b.get("bid", b) for b in res.get("data", [])]
    if not bids:
        print("No bids yet. Bids usually arrive in 30-60 s; run again shortly.\n"
              "If none arrive after a few minutes: raise max_price_llm, add GPU models to gpu_models,\n"
              "or reduce llm_memory/llm_storage, then close this deployment and create a new one.")
        return 2
    # group bids by provider; a 2-service deployment has one group, so one bid per provider
    rows = []
    for b in bids:
        bid_id, price = b.get("id", {}), b.get("price", {})
        amount = float(price.get("amount", 0))
        prov = bid_id.get("provider", "?")
        info = provider_info(prov) if args.details else {}
        uptime = info.get("uptime7d") or info.get("uptime30d")
        rows.append({
            "provider": prov, "gseq": bid_id.get("gseq"), "oseq": bid_id.get("oseq"),
            "state": b.get("state"), "gpu": gpu_from_offer(b),
            "price": f"{amount:g} {price.get('denom', '')}/block",
            "hourly": usd_per_hour(amount, price.get("denom", "")),
            "monthly": f"~${amount * BLOCKS_PER_HOUR * 730 / 1e6:.0f}/mo" if price.get("denom") == "uact" else "",
            "uptime": f"{float(uptime) * 100:.1f}%" if uptime is not None else "n/a",
            "host": info.get("hostUri", ""), "_amount": amount,
        })
    rows.sort(key=lambda r: r["_amount"])
    if args.json:
        print(json.dumps([{k: v for k, v in r.items() if not k.startswith("_")} for r in rows], indent=2))
        return 0
    cols = ["provider", "gpu", "price", "hourly", "monthly", "uptime", "state", "gseq", "oseq"]
    widths = {c: max(len(c), *(len(str(r[c])) for r in rows)) for c in cols}
    print("  ".join(c.ljust(widths[c]) for c in cols))
    for r in rows:
        print("  ".join(str(r[c]).ljust(widths[c]) for c in cols))
    return 0


def cmd_accept(args) -> int:
    dseq = resolve_dseq(args.dseq)
    body = {"leases": [{"dseq": dseq, "gseq": args.gseq, "oseq": args.oseq, "provider": args.provider}]}
    if not confirm_or_dry_run(args, "POST", "/v1/leases", body):
        return 0
    try:
        request("POST", "/v1/leases", body, timeout=180)
    except ApiError as e:
        print(explain(e), file=sys.stderr)
        return 1
    save_state(provider=args.provider)
    print(f"lease created with {args.provider}. next: python deploy/akash.py status --dseq {dseq}")
    return 0


def cmd_status(args) -> int:
    dseq = resolve_dseq(args.dseq)
    try:
        res = request("GET", f"/v1/deployments/{dseq}")
    except ApiError as e:
        print(explain(e), file=sys.stderr)
        return 1
    data = res.get("data", {})
    dep = data.get("deployment", {})
    print(f"deployment dseq={dseq} state={dep.get('state', dep.get('deployment', {}).get('state'))}")
    esc = data.get("escrow_account", {})
    if esc:
        bal = esc.get("balance") or esc.get("state", {}).get("funds")
        print(f"escrow: {json.dumps(bal) if bal else json.dumps(esc)[:200]}")
    leases = data.get("leases", [])
    if not leases:
        print("no leases yet (pick a bid with `bids` then `accept`)")
    for lease in leases:
        lid, price = lease.get("id", {}), lease.get("price", {})
        amount = float(price.get("amount", 0) or 0)
        print(f"lease provider={lid.get('provider')} state={lease.get('state')} "
              f"price={amount:g} {price.get('denom', '')}/block ({usd_per_hour(amount, price.get('denom', ''))})")
        services = (lease.get("status") or {}).get("services", {}) or {}
        for name, svc in services.items():
            uris = svc.get("uris") or []
            print(f"  service {name}: available={svc.get('available')}/{svc.get('total')} "
                  f"ready={svc.get('ready_replicas', svc.get('readyReplicas'))} uris={uris}")
            for u in uris:
                print(f"  PUBLIC URL: http://{u}" if not u.startswith("http") else f"  PUBLIC URL: {u}")
    if args.raw:
        print(redact(json.dumps(res, indent=2)))
    return 0


def cmd_update(args) -> int:
    dseq = resolve_dseq(args.dseq)
    try:
        filled, shown = build_filled_sdl(args)
    except gen.ConfigError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    path = f"/v1/deployments/{dseq}/definition"
    if not confirm_or_dry_run(args, "PUT", path, {"data": {"sdl": "<see below>"}}):
        print("\n--- SDL (secrets redacted) ---\n" + shown)
        return 0
    try:
        request("PUT", path, {"data": {"sdl": filled}}, timeout=180)
    except ApiError as e:
        print(explain(e), file=sys.stderr)
        return 1
    print(f"updated deployment {dseq}. check: python deploy/akash.py status --dseq {dseq}")
    return 0


def cmd_close(args) -> int:
    dseq = resolve_dseq(args.dseq)
    if not confirm_or_dry_run(args, "DELETE", f"/v1/deployments/{dseq}", {}):
        return 0
    try:
        request("DELETE", f"/v1/deployments/{dseq}")
    except ApiError as e:
        print(explain(e), file=sys.stderr)
        return 1
    print(f"closed deployment {dseq}; unspent escrow returns to your balance.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Akash Console API wrapper (dry-run by default)")
    sub = p.add_subparsers(dest="cmd", required=True)

    def sdl_flags(sp):
        gp = gen.build_parser()
        for action in gp._actions:
            if action.dest in {"help", "out", "check"}:
                continue
            sp._add_action(action)

    sp = sub.add_parser("token", help="print a random API_TOKEN (not stored)")
    sp.set_defaults(fn=cmd_token)
    sp = sub.add_parser("balance", help="read-only: managed wallet balance")
    sp.set_defaults(fn=cmd_balance)
    sp = sub.add_parser("sdl", help="print the SDL (placeholders only)")
    sdl_flags(sp)
    sp.set_defaults(fn=cmd_sdl)
    sp = sub.add_parser("create", help="create deployment (costs money; needs --yes)")
    sdl_flags(sp)
    sp.add_argument("--yes", action="store_true")
    sp.set_defaults(fn=cmd_create)
    sp = sub.add_parser("bids", help="read-only: list bids")
    sp.add_argument("--dseq")
    sp.add_argument("--details", action="store_true", help="also fetch provider uptime")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(fn=cmd_bids)
    sp = sub.add_parser("accept", help="accept a bid / create lease (costs money; needs --yes)")
    sp.add_argument("--dseq")
    sp.add_argument("--provider", required=True)
    sp.add_argument("--gseq", type=int, default=1)
    sp.add_argument("--oseq", type=int, default=1)
    sp.add_argument("--yes", action="store_true")
    sp.set_defaults(fn=cmd_accept)
    sp = sub.add_parser("status", help="read-only: lease state, services, public URL")
    sp.add_argument("--dseq")
    sp.add_argument("--raw", action="store_true")
    sp.set_defaults(fn=cmd_status)
    sp = sub.add_parser("update", help="replace SDL on a live deployment (needs --yes)")
    sp.add_argument("--dseq")
    sdl_flags(sp)
    sp.add_argument("--yes", action="store_true")
    sp.set_defaults(fn=cmd_update)
    sp = sub.add_parser("close", help="close deployment and lease (irreversible; needs --yes)")
    sp.add_argument("--dseq")
    sp.add_argument("--yes", action="store_true")
    sp.set_defaults(fn=cmd_close)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
