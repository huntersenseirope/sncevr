# Backend on the Oracle Cloud VM (Always Free)

> The VM is optional: without the variable `USE_VM` = `true` the bot runs every hour on GitHub Actions and the dashboard
> works by itself on GitHub Pages (README, section "Free deploy without a server"). This guide
> is for when you want the bot always on, the Start/Stop controls and the API.

The static part of the project is on **GitHub Pages**; the server runs on an Oracle Cloud
*Always Free* VM, shared with the other projects (BoatRadar, DressIt, QuantTradingSystem). Cost: **€0/month** within the Always Free limits (Ampere A1: 2 OCPU and
12 GB of RAM in total, 200 GB of disk, 10 TB/month of outbound traffic).

## One time only: create the VM

1. Sign up at <https://www.oracle.com/cloud/free/> (a card is needed for verification;
   as long as you stay within the Always Free limits nothing is charged). Choose a *home region*
   nearby, for example Frankfurt or Milan: it cannot be changed later.
2. **Compute → Instances → Create instance**
   - Image: **Ubuntu 24.04** · Shape: **VM.Standard.A1.Flex**, 2 OCPU and 12 GB.
   - Network: leave the proposed VCN with a public IP.
   - SSH keys: *Generate a key pair* and download the **private key**.
   If *Out of capacity* appears, try again later or choose another *availability domain*.
3. **Networking → Virtual cloud networks → (your VCN) → Security → Default Security List →
   Add Ingress Rules**: source `0.0.0.0/0`, TCP, destination ports `80,443`.
   (The VM's internal firewall is opened by the gate's `bootstrap.sh`, GateVM repo.)
4. Write down the VM's **public IP**.

Docker, the firewall and Caddy (automatic HTTPS with Let's Encrypt) are installed by the first deploy.

## For each repository

In **Settings → Secrets and variables → Actions**:

| Type | Name | Value |
|---|---|---|
| Secret | `VM_HOST` | the VM's public IP, e.g. `130.61.10.20` (a secret and not a variable: GitHub hides it in the logs) |
| Variable | `VM_USER` | optional, `ubuntu` by default |
| Secret | `VM_SSH_KEY` | deploy private key **for this project only**. From your PC: `ssh-keygen -t ed25519 -f "$HOME\.ssh\quanttradingsystem_deploy" -C quanttradingsystem_deploy`, then `Get-Content "$HOME\.ssh\quanttradingsystem_deploy.pub" \| ssh -i "$HOME\.ssh\oracle-vm.key" ubuntu@<VM IP> "sudo deploy-gate-add-key quanttradingsystem"` (the key can only publish quanttradingsystem: key gate, GateVM repo) and the private key in the secret |
| Variable | `API_HOST` | optional: your own domain for the server, e.g. `api.mysite.com` |

The other secrets depend on the project (see the main README).

Then in **Settings → Pages → Build and deployment → Source** choose **GitHub Actions**
(if the project has a Pages part) and run once from **Actions** the workflows
*Deploy backend* and *GitHub Pages* (*Run workflow*). The very first deploy installs Docker on the VM:
do it for one project at a time, then the others. From the following pushes to `main` they
update by themselves.

## Keys on Render (backup server)

The server's keys are written only in GitHub secrets: the VM receives them from **Deploy backend**, Render from the workflow
**Render keys** (`.github/workflows/render-keys.yml`), which copies them into the backup service's Environment and,
only if something changed, starts a deploy. Render takes the code from GitHub without going through Actions and does not
see the secrets: that is why the workflow is needed (it is a call to the common `render-keys.yml` of GateVM, at a pinned SHA). One time only: secret `RENDER_API_KEY` (Render → Account Settings → API
Keys). The backup Render service is created by Claude, which writes its id and name in the workflow; before writing, the workflow checks the
name; until it exists, the workflow does nothing. Keys copied: `CONTROL_API_KEY`, mandatory (without it, the bot's control
endpoints would be public on Render too: if it is missing the workflow stops with an error). The bot on Render starts
only as a relay (`core/standby.py`), when the VM does not respond: the service has `AUTO_START_BOT=false` and
`ENVIRONMENT=production`.

## Addresses

Without a domain, each server gets a free name from [sslip.io](https://sslip.io) that points
to the VM's IP, with a valid HTTPS certificate: `<app>.<IP with dashes>.sslip.io`,
for example `boatradar.130-61-10-20.sslip.io`. With your own domain create a DNS `A` record
to the IP and put it in `API_HOST`.

## Useful commands on the VM

```bash
ssh -i key.key ubuntu@IP
sudo docker ps                                  # running containers
sudo docker logs -f <app>                       # an app's logs
sudo docker compose -p <app> -f /opt/apps/<app>/deploy/compose.yml restart
```

## Check after the deploy

After `/health` the workflow calls `/api/data-health`. If it answers 503 the deploy is
red even if the container is running: the bot sends no orders because it uses the mock series
instead of Yahoo (Yahoo does not respond from the VM), because the last candle is too
old, or because the **data are insufficient** (fewer closed candles than the
strategy asks for: `closed_bars` < `bars_needed`). The job summary shows the requested
source, the source used, the last candle and the reason. From the VM repeat it with
`curl -s https://<API_HOST>/api/data-health`. In the container
`docker exec quanttradingsystem python -m utils.data_health` only says whether Yahoo responds:
it tries the BTC-USD and SPY canaries, not the bot's configuration (symbol, candles, period),
and does not count closed candles.

With a stock and intraday candles (for example `SYMBOL=SPY`, `DATA_INTERVAL=5m`) with the market
closed the last candle is hours old: the check answers 503 and the deploy is red
even if everything is fine, and the bot does not trade until the next session. With the default
symbol BTC-USD (open 24/7) this does not happen. For a stock `DATA_INTERVAL=1d` is better,
or deploy while the market is open.
