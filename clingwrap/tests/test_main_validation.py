import os
import textwrap
from unittest import mock
import zipfile

import testtools
from click.testing import CliRunner

from clingwrap import main

from clingwrap.tests.test_main_target import TempDirTestCase


class ValidateJobTestCase(testtools.TestCase):
    """One job definition at a time.

    These are the shapes which used to escape process_job()'s try block
    and end the entire collection, plus the one which was caught but only
    after several directories of a walk had gone by.
    """

    def test_a_sound_job_has_no_problems(self):
        self.assertEqual([], main.validate_job(
            {'name': 'x', 'type': 'file', 'source': '/etc/hosts',
             'destination': 'etc/hosts'}))

    def test_a_missing_type_is_reported_alone(self):
        # Without a type there is nothing to look the required fields up
        # in, so reporting anything else would be guesswork.
        self.assertEqual(['job has no type'], main.validate_job({'name': 'x'}))

    def test_an_unknown_type_names_the_known_ones(self):
        problems = main.validate_job({'name': 'x', 'type': 'nonsense'})
        self.assertEqual(1, len(problems))
        self.assertIn('unknown type "nonsense"', problems[0])
        for known in ('directory', 'file', 'shell', 'shell_emitter'):
            self.assertIn(known, problems[0])

    def test_a_job_which_is_not_a_mapping_is_reported(self):
        self.assertEqual(['job is a str, expected a mapping'],
                         main.validate_job('- name: indented wrongly'))

    def test_a_type_which_is_not_a_string_is_reported(self):
        # A mapping is unhashable, so this used to raise TypeError out of
        # the JOB_MAP lookup rather than being reported as a problem.
        self.assertEqual(
            ['job type is a dict, expected a string'],
            main.validate_job({'name': 'x', 'type': {'class': 'file'}}))

    def test_a_directory_job_needs_a_destination(self):
        self.assertEqual(
            ['directory job has no destination'],
            main.validate_job(
                {'name': 'x', 'type': 'directory', 'source': '/etc'}))

    def test_an_explicit_null_destination_counts_as_absent(self):
        self.assertEqual(
            ['directory job has no destination'],
            main.validate_job({'name': 'x', 'type': 'directory',
                               'source': '/etc', 'destination': None}))

    def test_a_shell_emitter_job_needs_no_destination(self):
        # It writes nothing itself, it only yields further jobs, and none
        # of the shipped examples give it a destination.
        self.assertEqual([], main.validate_job(
            {'name': 'x', 'type': 'shell_emitter', 'command': 'true'}))

    def test_every_missing_field_is_reported_at_once(self):
        problems = main.validate_job({'type': 'file'})
        self.assertEqual(
            ['file job has no name', 'file job has no destination',
             'file job has no source'],
            problems)


class ExcludeProblemsTestCase(testtools.TestCase):
    def test_the_shipped_patterns_compile(self):
        self.assertEqual(
            [], main.exclude_problems('([hsv]d[ac-z]|nvme[0-9]|sc-.*)'))

    def test_a_glob_is_reported_as_a_bad_regex(self):
        # The likeliest mistake by a long way: exclude takes a regular
        # expression, and "*.lock" is the glob an operator reaches for.
        problems = main.exclude_problems('*.lock')
        self.assertEqual(1, len(problems))
        self.assertIn('not a valid regular expression', problems[0])
        self.assertIn('*.lock', problems[0])

    def test_an_unterminated_group_is_reported(self):
        self.assertIn('not a valid regular expression',
                      main.exclude_problems('(unclosed')[0])

    def test_an_exclude_which_is_not_a_string_is_reported(self):
        self.assertEqual(['exclude is a int, expected a string'],
                         main.exclude_problems(42))

    def test_validate_job_names_the_job_type(self):
        problems = main.validate_job(
            {'name': 'x', 'type': 'directory', 'source': '/etc',
             'destination': 'etc', 'exclude': '(bad'})
        self.assertEqual(1, len(problems))
        self.assertTrue(problems[0].startswith('directory exclude pattern'),
                        problems[0])

    def test_a_job_with_no_exclude_is_fine(self):
        self.assertEqual([], main.validate_job(
            {'name': 'x', 'type': 'directory', 'source': '/etc',
             'destination': 'etc'}))


