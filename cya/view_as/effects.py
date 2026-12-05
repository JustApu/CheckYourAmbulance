"""Process-level boundaries for file mutation and non-database network access (TEN-15)."""

import builtins
import io
import os
import socket
import tempfile
from urllib.parse import urlsplit

_installed = False


def _active():
    from cya.view_as.context import current_frame

    return current_frame() is not None


def _refuse(code):
    from cya.view_as.context import guard_effect

    guard_effect(code)


def _database_hosts():
    from django.conf import settings

    hosts = set()
    for config in settings.DATABASES.values():
        host = str(config.get("HOST") or "localhost").strip().lower()
        port = str(config.get("PORT") or "3306")
        hosts.add((host, port))
    return hosts


def _infrastructure_targets():
    """The agency/routing databases and configured same-host shared store endpoints."""
    from django.conf import settings

    from cya.core.shared_store import validated

    targets = _database_hosts()
    url = getattr(settings, "CYA_SHARED_STORE_URL", "")
    store = validated(url, getattr(settings, "CYA_SHARED_STORE_PASSWORD", ""))
    if store is not None:
        try:
            parts = urlsplit(store[0])
            if parts.scheme == "redis" and parts.hostname:
                targets.add((parts.hostname.lower(), str(parts.port or 6379)))
        except ValueError:
            pass
    return targets


def _shared_store_unix_path():
    from django.conf import settings

    from cya.core.shared_store import validated

    url = getattr(settings, "CYA_SHARED_STORE_URL", "")
    store = validated(url, getattr(settings, "CYA_SHARED_STORE_PASSWORD", ""))
    if store is None:
        return None
    try:
        parts = urlsplit(store[0])
    except ValueError:
        return None
    return parts.path if parts.scheme == "unix" else None


def _network_target(host, port):
    return str(host).strip("[]").lower(), str(port)


def _guard_dns_target(host):
    """Refuse DNS lookups outside configured infrastructure before resolving a name."""
    frame = _frame()
    if frame is None:
        return
    normalized = str(host).strip("[]").lower()
    if normalized not in {item[0] for item in _infrastructure_targets()}:
        _refuse("OUTBOUND_NETWORK")


def _frame():
    from cya.view_as.context import current_frame

    return current_frame()


