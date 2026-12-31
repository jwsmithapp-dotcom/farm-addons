# Built on the official CouchDB image (Debian). Home Assistant's own base image isn't used.
FROM couchdb:3.4.2
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
# CouchDB comes with the base image. Add the web server, Tailscale, git and Python for the helper scripts.
RUN apt-get update \
 && apt-get install -y --no-install-recommends nginx git python3 jq curl ca-certificates gnupg iptables procps python3-pip \
 && curl -fsSL https://pkgs.tailscale.com/stable/debian/bookworm.noarmor.gpg -o /usr/share/keyrings/tailscale-archive-keyring.gpg \
 && curl -fsSL https://pkgs.tailscale.com/stable/debian/bookworm.tailscale-keyring.list -o /etc/apt/sources.list.d/tailscale.list \
 && apt-get update && apt-get install -y --no-install-recommends tailscale \
 && pip3 install --no-cache-dir --break-system-packages rasterio numpy pillow \
 && rm -rf /var/lib/apt/lists/*
COPY rootfs/ /
ARG BUILD_VERSION=""
RUN chmod +x /opt/farm/*.sh && printf '%s' "$BUILD_VERSION" > /opt/farm/version
ENTRYPOINT []
CMD ["/opt/farm/run.sh"]
