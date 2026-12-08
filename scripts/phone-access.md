# Secure phone access (free, no open ports)

The command center listens on 127.0.0.1 only. To reach it from your phone
without exposing anything to the internet, use Tailscale (free personal plan):

1. Install Tailscale on the PC (https://tailscale.com/download/windows) and on
   your phone (App Store / Google Play). Sign in with the same account on both.
2. On the PC, in PowerShell:
   `tailscale serve --bg 8765`
   This publishes http://127.0.0.1:8765 as
   `https://<pc-name>.<tailnet>.ts.net/` **only inside your private tailnet**
   (encrypted, HTTPS certificate managed by Tailscale).
3. Open that address on the phone and enter the owner token.

Do not use `tailscale funnel` (that would make it public). To stop sharing:
`tailscale serve reset`.
