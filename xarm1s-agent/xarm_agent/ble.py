"""Bluetooth LE link to the arm. It carries the same packets as USB.

bleak is asyncio-only, so the connection lives on its own event-loop thread and this
class offers the same blocking open / write / read / drain / close as HidTransport.
Only a device the user has chosen (`xarm-agent bluetooth`) is ever connected to.
"""
from __future__ import annotations

import asyncio
import queue
import threading

from .arm import HEADER, ArmIOError

SERVICE = "0000ffe0-0000-1000-8000-00805f9b34fb"
CHARACTERISTIC = "0000ffe1-0000-1000-8000-00805f9b34fb"
NAME = "xarm"
_HINT = ("Check that the arm is switched on and nearby, and that the Hiwonder phone app (or another "
         "program) is not connected to it. macOS must also allow Bluetooth for your terminal app: "
         "System Settings > Privacy & Security > Bluetooth.")


def _bleak():
    try:
        import bleak
    except ImportError as exc:
        raise ArmIOError("Python package 'bleak' is missing. Run: pip install bleak") from exc
    return bleak


def scan(timeout: float = 10.0, bleak_module=None) -> list[dict]:
    """Nearby devices that call themselves xArm, strongest signal first."""
    bleak = bleak_module or _bleak()
    try:
        found = asyncio.run(bleak.BleakScanner.discover(timeout=timeout, return_adv=True))
    except Exception as exc:
        raise ArmIOError(f"Bluetooth scan failed: {exc}. {_HINT}") from exc
    arms = [{"name": a.local_name or d.name, "address": d.address, "rssi": a.rssi}
            for d, a in found.values() if NAME in (a.local_name or d.name or "").lower()]
    return sorted(arms, key=lambda x: -x["rssi"])


class FrameBuffer:
    """Rebuilds whole frames from notifications, which may split or join them."""

    def __init__(self):
        self._buf = bytearray()

    def feed(self, data: bytes) -> list[bytes]:
        self._buf += data
        frames = []
        while True:
            start = self._buf.find(bytes([HEADER, HEADER]))
            if start < 0:
                # Keep a trailing 0x55: it may be the first half of the next header.
                del self._buf[:len(self._buf) - (self._buf[-1:] == bytes([HEADER]))]
                return frames
            del self._buf[:start]
            if len(self._buf) < 3:
                return frames
            size = self._buf[2] + 2
            if size < 4:            # not a real frame; resume the search after this byte
                del self._buf[:1]
                continue
            if len(self._buf) < size:
                return frames
            frames.append(bytes(self._buf[:size]))
            del self._buf[:size]

    def clear(self) -> None:
        self._buf.clear()


class BleTransport:
    def __init__(self, address: str, bleak_module=None, connect_timeout: float = 15.0):
        self._address = address
        self._bleak = bleak_module
        self._timeout = connect_timeout
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._client = None
        self._char = None
        self._lost = threading.Event()
        self._frames: queue.Queue[bytes] = queue.Queue()
        self._buffer = FrameBuffer()    # only touched on the event-loop thread
        self.info: dict = {}

    def _run(self, coro, timeout: float):
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return future.result(timeout)
        except BaseException:
            future.cancel()
            raise

    def _on_data(self, _char, data) -> None:
        for frame in self._buffer.feed(bytes(data)):
            self._frames.put(frame)

    async def _open(self, bleak) -> None:
        device = await bleak.BleakScanner.find_device_by_address(self._address, timeout=self._timeout)
        if device is None:
            raise ArmIOError(f"The saved arm ({self._address}) was not found over Bluetooth. {_HINT}")
        self._client = bleak.BleakClient(device, disconnected_callback=lambda _c: self._lost.set(),
                                         timeout=self._timeout)
        await self._client.connect()
        service = self._client.services.get_service(SERVICE)
        self._char = service.get_characteristic(CHARACTERISTIC) if service else None
        if self._char is None:
            raise ArmIOError("Connected over Bluetooth, but this device does not have the xArm's data channel.")
        await self._client.start_notify(self._char, self._on_data)
        self.info = {"manufacturer_string": "Bluetooth", "product_string": device.name,
                     "serial_number": self._address}

    def open(self) -> None:
        bleak = self._bleak or _bleak()
        self._lost.clear()
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="xarm-ble", daemon=True)
        self._thread.start()
        try:
            self._run(self._open(bleak), self._timeout * 2 + 10)
        except BaseException as exc:
            self.close()
            if isinstance(exc, ArmIOError) or not isinstance(exc, Exception):
                raise
            raise ArmIOError(f"Could not connect to the arm over Bluetooth ({exc or type(exc).__name__}). {_HINT}") from exc

    def _check(self) -> None:
        if self._char is None:
            raise ArmIOError("Arm is not connected.")
        if self._lost.is_set():
            raise ArmIOError(f"The Bluetooth connection to the arm was lost. {_HINT}")

    def write(self, packet: bytes) -> None:
        self._check()
        try:
            self._run(self._client.write_gatt_char(self._char, packet, response=True), 5)
        except Exception as exc:
            raise ArmIOError(f"Bluetooth write failed: {exc or type(exc).__name__}") from exc

    def read(self, timeout_ms: int) -> bytes:
        self._check()
        try:
            return self._frames.get(timeout=max(1, int(timeout_ms)) / 1000)
        except queue.Empty:
            return b""

    def drain(self) -> None:
        async def clear():
            self._buffer.clear()
            while not self._frames.empty():
                self._frames.get_nowait()
        self._check()
        self._run(clear(), 5)

    def close(self) -> None:
        loop, self._loop = self._loop, None
        client, self._client, self._char = self._client, None, None
        if loop is None:
            return
        try:
            if client is not None:
                asyncio.run_coroutine_threadsafe(client.disconnect(), loop).result(5)
        except Exception:
            pass
        loop.call_soon_threadsafe(loop.stop)
        self._thread.join(5)
        if not self._thread.is_alive():
            loop.close()
