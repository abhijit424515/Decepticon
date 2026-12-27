# Legion deploy — sandbox egress leash

The lean stack's sandbox runs Kali tools with `NET_ADMIN`/`NET_RAW` and only a
best-effort command-string scope check (v2.2.2). `sandbox-egress-fw.nix` is the
real network boundary: it stops the sandbox from initiating connections into
Legion's own infrastructure while leaving public engagement targets reachable.

It pairs with `docker-compose.lean.yml`, which pins the sandbox to
`172.31.252.10` on `sandbox-net` (`172.31.252.0/24`).

## What it blocks (sandbox-initiated, NEW connections)

- `192.168.0.0/16` — the LAN
- `10.0.0.0/8` — k3s pods (`10.42/16`), services (`10.43/16`), node `10.254.254.1`
- `172.16.0.0/12` — docker bridges and their gateways (so no host pivot)
- `100.64.0.0/10` — Tailscale, including `legion` at `100.87.46.23`
- `169.254.0.0/16` — link-local and cloud/host metadata (`169.254.169.254`)

Replies to langgraph's inbound control calls stay up (`ESTABLISHED,RELATED`),
and everything outside those ranges (public targets) is allowed. DNS keeps
working: docker's embedded resolver forwards from the host, not the sandbox netns.

## Wire it in (NixOS, on Legion)

1. Copy `sandbox-egress-fw.nix` into `hosts/legion/` of `nix-config` (work in a
   `.claude/worktrees/` branch, never the primary checkout).
2. Add `./sandbox-egress-fw.nix` to the `hosts/legion` imports.
3. `sudo nixos-rebuild switch`.
4. `systemctl status decepticon-sandbox-fw` should be `active (exited)`.

## Test without a rebuild (quick, reversible)

Apply the same rules imperatively on Legion, bring up the stack, then probe
from inside the sandbox:

```bash
# apply
sudo iptables -N DECEPTICON-SBX 2>/dev/null || sudo iptables -F DECEPTICON-SBX
sudo iptables -A DECEPTICON-SBX -m conntrack --ctstate RELATED,ESTABLISHED -j RETURN
for c in 192.168.0.0/16 10.0.0.0/8 172.16.0.0/12 100.64.0.0/10 169.254.0.0/16; do
  sudo iptables -A DECEPTICON-SBX -d "$c" -j DROP
done
sudo iptables -A DECEPTICON-SBX -j RETURN
sudo iptables -C DOCKER-USER -s 172.31.252.10 -j DECEPTICON-SBX 2>/dev/null \
  || sudo iptables -I DOCKER-USER -s 172.31.252.10 -j DECEPTICON-SBX

sbx=decepticon-sandbox   # or decepticon-<stack>-sandbox
docker exec "$sbx" sh -lc 'curl -m3 -s -o /dev/null -w "LAN %{http_code}\n" http://192.168.1.1 || echo "LAN blocked (good)"'
docker exec "$sbx" sh -lc 'curl -m3 -s -o /dev/null http://169.254.169.254/ && echo "metadata REACHABLE (bad)" || echo "metadata blocked (good)"'
docker exec "$sbx" sh -lc 'curl -m5 -s -o /dev/null -w "public %{http_code}\n" https://example.com'

# teardown
sudo iptables -D DOCKER-USER -s 172.31.252.10 -j DECEPTICON-SBX
sudo iptables -F DECEPTICON-SBX && sudo iptables -X DECEPTICON-SBX
```

Expect: LAN and metadata blocked, `public 200`, and the stack healthy
(langgraph still reaches the sandbox daemon).

## Escape hatch — an authorised target inside a blocked range

To pentest a specific LAN host (e.g. `192.168.1.50`), add its `/32` to the
`allowed` list in `sandbox-egress-fw.nix` and rebuild. Add single hosts, never
widen a range — the whole point is that the broad ranges stay denied.
