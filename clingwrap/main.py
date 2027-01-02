import click
import datetime
import importlib.resources
import os
import random
import re
import sys
import tempfile
import yaml
import zipfile

from oslo_concurrency import processutils


class BundleWriter:
    """A ZipFile which never stores two members under one name.

    zipfile writes a duplicate entry happily, warns about it on stderr --
    which is not where clingwrap.log goes -- and leaves whoever extracts
    the archive with whichever of the two they reach last. A support
    bundle that has quietly dropped a file is the worst thing this tool
    can do, so a repeated name gets a suffix and a log line.

    write() and writestr() take the arguments ZipFile's do, so a job
    cannot tell the difference. They report the name they stored rather
    than the one they were given.
    """

    def __init__(self, zipped, log):
        self._zipped = zipped
        self._log = log
        self._names = set()

    def _reserve(self, destination):
        name = destination
        suffix = 0
        while name in self._names:
            suffix += 1
            name = f'{destination}.{suffix}'

        self._names.add(name)
        if name != destination:
            self._log(f'Destination {destination} was already in the bundle, '
                      f'so this copy was stored as {name}')

        return name

    def write(self, source, destination):
        name = self._reserve(destination)
        self._zipped.write(source, name)
        return name

    def writestr(self, destination, data):
        name = self._reserve(destination)
        self._zipped.writestr(name, data)
        return name


class Job:
    # Fields a job of this class cannot run without. Checked by
    # validate_job() before construction rather than in __init__, so that
    # one malformed job can be reported and skipped instead of ending the
    # whole collection.
    REQUIRED = ('name', 'type')

    def __init__(self, **kwargs):
        self.id = random.randint(0, 100000)
        self.name = kwargs['name']
        self.type = kwargs['type']
        self.destination = kwargs.get('destination')
        self._log = kwargs['log']
        self._zipped = kwargs['zipped']

        self.log(f'Created job named "{self.name}" with destination {self.destination}')

    def log(self, s):
        log_string = f'{datetime.datetime.now()} [{self.type} job id {self.id:6d}] {s}\n'

        sys.stdout.write(log_string)
        sys.stdout.flush()
        self._log.write(log_string)
        self._log.flush()

    def execute(self):
        self.log('Executing')
        d = self._execute_inner()
        self._zipped.writestr(self.destination, d)
        self.log(f'Wrote {len(d)} bytes to {self.destination}')
        return []


class FileJob(Job):
    REQUIRED = Job.REQUIRED + ('destination', 'source')

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.source = kwargs['source']
        self.log(f'Job has source {self.source}')

    def execute(self):
        """Override execute to stream file directly to zip without loading
        into memory."""
        self.log('Executing')
        if os.path.exists(self.source):
            self.log(f'Source {self.source} exists')
            try:
                # Use write() instead of writestr() to stream from file
                # without loading entire content into memory
                file_size = os.path.getsize(self.source)
                self._zipped.write(self.source, self.destination)
                self.log(f'Wrote {file_size} bytes to {self.destination}')
            except Exception as e:
                self.log(f'Exception while reading {self.source}: {e}')
                self._zipped.writestr(
                    self.destination,
                    f'--- file {self.source} exception: {e} ---'
                )
        else:
            self.log(f'Source {self.source} does not exist')
            self._zipped.writestr(
                self.destination,
                f'--- file {self.source} was absent ---'
            )
        return []


class DirectoryJob(Job):
    REQUIRED = Job.REQUIRED + ('destination', 'source')

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.source = kwargs['source']
        self.exclude = kwargs.get('exclude')
        self.log(f'Job has source {self.source}')
        if self.exclude:
            self.log(f'Job has exclude pattern {self.exclude}')

    def execute(self):
        self.log('Executing')
        jobname = f'Generated FileJob for directory {self.source}'
        exclude_re = re.compile(self.exclude) if self.exclude else None
        skipped = 0

        for root, _, files in os.walk(self.source):
            relative = os.path.relpath(root, self.source)
            destination = self.destination
            if relative != os.curdir:
                destination = os.path.join(destination, relative)

            for file in files:
                filepath = os.path.join(root, file)
                if exclude_re and exclude_re.search(filepath):
                    skipped += 1
                    continue

                j = {
                    'type': 'file',
                    'name': jobname,
                    'source': filepath,
                    'destination': os.path.join(destination, file)
                }
                self.log(f'Yielding job {j}')
                yield j

        if skipped:
            self.log(f'Skipped {skipped} files matching exclude pattern')


