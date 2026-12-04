"""A deployment package must support database setup and exclude local secrets."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

LAN = Path(__file__).resolve().parents[2] / 'deploy/lan'
sys.path.insert(0, str(LAN))
spec = importlib.util.spec_from_file_location('lan_package_test', LAN / 'package.py')
packager = importlib.util.module_from_spec(spec)
spec.loader.exec_module(packager)


class LanPackageTest(unittest.TestCase):
    def test_setup_inputs_are_included_and_private_data_is_excluded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'source'
            files = {
                'README.md': 'usage', 'pom.xml': '<project/>',
                'config/application.properties': 'proxy.port=8080',
                'lib/postgresql-42.7.14.jar': 'driver',
                'db/migrations/V001__shop.sql': 'CREATE TABLE products(id int);',
                'db/migrations/V002__store.sql': 'CREATE TABLE st_orders(id int);',
                'target/standalone/classes/Main.class': 'class',
                '.env.store': 'private-password', '.shop/admin-access.txt': 'private-admin',
                'shared-files/customer.pdf': 'private-document',
            }
            for name, value in files.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(value, encoding='utf-8')
            output = Path(tmp) / 'output' / 'node.zip'
            with patch.object(packager, 'ROOT', root), patch.object(packager, 'build_id', return_value='fixture'), contextlib.redirect_stdout(io.StringIO()):
                packager.package(output)
            with zipfile.ZipFile(output) as archive:
                for name in ('db/migrations/V001__shop.sql', 'db/migrations/V002__store.sql'):
                    self.assertEqual(archive.read(name).decode(), files[name])
                for name in ('.env.store', '.shop/admin-access.txt', 'shared-files/customer.pdf'):
                    self.assertNotIn(name, archive.namelist())
                manifest = json.loads(archive.read('BUILD-MANIFEST.json'))
                self.assertIn('db/migrations/V001__shop.sql', manifest['files'])
