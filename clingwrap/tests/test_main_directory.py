import io
import os
from pathlib import Path
import re
import tempfile
import zipfile

import testtools

from clingwrap import main


class DirectoryJobTestCase(testtools.TestCase):
    def test_destination_is_the_root_of_the_archived_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp).resolve()
            (source / 'old').mkdir()
            (source / 'app.log').write_bytes(b'current')
            (source / 'old' / 'app.log').write_bytes(b'previous')
            ignored = source / 'old' / 'debug.log'
            ignored.write_bytes(b'excluded')

            log = io.StringIO()
            output = io.BytesIO()
            with zipfile.ZipFile(output, 'w') as archive:
                job = main.DirectoryJob(
                    name='Logs', type='directory', source=str(source),
                    destination='bundle/logs', exclude=re.escape(str(ignored)),
                    log=log, zipped=archive)
                for child in job.execute():
                    main.FileJob(**child, log=log, zipped=archive).execute()

            with zipfile.ZipFile(output) as archive:
                self.assertCountEqual(
                    ['bundle/logs/app.log', 'bundle/logs/old/app.log'],
                    archive.namelist())
                self.assertEqual(b'current', archive.read('bundle/logs/app.log'))
                self.assertEqual(b'previous', archive.read('bundle/logs/old/app.log'))


class DirectorySymlinkTestCase(testtools.TestCase):
    """Symlinked files are archived as their target's contents.

    The gather therefore has to decide what a link may point at. These
    exercise that decision; FileJob is driven alongside DirectoryJob
    because the member names only exist once the files are written.
    """

    def _archive(self, source, **kwargs):
        log = io.StringIO()
        output = io.BytesIO()
        with zipfile.ZipFile(output, 'w') as archive:
            job = main.DirectoryJob(
                name='Config', type='directory', source=str(source),
                destination='etc', log=log, zipped=archive, **kwargs)
            for child in job.execute():
                main.FileJob(**child, log=log, zipped=archive).execute()
        return zipfile.ZipFile(output), log.getvalue()

    def test_symlink_resolving_inside_source_is_followed(self):
        # The shape of /etc/apache2/sites-enabled, which holds nothing
        # but links into a sibling directory.
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp).resolve()
            (source / 'sites-available').mkdir()
            (source / 'sites-enabled').mkdir()
            (source / 'sites-available' / 'site.conf').write_bytes(b'enabled')
            os.symlink('../sites-available/site.conf',
                       source / 'sites-enabled' / 'site.conf')

            archive, _ = self._archive(source)
            with archive:
                self.assertCountEqual(
                    ['etc/sites-available/site.conf',
                     'etc/sites-enabled/site.conf'],
                    archive.namelist())
                self.assertEqual(
                    b'enabled', archive.read('etc/sites-enabled/site.conf'))

    def test_symlink_resolving_outside_source_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp).resolve() / 'outside'
            outside.mkdir()
            secret = outside / 'server.key'
            secret.write_bytes(b'PRIVATE KEY')

            source = Path(tmp).resolve() / 'source'
            source.mkdir()
            (source / 'real.conf').write_bytes(b'config')
            os.symlink(secret, source / 'leak.key')

            archive, log = self._archive(source)
            with archive:
                self.assertEqual(['etc/real.conf'], archive.namelist())
            self.assertIn('Skipped symlink', log)
            self.assertIn(str(secret), log)

    def test_source_reached_through_a_symlink_still_gathers(self):
        # realpath() is applied to both sides of the containment check, so
        # a linked gather root does not reject every file beneath it.
        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp).resolve() / 'real'
            (real / 'sites-enabled').mkdir(parents=True)
            (real / 'site.conf').write_bytes(b'config')
            os.symlink('../site.conf', real / 'sites-enabled' / 'site.conf')
            linked = Path(tmp).resolve() / 'linked'
            os.symlink(real, linked)

            # The link below resolves into real/, while the gather was
            # asked for linked/, so only resolving both sides keeps it.
            archive, _ = self._archive(linked)
            with archive:
                self.assertCountEqual(
                    ['etc/site.conf', 'etc/sites-enabled/site.conf'],
                    archive.namelist())

    def test_sibling_sharing_a_name_prefix_is_outside_source(self):
        # commonpath compares whole components; a string prefix test
        # would treat source-extra as inside source.
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp).resolve() / 'source'
            source.mkdir()
            extra = Path(tmp).resolve() / 'source-extra'
            extra.mkdir()
            (extra / 'secret.conf').write_bytes(b'PRIVATE')
            os.symlink(extra / 'secret.conf', source / 'leak.conf')

            archive, log = self._archive(source)
            with archive:
                self.assertEqual([], archive.namelist())
            self.assertIn('Skipped symlink', log)

    def test_symlinked_directory_is_not_descended_but_is_logged(self):
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp).resolve() / 'outside'
            outside.mkdir()
            (outside / 'secret.conf').write_bytes(b'PRIVATE')

            source = Path(tmp).resolve() / 'source'
            source.mkdir()
            (source / 'real.conf').write_bytes(b'config')
            os.symlink(outside, source / 'elsewhere')

            archive, log = self._archive(source)
            with archive:
                self.assertEqual(['etc/real.conf'], archive.namelist())
            self.assertIn('Not descending symlinked directory', log)
            self.assertIn(f'-> {outside}', log)
