import io
import os
import textwrap
import warnings
import zipfile

from click.testing import CliRunner

from clingwrap import main

from clingwrap.tests.test_main_target import TempDirTestCase


class BundleWriterTestCase(TempDirTestCase):
    """Member names, and what happens when two jobs want the same one."""

    def setUp(self):
        super().setUp()

        self.output = io.BytesIO()
        self.logged = []

    def writer(self, archive):
        return main.BundleWriter(archive, self.logged.append)

    def test_a_distinct_name_is_stored_as_given(self):
        with zipfile.ZipFile(self.output, 'w') as archive:
            self.assertEqual('etc/a.conf',
                             self.writer(archive).writestr('etc/a.conf', 'a'))
        self.assertEqual([], self.logged)

    def test_a_repeated_name_is_suffixed(self):
        with zipfile.ZipFile(self.output, 'w') as archive:
            writer = self.writer(archive)
            self.assertEqual('etc/a.conf', writer.writestr('etc/a.conf', 'a'))
            self.assertEqual('etc/a.conf.1', writer.writestr('etc/a.conf', 'b'))
            self.assertEqual('etc/a.conf.2', writer.writestr('etc/a.conf', 'c'))

    def test_no_data_is_lost_to_a_collision(self):
        with zipfile.ZipFile(self.output, 'w') as archive:
            writer = self.writer(archive)
            writer.writestr('etc/a.conf', 'first')
            writer.writestr('etc/a.conf', 'second')

        with zipfile.ZipFile(self.output) as archive:
            self.assertEqual(b'first', archive.read('etc/a.conf'))
            self.assertEqual(b'second', archive.read('etc/a.conf.1'))

    def test_the_rename_is_logged(self):
        with zipfile.ZipFile(self.output, 'w') as archive:
            writer = self.writer(archive)
            writer.writestr('etc/a.conf', 'a')
            writer.writestr('etc/a.conf', 'b')

        self.assertEqual(1, len(self.logged))
        self.assertIn('etc/a.conf was already in the bundle', self.logged[0])
        self.assertIn('stored as etc/a.conf.1', self.logged[0])

    def test_a_suffix_which_is_itself_taken_is_skipped(self):
        # A real file called "a.conf.1" must not be overwritten by the
        # renamed copy of a.conf.
        with zipfile.ZipFile(self.output, 'w') as archive:
            writer = self.writer(archive)
            writer.writestr('a.conf', 'plain')
            writer.writestr('a.conf.1', 'really called .1')
            self.assertEqual('a.conf.2', writer.writestr('a.conf', 'renamed'))

        with zipfile.ZipFile(self.output) as archive:
            self.assertEqual(b'really called .1', archive.read('a.conf.1'))

    def test_write_uniquifies_too(self):
        # FileJob uses write() on its happy path and writestr() only when a
        # file has vanished or could not be read, so both need this.
        source = os.path.join(self.tempdir, 'a.conf')
        with open(source, 'w', encoding='utf-8') as f:
            f.write('from disk')

        with zipfile.ZipFile(self.output, 'w') as archive:
            writer = self.writer(archive)
            self.assertEqual('etc/a.conf', writer.write(source, 'etc/a.conf'))
            self.assertEqual('etc/a.conf.1', writer.write(source, 'etc/a.conf'))

    def test_zipfile_no_longer_warns_about_duplicates(self):
        # The warning this replaces went to stderr, not into clingwrap.log,
        # which is why a collision could pass unnoticed.
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            with zipfile.ZipFile(self.output, 'w') as archive:
                writer = self.writer(archive)
                writer.writestr('etc/a.conf', 'a')
                writer.writestr('etc/a.conf', 'b')

        self.assertEqual(
            [], [str(w.message) for w in caught if 'Duplicate' in str(w.message)])


class CollidingJobsTestCase(TempDirTestCase):
    """Two jobs configured onto one destination, end to end."""

    def setUp(self):
        super().setUp()

        self.runner = CliRunner()
        self.output = os.path.join(self.tempdir, 'out.zip')

        self.first = os.path.join(self.tempdir, 'first.conf')
        self.second = os.path.join(self.tempdir, 'second.conf')
        for path, content in ((self.first, 'first'), (self.second, 'second')):
            with open(path, 'w', encoding='utf-8') as f:
                f.write(content)

    def test_both_files_survive_and_the_log_says_so(self):
        config = self.write_config('config.cwd', textwrap.dedent(f"""\
            ---
            - name: the first
              type: file
              source: {self.first}
              destination: etc/shared.conf
            - name: the second
              type: file
              source: {self.second}
              destination: etc/shared.conf
            """))

        result = self.runner.invoke(
            main.gather, ['--target', config, '--output', self.output])
        self.assertEqual(0, result.exit_code, result.output)

        with zipfile.ZipFile(self.output) as archive:
            self.assertEqual(b'first', archive.read('etc/shared.conf'))
            self.assertEqual(b'second', archive.read('etc/shared.conf.1'))
            log = archive.read('clingwrap.log').decode('utf-8')

        self.assertIn('etc/shared.conf was already in the bundle', log)
