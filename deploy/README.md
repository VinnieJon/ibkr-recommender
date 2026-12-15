# deploy

Files that live on the hosts, kept here so they are versioned rather than existing only on a
machine. Deployment itself stays manual — only the CD half of CI/CD is out of scope (`CLAUDE.md`),
so nothing here is applied automatically. The steps that install each file, one command each, are
in `docs/runbook.md`.

**The agent's host.** The agent's code is a clone in `/opt/trading-agent/app`, run by its own user
`tagent`; its data lives in `/opt/trading-agent/data`, the only directory its units may write.

| File | Goes to | Mode / owner | What it runs |
|---|---|---|---|
| `systemd/trading-cycle.{service,timer}` | `/etc/systemd/system/` | 644 root | the hourly cycle, weekdays in New York time |
| `systemd/trading-collect.{service,timer}` | `/etc/systemd/system/` | 644 root | the daily collection |
| `systemd/trading-select.{service,timer}` | `/etc/systemd/system/` | 644 root | the monthly selection, its watch on the other days |
| `systemd/trading-xvfb.service`, `systemd/trading-ibgateway.service` | `/etc/systemd/system/` | 644 root | the virtual display and IB Gateway under IBC, on the agent's host (a paper account) |
| `ibc/config.ini.template` | `/opt/trading-agent/ibc/config.ini` | **600 tagent** | IBC's settings for that gateway, `TradingMode=paper` |
| `systemd/trading-gw-tunnel.service` | `/etc/systemd/system/` | 644 root | instead of the two above: the SSH tunnel to a gateway on a host of its own (ADR 0026) |

**A gateway host of its own** (the live account, ADR 0026): `gateway-host/` holds its
`config.ini.template` (`TradingMode=live`, to `/opt/trading-gateway/ibc/config.ini`, 600 tagent),
its `trading-xvfb.service` (with `-auth`), `trading-ibgateway.service` and `trading-totp.service`,
and `totp-watch.sh`, which types the second factor's code. `totp_key_from_qr.py` runs on the
development machine: it takes the authenticator's key out of a QR screenshot without printing it.

Both `config.ini.template` files are the real files with `IbLoginId` and `IbPassword` left empty.
They are filled in on the host and never come back here — `CLAUDE.md` constraint 3. The password
must stay in that file rather than in the unit's environment: `IBC`'s `ibcstart.sh` passes
`TWSUSERID`/`TWSPASSWORD` to the JVM as command-line arguments, where `ps` exposes them to every
user on the host.

The settings and secrets files are not here either: `config/settings.yaml` and `.env`, made on the
host from the examples in `config/` and `.env.example`, with every one of `paths` under
`/opt/trading-agent/data/`.
