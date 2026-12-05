import importlib.resources
import os
import subprocess
import sys
import tempfile
from unittest import mock

import testtools
from click.testing import CliRunner

from clingwrap import main


# Names of the configurations shipped in clingwrap/examples/. These are the
# names the documentation tells people to pass to --target, and they are what
# pyproject.toml's package-data entry ships, so a test which invented its own
# name would not notice the packaging breaking. Written out rather than
# derived for that reason, and held to the directory's real contents by
# test_the_shipped_examples_are_exactly_this_list below.
SHIPPED_EXAMPLES = ['openstack-kolla-ansible', 'shakenfist-ci-failure']


class TempDirTestCase(testtools.TestCase):
    """Base class providing a temporary directory which is cleaned up."""

    def setUp(self):
        super().setUp()

        self._tempdir = tempfile.TemporaryDirectory(prefix='clingwrap-tests')
        self.addCleanup(self._tempdir.cleanup)
        self.tempdir = self._tempdir.name

    def write_config(self, name, content):
        path = os.path.join(self.tempdir, name)
        with open(path, 'w', encoding='utf-8') as f:
            f.write(content)

        return path

    def chdir_tempdir(self):
        """Run the remainder of the test from the temporary directory."""
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.tempdir)


class ReadBuiltinTargetTestCase(testtools.TestCase):
    """The built-in examples must be readable through importlib.resources.

    This is the regression test for issue #96: the old implementation asked
    importlib.resources.path() for the examples *directory*, which raises
    IsADirectoryError on every Python before 3.12.
    """

    def test_the_shipped_examples_are_exactly_this_list(self):
        # Keeps the hand-written list honest in both directions: deleting or
        # renaming an example already failed the tests which read it, but
        # adding one would otherwise go untested and nothing would say so.
        # The whole directory listing is compared rather than the .cwd files
        # in it, so a stray file under package-data's examples/*.cwd glob
        # shows up here too.
        examples = importlib.resources.files('clingwrap') / 'examples'
        self.assertEqual(
            sorted(f'{name}.cwd' for name in SHIPPED_EXAMPLES),
            sorted(entry.name for entry in examples.iterdir()))

    def test_every_shipped_example_is_readable(self):
        for name in SHIPPED_EXAMPLES:
            self.assertNotEqual('', main.read_builtin_target(name).strip(),
                                f'built-in example {name} read back empty')

    def test_shipped_example_is_the_file_on_disk(self):
        # Prove the resource lookup finds the real example rather than
        # anything which merely reads back, by comparing with the source tree.
        name = SHIPPED_EXAMPLES[0]
        on_disk = os.path.join(os.path.dirname(main.__file__), 'examples',
                               f'{name}.cwd')
        with open(on_disk, encoding='utf-8') as f:
            self.assertEqual(f.read(), main.read_builtin_target(name))

    def test_unknown_name_raises_target_error(self):
        e = self.assertRaises(main.TargetError, main.read_builtin_target,
                              'no-such-example')
        self.assertIn('no-such-example', str(e))

    def test_directory_name_is_not_a_target(self):
        # 'examples' names the directory the old code tried to open. Asking
        # for it must be an ordinary miss, not an IsADirectoryError.
        self.assertRaises(main.TargetError, main.read_builtin_target,
                          'examples')

    def test_a_name_which_is_a_path_is_refused(self):
        # The lookup is a path join for a filesystem-backed package, so a
        # name containing a separator would read outside the examples
        # directory. The first of these resolves to a real example by a
        # route out of and back into examples/, so it would succeed rather
        # than miss if the name were not validated.
        for name in ['../examples/shakenfist-ci-failure', '..', '.', '',
                     os.path.join('sub', 'dir')]:
            e = self.assertRaises(main.TargetError,
                                  main.read_builtin_target, name)
            self.assertIn('bare name', str(e))


