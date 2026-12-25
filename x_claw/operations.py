"""Local state ownership and bounded request admission."""
import os
from pathlib import Path


class StateLock:
    def __init__(self, path):
        self.path, self.stream = Path(path), None

    def acquire(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        stream = self.path.open('a+b')
        try:
            if stream.tell() == 0:
                stream.write(b'0')
                stream.flush()
            stream.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            stream.close()
            raise RuntimeError('State is already owned by another worker; use one worker per state directory') from exc
        self.stream = stream
        return self

    def release(self):
        if self.stream:
            self.stream.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.stream.fileno(), fcntl.LOCK_UN)
            self.stream.close()
            self.stream = None


class StateOwnership:
    def __init__(self, settings):
        paths = {settings.database.resolve(), settings.persona_root, settings.tool_root.resolve()}
        self.locks = [StateLock(p.parent / ('.'+p.name+'.xclaw.lock')) for p in sorted(paths)]

    def __enter__(self):
        try:
            for lock in self.locks:
                lock.acquire()
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *args):
        for lock in reversed(self.locks):
            lock.release()


class Admission:
    def __init__(self, limit):
        self.limit, self.active = limit, 0

    def enter(self):
        if self.active >= self.limit:
            return False
        self.active += 1
        return True

    def leave(self):
        self.active -= 1
