ARG BUILD_FROM
FROM ${BUILD_FROM}
# CouchDB comes with the base image. Add the web server, Tailscale, git and Python for the helper scripts.
RUN apt-get update \
 && apt-get install -y --no-install-recommends nginx git python3 jq curl ca-certificates gnupg iptables \
 && curl -fsSL https://pkgs.tailscale.com/stable/debian/bookworm.noarmor.gpg -o /usr/share/keyrings/tailscale-archive-keyring.gpg \
 && curl -fsSL https://pkgs.tailscale.com/stable/debian/bookworm.tailscale-keyring.list -o /etc/apt/sources.list.d/tailscale.list \
 && apt-get update && apt-get install -y --no-install-recommends tailscale \
 && rm -rf /var/lib/apt/lists/*
COPY rootfs/ /
RUN chmod +x /opt/farm/*.sh
ENTRYPOINT []
CMD ["/opt/farm/run.sh"]
