"""Deploy WordPress on a DigitalOcean Droplet.

Uses the DigitalOcean Marketplace WordPress 1-Click image which comes
pre-installed with Apache, PHP 8.3, MySQL 8, WordPress, Fail2ban, and
Certbot.  A lightweight cloud-init script overlays the wp-content directory
from the repository.  A cloud firewall restricts inbound traffic to SSH,
HTTP, and HTTPS.
"""

import pulumi
import pulumi_digitalocean as do

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
config = pulumi.Config()

region = config.get("region") or "nyc3"
size = config.get("dropletSize") or "s-1vcpu-1gb"
ssh_public_key = config.require("sshPublicKey")

# ---------------------------------------------------------------------------
# Cloud-init user data
# ---------------------------------------------------------------------------
# The WordPress 1-Click image already has the full stack installed.
# This script only overlays wp-content from the repository.
user_data = """#!/bin/bash
exec > /var/log/cloud-init-wp.log 2>&1
echo "=== Overlaying wp-content from repository ==="

apt-get update -y
apt-get install -y git

REPO_DIR=$(mktemp -d)
git clone --depth 1 https://github.com/sohel4r/wordpress.git "$REPO_DIR" || true
if [ -d "$REPO_DIR/wp-content" ]; then
    cp -a "$REPO_DIR/wp-content/"* /var/www/html/wp-content/
    chown -R www-data:www-data /var/www/html/wp-content
fi
rm -rf "$REPO_DIR"

echo "=== wp-content overlay complete ==="
"""

# ---------------------------------------------------------------------------
# SSH Key
# ---------------------------------------------------------------------------
ssh_key = do.SshKey("wordpress-ssh-key", public_key=ssh_public_key)

# ---------------------------------------------------------------------------
# Droplet
# ---------------------------------------------------------------------------
wordpress_droplet = do.Droplet(
    "wordpress-droplet",
    image="wordpress-20-04",
    region=region,
    size=size,
    user_data=user_data,
    monitoring=True,
    tags=["wordpress"],
    ssh_keys=[ssh_key.fingerprint],
)

# ---------------------------------------------------------------------------
# Firewall – allow SSH, HTTP, HTTPS inbound; all outbound
# ---------------------------------------------------------------------------
firewall = do.Firewall(
    "wordpress-firewall",
    droplet_ids=[wordpress_droplet.id.apply(int)],
    inbound_rules=[
        do.FirewallInboundRuleArgs(
            protocol="tcp",
            port_range="22",
            source_addresses=["0.0.0.0/0", "::/0"],
        ),
        do.FirewallInboundRuleArgs(
            protocol="tcp",
            port_range="80",
            source_addresses=["0.0.0.0/0", "::/0"],
        ),
        do.FirewallInboundRuleArgs(
            protocol="tcp",
            port_range="443",
            source_addresses=["0.0.0.0/0", "::/0"],
        ),
        do.FirewallInboundRuleArgs(
            protocol="icmp",
            source_addresses=["0.0.0.0/0", "::/0"],
        ),
    ],
    outbound_rules=[
        do.FirewallOutboundRuleArgs(
            protocol="tcp",
            port_range="1-65535",
            destination_addresses=["0.0.0.0/0", "::/0"],
        ),
        do.FirewallOutboundRuleArgs(
            protocol="udp",
            port_range="1-65535",
            destination_addresses=["0.0.0.0/0", "::/0"],
        ),
        do.FirewallOutboundRuleArgs(
            protocol="icmp",
            destination_addresses=["0.0.0.0/0", "::/0"],
        ),
    ],
)

# ---------------------------------------------------------------------------
# Outputs
# ---------------------------------------------------------------------------
pulumi.export("droplet_ip", wordpress_droplet.ipv4_address)
pulumi.export(
    "wordpress_url", wordpress_droplet.ipv4_address.apply(lambda ip: f"http://{ip}")
)
pulumi.export("droplet_id", wordpress_droplet.id)
pulumi.export("droplet_urn", wordpress_droplet.droplet_urn)
