# Runbook: running the agent on your own server

This guide sets the agent up from nothing on one Ubuntu 24.04 server. On that server, IBC logs
IB Gateway in to an Interactive Brokers **paper** account on a virtual display, and the agent's
three timed jobs run beside it. The agent reads the account and SEC filings, and writes a Google
Sheets dashboard and Telegram messages. **It never places an order.** No code path can do it
([ADR 0001](adr/0001-recommend-without-executing.md)), and the gateway's API is read-only. You place
every trade yourself.

This setup was proven on a real Ubuntu 24.04 server, with IB Gateway 10.50 (stable-standalone) and
IBC 3.24.2. Run the commands one at a time and read what each one prints.

- `<your-server>` is your server's address, and `<you>` is your own login on it.
- Every `sudo` is yours: the server asks for your password.
- `sudo -H -u tagent …` runs a command as `tagent`, the agent's own user, with its home directory.
  `tagent` cannot log in, so this is the only way to act as it.

What each part of the agent does: [ARCHITECTURE.md](../ARCHITECTURE.md). What its words mean (peak,
stop, Flag, scorecard): [CONTEXT.md](../CONTEXT.md).

## Before you start: the accounts

| Account | What it is for | Required? |
|---|---|---|
| IBKR, with a paper trading account | Everything the broker gives: positions and quotes for the hourly cycle, and prices for the daily collection and the monthly selection | Yes |
| An email address | The SEC receives it with every request (`sec.contact_email`) | Yes. Nothing starts while the settings still hold the example's address |
| Tiingo, free plan | Prices of companies that no longer trade, for the daily collection | Yes, unless you switch `sources.prices` off with a reason. With neither, that check fails every day |
| Google: a service account, its JSON key, and a spreadsheet shared with it | The dashboard | Yes, for the dashboard. Without them, each cycle stores what it read, writes no tab and ends with exit status 2 |
| Alpha Vantage, free plan | Earnings dates, and the candidates' earnings estimates | No. The earnings source stays off until the key is set |
| A Telegram bot and your chat id | Messages to your phone | No. Nothing is sent until both are set, and the runs work as before |
| Healthchecks.io | An alarm when a run does not report on time | No, and it works only with Telegram on. Nothing is reported until both of its keys are set |

### Interactive Brokers: the paper account

1. You need an IBKR account first: the paper account is made from it. In Client Portal, go to
   Settings → Account Configuration → Paper Trading Account. IBKR says the account can take up to
   24 hours to appear.
2. The paper account has its **own username and password**, separate from your live login. IBC logs
   in with them, so the password stored on the server reaches a sandbox and nothing else.
3. Note the paper account's id: `DU` followed by more characters. It goes into the server's `.env`.
4. The account opens with 1,000,000 USD and **no positions**. Place a few paper trades by hand
   before the first cycle, or the agent has nothing to read (§ Placing paper trades by hand).
5. **Leave real-time market-data sharing off.** IBKR shares live data with the paper session only
   while both sessions run on the same device, and here they never do: the gateway runs on the
   server and you trade from your browser. With sharing on, prices would vanish whenever you have
   the portal open. The agent uses IBKR's free delayed data, about 15 minutes late
   ([ADR 0010](adr/0010-use-delayed-market-data.md)).

### Google: the service account and the spreadsheet

1. Use a Google Cloud project with the Google Sheets API enabled: in the Cloud console, APIs &
   Services → Library → Google Sheets API → Enable. The agent needs no other API, Drive included.
2. In the Cloud console, go to IAM & Admin → Service accounts → Create. Name it `trading-agent` and
   give it **no roles**.
3. Open that account and go to Keys → Add key → JSON. The key file downloads. It goes onto the
   server in § The agent. Delete the downloaded copy after that.
4. Make an empty spreadsheet. Click Share, add the service account's email address as **Editor**,
   and untick "Notify people". Nobody else needs access to it.
5. The spreadsheet's id is the part of its address between `/d/` and `/edit`. It goes into the
   server's `.env` and never into git. The tabs come from § The spreadsheet.

### The SEC, Tiingo and Alpha Vantage

- **The SEC** asks every automated client to name a contact. Use an address you read.
- **Tiingo:** get a free key at tiingo.com. The settings' `prices.plan: starter` is the free plan:
  50 requests an hour, 1,000 a day, and 500 symbols a month. Set `power` only while you pay for
  Tiingo's paid plan. The settings refuse a limit above the plan's own.
- **Alpha Vantage:** a free key gives 25 requests a day. The collection's earnings calendar takes
  one, and the selection's estimates take at most 22 (`candidates.max_estimate_requests`).

You create the Telegram bot and the Healthchecks project later, in § Notifications and the watcher.

## The server

One small VPS with Ubuntu 24.04 runs everything: the virtual display, IB Gateway under IBC, and the
agent's three jobs.

### Size

The units cap their memory as follows:

| Unit | Memory cap | Extra swap allowed |
|---|---|---|
| Gateway | 1.5 GB | — |
| Daily collection | 1.5 GB | 512 MB |
| Monthly selection | 768 MB | 512 MB |
| Hourly cycle | 256 MB | 128 MB |

While the selection runs, it downloads about 3 GB into `data/tmp/`, so keep at least 4 GB of disk
free. The servers this was proven on have 4 cores and 8 GB of memory. `disclosures.db` grows over
the first collections, as they load the SEC's filings since 2013: check `df -h` after the first week.

The caps come from a shared host, and they are just as useful on a dedicated one. Swap is
recommended: at its cap, the collection or the selection then swaps its own memory instead of being
killed. Without swap it is killed at the cap. If `swapon --show` prints nothing, add 4 GB:

```
sudo fallocate -l 4G /swapfile
sudo chmod 600 /swapfile
sudo mkswap /swapfile
sudo swapon /swapfile
echo '/swapfile none swap sw,nofail 0 0' | sudo tee -a /etc/fstab
echo 'vm.swappiness=10' | sudo tee /etc/sysctl.d/99-trading-agent.conf
sudo sysctl --system
```

### Packages

```
sudo apt update
sudo apt install xvfb x11-utils unzip git make python3-venv
```

`xvfb` is the virtual display: IB Gateway is a Java desktop application with no headless mode, and
`x11-utils` lets you look at that display (`xdpyinfo`, `xwininfo`). IB Gateway brings its own Java,
so the server needs no system Java. `x11-apps` and `netpbm` are optional: with them you can take a
screenshot of the display (§ When the gateway is dead).

Check the Python version: `python3 --version` must report 3.11 or newer.

### The agent's user and its directory

Everything the agent owns lives under one directory, which is also its user's home:

```
sudo useradd --system --user-group --create-home --home-dir /opt/trading-agent --shell /usr/sbin/nologin tagent
sudo chmod 750 /opt/trading-agent
sudo passwd -S tagent
```

The last line must show `L`: `tagent` has no password and cannot log in.

Then make the agent's data and key directories:

```
sudo -H -u tagent mkdir -m 700 /opt/trading-agent/data /opt/trading-agent/data/ibc-logs /opt/trading-agent/keys
```

When everything is installed, the directory looks like this:

```
/opt/trading-agent/          tagent:tagent, mode 750; also tagent's home directory
├── ibgateway/
│   └── 1050/                IB Gateway 10.50 with its own Java; IBC needs the version level
├── Jts/                     the gateway's jts.ini and launcher.log, written on its first start
├── ibc/                     IBC; config.ini holds the paper password, mode 600
├── keys/                    the Google service account's key, mode 600
├── app/                     the code: a git clone, its .venv, and beside them (gitignored)
│                            config/settings.yaml and .env, mode 600
└── data/                    the only directory the agent's units may write
    ├── state.db             positions, peaks, runs (the hourly cycle)
    ├── disclosures.db       filings, prices, checks, verdicts, the line; it cannot be rebuilt
    ├── candidates.db        the monthly selections and their findings
    ├── notifications.db     the outbox, and what was delivered
    ├── tmp/                 the SEC's bulk files while a selection runs, about 3 GB, then empty
    ├── logs/                the agent's own logs, one per process
    └── ibc-logs/            IBC's own log
```

Because `/opt/trading-agent` is `tagent`'s home, the gateway's installer also leaves `.install4j`,
`.java`, `.config`, `.gnome`, `.local` and `.cache` there. That is normal.

Keep your own login out of the `tagent` group. Then nothing else running as you can read the
gateway's password.

### Firewall and SSH

