"""Run commands without blocking the GTK main loop."""
from __future__ import annotations

import shutil

from gi.repository import Gio, GLib

TAILSCALE_PATHS = ("/usr/bin/tailscale", "/usr/sbin/tailscale", "/usr/local/bin/tailscale",
                   "/snap/bin/tailscale")


def tailscale_path():
    found = shutil.which("tailscale")
    if found:
        return found
    for path in TAILSCALE_PATHS:
        if GLib.file_test(path, GLib.FileTest.IS_EXECUTABLE):
            return path
    return None


def run(argv, callback=None):
    """Run argv; callback(ok, stdout, stderr) is called on the main loop."""
    callback = callback or (lambda *_: None)
    try:
        proc = Gio.Subprocess.new(
            argv, Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE)
    except GLib.Error as e:
        callback(False, "", e.message)
        return None

    def done(p, res):
        try:
            _, out, err = p.communicate_utf8_finish(res)
        except GLib.Error as e:
            callback(False, "", e.message)
            return
        callback(p.get_successful(), out or "", err or "")

    proc.communicate_utf8_async(None, None, done)
    return proc


def tailscale(args, callback=None):
    exe = tailscale_path()
    if not exe:
        (callback or (lambda *_: None))(False, "", "tailscale is not installed")
        return None
    return run([exe, *args], callback)


def stream(argv, on_line, on_exit):
    """Run argv, calling on_line(text) per output line and on_exit(ok) at the end.

    stdout and stderr are merged. Returns the Gio.Subprocess (or None on failure).
    """
    try:
        proc = Gio.Subprocess.new(
            argv, Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_MERGE)
    except GLib.Error as e:
        on_line(e.message)
        GLib.idle_add(lambda: (on_exit(False), GLib.SOURCE_REMOVE)[1])
        return None
    data = Gio.DataInputStream.new(proc.get_stdout_pipe())

    def finished(p, res):
        try:
            p.wait_finish(res)
            ok = p.get_successful()
        except GLib.Error:
            ok = False
        on_exit(ok)

    def got_line(source, res):
        try:
            line, _ = source.read_line_finish_utf8(res)
        except GLib.Error:
            line = None
        if line is None:
            proc.wait_async(None, finished)
            return
        on_line(line)
        source.read_line_async(GLib.PRIORITY_DEFAULT, None, got_line)

    data.read_line_async(GLib.PRIORITY_DEFAULT, None, got_line)
    return proc