class ReadTargetConfigurationTestCase(TempDirTestCase):
    def test_existing_path_is_read_verbatim(self):
        path = self.write_config('config.cwd', '---\n- name: test\n')
        self.assertEqual('---\n- name: test\n',
                         main.read_target_configuration(path))

    def test_bare_name_resolves_to_builtin(self):
        self.assertEqual(
            main.read_builtin_target('shakenfist-ci-failure'),
            main.read_target_configuration('shakenfist-ci-failure'))

    def test_a_file_beats_a_builtin_only_when_named_exactly(self):
        # The collision the documentation describes, run where it can
        # actually happen: a target with no separator in it, in the working
        # directory. An absolute path would not test this, because the
        # separator branch returns before the built-ins are consulted at
        # all. Matching is literal, so the local file wins for the name it
        # really has, and the built-in is still reached by its bare name.
        self.write_config('shakenfist-ci-failure.cwd', '---\n- name: mine\n')
        self.chdir_tempdir()
        self.assertEqual(
            '---\n- name: mine\n',
            main.read_target_configuration('shakenfist-ci-failure.cwd'))
        self.assertEqual(
            main.read_builtin_target('shakenfist-ci-failure'),
            main.read_target_configuration('shakenfist-ci-failure'))

    def test_missing_path_reports_the_missing_file(self):
        missing = os.path.join(self.tempdir, 'absent.cwd')
        e = self.assertRaises(main.TargetError,
                              main.read_target_configuration, missing)
        self.assertIn(missing, str(e))
        self.assertIn('does not exist', str(e))

    def test_missing_bare_name_reports_both_readings(self):
        # A bare name which is neither a file nor a built-in: the message has
        # to cover both, because the user may have meant either.
        e = self.assertRaises(main.TargetError,
                              main.read_target_configuration, 'typo')
        self.assertIn('typo', str(e))
        self.assertIn('neither an existing file', str(e))
        self.assertIn('built-in configuration', str(e))
        # The combined message is the general one, so the specific miss is
        # chained rather than discarded: a caller which catches TargetError
        # can still tell which of the two readings failed and how.
        self.assertIn('No built-in configuration named typo',
                      str(e.__cause__))

    def test_directory_target_reports_a_directory(self):
        # Issue #96 in another guise: a directory handed to a file-reading
        # API. open() raises IsADirectoryError, which nothing catches.
        e = self.assertRaises(main.TargetError,
                              main.read_target_configuration, self.tempdir)
        self.assertIn(self.tempdir, str(e))
        self.assertIn('is a directory', str(e))

    def test_non_regular_file_target_is_refused(self):
        # A fifo exists and is not a directory, and reading one would block
        # rather than fail, so the shape is checked before open().
        path = os.path.join(self.tempdir, 'fifo.cwd')
        os.mkfifo(path)
        e = self.assertRaises(main.TargetError,
                              main.read_target_configuration, path)
        self.assertIn('not a regular file', str(e))

    def test_unreadable_target_reports_the_read_failure(self):
        path = self.write_config('secret.cwd', '---\n- name: test\n')
        os.chmod(path, 0)
        if os.access(path, os.R_OK):
            self.skipTest('this user ignores file permissions')

        e = self.assertRaises(main.TargetError,
                              main.read_target_configuration, path)
        self.assertIn('could not be read', str(e))
        self.assertIsInstance(e.__cause__, OSError)

    def test_configurations_are_decoded_as_utf8_whatever_the_locale(self):
        # A diagnostics tool is run from init scripts, cron and CI
        # containers, where the locale encoding is ASCII and a non-ASCII
        # configuration would fail to decode. The tox environment sets a
        # UTF-8 locale, so the only way to exercise that is to read in a
        # child with the locale cleared; the child asserts its own
        # encoding first, so this cannot pass by reading under UTF-8
        # after all. Both readings are covered: the shipped examples are
        # ASCII, so the built-in path is pointed at a non-ASCII stand-in.
        content = '---\n- name: caf\u00e9\n'
        path = self.write_config('accented.cwd', content)
        examples = os.path.join(self.tempdir, 'pkg', 'examples')
        os.makedirs(examples)
        with open(os.path.join(examples, 'accented.cwd'), 'w',
                  encoding='utf-8') as f:
            f.write(content)

        script = (
            'import locale, pathlib, sys\n'
            'encoding = locale.getpreferredencoding(False).lower()\n'
            'assert encoding in ("ascii", "us-ascii",\n'
            '                    "ansi_x3.4-1968"), encoding\n'
            'from unittest import mock\n'
            'from clingwrap import main\n'
            'read = [main.read_target_configuration(sys.argv[1])]\n'
            'with mock.patch.object(main.importlib.resources, "files",\n'
            '                       return_value=pathlib.Path(sys.argv[2])):\n'
            '    read.append(main.read_builtin_target("accented"))\n'
            'sys.stdout.buffer.write("\\x00".join(read).encode("utf-8"))\n')
        env = dict(
            os.environ, LC_ALL='C', LANG='C', LANGUAGE='',
            PYTHONUTF8='0', PYTHONCOERCECLOCALE='0',
            PYTHONPATH=os.path.dirname(os.path.dirname(main.__file__)))

        proc = subprocess.run(
            [sys.executable, '-c', script, path,
             os.path.join(self.tempdir, 'pkg')],
            env=env, timeout=120, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE)
        self.assertEqual(0, proc.returncode,
                         proc.stderr.decode('utf-8', 'replace'))
        self.assertEqual([content, content],
                         proc.stdout.decode('utf-8').split('\x00'))


