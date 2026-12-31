"""TYPE2 garland presets. Only the two streamed effects need a live link."""
from __future__ import annotations

import asyncio
import colorsys
import logging

from homeassistant.components.light import ColorMode
from homeassistant.exceptions import HomeAssistantError

from . import paint

LOGGER = logging.getLogger(__name__)
CHASE = "Бегущие огоньки"
RAINBOW = "Плавный перелив"
SPECTRUM = "Спектр делимости"
SHIFT = "Спектр делимости · сдвиг"
PRESETS = (CHASE, RAINBOW, SPECTRUM, SHIFT)
STREAMED = (RAINBOW, SHIFT)


def spectrum(count: int, pct: int) -> list[bytes]:
    """Equal steps for the exponents of 2, 3 and 5, starting at LED 1."""
    maximum = max(1, count.bit_length() - 1)
    peak = 255 * pct // 100
    pixels = []
    for index in range(1, count + 1):
        n = index
        rgb = bytearray()
        for factor in (2, 3, 5):
            exponent = 0
            while n % factor == 0:
                n //= factor
                exponent += 1
            rgb.append(round(peak * exponent / maximum))
        pixels.append(bytes(rgb))
    return pixels


def spectrum_frames(pixels: list[bytes], offset: int, mtu: int) -> list[bytearray]:
    rotated = pixels[-offset:] + pixels[:-offset]
    runs = [b"\x00\x01" + color + b"\x02\x64" for color in rotated]
    return paint.type2_bulk_frames(runs, mtu)


class GarlandMixin:
    """Each frame acquires the same command lock as light and paint actions."""

    def _init_garland(self):
        self._stream = None
        self._stream_offset = 0
        self._stream_hue = 0.0

    def halt_garland(self):
        task, self._stream = self._stream, None
        if task is not None:
            task.cancel()

    def resume_garland(self):
        if self._effect in STREAMED and self.supports_strip and self._stream is None:
            self._stream = self._hass.async_create_background_task(
                self._run_garland(self._effect), f"ideal_led {self.name} {self._effect}"
            )

    async def _show_spectrum(self, pixels, offset):
        await self._ensure_connected()
        mtu = getattr(self._client, "mtu_size", None) or 23
        parts = spectrum_frames(pixels, offset, mtu)
        if len(parts) > 255 or not await self._paint_send_type2_bulk(parts):
            raise HomeAssistantError("The strip did not accept a full picture")

    async def _show_hue(self, hue, brightness):
        rgb = tuple(round(c * 255) for c in colorsys.hsv_to_rgb(hue, 0.98, 1))
        waiter = self._expect_ack("SGLSOK", b"SGLSOK")
        try:
            await self._write_sgls(0, rgb, rgb, brightness)
            if not await self._wait_ack(waiter):
                raise HomeAssistantError("The strip did not acknowledge the colour")
        finally:
            if waiter in self._ack_waiters:
                self._ack_waiters.remove(waiter)

    async def _set_garland(self, effect, brightness):
        self.halt_garland()
        await self.strip_part()
        self._paint_mark_stale()
        self.effect_colours = None
        if effect != self._effect:
            self._stream_offset = 0
            self._stream_hue = 0.0
        if effect == CHASE:
            await self._write_mult(7, brightness, direction=1)
        elif effect == RAINBOW:
            await self._show_hue(self._stream_hue, brightness)
        else:
            pixels = spectrum(self.paint_led_count, self._type2_pct(brightness))
            await self._show_spectrum(pixels, self._stream_offset % len(pixels))
        self._effect = effect
        self._color_mode = ColorMode.BRIGHTNESS
        self._brightness = brightness
        self.resume_garland()
        self._notify_update()

    async def _run_garland(self, effect):
        # No queued frames when the adapter or proxy is slow. A completed
        # picture always advances exactly one LED, even after a long write.
        task = asyncio.current_task()
        pixels = None
        previous = self.loop.time()
        delay = 0.08 if effect == RAINBOW else 1.5
        try:
            if effect == SHIFT:
                pixels = spectrum(self.paint_led_count, self._type2_pct(self._brightness))
            while True:
                await asyncio.sleep(max(0.01, previous + delay - self.loop.time()))
                async with self.command_lock:
                    if (self._stream is not task or self._effect != effect
                            or not self._is_on or not self.supports_strip):
                        return
                    now = self.loop.time()
                    if pixels is None:
                        period = 60 * 50 / max(1, self._effect_speed)
                        self._stream_hue = (self._stream_hue + (now - previous) / period) % 1
                        await self._show_hue(self._stream_hue, self._brightness)
                    else:
                        delay = 1.5 * 50 / max(1, self._effect_speed)
                        self._stream_offset = (self._stream_offset + 1) % len(pixels)
                        await self._show_spectrum(pixels, self._stream_offset)
                    previous = now
        except Exception as err:
            LOGGER.warning("%s: stopping %s after BLE failure: %s", self.name, effect, err)
            if self._stream is task:
                self._set_state(None, None)
                self._notify_update()
        finally:
            if self._stream is task:
                self._stream = None
