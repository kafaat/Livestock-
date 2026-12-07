"""Immutable private attachment files. Only server-generated UUIDs become path components."""
import base64
import binascii
import hashlib
import os
from pathlib import Path
from uuid import uuid4

from services.herd.store import fail
from services.herd import task_visibility

MAX_BYTES = 2 * 1024 * 1024


def directory(configured, database):
    if configured is None:
        if database.backend != "sqlite":
            return None
        configured = database.path.with_name(database.path.name + ".attachments")
    path = Path(configured)
    if path.is_symlink():
        raise ValueError("Attachment directory must not be a symlink.")
    path.mkdir(parents=True,exist_ok=True,mode=0o700)
    if path.stat().st_mode & 0o077:
        raise ValueError("Attachment directory must be private.")
    return path.resolve()


def validate_media(media, data):
    if not 0 < len(data) <= MAX_BYTES:
        fail("invalid_attachment_size","Attachment exceeds the allowed size.",413)
    if media=="text/plain":
        try:
            value = data.decode("utf-8")
        except UnicodeDecodeError:
            fail("invalid_media","Text attachment must use UTF-8.")
        valid = all(ch.isprintable() or ch in "\r\n\t" for ch in value)
    elif media=="image/png":
        valid = (len(data)>=45 and data.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
                 and data.endswith(b"\x00\x00\x00\x00IEND\xaeB\x60\x82"))
    elif media=="image/jpeg":
        valid = len(data)>=6 and data.startswith(b"\xff\xd8\xff") and data.endswith(b"\xff\xd9")
    else:
        valid = (len(data)>=44 and data[:4]==b"RIFF" and data[8:12]==b"WAVE"
                 and int.from_bytes(data[4:8],"little")==len(data)-8 and b"fmt " in data and b"data" in data)
    if not valid:
        fail("invalid_media","Attachment bytes do not match the declared media type.")


def upload(s, ident, body):
    category = "general"
    if body.resource_type=="animal":
        s.animal(body.resource_id)
    elif body.resource_type=="group":
        s.group(body.resource_id)
    else:
        task = s.fact("tasks",body.resource_id)
        task_visibility.require_task(s,task,"health.write")
        category = "clinical" if task_visibility.clinical_task(s,task) else "general"
    if s.attachment_dir is None:
        fail("storage_unavailable","Private attachment storage is not configured.",503)
    try:
        data = base64.b64decode(body.content_base64,validate=True)
    except (ValueError,binascii.Error):
        fail("invalid_base64","Attachment data must be standard base64.")
    validate_media(body.media_type,data)
    ident = str(uuid4())
    path = s.attachment_dir / ident
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,0o600)
    s.created_files.append(path)
    with os.fdopen(fd,"wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    dir_fd = os.open(s.attachment_dir,os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)
    metadata = body.model_dump(exclude={"content_base64"})
    metadata.update(size_bytes=len(data),sha256=hashlib.sha256(data).hexdigest(),category=category)
    return s.record("attachments",body.resource_id,metadata,s.when,record_id=ident)


def download(s, ident):
    meta = s.fact("attachments",ident)
    if meta["resource_type"] == "task":
        task_visibility.require_task(s,s.fact("tasks",meta["resource_id"]),"health.read")
    if s.attachment_dir is None:
        fail("storage_unavailable","Private attachment storage is not configured.",503)
    try:
        fd = os.open(s.attachment_dir / ident,os.O_NOFOLLOW | os.O_RDONLY)
        with os.fdopen(fd,"rb") as stream:
            content = stream.read(MAX_BYTES+1)
    except OSError:
        fail("attachment_unavailable","Stored attachment is unavailable.",503)
    if len(content)!=meta["size_bytes"] or hashlib.sha256(content).hexdigest()!=meta["sha256"]:
        fail("attachment_integrity","Stored attachment differs from its recorded checksum.",503)
    return meta,content
