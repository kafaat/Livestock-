"""All-or-nothing publication of evidence sets and private snapshots.

Evidence: every file of a set is written and flushed in a private staging
directory beside its destination, then hard-linked into place with an
exclusive link. The commit file (the JUnit report the lab reads) is linked
last, so its presence means every other file of the set is already complete.
A concurrent writer that loses the race gets FileExistsError and removes only
the links it made; it never replaces another run's file.

Snapshots: a tree is built in a sibling ``.<name>.partial-*`` directory and
flushed. The final name is claimed with an exclusive mkdir, then rename(2)
atomically replaces that empty claim with the staged tree. A process killed
before the rename leaves only the ``.partial`` directory, never a partial tree
at the published name. A claim left by a kill between mkdir and rename is an
empty directory: the snapshot reader refuses it (no manifest), but a service
started on an empty restore target would create fresh databases there, so
the operator must remove the claim before retrying or starting services.
A kill also leaves the hidden staging directory (``.<name>.partial-*`` beside a
snapshot, ``.publish.partial-*`` beside evidence) with full copies; it is never
read and needs manual removal.
"""
from contextlib import contextmanager, suppress
import errno
import os
from pathlib import Path
import shutil
import tempfile

PARTIAL_MARK = ".partial-"


def fsync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def fsync_tree(root):
    """Flush every file and directory below root, children before parents."""
    for directory, folders, files in os.walk(root, topdown=False):
        for name in files:
            path = os.path.join(directory, name)
            if os.path.islink(path):
                raise ValueError("A published tree cannot contain symbolic links.")
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        fsync_directory(directory)


def write_new(path, data, mode=0o600):
    """Create path exclusively, write bytes and flush them to stable storage."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, mode)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(path, mode)


def publish_files(files, *, commit, mode=0o644):
    """Publish ``{path: bytes|str}`` into one directory; ``commit`` appears last.

    Every destination must be absent. Raises FileExistsError, before anything is
    linked, when one is present, and while linking when a concurrent run wins.
    """
    entries = {Path(path): data for path, data in files.items()}
    commit = Path(commit)
    if commit not in entries:
        raise ValueError("The commit file must belong to the published set.")
    parents = {path.parent for path in entries}
    if len(parents) != 1 or len({path.name for path in entries}) != len(entries):
        raise ValueError("Publish one evidence set into one directory with distinct names.")
    parent = parents.pop()
    present = sorted(str(path) for path in entries if os.path.lexists(path))
    if present:
        raise FileExistsError(errno.EEXIST, "Evidence already exists; choose a fresh run", present[0])
    parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".publish" + PARTIAL_MARK, dir=parent))
    linked = []
    try:
        for path, data in entries.items():
            write_new(stage / path.name, data, mode)
        fsync_directory(stage)
        for path in sorted(entries, key=lambda item: (item == commit, item.name)):
            os.link(stage / path.name, path)
            linked.append(path)
        fsync_directory(parent)
    except BaseException:
        for path in reversed(linked):
            with suppress(FileNotFoundError):
                path.unlink()
        with suppress(OSError):
            fsync_directory(parent)
        raise
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return [str(path) for path in sorted(entries, key=lambda item: (item == commit, item.name))]


def claim_and_rename(stage, destination, mode=0o700):
    """Atomically move a staged directory to an absent destination name."""
    os.mkdir(destination, mode)
    try:
        os.rename(stage, destination)
    except BaseException:
        with suppress(OSError):
            os.rmdir(destination)
        raise
    fsync_directory(Path(destination).parent)


@contextmanager
def staged_directory(destination, *, mode=0o700, create_parents=False):
    """Yield a private staging directory published at destination on success."""
    destination = Path(destination).absolute()
    if os.path.lexists(destination):
        raise FileExistsError(errno.EEXIST, "Destination already exists", str(destination))
    parent = destination.parent
    if create_parents:
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    elif not parent.is_dir():
        raise FileNotFoundError(errno.ENOENT, "Destination parent does not exist", str(parent))
    stage = Path(tempfile.mkdtemp(prefix="." + destination.name + PARTIAL_MARK, dir=parent))
    try:
        os.chmod(stage, mode)
        yield stage
        fsync_tree(stage)
        claim_and_rename(stage, destination, mode)
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise
