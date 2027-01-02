import io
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
