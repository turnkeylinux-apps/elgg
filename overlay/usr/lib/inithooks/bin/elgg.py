#!/usr/bin/python3
"""Set Elgg admin password, email and domain to serve

Option:
    --pass=     unless provided, will ask interactively
    --email=    unless provided, will ask interactively
    --domain=   hostname or IP address visitors use to open the site;
                unless provided, will ask interactively
"""

import sys
import getopt
import bcrypt
import subprocess
import ipaddress
import os
import re
from typing import Optional, NoReturn
from urllib.parse import urlsplit

from libinithooks import inithooks_cache
from libinithooks.dialog_wrapper import Dialog
from mysqlconf import MySQL


def site_address(value: str) -> tuple[Optional[str], Optional[str]]:
    """Validate the HTTPS authority used by visitors to the site."""
    error = "Enter the hostname or IP address people use to open the site."
    value = value.strip()
    if value.upper() == 'DEFAULT':
        return None, error
    try:
        address = urlsplit(value if '://' in value else '//' + value)
        host, port = address.hostname, address.port
    except ValueError:
        return None, error
    if (not host or port == 0 or address.scheme not in ('', 'https') or
            address.username or address.password or address.path not in ('', '/') or
            address.query or address.fragment):
        return None, error
    host = host.lower().rstrip('.')
    try:
        ip = ipaddress.ip_address(host)
        host = f'[{ip}]' if ip.version == 6 else str(ip)
    except ValueError:
        if (len(host) > 253 or not all(re.fullmatch(
                r'(?!-)[a-z0-9-]{1,63}(?<!-)', label) for label in host.split('.'))):
            return None, error
    return host + (f':{port}' if port and port != 443 else ''), None


def update_configuration(path: str, pattern: str, replacement) -> None:
    with open(path, encoding='utf-8') as source:
        contents = source.read()
    contents, count = re.subn(pattern, replacement, contents, flags=re.MULTILINE)
    if not count:
        raise RuntimeError(f'Expected configuration was not found in {path}')
    with open(path, 'w', encoding='utf-8') as target:
        target.write(contents)


def current_admin_email() -> str:
    """Read Elgg's live administrator email for reconfiguration."""
    mysql = MySQL()
    try:
        with mysql.connection.cursor() as cursor:
            cursor.execute('SELECT guid FROM elgg.elgg_entities WHERE'
                           ' type="user" AND owner_guid="0"')
            admin = cursor.fetchone()
            if not admin:
                raise RuntimeError('Elgg administrator was not found')
            cursor.execute('SELECT value FROM elgg.elgg_metadata WHERE'
                           ' entity_guid=%s AND name="email"', (admin['guid'],))
            result = cursor.fetchone()
            if not result or not result['value']:
                raise RuntimeError('Elgg administrator email was not found')
            return result['value']
    finally:
        mysql.connection.close()


def usage(s: Optional[str | getopt.GetoptError] = None) -> NoReturn:
    if s:
        print("Error:", s, file=sys.stderr)
    print("Syntax: %s [options]" % sys.argv[0], file=sys.stderr)
    print(__doc__, file=sys.stderr)
    sys.exit(1)


