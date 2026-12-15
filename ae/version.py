"""Versionsnummer und Update-Datum aus dem Git-Stand des Kiosks."""

from datetime import datetime
import os
import subprocess

from ae import core


# Version für die Einstellungen, aus dem Git-Stand des Kiosks: Versionsnummer
# = Anzahl Commits (1.<n>), dazu Kurz-Hash, Datum des Stands und wann das
# Gerät zuletzt aktualisiert wurde (letzte Änderung von HEAD, z. B. git pull).
# Einmal beim ersten Aufruf ermittelt, nach einem Update startet die App neu.
_version_cache = None


def version_info():
    global _version_cache
    if _version_cache is not None:
        return _version_cache
    repo = core.ROOT_DIR

    def git(*args):
        try:
            out = subprocess.run(['git', '-c', 'safe.directory=*', '-C', repo] + list(args),
                                 capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return None
        return out.stdout.strip() if out.returncode == 0 else None

    info = {'version': None, 'commit': None, 'stand': None, 'aktualisiert': None}
    anzahl = git('rev-list', '--count', 'HEAD')
    if anzahl and anzahl.isdigit():
        info['version'] = f'1.{anzahl}'
    log = git('log', '-1', '--format=%h %ct')
    if log and ' ' in log:
        commit, zeit = log.split(' ', 1)
        info['commit'] = commit
        if zeit.isdigit():
            info['stand'] = datetime.fromtimestamp(int(zeit)).strftime('%d.%m.%Y')
    try:
        with open(os.path.join(repo, '.git', 'logs', 'HEAD'), encoding='utf-8', errors='replace') as f:
            letzte = f.read().strip().splitlines()[-1]
        zeit = letzte.split('>', 1)[1].split()[0]
        info['aktualisiert'] = datetime.fromtimestamp(int(zeit)).strftime('%d.%m.%Y')
    except (OSError, IndexError, ValueError):
        info['aktualisiert'] = info['stand']
    _version_cache = info
    return info
