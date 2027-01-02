Clingwrap
=========

Clingwrap is a simple debugging tool which collects information about the state of
a system and stores that information in a zip file for later analysis. It was
originally implemented for the Shaken Fist (https://shakenfist.com) project, but is
more generally useful than that.

<!-- Links to files in this repository are absolute here and relative
     everywhere else, because pyproject.toml makes this file the PyPI
     long description and a relative link resolves against pypi.org.
     See "Documentation link conventions" in docs/development.md before
     changing one back. -->

For comprehensive documentation, see the
[docs/](https://github.com/shakenfist/clingwrap/tree/develop/docs) directory,
or start with the
[documentation index](https://github.com/shakenfist/clingwrap/blob/develop/docs/index.md).

## CI and Release Infrastructure

This project uses automated CI via GitHub Actions:

- **Automated code review** using Claude Code (`@shakenfist-bot` commands)
- **Automated releases** to PyPI via Sigstore signing (see
  [RELEASE-SETUP.md](https://github.com/shakenfist/clingwrap/blob/develop/RELEASE-SETUP.md))
- **Dependency updates** via Renovate, run fleet-wide from
  shakenfist/development rather than from a workflow here
- **CodeQL** security scanning, plus a gitleaks scan of the whole git
  history for leaked credentials. Report a vulnerability privately, as
  [SECURITY.md](https://github.com/shakenfist/clingwrap/blob/develop/SECURITY.md)
  describes, not in a public issue
- **Pre-commit hooks** with actionlint, shellcheck and skillsaw

See [AGENTS.md](https://github.com/shakenfist/clingwrap/blob/develop/AGENTS.md) for AI agent guidance and
[ARCHITECTURE.md](https://github.com/shakenfist/clingwrap/blob/develop/ARCHITECTURE.md) for technical details.

## Quick Start

Install clingwrap:

```bash
pip install clingwrap
```

Run with a built-in example:

```bash
clingwrap gather --target shakenfist-ci-failure --output debug.zip
```

## Configuration

Clingwrap takes a configuration file (see examples/shakenfist-ci-failure.cwd for an
example), and processes the list of commands in that file to produce the zip file
of debugging output. The commands are specified in a simple YAML format, where
a configuration file looks like this:

```
---
- name: Kernel version and architecture
  type: shell
  command: uname -a
  destination: _commands/uname

- name: Installed system OS packages and versions
  type: shell
  command: dpkg -l
  destination: _commands/dpkg
```

Possible commands are:

*file commands*: which record the contents of a file. For example:

```
- name: syslog
  type: file
  source: /var/log/syslog
  destination: var/log/syslog
```

*directory commands*: which record all files in a given directory hierarchy, with a
possible simple exclusion regexp. For example:

```
- name: Shaken Fist instances
  type: directory
  source: /srv/shakenfist/instances
  destination: srv/shakenfist/instances
  exclude: "hd[ac-z]"
```

*shell commands*: which take a command line or script and execute them in a shell. A
valid configuration is:

```
- name: Kernel version and architecture
  type: shell
  command: uname -a
  destination: _commands/uname
```

*shell_emitter commands*: which run a shell script which emits further commands to
execute. This is useful for finding objects and then storing information about them.
A valid example is:

```
- name: Network namespaces
  type: shell_emitter
  command: |
    for item in `find /var/run/netns -type f | sed 's/.*\///'`
    do
      echo "
    - name: Network interfaces (namespace $item)
      type: shell
      command: ip netns exec $item ip link
      destination: _commands/netns-$item/ip-link

    - name: Network addresses (namespace $item)
      type: shell
      command: ip netns exec $item ip addr
      destination: _commands/netns-$item/ip-addr

    - name: Network routes (namespace $item)
      type: shell
      command: ip netns exec $item ip route
      destination: _commands/netns-$item/ip-route
    "
    done
```