def main() -> None:
    opts = ''
    try:
        opts, args = getopt.gnu_getopt(sys.argv[1:], "h",
                                       ['help', 'pass=', 'email=', 'domain='])
    except getopt.GetoptError as e:
        usage(e)

    email = ""
    domain = ""
    password = ""
    for opt, val in opts:
        if opt in ('-h', '--help'):
            usage()
        elif opt == '--pass':
            password = val
        elif opt == '--email':
            email = val
        elif opt == '--domain':
            domain = val

    action = 'all'
    if os.environ.get('_TURNKEY_RECONFIGURE'):
        d = Dialog('TurnKey Linux - Reconfigure')
        action = d.menu('Elgg settings', 'Choose the setting to change.',
                        [('address', 'Site address'),
                         ('email', 'Administrator email'),
                         ('password', 'Administrator password')])
        if action not in ('address', 'email', 'password'):
            raise RuntimeError('No Elgg setting was selected')
        password = email = domain = ''

    if action in ('all', 'password'):
        while not password:
            if 'd' not in locals():
                d = Dialog('TurnKey Linux - First boot configuration')
            password = d.get_password(
                "Elgg Password",
                "Enter new password for the Elgg administrator account.")

    previous_email = None
    if action in ('all', 'email') and not email:
        if 'd' not in locals():
            d = Dialog('TurnKey Linux - First boot configuration')

        if os.environ.get('_TURNKEY_RECONFIGURE'):
            previous_email = current_admin_email()
        email = d.get_email(
            "Elgg Email",
            "Enter email address for the Elgg 'admin' account.",
            previous_email or inithooks_cache.read('APP_EMAIL') or "admin@example.com")

    if domain.upper() == 'DEFAULT' and os.environ.get('_TURNKEY_INIT') and sys.stdin.isatty():
        domain = ''
    if action in ('all', 'address') and not domain:
        if 'd' not in locals():
            d = Dialog('TurnKey Linux - First boot configuration')
        current, _ = site_address(inithooks_cache.read('APP_DOMAIN') or '')
        while True:
            value = d.get_input(
                "Elgg address",
                "Enter the hostname or IP address people will use to open the "
                "site. Elgg uses HTTPS. Change this later in Advanced Menu > Reconfigure.",
                current or '')
            domain, error = site_address(value)
            if not error:
                break
            d.error(error)
    elif action in ('all', 'address'):
        domain, error = site_address(domain)
        if error:
            print('Invalid Elgg address: ' + error, file=sys.stderr)
            sys.exit(1)

    if action in ('all', 'address'):
        site = 'https://' + domain + '/'
        update_configuration('/var/www/elgg/elgg-config/settings.php',
                             r'^(\s*\$CONFIG->wwwroot\s*)=.*;$',
                             lambda match: match.group(1) + '= "' + site + '";')
        apache_conf = "/etc/apache2/sites-available/elgg.conf"
        update_configuration(apache_conf, r'^(\s*RewriteRule\s+\^/\(\.\*\)\s+)https://\S+',
                             lambda match: match.group(1) + site + '$1')
        update_configuration(apache_conf, r'^(\s*RewriteCond\s+%\{HTTP_HOST\}\s+)!\^.*\$',
                             lambda match: match.group(1) + '!^' + re.escape(domain) + '$')
        subprocess.run(["service", "apache2", "restart"], check=True)
        inithooks_cache.write('APP_DOMAIN', domain)

    if action in ('all', 'email', 'password'):
        m = MySQL()
        try:
            with m.connection.cursor() as cursor:
                cursor.execute('SELECT guid FROM elgg.elgg_entities WHERE'
                               ' type="user" AND owner_guid="0" ORDER BY guid LIMIT 1')
                admin = cursor.fetchone()
                if not admin:
                    raise RuntimeError('Elgg administrator was not found')
                admin_guid = admin['guid']
                if action in ('all', 'password'):
                    salt = bcrypt.gensalt(10)
                    hashpass = bcrypt.hashpw(password.encode('utf8'), salt)
                    cursor.execute(
                        'UPDATE elgg.elgg_metadata SET value=%s WHERE entity_guid=%s'
                        ' AND name="password_hash"', (hashpass, admin_guid))
                if action in ('all', 'email') and email != previous_email:
                    cursor.execute(
                        'UPDATE elgg.elgg_metadata SET value=%s WHERE entity_guid=%s'
                        ' AND name="email"', (email, admin_guid))
                    if action == 'all':
                        cursor.execute(
                            'UPDATE elgg.elgg_metadata SET value=%s WHERE entity_guid=1'
                            ' AND name="email"', (email,))
            m.connection.commit()
        finally:
            m.connection.close()
        if action in ('all', 'email'):
            inithooks_cache.write('APP_EMAIL', email)


if __name__ == "__main__":
    main()
