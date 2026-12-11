"""keel_netguard — pytest plugin: a test may not reach the network unless it says so.

Loaded by `.claude/test-receipt.py` (`make test`) with `-p keel_netguard`; do not also list it in
your own pytest config (pytest refuses a plugin registered twice). Loopback (127.0.0.0/8, ::1,
localhost, this machine's own hostname) and AF_UNIX stay open — local servers under test keep
working. Private-LAN addresses and docker/compose service names count as NETWORK: mark those tests.

Why it FAILS the test instead of only raising: code under test often swallows the error and falls
back (a cached snapshot, a default). Field case: a placeholder API key made every run call a remote
catalog, get a 401 and fall back silently — the suite stayed green and took ~20 minutes longer per
run until someone noticed. So a blocked attempt raises (an OSError, as a refused connection would)
AND is recorded; the test fails at teardown on any recorded attempt even if the code swallowed it,
and an attempt no test could be blamed for (a session fixture's teardown) fails the whole run.

A test that genuinely needs the network: `@pytest.mark.network` — the permission covers the test's
whole setup/call/teardown, including module/session fixtures first set up for it. Limits (by
design, Python level): subprocesses the test starts, C extensions that bypass the `socket`
module, and sockets ALREADY OPEN (e.g. a client a marked test's module fixture created, then
reused by an unmarked test) are not guarded — only connects and lookups are. Attempts outside any
test (a session fixture's teardown, an atexit flush) are written to `keel_netguard_dir`, which the
wrapper reads — under xdist a worker's exit status never reaches pytest's rc. Python 3.8 compatible — it runs inside the project's own pytest.
"""
import atexit
import ipaddress
import os
import socket

import pytest

_real = {
    "connect": socket.socket.connect,
    "connect_ex": socket.socket.connect_ex,
    "sendto": socket.socket.sendto,
    "sendmsg": getattr(socket.socket, "sendmsg", None),
    "getaddrinfo": socket.getaddrinfo,
    "gethostbyname": socket.gethostbyname,
    "gethostbyname_ex": socket.gethostbyname_ex,
    "gethostbyaddr": socket.gethostbyaddr,
}
_state = {"armed": False, "allow": False, "hits": [], "reported": 0, "dir": None, "in_test": False}


class KeelNetworkBlocked(OSError):
    """Raised on a non-local connection attempt while the guard is armed."""


def _own_names():
    names = set()
    try:
        names.add(socket.gethostname().lower())
    except OSError:
        pass
    return names


def is_local_host(host):
    """True for loopback / unspecified addresses, localhost names and this machine's own hostname
    (no DNS lookup is made to decide)."""
    if host is None:
        return True
    if isinstance(host, bytes):
        host = host.decode("utf-8", "replace")
    h = str(host).strip().strip("[]").lower()
    if h in ("", "localhost") or h.endswith(".localhost") or h in _own_names():
        return True
    try:
        ip = ipaddress.ip_address(h.split("%", 1)[0])
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None) is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_unspecified


def is_local_address(family, address):
    if family == getattr(socket, "AF_UNIX", object()):
        return True
    if isinstance(address, tuple) and address:
        return is_local_host(address[0])
    if isinstance(address, (str, bytes)):  # a filesystem socket path
        return True
    return False


def _block(what):
    _state["hits"].append(what)
    if not _state["in_test"]:
        # outside any test (collection, an atexit flush registered BEFORE ours): report now —
        # nothing later is guaranteed to run
        _write_hits(_unreported())
    raise KeelNetworkBlocked("keel_netguard: network blocked in tests — " + what
                             + " (mark the test @pytest.mark.network if this is intended)")


def _active():
    return _state["armed"] and not _state["allow"]


def _guard_addr(sock, address, verb):
    if _active() and address is not None and not is_local_address(sock.family, address):
        _block("%s %r" % (verb, address))


def _connect(self, address):
    _guard_addr(self, address, "connect")
    return _real["connect"](self, address)


