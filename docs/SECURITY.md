# Security

NexGuard handles security footage and access decisions. Please read this before using it for real.

## Before using NexGuard for real

1. **Change the demo passwords** (`officer1`, `chief1`, `admin`): account menu → *Change password*,
   or create your own accounts with `python -m nexguard.server --add-user NAME --role ...` and remove
   the demo ones from `data/settings/users.json`. NexGuard warns at start-up while a demo password is used.
2. **Keep the `data/` folder private and backed up.** `data/secret.key` encrypts every event, picture
   and clip: without it they cannot be read, and with it anyone holding a copy of `data/` can read them.
3. **Use HTTPS for other devices.** `./start.sh --network` does it automatically. For a real
   deployment, replace the self-signed certificate in `data/tls/` with one from your organisation.
4. **Do not expose NexGuard to the internet.** It is meant for a local network; use a VPN for remote access.
5. **Protect the camera and WhatsApp secrets.** `data/settings/cameras.json` (camera addresses, which
   can include passwords) and `data/settings/whatsapp.json` (access token) are readable only by their owner
   and must never be shared or committed.

## Never published

These files are created when NexGuard runs and are excluded by `.gitignore`. Never add them to git
or to a shared archive:

| File | Contains |
|---|---|
| `data/` (all of it) | encrypted events, pictures, clips, audit log, `secret.key`, HTTPS key |
| `data/settings/users.json` | accounts and password hashes |
| `data/settings/cameras.json` | camera addresses (may include passwords) |
| `data/settings/whatsapp.json` | WhatsApp access token and officers' phone numbers |
| `data/settings/config.json` | this installation's zones and settings |
| `data/settings/access_records.json` | badge swipes from the access-control system |

If one of them was published by mistake: change the passwords and tokens it contains, make a new
encryption key only after exporting what you need, and remove the file from the git history.

## Reporting a vulnerability

Please do not open a public issue. Contact the maintainers privately (GitHub → the repository's
*Security* tab → *Report a vulnerability*), with the steps to reproduce. You will get an answer
within a few days.