class DestinationProblemsTestCase(testtools.TestCase):
    """Destinations which would not stay inside the extraction directory.

    After #185 the destination is used verbatim as the member-name
    prefix, so this is the only author-supplied way left to build a name
    which escapes on extraction.
    """

    def test_a_relative_destination_is_accepted(self):
        self.assertEqual([], main.destination_problems('etc/apache2'))

    def test_an_absolute_destination_is_rejected(self):
        problems = main.destination_problems('/etc/apache2')
        self.assertEqual(1, len(problems))
        self.assertIn('absolute path', problems[0])

    def test_a_windows_absolute_destination_is_rejected(self):
        # Matched directly rather than through os.path, because the
        # machine which extracts the bundle need not be the one which
        # collected it.
        self.assertIn('absolute path',
                      main.destination_problems('\\\\server\\share')[0])

    def test_a_drive_letter_is_rejected(self):
        self.assertIn('drive letter', main.destination_problems('C:/x')[0])

    def test_a_dotdot_component_is_rejected(self):
        for destination in ('..', 'a/../../b', 'a/..', '../b'):
            problems = main.destination_problems(destination)
            self.assertEqual(1, len(problems), destination)
            self.assertIn('".." component', problems[0])

    def test_dotdot_inside_a_name_is_accepted(self):
        # A file really can be called "..banner", and rejecting it would
        # be a false positive an operator could not work around.
        self.assertEqual([], main.destination_problems('a/..banner'))

    def test_an_empty_destination_is_rejected(self):
        self.assertEqual(['destination is empty'],
                         main.destination_problems(''))

    def test_a_destination_which_is_not_a_string_is_rejected(self):
        self.assertEqual(['destination is a int, expected a string'],
                         main.destination_problems(42))

    def test_validate_job_names_the_job_type(self):
        self.assertEqual(
            ['directory destination "/etc" is an absolute path, which some '
             'unzip implementations extract outside the target directory'],
            main.validate_job({'name': 'x', 'type': 'directory',
                               'source': '/etc', 'destination': '/etc'}))

    def test_a_shell_emitter_without_a_destination_is_still_fine(self):
        self.assertEqual([], main.validate_job(
            {'name': 'x', 'type': 'shell_emitter', 'command': 'true'}))


class ValidateConfigurationTestCase(testtools.TestCase):
    def test_the_shipped_examples_validate(self):
        for name in ('openstack-kolla-ansible', 'shakenfist-ci-failure'):
            queued = main.yaml.load(main.read_builtin_target(name),
                                    Loader=main.yaml.SafeLoader)
            self.assertEqual(
                [], main.validate_configuration(queued),
                f'the shipped {name} example does not validate')

    def test_an_empty_configuration_is_reported(self):
        self.assertEqual(['the configuration is empty'],
                         main.validate_configuration(None))

    def test_a_configuration_with_no_jobs_is_reported(self):
        self.assertEqual(['the configuration has no jobs'],
                         main.validate_configuration([]))

    def test_a_configuration_which_is_not_a_list_is_reported(self):
        # A single job written without its leading dash parses as a dict,
        # which used to fail with a bare TypeError from the for loop.
        self.assertEqual(
            ['the configuration is a dict, expected a list of jobs'],
            main.validate_configuration({'name': 'x', 'type': 'shell'}))

    def test_problems_name_the_job_by_position_and_name(self):
        problems = main.validate_configuration(
            [{'name': 'first', 'type': 'nope'}, {'type': 'file'}])
        self.assertIn('job 1 ("first")', problems[0])
        self.assertTrue(all(p.startswith('job 2:') for p in problems[1:]),
                        problems)

    def test_every_job_is_reported_not_just_the_first(self):
        problems = main.validate_configuration(
            [{'name': 'a', 'type': 'nope'}, {'name': 'b', 'type': 'nope'}])
        self.assertEqual(2, len(problems))


