"""Tests with a simulated AVR on a pseudo-terminal and a simulated dial.

Set DENON_PROGRAM to the path of a different denon_dial.py to test that file.
"""
import asyncio
import contextlib
import errno
import importlib.util
import os
import pty
import time
import tty
from pathlib import Path
from types import SimpleNamespace

import pytest
import serial
from evdev import ecodes

PROGRAM = os.environ.get("DENON_PROGRAM",
                         str(Path(__file__).resolve().parent.parent / "denon_dial.py"))
SETTLE = 0.45  # longer than a mute toggle without a reply


@pytest.fixture
def dd():
    spec = importlib.util.spec_from_file_location("denon_dial", PROGRAM)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeAVR:
    def __init__(self, muted=False, silent=False, split=False):
        self.muted = muted
        self.silent = silent  # send no data
        self.split = split  # send each status line in two parts
        self.commands = []
        self.buffer = b""
        self.master, self.slave = pty.openpty()
        tty.setraw(self.slave)
        self.port = os.ttyname(self.slave)
        self.closed = False

    def start(self):
        asyncio.get_running_loop().add_reader(self.master, self.receive)

    def close(self):
        if not self.closed:
            asyncio.get_running_loop().remove_reader(self.master)
            os.close(self.master)
            os.close(self.slave)
            self.closed = True

    def send(self, data):
        if not self.silent and not self.closed:
            os.write(self.master, data)

    def send_status(self):
        line = b"MUON\r" if self.muted else b"MUOFF\r"
        if self.split:
            self.send(line[:2])
            asyncio.get_running_loop().call_later(0.08, self.send, line[2:])
        else:
            self.send(line)

    def set_mute(self, muted):
        """Also used for a change from the remote control."""
        if muted != self.muted:
            self.muted = muted
            self.send_status()

    def receive(self):
        *lines, self.buffer = (self.buffer + os.read(self.master, 256)).split(b"\r")
        for command in (line.decode() for line in lines):
            self.commands.append(command)
            if command == "MU?":
                self.send(b"MV45\r")
                self.send_status()
            elif command in ("MUON", "MUOFF"):
                self.set_mute(command == "MUON")
            elif command in ("MVUP", "MVDOWN"):
                self.set_mute(False)

    def changes(self):
        return [c for c in self.commands if c != "MU?"]


def button(value):
    return SimpleNamespace(type=ecodes.EV_KEY, code=ecodes.BTN_0, value=value)


def turn(value):
    return SimpleNamespace(type=ecodes.EV_REL, code=ecodes.REL_DIAL, value=value)


class FakeDial:
    def __init__(self):
        self.events = asyncio.Queue()
        self.closed = False

    async def async_read_loop(self):
        while True:
            event = await self.events.get()
            if isinstance(event, Exception):
                raise event
            yield event

    def close(self):
        self.closed = True


class Rig:
    """Runs the program's main() against the simulated AVR and dial."""

    def __init__(self, dd, avr):
        self.dd = dd
        self.avr = avr
        self.dials = asyncio.Queue()
        self.dial = None

    async def __aenter__(self):
        self.avr.start()
        self.dd.SERIAL_PORT = self.avr.port
        self.dd.find_dial = self.dials.get
        self.connect_dial()
        self.task = asyncio.create_task(self.dd.main())
        await self.settle(0.2)
        return self

    async def __aexit__(self, *exc):
        self.task.cancel()
        with contextlib.suppress(BaseException):
            await self.task
        self.avr.close()

    def connect_dial(self):
        self.dial = FakeDial()
        self.dials.put_nowait(self.dial)

    async def settle(self, seconds=SETTLE):
        await asyncio.sleep(seconds)
        if self.task.done():
            pytest.fail(f"the program stopped: {self.task.exception()!r}")

    async def emit(self, *events):
        for event in events:
            self.dial.events.put_nowait(event)
        await self.settle()

    async def press(self):
        await self.emit(button(1), button(0))
        return self.avr.muted

    async def step(self):
        await self.emit(turn(50))
        return self.avr.muted


def run(dd, scenario, **avr_options):
    async def go():
        async with Rig(dd, FakeAVR(**avr_options)) as rig:
            await scenario(rig)
    asyncio.run(go())


def test_1_press_press(dd):
    async def scenario(rig):
        assert [await rig.press(), await rig.press()] == [True, False]
    run(dd, scenario)


def test_2_press_volume_press(dd):
    async def scenario(rig):
        states = [await rig.press(), await rig.step(), await rig.press()]
        assert states == [True, False, True]
    run(dd, scenario)


def test_3_remote_mute_then_press(dd):
    async def scenario(rig):
        rig.avr.set_mute(True)
        await rig.settle()
        assert await rig.press() is False
    run(dd, scenario)


def test_4_dial_disconnect_and_reconnect(dd):
    async def scenario(rig):
        states = [await rig.press()]
        old = rig.dial
        await rig.emit(OSError(errno.ENODEV, "No such device"))
        states.append(rig.avr.muted)
        assert old.closed
        rig.connect_dial()
        await rig.settle()
        states.append(rig.avr.muted)
        states.append(await rig.press())
        assert states == [True, True, True, False]
    run(dd, scenario)


def test_5_rotation_around_press(dd):
    async def scenario(rig):
        await rig.emit(turn(49))
        await rig.emit(button(1))
        await rig.emit(turn(1))
        await rig.emit(button(0))
        assert (rig.avr.muted, rig.avr.changes()) == (True, ["MUON"])
    run(dd, scenario)


