# Connecting machines, browsers and accounts

SEEK can only operate machines you register in **Machines**, within the permissions you set
on each one. Every action appears live in the Screen panel and the Activity feed, is written to
the audit log (`GET /api/audit`), and can be stopped with **Esc** or **STOP ALL**.

## Permission model

| Setting | Effect |
|---|---|
| enabled | Off: SEEK cannot touch the machine at all. |
| screen control | Screenshots, clicks, typing, keys. |
| shell | `machine_shell` on desktops. **Off by default.** |
| approval | `default` follows the global policy; `always` asks before every action on this machine; `never` lets SEEK act freely there. |
| allowed domains | Browsers only. Top-level navigation outside these domains (and their subdomains) is blocked inside the browser itself, including link clicks and redirects. |

Global approval policy (Settings): **ask** (approve local code/shell and remote actions),
**ask_external** (remote actions only) or **auto**. Approval cards let you approve once, allow a
tool for the rest of the task, or deny with a note that SEEK reads. Reading screens and pages
never requires approval. Clicking, typing and running commands does.

The default **Sandbox Browser** is a headless Chromium with its own profile in
`data/browsers/browser/`. It never touches your everyday browser profile.

## Linux VM or remote desktop over SSH

On the VM:

```bash
sudo apt install xdotool imagemagick        # or: scrot instead of imagemagick
```

The VM needs an X11 display:

- **Existing desktop session (Xorg):** use `DISPLAY=:0` and SSH in as the logged-in user. If xdotool
  says it cannot open the display, set **xauthority** in the machine config (for example
  `/run/user/1000/gdm/Xauthority` on GNOME). Wayland sessions are not supported; pick "Ubuntu on
  Xorg" at the login screen.
- **Headless VM:** start a virtual display with a window manager:
  ```bash
  sudo apt install xvfb openbox x11vnc firefox
  Xvfb :1 -screen 0 1600x1000x24 &  DISPLAY=:1 openbox &  DISPLAY=:1 firefox &
  x11vnc -display :1 -localhost -forever &   # optional: also watch it yourself via an SSH-tunneled VNC
  ```
  Use display `:1` in SEEK.

On your machine:

```bash
ssh-keygen -t ed25519 -f ~/.ssh/seek_vm      # a key just for SEEK
ssh-copy-id -i ~/.ssh/seek_vm.pub user@vm     # authorize it on the VM
ssh -i ~/.ssh/seek_vm user@vm true            # connect once to record the host key in known_hosts
```

In SEEK: **Machines → Add machine → Remote desktop over SSH**, then fill in host, user, the key
path and the display. Host keys are verified against `~/.ssh/known_hosts` by default, and a mismatch
refuses the connection. "Accept unknown (insecure)" exists for throwaway lab VMs and is flagged in
the UI.

**Recommendations:** give SEEK its own unprivileged account on the VM. Keep `shell` off unless the
task needs it. Treat the VM as disposable and snapshot it before long autonomous runs.

## Cloud or remote browsers (CDP)

Any Chromium that exposes the Chrome DevTools Protocol works:

- **Hosted:** Browserbase, Steel, Browserless and similar give you a `wss://...` connect URL. Paste it
  as the CDP URL. These services isolate sessions per run and often handle CAPTCHAs and proxies.
- **Your own VM:** start `chromium --remote-debugging-port=9222 --user-data-dir=/tmp/seek-profile`
  on the VM. **Never** expose port 9222 to the network, because CDP gives full control with no
  authentication. Tunnel it instead with `ssh -N -L 9222:localhost:9222 user@vm` and use
  `http://localhost:9222` as the CDP URL.

## Credentials

Store account passwords and tokens under **Machines → Credential vault**. Each credential has a
name, a description (which the model sees) and optionally a list of machines it may be used on.

- Values are encrypted with Fernet. The key comes from `SEEK_VAULT_KEY`, or else from
  `data/vault.key` (mode 600). For real separation, generate a key with
  `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`,
  keep it in your password manager or OS keychain, and export it before starting SEEK.
- The model never receives values. `type_secret` types a value into a field on an authorized
  machine. Desktop text goes over SSH stdin, never on a command line. Tool outputs are scrubbed of
  stored values before they reach the model, the UI or the logs.
- Prefer scoped tokens, app passwords and accounts created for SEEK over your primary credentials.
  Turn on 2FA notifications for any account SEEK can use.

## Exposing SEEK beyond localhost

SEEK binds to `127.0.0.1`. Anyone with the token can make SEEK run code and operate your
machines. To use SEEK from another device:

1. Preferred: an SSH tunnel, `ssh -L 7777:localhost:7777 you@seek-host`.
2. Or a reverse proxy with TLS and its own authentication (Caddy, nginx + OAuth proxy, Tailscale
   Serve) in front of `python -m seek serve`. Do not serve plain HTTP on a public interface.

## Phone / Home Screen app (PWA) {#phone-pwa}

SEEK's web UI is a PWA: on a phone, add it to the Home Screen and it opens full-screen like a
native app, with an icon, splash screen, and push notifications for approval requests.

**Install (iPhone/Safari, Android/Chrome is similar):**

1. Open SEEK's URL in Safari.
2. Tap Share → **Add to Home Screen** → Add.
3. Launch SEEK from the new Home Screen icon from now on, not from Safari's address bar — iOS only
   treats the Home Screen launch as "installed" (full-screen, no browser chrome).

**Push notifications** (so SEEK can nudge you when it needs an approval, without you having the
tab open): open Settings inside SEEK → Phone → **Enable notifications**. Your browser will ask for
notification permission once; allow it.

**The HTTPS requirement.** Push notifications (and full PWA installability on iOS) only work in a
*secure context*: HTTPS, or `http://localhost` when the browser and the server are the same
machine. A phone is never the same machine as the computer running SEEK, so **loading SEEK's
`http://127.0.0.1:7777` URL directly on your phone will not get you push notifications**, even
though the rest of the app works fine over a plain local network. Reach SEEK from your phone the
same way described in "Exposing SEEK beyond localhost" above, with TLS:

- An SSH tunnel does *not* help here, since it still presents as `http://localhost` only on the
  tunneling machine, not your phone.
- Use a reverse proxy with TLS (Caddy, nginx, Tailscale Serve) in front of `python -m seek serve`,
  or a tool like `cloudflared tunnel` / `ngrok` that gives you a public HTTPS URL. Whatever you
  pick, keep the token requirement in place — HTTPS does not replace authentication.
- Once SEEK is reachable at an `https://` URL from your phone, "Add to Home Screen" and push both
  work normally.

## Threat model in one paragraph

The risky inputs are web pages and documents SEEK reads, which can contain prompt injection. SEEK's
defenses are structural, not prompt-based: per-machine permissions, domain allowlists, approvals
for consequential actions, secrets the model cannot read, scrubbed outputs, an audit log and an
instant kill switch. Approval mode `ask` plus narrowly scoped machines is the safe default for
anything involving real accounts. Use `auto` only on disposable machines.
