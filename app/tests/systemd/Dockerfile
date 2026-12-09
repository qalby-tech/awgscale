# A machine with systemd as its first process, for app/tests/deb.sh: the headless package installed
# the way a person installs it, its units enabled and started by the real systemctl.
FROM debian:bookworm
ENV container=docker
RUN apt-get update \
 && apt-get install -y --no-install-recommends systemd systemd-sysv dbus iproute2 nftables ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && systemctl mask getty.target systemd-logind.service systemd-timesyncd.service \
 && systemctl set-default multi-user.target
STOPSIGNAL SIGRTMIN+3
CMD ["/lib/systemd/systemd"]