def test_rotation_while_button_is_down_is_ignored(dd):
    async def scenario(rig):
        await rig.emit(button(1), turn(200), button(0), turn(49))
        assert rig.avr.changes() == ["MUON"]
        await rig.emit(turn(1))
        assert rig.avr.changes() == ["MUON", "MVUP"]
        await rig.emit(turn(-50))
        assert rig.avr.changes() == ["MUON", "MVUP", "MVDOWN"]
    run(dd, scenario)


def test_6_no_data_press_press_press(dd, capsys):
    async def scenario(rig):
        states = [await rig.press(), await rig.press(), await rig.press()]
        assert states == [True, False, True]
    run(dd, scenario, silent=True)
    assert capsys.readouterr().out.count("No mute status") == 1


def test_7_no_data_press_volume_press(dd):
    async def scenario(rig):
        states = [await rig.press(), await rig.step(), await rig.press()]
        assert states == [True, False, True]
    run(dd, scenario, silent=True)


def test_8_muted_before_start(dd):
    async def scenario(rig):
        assert await rig.press() is False
    run(dd, scenario, muted=True)


def test_9_status_line_in_two_parts(dd, capsys):
    async def scenario(rig):
        # Only a program that joins "MU" and "ON\r" sends MUOFF here
        assert await rig.press() is False
        assert rig.avr.changes() == ["MUOFF"]
    run(dd, scenario, muted=True, split=True)
    assert "No mute status" not in capsys.readouterr().out


def test_other_status_lines_are_ignored(dd):
    async def scenario(rig):
        os.write(rig.avr.master, b"Z2MUON\rMV45\r")
        await rig.settle()
        assert await rig.press() is True
    run(dd, scenario, silent=True)


def test_10_serial_failure_drops_old_commands(dd):
    async def scenario(rig):
        first = rig.avr
        for _ in range(20):
            rig.dial.events.put_nowait(turn(50))
        await rig.settle(0.12)  # a few commands sent, the others in the queue
        assert 0 < len(first.commands) < 20
        dd.SERIAL_PORT = "/nonexistent"
        first.close()
        await rig.settle(0.1)
        await rig.emit(turn(50), button(1), button(0))  # while there is no port
        rig.avr = second = FakeAVR()
        second.start()
        dd.SERIAL_PORT = second.port
        await rig.settle(2.5)
        assert second.commands == []
        assert await rig.press() is True
        assert second.changes() == ["MUON"]
    run(dd, scenario)


def test_failed_send_keeps_mute_value(dd, monkeypatch):
    write = serial.Serial.write
    failures = [b"MUON\r"]

    def failing_write(self, data):
        if data in failures:
            failures.remove(data)
            raise serial.SerialException("write failed")
        return write(self, data)

    monkeypatch.setattr(serial.Serial, "write", failing_write)

    async def scenario(rig):
        assert await rig.press() is False  # MUON fails
        await rig.settle(1.2)  # reconnect
        assert await rig.press() is True
        assert rig.avr.changes() == ["MUON"]
    run(dd, scenario, silent=True)


def test_serial_port_absent_at_start(dd):
    async def scenario():
        avr = FakeAVR()
        avr.start()
        dial = FakeDial()
        searched = asyncio.Event()

        async def find_dial():
            searched.set()
            return dial

        dd.find_dial = find_dial
        dd.SERIAL_PORT = "/nonexistent"
        task = asyncio.create_task(dd.main())
        await asyncio.wait_for(searched.wait(), 0.5)  # does not wait for the port
        dial.events.put_nowait(turn(50))
        await asyncio.sleep(0.2)
        dd.SERIAL_PORT = avr.port
        await asyncio.sleep(1.3)
        assert not task.done()
        assert avr.commands == []
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        avr.close()
    asyncio.run(scenario())


def test_11_ten_volume_steps(dd, monkeypatch):
    times = []
    write = serial.Serial.write

    def timed_write(self, data):
        times.append(time.monotonic())
        return write(self, data)

    monkeypatch.setattr(serial.Serial, "write", timed_write)

    async def scenario(rig):
        await rig.emit(*[turn(50)] * 10)
        await rig.settle()
        assert rig.avr.commands == ["MVUP"] * 10
        assert min(b - a for a, b in zip(times, times[1:])) >= 0.049
    run(dd, scenario)


def test_find_dial(dd, tmp_path, monkeypatch):
    def add(node, name):
        (tmp_path / node / "device").mkdir(parents=True)
        (tmp_path / node / "device" / "name").write_text(name + "\n")

    opened = []

    def open_device(path):
        opened.append(path)
        if len(opened) < 3:
            raise PermissionError(errno.EACCES, "Permission denied", path)
        return "the dial"

    dd.SYSFS_INPUT = str(tmp_path)
    monkeypatch.setattr(dd, "InputDevice", open_device)
    add("event0", "Some keyboard")

    async def scenario():
        task = asyncio.create_task(dd.find_dial())
        await asyncio.sleep(0.25)
        assert not task.done() and opened == []
        add("event7", "Surface Dial System Multi Axis")
        assert await asyncio.wait_for(task, 1) == "the dial"

    asyncio.run(scenario())
    assert opened == ["/dev/input/event7"] * 3