**The gateway listens on `*:4002`, on every interface, not just `127.0.0.1`.** That is the
gateway's own default, and IBC cannot change it. The firewall is what keeps 4002 closed from
outside. Behind it, `AcceptIncomingConnectionAction=reject` turns away any client that is not local,
and `ReadOnlyApi=yes` limits what a local client can do.

- **Firewall:** use `ufw` and deny all incoming connections by default. Allow only SSH; the agent
  needs no inbound port.

  ```
  sudo ufw default deny incoming
  sudo ufw default allow outgoing
  sudo ufw allow OpenSSH
  sudo ufw enable
  ```

  Check it with `sudo ufw status`. Trust `ufw status`, never `systemctl is-active ufw`: that unit only
  applies saved rules at boot, and it shows `active` while the firewall is off.
- **SSH:** log in by key only, with root login off. Put these two lines in
  `/etc/ssh/sshd_config.d/01-hardening.conf`:

  ```
  PermitRootLogin no
  PasswordAuthentication no
  ```

  **The `01-` prefix matters.** sshd uses the *first* value it reads for each keyword, and
  `50-cloud-init.conf` sets `PasswordAuthentication yes`. A file named `99-…` is read later, and its
  value is ignored. Check the values in force with:

  ```
  sudo sshd -T | grep -E 'permitrootlogin|passwordauthentication'
  ```

  Before you turn passwords off, make sure you can log in with your key. Then apply the change, and
  keep your current session open until a new login with the key works:

  ```
  sudo systemctl reload ssh
  ```
- **fail2ban** is optional. With passwords off it mostly makes the journal quieter.

After the gateway's first login (below), check from your own computer that 4002 is closed:

```
nc -z -w3 <your-server> 4002
```

It must fail.

### Get the code

```
sudo -H -u tagent git -C /opt/trading-agent clone <repository-url> app
```

`<repository-url>` is the HTTPS address on the repository's GitHub page (Code → HTTPS). The clone
follows its `main` branch; § Updating the code moves it on.

The gateway's and the agent's unit files and IBC's configuration template are now on the server,
under `/opt/trading-agent/app/deploy/`. This guide installs each one where it goes;
[deploy/README.md](../deploy/README.md) has the same rule for modes and owners.

## IB Gateway and IBC

IB Gateway is IBKR's API server, and it has only a desktop window. IBC types the login into that
window, answers its dialogs and restarts it on schedule. Both run as `tagent` on a virtual display.

### Install IB Gateway

Use the **stable-standalone** build, `ibgateway-stable-standalone-linux-x64.sh`. The `latest`
channel is a weekly build whose dialogs can change under IBC, and IBC does not work with the
auto-updating gateway. The standalone installer carries its own Java.

First see which version IBKR serves now:

```
curl -s https://download2.interactivebrokers.com/installers/ibgateway/stable-standalone/version.json
```

It prints `ibgatewaystable_callback({"buildVersion":"10.50.1k",…})`. The version is the first two
numbers without the dot: `1050` for 10.50. Then download the installer, and check that the whole
file arrived (the two numbers must be equal):

```
curl -fL -o /tmp/ibgateway-stable-standalone-linux-x64.sh https://download2.interactivebrokers.com/installers/ibgateway/stable-standalone/ibgateway-stable-standalone-linux-x64.sh
curl -sI https://download2.interactivebrokers.com/installers/ibgateway/stable-standalone/ibgateway-stable-standalone-linux-x64.sh | grep -i content-length
stat -c %s /tmp/ibgateway-stable-standalone-linux-x64.sh
```

Install it **as `tagent`, not as root**. Then every file gets the right owner, and the installer's
own files go into `tagent`'s home instead of `/root`:

```
sudo -H -u tagent sh /tmp/ibgateway-stable-standalone-linux-x64.sh -q -dir /opt/trading-agent/ibgateway/1050
```

`-q` is the unattended mode and needs no display. The installer ends with
`cd: can't cd to /home/<you>`. That is harmless: `Finishing installation ...` has already printed.

**The version directory is required.** IBC looks for the gateway only under
`ibgateway/<version>/`, here `1050` for 10.50. IBKR offers only the current stable installer, so
you may get a newer version: name the directory after the version you install, and use the same
number for `TWS_MAJOR_VRSN` below. The commands here use `1050`.
Never move an installed gateway: the installer writes absolute paths into its files. Install it
again instead. A newer version installs beside the old one, as `ibgateway/<new version>`.

**Optional, on a small server:** the installer's `ibgateway.vmoptions` sets
`-XX:ParallelGCThreads=20`, which is a desktop default. On a 4-core server, lower it to 4 and
`ConcGCThreads` from 5 to 1:

```
SUDO_EDITOR=nano sudoedit /opt/trading-agent/ibgateway/1050/ibgateway.vmoptions
```

Leave the heap cap, `-Xmx768m`, as it is. A reinstall brings back the installer's values.

### Check that it starts

Start the display and the gateway once as temporary units, which are gone after a reboot. This also
writes the gateway's settings directory, `/opt/trading-agent/Jts/`.

```
sudo systemd-run --unit=xvfb99 --uid=tagent --gid=tagent \
  /usr/bin/Xvfb :99 -screen 0 1280x1024x24 -nolisten tcp
sudo systemd-run --unit=ibgw-probe --uid=tagent --gid=tagent \
  --setenv=DISPLAY=:99 --setenv=HOME=/opt/trading-agent /opt/trading-agent/ibgateway/1050/ibgateway
```

The display `:99` has no access control (no `-auth`), so you can query it without `sudo`:

```
DISPLAY=:99 xdpyinfo | head
DISPLAY=:99 xwininfo -root -tree
```

The login window appears about three seconds after the start, as `IBKR Gateway`. Nothing listens
on 4002 yet: the API port exists only after a login.

Stop both units, then clear the failed state. The gateway exits with an error when its display goes
away, so it is left marked failed:

```
sudo systemctl stop ibgw-probe xvfb99
sudo systemctl reset-failed
```

### Install IBC

