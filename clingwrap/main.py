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
        skipped = 0

        for root, _, files in os.walk(self.source):
            for file in files:
                filepath = os.path.join(root, file)
                if exclude_re and exclude_re.search(filepath):
                    skipped += 1
                    continue

                j = {
                    'type': 'file',
                    'name': jobname,
                    'source': filepath,
                    'destination': os.path.join(self.destination, root, file)
                }
                self.log(f'Yielding job {j}')
                yield j

        if skipped:
            self.log(f'Skipped {skipped} files matching exclude pattern')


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
    """
    resource = importlib.resources.files('clingwrap') / 'examples' / f'{name}.cwd'
    if not resource.is_file():
        raise TargetError(f'Target {name} is neither an existing file nor a built-in configuration')

    return resource.read_text()


def read_target_configuration(target):
    """Resolve a --target to the text of a configuration.

    A target is either the path of a .cwd file or the bare name of one of
    the built-in examples. A name is never a path, so a target which
    contains a path separator but does not exist is a missing file rather
    than a lookup against the built-ins.
    """
    if os.path.exists(target):
        with open(target) as f:
            return f.read()

    if '/' in target or os.sep in target:
        raise TargetError(f'Target configuration file {target} does not exist')

    return read_builtin_target(target)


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

            with open(log_file, 'w') as log:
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

            with open(log_file) as log:
                zipped.writestr('clingwrap.log', log.read())


cli.add_command(gather)
