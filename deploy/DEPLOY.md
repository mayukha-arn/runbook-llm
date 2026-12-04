# Deploying to Akash (api + vLLM on a GPU)

One Akash deployment, two services:

| service | image | exposure | resources (default) |
|---|---|---|---|
| `api` | `ghcr.io/<owner>/runbook-llm-api:<sha>` | global, port 80 → 8000 | 1 CPU, 1 Gi RAM, 2 Gi disk |
| `llm` | `vllm/vllm-openai:v0.32.0-cu129` | **internal only** (`to: service: api`) | 1× ≥24 GB GPU (rtx4090 / rtx3090ti / rtx3090 / rtx5090 / a100), 4 CPU, 24 Gi RAM, 60 Gi disk, 8 Gi `/dev/shm` |

`api` reaches the model at `http://llm:8000/v1`. Akash service names are DNS hostnames inside a deployment.

Docs this setup was checked against (2026-12-04): Akash SDL syntax reference, advanced features, best practices,
GPU deployments, Console API getting-started/quickstart, `console-api.akash.network/v1/doc`, and the vLLM Docker and
structured-outputs docs. See the header of `deploy.sdl.yaml`.

## Prerequisites

1. **Akash Console account with a funded managed wallet.** Sign in at <https://console.akash.network> and add credits
   (card, coupon, or trial). The managed wallet funds lease escrow automatically. The API has no separate deposit step.
2. **Console API key.** In Console, go to **Settings → API Keys → Create API Key**, choose an expiry, and copy the key.
   ```bash
   export AKASH_CONSOLE_API_KEY=...   # never commit; never use a wallet mnemonic/private key instead
   ```
3. **The api image on GHCR.** Pushing to `feat/triage-akash`, or pushing a `v*` tag, runs `.github/workflows/build.yml`.
   It pushes `ghcr.io/<owner>/runbook-llm-api:<git-sha>` (or `:<tag>`).
4. **Image visibility.** GHCR packages are **private by default**, and Akash providers must be able to pull the image.
   Choose one:
   - **Recommended:** make the package public. On GitHub, open your profile → Packages → `runbook-llm-api` →
     Package settings → Change visibility → Public. The image contains only code from this repo, no secrets.
   - **Or** keep it private. Set `registry_credentials: true` in `deploy/config.yaml` and export a classic PAT that has
     only `read:packages` as `GHCR_PULL_TOKEN`. The SDL then gets a `credentials` block
     (`host: https://ghcr.io`, `username`, `password`), and the password is filled in memory at deploy time.
     The provider can see this token, so scope it narrowly and give it a short expiry.
5. Python 3.12 with `pip install -r requirements-dev.txt` (the deploy tools need only PyYAML and the standard library).

## Secrets: how they are handled

- Only two runtime secrets exist: `API_TOKEN` (required, protects `/triage`) and `SLACK_WEBHOOK_URL` (optional).
  `GHCR_PULL_TOKEN` is used only if you choose private-registry credentials.
- Files in the repo contain only the placeholder `REPLACE_AT_DEPLOY`. `deploy/akash.py` reads real values from your
  environment, fills them in memory, sends the SDL to the Console API, and redacts them from everything it prints.
  It never writes them to disk.
- **Env values in an SDL are visible to the provider that runs your lease.** Treat any secret you deploy as shared
  with that provider. Rotate `API_TOKEN` when you change providers, and use a Slack webhook that can only post to one
  channel.
- Generate a token, then keep it in your password manager:
  ```bash
  export API_TOKEN="$(python deploy/akash.py token)"
  ```

## Commands, in order

Every command that spends money or changes state is a **dry run** unless you pass `--yes`.

```bash
# 0. read-only: check the key and balance
python deploy/akash.py balance

# 1. render the SDL with the CI image tag (placeholders only; written to deploy/deploy.sdl.yaml)
python deploy/generate_sdl.py --api-image ghcr.io/<owner>/runbook-llm-api:<sha>
python deploy/akash.py sdl --api-image ghcr.io/<owner>/runbook-llm-api:<sha> --strict

# 2. create the deployment (dry run first, then --yes)
python deploy/akash.py create --api-image ghcr.io/<owner>/runbook-llm-api:<sha>
python deploy/akash.py create --api-image ghcr.io/<owner>/runbook-llm-api:<sha> --yes

# 3. list bids (read-only; bids usually arrive within 30-60 s)
python deploy/akash.py bids --details

# 4. accept one bid (dry run, then --yes)
python deploy/akash.py accept --provider akash1... --yes

# 5. status + public URL
python deploy/akash.py status
```

`create` stores the `dseq` in `deploy/.deploy-state.json`. That file is gitignored and holds no secrets.
Later commands use it when you leave out `--dseq`.

## Choosing a bid

`bids --details` sorts bids by price and shows the GPU model, price per block, the approximate hourly and monthly cost,
and provider uptime when the Console API reports it. Prefer:

1. a GPU with ≥ 24 GB of VRAM (all the models allowed in `config.yaml` qualify),
2. high recent uptime (≥ 95%), and an audited provider if Console marks one,
3. the lowest price among the providers that pass 1 and 2.

If no bids arrive, raise `max_price_llm`, add GPU models to the list, or lower RAM/disk. Then close the empty
deployment and create a new one.

## First start: model download

On first start, vLLM downloads `Qwen/Qwen2.5-7B-Instruct` (about 15 GB) from Hugging Face. It then loads the weights
and captures CUDA graphs. Expect **roughly 5-20 minutes** depending on the provider's bandwidth. Until it finishes,
`/health` returns ok (the api is up) but `/triage` returns **502**. Storage is ephemeral, so a pod restart downloads the
model again.

## Verify

```bash
URL=http://<public-uri-from-status>
curl -s $URL/health
API_TOKEN=... scripts/demo.sh $URL
```

## Update

Edit `deploy/config.yaml` (for example a new `api_image` tag). Then:
```bash
python deploy/akash.py update            # dry run: shows the redacted SDL
python deploy/akash.py update --yes
```
An update can restart services, and restarting `llm` downloads the model again.

## Close the lease

**The lease bills continuously until you close it.**
```bash
python deploy/akash.py close            # dry run
python deploy/akash.py close --yes      # irreversible; unspent escrow returns to your balance
```

## Costs

Fill these in from the accepted bid and from a current hyperscaler price list. The repo does not include made-up
numbers.

| item | per hour | per month (730 h) | notes |
|---|---|---|---|
| Akash lease: `llm` (GPU) | | | from `status` after accepting |
| Akash lease: `api` (CPU) | | | |
| **Akash total** | | | |
| Comparable hyperscaler GPU instance (24 GB class, e.g. single NVIDIA L4/A10G) | | | on-demand list price, same region class |

`akash.py` estimates cost as `amount_per_block × 600 blocks/h`. It assumes ~6 s blocks and that 1 ACT ≈ 1 USD.
Use the Console figures as the source of truth.

## Troubleshooting

| symptom | likely cause / next step |
|---|---|
| `HTTP 401` | API key invalid or expired. Create a new one. |
| "insufficient" in an error | Add credits in Console, then rerun the command manually. Nothing is retried. |
| no bids | Raise the price, broaden the GPU list, or shrink resources. Close the deployment and create a new one. |
| `provider_unreachable` on accept | No lease was created. Accept a different bid. |
| `/triage` returns 502 for a long time | vLLM is still downloading or crashed. Check the `llm` logs in Console. If it ran out of memory, lower `llm_max_model_len`. |
| image pull error on `api` | The GHCR package is private. Make it public, or use `registry_credentials`. |
