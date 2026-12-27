# Egress leash for the Decepticon lean-stack sandbox container.
#
# WHY: the v2.2.2 sandbox enforces engagement scope with a best-effort command
# parser only -- its own code says "Parser refusal is not proof of network
# confinement", and the egress allowlist is "proposed, not wired yet". So an
# autonomous run could pivot off the declared target into whatever the host can
# reach. This module is the actual network boundary.
#
# WHAT: the sandbox is pinned to 172.31.252.10 (docker-compose.lean.yml,
# sandbox-net). Every NEW connection it initiates toward a private / infra
# range is dropped; replies to langgraph's inbound control calls stay up
# (ESTABLISHED,RELATED); traffic to public engagement targets is allowed.
#
# WHERE: enforced on the HOST, in the iptables DOCKER-USER chain. The sandbox
# container holds NET_ADMIN (raw-socket scanners), so a container-local firewall
# would be self-defeatable; the host forward path is outside its netns. Legion
# runs the default iptables firewall backend (networking.nftables.enable is
# unset), and docker manages its chains through iptables, so DOCKER-USER is the
# supported user hook and runs before docker's own ACCEPT rules.
#
# WIRE UP: add `./sandbox-egress-fw.nix` to hosts/legion imports, then
# `nixos-rebuild switch`. See deploy/legion/README.md for the imperative test
# and the LAN-target escape hatch.
{ pkgs, lib, ... }:
let
  # Must match docker-compose.lean.yml (sandbox-net subnet + sandbox ipv4_address).
  sandboxIP = "172.31.252.10";

  # Explicit allow-list, checked before the denies. Empty by default. To run an
  # authorised engagement against a host inside a blocked range (e.g. a LAN
  # device on 192.168.1.0/24), add its /32 here and rebuild -- never widen a
  # whole range.
  allowed = [ ];

  # Ranges the sandbox must never initiate to: the operator's own infrastructure
  # and the legal line (IT Act s.43/s.66: access without the owner's permission).
  blocked = [
    "192.168.0.0/16" # LAN (covers 192.168.1.0/24)
    "10.0.0.0/8" # k3s pod 10.42/16, service 10.43/16, node 10.254.254.1
    "172.16.0.0/12" # docker bridges (sandbox-net, decepticon-net) + bridge gateways
    "100.64.0.0/10" # Tailscale (CGNAT), incl. legion 100.87.46.23
    "169.254.0.0/16" # link-local + cloud/host metadata 169.254.169.254
  ];

  ipt = "${pkgs.iptables}/bin/iptables";
  chain = "DECEPTICON-SBX";
in
{
  systemd.services.decepticon-sandbox-fw = {
    description = "Egress leash for the Decepticon sandbox container (DOCKER-USER)";
    after = [ "docker.service" ];
    requires = [ "docker.service" ];
    # Re-apply if docker restarts and recreates DOCKER-USER empty.
    partOf = [ "docker.service" ];
    wantedBy = [ "multi-user.target" "docker.service" ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
    };
    script = ''
      set -eu

      # Own rule chain, rebuilt from scratch each run (idempotent).
      ${ipt} -N ${chain} 2>/dev/null || ${ipt} -F ${chain}

      # Replies to inbound control calls (langgraph -> sandbox daemon :9999).
      ${ipt} -A ${chain} -m conntrack --ctstate RELATED,ESTABLISHED -j RETURN

      # Authorised exceptions (allow-list), before the denies.
      ${lib.concatMapStringsSep "\n" (
        cidr: "      ${ipt} -A ${chain} -d ${cidr} -j RETURN"
      ) allowed}

      # Deny sandbox-initiated traffic to operator infrastructure.
      ${lib.concatMapStringsSep "\n" (
        cidr: "      ${ipt} -A ${chain} -d ${cidr} -j DROP"
      ) blocked}

      # Everything else (public engagement targets) falls through to docker.
      ${ipt} -A ${chain} -j RETURN

      # Hook sandbox-sourced packets into our chain exactly once.
      ${ipt} -C DOCKER-USER -s ${sandboxIP} -j ${chain} 2>/dev/null \
        || ${ipt} -I DOCKER-USER -s ${sandboxIP} -j ${chain}
    '';
    # On stop (docker stop/restart), drop the hook so a stale jump to a flushed
    # chain can't linger; the chain itself is harmless if left.
    preStop = ''
      ${ipt} -D DOCKER-USER -s ${sandboxIP} -j ${chain} 2>/dev/null || true
    '';
  };
}
