#!/usr/bin/env python3
"""Build a versioned PVE template offline from a verified Debian 12 base and a Git commit."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parent.parent
BASE_SHA = 'ac1c9612d8674c1611f9319ee84d4f7dfbb092df8e5b0939f1f83cb580a96faa'
GATEWAY_SHA = '4e6678f63f114aba094b9069917cefe0edb5a5e11b30fc7e2209a6d73a3c28e3'
APP = './opt/mikrotik-lab-web'
GATEWAY = APP + '/bin/mikrotik-mcp-gateway'
CONSOLE = './usr/local/bin/lab-status'
PROFILE = './etc/profile.d/mikrotik-lab.sh'


def digest(path):
    result = hashlib.sha256()
    with path.open('rb') as file:
        for block in iter(lambda: file.read(1024 * 1024), b''):
            result.update(block)
    return result.hexdigest()


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT)


def add_file(out, name, data, mtime, mode=0o644):
    entry = tarfile.TarInfo(name)
    entry.mode = mode
    entry.mtime = mtime
    entry.size = len(data)
    entry.uname = entry.gname = 'root'
    out.addfile(entry, io.BytesIO(data))


def add_application(out, revision):
    source = git('archive', '--format=tar', revision, '--', ':(top,glob)*.py', 'start-web.sh',
                 'ui', 'examples', 'topology.json', 'install-lab-console.sh')
    mtime = int(git('show', '-s', '--format=%ct', revision))
    with tarfile.open(fileobj=io.BytesIO(source)) as archive:
        names = set(archive.getnames())
        required = {'lab.py', 'racks.py', 'ui/racks.js', 'ui/index.html', 'real_network.py',
                    'auth_notify.py', 'start-web.sh', 'template_store.py', 'install-lab-console.sh'}
        if not required <= names:
            raise ValueError(f'Missing application files: {sorted(required - names)}')
        for entry in archive:
            if entry.name == 'install-lab-console.sh':
                text = archive.extractfile(entry).read().decode('utf-8')
                status = text.split("<<'PY'\n", 1)[1].split('\nPY\n', 1)[0] + '\n'
                profile = text.split("<<'SH'\n", 1)[1].split('\nSH\n', 1)[0] + '\n'
                compile(status, CONSOLE, 'exec')
                add_file(out, CONSOLE, status.encode(), mtime, 0o755)
                add_file(out, PROFILE, profile.encode(), mtime)
                continue
            if not (entry.isfile() or entry.isdir()):
                raise ValueError(f'Unexpected file type: {entry.name}')
            if entry.isdir():
                directory = tarfile.TarInfo(APP + '/' + entry.name)
                directory.type = tarfile.DIRTYPE
                directory.mode = 0o755
                directory.mtime = mtime
                out.addfile(directory)
                continue
            data = archive.extractfile(entry).read()
            if entry.name.endswith('.py'):
                compile(data, entry.name, 'exec')
            add_file(out, APP + '/' + entry.name, data, mtime, 0o755 if entry.mode & 0o111 else 0o644)
    manifest = {'revision': revision, 'baseSha256': BASE_SHA, 'gatewaySha256': GATEWAY_SHA}
    add_file(out, APP + '/build.json', json.dumps(manifest, sort_keys=True).encode(), mtime)


def repack(base, destination, revision):
    if digest(base) != BASE_SHA:
        raise ValueError('Use the original pve-lxc-2026-12-13-console archive. SHA-256 mismatch.')
    found_gateway = False
    with subprocess.Popen(['zstd', '-dc', '--', base], stdout=subprocess.PIPE) as reader, \
            subprocess.Popen(['zstd', '-q', '-6', '-o', destination], stdin=subprocess.PIPE) as writer:
        try:
            with tarfile.open(mode='r|', fileobj=reader.stdout, bufsize=1024**2) as source, \
                    tarfile.open(mode='w|', fileobj=writer.stdin, bufsize=1024**2) as out:
                for entry in source:
                    if entry.name in (CONSOLE, PROFILE):
                        continue
                    if entry.name == GATEWAY:
                        data = source.extractfile(entry).read()
                        if hashlib.sha256(data).hexdigest() != GATEWAY_SHA:
                            raise ValueError('Gateway SHA-256 mismatch')
                        out.addfile(entry, io.BytesIO(data))
                        found_gateway = True
                        continue
                    if entry.name.startswith(APP + '/') and entry.name != APP + '/bin':
                        continue
                    out.addfile(entry, source.extractfile(entry) if entry.isfile() else None)
                if not found_gateway:
                    raise ValueError('Missing Gateway in verified base')
                add_application(out, revision)
            reader.stdout.read()  # Consume end-of-archive padding before checking exit status.
        finally:
            reader.stdout.close()
            writer.stdin.close()
        if reader.wait() or writer.wait():
            raise RuntimeError('zstd failed while streaming the archive')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True, help='Destination directory')
    parser.add_argument('--ref', default='HEAD')
    args = parser.parse_args()
    revision = git('rev-parse', '--verify', '--end-of-options', args.ref + '^{commit}').decode().strip()
    args.output.mkdir(parents=True, exist_ok=True)
    final = args.output / f'netforge-debian-12-amd64-{revision[:12]}.tar.zst'
    checksum = final.with_name(final.name + '.sha256')
    if final.exists() or checksum.exists():
        parser.error(f'Output already exists for {revision}')
    with tempfile.TemporaryDirectory(dir=args.output) as temp:
        archive = Path(temp) / final.name
        repack(args.base.resolve(), archive, revision)
        subprocess.run(['zstd', '-qt', archive], check=True)
        value = digest(archive)
        archive.rename(final)
        checksum.write_text(f'{value}  {final.name}\n')
    print(f'{revision}\n{value}  {final}')


if __name__ == '__main__':
    main()