class ShellJob(Job):
    REQUIRED = Job.REQUIRED + ('destination', 'command')

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.command = kwargs['command']
        self.log(f'Job has command {self.command}')

    def _execute_inner(self):
        stdout = ''
        stderr = ''

        try:
            stdout, stderr = processutils.execute(
                self.command, shell=True, timeout=30)
            return (
                f'# {self.command}\n\n'
                f'----- stdout -----\n{stdout.rstrip()}\n\n'
                f'----- stderr -----\n{stderr.rstrip()}'
            )

        except Exception as e:
            self.log(f'Received exception while running shell command: {e}')
            return (
                f'# {self.command}\n\n'
                f'----- stdout -----\n\n'
                f'----- stderr -----\n\n'
                f'----- exception -----\n{e}\n'
            )


class ShellEmitterJob(Job):
    # No destination: this job writes nothing itself, it only yields
    # further jobs.
    REQUIRED = Job.REQUIRED + ('command',)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.command = kwargs['command']
        self.log(f'Job has command {self.command}')

    def execute(self):
        self.log('Executing')
        try:
            stdout, stderr = processutils.execute(
                self.command, shell=True, timeout=60)
            if stdout:
                self.log(f'Received stdout while generating jobs: {stdout}')
            if stderr:
                self.log(f'Received stderr while generating jobs: {stderr}')

            parsed = yaml.load(stdout, Loader=yaml.SafeLoader)
            self.log(f'YAML parsed ok and produced {len(parsed)} commands')
            for y in parsed:
                self.log(f'Yielding job {y}')
                yield y

        except Exception as e:
            self.log(f'Received exception while running shell_emmiter command: {e}')
            return (
                f'# {self.command}\n\n'
                f'----- stdout -----\n\n'
                f'----- stderr -----\n\n'
                f'----- exception -----\n{e}\n'
            )


JOB_MAP = {
    'directory': DirectoryJob,
    'file': FileJob,
    'shell': ShellJob,
    'shell_emitter': ShellEmitterJob,
}


def exclude_problems(exclude):
    """Return the reasons an exclude pattern cannot be used.

    Compiled here rather than only in DirectoryJob.execute(), where
    re.error landed in process_job()'s except clause: the directory was
    skipped as a failed job, halfway through a collection which had
    already started, and the operator got a bundle short a directory.
    """
    if not isinstance(exclude, str):
        return [f'exclude is a {type(exclude).__name__}, expected a string']

    try:
        re.compile(exclude)
    except re.error as e:
        return [f'exclude pattern "{exclude}" is not a valid regular '
                f'expression: {e}']

    return []


def destination_problems(destination):
    """Return the reasons a destination is unsafe as a ZIP member name.

    zipfile sanitises almost nothing. ZipFile.write() strips a leading
    separator and a drive letter, writestr() strips neither, and neither
    of them removes a ".." component -- so which rules applied depended on
    whether FileJob took its write() path or the writestr() fallback it
    uses when a file has vanished or could not be read.

    The separators and drive letters are matched directly rather than
    through os.path, because what matters is the machine which extracts
    the bundle, and that is not necessarily the one which collected it.
    """
    if not isinstance(destination, str):
        return [f'destination is a {type(destination).__name__}, '
                'expected a string']

    if not destination:
        return ['destination is empty']

    problems = []
    if destination.startswith(('/', '\\')):
        problems.append(
            f'destination "{destination}" is an absolute path, which some '
            'unzip implementations extract outside the target directory')
    if re.match(r'^[A-Za-z]:', destination):
        problems.append(f'destination "{destination}" starts with a drive '
                        'letter')
    if '..' in re.split(r'[\\/]', destination):
        problems.append(f'destination "{destination}" has a ".." component, '
                        'which escapes the directory it is extracted into')

    return problems