def _connect_ex(self, address):
    _guard_addr(self, address, "connect")
    return _real["connect_ex"](self, address)


def _sendto(self, data, *args):
    _guard_addr(self, args[-1] if args else None, "sendto")
    return _real["sendto"](self, data, *args)


def _sendmsg(self, buffers, *args):
    _guard_addr(self, args[2] if len(args) > 2 else None, "sendmsg")
    return _real["sendmsg"](self, buffers, *args)


def _resolver(name):
    real = _real[name]

    def guarded(host, *args, **kwargs):
        if _active() and not is_local_host(host):
            _block("resolve %r" % (host,))
        return real(host, *args, **kwargs)

    guarded.__name__ = name
    return guarded


def arm():
    socket.socket.connect = _connect
    socket.socket.connect_ex = _connect_ex
    socket.socket.sendto = _sendto
    if _real["sendmsg"] is not None:
        socket.socket.sendmsg = _sendmsg
    for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr"):
        setattr(socket, name, _resolver(name))
    _state["armed"] = True


def disarm():
    socket.socket.connect = _real["connect"]
    socket.socket.connect_ex = _real["connect_ex"]
    socket.socket.sendto = _real["sendto"]
    if _real["sendmsg"] is not None:
        socket.socket.sendmsg = _real["sendmsg"]
    for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr"):
        setattr(socket, name, _real[name])
    _state["armed"] = False


def _unreported():
    hits = _state["hits"][_state["reported"]:]
    _state["reported"] = len(_state["hits"])
    return hits


def _describe(hits):
    return "; ".join(hits[:5]) + (" (+%d more)" % (len(hits) - 5) if len(hits) > 5 else "")


def pytest_addoption(parser):
    parser.addini("keel_netguard_dir", "directory where keel_netguard reports attempts made outside "
                  "any test (set by .claude/test-receipt.py)", default="")


def _write_hits(hits):
    if hits and _state["dir"]:
        try:
            os.makedirs(_state["dir"], exist_ok=True)
            with open(os.path.join(_state["dir"], "hits-%d.txt" % os.getpid()), "a",
                      encoding="utf-8") as fh:
                fh.write("\n".join(hits) + "\n")
        except OSError:
            pass


def _at_exit():
    _write_hits(_unreported())  # a telemetry flush / background thread at interpreter exit


def pytest_configure(config):
    config.addinivalue_line("markers", "network: this test may reach the network (keel_netguard)")
    # the report dir travels as an INI option, not an env var: xdist workers get the same
    # command line, while a nested pytest a test starts does not inherit it
    _state["dir"] = config.getini("keel_netguard_dir") or None
    arm()
    if _state["dir"]:
        atexit.register(_at_exit)


def pytest_unconfigure(config):
    if not _state["dir"]:
        disarm()  # stays armed under the wrapper: exit-time calls are caught and reported too


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item, nextitem):
    # set BEFORE setup, so a module/session fixture first built for a marked test is let out too
    _state["allow"] = item.get_closest_marker("network") is not None
    _state["in_test"] = True
    try:
        yield
    finally:
        _state["allow"] = False
        _state["in_test"] = False


@pytest.fixture(autouse=True)
def _keel_netguard():
    yield
    hits = _unreported()
    if hits:
        pytest.fail("keel_netguard: this test (or a shared fixture set up before it) tried to reach "
                    "the network, even if the code swallowed the error: " + _describe(hits)
                    + " — mark it @pytest.mark.network if intended", pytrace=False)


def pytest_sessionfinish(session, exitstatus):
    hits = _unreported()  # e.g. a session fixture's teardown, after every test's own check
    if hits:
        msg = ("keel_netguard: network attempted outside any test (fixture teardown?): "
               + _describe(hits))
        # an xdist WORKER's exit status never reaches the controller — the file does: the
        # test-receipt wrapper reads it and refuses to call the run green
        _write_hits(hits)
        tr = session.config.pluginmanager.get_plugin("terminalreporter")
        if tr is not None:
            tr.ensure_newline()
            tr.write_line(msg, red=True)
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
