# Run Atlas on a server

Atlas scans only while it is running. On your own computer that means while the computer is on. This guide puts it on a small Linux server so it scans around the clock, and sets up one-click updates from GitHub.

> **Read this first: the free build has no login.** Anyone who can open the address can use your copy, read your snipes and spend your AI credits. Every setup below therefore keeps Atlas listening on `127.0.0.1` only and puts something with a login in front of it. Never publish port 8780 to the internet.

Pick one:

- [exe.dev](#option-1-exedev) - a VM with HTTPS and a login in front of it, no firewall or certificate work. The quickest.
- [Any Linux server](#option-2-any-linux-server) - a VPS or a box at home, reached through an SSH tunnel or your own protected proxy.

Then, if you want updates from GitHub: [Automatic updates](#automatic-updates-from-github).

What you need either way: Docker with the Compose plugin 2.24 or newer on the server, about 1 GB of free memory, and an SSH key.

The image is `ghcr.io/ethanashi/atlas-oss`. Tags: a version such as `3.0.2`, and `latest`. It is built for x86_64 and arm64.

---

## Option 1: exe.dev

[exe.dev](https://exe.dev) gives you Linux VMs you reach with `ssh`, and an HTTPS address for each one (`https://<vm>.exe.xyz/`). That address is **private by default**: visitors must sign in to exe.dev and have access to the VM. That is exactly the login the free build lacks, so leave it private.

1. **Create the VM.** From your own computer:

   ```bash
   ssh exe.dev new --name=atlas
   ```

   Use your own name instead of `atlas`; it becomes part of the address. The default image already has Docker.

2. **Log in to it:**

   ```bash
   ssh atlas.exe.xyz
   ```

3. **Start Atlas** (on the VM):

   ```bash
   mkdir -p ~/atlas && cd ~/atlas
   curl -fsSLO https://raw.githubusercontent.com/ethanashi/atlas-oss/main/docker-compose.yml
   curl -fsSLO https://raw.githubusercontent.com/ethanashi/atlas-oss/main/scripts/deploy_remote.sh
   curl -fsSL -o .env https://raw.githubusercontent.com/ethanashi/atlas-oss/main/.env.example
   echo "VINTED_PUBLIC_URL=https://atlas.exe.xyz" >> .env      # your VM's address
   bash deploy_remote.sh
   ```

   The script pulls the image, starts Atlas and waits until it is healthy. If the image is not public yet, sign in first with a GitHub token that can read packages: `docker login ghcr.io`.

4. **Point the HTTPS address at Atlas.** Back on your own computer:

   ```bash
   ssh exe.dev share port atlas 8780
   ```

5. **Open `https://atlas.exe.xyz/`.** Sign in to exe.dev when asked. That is your Atlas.

**Do not run `share set-public`.** It removes the exe.dev sign-in and leaves a login-free app open to everyone. To let one more person in, use `ssh exe.dev share add atlas their@email.example` instead.

For automatic updates use these values in the next section: `DEPLOY_HOST` = `atlas.exe.xyz`, `DEPLOY_USER` = `exedev`. Create a key that can reach only this VM:

```bash
ssh-keygen -t ed25519 -N "" -C atlas-deploy -f ./atlas_deploy_key
cat ./atlas_deploy_key.pub | ssh exe.dev ssh-key add --vm=atlas
```

`atlas_deploy_key` (the file without `.pub`) is your `DEPLOY_SSH_KEY`.

---

## Option 2: any Linux server

1. **Install Docker** if it is not there: <https://docs.docker.com/engine/install/>. Check with `docker compose version`.

2. **Start Atlas** (on the server):

   ```bash
   mkdir -p ~/atlas && cd ~/atlas
   curl -fsSLO https://raw.githubusercontent.com/ethanashi/atlas-oss/main/docker-compose.yml
   curl -fsSLO https://raw.githubusercontent.com/ethanashi/atlas-oss/main/scripts/deploy_remote.sh
   curl -fsSL -o .env https://raw.githubusercontent.com/ethanashi/atlas-oss/main/.env.example
   bash deploy_remote.sh
   ```

3. **Open it through an SSH tunnel.** On your own computer:

   ```bash
   ssh -N -L 8780:127.0.0.1:8780 you@your-server
   ```

   and browse to <http://127.0.0.1:8780>. Nothing is exposed to the internet; only people with your SSH key get in.

Want a real address instead? Put a reverse proxy **with a password** in front, and set `VINTED_PUBLIC_URL=https://your-address` in `.env`. With [Caddy](https://caddyserver.com) that is a few lines:

```
atlas.example.com {
    basic_auth {
        you <hash from: caddy hash-password>
    }
    reverse_proxy 127.0.0.1:8780
}
```

A private network such as Tailscale or WireGuard works too. Do not change the `127.0.0.1:` in `docker-compose.yml` to open the port directly.

For automatic updates, create a user that may run Docker and a key for it:

```bash
ssh-keygen -t ed25519 -N "" -C atlas-deploy -f ./atlas_deploy_key
ssh-copy-id -i ./atlas_deploy_key.pub you@your-server
```

---

## Automatic updates from GitHub

The **Deploy** workflow (`.github/workflows/deploy.yml`) logs in to your server over SSH, pulls the image, restarts Atlas, waits for the health check (`/api/health`) and puts the previous version back if the new one does not come up. It runs:

- by hand: **Actions > Deploy > Run workflow**, with a tag such as `1.2.3` or `latest`;
- by itself after every release.

It needs these repository secrets (**Settings > Secrets and variables > Actions > New repository secret**), so it only makes sense in your own fork or copy of this repository:

| Secret | Value |
| --- | --- |
| `DEPLOY_HOST` | Server name or address, for example `atlas.exe.xyz` |
| `DEPLOY_USER` | SSH user, for example `exedev` |
| `DEPLOY_SSH_KEY` | The private key file, whole, including the BEGIN and END lines |
| `DEPLOY_PORT` | Optional. SSH port, default `22` |
| `DEPLOY_PATH` | Optional. Folder on the server, default `atlas` in the home folder |
| `DEPLOY_KNOWN_HOSTS` | Optional but recommended. Output of `ssh-keyscan your-server`, so the workflow only talks to that server |

With the GitHub CLI:

```bash
gh secret set DEPLOY_HOST --body "atlas.exe.xyz"
gh secret set DEPLOY_USER --body "exedev"
gh secret set DEPLOY_SSH_KEY < ./atlas_deploy_key
ssh-keyscan atlas.exe.xyz | gh secret set DEPLOY_KNOWN_HOSTS
```

Then delete `atlas_deploy_key` from your computer, or keep it somewhere safe.

Until `DEPLOY_HOST`, `DEPLOY_USER` and `DEPLOY_SSH_KEY` are set, the workflow prints "Deploy skipped" and finishes green. It never fails a release because no server exists.

### What an update does

1. Tags the running image as `:rollback` and copies the database to `backups/` in the data volume (newest five are kept).
2. `docker compose pull`, then `docker compose up -d`.
3. Waits up to 150 seconds for the container's health check.
4. Healthy: done. Not healthy: prints the last log lines, starts the `:rollback` image again, and the workflow run fails so you notice.

Your `.env` and the `atlas_oss_data` volume (snipes, deals, settings) are never replaced. A rollback restarts the old program; it does not restore the database copy. If an update changed the database in a way the old version cannot read, restore the newest file from `backups/` by hand.

### Update by hand

```bash
ssh you@your-server
cd ~/atlas && ATLAS_IMAGE_TAG=1.2.3 bash deploy_remote.sh
```

### Useful commands on the server

```bash
docker compose ps                 # is it running and healthy?
docker logs --tail 100 atlas-oss  # what is it doing?
docker compose down               # stop (data stays in the volume)
cat .atlas-release                # which version was deployed last
```
