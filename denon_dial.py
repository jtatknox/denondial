import asyncio
import glob
import serial
from evdev import InputDevice, ecodes

SERIAL_PORT = '/dev/ttyUSB0'
SYSFS_INPUT = '/sys/class/input'
DIAL_NAME = 'Surface Dial System Multi Axis'
ACCUMULATE_THRESHOLD = 50  # ticks per volume step
COMMAND_GAP = 0.05  # minimum seconds between commands
REPLY_TIMEOUT = 0.25  # seconds to wait for the mute status

class DenonController:
    def __init__(self, queue):
        self.queue = queue
        self.ser = None
        self.muted = False  # last known mute status
        self.status = asyncio.Event()  # set when the AVR sends a mute status
        self.buffer = b""
        self.last_write = 0
        self.warned = False
        self.reconnect_task = None

    async def connect_serial(self, delay=0):
        await asyncio.sleep(delay)
        while True:
            try:
                self.ser = serial.Serial(SERIAL_PORT, 9600, timeout=0)
                break
            except Exception as e:
                print(f"Serial connection failed: {e}. Retrying in 1s…")
                await asyncio.sleep(1)
        self.buffer = b""
        while not self.queue.empty():  # old commands would change the volume suddenly
            self.queue.get_nowait()
        asyncio.get_running_loop().add_reader(self.ser.fileno(), self.read_serial)
        print("Connected to Denon over RS‑232.")

    def drop_serial(self, error):
        print(f"Serial error: {error}. Reconnecting…")
        asyncio.get_running_loop().remove_reader(self.ser.fileno())
        self.ser.close()
        self.ser = None
        # The delay makes sure that a command in progress is dropped, not sent late
        self.reconnect_task = asyncio.create_task(self.connect_serial(delay=1))

    def read_serial(self):
        try:
            data = self.ser.read(1024)
        except Exception as e:
            self.drop_serial(e)
            return
        *lines, self.buffer = (self.buffer + data).split(b"\r")
        for line in lines:
            if line in (b"MUON", b"MUOFF"):
                self.muted = line == b"MUON"
                self.status.set()

    async def send_cmd(self, cmd):
        loop = asyncio.get_running_loop()
        await asyncio.sleep(self.last_write + COMMAND_GAP - loop.time())
        if self.ser is None:
            return False
        try:
            self.ser.write(f"{cmd}\r".encode())
        except Exception as e:
            self.drop_serial(e)
            return False
        self.last_write = loop.time()
        return True

    async def volume_up(self):
        if await self.send_cmd("MVUP"):
            self.muted = False  # a volume change cancels mute

    async def volume_down(self):
        if await self.send_cmd("MVDOWN"):
            self.muted = False

    async def toggle_mute(self):
        self.status.clear()
        if not await self.send_cmd("MU?"):
            return
        try:
            await asyncio.wait_for(self.status.wait(), REPLY_TIMEOUT)
        except asyncio.TimeoutError:
            if not self.warned and self.ser is not None:
                print("No mute status from the AVR. Using the last known value.")
                self.warned = True
        mute = not self.muted
        print("Muting" if mute else "Unmuting")
        if await self.send_cmd("MUON" if mute else "MUOFF"):
            self.muted = mute

async def find_dial():
    while True:
        # Read the names from sysfs, so that only the dial is opened
        for path in glob.glob(f"{SYSFS_INPUT}/event*/device/name"):
            try:
                with open(path) as f:
                    if DIAL_NAME not in f.read():
                        continue
                return InputDevice(f"/dev/input/{path.split('/')[-3]}")
            except OSError:
                pass  # udev may not have set the permissions yet
        await asyncio.sleep(0.05)

async def dial_producer(queue):
    while True:
        dial = await find_dial()
        print("Dial connected.")
        accumulator = 0
        pressed = False
        try:
            async for ev in dial.async_read_loop():
                if ev.type == ecodes.EV_REL and ev.code == ecodes.REL_DIAL and not pressed:
                    accumulator += ev.value
                    if accumulator >= ACCUMULATE_THRESHOLD:
                        await queue.put("volume_up")
                        accumulator = 0
                    elif accumulator <= -ACCUMULATE_THRESHOLD:
                        await queue.put("volume_down")
                        accumulator = 0
                elif ev.type == ecodes.EV_KEY and ev.code == ecodes.BTN_0:
                    accumulator = 0
                    pressed = ev.value != 0
                    if ev.value == 1:
                        await queue.put("toggle_mute")
        except OSError as e:  # the dial went to sleep and its device was removed
            print(f"Dial disconnected: {e}")
        dial.close()
        await asyncio.sleep(0.1)

async def command_consumer(denon, queue):
    while True:
        action = await queue.get()
        if action == "volume_up":
            await denon.volume_up()
        elif action == "volume_down":
            await denon.volume_down()
        elif action == "toggle_mute":
            await denon.toggle_mute()

async def main():
    queue = asyncio.Queue()
    denon = DenonController(queue)
    await asyncio.gather(
        denon.connect_serial(),
        dial_producer(queue),
        command_consumer(denon, queue),
    )

if __name__ == "__main__":
    asyncio.run(main())
