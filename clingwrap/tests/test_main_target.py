import os
import tempfile
from unittest import mock

import testtools
from click.testing import CliRunner

from clingwrap import main


# Names of the configurations shipped in clingwrap/examples/. These are the
# names the documentation tells people to pass to --target, and they are what
# pyproject.toml's package-data entry ships, so a test which invented its own
# name would not notice the packaging breaking.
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
        with open(path, 'w') as f:
            f.write(content)

        return path


class ReadBuiltinTargetTestCase(testtools.TestCase):
    """The built-in examples must be readable through importlib.resources.

    This is the regression test for issue #96: the old implementation asked
    importlib.resources.path() for the examples *directory*, which raises
    IsADirectoryError on every Python before 3.12.
    """

    def test_every_shipped_example_is_readable(self):
        for name in SHIPPED_EXAMPLES:
            self.assertNotEqual('', main.read_builtin_target(name).strip(),
                                f'built-in example {name} read back empty')

    def test_shipped_example_is_the_file_on_disk(self):
        # Prove the resource lookup finds the real example rather than
        # anything which merely reads back, by comparing with the source tree.
        name = SHIPPED_EXAMPLES[0]
        on_disk = os.path.join(os.path.dirname(main.__file__), 'examples', f'{name}.cwd')
        with open(on_disk) as f:
            self.assertEqual(f.read(), main.read_builtin_target(name))

    def test_unknown_name_raises_target_error(self):
        e = self.assertRaises(main.TargetError, main.read_builtin_target, 'no-such-example')
        self.assertIn('no-such-example', str(e))

    def test_directory_name_is_not_a_target(self):
        # 'examples' names the directory the old code tried to open. Asking
        # for it must be an ordinary miss, not an IsADirectoryError.
        self.assertRaises(main.TargetError, main.read_builtin_target, 'examples')


class ReadTargetConfigurationTestCase(TempDirTestCase):
    def test_existing_path_is_read_verbatim(self):
        path = self.write_config('config.cwd', '---\n- name: test\n')
        self.assertEqual('---\n- name: test\n', main.read_target_configuration(path))

    def test_bare_name_resolves_to_builtin(self):
        self.assertEqual(main.read_builtin_target('shakenfist-ci-failure'),
                         main.read_target_configuration('shakenfist-ci-failure'))

    def test_a_path_beats_a_builtin_of_the_same_name(self):
        # A file which exists always wins, even where its name collides with
        # a built-in: this is how the CI playbooks ship their own .cwd.
        path = self.write_config('shakenfist-ci-failure.cwd', '---\n- name: mine\n')
        self.assertEqual('---\n- name: mine\n', main.read_target_configuration(path))

    def test_missing_path_reports_the_missing_file(self):
        missing = os.path.join(self.tempdir, 'absent.cwd')
        e = self.assertRaises(main.TargetError, main.read_target_configuration, missing)
        self.assertIn(missing, str(e))
        self.assertIn('does not exist', str(e))

    def test_missing_bare_name_reports_both_readings(self):
        # A bare name which is neither a file nor a built-in: the message has
        # to cover both, because the user may have meant either.
        e = self.assertRaises(main.TargetError, main.read_target_configuration, 'typo')
        self.assertIn('typo', str(e))
        self.assertIn('built-in', str(e))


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
        """Invoke gather, returning (result, configuration text it resolved)."""
        seen = []

        def record(cmds, *args, **kwargs):
            seen.append(cmds)
            raise self.Parsed()

        with mock.patch.object(main.yaml, 'load', side_effect=record):
            result = self.runner.invoke(
                main.gather, ['--target', target, '--output', self.output])

        return result, (seen[0] if seen else None)

    def test_output_is_required(self):
        result = self.runner.invoke(main.gather, ['--target', 'shakenfist-ci-failure'])
        self.assertEqual(1, result.exit_code)
        self.assertIn('--output', result.output)

    def test_bad_target_exits_one_with_a_message(self):
        result, parsed = self.invoke_stopping_at_parse('no-such-example')
        self.assertEqual(1, result.exit_code)
        self.assertIsNone(parsed, 'gather() parsed a configuration it could not resolve')
        self.assertIn('no-such-example', result.output)
        # The old code printed an uninterpolated '{target_path}' here.
        self.assertNotIn('{', result.output)

    def test_builtin_target_reaches_configuration_parsing(self):
        # The crash in issue #96 happened before gather() ever parsed the
        # configuration, so getting the built-in's text this far is the point.
        result, parsed = self.invoke_stopping_at_parse('shakenfist-ci-failure')
        self.assertIsInstance(result.exception, self.Parsed)
        self.assertEqual(main.read_builtin_target('shakenfist-ci-failure'), parsed)

    def test_file_target_reaches_configuration_parsing(self):
        path = self.write_config('config.cwd', '---\n- name: test\n')
        result, parsed = self.invoke_stopping_at_parse(path)
        self.assertIsInstance(result.exception, self.Parsed)
        self.assertEqual('---\n- name: test\n', parsed)
