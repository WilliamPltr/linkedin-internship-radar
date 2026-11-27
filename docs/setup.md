# Setup, from zero

Tested on Ubuntu 26.04 (ARM64, an Oracle Cloud free VM with 12 GB RAM) with Python 3.14; any recent Linux with
Python 3.11+ works.

## 1. What you need

| | Why | Cost |
|---|---|---|
| A Linux machine that stays on | runs every 30-60 min | a free cloud VM, a Raspberry Pi 4/5, a home server |
| A LinkedIn account | the search needs a session | free; a secondary account is wiser (see "Responsible use") |
| A static residential proxy | only if the machine is in a data center | paid, per IP and per month |
| A Gemini API key | scoring | free tier |
| An SMTP account | the alerts | free (Brevo: 300 e-mails/day; Gmail app password) |

### Picking a proxy

A cloud VM has a data-center IP, and a logged-in member browsing from Oracle, AWS or Hetzner is not something
LinkedIn sees from real people. Use a static residential proxy (often sold as an "ISP proxy"): one dedicated IP
on a consumer ISP network, in the same country as the account, that doesn't change. A rotating residential pool
would move the same session to a new IP and city on every connection.

The provider matters less than the IP itself. Before using one, look it up on IP reputation sites
(Scamalytics, IPQualityScore, AbuseIPDB, ipinfo.io). You want a low fraud score, the ISP shown as a regular
residential or mobile operator rather than "hosting", and no proxy/VPN flag. If the IP is already flagged,
someone has probably burned it on LinkedIn before you: ask the provider for another one.

Put host, port, user and password in `secrets.env`. Anything that supports HTTP CONNECT with user/password
authentication works. Then set `[browser] locale` and `timezone` to the proxy's country.

If the machine is on your home connection, you don't need a proxy: set `[network] require_proxy = false`.

## 2. System packages

```bash
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y python3-venv xvfb x11vnc novnc websockify git
git clone https://github.com/WilliamPltr/linkedin-internship-radar.git ~/linkedin-internship-radar
cd ~/linkedin-internship-radar
deploy/install.sh                               # venv, Chromium, `radar` command, systemd user units
sudo .venv/bin/patchright install-deps chromium  # Chromium's own libraries (once)
```

`install.sh` creates `config.local.toml` (from the finance example) and `secrets.env` from `secrets.env.example` (mode 600).

Ubuntu 24.04 and later block the user namespaces Chromium's sandbox needs ("No usable sandbox"). Allow them
for the Playwright Chromium only, with the AppArmor profile printed by `install.sh`:

```bash
sed "s|@HOME@|$HOME|" deploy/apparmor/radar-chromium | sudo tee /etc/apparmor.d/radar-chromium >/dev/null
sudo apparmor_parser -r /etc/apparmor.d/radar-chromium
```

(Disabling the sandbox with `[browser] sandbox = false` also works, but a browser reading untrusted pages
should keep it.)

## 3. Secrets and profile

1. `secrets.env`: proxy, `GEMINI_API_KEY` (create it at <https://aistudio.google.com/apikey>, free tier) and SMTP.
   Already have a shared SMTP file? Point `[email] smtp_env` to it instead.
2. `config.local.toml`: set `[email] to`, then adapt `[scoring] profile` and `criteria` to your search,
   `[search]` queries and `[filter]` terms. Start from the example and read the
   [search playbook](search-playbook.md) before inventing queries.

## 4. Log in once, by hand

```bash
radar login
```

It starts the server's Chromium (no automation attached) on a virtual screen and prints a one-time VNC
password. From your computer, open a tunnel and the noVNC page:

```bash
ssh -N -L 6080:localhost:6080 you@your-server       # or VS Code > Ports > Forward 6080
# then http://localhost:6080/vnc.html?autoconnect=1&resize=scale
```

Log in to LinkedIn as usual (2FA included), browse a few seconds, close the window. VNC listens on 127.0.0.1
only: never open port 6080 or 5900 to the internet. Do it again if a health e-mail says the session expired.

## 5. Try it

```bash
radar test-email                     # checks SMTP (sends a sample alert)
radar probe "stagiaire M&A" --date week --score 5   # one session, measures a query
radar run -v --no-mail               # a full run, kept posts printed instead of e-mailed
radar status
```

Gmail may put the first alert in spam: open it, "Not spam", or create a filter "Never send it to Spam" on the
sender address.

## 6. Run it for good

```bash
systemctl --user enable --now radar.service          # the scheduler
systemctl --user enable --now radar-report.timer     # weekly report, Sunday 20:30
sudo loginctl enable-linger "$USER"                  # keep user services running after logout
```

Daily use:

| Command | |
|---|---|
| `radar status` | service, next run, last runs, LLM calls today |
| `radar logs -f` | follow the log |
| `radar pause` / `radar resume` | stop / restart automatic runs (`resume` also lifts a block) |
| `radar leads` then `radar rate 123456 good "note"` | rate the leads you receive |
| `radar report --no-mail` | per-query yield over 7 days |
| `radar probe "q1" "q2" --score 10` | test new queries (at least 40 min after the last session) |

Configuration files are re-read on every run: no restart needed after an edit.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Chromium not found` | `.venv/bin/patchright install chromium` |
| `No usable sandbox` | the AppArmor profile above |
| health e-mail "checkpoint" | `radar login`, solve the check by hand, `radar resume`. Then run less often for a while |
| health e-mail "0 posts" | open `data/last_page.png`: logged out, or the UI changed (extractor in `radar/linkedin.py`) |
| `exit IP check failed` | proxy credentials, or the provider's dashboard (IP expired, IP whitelist) |
| many `Gemini overloaded` lines | normal in the afternoon on the free tier; posts are retried later |