IBC is a release zip from [IBC's GitHub releases](https://github.com/IbcAlpha/IBC/releases).
Unzip it as `tagent` into a directory only `tagent` can read, because `config.ini` will hold the
paper password:

```
curl -fL -o /tmp/IBCLinux-3.24.2.zip https://github.com/IbcAlpha/IBC/releases/download/3.24.2/IBCLinux-3.24.2.zip
sudo -H -u tagent mkdir -m 700 /opt/trading-agent/ibc
sudo -H -u tagent unzip -q /tmp/IBCLinux-3.24.2.zip -d /opt/trading-agent/ibc
sudo -H -u tagent sh -c 'chmod u+x /opt/trading-agent/ibc/*.sh /opt/trading-agent/ibc/scripts/*.sh'
rm /tmp/IBCLinux-3.24.2.zip
```

The zip's files arrive without the execute bit, and `gatewaystart.sh` refuses to run without it
("no execute permission for scripts"). The `chmod` runs inside `sh -c` as `tagent`, so the `*`
expands in a directory only `tagent` can list.

IBC finds the gateway's version from the install path; it does not ask the gateway. If a login
fails on a dialog IBC does not recognise, a newer IBC release is the first thing to try.

### `gatewaystart.sh`: six lines

```
SUDO_EDITOR=nano sudoedit /opt/trading-agent/ibc/gatewaystart.sh
```

Change these six variables from their shipped values:

```
TWS_MAJOR_VRSN=1050
IBC_INI=/opt/trading-agent/ibc/config.ini
IBC_PATH=/opt/trading-agent/ibc
TWS_PATH=/opt/trading-agent
TWS_SETTINGS_PATH=/opt/trading-agent/Jts
LOG_PATH=/opt/trading-agent/data/ibc-logs
```

Leave these empty:

- `TRADING_MODE`: `TradingMode=paper` is set in `config.ini`, and one place is enough.
- `JAVA_PATH`: IBC finds the gateway's own Java by itself.
- `TWSUSERID` and `TWSPASSWORD`: see the next section.

### `config.ini`, and why the password lives there

```
sudo install -o tagent -g tagent -m 600 /opt/trading-agent/app/deploy/ibc/config.ini.template /opt/trading-agent/ibc/config.ini
SUDO_EDITOR=nano sudoedit /opt/trading-agent/ibc/config.ini
```

Fill in `IbLoginId` and `IbPassword` with the paper account's username and password: the ones you
would use after choosing "Paper Trading" on the gateway's login screen. Change nothing else.
`sudoedit` keeps the file's owner and mode, `tagent` and `600`.

**The password must be in this file, not in `gatewaystart.sh` or the unit's environment.** IBC's
`scripts/ibcstart.sh` passes `TWSUSERID` and `TWSPASSWORD` to Java as command-line arguments, and
any user on the server can read those with `ps`. (IBC's `hidden_credentials` hides them only in the
log.) In `config.ini` at mode 600, only `tagent` and root can read the password. It is stored in
plain text, because IBC supports nothing else, and root reads everything. That is why the stored
login should be the paper account's own: it reaches a sandbox and nothing else.

The settings in [`config.ini.template`](../deploy/ibc/config.ini.template):

| Setting | Why |
|---|---|
| `TradingMode=paper` | Selects Paper Trading on the login screen, at every login |
| `ReadOnlyApi=yes` | **The barrier that holds.** No API client can place, change or cancel an order. IBC sets it again at every start, so unticking it in the gateway would last only until the next restart |
| `ReadOnlyLogin=yes` | Does nothing on paper: the paper login has no second factor for it to skip, so the session itself is *not* read-only. `ReadOnlyApi` is what holds. Kept because it costs nothing |
| `ExistingSessionDetectedAction=secondary` | IBKR allows one session per username. If you log in elsewhere as the same user, the gateway steps aside instead of logging you out |
| `AcceptIncomingConnectionAction=reject` | `127.0.0.1` is always allowed without a dialog, and the agent runs on the same server. Everything else is turned away |
| `CommandServerPort=0` | IBC accepts no commands over a socket |
| `AcceptNonBrokerageAccountWarning=yes`, `DismissPasswordExpiryWarning=yes`, `DismissNSEComplianceNotice=yes` | Dialogs that would otherwise wait for a human. The first one appears right after every paper login |
| `AutoRestartTime=11:45 PM` | Each day at this time the gateway restarts itself, reusing the session with no password. Left unset, a fresh gateway **logs off for good** at 11:45 PM instead. 12-hour format with AM/PM and one space: IBC ignores `23:45` with an error in its log, and the gateway then logs off every night |
| `ColdRestartTime=12:00` | Every Sunday at this time IBC closes the gateway and logs in again with the password. IBKR requires a full login once a week, after 01:00 New York time on Sunday, and the daily restart does not count. 24-hour format: a bad value stops IBC before it logs in |

**Both times are in the server's own time zone** (`timedatectl` shows it). The template's values
were chosen for a server on Europe/Berlin time: 23:45 there is 17:45 New York time, after the close,
and Sunday 12:00 there is 06:00 New York time. If your server uses another zone, pick times that
fall in the same way: the daily restart after the US close and before the next open, and the weekly
login on Sunday after 01:00 New York time.

The `Bypass*` settings and `AllowBlindTrading` concern orders. They stay at IBC's defaults, because
the agent has no order path for them to bypass.

### The units, and the first login

[`trading-xvfb.service`](../deploy/systemd/trading-xvfb.service) runs the display `:99`, and
[`trading-ibgateway.service`](../deploy/systemd/trading-ibgateway.service) runs
`gatewaystart.sh -inline` on it. Each line that is not obvious has its reason in a comment in the
unit file. Install them:

```
sudo install -m 644 -t /etc/systemd/system/ /opt/trading-agent/app/deploy/systemd/trading-{xvfb,ibgateway}.service
sudo systemctl daemon-reload
```

**Start the gateway once without automatic restarts first.** The unit restarts the gateway a
minute after every exit. With a wrong password, that would retry the login every minute, and IBKR
locks the account after repeated rejected logins. The override below lives under `/run`, so a
reboot removes it even if you forget step 6.

1. `sudo mkdir -p /run/systemd/system/trading-ibgateway.service.d`
2. `printf '[Service]\nRestart=no\n' | sudo tee /run/systemd/system/trading-ibgateway.service.d/once.conf`
   prints the two lines back.
3. `sudo systemctl daemon-reload`
4. `sudo systemctl restart trading-ibgateway`. This starts the display too.
5. After about 30 seconds, read IBC's log and check the port:

   ```
   sudo sh -c 'tail -n 80 /opt/trading-agent/data/ibc-logs/*'
   ss -ltn | grep 4002
   ```

   A good first login shows this sequence: `Setting Trading mode = paper` → `Login attempt: 1` →
   `Click button: Paper Log In` → `Login has completed`. You should also see:
   - IBC accepting a `Warning` about the paper account (`I understand and accept`);
   - `Read-Only API checkbox is already set to: true`;
   - `CommandServer is not started because the port is not configured`;
   - `Auto restart time set to 11:45 PM`;
   - `Gateway will be cold restarted at <date> 12:00`.

   `ss` shows one `LISTEN` line.

   **If `Login attempt: 2` or a rejected-credentials dialog appears instead, stop at once:**
   `sudo systemctl stop trading-ibgateway`. A manual stop is final: nothing starts the unit again
   until you do. Fix the password in `config.ini`, then repeat from step 4.
6. `sudo rm /run/systemd/system/trading-ibgateway.service.d/once.conf`
7. `sudo systemctl daemon-reload`. Automatic restarts are back on.
8. `sudo systemctl enable trading-xvfb trading-ibgateway`. From now on, both start at boot.

Repeat steps 1–7 whenever the password or the login part of `config.ini` changes. Use `restart` in
step 4, not `start`: on a gateway that is already running, `start` does nothing, and the new
password would first be tried at the Sunday login, with automatic restarts back on.

The log's file name is `ibc-3.24.2_GATEWAY-1050_<Weekday>.txt`. The `sh -c` in the log command is
needed: in `sudo tail /opt/trading-agent/…/*`, your own shell expands the `*` before `sudo` runs.
Your login cannot see into `/opt/trading-agent`, so the pattern matches nothing. Inside `sh -c '…'`,
root expands it. The same goes for any glob under `/opt/trading-agent`.

Three lines in the units were learned the hard way:

- **`-inline`.** Without it, `gatewaystart.sh` tries to start IBC in an `xterm` (not installed),
  exits 0, and systemd reports success while nothing runs. The tell is an empty
  `data/ibc-logs/`: IBC writes `README.txt` there before anything else.
- **`Restart=always`, not `on-failure`.** IBC exits 0 when the gateway shuts down without leaving an
  `autorestart` file, and `on-failure` would treat that as a deliberate stop. The daily and weekly
  restarts happen inside IBC's script, so systemd never sees them: `MainPID` and `NRestarts` stay
  the same across both.
- **`BindsTo=` the display, and `RestartMode=direct` on the display.** The gateway exits the moment
  its display goes away. With `direct`, a crashed Xvfb is back in 5 seconds and the gateway restarts
  with it (tested: 4002 answered 25 seconds after the kill). This needs systemd 254 or later.

### A healthy gateway

```
systemctl status trading-ibgateway                 # no sudo needed for the state
ss -ltn | grep 4002                                # one LISTEN line
DISPLAY=:99 xwininfo -root -children               # one viewable "IBKR Gateway"
```

Some things look odd but are normal:

- `Pending Tasks` and `Login Messages` stay listed by `xwininfo` as `IsUnMapped`: closed, but their
  X windows are not destroyed. Check a window's map state before deciding a dialog is stuck:
  `DISPLAY=:99 xwininfo -id <id> | grep 'Map State'`.
- The gateway writes `hostPort=…:4001` into `jts.ini`. That is IBKR's own server, contacted
  outbound. It is not the local live-trading API port.
- `jts.ini` may say `tradingMode=l` (live), left from the first start without IBC. It does not
  matter: IBC selects paper at every login, and the paper credentials cannot log in to live.
- `launcher.log` says `os architecture = 32` two lines above `sun.arch.data.model = 64`. The second
  is true. The first is a cosmetic bug in the gateway's logging.
- A gateway nobody has logged into repeats `WARN instance of control is not created yet` in
  `launcher.log` every five minutes. That is idle, not a deadlock.

## The agent

### The Python environment

```
sudo -H -u tagent python3 -m venv /opt/trading-agent/app/.venv
sudo -H -u tagent /opt/trading-agent/app/.venv/bin/pip install -q -e /opt/trading-agent/app
```

The second command takes about a minute. **The `-e` is required.** The code finds
`config/settings.yaml` and `.env` next to its own source files, which only an editable install
leaves in the clone. It also means the code that runs is always the checked-out version. (`make
install` is for a development machine: it also installs the test and lint tools.)

### Secrets: `.env`

```
sudo install -o tagent -g tagent -m 600 /opt/trading-agent/app/.env.example /opt/trading-agent/app/.env
SUDO_EDITOR=nano sudoedit /opt/trading-agent/app/.env
```

| Line | Value |
|---|---|
| `IBKR_ACCOUNT_ID` | The paper account's id, `DU…`. The example's `DU1234567` is refused |
| `IBKR_GATEWAY_HOST`, `IBKR_GATEWAY_PORT` | `127.0.0.1` and `4002`, as in the example. The settings refuse a paper account on the live port, 4001 |
| `IBKR_CLIENT_ID`, `IBKR_COLLECTION_CLIENT_ID`, `IBKR_SELECTION_CLIENT_ID` | Keep 42, 43, 44. The three jobs may run at the same time, and two clients with one id push each other off the gateway, so the settings refuse equal ids |
| `TIINGO_API_KEY` | Your Tiingo key |
| `ALPHAVANTAGE_API_KEY` | Your Alpha Vantage key, or empty |
| `GOOGLE_SERVICE_ACCOUNT_JSON_PATH` | `/opt/trading-agent/keys/sheets-sa.json` |
| `SHEETS_SPREADSHEET_ID` | The spreadsheet's id |
| `TELEGRAM_*`, `HEALTHCHECKS_*` | Leave them empty for now: § Notifications and the watcher |
| `LOG_LEVEL` | `INFO`. `DEBUG` adds the HTTP library's line for every request |

### Settings: `config/settings.yaml`

```
sudo install -o tagent -g tagent -m 600 /opt/trading-agent/app/config/settings.yaml.example /opt/trading-agent/app/config/settings.yaml
SUDO_EDITOR=nano sudoedit /opt/trading-agent/app/config/settings.yaml
```

Change two things:

1. `sec.contact_email`: your address.
2. **Every one of `paths` under `/opt/trading-agent/data/`:**

   ```yaml
   paths:
     state_db: "/opt/trading-agent/data/state.db"
     disclosures_db: "/opt/trading-agent/data/disclosures.db"
     candidates_db: "/opt/trading-agent/data/candidates.db"
     notifications_db: "/opt/trading-agent/data/notifications.db"
     logs_dir: "/opt/trading-agent/data/logs"
   ```

   A relative path resolves inside the clone, `/opt/trading-agent/app/`. The units let the agent
   write only `/opt/trading-agent/data`, so a path anywhere else fails the first run with
   `Read-only file system`.

`sheets:` holds the dashboard's tab ids. You set them in § The spreadsheet; until they are set, the
cycle cannot write its tabs. Everything else can keep the example's values:

- `trailing.default_pct` is the stop's trailing percent for a stock that has none of its own.
- `candidates:` holds the monthly selection's thresholds.
- `notify:` holds the watcher's check names.

The example's comments say what each key does and what range the settings accept.
[`settings.yaml.example`](../config/settings.yaml.example) is the full list.

### The Google key

Copy the JSON key file to your home directory on the server as `sa.json`, readable only by you.
Then:

```
sudo install -o tagent -g tagent -m 600 /home/<you>/sa.json /opt/trading-agent/keys/sheets-sa.json
rm /home/<you>/sa.json
```

The hourly cycle is the only job that can open `keys/`. The collection's and the selection's units
cannot.

### Check the settings

```
sudo -H -u tagent make -C /opt/trading-agent/app settings-check
```

This prints what the agent will run with: the dashboard's tab ids, the price source's plan, the
selection's thresholds and `selection client id: 44`, whether notifications and reports are on and
why, the key's path, and `spreadsheet id set: True`. It never shows a secret. An error names the
line that is wrong.

### The pass/fail line

The scorecard judges whether insiders' opportunistic purchases beat their routine ones by more than
a line you set in advance, in percent over 30 days
([ADR 0014](adr/0014-record-the-line-by-command-and-version-the-method-in-code.md)). Record it
**before the first collection**: no verdict is shown before a line exists. Each record keeps its
date, and only a newer record replaces it.

```
sudo -H -u tagent make -C /opt/trading-agent/app set-line LINE=0.25
```

`LINE=0.25` means +0.25%. The command shows the line and waits for you to type `yes`.

## The spreadsheet

One command lays out every tab in the empty spreadsheet you shared with the service account. It
makes the eight tabs the agent writes: Positions, Calendar, Scorecard, Log, Candidates, Findings,
Sold, and Progress with its two charts. It also makes your own two, Mine and Rules. It sets the
spreadsheet's time zone to Kyiv, the zone the agent writes its times in. Run it once, on the server,
as `tagent`, because only `tagent` can read the key:

```
sudo -H -u tagent /opt/trading-agent/app/.venv/bin/python -I /opt/trading-agent/app/scripts/proofs/sheets_template.py build <spreadsheet-id> /opt/trading-agent/keys/sheets-sa.json
```

**It replaces every tab of that spreadsheet**, so run it only on the new, empty one. It refuses a
spreadsheet whose `Mine` tab already holds anything of yours. It ends by printing the ten tab ids:

```
Put these under `sheets:` in config/settings.yaml:
  positions_tab_id: 101
  mine_tab_id: 106
  …
  progress_tab_id: 111
```

Copy those lines into `config/settings.yaml` over the example's `null`s
(`SUDO_EDITOR=nano sudoedit /opt/trading-agent/app/config/settings.yaml`). Then check with
`make settings-check` again (§ Check the settings).

Your two tabs, which the agent reads and never writes:

- **Mine:** one row per stock you hold, if you want more than the default. `Trail %` is that stock's
  own trailing percent, a plain number: `12` for 12%, never `12%`. A stock without a row uses
  `trailing.default_pct`. `Sold at` is for a sale the broker's record did not show: its price, or
  `no` to stop watching it. `Avg Cost` and `Note` are yours alone; the agent does not read them.
- **Rules:** your two portfolio limits for the Candidates tab: the most one company, and the most
  one industry, may be of your holdings, as plain numbers. Empty means no limit.

Each agent tab has a header row with a note: do not insert, move or rename its columns, and do not
insert rows inside its table. The agent checks the header before every write and stops writing that
tab, saying why on the Log tab, until it is put back.

## The timers

Three jobs, each a `oneshot` service started by its timer. Each runs as `tagent` from
`/opt/trading-agent/app`, may write only `/opt/trading-agent/data`, and has its own time and memory
limits. None of them waits for the gateway: a run whose gateway is down records the broker as
failed and goes on with what it can do.

| Job | Timer | What it does | Limit |
|---|---|---|---|
| Hourly cycle, `trading-cycle` | [09:45, 10:45 … 15:45 and 16:15 New York time, Monday to Friday](../deploy/systemd/trading-cycle.timer). A cycle missed while the server was down is skipped | Reads the positions and a delayed quote for each. Keeps each holding's peak and recommended stop. Writes the dashboard and queues messages. The day's last cycle also sends the day summary | 10 minutes, 256 MB |
| Daily collection, `trading-collect` | [03:30 Europe/Berlin, daily](../deploy/systemd/trading-collect.timer) (21:30 New York the evening before, in most weeks). A day missed while the server was down runs at the next boot | Reads new SEC insider filings, and prices from the broker and Tiingo. Reads earnings dates from Alpha Vantage. Scores the signals against the line | 20 hours, 1.5 GB + 512 MB swap |
| Monthly selection, `trading-select` | [09:00 Europe/Berlin, daily](../deploy/systemd/trading-select.timer). A missed day runs at the next boot | On the month's first Saturday (or one of the six days after a failed one), it picks the month's candidates and needs about 3 GB in `data/tmp/`. On other days it watches the current candidates' new filings for warning signs | 2 hours, 768 MB + 512 MB swap |

The timers name their time zones, so the server's own zone does not move them. **Do not change
their times.** The code holds the same times, to set the watcher's deadlines and to choose the
selection's day.

**Never run `make run`, `make collect` or `make select` on the server.** They are for a development
machine. On the server they would run outside the units' limits and could run beside a job the
timer started: two writers on one file, and two broker clients with one id. Start a job by hand with
`systemctl start` instead. The units run the Python module itself, not `make`, because `make`
turns every failure into exit 2. The journal needs to show the job's own exit code: 1 means the job
failed and was recorded, 3 means it crashed.

### Install the units

```
sudo install -m 644 -t /etc/systemd/system/ /opt/trading-agent/app/deploy/systemd/trading-collect.{service,timer}
sudo install -m 644 -t /etc/systemd/system/ /opt/trading-agent/app/deploy/systemd/trading-cycle.{service,timer}
sudo install -m 644 -t /etc/systemd/system/ /opt/trading-agent/app/deploy/systemd/trading-select.{service,timer}
sudo systemctl daemon-reload
sudo systemd-analyze verify /etc/systemd/system/trading-{collect,cycle,select}.{service,timer}
```

`systemd-analyze verify` prints nothing when every unit is sound. It needs `sudo`: it checks that each
unit's program can be run, and your login cannot see into `/opt/trading-agent`.

### The collection: the first one by hand

The first collection loads the SEC's insider filings from 2013 and **runs for hours**. Start it by
hand; the command returns at once:

```
sudo systemctl start --no-block trading-collect
```

Watch it without `sudo`:

```
systemctl show trading-collect -p ActiveState,MemoryCurrent,MemoryPeak,MemorySwapPeak,ExecMainStatus
```

The scorecard's verdict covers the whole history only after the first few collections, which fetch
20,000 filings' acceptance times each.

Enable the timer **only after the first collection has finished**: `ActiveState=inactive`, and
`ExecMainStatus` 0, or 1 if a source failed. If a collection is still running when the timer
fires, that day's start does nothing, and `Persistent=true` does not repeat it.

```
sudo systemctl enable --now trading-collect.timer
systemctl list-timers trading-collect.timer
```

### The cycle

Place a few paper trades first (§ Placing paper trades by hand), and fill in § The spreadsheet.
Then run one cycle by hand. It returns within a minute:

```
sudo systemctl start trading-cycle
systemctl show trading-cycle -p Result,ExecMainStatus
```

A good cycle shows `Result=success` and `ExecMainStatus=0`, and on the dashboard every tab's first
line reads "Written …". Then enable the timer:

```
sudo systemctl enable --now trading-cycle.timer
systemctl list-timers trading-cycle.timer
```

### The selection

The selection needs at least 4 GB of disk available while it runs:

```
df -h /opt
sudo systemctl enable --now trading-select.timer
systemctl list-timers trading-select.timer
```

Until the month's first Saturday, each daily run is the watch, with nothing to watch yet. The
journal shows `selection_not_due` and `selection_watch`, and the exit status is 0. The first
selection is the 09:00 Europe/Berlin run on the month's first Saturday. On that Saturday you can
also start it earlier by hand; the command returns at once:

```
sudo systemctl start --no-block trading-select
systemctl show trading-select -p ActiveState,MemoryCurrent,MemoryPeak,MemorySwapPeak,ExecMainStatus
```

## Notifications and the watcher

Each run ends by telling you what changed, in Telegram. With the watcher on, it also reports to
Healthchecks.io that it ran. This is outbound only: the agent sends to one chat and reads nothing
from it, so nothing you type to the bot ever reaches the agent.

**What reaches your phone:**

- a Flag that changed, or a holding that is new or gone;
- a refused price or a refused value on the dashboard, or your own percent applied;
- earnings two trading days ahead;
- a run that failed, and the first one back;
- the month's selection;
- after each weekday's last cycle, the day summary. On a quiet day, that is the only message.

**A notification never fails a run.** A send that fails leaves its messages for the next run.

### The bot

1. In Telegram, message @BotFather and send `/newbot`. Give a name, then a username ending in `bot`.
   BotFather answers with the token, a line of the form `123456789:AA…`.
2. Open your new bot, press **Start**, and send it one message. A bot cannot write to a chat nobody
   started: without this, every send is refused with 403.
3. Find your chat id. On your own computer, not the server, ask Telegram for the messages the bot
   holds, with the token in place of `<token>`:

   ```
   curl -s "https://api.telegram.org/bot<token>/getUpdates" | python3 -m json.tool | grep -A2 '"chat"'
   ```

   The number after `"id":` under `"chat"` is your chat id, a positive number for a private chat.
   If it prints nothing, send the bot another message and ask again.
4. Put both into `.env`, as `TELEGRAM_BOT_TOKEN=…` and `TELEGRAM_CHAT_ID=…`:

   ```
   SUDO_EDITOR=nano sudoedit /opt/trading-agent/app/.env
   ```

### The watcher (optional)

Healthchecks.io alarms when a run has not reported by its deadline: the server is down, a timer is
off, a run hung or crashed, or the chat refused the run's messages. The alarm comes from
@HealthchecksBot, never from your own bot.

1. At healthchecks.io, make a project named `trading-agent`. In it, make three checks named
   exactly `trading-cycle`, `trading-collect` and `trading-select`. The runs find their checks by
   these names (`notify.checks` in the settings). A check that has never been pinged never alarms.
2. In the project's Integrations, add Telegram and follow the steps it shows, through
   @HealthchecksBot. Then turn Telegram on for each of the three checks.
3. In the project's Settings → API Access, create the **ping key**, and an **API key that is not
   read-only**. The runs set each check's deadline through the API key.
4. Put both keys into `.env` as `HEALTHCHECKS_PING_KEY=…` and `HEALTHCHECKS_API_KEY=…`.

Each run sets its next deadline as it reports: the next scheduled start, plus the run's usual time,
plus a grace period. For a cycle that is 5 + 75 minutes; for the collection and the selection,
2 hours + 15 minutes. A collection that runs longer than that, such as the first backfill, shows as
down while it still runs. It comes back up when it reports.

Healthchecks deletes an account after a year without a login. It emails you 30 days before. Log in
once a year.

### Switch them on

1. Check the settings:

   ```
   sudo -H -u tagent make -C /opt/trading-agent/app settings-check
   ```

   You should see `notifications: enabled=True reason=None`, and with the watcher also
   `reports: enabled=True reason=None`. `enabled=False` names the line that is missing or blank.
   An error naming `telegram_chat_id` means a mistyped chat id.
2. Between two of the timer's cycles, run one by hand: `sudo systemctl start trading-cycle`. Your
   phone gets a "Notifications start" message with each holding and its stop. Each holding already
   on `WATCH` or `STOP TRIGGERED` gets a message of its own. At the watcher, `trading-cycle` turns
   green.
3. Read the journal:

   ```
   sudo journalctl -u trading-cycle --since '-10 min' -o cat | grep -E 'notification|run_reported|run_not_reported|deadline_not_set|reports_off'
   ```

   You should see a `notification_sent` line for each message and one `run_reported` line with the
   deadline. `deadline_not_set` means the ping arrived but the deadline did not. Most often the API
   key is read-only or belongs to another project. Until it is fixed, the check keeps Healthchecks'
   defaults, a period of 1 day and a grace of 1 hour, so an alarm would come a day late.

The collection and the selection report from their next runs. Until then their checks stay grey,
which never alarms.

**To test the alarm:** right after a cycle has reported (not the day's last), run
`sudo systemctl stop trading-cycle.timer`. Leave it off until @HealthchecksBot sends **down**, about
80 minutes after the next cycle's start. If you start it again sooner, the following cycle reports
in time and no alarm comes. Then run `sudo systemctl start trading-cycle.timer`; the next cycle
reports, and **up** follows.

**If you also run the agent on a development machine** with the same bot and the watcher's keys,
give that machine's `config/settings.yaml` this line:

```yaml
notify: {mark: "DEV", checks: {cycle: null, collection: null, selection: null}}
```

The mark starts every message it sends. The null checks stop it from ever reporting: otherwise it
would report to the server's checks and move their deadlines, hiding a server that has gone quiet.

## Operating it

### At a glance

These need no `sudo`:

```
systemctl list-timers 'trading-*'                  # each job's last and next run
systemctl show trading-cycle -p Result,ExecMainStatus,ExecMainExitTimestamp
systemctl show trading-collect -p Result,ExecMainStatus,ExecMainExitTimestamp
systemctl show trading-select -p Result,ExecMainStatus,MemoryPeak,MemorySwapPeak
systemctl show trading-ibgateway -p ActiveState,Result,NRestarts,ExecMainStatus
ss -ltn | grep 4002
```

These need `sudo`:

```
sudo -H -u tagent make -C /opt/trading-agent/app scorecard        # the latest verdicts, each source's last check
sudo -H -u tagent git -C /opt/trading-agent/app log -1 --format='%h %cs %s'   # which version runs
```

The dashboard tells you most of this too. Every tab's first line says when it was written and when
the next write is due. A time in the past means a cycle that did not run. The Log tab, newest first,
lists every cycle, collection and selection, every refused price or value, every changed percent,
and every repair.

### Logs

- **The journal**, one per unit:

  ```
  sudo journalctl -u trading-cycle --since today -o cat | grep -E 'cycle_|tab_not|mine_|run_|fatal'
  sudo journalctl -u trading-collect --since today --no-pager | tail -n 40
  sudo journalctl -u trading-select --since today -o cat | grep -E 'selection_|candidate_|fatal'
  ```

- **The agent's own logs**, JSON lines, one file per process in `paths.logs_dir`:
  `/opt/trading-agent/data/logs/cycle.log`, `collect.log`, `select.log`, `earnings.log`,
  `repair.log`, `set-line.log`, `scorecard.log`, `backup.log`, `unblock.log`, `rekey.log` and
  `statement.log`. Each keeps 10 MB × 5 files.
  Read them with `sudo`. Every event name is listed in
  [contracts/log-events.md](contracts/log-events.md).
- **IBC's log:** `sudo sh -c 'tail -n 80 /opt/trading-agent/data/ibc-logs/*'`. IBC writes it to its
  own file, not to the journal.
- **The gateway's log:** `/opt/trading-agent/Jts/launcher.log`.

A collection shows its progress in its log as it goes:

- `insider_day_collected` for each day of the SEC's index;
- a line per stock for the broker and the free price source;
- a `requests_sent` line every thousand requests to one source;
- `fetch_retried` for a request retried after a failure that may pass. Many of these make a slow
  collection, not a failed one.

### Placing paper trades by hand

The gateway and you cannot be logged in as the same paper user at the same time. If you log in
while the gateway runs, the gateway steps aside (`ExistingSessionDetectedAction=secondary`). It
then tries a full login about once a minute until your session ends. Do it in this order:

1. `sudo systemctl stop trading-ibgateway`
2. Log in to the paper account in Client Portal and place your trades.
3. **Log out.** Closing the tab is not enough.
4. `sudo systemctl start trading-ibgateway`

Stopping and starting the gateway does not lose the Sunday login: IBC schedules the next one at
every start.

If you sell a stock and buy it back between two cycles, the agent keeps the old position's peak.
See § The dashboard says `STOP TRIGGERED`.

### Backups

```
sudo -H -u tagent make -C /opt/trading-agent/app backup DB=disclosures TAG=<label>
```

`DB` is `state`, `disclosures`, `candidates` or `notifications`. The copy is
`<file>.before-<label>.db`, beside the file, and its `database_saved` line shows both sizes, which
must be equal. The command is refused for a file that does not exist yet (`state.db` before the
first cycle, `candidates.db` before the first selection). It also refuses to overwrite a copy that
already has that label. It uses SQLite's own copy, not `cp`: after a run that was killed mid-write,
only SQLite undoes the half-written pages, from the journal beside the file. `make restore` with the
same `DB` and `TAG` puts a copy back (§ Updating the code).

These copies sit on the same disk. **`disclosures.db` cannot be rebuilt**: the first collection
spent hours building it. Copy it off the server yourself, now and then.

### Updating the code

Update between runs, never during one. Once the watcher is on, do it right after a cycle and finish
before the next, and never across the day's last cycle (16:15 New York time). Otherwise the watcher
alarms.

1. `sudo systemctl stop trading-cycle.timer trading-collect.timer trading-select.timer`. Then run
   `systemctl is-active trading-collect trading-cycle trading-select`: it must print `inactive` (or
   `failed`) three times. `activating` means a run is still at work: wait for it. A selection can
   take up to two hours.
2. Note the version that runs now, for the way back:
   `sudo -H -u tagent git -C /opt/trading-agent/app log -1 --format=%h`
3. `sudo -H -u tagent git -C /opt/trading-agent/app pull --ff-only`
4. `sudo -H -u tagent /opt/trading-agent/app/.venv/bin/pip install -q -e /opt/trading-agent/app`,
   in case the dependencies changed.
5. Copy each database before the new code opens it. The files migrate forward only, so these copies
   are the only way back:
   `sudo -H -u tagent make -C /opt/trading-agent/app backup DB=disclosures TAG=<label>`, then the
   same with `DB=state`, `DB=candidates` and `DB=notifications`. A file that does not exist yet is
   refused, which is harmless. After the `candidates` copy, also run
   `sudo -H -u tagent make -C /opt/trading-agent/app migrate DB=candidates TAG=<label>`. Only the
   selection migrates that file on its own, and until it does, the cycle does not write the
   Candidates tab. The other files migrate when their own job next starts.
6. If a unit file changed:
   `sudo install -m 644 -t /etc/systemd/system/ /opt/trading-agent/app/deploy/systemd/<unit file>`
   for each one, then `sudo systemctl daemon-reload`.
7. `sudo systemctl start trading-cycle.timer trading-collect.timer trading-select.timer`. Start only
   the timers that were on. The collection and the selection catch up at once if their time passed
   while the timers were off.

`<label>` names this update's copies, for example today's date, `2027-01-15`. A label is used once:
a copy is never overwritten.

**To go back to the previous version:**

1. Stop the timers as in step 1.
2. With the newer code still checked out (the command is in it), put back each copy taken in step 5:
   `sudo -H -u tagent make -C /opt/trading-agent/app restore DB=disclosures TAG=<label>`, and
   the same for each other file you copied. Do this every time, not only when the older code
   complains: the older code may fail on a value the newer one stored. Anything stored after the
   copy is lost from the file. That includes a peak raised since then, so a stop goes back to the
   lower one from before.
3. `sudo -H -u tagent git -C /opt/trading-agent/app checkout <version>`, the one noted in step 2.
   The clone then stays on that version; `git checkout main` before the next update.
4. `sudo -H -u tagent /opt/trading-agent/app/.venv/bin/pip install -q -e /opt/trading-agent/app`
5. Start the timers again.

### Replacing a key or a token

**If a secret may have been seen, cut it off first and replace it after.**

- **The Google key:** delete it in the console (the service account → Keys), or unshare the
  spreadsheet from the service account. Either one cuts off access at once.
- **The bot's token:** @BotFather → `/revoke` → your bot, at once on any doubt. Whoever holds the
  token can write to you as the bot (a false "stop"), and can read whatever anyone writes to the bot.
- **A Healthchecks key:** the project's Settings → API Access. Revoke the key and create a new one.

Then put the new value in place:

- **The Google key:** install the new JSON file over `/opt/trading-agent/keys/sheets-sa.json`, as
  in § The Google key. Run `sudo systemctl start trading-cycle`, and the tabs' first lines show the
  new write. Then delete the **old** key in the console. The new file's `private_key_id` is the one
  to keep. Replace the key once a year even if nothing happened; it does not expire on its own.
- **A token or a Healthchecks key:** edit its line with
  `SUDO_EDITOR=nano sudoedit /opt/trading-agent/app/.env`. Then run
  `sudo systemctl start trading-cycle`. A `run_reported` line in the journal (§ Switch them on,
  step 3) shows the new secret works. Until the server has the new token, every send is refused and
  nothing reports.

### Removing it

1. If the watcher is on, pause the three checks at Healthchecks.io first. Otherwise each one alarms
   when nothing reports.
2. `sudo systemctl disable --now trading-cycle.timer trading-cycle.service trading-collect.timer trading-collect.service trading-select.timer trading-select.service trading-ibgateway trading-xvfb`
3. `ps -u tagent` must print only the header line.
4. Keep the data unless you have decided to discard it:
   `sudo tar -C /opt/trading-agent -czf /home/<you>/trading-data.tar.gz data/disclosures.db data/state.db data/candidates.db data/notifications.db`.
   Leave out any of the four files that does not exist yet. Copy the archive off the server, check
   it with `tar -tzf`, then delete it from the server.
5. `sudo rm /etc/systemd/system/trading-{cycle.timer,cycle.service,collect.timer,collect.service,select.timer,select.service,ibgateway.service,xvfb.service}`
6. `sudo systemctl daemon-reload`, then `sudo systemctl reset-failed`.
7. `sudo rm -rf /opt/trading-agent`. **Check the path letter by letter before you press Enter.**
8. `sudo userdel tagent`. Then `getent group tagent` must print nothing.
9. Change the paper account's password, rotate the Tiingo key, and delete the Google key and service
   account. If you set them up, also send `/deletebot` to @BotFather and delete the Healthchecks
   project.

### When the gateway is dead

Start with the two checks that need no `sudo`:

```
systemctl show trading-ibgateway -p ActiveState,Result,NRestarts,ExecMainStatus
ss -ltn | grep 4002
```

| Symptom | Check | Probable cause | Action |
|---|---|---|---|
| **Repeated `Login attempt` lines, or a rejected-credentials dialog**, in IBC's log | IBC's log | A wrong or changed password | **Stop at once:** `sudo systemctl stop trading-ibgateway`. Every rejected login counts toward an IBKR lock. Fix the password, then start once without automatic restarts (§ The units, and the first login) |
| Unit `inactive`, `Result=success` | The end of IBC's log | A clean exit: a manual stop; the daily action set to log off (`autorestart file not found`); or the display stopped and took the gateway with it | If the log ends with `autorestart file not found`, check that `Auto restart time … set` appears at the last login. Then `sudo systemctl start trading-ibgateway`, which starts the display too |
| Down after the daily restart (`AutoRestartTime`, server time) | IBC's log around that time | The daily restart failed | `autorestart file found` should be there. If it is missing, `AutoRestartTime` did not apply: look for an error about its format |
| Down after the Sunday login (`ColdRestartTime`, server time) | IBC's log around that time | The weekly full login failed | `IBC will cold-restart shortly` with no `Login has completed` after it. The first suspect is a changed IBKR login dialog that IBC does not know |
| `active`, but nothing on 4002 more than a minute after a start | `DISPLAY=:99 xwininfo -root -children`, then `DISPLAY=:99 xwininfo -id <id> \| grep 'Map State'` for each named window | The login has not completed, or a dialog waits for a human | A **viewable** window other than `IBKR Gateway` names the dialog. Closed dialogs linger as `IsUnMapped` |
| `Existing session detected` in the log, then `IBC returned exit status 0`, with `NRestarts` climbing about once a minute | IBC's log | Someone is logged in as the paper user elsewhere | Log out of that session. Closing the tab is not enough. The next attempt logs in |
| `NRestarts` climbing, `Result=oom-kill` | `systemctl show trading-ibgateway -p Result,NRestarts` | The 1.5 GB memory cap was reached | Raise `MemoryMax` against the memory the gateway really uses. It must stay above the heap's `-Xmx` |
| `trading-xvfb` failed or inactive | `systemctl status trading-xvfb` | The display died and did not come back | `sudo systemctl start trading-ibgateway` starts both |

To see what the display shows, take a screenshot. You need the packages `x11-apps` and `netpbm`:

```
DISPLAY=:99 sh -c 'xwd -root -silent | xwdtopnm | pnmtopng' > ~/screen.png
```

Copy the file off the server, look at it, and delete it.

### When a cycle failed

| `ExecMainStatus` / `Result` | Means | Action |
|---|---|---|
| `0` / `success` | Every tab written | — |
| `1` / `exit-code` | The broker could not be read. Nothing was stored, and the Log tab says why | § When the gateway is dead. One failed cycle is nothing: the next one reads again |
| `2` / `exit-code` | The reading was stored, but a tab was not written. The journal's `tab_not_written` line and the Log tab name the tab and the reason | See the next table. The next cycle rewrites every tab |
| `3` / `exit-code` | A crash: see the journal's `fatal` line. Nothing is recorded if the settings did not load | The error names the settings line, or the code that failed |
| `143` / `exit-code` or `timeout` | Stopped by hand, or by the 10-minute limit | After a timeout, the journal's lines before it show where it hung |
| `oom-kill` | Over 256 MB plus 128 MB of swap | A cycle should need a fraction of that: a code problem |

| A tab not written because | Action |
|---|---|
| `no spreadsheet in the secrets: …` | `.env` lacks `GOOGLE_SERVICE_ACCOUNT_JSON_PATH` or `SHEETS_SPREADSHEET_ID`, or spells it wrong. `make settings-check` shows which |
| `no tab id in the settings: sheets.…_tab_id` | Set that tab's id under `sheets:` (§ The spreadsheet) |
| `layout changed: …` | A column on that tab was inserted, moved or renamed, or rows under the header were deleted. Undo the change in the spreadsheet's version history |
| `no tab with id N in the spreadsheet` | The tab was deleted. Restore it from the version history |
| `Google refused the request: 403 …` | The spreadsheet is no longer shared with the service account. Share it again, as Editor |
| `the service account's key was refused: …` | The key was deleted or disabled in the console. Make a new one (§ Replacing a key or a token) |
| `Google did not answer: … (3 attempts)` | Google or the network. Nothing to do: the next cycle tries again |
| `… could not be read this cycle: database is locked` | The collection or the selection held its file. Nothing to do: the tabs keep what they showed |
| `not written for want of time` | The cycle ran past its seventh minute. Look in the journal for a slow broker or a slow Google |

### When a collection failed

| `ExecMainStatus` / `Result` | Means | Action |
|---|---|---|
| `1` / `exit-code` | A source that is on failed. The others ran, and the day is recorded | `make scorecard` names the source and its last success. One day is nothing: the next collection repeats it. Several days in a row: read the journal's reason |
| `3` / `exit-code` | A crash, recorded as failed | The journal's `fatal` line: a code problem |
| `143` / `exit-code` or `timeout` | Stopped by hand, or by the 20-hour limit: `collection_stopped` | The next collection goes on where this one stopped. Every step repeats without storing anything twice |
| `oom-kill` | 1.5 GB and 512 MB of swap both used | Raise the cap against `MemoryPeak` and `MemorySwapPeak`. What was stored stays |
| Very slow, with `MemorySwapPeak` above zero | At its memory cap and swapping | The same: the cap is too low for this collection |
| `Read-only file system` in the journal | A path in `config/settings.yaml` lies outside `/opt/trading-agent/data/` | Point every one of `paths` under it |
| The `broker` check fails every day | The gateway | § When the gateway is dead |
| The `prices` check fails with `refused for rate with HTTP 429` | `prices.plan` asks more than your Tiingo plan allows | Set `plan: starter`, or move the Tiingo account to the paid plan. Nothing priced is lost |
| The `broker` check fails with `5 stocks in a row refused for want of market data permissions`, or `no_permission: SPY` or `IWM` | The paper account seems to have lost its market data permissions. (One stock refused this way is normal, and Tiingo prices it instead) | Check the paper account's market data settings in the IBKR web portal |
| The `broker` check fails with `3 stocks in a row came back empty, twice each` | The gateway. (One stock empty twice is a time-out: `broker_history_timed_out` names it, and the next collection asks again) | § When the gateway is dead |
| The `sec` check fails with `DayUnreadable: …` or `DataSetUnreadable: …` | Most of a day's Form 4s, or of a quarter's filings, could not be read. Nothing of it is stored, and every collection asks again | One day: wait, the SEC may have served error pages. Every day: the SEC changed a format, which is a code problem |

### When a selection failed

| `ExecMainStatus` / `Result` | Means | Action |
|---|---|---|
| `0` / `success` | A selection made, the watch, or nothing due | — |
| `1` / `exit-code` | The selection failed. Its reason is on the Candidates tab, the Log tab, and the journal's `selection_failed`. The previous selection stays shown | The next day's run tries again, up to the sixth day after the first Saturday |
| `3` / `exit-code` | A crash: the journal's `fatal` line | A code problem |
| `143` / `exit-code` or `timeout` | Stopped by hand, or by the 2-hour limit: `selection_stopped` | The journal's last `selection_stage` line shows how far it got |
| `oom-kill` | 768 MB and 512 MB of swap both used | Raise the cap against `MemoryPeak`. The next run deletes the bulk files this one left |

The usual reasons:

- **The SEC's bulk file did not download.** Nothing to do: the next day tries again.
- **A bulk file passed 4 GiB.** Check `df -h /opt`.
- **`[N] of [M] healthy companies priced, fewer than half`.** The journal's `selection_priced` line
  counts each reason. The usual ones are the gateway being down, lost market data permissions, or
  `FREE_CAP`. That last one means Tiingo's per-selection cap (`candidates.max_free_symbols`, 100)
  was reached: with the gateway down, Tiingo cannot price enough companies on its own.

### When notifications fail

The Log tab's top rows show what the cycle found at its start: `notifications_off` and why, or
`notifications_waiting` with how many messages wait and why.

| What you see | Means | Action |
|---|---|---|
| @HealthchecksBot: a check is **down** | That run did not report by its deadline | `systemctl list-timers 'trading-*'` (is the timer on?), then that unit's `Result` and `ExecMainStatus`. A run that ended well but did not report: the journal's `run_not_reported` says why. **Up** follows by itself at the next report |
| **Down** while `systemctl is-active trading-collect` prints `activating` | A long collection, such as a backfill, still within its 20 hours | Nothing to do: its report brings **up** |
| `notification_not_sent` with `lasting=None` | A refusal that may pass: rate limit, time-out | Nothing to do: the next run tries again |
| `notification_not_sent` with `lasting=setup` | The chat refused the bot itself: token revoked (401), bot blocked or never started (403), wrong chat id (400 "chat not found") | Fix the token or the chat. The next run sends everything that waited, in order |
| `notification_not_sent` with `lasting=message` | The chat refused one message, and every later one waits behind it | See below |
| `deadline_not_set` | The ping arrived, but the deadline was not set | The API key is read-only, revoked, or from another project |

**A message refused for good** is rare. Fix it between two runs:

1. `sudo journalctl -u 'trading-*' --since today -o cat | grep notification_not_sent | tail -n 1`
   names the message, for example `message_id=17`. If it says `lasting=setup`, stop here: the fix is
   the token or the chat.
2. `sudo -H -u tagent make -C /opt/trading-agent/app backup DB=notifications TAG=before-unblock-<date>`
3. `sudo -H -u tagent make -C /opt/trading-agent/app unblock-message ID=17`, with the id from step 1.
   The message is set aside, never sent, and the next run sends everything that waited behind it.

### The dashboard says `STOP TRIGGERED`

- **On the same stock every cycle, with a deeply negative `Dist%`:** probably a split, not a fall.
  The price dropped overnight, and the stored peak cannot follow it down, because a peak only ever
  rises ([ADR 0003](adr/0003-monotonic-high-water-mark.md)).
- **On a stock you just bought back:** you sold it and bought it again between two cycles, so no
  reading saw it gone, and the agent kept the old position's peak.

Both are fixed with a repair, the only way to lower a peak
([ADR 0007](adr/0007-lower-the-peak-only-through-a-repair.md)). It works while the gateway is down:

```
sudo -H -u tagent make -C /opt/trading-agent/app repair-hwm SYMBOL=<ticker> PRICE=<value>
```

For `PRICE`, use the peak on the new basis after a split, or the price you paid after a re-buy. The
command shows the stored peak and the new value, then waits for `yes`. Anything else, Ctrl-D
included, changes nothing. A position re-bought after a cycle has seen it gone starts a new peak on
its own.

### Known quirks

- **Ubuntu's automatic upgrades restart the virtual display** (through `needrestart`). A restart
  brings the gateway back. If the display is *stopped* instead, the gateway stops with it and stays
  down until `sudo systemctl start trading-ibgateway`. By default the upgrades run at 06:00 server
  time, with a random delay. To keep them clear of the runs, move them to a fixed time before 03:30
  Europe/Berlin, the collection's start. This drop-in sets 03:00 Europe/Berlin, whatever the
  server's own zone:

  ```
  sudo mkdir -p /etc/systemd/system/apt-daily-upgrade.timer.d
  printf '[Timer]\nOnCalendar=\nOnCalendar=*-*-* 03:00 Europe/Berlin\nRandomizedDelaySec=0\n' | sudo tee /etc/systemd/system/apt-daily-upgrade.timer.d/03.conf
  sudo systemctl daemon-reload
  ```

  The empty `OnCalendar=` clears the default before the new time is set. `apt-daily.timer` only
  downloads; leave it as it is.
- **The broker's history can time out in the early morning.** IBKR resets its servers once a day,
  for the European servers 06:25–07:45 CET. A broker step that runs then fails, and the next
  collection repeats it. That is why the collection runs at 03:30 Europe/Berlin.
- **A collection caught up at boot can start before the gateway has logged in.** A login takes
  30–60 seconds. That collection's broker step fails and is repeated the next day.
- **A collection that runs into the next day swallows that day's start.** A collection started at
  another hour (caught up at boot, or started by hand) that is still running at 03:30 Europe/Berlin
  makes that day's timer start do nothing. Nothing is lost: the next collection reads from the last
  successful check. Only a backfill runs that long.
- **A collection killed outright stays `RUNNING` in its table.** That happens with an oom-kill, a
  stop that took more than 90 seconds, or a power cut. Nothing reads that status, so the row is
  untidy, not wrong.
- **The gateway's unit does not wait until the display is ready**, only until Xvfb is launched. Java
  takes seconds to open a window, and Xvfb is ready in a fraction of one. If the gateway ever loses
  that race, the cost is one 60-second retry.

## The live account (optional, advanced)

**Run on paper first, until you trust what the dashboard shows.** Then the agent can read your real
account instead, without ever being able to trade it on its own. This section is an outline of the
setup the agent was built for, not a step-by-step: build it only once the paper setup runs well, and
read [ADR 0026](adr/0026-read-the-live-account-through-its-own-user.md) and the files below first.

- **A separate IBKR user for the agent, never your own login.** The account holder adds a second
  user to the live account and removes every right that user does not need: funding of every kind,
  settings, reports, account configuration. Its stored password then cannot move money or change
  the account. That user keeps trading access only because IB Gateway refuses a login without it.
  Use this user nowhere else: a second session makes the gateway step aside.
- **`ReadOnlyApi=yes`** stays the barrier: no API client can place, change or cancel an order. The
  agent's code has no order path either.
- **Port 4001.** In `.env`, set `IBKR_ACCOUNT_ID=U…` and `IBKR_GATEWAY_PORT=4001`. The settings
  refuse an account on the other account's port, so a switch done halfway fails at
  `make settings-check`.
- **A second factor at every full login.** IB Gateway does not support IBC's `ReadOnlyLogin`. On the
  gateway host, a watcher makes the code from the authenticator's key with `oathtool` and types it
  with `xdotool`: at most three codes an hour, never one with under 5 seconds left, and the code is
  never logged. If the user has two second-factor devices, IBC's `SecondFactorDevice` picks the
  authenticator app.
- **The gateway on a host of its own, reached through an SSH tunnel.** A session that can trade
  should not sit beside other services. The agent's server reaches the gateway's
  `127.0.0.1:4001` through a tunnel whose key may forward only to that port. On the gateway host,
  the key sits in the `tunnel` user's `authorized_keys` as
  `from="<agent server>",restrict,port-forwarding,permitopen="127.0.0.1:4001"`, and that user's
  shell is `nologin`.

The files:

- [`deploy/gateway-host/`](../deploy/gateway-host/): the gateway host's own `config.ini.template`
  (`TradingMode=live`), its units `trading-xvfb.service` (with `-auth`, so only `tagent` can see or
  type into the display), `trading-ibgateway.service` and `trading-totp.service`, the watcher
  `totp-watch.sh`, and `totp_key_from_qr.py`, which takes the authenticator's key out of a QR
  screenshot without printing it.
- [`deploy/systemd/trading-gw-tunnel.service`](../deploy/systemd/trading-gw-tunnel.service): the
  tunnel, on the agent's server. Replace `GATEWAY_HOST` with the gateway host's address. Its key is
  `/opt/trading-agent/.ssh/gw_tunnel`, and the gateway host's SSH key is pinned in
  `/opt/trading-agent/.ssh/known_hosts`.

Build the gateway host as this guide builds the one server (§ The server, § IB Gateway and IBC), with
these differences. Its directory is `/opt/trading-gateway`, the home of its own `tagent`. A second
user, `tunnel`, with shell `nologin`, holds only the tunnel's key. sshd allows only your login and
`tunnel` (`AllowUsers`), with `AllowTcpForwarding local`. `ufw` allows SSH only. The packages add
`oathtool` and `xdotool`, and the authenticator's key goes to `/opt/trading-gateway/totp/key`, mode
600. The agent's server runs no gateway or display then: disable `trading-ibgateway` and
`trading-xvfb` there, and enable `trading-gw-tunnel`.

**The switch** moves every row the paper account keys to the live account, once, after copies of
both files. Do it with the timers stopped (§ Updating the code, step 1):

```
sudo -H -u tagent make -C /opt/trading-agent/app backup DB=state TAG=<label>
sudo -H -u tagent make -C /opt/trading-agent/app backup DB=notifications TAG=<label>
sudo -H -u tagent make -C /opt/trading-agent/app rekey-account FROM=DU… TO=U… TAG=<label>
```

The rows it moves are the peaks, the percents in force, the watches after a sale, and what you were
told. The command is refused while `TO` is not the account `.env` names. Keep the paper `.env` as a
copy. **The way back** is that copy put back over `.env`, and `rekey-account` from the live account
to the paper one, after new copies. Keep the paper gateway too, for the same reason.
