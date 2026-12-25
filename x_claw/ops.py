"""Offline, consistent state backup and restore into a new empty directory."""
import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import stat
from contextlib import closing
from pathlib import Path

from x_claw.config.settings import Settings
from x_claw.operations import StateOwnership


def inventory(root):
    result = {}
    for path in sorted(root.rglob('*')):
        if path.is_symlink() or getattr(path.lstat(), 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0):
            raise ValueError('State backups must not contain symlinks')
        if path.is_file() and path != root/'manifest.json':
            result[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def backup(settings, destination):
    destination = Path(destination).resolve()
    roots = [settings.database.resolve().parent, settings.tool_root.resolve(), settings.persona_root]
    if destination.exists() or any(destination.is_relative_to(root) or root.is_relative_to(destination) for root in roots):
        raise ValueError('Backup must use a new directory outside all state directories')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with StateOwnership(settings), tempfile.TemporaryDirectory(prefix='.backup-', dir=destination.parent) as temporary:
        staged = Path(temporary)/'state'
        staged.mkdir()
        source = settings.database.resolve()
        if not source.is_file():
            raise ValueError('Database does not exist')
        with closing(sqlite3.connect(source)) as db, closing(sqlite3.connect(staged/'sessions.sqlite3')) as target:
            db.backup(target)
            target.execute('PRAGMA journal_mode=DELETE')
            if target.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise ValueError('Database integrity check failed')
        for name, root in (('persona', settings.persona_root), ('workspace', settings.tool_root.resolve())):
            if root.exists():
                inventory(root)  # Reject symlinks before following directory entries.
                shutil.copytree(root, staged/name)
            else:
                (staged/name).mkdir()
        manifest = {'format': 1, 'files': inventory(staged)}
        (staged/'manifest.json').write_text(json.dumps(manifest, indent=2)+'\n', encoding='utf-8')
        os.replace(staged, destination)


def restore(source, destination):
    source, destination = Path(source).resolve(), Path(destination).resolve()
    if destination.is_relative_to(source) or source.is_relative_to(destination):
        raise ValueError('Restore source and destination must not contain each other')
    if destination.exists():
        raise ValueError('Restore destination must not exist')
    manifest = json.loads((source/'manifest.json').read_text(encoding='utf-8'))
    if manifest.get('format') != 1 or manifest.get('files') != inventory(source):
        raise ValueError('Backup manifest mismatch')
    if not (source/'sessions.sqlite3').is_file() or not all((source/p).is_dir() for p in ('persona', 'workspace')):
        raise ValueError('Incomplete state backup')
    with closing(sqlite3.connect(f'{(source / "sessions.sqlite3").as_uri()}?mode=ro&immutable=1', uri=True)) as db:
        if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('Backup database is corrupt')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.restore-', dir=destination.parent) as temporary:
        staged = Path(temporary)/'state'
        shutil.copytree(source, staged)
        if inventory(staged) != manifest['files']:
            raise ValueError('Backup changed during restore')
        os.replace(staged, destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    save = commands.add_parser('backup')
    save.add_argument('--config', type=Path)
    save.add_argument('--destination', type=Path, required=True)
    load = commands.add_parser('restore')
    load.add_argument('--source', type=Path, required=True)
    load.add_argument('--destination', type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == 'backup':
            backup(Settings.load(args.config), args.destination)
        else:
            restore(args.source, args.destination)
    except (ValueError, OSError, sqlite3.Error) as exc:
        parser.exit(1, f'{exc}\n')
    print('State '+args.command+' complete')


if __name__ == '__main__':
    main()