class GatherTargetCliTestCase(TempDirTestCase):
    """--target handling as the CLI exposes it.

    Executing a bundle runs shell commands against the host, which a unit
    test must not do, so these stop gather() at the point where it parses
    the configuration it resolved.
    """

    class Parsed(Exception):
        """Raised in place of parsing, to stop gather() before it executes."""

    def setUp(self):
        super().setUp()

        self.runner = CliRunner()
        self.output = os.path.join(self.tempdir, 'out.zip')

    def invoke_stopping_at_parse(self, target):
        """Invoke gather, returning (result, the text it resolved)."""
        seen = []

        def record(cmds, *args, **kwargs):
            seen.append(cmds)
            raise self.Parsed()

        with mock.patch.object(main.yaml, 'load', side_effect=record):
            result = self.runner.invoke(
                main.gather, ['--target', target, '--output', self.output])

        return result, (seen[0] if seen else None)

    def test_output_is_required(self):
        result = self.runner.invoke(
            main.gather, ['--target', 'shakenfist-ci-failure'])
        self.assertEqual(1, result.exit_code)
        self.assertIn('--output', result.output)

    def test_bad_target_exits_one_with_a_message(self):
        result, parsed = self.invoke_stopping_at_parse('no-such-example')
        self.assertEqual(1, result.exit_code)
        self.assertIsNone(
            parsed, 'gather() parsed a configuration it could not resolve')
        self.assertIn('no-such-example', result.output)
        # The old code printed an uninterpolated '{target_path}' here.
        self.assertNotIn('{', result.output)

    def test_builtin_target_reaches_configuration_parsing(self):
        # The crash in issue #96 happened before gather() ever parsed the
        # configuration, so getting the built-in's text this far is the point.
        result, parsed = self.invoke_stopping_at_parse('shakenfist-ci-failure')
        self.assertIsInstance(result.exception, self.Parsed)
        self.assertEqual(main.read_builtin_target('shakenfist-ci-failure'),
                         parsed)

    def test_file_target_reaches_configuration_parsing(self):
        path = self.write_config('config.cwd', '---\n- name: test\n')
        result, parsed = self.invoke_stopping_at_parse(path)
        self.assertIsInstance(result.exception, self.Parsed)
        self.assertEqual('---\n- name: test\n', parsed)