def validate_job(kwargs):
    """Return the reasons a job definition cannot be run, if any.

    An empty list means it is sound. Jobs reach process_job() from two
    places -- the configuration file, and the stdout of a shell_emitter
    job -- so this cannot live in the configuration parser alone.
    """
    if not isinstance(kwargs, dict):
        return [f'job is a {type(kwargs).__name__}, expected a mapping']

    job_type = kwargs.get('type')
    if job_type is None:
        return ['job has no type']

    # Checked before the lookup below, which raises TypeError on anything
    # unhashable. A type written as a mapping is the likely way in.
    if not isinstance(job_type, str):
        return [f'job type is a {type(job_type).__name__}, '
                'expected a string']

    job_class = JOB_MAP.get(job_type)
    if job_class is None:
        return [f'job has unknown type "{job_type}", expected one of '
                f'{", ".join(sorted(JOB_MAP))}']

    # An explicit null counts as absent: a destination of None reached
    # os.path.join() and failed there, several directories into the walk.
    problems = [f'{job_type} job has no {field}'
                for field in job_class.REQUIRED if kwargs.get(field) is None]

    exclude = kwargs.get('exclude')
    if exclude is not None:
        problems += [f'{job_type} {problem}'
                     for problem in exclude_problems(exclude)]

    destination = kwargs.get('destination')
    if destination is not None:
        problems += [f'{job_type} {problem}'
                     for problem in destination_problems(destination)]

    return problems


def validate_configuration(queued):
    """Return every reason a parsed configuration cannot be collected.

    Problems are gathered rather than raised one at a time, and gather()
    reports them before it opens the output file, because a support
    bundle is usually collected once, under time pressure, by somebody
    who cannot easily iterate.
    """
    if queued is None:
        return ['the configuration is empty']

    if not isinstance(queued, list):
        return [f'the configuration is a {type(queued).__name__}, '
                'expected a list of jobs']

    problems = []
    for index, kwargs in enumerate(queued):
        label = f'job {index + 1}'
        if isinstance(kwargs, dict) and kwargs.get('name'):
            label += f' ("{kwargs["name"]}")'
        problems += [f'{label}: {problem}' for problem in validate_job(kwargs)]

    return problems


class TargetError(Exception):
    """A --target could not be resolved to a configuration."""


def read_builtin_target(name):
    """Return the text of a built-in example configuration.

    The examples ship as package data (see the package-data entry in
    pyproject.toml), so they are addressed through importlib.resources
    rather than relative to __file__: an installed clingwrap need not be
    an unpacked directory on disk.

    files() returns a Traversable for the package, which is then
    navigated to the resource. Do not reach for importlib.resources.path()
    here: it takes a package and the name of a resource *file*, so asking
    it for the examples directory raised IsADirectoryError on every Python
    before 3.12, where path() was reimplemented on top of files() and
    began tolerating a directory by accident. See issue #96.

    The name is validated here rather than in the caller, so that the
    guarantee travels with the function: for a filesystem-backed package
    the navigation below is a pathlib join, and a name containing a
    separator would walk out of the examples directory.
    """
    if name != os.path.basename(name) or name in ('', '.', '..'):
        raise TargetError(
            f'Built-in configuration name {name} is not a bare name')

    resource = (importlib.resources.files('clingwrap') / 'examples'
                / f'{name}.cwd')
    if not resource.is_file():
        raise TargetError(f'No built-in configuration named {name}')

    # Configurations are UTF-8, not whatever the locale says: a diagnostics
    # tool is run from init scripts, cron and CI containers, where LC_ALL=C
    # makes locale.getpreferredencoding() ASCII.
    return resource.read_text(encoding='utf-8')


def read_target_file(target):
    """Return the text of a configuration file named by --target.

    Every way reading a path the user named can fail becomes a TargetError,
    so the CLI reports it rather than ending in a traceback. The caller has
    only established that the name resolves, so the shape of what it
    resolves to is checked here: a directory handed to open() is issue #96
    in another guise, and a fifo or device would block in read() rather
    than fail.
    """
    if os.path.isdir(target):
        raise TargetError(
            f'Target configuration file {target} is a directory')

    if not os.path.isfile(target):
        raise TargetError(
            f'Target configuration file {target} is not a regular file')

    try:
        with open(target, encoding='utf-8') as f:
            return f.read()
    except (OSError, UnicodeDecodeError) as e:
        raise TargetError(
            f'Target configuration file {target} could not be read: '
            f'{e}') from e