def install():
    """Install idempotent guards for Python file writes, temp files, DNS and sockets."""
    global _installed
    if _installed:
        return

    open_builtin = builtins.open
    open_io = io.open
    os_open = os.open
    os_write = os.write
    os_unlink = os.unlink
    os_remove = os.remove
    os_rename = os.rename
    os_replace = os.replace
    os_truncate = os.truncate
    os_mkdir = os.mkdir
    os_makedirs = os.makedirs
    os_rmdir = os.rmdir
    os_fdopen = os.fdopen
    file_io = io.FileIO
    socket_sendto = socket.socket.sendto
    getaddrinfo = socket.getaddrinfo
    gethostbyname = socket.gethostbyname
    gethostbyname_ex = socket.gethostbyname_ex
    gethostbyaddr = socket.gethostbyaddr
    getnameinfo = socket.getnameinfo
    create_connection = socket.create_connection
    socket_connect = socket.socket.connect
    socket_connect_ex = socket.socket.connect_ex
    named_temporary_file = tempfile.NamedTemporaryFile
    temporary_file = tempfile.TemporaryFile
    spooled_temporary_file = tempfile.SpooledTemporaryFile

    def writable_mode(mode):
        return isinstance(mode, str) and any(flag in mode for flag in ("w", "a", "x", "+"))

    def guarded_open(file, mode="r", *args, **kwargs):
        if _active() and writable_mode(mode):
            _refuse("FILE_WRITE")
        return open_builtin(file, mode, *args, **kwargs)

    def guarded_io_open(file, mode="r", *args, **kwargs):
        if _active() and writable_mode(mode):
            _refuse("FILE_WRITE")
        return open_io(file, mode, *args, **kwargs)

    def guarded_fdopen(fd, mode="r", *args, **kwargs):
        if _active() and writable_mode(mode):
            _refuse("FILE_WRITE")
        return os_fdopen(fd, mode, *args, **kwargs)

    # Keep objects returned by ordinary open() recognizable as io.FileIO instances.
    class GuardedFileIOMeta(type(file_io)):
        def __instancecheck__(cls, instance):
            return isinstance(instance, file_io)

        def __subclasscheck__(cls, subclass):
            return issubclass(subclass, file_io)

    class GuardedFileIO(file_io, metaclass=GuardedFileIOMeta):
        def __init__(self, file, mode="r", closefd=True, opener=None):
            if _active() and writable_mode(mode):
                _refuse("FILE_WRITE")
            super().__init__(file, mode, closefd, opener)

    def guarded_os_open(path, flags, *args, **kwargs):
        write_flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
        if _active() and flags & write_flags:
            _refuse("FILE_WRITE")
        return os_open(path, flags, *args, **kwargs)

    def guarded_file_mutation(function):
        def mutate(*args, **kwargs):
            if _active():
                _refuse("FILE_WRITE")
            return function(*args, **kwargs)

        return mutate

    def guarded_os_write(fd, data):
        if _active():
            _refuse("FILE_WRITE")
        return os_write(fd, data)

    def guarded_temp(factory):
        def create(*args, **kwargs):
            if _active():
                _refuse("TEMP_FILE_WRITE")
            return factory(*args, **kwargs)

        return create

    def database_target(host, port):
        return (str(host).strip("[]").lower(), str(port)) in _infrastructure_targets()

    def guarded_getaddrinfo(host, port, *args, **kwargs):
        frame = _frame()
        if frame is None:
            return getaddrinfo(host, port, *args, **kwargs)
        _guard_dns_target(host)
        results = getaddrinfo(host, port, *args, **kwargs)
        normalized_host = str(host).strip("[]").lower()
        configured_ports = {
            configured_port
            for configured_host, configured_port in _infrastructure_targets()
            if configured_host == normalized_host
        }
        for _family, _kind, _proto, _canonname, address in results:
            if len(address) > 1 and str(address[1]) in configured_ports:
                frame.allowed_networks.add((str(address[0]).strip("[]").lower(), str(address[1])))
        return results

    def guarded_gethostbyname(host):
        frame = _frame()
        _guard_dns_target(host)
        address = gethostbyname(host)
        if frame is not None:
            normalized_host = str(host).strip("[]").lower()
            ports = {
                port
                for configured_host, port in _infrastructure_targets()
                if configured_host == normalized_host
            }
            frame.allowed_networks.update((address, port) for port in ports)
        return address

    def guarded_gethostbyname_ex(host):
        frame = _frame()
        _guard_dns_target(host)
        result = gethostbyname_ex(host)
        if frame is not None:
            normalized_host = str(host).strip("[]").lower()
            ports = {
                port
                for configured_host, port in _infrastructure_targets()
                if configured_host == normalized_host
            }
            frame.allowed_networks.update(
                (address, port) for address in result[2] for port in ports
            )
        return result

    def guarded_gethostbyaddr(address):
        if _active():
            _refuse("OUTBOUND_NETWORK")
        return gethostbyaddr(address)

    def guarded_getnameinfo(sockaddr, flags):
        if _active():
            _refuse("OUTBOUND_NETWORK")
        return getnameinfo(sockaddr, flags)

    def guarded_create_connection(address, *args, **kwargs):
        host, port = address[:2]
        target = _network_target(host, port)
        if (
            _active()
            and not database_target(host, port)
            and target not in _frame().allowed_networks
        ):
            _refuse("OUTBOUND_NETWORK")
        return create_connection(address, *args, **kwargs)

    def guarded_connect(sock, address):
        frame = _frame()
        if frame is not None:
            if address == _shared_store_unix_path():
                return socket_connect(sock, address)
            if not isinstance(address, tuple) or len(address) < 2:
                _refuse("OUTBOUND_NETWORK")
            host, port = address[:2]
            target = _network_target(host, port)
            if target not in frame.allowed_networks and not database_target(host, port):
                _refuse("OUTBOUND_NETWORK")
        return socket_connect(sock, address)

    def guarded_connect_ex(sock, address):
        frame = _frame()
        if frame is not None:
            if address == _shared_store_unix_path():
                return socket_connect_ex(sock, address)
            if not isinstance(address, tuple) or len(address) < 2:
                _refuse("OUTBOUND_NETWORK")
            host, port = address[:2]
            target = _network_target(host, port)
            if target not in frame.allowed_networks and not database_target(host, port):
                _refuse("OUTBOUND_NETWORK")
        return socket_connect_ex(sock, address)

    def guarded_sendto(sock, data, *args):
        frame = _frame()
        if frame is not None:
            address = args[-1] if args and isinstance(args[-1], tuple) else None
            if address is None or len(address) < 2:
                _refuse("OUTBOUND_NETWORK")
            host, port = address[:2]
            target = _network_target(host, port)
            if target not in frame.allowed_networks and not database_target(host, port):
                _refuse("OUTBOUND_NETWORK")
        return socket_sendto(sock, data, *args)

    builtins.open = guarded_open
    io.open = guarded_io_open
    io.FileIO = GuardedFileIO
    os.open = guarded_os_open
    os.fdopen = guarded_fdopen
    os.write = guarded_os_write
    os.unlink = guarded_file_mutation(os_unlink)
    os.remove = guarded_file_mutation(os_remove)
    os.rename = guarded_file_mutation(os_rename)
    os.replace = guarded_file_mutation(os_replace)
    os.truncate = guarded_file_mutation(os_truncate)
    os.mkdir = guarded_file_mutation(os_mkdir)
    os.makedirs = guarded_file_mutation(os_makedirs)
    os.rmdir = guarded_file_mutation(os_rmdir)
    # Cover less common file mutation primitives too; otherwise a handler can bypass the
    # open/remove/rename hooks with descriptor writes, metadata changes, or hard links.
    for name in (
        "writev",
        "pwrite",
        "pwritev",
        "ftruncate",
        "fchmod",
        "chmod",
        "chown",
        "lchown",
        "link",
        "symlink",
        "utime",
        "mkfifo",
        "mknod",
        "chflags",
    ):
        function = getattr(os, name, None)
        if function is not None:
            setattr(os, name, guarded_file_mutation(function))
    tempfile.NamedTemporaryFile = guarded_temp(named_temporary_file)
    tempfile.TemporaryFile = guarded_temp(temporary_file)
    tempfile.SpooledTemporaryFile = guarded_temp(spooled_temporary_file)
    socket.getaddrinfo = guarded_getaddrinfo
    socket.gethostbyname = guarded_gethostbyname
    socket.gethostbyname_ex = guarded_gethostbyname_ex
    socket.gethostbyaddr = guarded_gethostbyaddr
    socket.getnameinfo = guarded_getnameinfo
    socket.create_connection = guarded_create_connection
    socket.socket.connect = guarded_connect
    socket.socket.connect_ex = guarded_connect_ex
    socket.socket.sendto = guarded_sendto
    _installed = True