class GatherValidationCliTestCase(TempDirTestCase):
    """The CLI's behaviour on a configuration it cannot collect."""

    def setUp(self):
        super().setUp()

        self.runner = CliRunner()
        self.output = os.path.join(self.tempdir, 'out.zip')

    def invoke(self, config):
        path = self.write_config('config.cwd', textwrap.dedent(config))
        return self.runner.invoke(
            main.gather, ['--target', path, '--output', self.output])

    def test_a_bad_job_exits_one_without_writing_an_output(self):
        result = self.invoke("""\
            ---
            - name: good
              type: shell
              command: true
              destination: _commands/good
            - name: bad
              type: nonsense
            """)
        self.assertEqual(1, result.exit_code)
        self.assertIn('job 2 ("bad")', result.output)
        self.assertFalse(
            os.path.exists(self.output),
            'gather() created an output file for a configuration it refused')

    def test_a_bad_exclude_pattern_is_refused_before_collecting(self):
        # This used to reach DirectoryJob.execute(), where re.error was
        # caught as a failed job after the bundle was already open.
        result = self.invoke("""\
            ---
            - name: logs
              type: directory
              source: /etc
              destination: etc
              exclude: "*.lock"
            """)
        self.assertEqual(1, result.exit_code)
        self.assertIn('not a valid regular expression', result.output)
        self.assertFalse(os.path.exists(self.output))

    def test_all_problems_are_reported_in_one_run(self):
        result = self.invoke("""\
            ---
            - name: no type here
            - name: no destination here
              type: directory
              source: /etc
            """)
        self.assertEqual(1, result.exit_code)
        self.assertIn('job 1 ("no type here"): job has no type',
                      result.output)
        self.assertIn('directory job has no destination', result.output)


class EmittedJobTestCase(TempDirTestCase):
    """A job invented at runtime cannot be caught by the pre-flight.

    shell_emitter yields whatever its command printed, so these drive a
    real gather() with that command replaced -- the emitter is the only
    part which would otherwise run a shell against the host.
    """

    def setUp(self):
        super().setUp()

        self.runner = CliRunner()
        self.output = os.path.join(self.tempdir, 'out.zip')
        self.collected = os.path.join(self.tempdir, 'collected.txt')
        with open(self.collected, 'w', encoding='utf-8') as f:
            f.write('kept')

    def gather_emitting(self, emitted):
        config = self.write_config('config.cwd', textwrap.dedent(f"""\
            ---
            - name: emitter
              type: shell_emitter
              command: true
            - name: a real file
              type: file
              source: {self.collected}
              destination: collected.txt
            """))

        with mock.patch.object(main.ShellEmitterJob, 'execute',
                               lambda self: iter([emitted])):
            result = self.runner.invoke(
                main.gather, ['--target', config, '--output', self.output])

        return result

    def assertBundleSurvived(self, result, expected_problem):
        self.assertEqual(0, result.exit_code, result.output)
        with zipfile.ZipFile(self.output) as archive:
            self.assertIn('collected.txt', archive.namelist())
            self.assertEqual(b'kept', archive.read('collected.txt'))
            log = archive.read('clingwrap.log').decode('utf-8')
        self.assertIn(f'Skipping job: {expected_problem}', log)

    def test_an_emitted_job_of_unknown_type_is_skipped(self):
        result = self.gather_emitting({'name': 'bad', 'type': 'nonsense'})
        self.assertBundleSurvived(result, 'job has unknown type "nonsense"')

    def test_an_emitted_job_with_no_type_is_skipped(self):
        result = self.gather_emitting({'name': 'bad'})
        self.assertBundleSurvived(result, 'job has no type')

    def test_an_emitted_job_missing_a_field_is_skipped(self):
        result = self.gather_emitting({'name': 'bad', 'type': 'file'})
        self.assertBundleSurvived(result, 'file job has no destination')

    def test_an_emitted_job_with_an_escaping_destination_is_skipped(self):
        # A shell_emitter command composing a destination from its own
        # output is the one runtime route to an escaping member name.
        result = self.gather_emitting(
            {'name': 'bad', 'type': 'shell', 'command': 'true',
             'destination': '../../etc/cron.d/backdoor'})
        self.assertBundleSurvived(result, 'shell destination')

    def test_a_job_which_fails_to_construct_does_not_end_the_bundle(self):
        # Validation passes this one, so it reaches construction. That is
        # why construction has to sit inside process_job()'s try.
        def explode(self, **kwargs):
            raise RuntimeError('boom')

        with mock.patch.object(main.ShellJob, '__init__', explode):
            result = self.gather_emitting(
                {'name': 'bad', 'type': 'shell', 'command': 'true',
                 'destination': '_commands/bad'})

        self.assertEqual(0, result.exit_code, result.output)
        with zipfile.ZipFile(self.output) as archive:
            self.assertIn('collected.txt', archive.namelist())
            log = archive.read('clingwrap.log').decode('utf-8')
        self.assertIn('Exception while creating shell job: boom', log)