def read_target_configuration(target):
    """Resolve a --target to the text of a configuration.

    A target is either the path of a .cwd file or the bare name of one of
    the built-in examples. A name is never a path, so a target which
    contains a path separator but does not exist is a missing file rather
    than a lookup against the built-ins.

    Matching is literal: the built-ins are named without the .cwd
    extension, so a file of your own only wins where the target names it
    exactly. See "How --target is resolved" in docs/configuration.md.
    """
    if os.path.exists(target):
        return read_target_file(target)

    if '/' in target or os.sep in target:
        raise TargetError(f'Target configuration file {target} does not exist')

    # The combined message belongs here, where both readings were tried:
    # read_builtin_target() only ever consults the built-ins. Its own
    # message is chained rather than dropped, since it is the more specific
    # of the two and only the CLI reduces a TargetError to str().
    try:
        return read_builtin_target(target)
    except TargetError as e:
        raise TargetError(
            f'Target {target} is neither an existing file nor a '
            'built-in configuration') from e


@click.group()
@click.pass_context
def cli(ctx):
    ...


@click.command()
@click.option('--target', help='The name of the target configuration to use')
@click.option('--output', help='The path and file to write the output to')
@click.pass_context
def gather(ctx, target=None, output=None):
    if not output:
        print('Please specify an output location with --output.')
        sys.exit(1)

    # Collect our commands from the target file or stdin
    cmds = ''
    if target:
        try:
            cmds = read_target_configuration(target)
        except TargetError as e:
            print(str(e))
            sys.exit(1)

    else:
        print('Reading command from stdin, send EOF to start processing')
        cmds = sys.stdin.read()

    # Parse commands
    queued = yaml.load(cmds, Loader=yaml.SafeLoader)

    # Refuse a configuration we cannot collect before creating the output
    # file, so that a typo does not produce a bundle which looks complete
    # and is quietly missing a job.
    problems = validate_configuration(queued)
    if problems:
        print('This configuration cannot be collected:')
        for problem in problems:
            print(f'    {problem}')
        sys.exit(1)

    # Read and execute commands
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as zipped:
        with tempfile.TemporaryDirectory(dir='/tmp', prefix='clingwrap') as td:
            log_file = os.path.join(td, 'clingwrap.log')

            # UTF-8 rather than the locale encoding for the same reason as
            # the configuration: under LC_ALL=C a job which logged a
            # non-ASCII byte of command output would abort the collection
            # with UnicodeEncodeError.
            with open(log_file, 'w', encoding='utf-8') as log:
                def log_write(job_type, job_id, s):
                    log_string = f'{datetime.datetime.now()} ['
                    if job_type:
                        log_string += f'{job_type} job id {job_id:6d}'
                    log_string += f'] {s}\n'

                    sys.stdout.write(log_string)
                    sys.stdout.flush()
                    log.write(log_string)
                    log.flush()

                # Jobs write through this rather than straight into the
                # ZipFile, so that two of them cannot land on one member
                # name; see BundleWriter.
                bundle = BundleWriter(
                    zipped, lambda message: log_write(None, None, message))

                def process_job(kwargs):
                    """Process a job and any jobs it yields immediately.

                    This processes jobs depth-first rather than accumulating
                    them in a queue, which reduces memory usage when processing
                    directories with many files.
                    """
                    log_write(None, None, f'Considering job {kwargs}')

                    # A shell_emitter job yields whatever its command
                    # printed, so jobs still arrive here unvalidated even
                    # though gather() checked the configuration.
                    problems = validate_job(kwargs)
                    if problems:
                        for problem in problems:
                            log_write(None, None, f'Skipping job: {problem}')
                        return

                    kwargs['log'] = log
                    kwargs['zipped'] = bundle

                    # Construction is inside the try because it can fail --
                    # on a source the job's __init__ requires, or on a field
                    # of the wrong type -- and an exception escaping here
                    # would abandon the whole bundle over one bad job.
                    job = None
                    try:
                        job = JOB_MAP[kwargs['type']](**kwargs)
                        for newjob in job.execute():
                            # Process yielded jobs immediately instead of
                            # accumulating them in a queue
                            process_job(newjob)
                    except Exception as e:
                        if job:
                            log_write(
                                kwargs['type'],
                                job.id,
                                f'Exception while executing job: {e}')
                        else:
                            log_write(
                                None, None,
                                f'Exception while creating {kwargs["type"]} '
                                f'job: {e}')

                for job_kwargs in queued:
                    process_job(job_kwargs)

            # Written through the ZipFile directly: the log is closed by
            # now, so a BundleWriter line about it could not reach the copy
            # being stored.
            with open(log_file, encoding='utf-8') as log:
                zipped.writestr('clingwrap.log', log.read())


cli.add_command(gather)
