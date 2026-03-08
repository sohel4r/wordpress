"""Deploy WordPress on a DigitalOcean Droplet.

Provisions a Droplet with a full LAMP stack (Apache, PHP 8.1, MySQL 8) and
WordPress, then overlays the wp-content directory from the repository.
A cloud firewall restricts inbound traffic to SSH, HTTP, and HTTPS.
"""

import pulumi
import pulumi_digitalocean as do

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
config = pulumi.Config()
do_config = pulumi.Config("digitalocean")

region = config.get("region") or "nyc3"
size = config.get("dropletSize") or "s-1vcpu-1gb"
db_name = config.get("dbName") or "wordpress"
db_user = config.get("dbUser") or "wpuser"
db_password = config.require_secret("dbPassword")
mysql_root_password = config.require_secret("mysqlRootPassword")

# Optional: SSH key fingerprints/IDs to add to the Droplet.
ssh_key_ids = config.get_object("sshKeyIds")

# ---------------------------------------------------------------------------
# Cloud-init user data
# ---------------------------------------------------------------------------
# The script installs Apache, PHP 8.1, MySQL 8, downloads WordPress, and
# clones the repo to overlay wp-content.  Passwords are injected via Pulumi
# Output.all so they never appear in plain text in the program source.

user_data = pulumi.Output.all(db_name, db_user, db_password, mysql_root_password).apply(
    lambda args: (
        f"""#!/bin/bash
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive

# ── System updates & base packages ──────────────────────────────────────
apt-get update -y
apt-get upgrade -y
apt-get install -y apache2 ghostscript libapache2-mod-php \
    mysql-server \
    php php-bcmath php-curl php-imagick php-intl php-json \
    php-mbstring php-mysql php-xml php-zip \
    git unzip curl

# ── MySQL setup ─────────────────────────────────────────────────────────
DB_NAME="{args[0]}"
DB_USER="{args[1]}"
DB_PASS="{args[2]}"
MYSQL_ROOT_PASS="{args[3]}"

# Secure the root account
mysql -e "ALTER USER 'root'@'localhost' IDENTIFIED WITH mysql_native_password BY '${{MYSQL_ROOT_PASS}}';"
mysql -u root -p"${{MYSQL_ROOT_PASS}}" -e "DELETE FROM mysql.user WHERE User='';"
mysql -u root -p"${{MYSQL_ROOT_PASS}}" -e "DROP DATABASE IF EXISTS test;"
mysql -u root -p"${{MYSQL_ROOT_PASS}}" -e "FLUSH PRIVILEGES;"

# Create WordPress database and user
mysql -u root -p"${{MYSQL_ROOT_PASS}}" <<EOSQL
CREATE DATABASE IF NOT EXISTS ${{DB_NAME}} DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER IF NOT EXISTS '${{DB_USER}}'@'localhost' IDENTIFIED BY '${{DB_PASS}}';
GRANT ALL PRIVILEGES ON ${{DB_NAME}}.* TO '${{DB_USER}}'@'localhost';
FLUSH PRIVILEGES;
EOSQL

# ── WordPress download & install ────────────────────────────────────────
WP_DIR="/var/www/html/wordpress"
mkdir -p "${{WP_DIR}}"
curl -sL https://wordpress.org/latest.tar.gz | tar xz -C /var/www/html

# Generate wp-config.php
cp "${{WP_DIR}}/wp-config-sample.php" "${{WP_DIR}}/wp-config.php"
sed -i "s/database_name_here/${{DB_NAME}}/" "${{WP_DIR}}/wp-config.php"
sed -i "s/username_here/${{DB_USER}}/" "${{WP_DIR}}/wp-config.php"
sed -i "s/password_here/${{DB_PASS}}/" "${{WP_DIR}}/wp-config.php"

# Inject unique salts from the WordPress API
SALT=$(curl -sL https://api.wordpress.org/secret-key/1.1/salt/)
# Escape special characters for sed
SALT_ESCAPED=$(printf '%s\n' "$SALT" | sed 's/[&/\\]/\\&/g')
# Remove placeholder salt lines and append real salts
sed -i "/define( 'AUTH_KEY'/d" "${{WP_DIR}}/wp-config.php"
sed -i "/define( 'SECURE_AUTH_KEY'/d" "${{WP_DIR}}/wp-config.php"
sed -i "/define( 'LOGGED_IN_KEY'/d" "${{WP_DIR}}/wp-config.php"
sed -i "/define( 'NONCE_KEY'/d" "${{WP_DIR}}/wp-config.php"
sed -i "/define( 'AUTH_SALT'/d" "${{WP_DIR}}/wp-config.php"
sed -i "/define( 'SECURE_AUTH_SALT'/d" "${{WP_DIR}}/wp-config.php"
sed -i "/define( 'LOGGED_IN_SALT'/d" "${{WP_DIR}}/wp-config.php"
sed -i "/define( 'NONCE_SALT'/d" "${{WP_DIR}}/wp-config.php"
printf '%s\\n' "$SALT" >> "${{WP_DIR}}/wp-config.php"

# ── Overlay wp-content from the repository ──────────────────────────────
REPO_DIR=$(mktemp -d)
git clone --depth 1 https://github.com/sohel4r/wordpress.git "${{REPO_DIR}}"
if [ -d "${{REPO_DIR}}/wp-content" ]; then
    cp -a "${{REPO_DIR}}/wp-content/"* "${{WP_DIR}}/wp-content/"
fi
rm -rf "${{REPO_DIR}}"

# ── File permissions ────────────────────────────────────────────────────
chown -R www-data:www-data "${{WP_DIR}}"
find "${{WP_DIR}}" -type d -exec chmod 755 {{}} \\;
find "${{WP_DIR}}" -type f -exec chmod 644 {{}} \\;

# ── Apache virtual host ─────────────────────────────────────────────────
cat > /etc/apache2/sites-available/wordpress.conf <<'VHOST'
<VirtualHost *:80>
    DocumentRoot /var/www/html/wordpress
    <Directory /var/www/html/wordpress>
        Options FollowSymLinks
        AllowOverride All
        Require all granted
    </Directory>
    ErrorLog ${{APACHE_LOG_DIR}}/wordpress-error.log
    CustomLog ${{APACHE_LOG_DIR}}/wordpress-access.log combined
</VirtualHost>
VHOST

a2enmod rewrite
a2dissite 000-default
a2ensite wordpress
systemctl restart apache2

echo "WordPress installation complete."
"""
    )
)

# ---------------------------------------------------------------------------
# Droplet
# ---------------------------------------------------------------------------
droplet_args: dict[str, object] = {
    "image": "ubuntu-22-04-x64",
    "region": region,
    "size": size,
    "user_data": user_data,
    "monitoring": True,
    "tags": ["wordpress"],
}
if ssh_key_ids is not None:
    droplet_args["ssh_keys"] = ssh_key_ids

wordpress_droplet = do.Droplet("wordpress-droplet", **droplet_args)  # type: ignore[arg-type]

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
