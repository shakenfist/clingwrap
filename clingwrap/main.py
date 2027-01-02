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


class Job:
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


def resolves_within(base, path):
    """Does path, with every symlink resolved, still sit inside base?

    base must already be realpath()ed. Both sides are resolved because
    the gathered directory may itself be reached through a link: with
    /etc/apache2 -> /opt/apache2 every file below it resolves into
    /opt/apache2, and comparing against the configured source as written
    would reject the entire tree.
    """
    try:
        return os.path.commonpath([base, os.path.realpath(path)]) == base
    except ValueError:
        # commonpath rejects a mix of absolute and relative paths, and
        # paths on different Windows drives. Neither can be inside base.
        return False


class DirectoryJob(Job):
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
        source_real = os.path.realpath(self.source)
        skipped = 0
        escaped = 0

        # os.walk does not descend symlinked directories, so only files
        # need the containment check below.
        for root, dirs, files in os.walk(self.source):
            for directory in dirs:
                linkpath = os.path.join(root, directory)
                if os.path.islink(linkpath):
                    self.log(f'Not descending symlinked directory {linkpath}')

            relative = os.path.relpath(root, self.source)
            destination = self.destination
            if relative != os.curdir:
                destination = os.path.join(destination, relative)

            for file in files:
                filepath = os.path.join(root, file)
                if exclude_re and exclude_re.search(filepath):
                    skipped += 1
                    continue

                # A symlink is archived as its target's contents, so one
                # pointing out of the gathered directory would widen the
                # bundle past what the job asked for -- a link under
                # /etc/apache2 to a key in /etc/ssl/private would store
                # that key as though it were an Apache config. Links
                # resolving back inside are the normal case and are kept:
                # /etc/apache2/sites-enabled holds nothing else.
                if os.path.islink(filepath) and not resolves_within(source_real, filepath):
                    escaped += 1
                    self.log(f'Skipped symlink {filepath} -> '
                             f'{os.path.realpath(filepath)}, which resolves '
                             'outside the gathered directory')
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
        if escaped:
            self.log(f'Skipped {escaped} symlinks resolving outside {self.source}')


class ShellJob(Job):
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


def rehydrate_job(**kwargs):
    return JOB_MAP.get(kwargs['type']['class'])(**kwargs)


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

                def process_job(kwargs):
                    """Process a job and any jobs it yields immediately.

                    This processes jobs depth-first rather than accumulating
                    them in a queue, which reduces memory usage when processing
                    directories with many files.
                    """
                    log_write(None, None, f'Considering job {kwargs}')

                    kwargs['log'] = log
                    kwargs['zipped'] = zipped
                    job = JOB_MAP.get(kwargs['type'])(**kwargs)

                    try:
                        for newjob in job.execute():
                            # Process yielded jobs immediately instead of
                            # accumulating them in a queue
                            process_job(newjob)
                    except Exception as e:
                        log_write(
                            kwargs['type'],
                            job.id,
                            f'Exception while executing job: {e}')

                for job_kwargs in queued:
                    process_job(job_kwargs)

            with open(log_file, encoding='utf-8') as log:
                zipped.writestr('clingwrap.log', log.read())


cli.add_command(gather)
