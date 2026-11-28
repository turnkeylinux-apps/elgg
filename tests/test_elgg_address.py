#!/usr/bin/python3
"""Check first-use addresses and generated Elgg/Apache configuration."""

import importlib.util
from pathlib import Path
import re
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.modules['bcrypt'] = types.ModuleType('bcrypt')
inithooks = types.ModuleType('libinithooks')
inithooks.inithooks_cache = object()
sys.modules['libinithooks'] = inithooks
dialog = types.ModuleType('libinithooks.dialog_wrapper')
dialog.Dialog = object
sys.modules['libinithooks.dialog_wrapper'] = dialog
mysql = types.ModuleType('mysqlconf')
mysql.MySQL = object
sys.modules['mysqlconf'] = mysql
spec = importlib.util.spec_from_file_location(
    'elgg_init', ROOT / 'overlay/usr/lib/inithooks/bin/elgg.py')
elgg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(elgg)


class AddressTests(unittest.TestCase):
    def test_valid_addresses(self):
        for raw, expected in [('wiki.test', 'wiki.test'),
                              ('localhost', 'localhost'),
                              ('www.example.com', 'www.example.com'),
                              ('https://Wiki.test:443/', 'wiki.test'),
                              ('192.0.2.7:8443', '192.0.2.7:8443'),
                              ('[2001:db8::1]:8443', '[2001:db8::1]:8443')]:
            with self.subTest(raw=raw):
                self.assertEqual(elgg.site_address(raw), (expected, None))

    def test_invalid_addresses(self):
        for raw in ('', 'DEFAULT', 'http://wiki.test',
                    'https://user@wiki.test', 'wiki.test/path', 'wiki.test:0',
                    'wiki.test?x=1', 'wiki.test:65536', 'bad;host'):
            with self.subTest(raw=raw):
                self.assertIsNotNone(elgg.site_address(raw)[1])

    def test_configured_redirect_preserves_application_rewrites(self):
        original = (ROOT / 'overlay/etc/apache2/sites-available/elgg.conf').read_text()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'elgg.conf'
            path.write_text(original)
            address = '192.0.2.7:8443'
            elgg.update_configuration(str(path),
                r'^(\s*RewriteRule\s+\^/\(\.\*\)\s+)https://\S+',
                lambda match: match.group(1) + 'https://' + address + '/$1')
            elgg.update_configuration(str(path),
                r'^(\s*RewriteCond\s+%\{HTTP_HOST\}\s+)!\^.*\$',
                lambda match: match.group(1) + '!^' + re.escape(address) + '$')
            result = path.read_text()
            self.assertEqual(result.count('https://' + address + '/$1'), 2)
            self.assertIn('RewriteCond %{HTTP_HOST} !^192\\.0\\.2\\.7:8443$', result)
            self.assertIn('RewriteCond %{HTTPS} !=on', result)
            self.assertIn('RewriteRule ^(.*)$ index.php [QSA,L]', result)

    def test_missing_configuration_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'settings.php'
            path.write_text('<?php\n')
            with self.assertRaises(RuntimeError):
                elgg.update_configuration(str(path), r'^\$CONFIG->wwwroot', 'x')

    def test_site_root_updated(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'settings.php'
            path.write_text('<?php\n$CONFIG->wwwroot = "https://www.example.com/";\n')
            elgg.update_configuration(str(path), r'^(\s*\$CONFIG->wwwroot\s*)=.*;$',
                                      lambda match: match.group(1) + '= "https://wiki.test/";')
            self.assertEqual(path.read_text(), '<?php\n$CONFIG->wwwroot = "https://wiki.test/";\n')

    def test_reconfigure_preserves_live_email_and_site_setting(self):
        dialog_instance = mock.Mock()
        dialog_instance.menu.return_value = 'email'
        dialog_instance.get_password.return_value = 'synthetic-password'
        dialog_instance.get_email.side_effect = lambda title, text, default: default
        dialog_instance.get_input.side_effect = lambda title, text, default: default
        cache = mock.Mock()
        cache.read.side_effect = lambda key: {
            'APP_EMAIL': 'stale@site.test', 'APP_DOMAIN': 'site.test'
        }[key]
        database = mock.MagicMock()
        cursor = database.connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect = [
            {'guid': 7}, {'value': 'live@site.test'}, {'guid': 7}]
        with mock.patch.object(elgg, 'Dialog', return_value=dialog_instance), \
             mock.patch.object(elgg, 'inithooks_cache', cache), \
             mock.patch.object(elgg, 'MySQL', return_value=database), \
             mock.patch.object(elgg, 'update_configuration'), \
             mock.patch.object(elgg.subprocess, 'run'), \
             mock.patch.object(elgg.bcrypt, 'gensalt', return_value=b'salt', create=True), \
             mock.patch.object(elgg.bcrypt, 'hashpw', return_value=b'hash', create=True), \
             mock.patch.object(sys, 'argv', ['elgg.py']), \
             mock.patch.dict(elgg.os.environ, {'_TURNKEY_RECONFIGURE': '1'}):
            elgg.main()
        self.assertEqual(dialog_instance.get_email.call_args.args[2], 'live@site.test')
        self.assertFalse(any('UPDATE' in args.args[0] and 'name="email"' in args.args[0]
                             for args in cursor.execute.call_args_list))
        cache.write.assert_any_call('APP_EMAIL', 'live@site.test')

    def test_reconfigure_changed_email_preserves_site_sender(self):
        dialog_instance = mock.Mock()
        dialog_instance.menu.return_value = 'email'
        dialog_instance.get_password.return_value = 'synthetic-password'
        dialog_instance.get_email.return_value = 'new@site.test'
        dialog_instance.get_input.return_value = 'site.test'
        cache = mock.Mock()
        cache.read.return_value = 'site.test'
        database = mock.MagicMock()
        cursor = database.connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect = [
            {'guid': 7}, {'value': 'live@site.test'}, {'guid': 7}]
        with mock.patch.object(elgg, 'Dialog', return_value=dialog_instance), \
             mock.patch.object(elgg, 'inithooks_cache', cache), \
             mock.patch.object(elgg, 'MySQL', return_value=database), \
             mock.patch.object(elgg, 'update_configuration'), \
             mock.patch.object(elgg.subprocess, 'run'), \
             mock.patch.object(elgg.bcrypt, 'gensalt', return_value=b'salt', create=True), \
             mock.patch.object(elgg.bcrypt, 'hashpw', return_value=b'hash', create=True), \
             mock.patch.object(sys, 'argv', ['elgg.py']), \
             mock.patch.dict(elgg.os.environ, {'_TURNKEY_RECONFIGURE': '1'}):
            elgg.main()
        cursor.execute.assert_any_call(
            'UPDATE elgg.elgg_metadata SET value=%s WHERE entity_guid=%s AND name="email"',
            ('new@site.test', 7))
        self.assertFalse(any('UPDATE' in call.args[0] and 'entity_guid=1' in call.args[0]
                             and 'name="email"' in call.args[0]
                             for call in cursor.execute.call_args_list))

    def test_firstboot_sets_administrator_and_site_email(self):
        database = mock.MagicMock()
        cursor = database.connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect = [{'guid': 7}, {'name': 'password_hash'}]
        with mock.patch.object(elgg, 'inithooks_cache', mock.Mock()), \
             mock.patch.object(elgg, 'MySQL', return_value=database), \
             mock.patch.object(elgg, 'update_configuration'), \
             mock.patch.object(elgg.subprocess, 'run'), \
             mock.patch.object(elgg.bcrypt, 'gensalt', return_value=b'salt', create=True), \
             mock.patch.object(elgg.bcrypt, 'hashpw', return_value=b'hash', create=True), \
             mock.patch.object(sys, 'argv', ['elgg.py', '--pass=synthetic',
                                           '--email=owner@site.test', '--domain=site.test']), \
             mock.patch.dict(elgg.os.environ, {}, clear=True):
            elgg.main()
        cursor.execute.assert_any_call(
            'UPDATE elgg.elgg_metadata SET value=%s WHERE entity_guid=%s AND name="email"',
            ('owner@site.test', 7))
        cursor.execute.assert_any_call(
            'UPDATE elgg.elgg_metadata SET value=%s WHERE entity_guid=1 AND name="email"',
            ('owner@site.test',))

    def test_address_reconfigure_does_not_change_credentials(self):
        dialog_instance = mock.Mock()
        dialog_instance.menu.return_value = 'address'
        dialog_instance.get_input.return_value = 'site.test'
        cache = mock.Mock()
        cache.read.return_value = 'site.test'
        with mock.patch.object(elgg, 'Dialog', return_value=dialog_instance), \
             mock.patch.object(elgg, 'inithooks_cache', cache), \
             mock.patch.object(elgg, 'MySQL') as database, \
             mock.patch.object(elgg, 'update_configuration'), \
             mock.patch.object(elgg.subprocess, 'run'), \
             mock.patch.object(sys, 'argv', ['elgg.py']), \
             mock.patch.dict(elgg.os.environ, {'_TURNKEY_RECONFIGURE': '1'}):
            elgg.main()
        database.assert_not_called()
        dialog_instance.get_password.assert_not_called()
        dialog_instance.get_email.assert_not_called()


if __name__ == '__main__':
    unittest.main()
